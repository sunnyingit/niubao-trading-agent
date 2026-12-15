"""启动查询服务。在项目目录执行: python -m app.main"""

import os

from flask import Flask, g

from app.api.holdings import bp as holdings_bp
from app.api.shared import bp as shared_bp
from app.auth.user import is_personal_path, resolve_user_id, unauthorized_response
from app.notify.api import bp as notify_bp
from app.scheduler.api import bp as sched_bp
from app.api.stocks import bp
from app.api.v1 import bp as v1_bp
from app.flow_review.api import bp as flow_review_bp
from app.finance_review.api import bp as finance_review_bp
from app.fundamental_review.api import bp as fundamental_review_bp
from app.sector_review.api import bp as sector_review_bp
from app.synthesis.api import bp as synthesis_bp

_ROUTES = (
    ("基本行情", "/api/stocks/basic"),
    ("日线", "/api/stocks/bars"),
    ("新闻", "/api/stocks/news"),
    ("美股韩股走向", "/api/stocks/peers"),
    ("基本面", "/api/stocks/fundamental"),
    ("所属板块", "/api/stocks/industry"),
    ("财务报表", "/api/stocks/financial"),
    ("板块资金", "/api/stocks/sector"),
    ("大盘", "/api/stocks/market"),
    ("融资融券", "/api/stocks/margin"),
    ("龙虎榜", "/api/stocks/toplist"),
    ("资金流详情", "/api/v1/stocks/{ts_code}/dimensions/volume_flow/detail", "?window=3"),
    ("资金流流式", "/api/v1/stocks/{ts_code}/dimensions/volume_flow/stream", "?window=3"),
    ("新闻详情", "/api/v1/stocks/{ts_code}/dimensions/news/detail", "?days=3"),
    ("新闻流式", "/api/v1/stocks/{ts_code}/dimensions/news/stream", "?days=3"),
    ("基本面详情", "/api/v1/stocks/{ts_code}/dimensions/fundamental/detail", ""),
    ("基本面流式", "/api/v1/stocks/{ts_code}/dimensions/fundamental/stream", ""),
    ("财报详情", "/api/v1/stocks/{ts_code}/dimensions/finance/detail", ""),
    ("财报流式", "/api/v1/stocks/{ts_code}/dimensions/finance/stream", ""),
    ("板块详情", "/api/v1/stocks/{ts_code}/dimensions/sector/detail", ""),
    ("板块流式", "/api/v1/stocks/{ts_code}/dimensions/sector/stream", ""),
    ("分析师追问", "/api/v1/stocks/{ts_code}/dimensions/{dimension}/reply", "POST question"),
    ("综合判断", "/api/v1/stocks/{ts_code}/synthesis", ""),
    ("主分析师流式", "/api/v1/stocks/{ts_code}/chief/stream", ""),
    ("主分析师详情", "/api/v1/stocks/{ts_code}/chief/detail", ""),
    ("主分析师追问", "/api/v1/stocks/{ts_code}/chief/reply", "POST question"),
    ("看多流式", "/api/v1/stocks/{ts_code}/bull/stream", ""),
    ("看多追问", "/api/v1/stocks/{ts_code}/bull/reply", "POST question"),
    ("看空流式", "/api/v1/stocks/{ts_code}/bear/stream", ""),
    ("看空追问", "/api/v1/stocks/{ts_code}/bear/reply", "POST question"),
    ("自选诊断", "/api/v1/watchlist", ""),
    ("共享数据：板块判断", "/api/v1/shared/sector/{ts_code}", ""),
    ("资金面体检", "/api/v1/stocks/{ts_code}/dimensions/volume_flow/review", ""),
    ("基本面体检", "/api/v1/stocks/{ts_code}/dimensions/fundamental/review", ""),
    ("财报解读", "/api/v1/stocks/{ts_code}/dimensions/finance/review", ""),
    ("板块解读", "/api/v1/stocks/{ts_code}/dimensions/sector/review", ""),
)


def create_app() -> Flask:
    app = Flask(__name__)

    @app.before_request
    def _auth_and_cors_preflight():
        # 浏览器跨域 DELETE/POST 会先发 OPTIONS；缺 Allow-Methods 时删自选会被拦下
        from flask import request

        if request.method == "OPTIONS":
            from flask import make_response

            return make_response("", 204)

        g.user_id = resolve_user_id(request)
        if is_personal_path(request.path) and not g.user_id:
            return unauthorized_response()

    @app.after_request
    def _cors(response):
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type, X-User-Id, Authorization"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
        return response

    app.register_blueprint(bp)
    app.register_blueprint(v1_bp)
    app.register_blueprint(shared_bp)   # 持仓页在客户端本机算，这里只提供和个人无关的共享输入
    app.register_blueprint(holdings_bp)
    app.register_blueprint(sched_bp)
    app.register_blueprint(notify_bp)
    app.register_blueprint(synthesis_bp)
    app.register_blueprint(flow_review_bp)
    app.register_blueprint(fundamental_review_bp)
    app.register_blueprint(finance_review_bp)
    app.register_blueprint(sector_review_bp)

    @app.route("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.route("/market")
    def market_page():
        from flask import make_response, send_from_directory

        resp = make_response(send_from_directory(app.static_folder, "market.html"))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    return app


def main() -> None:
    port = int(os.environ.get("PORT", "8090"))
    app = create_app()
    from app.reviews import attach

    # 这里是数据服务：各维度详情、市场页。定时任务、分析师、通知、收件箱都在客户端（go-harness）里跑，
    # 所以不再启动调度器和后台重算线程，也不在这里调模型。
    from app.services import market_page

    market_page.warm()   # 有昨天的结果就先用，今天的在后台算
    attach.enable()   # 资金流、基本面详情里的 AI 体检在后台生成
    # 市场页的两个定时任务（盘前简报 / 收盘复盘）已迁到 go-harness 的调度器：
    # 交易日在 08:30 / 15:35 由 go-harness 调 POST /api/v1/market/refresh 触发重算，
    # 再取 /api/v1/market/summary 出简报。这里不再启动调度线程。
    print(f"股票查询服务: http://localhost:{port}")
    for item in _ROUTES:
        label, path = item[0], item[1]
        if len(item) == 3:
            suffix = item[2]
        elif path.endswith("/market"):
            suffix = ""
        else:
            suffix = "?q=贵州茅台"
        sample = path.replace("{ts_code}", "600519.SH")
        print(f"  {label}: http://localhost:{port}{sample}{suffix}")
    app.run(host="0.0.0.0", port=port, debug=False)


if __name__ == "__main__":
    main()
