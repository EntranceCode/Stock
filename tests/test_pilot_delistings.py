"""Offline synthetic checks, independent of the ten archived cases."""
from datetime import date
import unittest

from scripts.pilot_delistings import extract, reconcile


class DelistingCases(unittest.TestCase):
    def setUp(self):
        self.title = "证券代码：000001股票终止上市暨摘牌"
        self.end = "将在2024年7月8日被摘牌。"
        self.last = "最后交易日为2024年7月5日。"
        self.boundary = dict(symbol="000001", exchange="SZSE", observed_last_bar_date="2024-07-05",
                             official_termination_date="2024-07-08", provider_agrees_with_official=True)
        self.calendar = {"2024-07-05", "2024-07-08"}
        self.bar = dict(symbol="000001", exchange="SZSE", trade_date=date(2024, 7, 5),
                        provider_trade_status=1, volume_shares_reported=100)

    def test_explicit_day_can_precede_a_weekend(self):
        facts = extract("000001", self.title + self.last + self.end)
        result = reconcile(facts, self.boundary, self.calendar, [self.bar])
        self.assertEqual(result["evidence"], "explicit_last_day")
        for field, value in [("volume_shares_reported", 0), ("provider_trade_status", 0),
                             ("trade_date", date(2024, 7, 4))]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                reconcile(facts, self.boundary, self.calendar, [{**self.bar, field: value}])
        with self.assertRaises(ValueError):
            reconcile(facts, self.boundary, self.calendar,
                      [self.bar, dict(self.bar, trade_date=date(2024, 7, 8))])

    def test_ambiguous_missing_or_wrong_issuer_cannot_decide(self):
        for body in (self.title + self.end, self.title + self.last + self.end + "最后交易日为2024年7月4日。",
                     self.title.replace("000001", "000002") + self.last + self.end):
            with self.assertRaises(ValueError):
                extract("000001", body)

    def test_no_consolidation_requires_separate_notice_and_continuous_inactivity(self):
        text = self.title + "不进入退市整理期交易。" + self.end
        halt = "证券代码：000001截至2024年7月4日，公司收盘价。公司将于2024年7月5日开市起停牌。不进入退市整理期。"
        for absent in ("", halt.replace("000001", "000002")):
            with self.assertRaises(ValueError):
                extract("000001", text, absent)
        facts = extract("000001", text, halt)
        self.calendar.add("2024-07-04")
        self.boundary["observed_last_bar_date"] = "2024-07-04"
        final = dict(self.bar, trade_date=date(2024, 7, 4))
        for rows in ([final], [final, self.bar]):
            with self.assertRaises(ValueError):
                reconcile(facts, self.boundary, self.calendar, rows)
        inactive = dict(self.bar, provider_trade_status=0, volume_shares_reported=0)
        result = reconcile(facts, self.boundary, self.calendar, [final, inactive])
        self.assertEqual(result["evidence"], "halt_without_consolidation")
        self.assertEqual(result["intervening_inactive_sessions"], 1)

    def test_consolidation_endpoint_is_indirect(self):
        text = ("证券代码：600001股票终止上市暨摘牌。600001退市样本A股停牌2024/7/5。"
                "截至2024年7月4日公司股票已在退市整理期交易满15个交易日，退市整理期已结束。"
                "公司股票将于2024年7月8日被上海证券交易所终止上市暨摘牌。")
        self.assertEqual(extract("600001", text),
                         ("consolidation_end_with_halt", "2024-07-04", "2024-07-05", "2024-07-08"))

    def test_disagreement_cannot_be_overridden_by_a_matching_bar(self):
        facts = extract("000001", self.title + self.last + self.end)
        for key, value in (("official_termination_date", "2024-07-09"),
                           ("observed_last_bar_date", "2024-07-04"),
                           ("provider_agrees_with_official", False)):
            with self.assertRaises(ValueError):
                reconcile(facts, {**self.boundary, key: value}, self.calendar, [self.bar])
