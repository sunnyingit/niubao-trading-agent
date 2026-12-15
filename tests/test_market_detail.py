"""大盘维度 facts 投影。"""

from __future__ import annotations

from app.services.market_detail import PARTS, project_facts, slim_tab
from app.services.market_page import (
    _analyst_tape_facts,
    _index_streak_bits,
    _money_with_tape_text,
)
from app.services.market_tape import format_breadth


def test_project_facts_from_summary():
    summary = {
        "today": "2026-11-08",
        "generated_at": "2026-11-08 15:00",
        "dates": {"quote": "2026-11-08", "money": "2026-11-08"},
        "indexes": [{"name": "上证指数", "pct": 1.2, "date": "2026-11-08"}],
        "conclusion": {
            "level": "顺风",
            "tilt": "",
            "headline": "钱在进、好不好做偏强",
            "action": "可以顺着做",
            "gate_text": "成交不冷清",
            "signals": [
                {"key": "money", "name": "钱", "label": "在进", "text": "宽基净流入"},
                {"key": "team", "name": "国家队", "label": "没托市", "text": "没有集中申购"},
                {"key": "mood", "name": "好不好做", "label": "偏强", "text": "多数股票上涨"},
            ],
        },
        "money": {"label": "在进", "summary": "宽基净流入且成交不冷清"},
        "team": {"label": "没托市", "summary": "没有集中申购"},
        "mood": {"label": "偏强", "summary": "多数股票上涨"},
        "sectors": {"headline": "电子、通信在主升"},
    }
    facts = project_facts(summary)
    ids = {f["id"] for f in facts}
    assert "mk.tape.as_of" in ids
    assert "mk.conclusion.level" in ids
    assert "mk.signal.money" in ids
    assert "mk.sector.headline" in ids
    assert any("顺风" in f["text"] for f in facts)
    assert any("+1.2%" in f["text"] for f in facts)


def test_tape_as_of_prefers_quote_not_calendar():
    from app.services.market_detail import _tape_as_of

    assert _tape_as_of({
        "today": "2026-12-10",
        "dates": {"quote": "2026-12-09", "money": "2026-12-09"},
        "indexes": [{"date": "2026-12-09"}],
    }) == "2026-12-09"


def test_build_detail_review_as_of_uses_quote(monkeypatch):
    from app.services import market_detail

    monkeypatch.setattr(market_detail, "_calendar_today", lambda: "2026-12-10")
    monkeypatch.setattr(market_detail, "_is_trading_day", lambda day: False)
    monkeypatch.setattr(market_detail, "_try_refresh_today", lambda: None)
    monkeypatch.setattr(market_detail.market_page, "build_summary", lambda: {
        "today": "2026-12-10",
        "generated_at": "2026-12-10 17:40",
        "dates": {"quote": "2026-12-09", "money": "2026-12-09"},
        "indexes": [{"name": "上证指数", "pct": -0.9, "date": "2026-12-09"}],
        "conclusion": {"level": "中性", "tilt": "偏多", "headline": "", "action": "", "gate_text": "", "signals": []},
        "sectors": {},
        "money": {},
        "team": {},
        "mood": {},
        "analyst": {},
    })
    got = market_detail.build_detail()
    assert got["review"]["as_of"] == "2026-12-09"
    assert got["meta"]["today"] == "2026-12-09"
    assert got["meta"]["calendar_today"] == "2026-12-10"
    stamp = next(f["text"] for f in got["review"]["facts"] if f["id"] == "mk.tape.as_of")
    assert "12-09" in stamp


def test_build_detail_withholds_stale_trading_day(monkeypatch):
    from app.services import market_detail

    monkeypatch.setattr(market_detail, "_calendar_today", lambda: "2026-12-15")
    monkeypatch.setattr(market_detail, "_is_trading_day", lambda day: True)
    monkeypatch.setattr(market_detail, "_try_refresh_today", lambda: None)
    monkeypatch.setattr(market_detail.market_page, "build_summary", lambda: {
        "today": "2026-12-15",
        "generated_at": "2026-12-15 15:30",
        "dates": {"quote": "2026-12-14", "money": "2026-12-14"},
        "indexes": [{"name": "上证指数", "pct": 0.1, "date": "2026-12-14"}],
        "conclusion": {"level": "中性", "tilt": "均衡", "headline": "宽基异动", "action": "拿着", "gate_text": "先看", "signals": []},
        "sectors": {"headline": "科创创业最强"},
        "money": {"label": "观望", "summary": "两融约 2.20 万亿"},
        "team": {},
        "mood": {},
        "analyst": {},
    })
    got = market_detail.build_detail()
    facts = got["review"]["facts"]
    assert got["review_state"] == "pending"
    assert got["meta"]["fresh"] is False
    assert got["meta"]["pending"] is True
    assert got["indexes"] == []
    assert got["conclusion"]["level"] == ""
    assert {f["id"] for f in facts} == {"mk.tape.as_of"}
    stamp = facts[0]["text"]
    assert "先不给" in stamp and "12-15" in stamp
    assert "2.20" not in stamp and "万亿" not in stamp and "科创" not in stamp


def test_project_facts_ignores_stale_bundle_today(monkeypatch):
    from app.services import market_detail

    monkeypatch.setattr(market_detail, "_calendar_today", lambda: "2026-12-15")
    facts = project_facts({
        "today": "2026-12-14",
        "dates": {"quote": "2026-12-14", "money": "2026-12-14"},
        "indexes": [{"name": "上证指数", "pct": 0.1, "date": "2026-12-14"}],
        "conclusion": {},
    })
    stamp = next(f["text"] for f in facts if f["id"] == "mk.tape.as_of")
    assert "先不给" in stamp
    assert "12-15" in stamp and "12-14" in stamp


def test_build_detail_peek_skips_refresh(monkeypatch):
    from app.services import market_detail

    called = []
    monkeypatch.setattr(market_detail, "_calendar_today", lambda: "2026-12-15")
    monkeypatch.setattr(market_detail, "_is_trading_day", lambda day: True)
    monkeypatch.setattr(market_detail, "_try_refresh_today", lambda: called.append("refresh"))
    monkeypatch.setattr(market_detail.market_page, "build_summary", lambda: {
        "today": "2026-12-15",
        "dates": {"quote": "2026-12-14", "money": "2026-12-14"},
        "indexes": [{"name": "上证指数", "pct": 0.1, "date": "2026-12-14"}],
        "conclusion": {},
        "sectors": {},
        "money": {},
        "team": {},
        "mood": {},
        "analyst": {},
    })
    got = market_detail.build_detail(peek=True)
    assert called == []
    assert got["review_state"] == "pending"
    assert "先不给" in got["review"]["facts"][0]["text"]


def test_build_reply_fund_not_today(monkeypatch):
    from app.services import market_detail

    monkeypatch.setattr(market_detail, "_calendar_today", lambda: "2026-12-15")
    monkeypatch.setattr(market_detail, "_is_trading_day", lambda day: True)
    monkeypatch.setattr(market_detail, "_try_refresh_today", lambda: None)
    monkeypatch.setattr(market_detail.market_page, "build_summary", lambda: {
        "today": "2026-12-14",
        "dates": {"quote": "2026-12-14", "money": "2026-12-14"},
        "indexes": [{"date": "2026-12-14"}],
    })
    monkeypatch.setattr(market_detail.market_page, "build_tab", lambda part, today=None: {
        "title": "钱有没有进来",
        "label": "观望",
        "summary": "两融持平",
        "as_of": "2026-12-14",
        "sections": [],
    })
    monkeypatch.setattr(market_detail, "fund_card_extra", lambda: ([], ""))
    got = market_detail.build_reply("fund")
    assert got["pending"] is True
    assert got["fresh"] is False
    assert got["as_of"] == ""
    assert got["blocks"] == []
    assert "两融" not in got["text"]
    assert "先不给" in got["text"]
    assert len(got["facts"]) == 1
    assert got["facts"][0]["id"] == "mk.tape.as_of"


def test_project_facts_tape_streak_and_money():
    summary = {
        "indexes": [{"name": "上证指数", "pct": -1.2}],
        "conclusion": {"level": "逆风", "signals": []},
        "analyst": {
            "index_streak": "上证连跌 4 日，近 5 日累计 −3.2%",
            "trend": "上证连跌 4 日；主要指数 0/4 在 60 日线上",
            "rebound": "上证近 20 日 −3.4%；连跌中反弹需先看到宽基回暖",
            "money_with_tape": "同期宽基净赎回约 12 亿 / 净申购 1 天",
            "mood_stage": "短线情绪处在退潮；上涨占 21%；炸板率 33%",
            "breadth_structure": "上涨 1000 / 下跌 4000（占 20%）；全 A 约 18% 站上 20 日线",
            "style_rotation": "在攻：银行；在出：房地产、化工",
        },
        "mood": {"label": "偏逆", "summary": "上涨家数偏少"},
        "sectors": {"headline": "在攻未进推荐：银行"},
    }
    facts = project_facts(summary)
    by_id = {f["id"]: f["text"] for f in facts}
    assert by_id["mk.index.streak"] == "上证连跌 4 日，近 5 日累计 −3.2%"
    assert "−1.2%" in by_id["mk.index.tape"]
    assert "60 日线" in by_id["mk.index.trend"]
    assert "20 日" in by_id["mk.index.rebound"]
    assert by_id["mk.money.with_tape"].startswith("同期宽基")
    assert "退潮" in by_id["mk.mood.stage"]
    assert "站上 20 日线" in by_id["mk.breadth.structure"]
    assert "银行" in by_id["mk.style.rotation"]


def test_project_facts_skips_blank_analyst():
    facts = project_facts({
        "conclusion": {"level": "中性", "signals": []},
        "analyst": {
            "index_streak": "", "money_with_tape": "", "mood_stage": "",
            "trend": "", "rebound": "", "breadth_structure": "", "style_rotation": "",
        },
    })
    ids = {f["id"] for f in facts}
    assert "mk.index.streak" not in ids
    assert "mk.money.with_tape" not in ids
    assert "mk.mood.stage" not in ids
    assert "mk.index.trend" not in ids
    assert "mk.breadth.structure" not in ids


def test_index_streak_bits_down_window():
    # index_pct 与成交额切片一致：pct_chg 百分数（-1.0 = −1%）
    series = [
        {"index_pct": 1.0},
        {"index_pct": -1.0},
        {"index_pct": -0.8},
        {"index_pct": -1.2},
        {"index_pct": -0.5},
    ]
    got = _index_streak_bits(series)
    assert got["side"] == "down"
    assert got["streak"] == 4
    assert "连跌 4 日" in got["text"]
    assert got["window"] == 4
    assert 5 in got["cum"]
    # 累计应是小数，再用 _pct 显示，约 −2%~−4% 量级，绝不是 −97%
    assert -0.05 < got["cum"][5] < -0.02
    assert "累计 −2." in got["text"] or "累计 -2." in got["text"]


def test_index_streak_bits_empty_no_invent():
    assert _index_streak_bits([])["text"] == ""
    assert _index_streak_bits(None)["text"] == ""


def test_money_with_tape_aligns_to_window():
    etf = {
        "money": -12.3,
        "buy_days": 1,
        "series": [
            {"delta": -1.0},
            {"delta": -2.0},
            {"delta": 0.5},
            {"delta": -3.0},
        ],
    }
    # 窗口 3：优先用金额
    text3 = _money_with_tape_text(etf, 3)
    assert "净赎回约 12 亿" in text3
    assert "净申购 1 天" in text3
    # 窗口 4：用份额合计
    text4 = _money_with_tape_text(etf, 4)
    assert "近 4 日" in text4
    assert "亿份" in text4


def test_analyst_tape_facts_from_parts():
    parts = {
        "turnover": {
            "series": [
                {"index_pct": 1.0},
                {"index_pct": -1.0},
                {"index_pct": -1.0},
                {"index_pct": -1.0},
            ],
        },
        "etf": {
            "money": -8.0,
            "buy_days": 0,
            "series": [{"delta": -1}, {"delta": -2}, {"delta": -1.5}],
        },
        "breadth": {
            "up": 1000, "down": 4000,
            "above_ma20_share": 0.18, "above_ma60_share": 0.22,
        },
        "limits": {"broken_rate": 0.36, "up": 40, "down": 12, "height": 4},
        "index": {"rows": [
            {"code": "000001.SH", "name": "上证指数", "ret5": -0.02, "ret20": -0.034, "above_ma20": False, "above_ma60": False},
            {"code": "000300.SH", "name": "沪深300", "ret5": -0.015, "ret20": -0.04, "above_ma20": False, "above_ma60": False},
            {"code": "000852.SH", "name": "中证1000", "ret5": -0.05, "ret20": -0.08, "above_ma20": False, "above_ma60": False},
            {"code": "399006.SZ", "name": "创业板指", "ret5": -0.06, "ret20": -0.15, "above_ma20": False, "above_ma60": False, "broke_low": True},
        ]},
    }
    mood = {"stage": "退潮"}
    sectors = {"boards": {
        "rising": [{"name": "银行"}],
        "exiting": [{"name": "房地产"}],
        "up": [{"name": "银行"}],
        "down": [{"name": "通信"}],
    }}
    got = _analyst_tape_facts(parts, mood, sectors_card=sectors)
    assert "连跌" in got["index_streak"]
    assert "累计" in got["index_streak"]
    assert got["money_with_tape"]
    assert "退潮" in got["mood_stage"]
    assert "上涨占" in got["mood_stage"]
    assert "炸板率" in got["mood_stage"]
    assert "60 日线" in got["trend"]
    assert "创业板" in got["rebound"] or "破近低" in got["rebound"]
    assert "站上 20 日线" in got["breadth_structure"]
    assert "小盘" in got["breadth_structure"]
    assert "银行" in got["style_rotation"]


def test_format_breadth_ma_share():
    today = [{"ts_code": "1.SZ", "pct_chg": 1, "close": 12}]
    # 60 日历史收于 10，今天 12 → 站上 20/60
    hist = {"1.SZ": [10.0] * 60}
    got = format_breadth(today, hist)["metrics"]
    assert got["above_ma20"] == 1 and got["ma20_n"] == 1
    assert got["above_ma60"] == 1 and got["ma60_n"] == 1
    assert got["above_ma20_share"] == 1.0


def test_slim_tab_fund_from_sections():
    tab = {
        "title": "钱有没有进来",
        "label": "在进",
        "summary": "宽基净流入",
        "sections": [{
            "title": "三个数",
            "blocks": [
                {"key": "turnover", "title": "成交额", "judge": "活跃", "big": "1.2 万亿", "story": "比平时热"},
            ],
        }],
    }
    facts, blocks, text = slim_tab("fund", tab)["facts"], slim_tab("fund", tab)["blocks"], slim_tab("fund", tab)["text"]
    assert facts[0]["id"] == "mk.fund.summary"
    assert any(b.get("title") == "成交额" for b in blocks)
    assert "宽基净流入" in text


def test_parts_cover_market_tabs():
    assert PARTS == ("fund", "team", "sector", "mood", "cal", "macro", "topflow", "limits", "hot")


def test_sector_board_extra_names_money_and_heat():
    from app.services.market_detail import sector_board_extra

    tab = {
        "conclusion_days": 2,
        "boards": {
            "rising": [{
                "name": "芯片", "up_text": "连涨 3 天", "flow_text": "+2.0亿",
                "heat_text": "放量 1.01×", "price_z": -0.8, "ret5": -0.049,
            }],
            "burst": [], "exiting": [], "down": [],
        },
        "picks": [{"name": "电池", "flow_text": "+0.4亿", "ret5": 0.01}],
    }
    facts, text = sector_board_extra(tab)
    assert any(item["id"] == "mk.sector.list.rising" for item in facts)
    assert "芯片" in text and "+2.0亿" in text and "近2日−4.9%" in text
    assert "值得看：电池" in text
    assert "在出：没有" in text


def test_format_hot_lists_names():
    from app.services.market_detail import format_hot

    got = format_hot({
        "date": "2026-12-07",
        "inflow": [{
            "name": "贵州茅台", "ts_code": "600519.SH", "sector": "食品饮料",
            "flow": {"1": 11.12, "3": 7.47, "5": 1.31}, "pct1": 1.31, "pct3": 3.2,
        }],
        "outflow": [], "accel_in": [], "accel_out": [],
        "vee": [], "board_in": [], "board_out": [],
        "note": "大单是超大单加大单。",
    })
    assert got["part"] == "hot"
    assert "贵州茅台(600519.SH)" in got["text"]
    assert "1日+11.12亿" in got["text"]
    assert "大单出：没有" in got["text"]
    assert got["lists"]["inflow"][0]["flow"]["1"] == 11.12
    assert "leaders" not in got["lists"]


def test_format_limit_pool_names_up_and_down():
    from app.services.market_detail import format_limit_pool

    rows = [
        {"ts_code": "300750.SZ", "name": "宁德时代", "limit": "U", "limit_times": 2, "pct_chg": 20},
        {"ts_code": "600519.SH", "name": "贵州茅台", "limit": "U", "limit_times": 1, "pct_chg": 10},
        {"ts_code": "000001.SZ", "name": "平安银行", "limit": "D", "limit_times": 1, "pct_chg": -10},
        {"ts_code": "688001.SH", "name": "ST示例", "limit": "U", "limit_times": 3, "pct_chg": 20},
        {"ts_code": "830001.BJ", "name": "北交样本", "limit": "U", "limit_times": 1, "pct_chg": 30},
    ]
    got = format_limit_pool(rows, "20261208")
    assert got["as_of"] == "2026-12-08"
    assert got["up_count"] == 2
    assert got["down_count"] == 1
    assert got["up"][0]["name"] == "宁德时代"
    assert got["up"][0]["boards"] == 2
    assert "平安银行(000001.SZ)" in got["text"]
    assert "ST示例" not in got["text"]
    assert "北交样本" not in got["text"]
