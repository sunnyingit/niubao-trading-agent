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

    def test_sorts_by_today_gain_and_keeps_twelve(self):
        days = ["d1", "d2", "d3", "d4"]
        book = {}
        amounts = {day: {} for day in days}
        for i in range(13):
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
        self.assertEqual(len(rows), 12)
        self.assertEqual(rows[0]["pct"], 17)
        self.assertEqual(rows[-1]["pct"], 6)


if __name__ == "__main__":
    unittest.main()
