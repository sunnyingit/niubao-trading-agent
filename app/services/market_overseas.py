"""市场页「外盘」：美股隔夜指数 + 韩股（KOSPI / 龙头）。

主源东财全球行情；断连时用腾讯行情补齐（费城半导体退化为 SOXX ETF）。
"""

from __future__ import annotations

import json
import re
import time
import urllib.request
from datetime import datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

from app.tools import cache

_ZONE = ZoneInfo("Asia/Shanghai")
_FIELDS = "f12,f13,f14,f2,f3,f4,f152"
_HOSTS = (
    "https://push2his.eastmoney.com/api/qt/ulist.np/get",
    "https://82.push2.eastmoney.com/api/qt/ulist.np/get",
    "https://push2.eastmoney.com/api/qt/ulist.np/get",
)
_TX_LINE = re.compile(r'v_([^=]+)="([^"]*)"')
TTL = 60
STALE = 3600
FAIL_COOLDOWN = 20

# (secid, group, name, tencent_symbol)
_WATCH = (
    ("100.SPX", "us", "标普 500", "s_us.INX"),
    ("100.NDX", "us", "纳斯达克", "s_usIXIC"),
    ("251.SOX", "us", "费城半导体", "s_usSOXX"),
    ("100.KS11", "kr", "KOSPI", ""),  # 腾讯无稳定码，靠东财
    ("177.000660", "kr", "SK 海力士", "kr000660"),
    ("177.005930", "kr", "三星电子", "kr005930"),
    # 美股科技龙头：可在市场页勾选分钟跟踪
    ("105.NVDA", "tech", "英伟达", "s_usNVDA"),
    ("105.AAPL", "tech", "苹果", "s_usAAPL"),
    ("105.MSFT", "tech", "微软", "s_usMSFT"),
    ("105.TSM", "tech", "台积电", "s_usTSM"),
    ("105.AMD", "tech", "AMD", "s_usAMD"),
    ("105.META", "tech", "Meta", "s_usMETA"),
)


def _num(v):
    if v is None or v == "-" or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _kr_session(now: datetime) -> tuple[str, str]:
    """韩股相对北京时间：约 08:00–14:30 为盘中。"""
    if now.weekday() >= 5:
        return "closed", "休市"
    hm = now.hour * 60 + now.minute
    if 8 * 60 <= hm < 14 * 60 + 30:
        return "live", f"{now:%H:%M} 实时"
    if hm < 8 * 60:
        return "pre", "未开盘"
    return "closed", "已收盘"


def _us_as_of(now: datetime) -> str:
    """美股在北京约 04–05 点收盘；白天展示为上一交易日收盘。"""
    day = now.date()
    if now.hour < 5:
        day = day - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return f"{day.month:02d}-{day.day:02d} 收盘"


def _http_json(url: str, timeout: float = 5.0) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
            "Referer": "https://quote.eastmoney.com/",
            "Accept": "application/json,text/plain,*/*",
            "Connection": "close",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _is_network_fail(exc: BaseException) -> bool:
    text = f"{type(exc).__name__} {exc}".lower()
    return any(
        tip in text
        for tip in (
            "remote end closed",
            "connection reset",
            "timed out",
            "timeout",
            "temporarily unavailable",
            "nodename nor servname",
            "name or service not known",
            "network is unreachable",
            "connection refused",
        )
    )


def _scale_em(v):
    """无 fltt 时东财整数价/涨跌通常 ×100。"""
    n = _num(v)
    if n is None:
        return None
    if abs(n) >= 100 and float(n).is_integer():
        return n / 100.0
    return n


def _fetch_eastmoney_one(secid: str) -> dict | None:
    """ulist 挂了时，用单票 stock/get 兜底。"""
    host = "https://push2his.eastmoney.com/api/qt/stock/get"
    url = f"{host}?secid={secid}&fields=f57,f58,f43,f169,f170,f60"
    try:
        data = ((_http_json(url) or {}).get("data") or {})
    except Exception:
        return None
    code = str(data.get("f57") or secid.split(".", 1)[-1])
    if not code:
        return None
    pct = _scale_em(data.get("f170"))
    price = _scale_em(data.get("f43"))
    if pct is None and price is None:
        return None
    return {
        "f12": code,
        "f13": int(secid.split(".", 1)[0]) if secid.split(".", 1)[0].isdigit() else None,
        "f14": data.get("f58") or code,
        "f2": price,
        "f3": pct,
        "f4": _scale_em(data.get("f169")),
    }


def _fetch_eastmoney(secids: str) -> list[dict]:
    key = f"market_overseas:em:{secids}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    if cache.get(key + ":fail") is not None:
        stale = cache.get(key + ":stale")
        if stale is not None:
            return stale

    params = f"fltt=2&fields={_FIELDS}&secids={secids}"
    last_error: Exception | None = None
    network_down = False
    # 东财偶发直接掐连接：少试几次，尽快交给腾讯补源，避免市场页卡在「正在取」。
    for host in _HOSTS:
        try:
            body = _http_json(f"{host}?{params}", timeout=4.0)
            rows = ((body or {}).get("data") or {}).get("diff") or []
            if rows:
                cache.set(key, rows, TTL)
                cache.set(key + ":stale", rows, STALE)
                return rows
            last_error = RuntimeError("外盘没有返回行情")
        except Exception as exc:
            last_error = exc
            if _is_network_fail(exc):
                network_down = True
                break
        time.sleep(0.2)

    # 网络挂了就别逐票拖时间；空响应才尝试单票兜底。
    if not network_down:
        singles: list[dict] = []
        for secid in secids.split(",")[:8]:
            row = _fetch_eastmoney_one(secid.strip())
            if row:
                singles.append(row)
            time.sleep(0.12)
        if singles:
            cache.set(key, singles, TTL)
            cache.set(key + ":stale", singles, STALE)
            return singles

    cache.set(key + ":fail", True, FAIL_COOLDOWN)
    stale = cache.get(key + ":stale")
    if stale is not None:
        return stale
    raise last_error or RuntimeError("外盘东财没取到")


def _parse_tencent(text: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for symbol, body in _TX_LINE.findall(text or ""):
        if body in ("", "1"):
            continue
        parts = body.split("~")
        if len(parts) < 6:
            continue
        price = _num(parts[3])
        # 简码 s_* ：现价、涨跌额、涨跌幅
        if symbol.startswith("s_"):
            change, pct = _num(parts[4]), _num(parts[5])
        else:
            prev = _num(parts[4])
            if price is None or prev is None or prev == 0:
                continue
            change = round(price - prev, 4)
            pct = round((price / prev - 1) * 100, 2)
        if price is None and pct is None:
            continue
        out[symbol] = {"price": price, "pct": pct, "change": change}
    return out


def _fetch_tencent(symbols: list[str]) -> dict[str, dict]:
    wanted = [s for s in symbols if s]
    if not wanted:
        return {}
    key = "market_overseas:tx:" + ",".join(wanted)
    cached = cache.get(key)
    if cached is not None:
        return cached
    try:
        req = urllib.request.Request(
            "http://qt.gtimg.cn/q=" + ",".join(wanted),
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            text = resp.read().decode("gbk", "replace")
        parsed = _parse_tencent(text)
        if parsed:
            cache.set(key, parsed, TTL)
            cache.set(key + ":stale", parsed, STALE)
            return parsed
    except Exception:
        stale = cache.get(key + ":stale")
        if stale is not None:
            return stale
    return {}


def _index_em(rows: list[dict]) -> dict[str, dict]:
    by: dict[str, dict] = {}
    for raw in rows:
        code = str(raw.get("f12") or "")
        mkt = raw.get("f13")
        if not code:
            continue
        by[code] = raw
        if mkt is not None:
            by[f"{mkt}.{code}"] = raw
    return by


def _row(meta: tuple, em: dict, tx: dict, now: datetime) -> dict:
    secid, group, name, tx_sym = meta
    code = secid.split(".", 1)[-1]
    raw = em.get(code) or em.get(secid) or {}
    pct = _num(raw.get("f3"))
    price = _num(raw.get("f2"))
    change = _num(raw.get("f4"))
    source = "eastmoney" if (pct is not None or price is not None) else ""
    note = ""

    if pct is None and tx_sym:
        hit = tx.get(tx_sym) or {}
        if hit:
            pct = hit.get("pct")
            price = hit.get("price") if price is None else price
            change = hit.get("change") if change is None else change
            source = "tencent"
            if code == "SOX":
                note = "SOXX ETF 近似"
                name = "费城半导体"

    if group == "hk":
        state, as_of = _hk_as_of(now)
    elif group in ("us", "tech"):
        as_of = _us_as_of(now)
        state = "closed"
    else:
        state, as_of = _kr_session(now)

    return {
        "secid": secid,
        "code": code,
        "name": name,
        "group": group,
        "price": price,
        "pct": None if pct is None else round(pct, 2),
        "change": change,
        "as_of": as_of + (f" · {note}" if note else ""),
        "state": state,
        "source": source,
        "ok": pct is not None or price is not None,
    }


def _fill_kospi_tushare(kr_items: list[dict], errors: list[str]) -> None:
    """东财/腾讯都没有 KOSPI 时，用 tushare 全球指数日线兜底（可能滞后）。"""
    target = next((row for row in kr_items if row.get("code") == "KS11" and not row.get("ok")), None)
    if target is None:
        return
    try:
        from app.services.market_tape import _pro, _ymd
        from datetime import date

        end = date.today()
        start = end - timedelta(days=14)
        df = _pro().index_global(ts_code="KS11", start_date=_ymd(start), end_date=_ymd(end))
        if df is None or getattr(df, "empty", True):
            return
        row = df.sort_values("trade_date").iloc[-1]
        pct = _num(row.get("pct_chg"))
        close = _num(row.get("close"))
        if pct is None and close is None:
            return
        day = str(row.get("trade_date") or "")
        as_of = f"{day[4:6]}-{day[6:8]} 收盘" if len(day) == 8 else "日线"
        target.update({
            "price": close,
            "pct": None if pct is None else round(pct, 2),
            "change": _num(row.get("change")),
            "as_of": as_of + " · tushare",
            "source": "tushare",
            "ok": True,
        })
    except Exception as exc:
        errors.append(f"KOSPI tushare: {exc}")


# 搜索建议里允许加入外盘面板的类型（东财 Suggest 的 Classify / SecurityTypeName）。
_SEARCH_OK = {
    "UsStock", "KRX", "NDI", "NASDAQ", "NYSE", "AMEX", "HK",  # 常见 Classify
}
_SEARCH_OK_NAME = {"美股", "韩股", "指数", "港股"}


# 东财列表经常不给港股。这些用腾讯行情补现价。
_QUOTE_TX = {
    "100.HSI": "hkHSI",
    "124.HSTECH": "hkHSTECH",
    "116.00700": "hk00700",
    "100.DJI": "s_usDJI",
}
# 东财 K 线没有的，用腾讯日 K / 周 K。字段是日期、开、收、高、低、量。
_KLINE_TX = {
    "100.SPX": "us.INX",
    "100.NDX": "us.IXIC",
    "100.DJI": "us.DJI",
    "105.NVDA": "usNVDA",
    "100.HSI": "hkHSI",
    "124.HSTECH": "hkHSTECH",
    "116.00700": "hk00700",
}
_HK = {"100.HSI", "124.HSTECH", "116.00700"}


def _hk_as_of(now: datetime) -> tuple[str, str]:
    """港股和北京时间同一时区：上午 9:30–12:00，下午 13:00–16:00。"""
    if now.weekday() >= 5:
        return "closed", "休市"
    hm = now.hour * 60 + now.minute
    if (9 * 60 + 30) <= hm < 12 * 60 or 13 * 60 <= hm < 16 * 60:
        return "live", f"{now:%H:%M} 实时"
    if hm < 9 * 60 + 30:
        return "pre", "未开盘"
    return "closed", "已收盘"


def _hk_tx(secid: str) -> str:
    """116.09988 → hk09988。港股代码不满 5 位时补零。"""
    market, _, code = secid.partition(".")
    if market == "116" and code.isdigit():
        return "hk" + code.zfill(5)
    return ""


# 商品、外汇不走美股简码。122.BTC 若套成 s_usBTC，会拿到一只 26 美元的比特币 ETF。
_COMMODITY_MKT = {"101", "102", "103", "109", "112", "113", "118", "122", "134", "142"}
# 新浪外盘期货：现价用 hf_，日线用主连代码。
_SINA_HF = {
    "101.GC00Y": "hf_GC",
    "101.SI00Y": "hf_SI",
    "122.BTC": "hf_BTC",
}
_SINA_GLOBAL = {
    "101.GC00Y": "GC",
    "101.SI00Y": "SI",
    "122.BTC": "BTC",
}
_SINA_NAME = {
    "101.GC00Y": "COMEX黄金",
    "101.SI00Y": "COMEX白银",
    "122.BTC": "比特币",
}


def _tx_symbol(secid: str, group: str) -> str:
    if secid in _QUOTE_TX:
        return _QUOTE_TX[secid]
    hk = _hk_tx(secid)
    if hk:
        return hk
    market = secid.split(".", 1)[0]
    if market in _COMMODITY_MKT:
        return ""
    code = secid.split(".", 1)[-1]
    if group == "kr":
        return f"kr{code}" if code.isdigit() else ""
    if group in ("us", "tech", "extra", "hk"):
        # 简码指数走特例；个股一般是 s_usCODE
        known = {item[0]: item[3] for item in _WATCH}
        if secid in known:
            return known[secid]
        if code.isalpha():
            return f"s_us{code}"
    return ""


def _group_of_mkt(mkt: str, classify: str = "", type_name: str = "") -> str:
    if mkt == "177" or classify == "KRX" or type_name == "韩股":
        return "kr"
    if mkt in {"100", "251"} or type_name == "指数" or classify == "NDI":
        return "us"
    if mkt == "105" or classify == "UsStock" or type_name == "美股":
        return "tech"
    return "extra"


def _parse_extra_secids(raw: str | list[str] | None) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, str):
        parts = raw.replace(";", ",").split(",")
    else:
        parts = list(raw)
    out: list[str] = []
    seen = set()
    for p in parts:
        secid = str(p or "").strip().upper()
        if not secid or "." not in secid or secid in seen:
            continue
        mkt, code = secid.split(".", 1)
        if not mkt.isdigit() or not code:
            continue
        seen.add(secid)
        out.append(secid)
    return out


def search(q: str, limit: int = 8, scope: str = "") -> list[dict]:
    """按代码/名称搜可加入的海外品种。scope=asset 时收黄金、原油这类全球资产。"""
    text = (q or "").strip()
    if not text:
        return []
    limit = max(1, min(int(limit or 8), 15))
    key = f"market_overseas:search:{scope}:{text}:{limit}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    url = (
        "https://searchapi.eastmoney.com/api/suggest/get"
        f"?input={quote(text)}&type=14&token=D43BF785C67F90015BB305A730791580&count=20"
    )
    try:
        body = _http_json(url)
    except Exception:
        return []
    rows = ((body or {}).get("QuotationCodeTable") or {}).get("Data") or []
    out: list[dict] = []
    seen = set()
    for raw in rows:
        code = str(raw.get("Code") or "").strip()
        mkt = str(raw.get("MktNum") or "").strip()
        name = str(raw.get("Name") or code).strip()
        classify = str(raw.get("Classify") or "")
        type_name = str(raw.get("SecurityTypeName") or "")
        if not code or not mkt.isdigit():
            continue
        if scope == "asset":
            if mkt not in _COMMODITY_MKT:
                continue
        elif classify not in _SEARCH_OK and type_name not in _SEARCH_OK_NAME and mkt not in {"100", "105", "177", "251"}:
            continue
        secid = str(raw.get("QuoteID") or f"{mkt}.{code}")
        if secid in seen:
            continue
        seen.add(secid)
        group = _group_of_mkt(mkt, classify, type_name)
        out.append({
            "secid": secid,
            "code": code,
            "name": name,
            "group": group,
            "market": type_name or classify or mkt,
        })
        if len(out) >= limit:
            break
    cache.set(key, out, 5 * 60)
    return out


def _extra_meta(secid: str, names: dict[str, str] | None = None) -> tuple:
    code = secid.split(".", 1)[-1]
    mkt = secid.split(".", 1)[0]
    group = "hk" if secid in _HK else _group_of_mkt(mkt)
    name = (names or {}).get(secid) or (names or {}).get(code) or code
    return (secid, group, name, _tx_symbol(secid, group))


def build(now: datetime | None = None, extra: str | list[str] | None = None, names: dict[str, str] | None = None) -> dict:
    now = now or datetime.now(_ZONE)
    if now.tzinfo is None:
        now = now.replace(tzinfo=_ZONE)
    else:
        now = now.astimezone(_ZONE)

    watch_ids = {item[0] for item in _WATCH}
    extra_metas = [_extra_meta(secid, names) for secid in _parse_extra_secids(extra) if secid not in watch_ids]
    fetch_list = list(_WATCH) + extra_metas

    secids = ",".join(item[0] for item in fetch_list)
    errors: list[str] = []
    em: dict[str, dict] = {}
    try:
        em = _index_em(_fetch_eastmoney(secids))
    except Exception as exc:
        # 对用户只提示可恢复，不把底层断连原文甩到卡片上
        if _is_network_fail(exc):
            errors.append("东财外盘暂时连不上，已改用备用源")
        else:
            errors.append("东财外盘这一轮没取全")

    need_tx = []
    for secid, _group, _name, tx_sym in fetch_list:
        code = secid.split(".", 1)[-1]
        if tx_sym and not (em.get(code) or em.get(secid)):
            need_tx.append(tx_sym)
    # 东财整表失败时 em 为空，上面已收齐；再兜底一次防漏
    if not need_tx and errors:
        need_tx = [tx for *_rest, tx in fetch_list if tx]
    tx = _fetch_tencent(need_tx) if need_tx else {}
    if need_tx and not tx:
        errors.append("备用行情源也没有取到，请稍后点重试")

    # 默认三组只放内置清单；用户新加的一律进 extra，避免目录和自选搅在一起
    us = [_row(meta, em, tx, now) for meta in _WATCH if meta[1] == "us"]
    kr = [_row(meta, em, tx, now) for meta in _WATCH if meta[1] == "kr"]
    tech = [_row(meta, em, tx, now) for meta in _WATCH if meta[1] == "tech"]
    extra_rows = [_row(meta, em, tx, now) for meta in extra_metas]
    for row in extra_rows:
        raw = em.get(row["code"]) or em.get(row["secid"]) or {}
        if raw.get("f14"):
            row["name"] = str(raw["f14"])
    _fill_kospi_tushare(kr, errors)
    built = us + kr + tech + extra_rows
    _fill_sina_hf(built)
    ok_n = sum(1 for row in built if row.get("ok"))
    partial = bool(errors) or (0 < ok_n < len(built))
    status = "ok" if ok_n else "error"
    kr_state, _ = _kr_session(now)

    return {
        "status": status,
        "generated_at": now.strftime("%Y-%m-%d %H:%M"),
        "partial": partial,
        "errors": errors,
        "us": {
            "title": "美股",
            "subtitle": "隔夜收盘",
            "items": us,
        },
        "kr": {
            "title": "韩股",
            "subtitle": "盘中同步" if kr_state == "live" else "相对北京时间",
            "session": kr_state,
            "items": kr,
        },
        "tech": {
            "title": "科技股",
            "subtitle": "可跟踪",
            "items": tech,
        },
        "extra": {
            "title": "自选",
            "subtitle": "你加的",
            "items": extra_rows,
        },
        "note": "隔夜与海外情绪参考，不是买卖建议",
    }


_SECID = re.compile(r"^\d+\.[A-Za-z0-9]+$")


def _fill_sina_hf(rows: list[dict]) -> None:
    """东财没有黄金、白银、比特币现价时，用新浪外盘期货补。"""
    missing = [row for row in rows if not row.get("ok") and str(row.get("secid") or "").upper() in _SINA_HF]
    if not missing:
        return
    symbols = [_SINA_HF[str(row["secid"]).upper()] for row in missing]
    url = "https://hq.sinajs.cn/list=" + ",".join(symbols)
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            text = resp.read().decode("gbk", "replace")
    except Exception:
        return
    quotes: dict[str, dict] = {}
    for line in text.splitlines():
        if "hq_str_" not in line or '="' not in line:
            continue
        left, _, right = line.partition('="')
        sym = left.split("hq_str_")[-1].strip()
        parts = right.rstrip(";").strip().strip('"').split(",")
        if len(parts) < 8:
            continue
        price = _num(parts[0])
        prev = _num(parts[7])
        if price is None or price <= 0:
            continue
        change = None if not prev else price - prev
        pct = None if not prev else change / prev * 100
        quotes[sym] = {"price": price, "pct": pct, "change": change}
    for row in missing:
        hit = quotes.get(_SINA_HF[str(row["secid"]).upper()])
        if not hit:
            continue
        row["price"] = hit["price"]
        row["pct"] = None if hit["pct"] is None else round(hit["pct"], 2)
        row["change"] = None if hit["change"] is None else round(hit["change"], 4)
        row["source"] = "sina"
        row["ok"] = True


def _sina_global_kline(secid: str, period: str, limit: int) -> list[dict]:
    """COMEX 黄金、白银、比特币主连日线。东财这条经常是空的。"""
    symbol = _SINA_GLOBAL.get(secid)
    if not symbol:
        return []
    url = (
        "https://stock2.finance.sina.com.cn/futures/api/json.php/"
        "GlobalFuturesService.getGlobalFuturesDailyKLine?symbol=" + quote(symbol)
    )
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"},
        )
        with urllib.request.urlopen(req, timeout=12) as resp:
            rows = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return []
    if not isinstance(rows, list):
        return []
    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            items.append({
                "d": str(row.get("date") or "")[:10],
                "o": float(row.get("open")),
                "c": float(row.get("close")),
                "h": float(row.get("high")),
                "l": float(row.get("low")),
                "v": float(row.get("volume") or 0),
            })
        except (TypeError, ValueError):
            continue
    items = [row for row in items if len(row["d"]) == 10]
    if period == "week":
        items = _week_bars(items)
    return items[-limit:]


def kline(secid: str, period: str = "day", limit: int = 120) -> dict:
    """外盘日 K / 周 K。东财 K 线，给价格走势卡用。"""
    secid = str(secid or "").strip().upper()
    if not _SECID.match(secid):
        raise ValueError("secid 不对")
    period = "week" if period == "week" else "day"
    limit = max(20, min(int(limit or 120), 260))
    klt = "102" if period == "week" else "101"
    key = f"market_overseas:k:{secid}:{klt}:{limit}"
    cached = cache.get(key)
    if isinstance(cached, dict) and cached.get("items"):
        return cached
    url = (
        "https://push2his.eastmoney.com/api/qt/stock/kline/get"
        f"?secid={quote(secid)}&fields1=f1,f2,f3,f4,f5,f6"
        "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
        f"&klt={klt}&fqt=1&end=20500101&lmt={limit}"
    )
    items = []
    name = ""
    try:
        data = _http_json(url, timeout=8)
        body = (data or {}).get("data") or {}
        name = str(body.get("name") or "")
        for line in body.get("klines") or []:
            parts = str(line).split(",")
            if len(parts) < 6:
                continue
            try:
                items.append({
                    "d": parts[0],
                    "o": float(parts[1]),
                    "c": float(parts[2]),
                    "h": float(parts[3]),
                    "l": float(parts[4]),
                    "v": float(parts[5] or 0),
                })
            except ValueError:
                continue
    except Exception:
        items = []
    if len(items) < 20:
        alt = _tencent_kline(secid, period, limit)
        if len(alt) >= 20:
            items = alt
    if len(items) < 20:
        alt = _sina_us_kline(secid, period, limit)
        if len(alt) >= 2:
            items = alt
            if not name:
                name = secid.split(".", 1)[-1]
    if len(items) < 20:
        alt = _sina_global_kline(secid, period, limit)
        if len(alt) >= 20:
            items = alt
            if not name or name == secid:
                name = _SINA_NAME.get(secid, name)
    out = {
        "secid": secid,
        "name": name or secid,
        "period": period,
        "items": items,
        "last": None if len(items) < 2 else {
            "d": items[-1]["d"],
            "c": items[-1]["c"],
            "chg_pct": round((items[-1]["c"] / items[-2]["c"] - 1) * 100, 2) if items[-2]["c"] else None,
        },
    }
    if items:
        cache.set(key, out, 30 * 60)
    return out


def _tencent_kline(secid: str, period: str, limit: int) -> list[dict]:
    """腾讯日 K / 周 K。一行是日期、开盘、收盘、最高、最低、成交量。"""
    symbol = _KLINE_TX.get(secid) or _hk_tx(secid)
    if not symbol:
        return []
    kind = "week" if period == "week" else "day"
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={quote(symbol)},{kind},,,{limit},qfq"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return []
    node = ((data or {}).get("data") or {}).get(symbol) or {}
    rows = node.get("qfq" + kind) or node.get(kind) or []
    items = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            continue
        try:
            items.append({
                "d": str(row[0])[:10],
                "o": float(row[1]),
                "c": float(row[2]),
                "h": float(row[3]),
                "l": float(row[4]),
                "v": float(row[5] or 0) if len(row) > 5 else 0,
            })
        except (TypeError, ValueError):
            continue
    if period == "week" and len(items) < 20:
        daily = _tencent_kline(secid, "day", min(limit * 5, 800))
        if len(daily) >= 10:
            items = _week_bars(daily)
    return items[-limit:]


def _sina_us_kline(secid: str, period: str, limit: int) -> list[dict]:
    """美股个股日 K。东财这条经常被断开，新浪有完整日线，周 K 由日线并出来。"""
    market, _, code = secid.partition(".")
    if market != "105" or not code.isalpha():
        return []
    url = "https://stock.finance.sina.com.cn/usstock/api/json.php/US_MinKService.getDailyK?symbol=" + quote(code)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://stock.finance.sina.com.cn/"})
        with urllib.request.urlopen(req, timeout=12) as resp:
            rows = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return []
    if not isinstance(rows, list):
        return []
    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            items.append({
                "d": str(row.get("d") or "")[:10],
                "o": float(row.get("o")),
                "c": float(row.get("c")),
                "h": float(row.get("h")),
                "l": float(row.get("l")),
                "v": float(row.get("v") or 0),
            })
        except (TypeError, ValueError):
            continue
    items = [row for row in items if len(row["d"]) == 10]
    items.sort(key=lambda row: row["d"])
    if period == "week":
        items = _week_bars(items)
    return items[-limit:]


def _week_bars(items: list[dict]) -> list[dict]:
    """把日线收成周线：开盘取该周第一天，收盘取最后一天。"""
    from datetime import datetime

    order: list[str] = []
    buckets: dict[str, dict] = {}
    for bar in items:
        try:
            day = datetime.strptime(bar["d"], "%Y-%m-%d")
        except ValueError:
            continue
        year, week, _ = day.isocalendar()
        key = f"{year}-W{week:02d}"
        got = buckets.get(key)
        if got is None:
            buckets[key] = dict(bar)
            order.append(key)
            continue
        got["h"] = max(got["h"], bar["h"])
        got["l"] = min(got["l"], bar["l"])
        got["c"] = bar["c"]
        got["v"] = got["v"] + bar["v"]
        got["d"] = bar["d"]
    return [buckets[key] for key in order]
