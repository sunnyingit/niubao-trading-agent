"""K 线：日、周、月，带 5/20/60 均线。指数、ETF、个股都能取。

周线、月线由日线合成（开盘取第一天、最高最低取区间极值、收盘取最后一天），均线按合成后的收盘价算，
所以周线上的 MA20 是 20 周线。个股用前复权，指数和 ETF 用原值。
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from urllib.parse import quote
from urllib.request import Request, urlopen

from app.tools import cache
from app.tools.stock import resolve_stock

# 宽基指数和它最有名的 ETF（没有把握的不写）
INDEXES = [
    ("000001.SH", "上证指数", ""),
    ("399001.SZ", "深证成指", ""),
    ("000300.SH", "沪深300", "510300"),
    ("000016.SH", "上证50", "510050"),
    ("000905.SH", "中证500", "510500"),
    ("000852.SH", "中证1000", "512100"),
    ("399006.SZ", "创业板指", "159915"),
    ("000688.SH", "科创50", "588000"),
    ("000510.SH", "中证A500", ""),
]
PERIODS = ("day", "week", "month")
DEFAULT_LIMIT = {"day": 250, "week": 104, "month": 60}   # 一年的日线、两年的周线、五年的月线
HISTORY_DAYS = {"day": 1100, "week": 2300, "month": 4500}  # 多取一些，让 60 均线从图的开头就有
TTL = 30 * 60
MA_DAYS = (5, 20, 60)


def kind_of(code: str) -> str:
    """只看代码长相：沪市 000 开头、深市 399 开头、中证/申万/国证后缀的是指数，沪 5 开头、深 15/16 开头的是 ETF，.HK 是港股。"""
    num, _, market = code.partition(".")
    if market == "HK":
        return "hk"
    if code in {c for c, _, _ in INDEXES}:
        return "index"
    if market in ("CSI", "SI", "CNI", "MSCI", "CI"):
        return "index"
    if market == "SH" and num.startswith("000") or market == "SZ" and num.startswith("399"):
        return "index"
    if market == "SH" and num.startswith("5") or market == "SZ" and num.startswith(("15", "16")):
        return "etf"
    return "stock"


def _tencent_hk_bars(code: str, period: str) -> list[dict]:
    """港股日线走腾讯行情。tushare 的 hk_daily 每小时只能调一次，画走势不够用。"""
    symbol = "hk" + code.split(".", 1)[0].zfill(5)
    limit = {"day": 800, "week": 1400, "month": 2000}.get(period, 800)
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={quote(symbol)},day,,,{limit},qfq"
    try:
        req = Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"})
        with urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001 - 腾讯取不到时再退回 hk_daily
        return []
    node = ((data or {}).get("data") or {}).get(symbol) or {}
    rows = node.get("qfqday") or node.get("day") or []
    out = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            continue
        try:
            out.append({
                "d": str(row[0])[:10],
                "o": float(row[1]),
                "c": float(row[2]),
                "h": float(row[3]),
                "l": float(row[4]),
                "v": float(row[5] or 0) if len(row) > 5 else 0.0,
            })
        except (TypeError, ValueError):
            continue
    out.sort(key=lambda r: r["d"])
    return out


def _ymd(d) -> str:
    return str(d).replace("-", "")[:8]


def _iso(d) -> str:
    t = _ymd(d)
    return f"{t[:4]}-{t[4:6]}-{t[6:8]}"


def daily_bars(code: str, period: str) -> list[dict]:
    """升序的日线 [{d, o, h, l, c, v}]。"""
    key = f"kline:daily:{code}:{period}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    kind = kind_of(code)
    if kind == "hk":
        got = _tencent_hk_bars(code, period)
        if got:
            cache.set(key, got, TTL)
            return got
    from app.tools.tushare_client import get_pro

    pro = get_pro()
    end = datetime.now()
    start = (end - timedelta(days=HISTORY_DAYS[period])).strftime("%Y%m%d")
    stop = end.strftime("%Y%m%d")
    if kind == "index":
        frame = pro.index_daily(ts_code=code, start_date=start, end_date=stop)
    elif kind == "etf":
        frame = pro.fund_daily(ts_code=code, start_date=start, end_date=stop)
    elif kind == "hk":
        frame = pro.hk_daily(ts_code=code, start_date=start, end_date=stop)
    else:
        import tushare as ts

        frame = ts.pro_bar(ts_code=code, adj="qfq", start_date=start, end_date=stop, api=pro)
        if frame is None or getattr(frame, "empty", True):
            frame = pro.daily(ts_code=code, start_date=start, end_date=stop)
    rows = []
    if frame is not None and not getattr(frame, "empty", True):
        for rec in frame.to_dict(orient="records"):
            try:
                rows.append({"d": _iso(rec["trade_date"]), "o": float(rec["open"]), "h": float(rec["high"]), "l": float(rec["low"]), "c": float(rec["close"]), "v": float(rec.get("vol") or 0)})
            except (KeyError, TypeError, ValueError):
                continue
    rows.sort(key=lambda r: r["d"])
    if rows:
        cache.set(key, rows, TTL)
    return rows


def _bucket(day: str, period: str) -> str:
    d = date.fromisoformat(day)
    if period == "week":
        year, week, _ = d.isocalendar()
        return f"{year}-W{week:02d}"
    return day[:7]


def aggregate(bars: list[dict], period: str) -> list[dict]:
    if period == "day":
        return list(bars)
    out: list[dict] = []
    last_key = None
    for b in bars:
        key = _bucket(b["d"], period)
        if key != last_key:
            out.append({"d": b["d"], "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": b["v"]})
            last_key = key
        else:
            cur = out[-1]
            cur["d"], cur["c"] = b["d"], b["c"]      # 日期取这一周、这一月的最后一个交易日
            cur["h"], cur["l"] = max(cur["h"], b["h"]), min(cur["l"], b["l"])
            cur["v"] += b["v"]
    return out


def moving_average(closes: list[float], n: int) -> list[float | None]:
    out: list[float | None] = []
    total = 0.0
    for i, c in enumerate(closes):
        total += c
        if i >= n:
            total -= closes[i - n]
        out.append(round(total / n, 3) if i >= n - 1 else None)
    return out


def name_of(code: str) -> str:
    for c, name, _ in INDEXES:
        if c == code:
            return name
    if kind_of(code) not in ("stock", "hk"):
        for row in _index_pool():
            if row["ts_code"] == code:
                return row["name"]
        return code
    stock = resolve_stock(code)
    return stock.name if stock else code


def kline(code: str, period: str = "day", limit: int | None = None) -> dict:
    if period not in PERIODS:
        raise ValueError(f"period 要是 day、week、month 之一")
    limit = max(10, min(int(limit or DEFAULT_LIMIT[period]), 600))
    bars = aggregate(daily_bars(code, period), period)
    if not bars:
        raise LookupError(f"没有取到 {code} 的行情")
    closes = [b["c"] for b in bars]
    ma = {f"ma{n}": moving_average(closes, n)[-limit:] for n in MA_DAYS}
    shown = bars[-limit:]
    prev = bars[-2]["c"] if len(bars) > 1 else None
    last = bars[-1]
    return {
        "ts_code": code, "name": name_of(code), "kind": kind_of(code), "period": period, "count": len(shown),
        "items": shown, "ma": ma,
        "last": {"d": last["d"], "c": last["c"], "chg_pct": None if not prev else round((last["c"] / prev - 1) * 100, 2)},
    }


# ---------------------------------------------------------------- 搜索
SEARCH_LIMIT = 10
_A_SHARE = (".SH", ".SZ", ".BJ")


def _index_pool() -> list[dict]:
    """可以画图的指数和 ETF：宽基常用的排最前，其余来自 tushare 的指数和场内基金列表。"""
    cached = cache.get("kline:pool")
    if cached is not None:
        return cached
    pool = [{"ts_code": c, "name": n, "kind": "index", "full": ""} for c, n, _ in INDEXES]
    seen = {r["ts_code"] for r in pool}
    for _, name, etf in INDEXES:
        if etf:
            pool.append({"ts_code": f"{etf}.{'SH' if etf.startswith('5') else 'SZ'}", "name": f"{name}ETF", "kind": "etf", "full": ""})
            seen.add(pool[-1]["ts_code"])
    ok = True
    try:
        from app.tools.tushare_client import get_pro

        pro = get_pro()
        for market in ("SSE", "SZSE", "CSI"):
            frame = pro.index_basic(market=market, fields="ts_code,name,fullname")
            for rec in ([] if frame is None or getattr(frame, "empty", True) else frame.to_dict(orient="records")):
                code = str(rec.get("ts_code") or "")
                if code and code not in seen:
                    seen.add(code)
                    pool.append({"ts_code": code, "name": str(rec.get("name") or code), "kind": "index", "full": str(rec.get("fullname") or "")})
        frame = pro.fund_basic(market="E", status="L", fields="ts_code,name")
        for rec in ([] if frame is None or getattr(frame, "empty", True) else frame.to_dict(orient="records")):
            code = str(rec.get("ts_code") or "")
            if code and code not in seen:
                seen.add(code)
                pool.append({"ts_code": code, "name": str(rec.get("name") or code), "kind": "etf", "full": ""})
    except Exception:  # noqa: BLE001 - 取不到完整列表时，宽基这几个照样能搜
        ok = False
    cache.set("kline:pool", pool, 24 * 3600 if ok else 5 * 60)
    return pool


def _py_initial(ch: str) -> str:
    """汉字的拼音首字母。用 GBK 区位，不依赖第三方拼音库。"""
    if "A" <= ch <= "Z" or "a" <= ch <= "z":
        return ch.upper()
    try:
        raw = ch.encode("gbk")
    except UnicodeEncodeError:
        return ""
    if len(raw) < 2:
        return ""
    code = raw[0] * 256 + raw[1] - 65536
    bounds = (
        (-20319, "A"), (-20283, "B"), (-19775, "C"), (-19218, "D"), (-18710, "E"),
        (-18526, "F"), (-18239, "G"), (-17922, "H"), (-17417, "J"), (-16474, "K"),
        (-16212, "L"), (-15640, "M"), (-15165, "N"), (-14922, "O"), (-14914, "P"),
        (-14630, "Q"), (-14149, "R"), (-14090, "S"), (-13318, "T"), (-12838, "W"),
        (-12556, "X"), (-11847, "Y"), (-11055, "Z"),
    )
    if code < bounds[0][0] or code > -10247:
        return ""
    letter = "A"
    for start, nxt in bounds:
        if code < start:
            break
        letter = nxt
    return letter


def _initials(name: str) -> str:
    return "".join(_py_initial(ch) for ch in name)


def _in_order(query: str, name: str) -> bool:
    """查询里的字按顺序出现即可，中间可以隔开。"""
    if len(query) < 2:
        return False
    pos = 0
    for ch in name:
        if ch == query[pos]:
            pos += 1
            if pos == len(query):
                return True
    return False


def _explicit_hk(text: str) -> bool:
    """1 到 5 位数字、带 .HK，或写了港股，才把港股排到 A 股前面。"""
    raw = text.strip()
    upper = raw.upper()
    if ".HK" in upper or upper.endswith("HK"):
        return True
    if any(tok in raw for tok in ("港股", "港股通", "恒生")):
        return True
    return raw.isdigit() and len(raw) <= 5


def _stock_search(text: str, limit: int) -> list[dict]:
    """A 股和港股模糊搜索：名称开头、名称里包含、拼音首字母、字按顺序、代码里包含。默认 A 股在前。"""
    from app.tools.stock import _hk_stocks, _listed_stocks

    upper = text.upper()
    letters = text.isascii() and text.isalpha()
    digits = text.isdigit()
    hk_pad = text.zfill(5) if digits and len(text) <= 5 else ""
    prefer_hk = _explicit_hk(text)
    pools = []
    try:
        pools.append((False, _listed_stocks()))
    except Exception:  # noqa: BLE001 - 名单取不到时另一边仍可搜
        pass
    try:
        pools.append((True, _hk_stocks()))
    except Exception:  # noqa: BLE001
        pass
    ranked = []
    for is_hk, rows in pools:
        market_rank = 0 if is_hk == prefer_hk else 2
        for row in rows:
            code = str(row.get("ts_code") or "")
            if is_hk:
                if not code.endswith(".HK"):
                    continue
            elif not code.endswith(_A_SHARE):
                continue
            name = str(row.get("name") or "")
            symbol = str(row.get("symbol") or code.split(".")[0])
            initials = str(row.get("_ini") or "")
            if not initials:
                initials = _initials(name)
                row["_ini"] = initials
            if name.startswith(text) or symbol.startswith(text) or code.startswith(upper) or (hk_pad and symbol == hk_pad):
                rank = 0
            elif text in name:
                rank = 1 if name.endswith(text) else 2
            elif digits and text in symbol:
                rank = 1 if symbol.endswith(text) else 2
            elif letters and initials.startswith(upper):
                rank = 2
            elif letters and upper in initials:
                rank = 3
            elif _in_order(text, name):
                rank = 4
            else:
                continue
            ranked.append((rank, market_rank, len(name), code, row))
    ranked.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    return [{
        "ts_code": r["ts_code"], "name": r["name"], "kind": "hk" if str(r["ts_code"]).endswith(".HK") else "stock",
        "note": "港股" if str(r["ts_code"]).endswith(".HK") else (r.get("industry") or ""),
    } for _, _, _, _, r in ranked[:limit]]


def search(query: str, kind: str = "index", limit: int = SEARCH_LIMIT) -> list[dict]:
    """行情弹窗的搜索：kind=index 找指数和 ETF，kind=stock 找 A 股和港股。名称开头匹配的排前面，其次是名称包含、代码前缀。"""
    text = (query or "").strip()
    if not text:
        return []
    upper = text.upper()
    if kind == "stock":
        return _stock_search(text, limit)
    ranked = []
    for order, row in enumerate(_index_pool()):
        names = [row["name"]] + ([row["full"]] if row["full"] else [])
        code = row["ts_code"]
        if any(n.startswith(text) for n in names) or code.startswith(upper):
            rank = 0
        elif any(text in n for n in names) or upper in code:
            rank = 1
        else:
            continue
        ranked.append((rank, order, row))
    ranked.sort(key=lambda t: (t[0], t[1]))
    return [{"ts_code": r["ts_code"], "name": r["name"], "kind": r["kind"], "note": "ETF" if r["kind"] == "etf" else "指数"} for _, _, r in ranked[:limit]]
