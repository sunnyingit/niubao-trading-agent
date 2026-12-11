"""资金动向 · 热门股票。

资金名单都用已有口径，不另造数：
- 大单：近 2 个交易日，超大单净额 + 大单净额。单位万元，对外写成亿元
- 加速：今天的超大单 + 大单 + 中单，比前两个交易日的每天平均还多，或还少
- 连板加速：2 板及以上，今天的超大单加大单比前两个交易日的每天平均还多，或还少。不含北交所、ST
- V 型：前 3 个交易日每天收跌且累计至少跌 3%，当天至少涨 3%，成交额至少是这 3 天日均的 1.5 倍且不低于 1 亿元，当天超大单加大单净买进。不含北交所、ST
- 放量强吸：当天涨≥3%，成交额≥前 30 日日均 3 倍且≥1 亿元，当天超大单+大单净流入且净流入率≥3%。不含北交所、ST
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.services import market_sector, market_tape as tape

_ZONE = ZoneInfo("Asia/Shanghai")
_TOP = 20
_VEE_DROP = 3.0       # 前 3 日累计跌幅至少这么多（百分点）
_VEE_BOUNCE = 3.0     # 当天涨幅至少这么多（百分点）
_VEE_VOL = 1.5        # 当天成交额至少是前 3 日日均的这么多倍
_VEE_AMOUNT = 100_000 # 当天成交额下限，tushare daily.amount 单位是千元，10 万千元 = 1 亿元
_SURGE_PCT = 3.0      # 当天涨幅至少这么多（百分点）
_SURGE_VOL = 3.0      # 当天成交额至少是前 30 日日均的这么多倍
_SURGE_VOL_DAYS = 30  # 放量均线窗口
_SURGE_AMOUNT = 100_000  # 当天成交额下限，千元；1 亿元
_SURGE_RATE = 3.0     # 大资金净流入占成交额至少这么多（百分点）
_FLOW_FIELDS = "trade_date,ts_code,name,pct_change,close,buy_elg_amount,buy_lg_amount,buy_md_amount"


def card(today: date | None = None, sectors: list[str] | None = None) -> dict:
    day = today or datetime.now(_ZONE).date()
    book, days = _book(day)
    inflow, outflow = _rank(book, days)
    accel_in, accel_out = _accel(book, days)
    vee = _vee(book, days)
    surge = _surge(book, days, day)
    boards, board_day = _boards(day)
    board_in, board_out = _board_accel(boards, book, days, board_day)
    mvs = market_sector._circ_mv_map(days[-1]) if days else {}
    rows = inflow + outflow + accel_in + accel_out + vee + surge + board_in + board_out
    _fill_sectors(rows)
    _fill_streaks(rows)
    for row in rows:
        _stamp(row, book, days, mvs)
    dates = [item for item in (board_day, days[-1] if days else "") if item]
    return {
        "date": tape._iso(dates[0]) if dates else "",
        "flow_days": [tape._iso(item) for item in days[-2:]],
        "inflow": inflow,
        "outflow": outflow,
        "accel_in": accel_in,
        "accel_out": accel_out,
        "vee": vee,
        "surge": surge,
        "board_in": board_in,
        "board_out": board_out,
        "note": "大单榜的资金是超大单净额加大单净额。加速入和加速出再把中单净额加进去。放量强吸只要当天：涨≥3%、成交额≥前30日均3倍且≥1亿、超大单加大单净流入且净流入率≥3%。单位亿元。",
    }


def _leaders(day: date, names: list[str] | None = None) -> tuple[list[dict], str, str]:
    """names 是板块卡上正在展示的在攻名单。不传才自己现算，避免和左边对不上。

    第三项是状态：empty 今天没有在攻；missing 有板块但股票没取到；ok 取到了。
    """
    from app.services.market_page import _sector_boards, _sector_rows, bundle

    if names is None:
        parts = bundle(day)
        rising = _sector_boards(_sector_rows(parts.get("sectors") or {}, parts.get("catalysts"))).get("rising") or []
        names = [str(row.get("name") or "") for row in rising]
    picks = [{"name": name} for name in names if name and market_sector._meta(name)]
    if not picks:
        return [], "今天没有在攻的板块", "empty"

    def one(pick: dict) -> list[dict] | None:
        try:
            meta = market_sector._meta(pick["name"])
            if not meta:
                return []
            trade_day, board, members = market_sector._board_members(meta, day)
            leaders = market_sector._leaders(members, trade_day, limit=2)
            gainers = market_sector._gainers(board, members, trade_day, limit=2)
            rows = [_hot_head(head, pick["name"]) for head in leaders]
            seen = {row["ts_code"] for row in rows if row.get("ts_code")}
            for head in gainers:
                code = head.get("ts_code") or ""
                if code and code in seen:
                    for row in rows:
                        if row.get("ts_code") == code and "领涨" not in row["role"]:
                            row["role"] = (row["role"] + " · 领涨") if row["role"] else "领涨"
                    continue
                if code:
                    seen.add(code)
                item = _hot_head(head, pick["name"])
                item["role"] = "领涨"
                rows.append(item)
            return [row for row in rows if row.get("name")]
        except Exception:
            return None

    batches = tape._parallel(picks, one)
    if any(batch is None for batch in batches) and not any(batch for batch in batches):
        return [], "龙头名单没有取到", "missing"
    rows = [row for batch in batches for row in (batch or [])]
    if not rows:
        return [], "龙头名单没有取到", "missing"
    return rows, "在攻的每个板块，流通市值最大的两只，再加上当天领涨的两只", "ok"


def _hot_head(head: dict, sector: str) -> dict:
    return {
        "name": head.get("name") or "",
        "ts_code": head.get("ts_code") or "",
        "pct": head.get("pct"),
        "role": head.get("role") or "",
        "sector": sector,
        "label": "在攻",
    }


def _book(day: date) -> tuple[dict, list[str]]:
    """近若干有数的交易日。每天记下超大单+大单净额（万元）、收盘价和当天涨跌。"""
    # 资金榜用近端即可；放量强吸的 30 日成交额在 _surge 里另取
    candidates = tape.open_dates(day, 12)
    if not candidates:
        return {}, []
    loaded = tape._parallel(
        candidates,
        lambda trade_date: tape.cached(
            f"dcflowmid:{trade_date}",
            lambda d=trade_date: tape.pro().moneyflow_dc(trade_date=d, fields=_FLOW_FIELDS),
        ),
    )
    pairs = [(trade_date, rows) for trade_date, rows in zip(candidates, loaded) if rows]
    pairs = pairs[-6:]
    book: dict[str, dict] = {}
    for trade_date, rows in pairs:
        for row in rows or []:
            code = str(row.get("ts_code") or "").strip()
            name = str(row.get("name") or "")
            if not code or _st(name) or tape.board_limit(code) is None:
                continue
            elg, large = tape.num(row.get("buy_elg_amount")), tape.num(row.get("buy_lg_amount"))
            mid = tape.num(row.get("buy_md_amount"))
            if elg is None and large is None and mid is None:
                continue
            book.setdefault(code, {})[trade_date] = {
                "net": float(elg or 0) + float(large or 0),
                "mid": float(mid or 0),
                "close": tape.num(row.get("close")),
                "pct": tape.num(row.get("pct_change")),
                "name": name,
            }
    return book, [trade_date for trade_date, _rows in pairs]


def _rank(book: dict, days: list[str]) -> tuple[list[dict], list[dict]]:
    window = days[-2:]
    totals = []
    for code, slot in book.items():
        if not any(day in slot for day in window):
            continue
        net = sum(slot[day]["net"] for day in window if day in slot)
        latest = next((slot[day] for day in reversed(days) if day in slot), {})
        totals.append((code, net, latest))
    totals.sort(key=lambda item: item[1], reverse=True)
    inflow = [_flow_item(code, net, info) for code, net, info in totals if net > 0][:_TOP]
    outflow = [_flow_item(code, net, info) for code, net, info in reversed(totals) if net < 0][:_TOP]
    return inflow, outflow


def _wide(slot: dict) -> float:
    """加速入/出用的净额：超大单 + 大单 + 中单。"""
    return float(slot.get("net") or 0) + float(slot.get("mid") or 0)


def _accel(book: dict, days: list[str]) -> tuple[list[dict], list[dict]]:
    """今天的超大单+大单+中单，比前两个交易日的每天平均还多，算加速流入；还少，算加速流出。"""
    if len(days) < 2:
        return [], []
    today = days[-1]
    earlier = days[-3:-1] if len(days) >= 3 else days[:-1]
    faster_in, faster_out = [], []
    for code, slot in book.items():
        if today not in slot:
            continue
        now = _wide(slot[today])
        prev_vals = [_wide(slot[day]) for day in earlier if day in slot]
        if not prev_vals:
            continue
        prev = sum(prev_vals) / len(prev_vals)
        if now > 0 and now > prev:
            faster_in.append((code, now, slot[today]))
        elif now < 0 and now < prev:
            faster_out.append((code, now, slot[today]))
    faster_in.sort(key=lambda item: item[1], reverse=True)
    faster_out.sort(key=lambda item: item[1])
    return (
        [_flow_item(code, net, info, "wide") for code, net, info in faster_in[:_TOP]],
        [_flow_item(code, net, info, "wide") for code, net, info in faster_out[:_TOP]],
    )


def _vee(book: dict, days: list[str]) -> list[dict]:
    """前 3 日连跌、当天放量拉起。成交额不够时整榜为空，不让热门卡失败。"""
    if len(days) < 4:
        return []
    today = days[-1]
    prev = days[-4:-1]
    picked = []
    for code, slot in book.items():
        if today not in slot or any(day not in slot for day in prev):
            continue
        pcts = [slot[day].get("pct") for day in prev]
        bounce = slot[today].get("pct")
        if any(pct is None or pct >= 0 for pct in pcts):
            continue
        if sum(pcts) > -_VEE_DROP:
            continue
        if bounce is None or bounce < _VEE_BOUNCE:
            continue
        if float(slot[today].get("net") or 0) <= 0:
            continue
        picked.append(code)
    if not picked:
        return []
    amounts = _amounts(prev + [today])
    rows = []
    for code in picked:
        today_amt = (amounts.get(today) or {}).get(code)
        prev_amts = [(amounts.get(day) or {}).get(code) for day in prev]
        if today_amt is None or any(amt is None or amt <= 0 for amt in prev_amts):
            continue
        if today_amt < _VEE_AMOUNT:
            continue
        avg = sum(prev_amts) / len(prev_amts)
        if today_amt < _VEE_VOL * avg:
            continue
        info = book[code][today]
        item = _flow_item(code, info["net"], info)
        item["vol_x"] = round(today_amt / avg, 1)
        rows.append(item)
    rows.sort(key=lambda item: -(item.get("pct") if item.get("pct") is not None else -999))
    return rows[:_TOP]


def _surge(book: dict, days: list[str], asof: date | None = None) -> list[dict]:
    """当天涨≥3%、成交额≥前30日均3倍且≥1亿、超大单+大单净流入且净流入率≥3%。"""
    if not days:
        return []
    today = days[-1]
    # 资金簿通常只有近几天；成交额均线另取 30 个交易日
    prior = days[:-1][-_SURGE_VOL_DAYS:]
    if len(prior) < _SURGE_VOL_DAYS:
        opens = tape.open_dates(asof or datetime.now(_ZONE).date(), _SURGE_VOL_DAYS + 6)
        if today in opens:
            idx = opens.index(today)
            prior = opens[max(0, idx - _SURGE_VOL_DAYS):idx]
        else:
            prior = [d for d in opens if d < today][-_SURGE_VOL_DAYS:]
    if len(prior) < _SURGE_VOL_DAYS:
        return []
    amounts = _amounts(prior + [today])
    rows = []
    for code, slot in book.items():
        if today not in slot:
            continue
        info = slot[today]
        pct = info.get("pct")
        net = float(info.get("net") or 0)
        if pct is None or pct < _SURGE_PCT:
            continue
        if net <= 0:
            continue
        today_amt = (amounts.get(today) or {}).get(code)
        prev_amts = [(amounts.get(day) or {}).get(code) for day in prior]
        if today_amt is None or today_amt < _SURGE_AMOUNT:
            continue
        if any(amt is None or amt <= 0 for amt in prev_amts):
            continue
        avg = sum(prev_amts) / len(prev_amts)
        if today_amt < _SURGE_VOL * avg:
            continue
        # moneyflow_dc 净额单位万元；daily.amount 单位千元 → 净流入率 = 净额(元)/成交额(元)
        rate = net * 1000.0 / today_amt
        if rate < _SURGE_RATE:
            continue
        item = _flow_item(code, net, info)
        item["vol_x"] = round(today_amt / avg, 1)
        item["net_rate"] = round(rate, 2)
        rows.append(item)
    rows.sort(key=lambda item: (
        -(item.get("net_rate") if item.get("net_rate") is not None else -999),
        -(item.get("amount_yi") if item.get("amount_yi") is not None else -999),
        -(item.get("pct") if item.get("pct") is not None else -999),
    ))
    return rows[:_TOP]


def _amounts(days: list[str]) -> dict[str, dict[str, float]]:
    loaded = tape._parallel(days, _amount_day)
    out = {}
    for day, rows in zip(days, loaded):
        table = {}
        for row in rows or []:
            code = str(row.get("ts_code") or "").strip()
            amt = tape.num(row.get("amount"))
            if code and amt is not None:
                table[code] = float(amt)
        out[day] = table
    return out


def _amount_day(trade_date: str) -> list:
    try:
        return tape.cached(
            f"dailyamt:{trade_date}",
            lambda d=trade_date: tape.pro().daily(trade_date=d, fields="ts_code,amount"),
        ) or []
    except Exception:
        return []


def _fill_streaks(rows: list[dict]) -> None:
    """连涨、连跌：收盘比前一天高或低才往下数，和平板块同一套。"""
    codes = []
    seen = set()
    for row in rows:
        code = row.get("ts_code") or ""
        if not code or code in seen:
            continue
        seen.add(code)
        codes.append(code)
    found = {code: pair for code, pair in tape._parallel(codes, _close_streak)}
    for row in rows:
        up, down = found.get(row.get("ts_code") or "", (None, None))
        if up is None and down is None:
            continue
        row["up_days"] = up or 0
        row["down_days"] = down or 0


def _close_streak(code: str) -> tuple[str, tuple[int | None, int | None]]:
    end = datetime.now(_ZONE)
    stop = end.strftime("%Y%m%d")
    start = (end - timedelta(days=120)).strftime("%Y%m%d")
    try:
        rows = tape.cached(
            f"hotclose:{code}:{stop}",
            lambda c=code: tape.pro().daily(ts_code=c, start_date=start, end_date=stop, fields="trade_date,close"),
        )
    except Exception:
        return code, (None, None)
    closes = []
    for row in sorted(rows or [], key=lambda item: tape.ymd(item.get("trade_date"))):
        price = tape.num(row.get("close"))
        if price:
            closes.append((tape.ymd(row.get("trade_date")), price))
    if len(closes) < 2:
        return code, (None, None)
    return code, (market_sector.up_days(closes), market_sector.down_days(closes))


def _fill_sectors(rows: list[dict]) -> None:
    """没有板块的股票，用申万行业归到页面上的板块名。在攻龙头行已经带了板块，不覆盖。"""
    codes = []
    seen = set()
    for row in rows:
        code = row.get("ts_code") or ""
        if row.get("sector") or not code or code in seen:
            continue
        seen.add(code)
        codes.append(code)
    if not codes:
        return
    found = dict(tape._parallel(codes, _sector_of))
    for row in rows:
        if not row.get("sector"):
            row["sector"] = found.get(row.get("ts_code") or "") or ""


def _sector_of(code: str) -> tuple[str, str]:
    try:
        rows = tape.cached(f"holdind:{code}", lambda c=code: tape.pro().index_member_all(ts_code=c, is_new="Y"))
    except Exception:
        rows = []
    info = rows[0] if rows else {}
    l1, l2, l3 = (str(info.get(key) or "") for key in ("l1_name", "l2_name", "l3_name"))
    return code, market_sector.sector_for(l1, l2, l3) or l1


def _stamp(row: dict, book: dict, days: list[str], mvs: dict) -> None:
    slot = book.get(row.get("ts_code") or "") or {}
    wide = row.get("flow_basis") == "wide"

    def flow(n: int):
        if len(days) < n:
            return None
        picked = []
        for day in days[-n:]:
            if day not in slot:
                continue
            amount = slot[day]["net"]
            if wide:
                amount += float(slot[day].get("mid") or 0)
            picked.append(amount)
        if not picked:
            return None
        return round(sum(picked) / 10000.0, 2)
    latest = slot.get(days[-1]) if days else None
    pct3 = None
    if len(days) > 3:
        now = (slot.get(days[-1]) or {}).get("close")
        prev = (slot.get(days[-4]) or {}).get("close")
        if now and prev:
            pct3 = round((now / prev - 1) * 100, 2)
    row["flow"] = {str(n): flow(n) for n in (1, 3, 5)}
    row["pct1"] = None if not latest else latest.get("pct")
    row["pct3"] = pct3
    mv = mvs.get(row.get("ts_code") or "")
    if mv is not None:
        row["mv"] = round(float(mv), 1)


def _boards(day: date) -> tuple[list[dict], str]:
    for trade_day in reversed(tape.open_dates(day, 6)):
        rows = tape.cached(f"limit:{trade_day}", lambda d=trade_day: tape.pro().limit_list_d(trade_date=d))
        if not rows:
            continue
        ups = []
        for row in rows:
            code = str(row.get("ts_code") or "")
            if str(row.get("limit") or "") != "U" or tape.board_limit(code) is None:
                continue
            name = str(row.get("name") or "")
            if _st(name):
                continue
            times = tape.num(row.get("limit_times"))
            ups.append({
                "name": name or code,
                "ts_code": code,
                "boards": int(times or 1),
                "pct": tape.num(row.get("pct_chg")),
            })
        ups.sort(key=lambda item: (-item["boards"], -(item["pct"] if item["pct"] is not None else -999)))
        return ups, trade_day
    return [], ""


def _board_accel(ups: list[dict], book: dict, days: list[str], board_day: str) -> tuple[list[dict], list[dict]]:
    """连板（2 板起）里，今天的超大单加大单比前两天每天平均还多，或还少。"""
    if not board_day or board_day not in days:
        return [], []
    idx = days.index(board_day)
    earlier = days[max(0, idx - 2):idx]
    if not earlier:
        return [], []
    faster_in, faster_out = [], []
    for row in ups:
        if int(row.get("boards") or 0) < 2:
            continue
        slot = book.get(row.get("ts_code") or "") or {}
        if board_day not in slot:
            continue
        now = slot[board_day]["net"]
        prev_vals = [slot[day]["net"] for day in earlier if day in slot]
        if not prev_vals:
            continue
        prev = sum(prev_vals) / len(prev_vals)
        if now > 0 and now > prev:
            faster_in.append((row, now))
        elif now < 0 and now < prev:
            faster_out.append((row, now))
    faster_in.sort(key=lambda item: (-item[0]["boards"], -item[1]))
    faster_out.sort(key=lambda item: (-item[0]["boards"], item[1]))
    return [row for row, _net in faster_in[:_TOP]], [row for row, _net in faster_out[:_TOP]]


def _flow_item(code: str, net_wan: float, info: dict, basis: str = "") -> dict:
    item = {
        "name": info.get("name") or code,
        "ts_code": code,
        "pct": info.get("pct"),
        "amount_yi": round(float(net_wan) / 10000.0, 2),
    }
    if basis:
        item["flow_basis"] = basis
    return item


def _st(name: str) -> bool:
    text = str(name or "").upper().replace(" ", "")
    return text.startswith(("ST", "*ST", "ＳＴ", "＊ＳＴ"))


def observe_bits(codes: list[str]) -> dict:
    """按给定代码补股票观察用的行情和资金，不读默认账户的持仓。"""
    from app.services.series import get_bars, get_flow_daily
    from app.synthesis.watchlist import stock_of

    uniq = []
    for code in codes:
        code = str(code or "").strip().upper()
        if code and code not in uniq:
            uniq.append(code)
    uniq = uniq[:40]
    stats = {code: bits for code, bits in tape._parallel(uniq, lambda code: _watch_bits(code, get_bars, get_flow_daily, stock_of))}
    _stamp_mv(stats)
    return {"bits": stats}


def observe(today: date | None = None) -> dict:
    """股票观察：只做持有和想买。行情用日线，大单用东财净额。"""
    from app.services.holdings_data import Data
    from app.services.holdings_page import Context, summary, tab_buy
    from app.services.holdings_store import get_store
    from app.services.series import get_bars, get_flow_daily
    from app.synthesis.watchlist import stock_of

    day = today or datetime.now(_ZONE).date()
    ctx = Context(get_store(), Data(day), day)
    held = summary(ctx).get("rows") or []
    wishes = tab_buy(ctx).get("items") or []
    codes = []
    for row in held + wishes:
        code = row.get("ts_code") or ""
        if code and code not in codes:
            codes.append(code)
    stats = {code: bits for code, bits in tape._parallel(codes, lambda code: _watch_bits(code, get_bars, get_flow_daily, stock_of))}
    _stamp_mv(stats)
    return {
        "hold": [_watch_hold(row, stats.get(row.get("ts_code") or "") or {}) for row in held],
        "want": [_watch_want(row, stats.get(row.get("ts_code") or "") or {}) for row in wishes],
    }


def _hk_secid(code: str) -> str:
    return "116." + str(code).split(".")[0].zfill(5)


def _hk_watch_bits(code: str) -> dict:
    """港股没有东财 A 股资金流。日线、连涨连跌和超大单加大单，改用东财港股行情。"""
    from app.services.market_overseas import _http_json, _tencent_kline
    from app.tools import cache

    empty = {"flow1": None, "flow3": None, "flow5": None, "amount": None, "turn": None, "ret5": None, "price": None, "pct": None, "pct3": None, "up_days": None, "down_days": None, "mv": None}
    key = f"watch:hk:v6:{code}"
    cached = cache.get(key)
    if isinstance(cached, dict):
        return cached
    secid = _hk_secid(code)
    mv = None
    for host in ("https://push2.eastmoney.com", "https://82.push2.eastmoney.com"):
        try:
            quote = _http_json(f"{host}/api/qt/stock/get?secid={secid}&fields=f116,f117", timeout=8)
            body = (quote or {}).get("data") or {}
            yuan = body.get("f117") if body.get("f117") not in (None, "-") else body.get("f116")
            if yuan not in (None, "-", ""):
                mv = round(float(yuan) / 1e8, 1)
                break
        except Exception:
            continue
    closes: list[tuple[str, float]] = []
    pct = None
    for item in _tencent_kline(secid, "day", 30):
        price = item.get("c")
        if price:
            closes.append((str(item.get("d") or ""), float(price)))
    if len(closes) >= 2 and closes[-2][1]:
        pct = round((closes[-1][1] / closes[-2][1] - 1) * 100, 2)
    pct3 = None
    if len(closes) >= 4 and closes[-4][1]:
        pct3 = round((closes[-1][1] / closes[-4][1] - 1) * 100, 2)
    up_days = market_sector.up_days(closes) if len(closes) >= 2 else None
    down_days = market_sector.down_days(closes) if len(closes) >= 2 else None
    nets: list[float] = []
    hosts = (
        "https://82.push2his.eastmoney.com",
        "https://push2his.eastmoney.com",
        "https://push2.eastmoney.com",
    )
    for host in hosts:
        url = (
            host + "/api/qt/stock/fflow/daykline/get"
            f"?lmt=6&klt=101&secid={secid}&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63"
        )
        try:
            flow = _http_json(url, timeout=8)
            parsed: list[float] = []
            for line in ((flow or {}).get("data") or {}).get("klines") or []:
                parts = str(line).split(",")
                if len(parts) < 6:
                    continue
                parsed.append((float(parts[4]) + float(parts[5])) / 1e8)
            if len(parsed) > len(nets):
                nets = parsed
            if len(nets) >= 5:
                break
        except Exception:
            continue
    out = {
        "flow1": round(nets[-1], 2) if nets else None,
        "flow3": round(sum(nets[-3:]), 2) if len(nets) >= 3 else None,
        "flow5": round(sum(nets[-5:]), 2) if len(nets) >= 5 else None,
        "amount": None, "turn": None, "ret5": None,
        "price": closes[-1][1] if closes else None,
        "pct": pct, "pct3": pct3,
        "up_days": up_days, "down_days": down_days, "mv": mv,
    }
    if out["price"] is not None and out["flow5"] is not None:
        cache.set(key, out, 10 * 60)
    return out if out["price"] is not None or out["flow1"] is not None else empty


def _stamp_mv(stats: dict) -> None:
    """流通市值，和热门股票同一份当日表，单位亿元。"""
    if not stats:
        return
    try:
        days = tape.open_dates(datetime.now(_ZONE).date(), 3)
        mvs = market_sector._circ_mv_map(days[-1] if days else "")
    except Exception:
        return
    for code, bits in stats.items():
        mv = mvs.get(code)
        if mv is not None and bits.get("mv") is None:
            bits["mv"] = round(float(mv), 1)


def _watch_bits(code, get_bars, get_flow_daily, stock_of) -> tuple[str, dict]:
    if str(code).upper().endswith(".HK"):
        return code, _hk_watch_bits(code)
    empty = {"flow1": None, "flow3": None, "flow5": None, "amount": None, "turn": None, "ret5": None, "price": None, "pct": None, "pct3": None, "up_days": None, "down_days": None, "mv": None}
    try:
        stock = stock_of({"ts_code": code, "name": code})
        bars = (get_bars(stock, 30).get("items") or [])
    except Exception:
        return code, empty
    try:
        flows = (get_flow_daily(stock, 5).get("items") or [])
    except Exception:
        flows = []
    last = bars[-1] if bars else {}
    price = tape.num(last.get("close"))
    pct = tape.num(last.get("pct_chg"))
    amount = tape.num(last.get("amount"))
    turn = tape.num(last.get("turnover_rate"))
    closes = [tape.num(row.get("close")) for row in bars]
    closes = [value for value in closes if value]
    ret5 = None
    if len(closes) >= 6 and closes[-6]:
        ret5 = round((closes[-1] / closes[-6] - 1) * 100, 2)
    pct3 = None
    if len(closes) >= 4 and closes[-4]:
        pct3 = round((closes[-1] / closes[-4] - 1) * 100, 2)
    pairs = []
    for row in bars:
        px = tape.num(row.get("close"))
        if px:
            pairs.append((str(row.get("trade_date") or row.get("date") or len(pairs)), px))
    up_days = market_sector.up_days(pairs) if len(pairs) >= 2 else None
    down_days = market_sector.down_days(pairs) if len(pairs) >= 2 else None
    nets = [tape.num(row.get("net_amount")) for row in flows]
    nets = [value for value in nets if value is not None]
    flow1 = round(nets[-1] / 10000.0, 2) if nets else None
    flow3 = round(sum(nets[-3:]) / 10000.0, 2) if len(nets) >= 3 else None
    flow5 = round(sum(nets[-5:]) / 10000.0, 2) if len(nets) >= 5 else None
    return code, {
        "flow1": flow1, "flow3": flow3, "flow5": flow5,
        "amount": None if amount is None else round(amount / 100000.0, 2),
        "turn": None if turn is None else round(turn, 2),
        "ret5": ret5, "price": price, "pct": pct, "pct3": pct3,
        "up_days": up_days, "down_days": down_days, "mv": None,
    }


def _watch_base(row: dict, bits: dict) -> dict:
    sector = row.get("sector") or {}
    price = row.get("price") if row.get("price") is not None else bits.get("price")
    pct = row.get("change_pct") if row.get("change_pct") is not None else bits.get("pct")
    return {
        "ts_code": row.get("ts_code") or "",
        "name": row.get("name") or "",
        "code": str(row.get("ts_code") or "")[:6],
        "sector": sector.get("name") or "",
        "price": price,
        "pct": pct,
        "flow1": bits.get("flow1"),
        "flow3": bits.get("flow3"),
        "flow5": bits.get("flow5"),
        "amount": bits.get("amount"),
        "turn": bits.get("turn"),
        "ret5": bits.get("ret5"),
        "pct3": bits.get("pct3"),
        "up_days": bits.get("up_days"),
        "down_days": bits.get("down_days"),
        "mv": bits.get("mv"),
    }


def _watch_hold(row: dict, bits: dict) -> dict:
    item = _watch_base(row, bits)
    bits_note = []
    pnl = row.get("pnl_pct")
    if pnl is not None:
        bits_note.append("持仓盈亏 " + ("+" if pnl > 0 else "−" if pnl < 0 else "") + f"{abs(pnl) * 100:.1f}%")
    if row.get("avg") is not None:
        bits_note.append(f"成本 {row['avg']:.2f}")
    if row.get("flip"):
        bits_note.append(str(row["flip"]))
    item["note"] = " · ".join(bits_note)
    return item


def _watch_want(row: dict, bits: dict) -> dict:
    item = _watch_base(row, bits)
    parts = []
    if row.get("reason"):
        parts.append(str(row["reason"]))
    conds = row.get("conditions") or []
    if conds:
        parts.append(f"条件 {row.get('met') or 0} / {len(conds)}")
    status = (row.get("status") or {}).get("text")
    if status:
        parts.append(str(status))
    item["note"] = " · ".join(parts)
    return item
