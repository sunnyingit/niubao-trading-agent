"""面板用的详情接口。"""

import logging

from flask import Blueprint, jsonify, request

from app.tools.stock import resolve_stock

bp = Blueprint("v1", __name__, url_prefix="/api/v1")
log = logging.getLogger(__name__)


def _notify(stock, dimension: str) -> None:
    """通知综合判断：这个维度刚算过。后台线程没起时什么都不做。"""
    try:
        from app.synthesis.worker import notify

        notify(stock.ts_code, dimension)
    except Exception:
        pass


def _analyst_message(dimension: str, name: str, payload: dict) -> dict:
    """群聊里一位分析师的发言。

    五维详情：规则 verdict 不算分析师结论，失败时详情页才回退显示；群聊气泡保持无结论。
    """
    from app.services.analyst_reply import analysis_message

    headline = payload.get("headline") if isinstance(payload, dict) else None
    if not headline or not headline.get("text"):
        return analysis_message(dimension, name, None)
    return analysis_message(dimension, name, headline)


def _event_stream(dimension: str, name: str, load):
    """start → message（与详情相同的 headline）→ done。"""
    from flask import Response

    def generate():
        import json

        def send(event, data):
            return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

        yield send("start", {"dimension": dimension, "name": name})
        try:
            payload = load()
        except Exception as exc:
            log.exception("%s stream failed", dimension)
            yield send("error", {"dimension": dimension, "error": str(exc)})
            return
        yield send("message", _analyst_message(dimension, name, payload))
        yield send("done", {"dimension": dimension})

    return Response(generate(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _rule_flow_review(stock, payload: dict, aligned: dict) -> dict:
    """资金流逐项解读：只用规则模板，不调模型。失败不影响详情数字。"""
    try:
        from app.flow_review import review as flow_review
        from app.reviews.attach import _public
        from app.synthesis.worker import get_store

        result = flow_review.build(
            stock, store=get_store(), gateway=None,
            payload=payload, aligned=aligned,
        )
        return {"review": _public(result), "review_state": "ready", "review_error": ""}
    except Exception as exc:
        return {"review": None, "review_state": "unavailable", "review_error": f"规则解读失败: {exc}"}


def _volume_flow_page(stock, window: int, *, wait: bool = False) -> dict:
    """详情：规则数字 + 规则逐项；分析师结论仅在 stream（wait=True）写入后，detail 只读同步。"""
    from datetime import date

    from app.services.volume_flow import analyst_concl, build_detail
    from app.services.volume_flow.align import load_aligned
    from app.services.volume_flow.detail import public
    from app.services.volume_flow.headline import headline
    from app.synthesis.worker import get_store
    from app.tools.stock import is_hk

    # 港股没有 A 股同口径主力资金流；先短路，避免 load_aligned 空日线后误报「没有查到日线」
    if is_hk(stock):
        raise RuntimeError(f"{stock.ts_code} 是港股，暂无与 A 股相同的资金流数据")

    aligned = load_aligned(stock)
    payload = build_detail(stock, window, aligned=aligned, today=date.today())
    _notify(stock, "volume_flow")
    extra = _rule_flow_review(stock, payload, aligned)
    body = {**public(payload), **extra}
    store = get_store()
    if wait:
        # 资金流分析师跑完：有第 10 题就落库；没有则记失败，详情才回退显示规则 verdict
        shown = headline(extra.get("review"), allow_template=True)
        analyst_concl.save(store, stock.ts_code, shown)
        body["headline"] = shown
        body["analyst_failed"] = shown is None
    else:
        body["headline"] = analyst_concl.load(store, stock.ts_code)
        body["analyst_failed"] = analyst_concl.failed(store, stock.ts_code)
    return body


def _rule_fund_review(stock, payload: dict) -> dict:
    """基本面逐项解读：只用规则模板，不调模型。失败不影响详情数字。"""
    try:
        from app.fundamental_review import review as fund_review
        from app.reviews.attach import _public
        from app.reviews.core import Unavailable
        from app.synthesis.worker import get_store

        result = fund_review.build(stock, store=get_store(), gateway=None, payload=payload)
        return {"review": _public(result), "review_state": "ready", "review_error": ""}
    except Exception as exc:
        from app.reviews.core import Unavailable

        if isinstance(exc, Unavailable):
            return {"review": None, "review_state": "unavailable", "review_error": str(exc)}
        return {"review": None, "review_state": "unavailable", "review_error": f"规则解读失败: {exc}"}


def _fundamental_page(stock, *, wait: bool = False) -> dict:
    """详情：规则数字 + 规则逐项；分析师结论仅在 stream（wait=True）写入后，detail 只读同步。"""
    from app.fundamental_review.review import headline_from_review
    from app.services.fundamental_detail import analyst_concl, build_detail
    from app.services.fundamental_detail.detail import public
    from app.synthesis.worker import get_store

    payload = build_detail(stock)
    _notify(stock, "fundamental")
    meta = payload.get("meta") or {}
    body = public(payload)
    store = get_store()
    if meta.get("state") == "ok":
        extra = _rule_fund_review(stock, payload)
    elif meta.get("state") == "computing":
        extra = {"review": None, "review_state": "computing", "review_error": ""}
    else:
        extra = {"review": None, "review_state": "unavailable", "review_error": meta.get("status_text") or ""}
    body = {**body, **extra}
    if wait and meta.get("state") == "ok":
        shown = headline_from_review(extra.get("review"), allow_template=True)
        analyst_concl.save(store, stock.ts_code, shown)
        body["headline"] = shown
        body["analyst_failed"] = shown is None
    else:
        body["headline"] = analyst_concl.load(store, stock.ts_code)
        body["analyst_failed"] = analyst_concl.failed(store, stock.ts_code)
    return body


def _rule_fin_review(stock, payload: dict) -> dict:
    """财报逐项解读：只用规则模板，不调模型。失败不影响详情数字。"""
    try:
        from app.finance_review import review as fin_review
        from app.reviews.attach import _public
        from app.synthesis.worker import get_store

        result = fin_review.build(stock, store=get_store(), gateway=None, payload=payload)
        return {"review": _public(result), "review_state": "ready", "review_error": ""}
    except Exception as exc:
        from app.reviews.core import Unavailable

        if isinstance(exc, Unavailable):
            return {"review": None, "review_state": "unavailable", "review_error": str(exc)}
        return {"review": None, "review_state": "unavailable", "review_error": f"规则解读失败: {exc}"}


def _finance_page(stock, *, wait: bool = False) -> dict:
    """详情：规则数字 + 规则逐项；分析师结论仅在 stream（wait=True）写入后，detail 只读同步。"""
    from app.finance_review.review import headline
    from app.services.finance_detail import analyst_concl, build_detail
    from app.services.finance_detail.detail import public
    from app.synthesis.worker import get_store

    payload = build_detail(stock)
    _notify(stock, "finance")
    meta = payload.get("meta") or {}
    body = public(payload)
    store = get_store()
    if meta.get("state") == "ok":
        extra = _rule_fin_review(stock, payload)
    elif meta.get("state") == "computing":
        extra = {"review": None, "review_state": "computing", "review_error": ""}
    else:
        extra = {"review": None, "review_state": "unavailable", "review_error": meta.get("status_text") or ""}
    body = {**body, **extra}
    days = (meta.get("report") or {}).get("days_since")
    if wait and meta.get("state") == "ok":
        shown = headline(extra.get("review"), days, allow_template=True)
        analyst_concl.save(store, stock.ts_code, shown)
        body["headline"] = shown
        body["analyst_failed"] = shown is None
    else:
        body["headline"] = analyst_concl.load(store, stock.ts_code)
        body["analyst_failed"] = analyst_concl.failed(store, stock.ts_code)
    return body


def _rule_sector_review(stock, payload: dict) -> dict:
    """板块逐项解读：只用规则模板，不调模型。失败不影响详情数字。"""
    try:
        from app.sector_review import review as sector_review
        from app.reviews.attach import _public
        from app.synthesis.worker import get_store

        result = sector_review.build(stock, store=get_store(), gateway=None, payload=payload)
        return {"review": _public(result), "review_state": "ready", "review_error": ""}
    except Exception as exc:
        from app.reviews.core import Unavailable

        if isinstance(exc, Unavailable):
            return {"review": None, "review_state": "unavailable", "review_error": str(exc)}
        return {"review": None, "review_state": "unavailable", "review_error": f"规则解读失败: {exc}"}


def _sector_page(stock, *, wait: bool = False) -> dict:
    """详情：规则数字 + 规则逐项；分析师结论仅在 stream（wait=True）写入后，detail 只读同步。"""
    from app.sector_review.review import headline
    from app.services.sector_detail import analyst_concl, build_detail
    from app.services.sector_detail.detail import public
    from app.synthesis.worker import get_store

    payload = build_detail(stock)
    _notify(stock, "sector")
    state = (payload.get("meta") or {}).get("state")
    body = public(payload)
    store = get_store()
    if state in ("ok", "intraday", "stale"):
        extra = _rule_sector_review(stock, payload)
    elif state == "computing":
        extra = {"review": None, "review_state": "computing", "review_error": ""}
    else:
        extra = {"review": None, "review_state": "unavailable", "review_error": (payload.get("meta") or {}).get("status_text") or ""}
    body = {**body, **extra}
    if wait and state in ("ok", "intraday", "stale"):
        shown = headline(extra.get("review"), allow_template=True)
        analyst_concl.save(store, stock.ts_code, shown)
        body["headline"] = shown
        body["analyst_failed"] = shown is None
    else:
        body["headline"] = analyst_concl.load(store, stock.ts_code)
        body["analyst_failed"] = analyst_concl.failed(store, stock.ts_code)
    return body


def _window():
    from app.services.volume_flow.rules import DEFAULT_WINDOW

    raw = request.args.get("window", "")
    if raw in (None, ""):
        return DEFAULT_WINDOW, None
    try:
        days = int(raw)
    except (TypeError, ValueError):
        return None, (jsonify({"error": "window 必须是正整数"}), 400)
    if days < 1:
        return None, (jsonify({"error": "window 必须是正整数"}), 400)
    return min(days, 60), None


@bp.route("/stocks/<ts_code>/dimensions/volume_flow/detail", methods=["GET"])
def volume_flow_detail(ts_code: str):
    window, err = _window()
    if err:
        return err
    stock = resolve_stock(ts_code)
    if stock is None:
        return jsonify({"error": f"未找到股票: {ts_code}"}), 404
    try:
        return jsonify(_volume_flow_page(stock, window))
    except Exception as exc:
        log.exception("%s detail failed: %s", "volume_flow", stock.ts_code)
        return jsonify({
            "status": "error",
            "ts_code": stock.ts_code,
            "stock_name": stock.name,
            "error": str(exc),
        }), 500


@bp.route("/stocks/<ts_code>/dimensions/volume_flow/reply", methods=["GET"])
def volume_flow_reply(ts_code: str):
    from app.services.flow_reply import PARTS, build

    part = (request.args.get("part") or "").strip()
    if part not in PARTS:
        return jsonify({"error": "part 必须是 dc、factor、chip、bar、premarket、limit、toplist、margin"}), 400
    stock = resolve_stock(ts_code)
    if stock is None:
        return jsonify({"error": f"未找到股票: {ts_code}"}), 404
    try:
        return jsonify(build(stock, part, request.args.get("days")))
    except Exception as exc:
        log.exception("volume_flow reply failed: %s", stock.ts_code)
        return jsonify({"error": str(exc)}), 500


@bp.route("/stocks/<ts_code>/dimensions/volume_flow/stream", methods=["GET"])
def volume_flow_stream(ts_code: str):
    window, err = _window()
    if err:
        return err
    stock = resolve_stock(ts_code)
    if stock is None:
        return jsonify({"error": f"未找到股票: {ts_code}"}), 404
    return _event_stream("volume_flow", "资金流分析师", lambda: _volume_flow_page(stock, window, wait=True))


def _days():
    raw = request.args.get("days", "")
    if raw in (None, ""):
        return 3, None
    try:
        days = int(raw)
    except (TypeError, ValueError):
        return None, (jsonify({"error": "days 必须是正整数"}), 400)
    if days < 1:
        return None, (jsonify({"error": "days 必须是正整数"}), 400)
    return min(days, 20), None


@bp.route("/stocks/<ts_code>/dimensions/news/detail", methods=["GET"])
def news_detail(ts_code: str):
    days, err = _days()
    if err:
        return err
    stock = resolve_stock(ts_code)
    if stock is None:
        return jsonify({"error": f"未找到股票: {ts_code}"}), 404
    from app.services import news_analyst_concl as analyst_concl
    from app.services.news_detail import build_detail, public
    from app.synthesis.worker import get_store

    try:
        # 详情不调模型：规则清洗 + 规则结论；分析师方向只读 stream 落库结果
        payload = public(build_detail(stock, days, model=False))
        _notify(stock, "news")
        store = get_store()
        payload["headline"] = analyst_concl.load(store, stock.ts_code)
        payload["analyst_failed"] = analyst_concl.failed(store, stock.ts_code)
        return jsonify(payload)
    except Exception as exc:
        log.exception("%s detail failed: %s", "news", stock.ts_code)
        return jsonify({
            "ts_code": stock.ts_code,
            "stock_name": stock.name,
            "error": str(exc),
        }), 500


@bp.route("/stocks/<ts_code>/dimensions/news/stream", methods=["GET"])
def news_stream(ts_code: str):
    """新闻分析师发言。事件顺序：start → message（headline）→ done。"""
    days, err = _days()
    if err:
        return err
    stock = resolve_stock(ts_code)
    if stock is None:
        return jsonify({"error": f"未找到股票: {ts_code}"}), 404
    from flask import Response

    from app.services.news_detail import stream_events

    def generate():
        import json

        for item in stream_events(stock, days):
            body = json.dumps(item["data"], ensure_ascii=False)
            yield f"event: {item['event']}\ndata: {body}\n\n"

    return Response(generate(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@bp.route("/stocks/<ts_code>/dimensions/fundamental/reply", methods=["GET"])
def fundamental_reply(ts_code: str):
    from app.services.fundamental_reply import PARTS, build

    part = (request.args.get("part") or "").strip()
    if part not in PARTS:
        return jsonify({"error": "part 必须是 " + "、".join(PARTS)}), 400
    stock = resolve_stock(ts_code)
    if stock is None:
        return jsonify({"error": f"未找到股票: {ts_code}"}), 404
    try:
        return jsonify(build(stock, part))
    except Exception as exc:
        log.exception("fundamental reply failed: %s", stock.ts_code)
        return jsonify({"error": str(exc)}), 500


@bp.route("/stocks/<ts_code>/dimensions/fundamental/detail", methods=["GET"])
def fundamental_detail(ts_code: str):
    stock = resolve_stock(ts_code)
    if stock is None:
        return jsonify({"error": f"未找到股票: {ts_code}"}), 404
    from app.services.fundamental_detail import failed_payload

    try:
        return jsonify(_fundamental_page(stock))
    except Exception as exc:
        log.exception("%s detail failed: %s", "fundamental", stock.ts_code)
        return jsonify(failed_payload(stock, str(exc))), 500


@bp.route("/stocks/<ts_code>/dimensions/fundamental/stream", methods=["GET"])
def fundamental_stream(ts_code: str):
    stock = resolve_stock(ts_code)
    if stock is None:
        return jsonify({"error": f"未找到股票: {ts_code}"}), 404
    return _event_stream("fundamental", "基本面分析师", lambda: _fundamental_page(stock, wait=True))


@bp.route("/stocks/<ts_code>/dimensions/finance/detail", methods=["GET"])
def finance_detail(ts_code: str):
    stock = resolve_stock(ts_code)
    if stock is None:
        return jsonify({"error": f"未找到股票: {ts_code}"}), 404
    from app.services.finance_detail import failed_payload

    try:
        return jsonify(_finance_page(stock))
    except Exception as exc:
        log.exception("%s detail failed: %s", "finance", stock.ts_code)
        return jsonify(failed_payload(stock, str(exc))), 500


@bp.route("/stocks/<ts_code>/dimensions/finance/stream", methods=["GET"])
def finance_stream(ts_code: str):
    stock = resolve_stock(ts_code)
    if stock is None:
        return jsonify({"error": f"未找到股票: {ts_code}"}), 404
    return _event_stream("finance", "财报分析师", lambda: _finance_page(stock, wait=True))


@bp.route("/stocks/<ts_code>/dimensions/market/detail", methods=["GET"])
def market_detail(ts_code: str):
    """个股诊断里的大盘维度：市场级事实，与 ts_code 无关，但路径与其它维度对齐。"""
    stock = resolve_stock(ts_code)
    if stock is None:
        return jsonify({"error": f"未找到股票: {ts_code}"}), 404
    from app.services.market_detail import build_detail, failed_payload

    peek = str(request.args.get("peek") or "").strip().lower() in ("1", "true", "yes")
    try:
        return jsonify(build_detail(stock, peek=peek))
    except Exception as exc:
        log.exception("market detail failed")
        return jsonify(failed_payload(stock, str(exc))), 500


@bp.route("/stocks/<ts_code>/dimensions/market/reply", methods=["GET"])
def market_reply(ts_code: str):
    from app.services.market_detail import PARTS, build_reply

    part = (request.args.get("part") or "").strip()
    if part not in PARTS:
        return jsonify({"error": "part 必须是 " + "、".join(PARTS)}), 400
    stock = resolve_stock(ts_code)
    if stock is None:
        return jsonify({"error": f"未找到股票: {ts_code}"}), 404
    days = request.args.get("days")
    side = request.args.get("side")
    limit = request.args.get("limit")
    kwargs = {}
    if days is not None:
        try:
            kwargs["days"] = int(days)
        except ValueError:
            return jsonify({"error": "days 必须是数字"}), 400
    if side is not None:
        kwargs["side"] = side
    if limit is not None:
        try:
            kwargs["limit"] = int(limit)
        except ValueError:
            return jsonify({"error": "limit 必须是数字"}), 400
    try:
        body = build_reply(part, **kwargs)
        body["ts_code"] = stock.ts_code
        body["stock_name"] = stock.name
        return jsonify(body)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        log.exception("market reply failed: %s", part)
        return jsonify({"error": str(exc)}), 500


@bp.route("/stocks/<ts_code>/dimensions/market/stream", methods=["GET"])
def market_stream(ts_code: str):
    stock = resolve_stock(ts_code)
    if stock is None:
        return jsonify({"error": f"未找到股票: {ts_code}"}), 404
    from app.services.market_detail import build_detail

    return _event_stream("market", "大盘分析师", lambda: build_detail(stock))


@bp.route("/market/summary", methods=["GET"])
def market_summary():
    from app.services.market_page import build_summary

    try:
        return jsonify(build_summary())
    except Exception as exc:
        log.exception("market summary failed")
        text = str(exc).strip()
        if not text or text == "None":
            text = type(exc).__name__
        return jsonify({"error": text}), 500


@bp.route("/market/workbench", methods=["GET"])
def market_workbench():
    """今天工作台聚合：结论精简 + 分时。持仓计划由 go-harness 拼。"""
    from app.services.market_page import build_workbench

    try:
        return jsonify(build_workbench())
    except Exception as exc:
        log.exception("market workbench failed")
        return jsonify({"error": str(exc)}), 500


@bp.route("/market/hot-news", methods=["GET"])
def market_hot_news():
    """今日热闻：百度财经热搜 + 财经快讯，按规则加权取 Top N。"""
    from app.services import market_hot_news as hot_news

    try:
        limit = int(request.args.get("limit") or 10)
    except ValueError:
        return jsonify({"error": "limit 必须是数字"}), 400
    try:
        return jsonify(hot_news.build(limit))
    except Exception as exc:
        log.exception("market hot-news failed")
        return jsonify({"error": str(exc)}), 500


@bp.route("/market/official-news", methods=["GET"])
def market_official_news():
    """官方公告：证监会、交易所、央行、统计局，近 20 天。"""
    from app.services.market_intel import build_official

    try:
        limit = int(request.args.get("limit") or 8)
    except ValueError:
        return jsonify({"error": "limit 必须是数字"}), 400
    try:
        return jsonify(build_official(limit))
    except Exception as exc:
        log.exception("market official-news failed")
        return jsonify({"error": str(exc)}), 500


@bp.route("/market/holding-news", methods=["GET"])
def market_holding_news():
    """持仓股票公告。要登录，只看这个用户手里的股票。"""
    from app.services.market_intel import holding_for_user

    try:
        return jsonify(holding_for_user(request.args.get("codes") or ""))
    except Exception as exc:
        log.exception("market holding-news failed")
        return jsonify({"error": str(exc)}), 500


@bp.route("/market/wish-news", methods=["GET"])
def market_wish_news():
    """想买股票新闻。搜索逻辑和持仓股票新闻一样。要登录。"""
    from app.services.market_intel import wish_for_user

    try:
        return jsonify(wish_for_user(request.args.get("codes") or ""))
    except Exception as exc:
        log.exception("market wish-news failed")
        return jsonify({"error": str(exc)}), 500


@bp.route("/market/overseas", methods=["GET"])
def market_overseas():
    """外盘：美股隔夜指数 + 韩股 KOSPI / 龙头；?extra=105.TSLA,177.000270 追加自选。"""
    from app.services import market_overseas as overseas

    try:
        extra = request.args.get("extra") or ""
        names_raw = request.args.get("names") or ""
        names = {}
        if names_raw:
            for part in names_raw.split("|"):
                if ":" in part:
                    sid, nm = part.split(":", 1)
                    if sid.strip() and nm.strip():
                        names[sid.strip().upper()] = nm.strip()[:40]
        return jsonify(overseas.build(extra=extra, names=names or None))
    except Exception as exc:
        log.exception("market overseas failed")
        return jsonify({"error": str(exc)}), 500


@bp.route("/market/overseas/search", methods=["GET"])
def market_overseas_search():
    """外盘添加：按代码/名称搜美股、韩股、指数。"""
    from app.services import market_overseas as overseas

    q = (request.args.get("q") or "").strip()
    if not q:
        return jsonify({"status": "ok", "items": []})
    try:
        items = overseas.search(q, limit=int(request.args.get("limit") or 8), scope=(request.args.get("scope") or "").strip())
        return jsonify({"status": "ok", "items": items, "q": q})
    except Exception as exc:
        log.exception("market overseas search failed")
        return jsonify({"error": str(exc), "items": []}), 500


@bp.route("/market/overseas/kline", methods=["GET"])
def market_overseas_kline():
    """外盘 K 线：?secid=100.SPX&period=day|week&limit=120。"""
    from app.services import market_overseas as overseas

    secid = (request.args.get("secid") or "").strip()
    try:
        limit = int(request.args.get("limit") or 120)
    except ValueError:
        return jsonify({"error": "limit 要是数字"}), 400
    try:
        return jsonify({"status": "ok", **overseas.kline(secid, request.args.get("period") or "day", limit)})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        log.exception("market overseas kline failed")
        return jsonify({"error": str(exc)}), 502


@bp.route("/market/refresh", methods=["POST"])
def market_refresh():
    """让下一次取数重新算。go-harness 的定时任务在盘前/收盘两个点先调这里，再取 summary。"""
    from app.services.market_page import refresh

    refresh()
    return jsonify({"status": "ok"})


@bp.route("/market/tab/<name>", methods=["GET"])
def market_tab(name: str):
    from app.services.market_page import TABS, build_tab

    if name not in TABS:
        return jsonify({"error": "name 必须是 " + "、".join(TABS)}), 400
    try:
        return jsonify(build_tab(name))
    except Exception as exc:
        log.exception("market tab failed: %s", name)
        return jsonify({"error": str(exc)}), 500


@bp.route("/market/card/<name>", methods=["GET"])
def market_card(name: str):
    """首屏独立卡：fund（或 money）/ team / sector，可与 summary 并行拉。"""
    from app.services.market_page import CARDS, build_card, etf_lookup_card, funds_card, quote_card, turnover_card

    try:
        if name == "turnover":
            return jsonify(turnover_card())
        if name == "etf" and (request.args.get("code") or "").strip():
            return jsonify(etf_lookup_card(request.args.get("code") or ""))
        if name == "etf":
            return jsonify(funds_card())
        if name == "team-pane":
            from app.services.market_page import team_pane
            return jsonify(team_pane())
        if name in ("overseas", "assets"):
            return jsonify(quote_card(name, request.args.get("extra") or "", request.args.get("names") or ""))
        if name == "hot":
            from app.services.market_hot import card as hot_card
            picked = None
            if "sectors" in request.args:
                picked = [part.strip() for part in (request.args.get("sectors") or "").split(",") if part.strip()][:12]
            return jsonify(hot_card(sectors=picked))
        if name == "observe":
            from app.services.market_hot import observe, observe_bits
            raw = (request.args.get("codes") or "").strip()
            if raw:
                return jsonify(observe_bits([part.strip() for part in raw.split(",") if part.strip()]))
            return jsonify(observe())
        return jsonify(build_card(name))
    except ValueError:
        return jsonify({"error": "name 必须是 " + "、".join(CARDS) + "（money 等同 fund）"}), 400
    except Exception as exc:
        log.exception("market card failed: %s", name)
        return jsonify({"error": str(exc)}), 500


@bp.route("/market/changes", methods=["GET"])
def market_changes():
    from app.services.market_page import changes_view

    mode = (request.args.get("mode") or "today").strip()
    if mode not in ("last", "today", "week"):
        return jsonify({"error": "mode 必须是 last、today、week"}), 400
    try:
        since = float(request.args["since"]) / 1000 if request.args.get("since") else None
        return jsonify(changes_view(mode, since))
    except Exception as exc:
        log.exception("market changes failed")
        return jsonify({"error": str(exc)}), 500


@bp.route("/market/flow-top", methods=["GET"])
def market_flow_top():
    """全市场东财个股净流入/净流出 TopN。days=1|3|5|10|20|60；side=in|out|both。"""
    from app.services import market_flow_rank

    try:
        days = int(request.args.get("days") or 1)
        limit = int(request.args.get("limit") or 10)
    except ValueError:
        return jsonify({"error": "days、limit 必须是数字"}), 400
    side = (request.args.get("side") or "both").strip().lower()
    try:
        return jsonify(market_flow_rank.rank(days=days, side=side, limit=limit))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        log.exception("market flow-top failed")
        return jsonify({"error": str(exc)}), 500


@bp.route("/market/history", methods=["GET"])
def market_history():
    from app.services.market_page import history_view

    return jsonify({"rows": history_view()})


@bp.route("/market/intraday", methods=["GET"])
def market_intraday():
    from app.services.market_intraday import build

    return jsonify(build())


@bp.route("/market/notifications", methods=["GET"])
def market_notifications():
    from app.notify import pageview, pipeline
    from app.services.market_page import notify_payload

    try:
        return jsonify(notify_payload(inbox=pageview.for_market(pipeline.current().store)))
    except Exception as exc:
        log.exception("market notifications failed")
        return jsonify({"error": str(exc)}), 500


@bp.route("/market/notifications/read", methods=["POST"])
def market_notifications_read():
    from app.services.market_store import get_store

    from app.notify import pageview, pipeline

    body = request.get_json(silent=True) or {}
    ids = body.get("ids")
    notifier = pipeline.current()
    own = None if ids is None else [int(item) for item in ids if not str(item).startswith(pageview.PREFIX)]
    get_store().mark_read(own)
    pageview.mark_read(notifier.store, ids, pageview.for_market(notifier.store), notifier.clock.now_ms())
    return jsonify({"status": "ok", "unread": get_store().unread() + sum(1 for i in pageview.for_market(notifier.store) if i["read_at"] is None)})


@bp.route("/market/settings", methods=["GET", "PUT"])
def market_settings():
    from app.services import market_notify
    from app.services.market_store import get_store

    if request.method == "PUT":
        try:
            get_store().set_settings(market_notify.clean_settings(request.get_json(silent=True) or {}))
        except (ValueError, TypeError) as exc:
            return jsonify({"error": str(exc)}), 400
    return jsonify({"settings": market_notify.settings(), "channel": market_notify._channel()})


@bp.route("/market/intel-groups", methods=["GET", "POST"])
def market_intel_groups():
    """特别关注：用户把相关新闻收成一组。要登录。"""
    from app.services.market_store import get_store

    store = get_store()
    if request.method == "GET":
        return jsonify({"status": "ok", "groups": store.intel_groups()})
    body = request.get_json(silent=True) or {}
    try:
        group = store.intel_group_add(body.get("name") or "", body.get("items") or [])
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"status": "ok", "group": group}), 201


@bp.route("/market/intel-groups/<int:group_id>", methods=["PATCH", "DELETE"])
def market_intel_group(group_id: int):
    from app.services.market_store import get_store

    store = get_store()
    if request.method == "DELETE":
        if not store.intel_group_remove(group_id):
            return jsonify({"error": "没有这个组合"}), 404
        return jsonify({"status": "ok"})
    body = request.get_json(silent=True) or {}
    try:
        group = store.intel_group_rename(group_id, body.get("name") or "")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if group is None:
        return jsonify({"error": "没有这个组合"}), 404
    return jsonify({"status": "ok", "group": group})


@bp.route("/market/intel-groups/<int:group_id>/items", methods=["POST"])
def market_intel_items(group_id: int):
    from app.services.market_store import get_store

    body = request.get_json(silent=True) or {}
    payload = body.get("items") if isinstance(body.get("items"), list) else body
    try:
        group = get_store().intel_item_add(group_id, payload)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    if group is None:
        return jsonify({"error": "没有这个组合"}), 404
    return jsonify({"status": "ok", "group": group}), 201


@bp.route("/market/intel-groups/<int:group_id>/items/<int:item_id>", methods=["DELETE"])
def market_intel_item(group_id: int, item_id: int):
    from app.services.market_store import get_store

    if not get_store().intel_item_remove(group_id, item_id):
        return jsonify({"error": "没有这条新闻"}), 404
    group = get_store().intel_group(group_id)
    return jsonify({"status": "ok", "group": group})


@bp.route("/market/etf/<code>", methods=["GET"])
def market_etf(code: str):
    from app.services.market_etf import detail

    try:
        days = int(request.args.get("days") or 60)
    except ValueError:
        return jsonify({"error": "days 必须是数字"}), 400
    try:
        return jsonify(detail(code.upper(), days))
    except KeyError:
        return jsonify({"error": f"市场页没有跟踪 {code}"}), 404
    except Exception as exc:
        log.exception("market etf failed: %s", code)
        return jsonify({"error": str(exc)}), 500


@bp.route("/market/sector/<path:name>", methods=["GET"])
def market_sector_popup(name: str):
    from app.services.market_page import sector_popup

    try:
        return jsonify(sector_popup(name))
    except KeyError:
        return jsonify({"error": f"市场页没有跟踪「{name}」"}), 404
    except Exception as exc:
        log.exception("market sector popup failed: %s", name)
        return jsonify({"error": str(exc)}), 500


@bp.route("/market", methods=["GET"])
def market_tape():
    from app.services.market_tape import PARTS, build

    part = (request.args.get("part") or "").strip()
    if part not in PARTS:
        return jsonify({"error": "part 必须是 " + "、".join(PARTS)}), 400
    try:
        return jsonify(build(part))
    except Exception as exc:
        log.exception("market tape failed: %s", part)
        return jsonify({"error": str(exc)}), 500


@bp.route("/stocks/<ts_code>/dimensions/sector/reply", methods=["GET"])
def sector_reply(ts_code: str):
    from app.services.sector_reply import PARTS, build

    part = (request.args.get("part") or "").strip()
    if part not in PARTS:
        return jsonify({"error": "part 必须是 membership、tape、position、rank、heat、dc、sw"}), 400
    stock = resolve_stock(ts_code)
    if stock is None:
        return jsonify({"error": f"未找到股票: {ts_code}"}), 404
    days = request.args.get("days")
    try:
        return jsonify(build(stock, part, days=days))
    except Exception as exc:
        log.exception("sector reply failed: %s", stock.ts_code)
        return jsonify({"error": str(exc)}), 500


@bp.route("/stocks/<ts_code>/dimensions/sector/detail", methods=["GET"])
def sector_detail(ts_code: str):
    stock = resolve_stock(ts_code)
    if stock is None:
        return jsonify({"error": f"未找到股票: {ts_code}"}), 404
    from app.services.sector_detail import failed_payload

    try:
        return jsonify(_sector_page(stock))
    except Exception as exc:
        log.exception("%s detail failed: %s", "sector", stock.ts_code)
        return jsonify(failed_payload(stock, str(exc))), 500


@bp.route("/stocks/<ts_code>/dimensions/sector/stream", methods=["GET"])
def sector_stream(ts_code: str):
    stock = resolve_stock(ts_code)
    if stock is None:
        return jsonify({"error": f"未找到股票: {ts_code}"}), 404
    return _event_stream("sector", "板块分析师", lambda: _sector_page(stock, wait=True))


_ANALYSTS = {
    "news": "新闻分析师",
    "volume_flow": "资金流分析师",
    "fundamental": "基本面分析师",
    "finance": "财报分析师",
    "sector": "板块分析师",
}


def _analyst_page(stock, dimension: str) -> dict:
    if dimension == "news":
        from app.services.news_detail import build_detail, public

        return public(build_detail(stock))
    if dimension == "volume_flow":
        from app.services.volume_flow.rules import DEFAULT_WINDOW

        return _volume_flow_page(stock, DEFAULT_WINDOW, wait=True)
    if dimension == "fundamental":
        return _fundamental_page(stock, wait=True)
    if dimension == "finance":
        return _finance_page(stock, wait=True)
    return _sector_page(stock, wait=True)


@bp.route("/stocks/<ts_code>/dimensions/<dimension>/reply", methods=["POST"])
def dimension_reply(ts_code: str, dimension: str):
    """追问一位维度分析师。消息外壳和第一次分析相同，kind 为 reply。"""
    name = _ANALYSTS.get(dimension)
    if name is None:
        return jsonify({"error": f"没有这位分析师: {dimension}"}), 404
    body = request.get_json(silent=True) or {}
    question = str(body.get("question") or request.args.get("q") or "").strip()
    if not question:
        return jsonify({"error": "缺少 question"}), 400
    stock = resolve_stock(ts_code)
    if stock is None:
        return jsonify({"error": f"未找到股票: {ts_code}"}), 404
    from flask import Response

    from app.services.analyst_reply import answer, reply_message

    def generate():
        import json

        def send(event, data):
            return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

        yield send("start", {"dimension": dimension, "name": name, "kind": "reply"})
        try:
            page = _analyst_page(stock, dimension)
            headline = page.get("headline") if isinstance(page, dict) else None
            data = answer(name, question, headline)
            payload = reply_message(dimension, name, question, headline, data)
        except Exception as exc:
            log.exception("%s reply failed", dimension)
            yield send("error", {"dimension": dimension, "error": str(exc)})
            return
        yield send("message", payload)
        yield send("done", {"dimension": dimension})

    return Response(generate(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@bp.route("/settings/tushare", methods=["GET"])
def tushare_status():
    """是否已配置 Tushare Token。不返回 Token 原文。"""
    from app.tools import tushare_client

    return jsonify(tushare_client.status())


@bp.route("/settings/tushare", methods=["PUT"])
def tushare_save():
    """保存 Tushare Token 到本机 .env，并让当前服务立刻使用。"""
    from app.tools import tushare_client

    body = request.get_json(silent=True) or {}
    token = body.get("token")
    if token is None:
        return jsonify({"error": "缺少 token"}), 400
    try:
        return jsonify(tushare_client.apply_token(str(token)))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        log.exception("save tushare token failed")
        return jsonify({"error": "保存失败：" + str(exc)}), 500


@bp.route("/settings/tushare/test", methods=["POST"])
def tushare_test():
    """用交易日历试一次。可以传一个还没保存的 Token。"""
    from app.tools import tushare_client

    body = request.get_json(silent=True) or {}
    try:
        return jsonify(tushare_client.test_token(str(body.get("token") or "")))
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 200
