"""market_flow_rank：按日截面聚合后的流入/流出排序。"""

from __future__ import annotations

import unittest
from datetime import date
from unittest import mock

from app.services import market_flow_rank


def _row(code, name, net, pct=1.0, close=10.0):
    return {
        "ts_code": code,
        "name": name,
        "net_amount": net,
        "pct_change": pct,
        "close": close,
        "net_amount_rate": 1.0,
    }


class MarketFlowRankTest(unittest.TestCase):
    def test_single_day_in_out(self):
        day = date(2026, 11, 19)
        rows = [
            _row("000001.SZ", "平安银行", 50000),
            _row("000002.SZ", "万科A", -80000),
            _row("600519.SH", "贵州茅台", 120000),
            _row("300750.SZ", "宁德时代", -20000),
            _row("000003.SZ", "零净额", 0),
        ]

        with mock.patch.object(
            market_flow_rank, "_load_window", return_value=(["20261119"], [rows], "20261119")
        ), mock.patch.object(market_flow_rank.cache, "get", return_value=None), mock.patch.object(
            market_flow_rank.cache, "set"
        ):
            body = market_flow_rank.rank(days=1, side="both", limit=2, today=day)

        self.assertEqual(body["as_of"], "20261119")
        self.assertEqual(body["inflow"][0]["ts_code"], "600519.SH")
        self.assertEqual(body["inflow"][0]["net_amount_yi"], 12.0)
        self.assertEqual(body["outflow"][0]["ts_code"], "000002.SZ")
        self.assertEqual(body["outflow"][0]["net_amount_yi"], -8.0)
        self.assertTrue(all(x["net_amount_yi"] > 0 for x in body["inflow"]))
        self.assertTrue(all(x["net_amount_yi"] < 0 for x in body["outflow"]))

    def test_multi_day_sum(self):
        day = date(2026, 11, 20)
        day1 = [
            _row("A.SZ", "甲", 10000),
            _row("B.SZ", "乙", -5000),
        ]
        day2 = [
            _row("A.SZ", "甲", 30000),
            _row("B.SZ", "乙", -25000),
            _row("C.SZ", "丙", 5000),
        ]

        with mock.patch.object(
            market_flow_rank,
            "_load_window",
            return_value=(["20261119", "20261120"], [day1, day2], "20261120"),
        ), mock.patch.object(market_flow_rank.cache, "get", return_value=None), mock.patch.object(
            market_flow_rank.cache, "set"
        ):
            body = market_flow_rank.rank(days=3, side="in", limit=10, today=day)

        self.assertEqual(body["items"][0]["ts_code"], "A.SZ")
        self.assertEqual(body["items"][0]["net_amount_yi"], 4.0)
        self.assertEqual(len(body["outflow"]), 0)

    def test_fallback_when_latest_empty(self):
        day = date(2026, 11, 20)
        prev = [_row("A.SZ", "甲", -30000)]
        with mock.patch.object(
            market_flow_rank.tape, "open_dates", return_value=["20261118", "20261119", "20261120"]
        ), mock.patch.object(
            market_flow_rank.tape, "_parallel", return_value=[[], prev, []]
        ), mock.patch.object(market_flow_rank.cache, "get", return_value=None), mock.patch.object(
            market_flow_rank.cache, "set"
        ):
            body = market_flow_rank.rank(days=1, side="out", limit=5, today=day)

        self.assertEqual(body["as_of"], "20261119")
        self.assertEqual(body["outflow"][0]["ts_code"], "A.SZ")
        self.assertEqual(body["trade_days"], ["20261119"])

    def test_side_validation(self):
        with self.assertRaises(ValueError):
            market_flow_rank.rank(side="main")


if __name__ == "__main__":
    unittest.main()
