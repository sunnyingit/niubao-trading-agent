import unittest
from unittest import mock

from app.services import market_hot


def _book(pcts, net=1000.0, code="600000.SH"):
    days = ["d1", "d2", "d3", "d4"]
    slot = {}
    for day, pct in zip(days, pcts):
        slot[day] = {"pct": pct, "net": net if day == "d4" else -10, "name": "甲", "close": 10}
    return days, {code: slot}


def _amounts(today=200_000.0, earlier=80_000.0, code="600000.SH"):
    days = ["d1", "d2", "d3", "d4"]
    table = {day: {code: earlier} for day in days[:3]}
    table["d4"] = {code: today}
    return table


class VeeListTest(unittest.TestCase):
    def test_keeps_a_three_day_drop_that_reverses_on_double_volume(self):
        days, book = _book([-2, -2, -2, 6])
        with mock.patch("app.services.market_hot._amounts", return_value=_amounts()):
            rows = market_hot._vee(book, days)
        self.assertEqual([row["ts_code"] for row in rows], ["600000.SH"])
        self.assertEqual(rows[0]["vol_x"], 2.5)
        self.assertEqual(rows[0]["pct"], 6)

    def test_rejects_a_shallow_drop_a_weak_bounce_and_thin_or_quiet_volume(self):
        cases = [
            _book([-0.5, -0.5, -0.5, 6]),    # 累计只跌 1.5%
            _book([-3, 0.1, -4, 6]),         # 中间有一天没跌
            _book([-2, -2, -2, 2.5]),        # 当天不够 3%
            _book([-2, -2, -2, 6], net=0),   # 大单没有净买进
        ]
        for days, book in cases:
            with mock.patch("app.services.market_hot._amounts", return_value=_amounts()):
                self.assertEqual(market_hot._vee(book, days), [])
        days, book = _book([-2, -2, -2, 6])
        with mock.patch("app.services.market_hot._amounts", return_value=_amounts(today=110_000)):
            self.assertEqual(market_hot._vee(book, days), [])  # 只有 1.4 倍
        with mock.patch("app.services.market_hot._amounts", return_value=_amounts(today=90_000, earlier=40_000)):
            self.assertEqual(market_hot._vee(book, days), [])  # 2 倍但当天不到 1 亿元

    def test_sorts_by_today_gain_and_keeps_top(self):
        days = ["d1", "d2", "d3", "d4"]
        book = {}
        amounts = {day: {} for day in days}
        for i in range(market_hot._TOP + 1):
            code = f"6000{i:02d}.SH"
            book[code] = {
                day: {"pct": pct, "net": 1000 if day == "d4" else -1, "name": code, "close": 10}
                for day, pct in zip(days, [-2, -2, -2, 5 + i])
            }
            for day in days[:3]:
                amounts[day][code] = 80_000
            amounts["d4"][code] = 200_000
        with mock.patch("app.services.market_hot._amounts", return_value=amounts):
            rows = market_hot._vee(book, days)
        self.assertEqual(len(rows), market_hot._TOP)
        self.assertEqual(rows[0]["pct"], 5 + market_hot._TOP)
        self.assertEqual(rows[-1]["pct"], 6)


def _surge_days():
    return [f"d{i}" for i in range(1, 32)]  # 前 30 日 + 今天


def _surge_book(pct=5.0, net=800.0, code="600000.SH"):
    days = _surge_days()
    slot = {}
    for day in days[:-1]:
        slot[day] = {"pct": -0.5, "net": -10, "name": "甲", "close": 10}
    slot[days[-1]] = {"pct": pct, "net": net, "name": "甲", "close": 11}
    return days, {code: slot}


def _surge_amounts(today=240_000.0, earlier=80_000.0, code="600000.SH"):
    days = _surge_days()
    table = {day: {code: earlier} for day in days[:-1]}
    table[days[-1]] = {code: today}
    return table


class SurgeListTest(unittest.TestCase):
    def test_keeps_a_strong_up_day_with_volume_and_big_money(self):
        # net=800 万，成交额=24 万千元=2.4 亿 → 率 = 800*1000/240000 ≈ 3.33%；量=3×前30日均
        days, book = _surge_book()
        with mock.patch("app.services.market_hot._amounts", return_value=_surge_amounts()):
            rows = market_hot._surge(book, days)
        self.assertEqual([row["ts_code"] for row in rows], ["600000.SH"])
        self.assertEqual(rows[0]["vol_x"], 3.0)
        self.assertAlmostEqual(rows[0]["net_rate"], 3.33, places=2)
        self.assertEqual(rows[0]["pct"], 5)

    def test_rejects_weak_gain_thin_volume_and_shallow_rate(self):
        days, book = _surge_book(pct=2.5)
        with mock.patch("app.services.market_hot._amounts", return_value=_surge_amounts()):
            self.assertEqual(market_hot._surge(book, days), [])
        days, book = _surge_book(net=0)
        with mock.patch("app.services.market_hot._amounts", return_value=_surge_amounts()):
            self.assertEqual(market_hot._surge(book, days), [])
        days, book = _surge_book()
        with mock.patch("app.services.market_hot._amounts", return_value=_surge_amounts(today=200_000)):
            self.assertEqual(market_hot._surge(book, days), [])  # 2.5 倍，不到 3 倍
        with mock.patch("app.services.market_hot._amounts", return_value=_surge_amounts(today=90_000, earlier=30_000)):
            self.assertEqual(market_hot._surge(book, days), [])  # 3 倍但不到 1 亿
        # 率不够：net=400 万 / 2.4 亿 ≈ 1.67%
        days, book = _surge_book(net=400)
        with mock.patch("app.services.market_hot._amounts", return_value=_surge_amounts()):
            self.assertEqual(market_hot._surge(book, days), [])

    def test_sorts_by_net_rate(self):
        days = _surge_days()
        book = {}
        amounts = {day: {} for day in days}
        # A 率更高，B 净额更大但率更低
        specs = [
            ("600001.SH", 1080, 240_000),  # 率 4.5%，量 3×
            ("600002.SH", 1280, 320_000),  # 率 4.0%，量 4×；净额更大但率更低
        ]
        for code, net, today_amt in specs:
            book[code] = {
                day: {"pct": 4, "net": net if day == days[-1] else -1, "name": code, "close": 10}
                for day in days
            }
            for day in days[:-1]:
                amounts[day][code] = 80_000
            amounts[days[-1]][code] = today_amt
        with mock.patch("app.services.market_hot._amounts", return_value=amounts):
            rows = market_hot._surge(book, days)
        self.assertEqual([row["ts_code"] for row in rows], ["600001.SH", "600002.SH"])


if __name__ == "__main__":
    unittest.main()
