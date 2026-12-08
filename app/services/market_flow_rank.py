"""全市场东财个股净流入 / 净流出排行。

按 trade_date 拉 moneyflow_dc 全日截面（非逐票扫），多日窗口对 net_amount 求和。
口径与个股资金流一致：net_amount 单位为万元，对外用亿元。不要把净流入叫做主力。
"""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from app import config
from app.services import market_tape as tape
from app.tools import cache

_ZONE = ZoneInfo("Asia/Shanghai")
_DC_FIELDS = "trade_date,ts_code,name,pct_change,close,net_amount,net_amount_rate"
_ALLOWED_DAYS = (1, 3, 5, 10, 20, 60)
# 单日时多看几日，避免今日东财尚未落库时返回空榜。
_LOOKBACK_PAD = 5


def rank(
    *,
    days: int = 1,
    side: str = "both",
    limit: int = 10,
    today: date | None = None,
) -> dict:
    days = _clamp_days(days)
    limit = max(1, min(int(limit or 10), 50))
    side = (side or "both").strip().lower()
    if side not in ("in", "out", "both"):
        raise ValueError("side 必须是 in、out 或 both")

    day = today or datetime.now(_ZONE).date()
    cache_key = f"market_flow_rank:{days}:{side}:{limit}:{day.isoformat()}"
    hit = cache.get(cache_key)
    if isinstance(hit, dict) and hit.get("status") == "ok":
        return hit

    trade_days, loaded, as_of = _load_window(day, days)
    if not trade_days:
        return {
            "status": "ok",
            "days": days,
            "side": side,
            "limit": limit,
            "as_of": "",
            "trade_days": [],
            "inflow": [],
            "outflow": [],
            "items": [],
        }

    totals: dict[str, float] = {}
    meta: dict[str, dict] = {}
    for trade_date, rows in zip(trade_days, loaded):
        for row in rows or []:
            code = str(row.get("ts_code") or "").strip()
            if not code:
                continue
            net = tape.num(row.get("net_amount"))
            if net is None:
                continue
            totals[code] = totals.get(code, 0.0) + float(net)
            if trade_date == as_of or code not in meta:
                meta[code] = {
                    "ts_code": code,
                    "name": str(row.get("name") or ""),
                    "close": tape.num(row.get("close")),
                    "pct_change": tape.num(row.get("pct_change")),
                    "net_amount_rate": tape.num(row.get("net_amount_rate")),
                }

    ranked = sorted(totals.items(), key=lambda item: item[1], reverse=True)
    # 流入只取净额>0，流出只取净额<0，避免「流出榜」出现正净流入。
    inflow = [
        _item(code, net, meta.get(code) or {})
        for code, net in ranked
        if net > 0
    ][:limit]
    outflow = [
        _item(code, net, meta.get(code) or {})
        for code, net in reversed(ranked)
        if net < 0
    ][:limit]

    if side == "in":
        items = inflow
    elif side == "out":
        items = outflow
    else:
        items = []

    payload = {
        "status": "ok",
        "days": days,
        "side": side,
        "limit": limit,
        "as_of": as_of,
        "trade_days": trade_days,
        "inflow": inflow if side in ("in", "both") else [],
        "outflow": outflow if side in ("out", "both") else [],
        "items": items,
        "note": "东财 moneyflow_dc 净额；不要把净流入叫做主力。",
    }
    cache.set(cache_key, payload, config.CACHE_TTL.get("market", 300))
    return payload


def reply_slice(*, days: int = 1, side: str = "both", limit: int = 10) -> dict:
    """大盘追问分片：facts + 人话摘要。"""
    body = rank(days=days, side=side, limit=limit)
    facts = []
    blocks = []
    as_of = body.get("as_of") or ""
    window = f"近{body.get('days') or days}个交易日" if (body.get("days") or days) > 1 else f"{as_of or '当日'}"

    if body.get("inflow"):
        line = _fmt_list("东财净流入", window, body["inflow"])
        facts.append({
            "id": "mk.flow.in",
            "label": "东财净流入榜",
            "group": "资金榜",
            "text": line,
            "value": None,
            "unit": "",
        })
        blocks.append({"title": "净流入 Top", "side": "in", "items": body["inflow"], "text": line})

    if body.get("outflow"):
        line = _fmt_list("东财净流出", window, body["outflow"])
        facts.append({
            "id": "mk.flow.out",
            "label": "东财净流出榜",
            "group": "资金榜",
            "text": line,
            "value": None,
            "unit": "",
        })
        blocks.append({"title": "净流出 Top", "side": "out", "items": body["outflow"], "text": line})

    text = "；".join(f["text"] for f in facts) if facts else "暂无东财个股资金榜数据"
    return {
        "part": "topflow",
        "dimension": "market",
        "source": "market_flow_rank",
        "title": "个股资金榜",
        "as_of": as_of,
        "days": body.get("days"),
        "side": body.get("side"),
        "facts": facts,
        "blocks": blocks,
        "text": text,
        "inflow": body.get("inflow") or [],
        "outflow": body.get("outflow") or [],
        "note": body.get("note") or "",
    }


def _load_window(day: date, days: int) -> tuple[list[str], list[list], str]:
    """取以最近有数据交易日为终点的窗口；单日会回退到上一有数日。"""
    lookback = days + _LOOKBACK_PAD
    candidates = tape.open_dates(day, lookback)
    if not candidates:
        return [], [], ""

    loaded = tape._parallel(
        candidates,
        lambda d: tape.cached(
            f"dcflow:{d}",
            lambda trade_date=d: tape.pro().moneyflow_dc(trade_date=trade_date, fields=_DC_FIELDS),
        ),
    )

    last_idx = None
    for i in range(len(loaded) - 1, -1, -1):
        if loaded[i]:
            last_idx = i
            break
    if last_idx is None:
        return [], [], ""

    start = max(0, last_idx - days + 1)
    trade_days = candidates[start : last_idx + 1]
    rows = loaded[start : last_idx + 1]
    return trade_days, rows, candidates[last_idx]


def _item(code: str, net_wan: float, info: dict) -> dict:
    yi = round(float(net_wan) / 10000.0, 2)
    return {
        "ts_code": code,
        "name": info.get("name") or "",
        "close": info.get("close"),
        "pct_change": info.get("pct_change"),
        "net_amount": float(net_wan),
        "net_amount_yi": yi,
        "net_amount_rate": info.get("net_amount_rate"),
    }


def _fmt_list(title: str, window: str, items: list[dict]) -> str:
    bits = []
    for i, row in enumerate(items, 1):
        name = row.get("name") or row.get("ts_code") or ""
        code = row.get("ts_code") or ""
        yi = float(row.get("net_amount_yi") or 0)
        piece = f"{i}.{name}({code}) {yi:+.2f}亿"
        pct = row.get("pct_change")
        if pct is not None:
            piece += f" 涨跌{float(pct):+.2f}%"
        bits.append(piece)
    return f"{window}{title} Top{len(items)}：" + "；".join(bits)


def _clamp_days(days: int) -> int:
    try:
        value = int(days)
    except (TypeError, ValueError):
        value = 1
    if value in _ALLOWED_DAYS:
        return value
    return min(_ALLOWED_DAYS, key=lambda item: abs(item - max(1, value)))
