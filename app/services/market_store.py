"""市场页自己的存档：每日快照、通知事件、通知设置。标准库 sqlite，一个文件。

快照全局共享；事件与设置按 user_id 隔离。
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from app.auth.migrate import LEGACY_USER, ensure_user_id_column, rebuild_market_event, rebuild_setting

from app.paths import data_dir

_DEFAULT_PATH = Path(os.environ.get("MARKET_DB") or (data_dir() / "market.db"))

_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshot (
  day TEXT PRIMARY KEY,
  created_at REAL NOT NULL,
  data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS event (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT NOT NULL DEFAULT 'default',
  key TEXT NOT NULL,
  day TEXT NOT NULL,
  created_at REAL NOT NULL,
  kind TEXT NOT NULL,
  title TEXT NOT NULL,
  text TEXT NOT NULL,
  tab TEXT NOT NULL DEFAULT '',
  tone TEXT NOT NULL DEFAULT 'flat',
  read INTEGER NOT NULL DEFAULT 0,
  UNIQUE (user_id, key)
);
CREATE TABLE IF NOT EXISTS setting (
  user_id TEXT NOT NULL,
  key TEXT NOT NULL,
  value TEXT NOT NULL,
  PRIMARY KEY (user_id, key)
);
CREATE TABLE IF NOT EXISTS intel_group (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT NOT NULL,
  name TEXT NOT NULL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS intel_item (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT NOT NULL,
  group_id INTEGER NOT NULL,
  kind TEXT NOT NULL,
  title TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT '',
  extra TEXT NOT NULL DEFAULT '',
  url TEXT NOT NULL DEFAULT '',
  ts_code TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  UNIQUE (user_id, group_id, title)
);
"""

# 索引在 migrate 补齐 user_id 之后再建，避免旧库缺列时 CREATE INDEX 失败
_INDEXES = """
CREATE INDEX IF NOT EXISTS event_by_id ON event (user_id, id DESC);
CREATE INDEX IF NOT EXISTS intel_group_by_user ON intel_group (user_id, id);
CREATE INDEX IF NOT EXISTS intel_item_by_group ON intel_item (user_id, group_id, id);
"""

INTEL_KINDS = ("news", "official", "hold")
_INTEL_GROUPS = 30
_INTEL_ITEMS = 40


class MarketStore:
    def __init__(self, path: Path | str | None = None, user_id: str = LEGACY_USER):
        self.path = Path(path) if path else _DEFAULT_PATH
        self.user_id = (user_id or LEGACY_USER).strip() or LEGACY_USER
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._conn() as conn:
            conn.executescript(_SCHEMA)
            self._migrate(conn)
            conn.executescript(_INDEXES)

    def for_user(self, user_id: str) -> "MarketStore":
        other = MarketStore.__new__(MarketStore)
        other.path = self.path
        other.user_id = (user_id or LEGACY_USER).strip() or LEGACY_USER
        other._lock = self._lock
        return other

    def _migrate(self, conn: sqlite3.Connection) -> None:
        ensure_user_id_column(conn, "event")
        rebuild_market_event(conn)
        rebuild_setting(conn)

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ---- 快照：每个交易日一条，当天重复写就覆盖，过了当天就定格（全局，无 user_id）
    def save_snapshot(self, day: str, data: dict, now: float | None = None) -> None:
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT INTO snapshot (day, created_at, data) VALUES (?, ?, ?) "
                "ON CONFLICT(day) DO UPDATE SET created_at=excluded.created_at, data=excluded.data",
                (day, now or time.time(), json.dumps(data, ensure_ascii=False)),
            )

    def snapshots(self, limit: int = 120) -> list[dict]:
        """按日期升序，最多取最近 limit 条。"""
        with self._conn() as conn:
            rows = conn.execute("SELECT day, created_at, data FROM snapshot ORDER BY day DESC LIMIT ?", (limit,)).fetchall()
        return [{"day": row["day"], "created_at": row["created_at"], **json.loads(row["data"])} for row in reversed(rows)]

    # ---- 通知事件：key 在用户内唯一，同一件事只记一次
    def add_event(self, key: str, day: str, kind: str, title: str, text: str, tab: str = "", tone: str = "flat", now: float | None = None) -> bool:
        with self._lock, self._conn() as conn:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO event (user_id, key, day, created_at, kind, title, text, tab, tone) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (self.user_id, key, day, now or time.time(), kind, title, text, tab, tone),
            )
            return cursor.rowcount == 1

    def events(self, limit: int = 60) -> list[dict]:
        with self._conn() as conn:
            return [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM event WHERE user_id=? ORDER BY id DESC LIMIT ?", (self.user_id, limit)
                ).fetchall()
            ]

    def unread(self) -> int:
        with self._conn() as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM event WHERE user_id=? AND read=0", (self.user_id,)
            ).fetchone()[0]

    def mark_read(self, ids: list[int] | None = None) -> None:
        with self._lock, self._conn() as conn:
            if ids is None:
                conn.execute("UPDATE event SET read=1 WHERE user_id=?", (self.user_id,))
            else:
                conn.executemany(
                    "UPDATE event SET read=1 WHERE id=? AND user_id=?",
                    [(int(item), self.user_id) for item in ids],
                )

    # ---- 设置
    def settings(self) -> dict:
        with self._conn() as conn:
            return {
                row["key"]: json.loads(row["value"])
                for row in conn.execute("SELECT key, value FROM setting WHERE user_id=?", (self.user_id,)).fetchall()
            }

    def set_settings(self, values: dict) -> None:
        with self._lock, self._conn() as conn:
            conn.executemany(
                "INSERT INTO setting (user_id, key, value) VALUES (?, ?, ?) ON CONFLICT(user_id, key) DO UPDATE SET value=excluded.value",
                [(self.user_id, key, json.dumps(value)) for key, value in values.items()],
            )

    # ---- 特别关注：用户自己把相关新闻收成一组
    def intel_groups(self) -> list[dict]:
        with self._conn() as conn:
            groups = conn.execute(
                "SELECT * FROM intel_group WHERE user_id=? ORDER BY id", (self.user_id,)
            ).fetchall()
            items = conn.execute(
                "SELECT * FROM intel_item WHERE user_id=? ORDER BY id", (self.user_id,)
            ).fetchall()
        by_group: dict[int, list[dict]] = {}
        for row in items:
            by_group.setdefault(row["group_id"], []).append(_intel_item(row))
        return [_intel_group(row, by_group.get(row["id"], [])) for row in groups]

    def intel_group(self, group_id: int) -> dict | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM intel_group WHERE id=? AND user_id=?", (group_id, self.user_id)
            ).fetchone()
            if row is None:
                return None
            items = conn.execute(
                "SELECT * FROM intel_item WHERE user_id=? AND group_id=? ORDER BY id",
                (self.user_id, group_id),
            ).fetchall()
        return _intel_group(row, [_intel_item(item) for item in items])

    def intel_group_add(self, name: str, items: list | None = None) -> dict:
        name = _intel_name(name)
        cleaned = [_intel_clean(item) for item in (items or [])]
        if len(cleaned) > _INTEL_ITEMS:
            raise ValueError(f"一组最多 {_INTEL_ITEMS} 条")
        if len({item["title"] for item in cleaned}) != len(cleaned):
            raise ValueError("同一组里标题不能重复")
        now = time.time()
        with self._lock, self._conn() as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM intel_group WHERE user_id=?", (self.user_id,)
            ).fetchone()[0]
            if count >= _INTEL_GROUPS:
                raise ValueError(f"最多 {_INTEL_GROUPS} 个组合")
            cursor = conn.execute(
                "INSERT INTO intel_group (user_id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (self.user_id, name, now, now),
            )
            group_id = cursor.lastrowid
            _insert_items(conn, self.user_id, group_id, cleaned, now)
        found = self.intel_group(group_id)
        assert found is not None
        return found

    def intel_group_rename(self, group_id: int, name: str) -> dict | None:
        name = _intel_name(name)
        now = time.time()
        with self._lock, self._conn() as conn:
            cursor = conn.execute(
                "UPDATE intel_group SET name=?, updated_at=? WHERE id=? AND user_id=?",
                (name, now, group_id, self.user_id),
            )
            if cursor.rowcount == 0:
                return None
        return self.intel_group(group_id)

    def intel_group_remove(self, group_id: int) -> bool:
        with self._lock, self._conn() as conn:
            cursor = conn.execute(
                "DELETE FROM intel_group WHERE id=? AND user_id=?", (group_id, self.user_id)
            )
            if cursor.rowcount == 0:
                return False
            conn.execute(
                "DELETE FROM intel_item WHERE user_id=? AND group_id=?", (self.user_id, group_id)
            )
        return True

    def intel_item_add(self, group_id: int, items: list | dict) -> dict | None:
        batch = items if isinstance(items, list) else [items]
        cleaned = [_intel_clean(item) for item in batch]
        if not cleaned:
            raise ValueError("至少要有一条新闻")
        if len({item["title"] for item in cleaned}) != len(cleaned):
            raise ValueError("同一组里标题不能重复")
        now = time.time()
        with self._lock, self._conn() as conn:
            group = conn.execute(
                "SELECT id FROM intel_group WHERE id=? AND user_id=?", (group_id, self.user_id)
            ).fetchone()
            if group is None:
                return None
            have = conn.execute(
                "SELECT COUNT(*) FROM intel_item WHERE user_id=? AND group_id=?",
                (self.user_id, group_id),
            ).fetchone()[0]
            if have + len(cleaned) > _INTEL_ITEMS:
                raise ValueError(f"一组最多 {_INTEL_ITEMS} 条")
            _insert_items(conn, self.user_id, group_id, cleaned, now)
            conn.execute(
                "UPDATE intel_group SET updated_at=? WHERE id=? AND user_id=?",
                (now, group_id, self.user_id),
            )
        return self.intel_group(group_id)

    def intel_item_remove(self, group_id: int, item_id: int) -> bool:
        with self._lock, self._conn() as conn:
            cursor = conn.execute(
                "DELETE FROM intel_item WHERE id=? AND group_id=? AND user_id=?",
                (item_id, group_id, self.user_id),
            )
            if cursor.rowcount == 0:
                return False
            conn.execute(
                "UPDATE intel_group SET updated_at=? WHERE id=? AND user_id=?",
                (time.time(), group_id, self.user_id),
            )
        return True


def _intel_name(name: str) -> str:
    text = str(name or "").strip()
    if not text:
        raise ValueError("组合要有名字")
    if len(text) > 20:
        raise ValueError("组合名字最多 20 个字")
    return text


def _intel_clean(raw) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("新闻条目要是对象")
    kind = str(raw.get("kind") or "news").strip()
    if kind not in INTEL_KINDS:
        raise ValueError("kind 只能是 news、official、hold")
    title = str(raw.get("title") or "").strip()
    if not title:
        raise ValueError("新闻要有标题")
    if len(title) > 120:
        raise ValueError("标题最多 120 个字")
    return {
        "kind": kind,
        "title": title,
        "source": str(raw.get("source") or "").strip()[:40],
        "extra": str(raw.get("extra") or "").strip()[:40],
        "url": str(raw.get("url") or "").strip()[:500],
        "ts_code": str(raw.get("ts_code") or "").strip()[:20],
    }


def _intel_item(row) -> dict:
    return {
        "id": row["id"], "kind": row["kind"], "title": row["title"], "source": row["source"],
        "extra": row["extra"], "url": row["url"], "ts_code": row["ts_code"],
    }


def _intel_group(row, items: list[dict]) -> dict:
    return {"id": row["id"], "name": row["name"], "count": len(items), "items": items}


def _insert_items(conn, user_id: str, group_id: int, items: list[dict], now: float) -> None:
    for item in items:
        try:
            conn.execute(
                "INSERT INTO intel_item (user_id, group_id, kind, title, source, extra, url, ts_code, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, group_id, item["kind"], item["title"], item["source"], item["extra"], item["url"], item["ts_code"], now),
            )
        except sqlite3.IntegrityError:
            raise ValueError("这条已经在这组里") from None


_store: MarketStore | None = None
_store_lock = threading.Lock()


def get_store(user_id: str | None = None) -> MarketStore:
    global _store
    with _store_lock:
        if _store is None:
            _store = MarketStore(user_id=LEGACY_USER)
        base = _store
    if user_id is not None:
        return base.for_user(user_id)
    from app.auth.user import current_user_id

    return base.for_user(current_user_id() or LEGACY_USER)


def set_store(store: MarketStore | None) -> None:
    global _store
    with _store_lock:
        _store = store
