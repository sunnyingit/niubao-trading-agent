"""大盘维度：把市场页 summary / tab 投影成分析师可用的 facts 与追问分片。

不替代 market.html；不编造国家队申购金额。数字只来自 market_page。
"""

from __future__ import annotations

import time
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.services import market_page

PARTS = ("fund", "team", "sector", "mood", "cal", "macro", "topflow", "limits", "hot")
_ZONE = ZoneInfo("Asia/Shanghai")


def _calendar_today() -> str:
    """墙上的自然日。磁盘里昨天的包也会写 today=昨天，不能拿来当「今天」。"""
    return datetime.now(_ZONE).date().isoformat()


def _iso_day(value: str) -> str:
    raw = str(value or "").strip().replace("-", "")[:8]
    if len(raw) == 8 and raw.isdigit():
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
    text = str(value or "").strip()
    return text[:10] if len(text) >= 10 else text


def _short_day(day: str) -> str:
    day = _iso_day(day)
    return day[5:10] if len(day) >= 10 else day


def _is_trading_day(day: str) -> bool:
    text = _iso_day(day)
    if len(text) < 10:
        return False
    try:
        from app.scheduler.calendar import TradingCalendar

        return bool(TradingCalendar().is_trading_day(date.fromisoformat(text)))
    except Exception:
        return date.fromisoformat(text).weekday() < 5


def _withhold_until_today(tape_day: str, calendar: str | None = None) -> bool:
    """交易日必须用当天行情做复盘；未齐就不给上一交易日的数。休市日可以给最近一个交易日。"""
    calendar = _iso_day(calendar or _calendar_today())
    tape_day = _iso_day(tape_day)
    if not calendar or not _is_trading_day(calendar):
        return False
    return tape_day != calendar


def _pending_note(tape_day: str, calendar: str) -> str:
    today = _short_day(calendar) or calendar
    tape = _short_day(tape_day)
    if tape:
        return (
            f"今天（{today}）的大盘数据还没取到，行情停在 {tape}。"
            f"今天的复盘先不给，不要用 {tape} 的数字凑一份。"
        )
    return f"今天（{today}）的大盘数据还没取到。今天的复盘先不给。"


def _day_note(tape_day: str, calendar: str | None = None) -> tuple[str, bool]:
    """fresh=False 时，分析师不能把这片数写成今日复盘。"""
    calendar = _iso_day(calendar or _calendar_today())
    tape_day = _iso_day(tape_day)
    if not tape_day:
        return "行情日期未知，不要写成今天的复盘。", False
    if calendar and tape_day != calendar:
        if _is_trading_day(calendar):
            return _pending_note(tape_day, calendar), False
        return f"休市。这份是 {_short_day(tape_day)} 收盘，不是自然日 {_short_day(calendar)}。", True
    return f"行情日 {_short_day(tape_day)}。", True


_last_today_refresh = 0.0


def _try_refresh_today() -> None:
    """盘后未齐时同步重算一次今天，避免一直吃昨天的包。"""
    global _last_today_refresh
    from app.services.market_tape import _need_today_bar

    calendar = _calendar_today()
    if not _is_trading_day(calendar):
        return
    if not _need_today_bar(calendar.replace("-", "")):
        return
    now = time.monotonic()
    if now - _last_today_refresh < 90:
        return
    _last_today_refresh = now
    try:
        market_page.refresh(date.fromisoformat(calendar))
    except Exception:
        _last_today_refresh = 0.0


def _tape_as_of(summary: dict) -> str:
    """复盘标题用实际行情日，不用日历「今天」。盘后今日行未齐时会停在上一交易日。"""
    dates = summary.get("dates") if isinstance(summary.get("dates"), dict) else {}
    for key in ("quote", "money"):
        value = str((dates or {}).get(key) or "").strip()
        if len(value) >= 8:
            day = _iso_day(value)
            if day:
                return day
    indexes = summary.get("indexes") if isinstance(summary.get("indexes"), list) else []
    if indexes and isinstance(indexes[0], dict):
        value = str(indexes[0].get("date") or "").strip()
        if len(value) >= 8:
            day = _iso_day(value)
            if day:
                return day
    return _iso_day(str(summary.get("today") or "").strip())


def build_detail(stock: Any | None = None, peek: bool = False) -> dict:
    summary = market_page.build_summary()
    tape_day = _tape_as_of(summary)
    calendar = _calendar_today()
    if _withhold_until_today(tape_day, calendar):
        if not peek:
            _try_refresh_today()
            summary = market_page.build_summary()
            tape_day = _tape_as_of(summary)
    if _withhold_until_today(tape_day, calendar):
        return _pending_detail(stock, tape_day, calendar)
    _, fresh = _day_note(tape_day, calendar)
    facts = project_facts(summary)
    concl = summary.get("conclusion") if isinstance(summary.get("conclusion"), dict) else {}
    sectors = summary.get("sectors") if isinstance(summary.get("sectors"), dict) else {}
    return {
        "ts_code": getattr(stock, "ts_code", "") or "",
        "stock_name": getattr(stock, "name", "") or "",
        "dimension": "market",
        "status": "ok",
        "review_state": "ok",
        "meta": {
            "as_of": tape_day or summary.get("generated_at") or summary.get("today") or "",
            "state": "ok",
            "today": tape_day or summary.get("today") or "",
            "calendar_today": calendar,
            "fresh": fresh,
            "generated_at": summary.get("generated_at") or "",
        },
        "review": {
            "as_of": tape_day or summary.get("today") or "",
            "facts": facts,
            "items": [],
            "missing": [],
        },
        "conclusion": {
            "level": concl.get("level") or "",
            "tilt": concl.get("tilt") or "",
            "headline": concl.get("headline") or "",
            "action": concl.get("action") or "",
            "note": concl.get("note") or "",
            "gate_text": concl.get("gate_text") or "",
        },
        "indexes": summary.get("indexes") or [],
        "sectors": {
            "headline": sectors.get("headline") or "",
            "date": sectors.get("date") or "",
            "buckets": [
                {"name": b.get("name"), "count": b.get("count")}
                for b in (sectors.get("buckets") or [])
                if isinstance(b, dict)
            ][:8],
        },
    }


def failed_payload(stock: Any | None, error: str) -> dict:
    return {
        "ts_code": getattr(stock, "ts_code", "") or "",
        "stock_name": getattr(stock, "name", "") or "",
        "dimension": "market",
        "status": "error",
        "review_state": "unavailable",
        "review_error": error,
        "meta": {"state": "error"},
        "review": {"facts": [], "items": [], "missing": [], "as_of": ""},
    }


def build_reply(part: str, **kwargs) -> dict:
    if part not in PARTS:
        raise ValueError("part 必须是 " + "、".join(PARTS))
    blocked = _pending_if_needed(part)
    if blocked:
        return blocked
    if part == "topflow":
        from app.services import market_flow_rank

        return _stamp_reply(market_flow_rank.reply_slice(
            days=int(kwargs.get("days") or 1),
            side=str(kwargs.get("side") or "both"),
            limit=int(kwargs.get("limit") or 10),
        ))
    if part == "limits":
        return _stamp_reply(reply_limits())
    if part == "hot":
        return _stamp_reply(reply_hot())
    tab = market_page.build_tab(part)
    out = slim_tab(part, tab if isinstance(tab, dict) else {})
    if part == "fund":
        _merge_extra(out, *fund_card_extra())
    elif part == "team":
        _merge_extra(out, *team_pane_extra())
    elif part == "sector":
        _merge_extra(out, *sector_board_extra(tab if isinstance(tab, dict) else {}))
    return _stamp_reply(out)


def project_facts(summary: dict) -> list[dict]:
    facts: list[dict] = []
    tape_day = _tape_as_of(summary)
    if tape_day:
        stamp, _ = _day_note(tape_day, _calendar_today())
        facts.append(_fact("mk.tape.as_of", "行情日期", "日期", stamp))
    concl = summary.get("conclusion") if isinstance(summary.get("conclusion"), dict) else {}
    level = str(concl.get("level") or "")
    tilt = str(concl.get("tilt") or "")
    level_text = level + (f"（{tilt}）" if tilt else "")
    if level_text:
        facts.append(_fact("mk.conclusion.level", "市场总档", "结论", level_text))
    if concl.get("headline"):
        facts.append(_fact("mk.conclusion.headline", "结论要点", "结论", str(concl["headline"])))
    if concl.get("action"):
        facts.append(_fact("mk.conclusion.action", "怎么做", "结论", str(concl["action"])))
    if concl.get("gate_text"):
        facts.append(_fact("mk.conclusion.gate", "钱的门槛", "结论", str(concl["gate_text"])))

    for sig in concl.get("signals") or []:
        if not isinstance(sig, dict):
            continue
        key = str(sig.get("key") or "")
        if not key:
            continue
        label = str(sig.get("name") or key)
        bits = [str(sig.get("label") or ""), str(sig.get("text") or "")]
        text = "：".join(bit for bit in bits if bit)
        if not text:
            continue
        facts.append(_fact(f"mk.signal.{key}", label, "信号", text))

    indexes = summary.get("indexes") or []
    if isinstance(indexes, list) and indexes:
        bits = []
        for row in indexes[:4]:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or "")
            pct = row.get("pct")
            if not name:
                continue
            if pct is None:
                bits.append(name)
            else:
                # pct 来自指数日线 pct_chg，已是百分数（如 -0.87 = −0.87%）
                bits.append(f"{name} {float(pct):+.1f}%".replace("-", "−"))
        if bits:
            facts.append(_fact("mk.index.tape", "主要指数", "指数", "；".join(bits)))

    analyst = summary.get("analyst") if isinstance(summary.get("analyst"), dict) else {}
    if analyst.get("index_streak"):
        facts.append(_fact("mk.index.streak", "指数轨迹", "指数", str(analyst["index_streak"])))
    if analyst.get("trend"):
        facts.append(_fact("mk.index.trend", "指数趋势", "趋势", str(analyst["trend"])))
    if analyst.get("rebound"):
        facts.append(_fact("mk.index.rebound", "位置与反弹", "趋势", str(analyst["rebound"])))
    if analyst.get("money_with_tape"):
        facts.append(_fact("mk.money.with_tape", "同期宽基", "资金", str(analyst["money_with_tape"])))

    money = summary.get("money") if isinstance(summary.get("money"), dict) else {}
    if money.get("summary"):
        facts.append(_fact(
            "mk.money.summary",
            "市场资金",
            "资金",
            f"{money.get('label') or ''}：{money['summary']}".strip("："),
        ))

    team = summary.get("team") if isinstance(summary.get("team"), dict) else {}
    team_text = team.get("summary") or team.get("text") or team.get("headline")
    if team_text:
        facts.append(_fact(
            "mk.team.summary",
            "国家队",
            "国家队",
            f"{team.get('label') or ''}：{team_text}".strip("："),
        ))
    elif team.get("pending") or team.get("ok") is False:
        facts.append(_fact("mk.team.summary", "国家队", "国家队", "国家队数据没取到，不参与总档位"))

    mood = summary.get("mood") if isinstance(summary.get("mood"), dict) else {}
    if mood.get("summary"):
        facts.append(_fact(
            "mk.mood.summary",
            "好不好做",
            "情绪",
            f"{mood.get('label') or ''}：{mood['summary']}".strip("："),
        ))
    if analyst.get("mood_stage"):
        facts.append(_fact("mk.mood.stage", "情绪阶段", "情绪", str(analyst["mood_stage"])))
    if analyst.get("breadth_structure"):
        facts.append(_fact("mk.breadth.structure", "市场宽度", "宽度", str(analyst["breadth_structure"])))

    sectors = summary.get("sectors") if isinstance(summary.get("sectors"), dict) else {}
    if analyst.get("style_rotation"):
        facts.append(_fact("mk.style.rotation", "风格轮动", "风格", str(analyst["style_rotation"])))
    elif sectors.get("headline"):
        facts.append(_fact("mk.sector.headline", "市场板块", "板块", str(sectors["headline"])))
    if sectors.get("headline") and analyst.get("style_rotation") and sectors["headline"] != analyst.get("style_rotation"):
        facts.append(_fact("mk.sector.headline", "市场板块", "板块", str(sectors["headline"])))

    return facts


def _pending_detail(stock: Any | None, tape_day: str, calendar: str) -> dict:
    note = _pending_note(tape_day, calendar)
    return {
        "ts_code": getattr(stock, "ts_code", "") or "",
        "stock_name": getattr(stock, "name", "") or "",
        "dimension": "market",
        "status": "ok",
        "review_state": "pending",
        "meta": {
            "as_of": "",
            "state": "pending",
            "today": "",
            "calendar_today": calendar,
            "fresh": False,
            "pending": True,
            "generated_at": "",
        },
        "review": {
            "as_of": "",
            "facts": [_fact("mk.tape.as_of", "行情日期", "日期", note)],
            "items": [],
            "missing": ["today_tape"],
        },
        "conclusion": {
            "level": "", "tilt": "", "headline": "", "action": "", "note": note, "gate_text": "",
        },
        "indexes": [],
        "sectors": {"headline": "", "date": "", "buckets": []},
    }


def _pending_reply(part: str, tape_day: str, calendar: str) -> dict:
    note = _pending_note(tape_day, calendar)
    return {
        "part": part,
        "dimension": "market",
        "source": "market_tab",
        "title": _PART_TITLE.get(part, part),
        "as_of": "",
        "calendar_today": calendar,
        "fresh": False,
        "pending": True,
        "day_note": note,
        "facts": [_fact("mk.tape.as_of", "行情日期", "日期", note)],
        "blocks": [],
        "lists": {},
        "text": note,
        "review_state": "pending",
    }


def _pending_if_needed(part: str) -> dict | None:
    try:
        summary = market_page.build_summary()
    except Exception:
        summary = {}
    calendar = _calendar_today()
    tape_day = _tape_as_of(summary) if isinstance(summary, dict) else ""
    if not _withhold_until_today(tape_day, calendar):
        return None
    _try_refresh_today()
    try:
        summary = market_page.build_summary()
        tape_day = _tape_as_of(summary) if isinstance(summary, dict) else tape_day
    except Exception:
        pass
    if not _withhold_until_today(tape_day, calendar):
        return None
    return _pending_reply(part, tape_day, calendar)


def _stamp_reply(out: dict) -> dict:
    """追问分片必须带行情日。交易日未齐则整片撤回，不把昨天的表留给模型。"""
    if not isinstance(out, dict):
        return out
    tape_day = _iso_day(str(out.get("as_of") or out.get("date") or ""))
    if not tape_day:
        try:
            tape_day = _tape_as_of(market_page.build_summary())
        except Exception:
            tape_day = ""
    calendar = _calendar_today()
    if _withhold_until_today(tape_day, calendar):
        return _pending_reply(str(out.get("part") or ""), tape_day, calendar)
    note, fresh = _day_note(tape_day, calendar)
    out["as_of"] = tape_day
    out["calendar_today"] = calendar
    out["fresh"] = fresh
    out["pending"] = False
    out["day_note"] = note
    facts = [item for item in (out.get("facts") or []) if isinstance(item, dict)]
    if not any(item.get("id") == "mk.tape.as_of" for item in facts):
        facts.insert(0, _fact("mk.tape.as_of", "行情日期", "日期", note))
        out["facts"] = facts
    text = str(out.get("text") or "").strip()
    if note and not text.startswith(note):
        out["text"] = note + ("；" + text if text else "")
    return out


def slim_tab(part: str, tab: dict) -> dict:
    """追问用：保留人话块，去掉重图与长序列。"""
    out: dict[str, Any] = {
        "part": part,
        "dimension": "market",
        "source": "market_tab",
        "title": tab.get("title") or _PART_TITLE.get(part, part),
        "as_of": tab.get("as_of") or tab.get("date") or "",
        "facts": [],
        "blocks": [],
        "text": "",
    }
    # 各 tab 结构略有不同，尽量抽取 judge/summary/blocks
    if part == "fund":
        out["facts"], out["blocks"], out["text"] = _slim_fund(tab)
    elif part == "team":
        out["facts"], out["blocks"], out["text"] = _slim_team(tab)
    elif part == "sector":
        out["facts"], out["blocks"], out["text"] = _slim_sector(tab)
    elif part == "mood":
        out["facts"], out["blocks"], out["text"] = _slim_mood(tab)
    elif part == "cal":
        out["facts"], out["blocks"], out["text"] = _slim_cal(tab)
    else:
        out["facts"], out["blocks"], out["text"] = _slim_macro(tab)
    return out


_PART_TITLE = {
    "fund": "市场资金",
    "team": "国家队",
    "sector": "市场板块",
    "mood": "好不好做",
    "cal": "日历",
    "macro": "宏观",
    "topflow": "个股资金榜",
    "limits": "涨停跌停",
    "hot": "热门股票",
}


_LIMIT_SHOW = 40


def reply_limits() -> dict:
    """当天涨停、跌停名单。家数仍在情绪分片；这里只给股票。"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.services import market_tape as tape

    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    rows: list[dict] = []
    as_of = ""
    for trade_day in reversed(tape.open_dates(today, 6) or []):
        got = tape.cached(
            f"limit:{trade_day}",
            lambda d=trade_day: tape.pro().limit_list_d(trade_date=d),
        )
        if got:
            rows = list(got)
            as_of = str(trade_day)
            break
    return format_limit_pool(rows, as_of)


def format_limit_pool(rows: list[dict], as_of: str = "") -> dict:
    from app.services import market_tape as tape

    ups: list[dict] = []
    downs: list[dict] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("ts_code") or "")
        if tape.board_limit(code) is None:
            continue
        name = str(row.get("name") or "").strip() or code
        if _is_st(name):
            continue
        kind = str(row.get("limit") or "")
        times = tape.num(row.get("limit_times"))
        item = {
            "name": name,
            "ts_code": code,
            "boards": int(times or 1),
            "pct": tape.num(row.get("pct_chg")),
            "industry": str(row.get("industry") or ""),
        }
        if kind == "U":
            ups.append(item)
        elif kind == "D":
            downs.append(item)
    ups.sort(key=lambda item: (-item["boards"], item["name"]))
    downs.sort(key=lambda item: (-item["boards"], item["name"]))
    day = _iso_day(as_of)
    up_text = _limit_line("涨停", ups)
    down_text = _limit_line("跌停", downs)
    facts = []
    if ups:
        facts.append(_fact("mk.limits.up", "涨停名单", "涨跌停", up_text))
    if downs:
        facts.append(_fact("mk.limits.down", "跌停名单", "涨跌停", down_text))
    text = "；".join(bit for bit in (up_text, down_text) if bit) or "没有取到涨停跌停名单"
    if day and (ups or downs):
        text = f"{day} " + text
    return {
        "part": "limits",
        "dimension": "market",
        "source": "limit_list_d",
        "title": "涨停跌停",
        "as_of": day,
        "up_count": len(ups),
        "down_count": len(downs),
        "up": ups,
        "down": downs,
        "facts": facts,
        "text": text,
        "note": "不含 ST、北交所。家数和情绪阶段看「好不好做」；这里是股票名单。不要编名单里没有的名字。",
    }


def _limit_line(kind: str, items: list[dict]) -> str:
    if not items:
        return f"{kind} 0 家"
    shown = items[:_LIMIT_SHOW]
    bits = []
    for item in shown:
        tag = f"{item['boards']}板" if item["boards"] > 1 else ""
        bits.append(f"{item['name']}({item['ts_code']})" + (f" {tag}" if tag else ""))
    head = f"{kind}共 {len(items)} 家"
    if len(items) > len(shown):
        head += f"，按连板列出前 {len(shown)}"
    return head + "：" + "、".join(bits)


def _iso_day(day: str) -> str:
    text = str(day or "")
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text


def _is_st(name: str) -> bool:
    text = str(name or "").upper().replace(" ", "")
    return text.startswith(("ST", "*ST", "ＳＴ", "＊ＳＴ"))


def _fact(fid: str, label: str, group: str, text: str) -> dict:
    return {"id": fid, "label": label, "group": group, "text": text, "value": None, "unit": ""}


def _iter_blocks(tab: dict):
    for section in tab.get("sections") or []:
        if not isinstance(section, dict):
            continue
        for block in section.get("blocks") or []:
            if isinstance(block, dict):
                yield block
    for block in tab.get("blocks") or []:
        if isinstance(block, dict):
            yield block


def _slim_fund(tab: dict) -> tuple[list, list, str]:
    facts, blocks = [], []
    if tab.get("summary"):
        label = str(tab.get("label") or "")
        summary = str(tab["summary"])
        facts.append(_fact("mk.fund.summary", "市场资金摘要", "市场资金", f"{label}：{summary}".strip("：")))
    for block in _iter_blocks(tab):
        title = str(block.get("title") or block.get("key") or "")
        judge = str(block.get("judge") or "")
        big = str(block.get("big") or "")
        story = str(block.get("story") or "")
        line = "；".join(bit for bit in (title, judge, big, story) if bit)
        if not line:
            continue
        blocks.append({"title": title, "judge": judge, "big": big, "story": story})
        key = str(block.get("key") or title or len(facts))
        facts.append(_fact(f"mk.fund.{key}", title or "资金项", "市场资金", line))
    return facts, blocks[:12], "；".join(f["text"] for f in facts[:6])


def _slim_team(tab: dict) -> tuple[list, list, str]:
    facts, blocks = [], []
    if tab.get("pending"):
        facts.append(_fact("mk.team.detail", "国家队", "国家队", str(tab.get("summary") or "国家队数据没取到，不参与总档位")))
        return facts, blocks, facts[0]["text"]
    label = str(tab.get("label") or "")
    summary = str(tab.get("summary") or tab.get("lead") or "")
    if label or summary:
        facts.append(_fact("mk.team.detail", "国家队", "国家队", f"{label}：{summary}".strip("：")))
        blocks.append({"title": "国家队", "judge": label, "text": summary})
    for block in _iter_blocks(tab):
        title = str(block.get("title") or block.get("key") or "")
        judge = str(block.get("judge") or "")
        story = str(block.get("story") or "")
        line = "；".join(bit for bit in (title, judge, story) if bit)
        if not line:
            continue
        blocks.append({"title": title, "judge": judge, "story": story})
        key = str(block.get("key") or title or len(facts))
        facts.append(_fact(f"mk.team.{key}", title or "国家队项", "国家队", line))
    return facts, blocks[:10], "；".join(f["text"] for f in facts[:5])


def _slim_sector(tab: dict) -> tuple[list, list, str]:
    facts, blocks = [], []
    headline = str(tab.get("headline") or "")
    if headline:
        facts.append(_fact("mk.sector.detail_headline", "市场板块摘要", "市场板块", headline))
    for row in (tab.get("rows") or [])[:12]:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "")
        bucket = str(row.get("bucket") or "")
        phase = str(row.get("phase") or row.get("verdict") or "")
        line = "；".join(bit for bit in (name, bucket, phase) if bit)
        if not line:
            continue
        blocks.append({"name": name, "bucket": bucket, "phase": phase})
        facts.append(_fact(f"mk.sector.row.{name or len(facts)}", name or "板块", "市场板块", line))
    for bucket in (tab.get("buckets") or [])[:6]:
        if isinstance(bucket, dict) and bucket.get("name"):
            facts.append(_fact(
                f"mk.sector.bucket.{bucket['name']}",
                str(bucket["name"]),
                "市场板块",
                f"{bucket['name']} {bucket.get('count') or ''} 个".strip(),
            ))
    return facts, blocks, "；".join(f["text"] for f in facts[:8])


def _slim_mood(tab: dict) -> tuple[list, list, str]:
    facts, blocks = [], []
    label = str(tab.get("label") or "")
    summary = str(tab.get("summary") or "")
    if label or summary:
        facts.append(_fact("mk.mood.detail", "好不好做", "情绪", f"{label}：{summary}".strip("：")))
        blocks.append({"title": "好不好做", "label": label, "summary": summary})
    for block in _iter_blocks(tab):
        title = str(block.get("title") or block.get("key") or "")
        judge = str(block.get("judge") or "")
        story = str(block.get("story") or "")
        line = "；".join(bit for bit in (title, judge, story) if bit)
        if not line:
            continue
        blocks.append({"title": title, "judge": judge, "story": story})
        key = str(block.get("key") or title or len(facts))
        facts.append(_fact(f"mk.mood.{key}", title or "情绪项", "情绪", line))
    return facts, blocks[:10], "；".join(f["text"] for f in facts[:6])


def _slim_cal(tab: dict) -> tuple[list, list, str]:
    facts, blocks = [], []
    for row in (tab.get("rows") or tab.get("items") or [])[:10]:
        if not isinstance(row, dict):
            continue
        text = str(row.get("text") or row.get("title") or "")
        when = str(row.get("date") or row.get("when") or "")
        line = f"{when} {text}".strip()
        if not line:
            continue
        blocks.append({"when": when, "text": text})
        facts.append(_fact(f"mk.cal.{len(facts)}", "日历", "日历", line))
    if not facts and tab.get("summary"):
        facts.append(_fact("mk.cal.summary", "日历", "日历", str(tab["summary"])))
    return facts, blocks, "；".join(f["text"] for f in facts[:8])


def _slim_macro(tab: dict) -> tuple[list, list, str]:
    facts, blocks = [], []
    if tab.get("summary"):
        facts.append(_fact("mk.macro.summary", "宏观", "宏观", str(tab["summary"])))
    for row in (tab.get("rows") or tab.get("items") or tab.get("blocks") or [])[:10]:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or row.get("name") or row.get("k") or "")
        value = str(row.get("value") or row.get("v") or row.get("text") or row.get("big") or "")
        line = f"{title}：{value}".strip("：")
        if not line:
            continue
        blocks.append({"title": title, "value": value})
        facts.append(_fact(f"mk.macro.{len(facts)}", title or "宏观项", "宏观", line))
    return facts, blocks, "；".join(f["text"] for f in facts[:8])


def _merge_extra(out: dict, facts: list[dict], extra: str) -> None:
    if facts:
        out.setdefault("facts", []).extend(facts)
    extra = (extra or "").strip()
    if not extra:
        return
    prev = str(out.get("text") or "").strip("；")
    out["text"] = "；".join(bit for bit in (prev, extra) if bit)


def fund_card_extra() -> tuple[list[dict], str]:
    """补宽基份额的 1/5/20/60 日和半年变化。分组净申购仍在原来的资金摘要里。"""
    try:
        card = market_page.funds_card()
    except Exception:
        return [], ""
    metrics = ((card.get("etf") or {}).get("metrics") or {}) if isinstance(card, dict) else {}
    line = _etf_window_line(metrics)
    if not line:
        return [], ""
    return [_fact("mk.fund.etf_windows", "宽基份额变化", "市场资金", line)], line


def _etf_window_line(metrics: dict) -> str:
    if not isinstance(metrics, dict):
        return ""
    windows = metrics.get("windows") or {}
    bits = []
    for key, label in ((1, "1日"), (5, "5日"), (20, "20日"), (60, "60日"), (120, "半年")):
        value = windows.get(key, windows.get(str(key)))
        text = _signed_pct(value)
        if text:
            bits.append(f"{label} {text}")
    total = metrics.get("total")
    head = ""
    if isinstance(total, (int, float)):
        head = f"宽基合计份额 {float(total):.0f} 亿份"
    day = metrics.get("day_change")
    if isinstance(day, (int, float)):
        head = (head + "，" if head else "") + "最近一天净申购 " + _signed_num(day, 1) + " 亿份"
    if not head and not bits:
        return ""
    tail = "份额变化 " + "、".join(bits) if bits else ""
    return "，".join(bit for bit in (head, tail) if bit) + "。这是份额变化，不是申购公告金额。"


def team_pane_extra() -> tuple[list[dict], str]:
    """补国家队页上的档位、当日宽基净申购和各窗口偏离。没取到就不编金额。"""
    try:
        pane = market_page.team_pane()
    except Exception:
        return [], ""
    metrics = (pane.get("metrics") or {}) if isinstance(pane, dict) else {}
    label = str(metrics.get("label") or "")
    note = str(metrics.get("note") or "")
    latest = str(metrics.get("latest_date") or "")
    bits = [bit for bit in (latest, label, note) if bit]
    today = metrics.get("today")
    if isinstance(today, (int, float)):
        bits.append("宽基当天净申购合计 " + _signed_num(today, 1) + " 亿元（份额变化×收盘价，不是汇金公告金额）")
    elif label in ("没取到", ""):
        bits.append("当日净申购没取到")
    windows = metrics.get("windows") or {}
    scores = []
    for key, name in ((1, "1日"), (3, "3日"), (5, "5日"), (30, "30日"), (60, "60日")):
        value = windows.get(key, windows.get(str(key)))
        if isinstance(value, (int, float)):
            scores.append(f"{name} {_signed_num(value, 2)}")
    if scores:
        bits.append("相对平时的偏离 " + "、".join(scores))
    line = "，".join(bits)
    if not line:
        return [], ""
    line += "。只看宽基 ETF 份额，次日才到；二级市场直接买的看不到。"
    return [_fact("mk.team.pane", "国家队份额", "国家队", line)], line


_SECTOR_LISTS = (
    ("rising", "在攻"),
    ("burst", "当天爆发"),
    ("exiting", "在出"),
    ("down", "在跌"),
)


def sector_board_extra(tab: dict) -> tuple[list[dict], str]:
    """在攻、当天爆发、在出、在跌、值得看，带上资金、热度和近窗涨跌。"""
    if not isinstance(tab, dict):
        return [], ""
    days = int(tab.get("conclusion_days") or 2)
    boards = tab.get("boards") if isinstance(tab.get("boards"), dict) else {}
    facts = []
    lines = []
    for key, label in _SECTOR_LISTS:
        rows = [row for row in (boards.get(key) or []) if isinstance(row, dict)]
        line = _name_line(label, [_sector_bit(row, days) for row in rows[:8]])
        facts.append(_fact(f"mk.sector.list.{key}", label, "市场板块", line))
        lines.append(line)
    picks = [row for row in (tab.get("picks") or []) if isinstance(row, dict)]
    line = _name_line("值得看", [_sector_bit(row, days) for row in picks[:5]])
    facts.append(_fact("mk.sector.list.picks", "值得看", "市场板块", line))
    lines.append(line)
    lines.append("和我相关要看持有和想买，这里没有账户，不列。")
    return facts, "；".join(lines)


def _sector_bit(row: dict, days: int) -> str:
    bits = [str(row.get("name") or "")]
    up = str(row.get("up_text") or "")
    if up:
        bits.append(up)
    flow = str(row.get("flow_text") or "")
    if flow and flow != "—":
        bits.append("资金" + flow)
    heat = str(row.get("heat_text") or "")
    if heat:
        bits.append(heat)
    price = row.get("price_z")
    if isinstance(price, (int, float)):
        bits.append("相对" + _signed_num(price, 1))
    ret = row.get("ret5")
    if isinstance(ret, (int, float)):
        bits.append(f"近{days}日" + _signed_pct(ret))
    return " ".join(bit for bit in bits if bit)


def reply_hot() -> dict:
    """热门股票资金名单。"""
    from app.services.market_hot import card

    body = card()
    return format_hot(body if isinstance(body, dict) else {})


_HOT_LISTS = (
    ("inflow", "大单入"),
    ("outflow", "大单出"),
    ("accel_in", "加速入"),
    ("accel_out", "加速出"),
    ("surge", "放量强吸"),
    ("vee", "V型"),
    ("board_in", "连板入"),
    ("board_out", "连板出"),
)


def format_hot(body: dict) -> dict:
    facts = []
    lists = {}
    lines = []
    for key, label in _HOT_LISTS:
        rows = [row for row in (body.get(key) or []) if isinstance(row, dict)][:20]
        items = [_hot_item(row) for row in rows]
        lists[key] = items
        line = _name_line(label, [_hot_bit(item) for item in items[:8]])
        facts.append(_fact(f"mk.hot.{key}", label, "热门股票", line))
        lines.append(line)
    note = str(body.get("note") or "大单是超大单加大单；加速再加中单。单位亿元。")
    text = "；".join(lines)
    if note:
        text = text + "。" + note if text else note
    return {
        "part": "hot",
        "dimension": "market",
        "source": "market_hot",
        "title": "热门股票",
        "as_of": str(body.get("date") or ""),
        "facts": facts,
        "lists": lists,
        "text": text,
        "note": note,
    }


def _hot_item(row: dict) -> dict:
    flow = row.get("flow") if isinstance(row.get("flow"), dict) else {}
    return {
        "name": str(row.get("name") or ""),
        "ts_code": str(row.get("ts_code") or ""),
        "sector": str(row.get("sector") or ""),
        "role": str(row.get("role") or ""),
        "flow": {str(n): flow.get(str(n), flow.get(n)) for n in (1, 3, 5)},
        "pct1": row.get("pct1"),
        "pct3": row.get("pct3"),
        "vol_x": row.get("vol_x"),
        "net_rate": row.get("net_rate"),
        "pct": row.get("pct"),
    }


def _hot_bit(item: dict) -> str:
    name = item["name"] or item["ts_code"]
    code = f"({item['ts_code']})" if item["ts_code"] else ""
    bits = [name + code]
    if item.get("role"):
        bits.append(str(item["role"]))
    if item.get("sector"):
        bits.append(str(item["sector"]))
    flow = item.get("flow") or {}
    for n in (1, 3, 5):
        value = flow.get(str(n))
        if isinstance(value, (int, float)):
            bits.append(f"{n}日" + _signed_num(value, 2) + "亿")
    if isinstance(item.get("pct1"), (int, float)):
        bits.append("近1日" + _signed_points(item["pct1"]))
    elif isinstance(item.get("pct"), (int, float)):
        bits.append("涨" + _signed_points(item["pct"]))
    if isinstance(item.get("pct3"), (int, float)):
        bits.append("近3日" + _signed_points(item["pct3"]))
    if isinstance(item.get("vol_x"), (int, float)):
        bits.append(f"放量{float(item['vol_x']):.1f}倍")
    if isinstance(item.get("net_rate"), (int, float)):
        bits.append("净流入率" + _signed_points(item["net_rate"]))
    return " ".join(bits)


def _name_line(label: str, bits: list[str]) -> str:
    shown = [bit for bit in bits if bit]
    if not shown:
        return f"{label}：没有"
    return f"{label}：" + "、".join(shown)


def _signed_pct(value) -> str:
    if not isinstance(value, (int, float)):
        return ""
    return f"{float(value) * 100:+.1f}%".replace("-", "−")


def _signed_points(value) -> str:
    if not isinstance(value, (int, float)):
        return ""
    return f"{float(value):+.2f}%".replace("-", "−")


def _signed_num(value, digits: int) -> str:
    return f"{float(value):+.{digits}f}".replace("-", "−")
