"""官方公告筛选，以及持仓公告的合并。"""

import unittest
from datetime import datetime
from unittest import mock

from app.services.market_intel import build_holding, select_official


class SelectOfficialTest(unittest.TestCase):
    def test_keeps_named_orgs_inside_the_window(self):
        now = datetime(2026, 11, 30)
        rows = [
            {"title": "央行开展1000亿元逆回购", "time": "2026-11-28 09:00:00", "url": "http://a"},
            {"title": "和官方无关的闲聊", "time": "2026-11-28", "url": "http://b"},
            {"title": "统计局：10月工业增加值", "time": "2026-10-01", "url": "http://c"},
            {"title": "上交所发布回购指引", "time": "2026-11-24", "url": "http://d"},
            {"title": "央行开展1000亿元逆回购", "time": "2026-11-28 09:00:00", "url": "http://a2"},
        ]
        out = select_official(rows, now, days=20, limit=8)
        self.assertEqual([row["source_name"] for row in out], ["上交所", "央行"])
        self.assertEqual(out[0]["title"], "上交所发布回购指引")
        self.assertEqual(out[1]["extra"], "11-28")
        foreign = select_official([
            {"title": "德国通胀仍远高于欧洲央行目标", "time": "2026-11-30", "url": "http://e"},
            {"title": "日本央行行长将密切关注股市", "time": "2026-11-30", "url": "http://f"},
            {"title": "央行今日开展10835亿元逆回购", "time": "2026-11-30", "url": "http://g"},
        ], now)
        self.assertEqual([row["title"] for row in foreign], ["央行今日开展10835亿元逆回购"])
        mixed = select_official(
            [{"title": f"国家统计局公布CPI同比{i}", "time": "2026-11-30", "url": f"http://s{i}"} for i in range(6)]
            + [{"title": "证监会就退市规则征求意见", "time": "2026-11-30", "url": "http://z"},
               {"title": "央行开展逆回购操作", "time": "2026-11-30", "url": "http://y"},
               {"title": "证监会召开例行新闻发布会", "time": "2026-11-30", "url": "http://routine"}],
            now, limit=4,
        )
        self.assertEqual([row["source_name"] for row in mixed[:3]], ["证监会", "央行", "统计局"])
        self.assertNotIn("证监会召开例行新闻发布会", [row["title"] for row in mixed])

    def test_keeps_market_meetings(self):
        now = datetime(2026, 12, 8)
        rows = [
            {"title": "国常会研究资本市场改革", "time": "2026-12-07", "url": "http://a"},
            {"title": "国务院常务会议部署证券工作", "time": "2026-12-06", "url": "http://b"},
            {"title": "国务院发布关于资本市场的意见", "time": "2026-12-05", "url": "http://c"},
            {"title": "中共中央政治局会议研究经济工作", "time": "2026-12-04", "url": "http://d"},
            {"title": "中央经济工作会议在北京举行", "time": "2026-12-03", "url": "http://e"},
            {"title": "证监会召开例行新闻发布会", "time": "2026-12-07", "url": "http://f"},
        ]
        out = select_official(rows, now, days=20, limit=8)
        got = {row["title"]: row["source_name"] for row in out}
        self.assertEqual(got["国常会研究资本市场改革"], "国常会")
        self.assertEqual(got["国务院常务会议部署证券工作"], "国常会")
        self.assertEqual(got["国务院发布关于资本市场的意见"], "国务院")
        self.assertEqual(got["中共中央政治局会议研究经济工作"], "政治局")
        self.assertEqual(got["中央经济工作会议在北京举行"], "中央经济工作会议")
        self.assertNotIn("证监会召开例行新闻发布会", got)


class HoldingNewsTest(unittest.TestCase):
    def test_merges_recent_notices_per_stock(self):
        class Stock:
            ts_code = "002050.SZ"
            em_code = "SZ002050"

        raw = [
            {"title": "旧公告", "url": "http://old", "time": "2026-11-01 10:00:00", "source_name": "交易所公告"},
            {"title": "订单进展", "url": "http://new", "time": "2026-11-24 10:00:00", "source_name": "交易所公告"},
        ]
        with mock.patch("app.tools.stock.resolve_stock", return_value=Stock()), \
             mock.patch("app.services.news.fetch_announcements", return_value=raw), \
             mock.patch("app.services.news.fetch_search_news", return_value=[]):
            out = build_holding([{"ts_code": "002050.SZ", "name": "三花智控"}], limit=8)
        self.assertEqual(out["names"], ["三花智控"])
        self.assertEqual(out["items"][0]["title"], "订单进展")
        self.assertEqual(out["items"][0]["source_name"], "三花智控 002050")
        self.assertEqual(out["items"][0]["extra"], "11-24")
        self.assertEqual(out["items"][0]["kind"], "hold")

    def test_adds_name_and_sector_search(self):
        class Stock:
            ts_code = "002050.SZ"
            em_code = "SZ002050"

        def search(keyword, _n):
            if keyword == "三花智控":
                return [
                    {"title": "三花智控订单排到明年", "url": "http://n", "time": "2026-11-28 09:00:00"},
                    {"title": "和这只股票无关", "url": "http://x", "time": "2026-11-28"},
                ]
            if keyword == "机器人":
                return [{"title": "机器人板块今日走强", "url": "http://s", "time": "2026-11-29"}]
            return []

        with mock.patch("app.tools.stock.resolve_stock", return_value=Stock()), \
             mock.patch("app.services.news.fetch_announcements", return_value=[]), \
             mock.patch("app.services.news.fetch_search_news", side_effect=search):
            out = build_holding(
                [{"ts_code": "002050.SZ", "name": "三花智控", "sector": "机器人"}],
                limit=12, now=datetime(2026, 11, 30),
            )
        got = {row["title"]: row["source_name"] for row in out["items"]}
        self.assertEqual(got["三花智控订单排到明年"], "三花智控 · 个股")
        self.assertEqual(got["机器人板块今日走强"], "三花智控 · 机器人")
        self.assertNotIn("和这只股票无关", got)
        self.assertTrue(all(row["kind"] == "hold" for row in out["items"]))

    def test_wish_uses_same_search_with_wish_kind(self):
        class Stock:
            ts_code = "002475.SZ"
            em_code = "SZ002475"

        def search(keyword, _n):
            if keyword == "立讯精密":
                return [{"title": "立讯精密订单排到明年", "url": "http://n", "time": "2026-11-28 09:00:00"}]
            if keyword == "消费电子":
                return [{"title": "消费电子板块今日走强", "url": "http://s", "time": "2026-11-29"}]
            return []

        with mock.patch("app.tools.stock.resolve_stock", return_value=Stock()), \
             mock.patch("app.services.news.fetch_announcements", return_value=[]), \
             mock.patch("app.services.news.fetch_search_news", side_effect=search):
            out = build_holding(
                [{"ts_code": "002475.SZ", "name": "立讯精密", "sector": "消费电子"}],
                limit=12, now=datetime(2026, 11, 30), kind="wish",
            )
        got = {row["title"]: row["source_name"] for row in out["items"]}
        self.assertEqual(got["立讯精密订单排到明年"], "立讯精密 · 个股")
        self.assertEqual(got["消费电子板块今日走强"], "立讯精密 · 消费电子")
        self.assertTrue(all(row["kind"] == "wish" for row in out["items"]))
        self.assertIn("想买", out["note"])

    def test_wish_for_user_reads_open_wishes(self):
        from app.services.market_intel import wish_for_user

        class Store:
            def wishes(self, status="open"):
                return [{"ts_code": "002475.SZ", "name": "立讯精密"}]

        with mock.patch("app.services.holdings_store.get_store", return_value=Store()), \
             mock.patch("app.services.market_intel._attach_sectors"), \
             mock.patch("app.services.market_intel.build_holding", return_value={"items": [], "kind": "wish"}) as built:
            wish_for_user("")
        built.assert_called_once()
        self.assertEqual(built.call_args.args[0], [{"ts_code": "002475.SZ", "name": "立讯精密"}])
        self.assertEqual(built.call_args.kwargs.get("kind"), "wish")
