"""特别关注：用户把相关新闻收成一组，按用户隔离。"""

import tempfile
import unittest
from pathlib import Path

from app.main import create_app
from app.services.market_store import MarketStore, set_store


class IntelGroupStoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.base = MarketStore(Path(self.dir.name) / "m.db")
        self.addCleanup(self.dir.cleanup)

    def test_group_holds_related_news(self):
        alice = self.base.for_user("alice")
        group = alice.intel_group_add("机器人", [
            {"kind": "news", "title": "机器人产业链走强", "source": "财联社", "extra": "今天 09:18"},
            {"kind": "hold", "title": "三花智控：订单进展", "source": "三花智控 002050", "extra": "11-24", "ts_code": "002050.SZ"},
        ])
        self.assertEqual(group["name"], "机器人")
        self.assertEqual(group["count"], 2)
        self.assertEqual([item["kind"] for item in group["items"]], ["news", "hold"])
        again = alice.intel_item_add(group["id"], {
            "kind": "official", "title": "上交所发布回购指引", "source": "上交所", "extra": "11-24",
        })
        self.assertEqual(again["count"], 3)
        self.assertEqual(alice.intel_groups()[0]["count"], 3)

    def test_duplicate_title_and_empty_name(self):
        alice = self.base.for_user("alice")
        group = alice.intel_group_add("政策", [{"title": "央行逆回购", "source": "央行"}])
        with self.assertRaises(ValueError):
            alice.intel_item_add(group["id"], {"title": "央行逆回购", "source": "央行"})
        with self.assertRaises(ValueError):
            alice.intel_group_add("  ")
        with self.assertRaises(ValueError):
            alice.intel_item_add(group["id"], {"kind": "rumor", "title": "x"})

    def test_users_do_not_share_groups(self):
        alice = self.base.for_user("alice")
        bob = self.base.for_user("bob")
        group = alice.intel_group_add("我的")
        self.assertEqual(bob.intel_groups(), [])
        self.assertIsNone(bob.intel_group(group["id"]))
        self.assertFalse(bob.intel_group_remove(group["id"]))
        self.assertIsNone(bob.intel_item_add(group["id"], {"title": "别人的新闻"}))
        renamed = alice.intel_group_rename(group["id"], "改名")
        self.assertEqual(renamed["name"], "改名")
        self.assertTrue(alice.intel_group_remove(group["id"]))
        self.assertEqual(alice.intel_groups(), [])


class IntelGroupApiTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        set_store(MarketStore(Path(self.dir.name) / "m.db"))
        self.addCleanup(set_store, None)
        self.addCleanup(self.dir.cleanup)
        self.client = create_app().test_client()

    def test_requires_login_then_groups_news(self):
        self.assertEqual(self.client.get("/api/v1/market/intel-groups").status_code, 401)
        headers = {"X-User-Id": "alice"}
        made = self.client.post("/api/v1/market/intel-groups", json={
            "name": "宽基",
            "items": [
                {"kind": "news", "title": "宽基连续净申购", "source": "财联社", "extra": "484万"},
                {"kind": "official", "title": "证监会征求意见", "source": "证监会", "extra": "11-24"},
            ],
        }, headers=headers)
        self.assertEqual(made.status_code, 201)
        group_id = made.get_json()["group"]["id"]
        added = self.client.post(f"/api/v1/market/intel-groups/{group_id}/items", json={
            "kind": "hold", "title": "拓普集团：异常波动", "source": "拓普集团 601689", "extra": "11-24", "ts_code": "601689.SH",
        }, headers=headers)
        self.assertEqual(added.status_code, 201)
        self.assertEqual(added.get_json()["group"]["count"], 3)
        listed = self.client.get("/api/v1/market/intel-groups", headers=headers).get_json()
        self.assertEqual(listed["groups"][0]["items"][2]["ts_code"], "601689.SH")
        self.assertEqual(self.client.get("/api/v1/market/intel-groups", headers={"X-User-Id": "bob"}).get_json()["groups"], [])
        item_id = listed["groups"][0]["items"][0]["id"]
        gone = self.client.delete(f"/api/v1/market/intel-groups/{group_id}/items/{item_id}", headers=headers)
        self.assertEqual(gone.status_code, 200)
        self.assertEqual(gone.get_json()["group"]["count"], 2)
        self.assertEqual(self.client.delete(f"/api/v1/market/intel-groups/{group_id}", headers=headers).status_code, 200)
        self.assertEqual(self.client.delete(f"/api/v1/market/intel-groups/{group_id}", headers=headers).status_code, 404)


if __name__ == "__main__":
    unittest.main()
