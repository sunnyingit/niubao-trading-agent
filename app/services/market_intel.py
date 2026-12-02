"""市场情报的另外两栏：官方公告、持仓股票公告。

官方公告只留标题里点了名的证监会、交易所、央行、统计局，近 20 天。
不走国家队那套「必须带增持/降准」的过滤。
持仓公告按当前用户手里的股票，到交易所公告里各取最近几条。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

_ZONE = ZoneInfo("Asia/Shanghai")
_DAYS = 20
_ORGS = (
    ("证监会", ("证监会", "中国证监会")),
    ("上交所", ("上交所", "上海证券交易所")),
    ("深交所", ("深交所", "深圳证券交易所")),
    ("央行", ("央行", "中国人民银行", "人民银行")),
    ("统计局", ("统计局", "国家统计局")),
)
_QUERIES = ("证监会", "上交所", "深交所", "央行", "国家统计局")
_FOREIGN_CB = ("欧洲央行", "日本央行", "英国央行", "澳洲央行", "加拿大央行", "俄罗斯央行", "土耳其央行", "新西兰央行")


def _who(title: str) -> str:
    if any(word in title for word in ("中国人民银行", "人民银行")):
        return "央行"
    if "央行" in title and not any(word in title for word in _FOREIGN_CB):
        return "央行"
    for name, words in _ORGS:
        if name == "央行":
            continue
        if any(word in title for word in words):
            return name
    return ""


def _day(text: str | None) -> str:
    raw = str(text or "")[:10]
    try:
        datetime.strptime(raw, "%Y-%m-%d")
    except ValueError:
        return ""
    return raw


def select_official(items: list[dict], now: datetime, days: int = _DAYS, limit: int = 8) -> list[dict]:
    """留下近 days 天、标题里能认出官方机构的条目，新的在前，标题去重。"""
    cutoff = now - timedelta(days=days)
    seen: set[str] = set()
    kept: list[dict] = []
    for row in items or []:
        title = str(row.get("title") or "").strip()
        who = _who(title)
        day = _day(row.get("time"))
        if not title or not who or not day or title in seen:
            continue
        when = datetime.strptime(day, "%Y-%m-%d")
        if when < cutoff.replace(tzinfo=None) or when > (now.replace(tzinfo=None) + timedelta(days=1)):
            continue
        seen.add(title)
        kept.append({
            "kind": "official",
            "title": title,
            "url": str(row.get("url") or ""),
            "source_name": who,
            "extra": day[5:],
            "time": day,
        })
    kept.sort(key=lambda row: row["time"], reverse=True)
    return _mix(kept, limit)


def _mix(rows: list[dict], limit: int) -> list[dict]:
    """同一天的稿子很多时，五个机构轮着取，避免一整栏都是同一家。"""
    buckets: dict[str, list[dict]] = {}
    for row in rows:
        buckets.setdefault(row["source_name"], []).append(row)
    order = [name for name, _words in _ORGS]
    out: list[dict] = []
    while len(out) < limit and any(buckets.get(name) for name in order):
        for name in order:
            bucket = buckets.get(name) or []
            if bucket and len(out) < limit:
                out.append(bucket.pop(0))
    return out


def build_official(limit: int = 8, now: datetime | None = None) -> dict:
    from app.services.news import fetch_search_news

    limit = max(1, min(int(limit), 20))
    now = now or datetime.now(_ZONE)
    pool: list[dict] = []
    errors: list[str] = []

    def one(keyword: str) -> list[dict]:
        return fetch_search_news(keyword, 8)

    with ThreadPoolExecutor(max_workers=len(_QUERIES)) as pool_exec:
        futures = [pool_exec.submit(one, keyword) for keyword in _QUERIES]
        for fut in as_completed(futures):
            try:
                pool.extend(fut.result() or [])
            except Exception as exc:  # noqa: BLE001 - 单路失败继续
                errors.append(str(exc).strip() or type(exc).__name__)
    items = select_official(pool, now, limit=limit)
    return {
        "status": "ok",
        "note": "证监会、交易所、央行、统计局的标题，近 20 天。",
        "count": len(items),
        "partial": bool(errors),
        "errors": errors,
        "generated_at": now.strftime("%Y-%m-%d %H:%M"),
        "items": items,
    }


def _code(ts_code: str) -> str:
    return str(ts_code or "").split(".")[0]


def _search_rows(keyword: str, label: str, ts_code: str, must: str, now: datetime, keep: int = 3) -> list[dict]:
    """用关键词搜新闻，标题里要出现 must，并且落在近 20 天。"""
    from app.services.news import fetch_search_news

    keyword = str(keyword or "").strip()
    if not keyword or not must:
        return []
    try:
        rows = fetch_search_news(keyword, 8)
    except Exception:
        return []
    cutoff = (now.replace(tzinfo=None) if now.tzinfo else now) - timedelta(days=_DAYS)
    out: list[dict] = []
    seen: set[str] = set()
    for row in rows or []:
        title = str(row.get("title") or "").strip()
        day = _day(row.get("time"))
        if not title or must not in title or title in seen or not day:
            continue
        if datetime.strptime(day, "%Y-%m-%d") < cutoff:
            continue
        seen.add(title)
        out.append({
            "kind": "hold",
            "title": title,
            "url": str(row.get("url") or ""),
            "source_name": label,
            "extra": day[5:],
            "time": day,
            "ts_code": ts_code,
            "channel": "search",
        })
        if len(out) >= keep:
            break
    return out


def build_holding(held: list[dict], limit: int = 12, now: datetime | None = None) -> dict:
    """held 是 {ts_code, name, sector?}。公告之外，再用个股名和板块名各搜一轮。"""
    from app.services import announcements as ann
    from app.services.news import fetch_announcements
    from app.tools.stock import resolve_stock

    limit = max(1, min(int(limit), 30))
    names = [str(row.get("name") or "").strip() for row in held if str(row.get("name") or "").strip()]
    now = now or datetime.now(_ZONE)

    def one(row: dict) -> list[dict]:
        code = str(row.get("ts_code") or "").strip()
        name = str(row.get("name") or "").strip() or code
        stock = resolve_stock(code) if code else None
        if stock is None:
            return []
        enriched = ann.enrich(stock.ts_code, fetch_announcements(stock, 8))
        out = []
        for item in enriched[-3:]:
            published = str(item.get("published_at") or "")
            out.append({
                "kind": "hold",
                "title": item.get("title") or "",
                "url": item.get("url") or "",
                "source_name": f"{name} {_code(stock.ts_code)}".strip(),
                "extra": published[5:10],
                "time": published[:19],
                "ts_code": stock.ts_code,
                "channel": "notice",
            })
        out.extend(_search_rows(name, f"{name} · 个股", stock.ts_code, name, now))
        sector = str(row.get("sector") or "").strip()
        if sector and sector not in {name, "其他"}:
            out.extend(_search_rows(sector, f"{name} · {sector}", stock.ts_code, sector, now))
        return out

    buckets: dict[str, list[dict]] = {}
    errors: list[str] = []
    order = [str(row.get("ts_code") or "") for row in held if str(row.get("ts_code") or "")]
    names_of = {str(row.get("ts_code") or ""): str(row.get("name") or "").strip() for row in held}
    if held:
        with ThreadPoolExecutor(max_workers=min(6, len(held))) as pool_exec:
            futures = {pool_exec.submit(one, row): str(row.get("ts_code") or "") for row in held[:12]}
            for fut in as_completed(futures):
                code = futures[fut]
                try:
                    buckets[code] = fut.result() or []
                except Exception as exc:  # noqa: BLE001
                    errors.append(str(exc).strip() or type(exc).__name__)
                    buckets[code] = []
    for code, rows in buckets.items():
        name = names_of.get(code) or ""
        own = [row for row in rows if name and name in f"{row.get('title') or ''}{row.get('source_name') or ''}"]
        rest = [row for row in rows if row not in own]
        own.sort(key=lambda row: row.get("time") or "", reverse=True)
        rest.sort(key=lambda row: row.get("time") or "", reverse=True)
        buckets[code] = own + rest
    seen: set[str] = set()
    picked: list[dict] = []
    cursors = {code: 0 for code in order}
    while len(picked) < limit:
        moved = False
        for code in order:
            rows = buckets.get(code) or []
            while cursors[code] < len(rows):
                row = rows[cursors[code]]
                cursors[code] += 1
                title = row.get("title") or ""
                if not title or title in seen:
                    continue
                seen.add(title)
                row.pop("channel", None)
                picked.append(row)
                moved = True
                break
            if len(picked) >= limit:
                break
        if not moved:
            break
    items = picked
    return {
        "status": "ok",
        "note": "持仓的交易所公告，加上用股票名和所属板块搜到的新闻。",
        "names": names,
        "count": len(items),
        "partial": bool(errors),
        "errors": errors,
        "generated_at": now.strftime("%Y-%m-%d %H:%M"),
        "items": items,
    }


def holding_for_user(codes: str = "") -> dict:
    """codes 形如 603986.SH:兆易创新,002428.SZ:云南锗业。有这份名单就用它，否则用当前登录用户的持仓。"""
    picked = _held_from_codes(codes)
    if picked:
        _attach_sectors(picked)
        return build_holding(picked)
    from app.services.holdings_calc import positions
    from app.services.holdings_store import get_store

    book, _notes = positions(get_store().trades())
    held = [
        {"ts_code": row["ts_code"], "name": row["name"]}
        for row in book.values()
        if row.get("qty")
    ]
    _attach_sectors(held)
    return build_holding(held)


def _held_from_codes(raw: str) -> list[dict]:
    out: list[dict] = []
    seen = set()
    for part in (raw or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        code, _, name = part.partition(":")
        code = code.strip().upper()
        if not code or code in seen:
            continue
        seen.add(code)
        out.append({"ts_code": code, "name": name.strip() or code})
    return out


def _attach_sectors(held: list[dict]) -> None:
    """所属板块用持仓页同一套：先对市场页跟踪的板块，对不上就用申万行业。"""
    try:
        from datetime import date

        from app.services.holdings_data import Data

        data = Data(date.today())
    except Exception:
        return
    for row in held:
        try:
            row["sector"] = str((data.sector(row["ts_code"]) or {}).get("name") or "")
        except Exception:
            row["sector"] = ""
