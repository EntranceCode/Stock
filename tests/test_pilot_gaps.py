"""Offline counterexamples for the bounded gap audit."""
from datetime import date
import unittest

from scripts.pilot_gaps import remaining_work, validate


class MissingSessionPilot(unittest.TestCase):
    def setUp(self):
        self.last, self.start, self.next, self.end = [date(2024, 1, day) for day in (5, 8, 9, 10)]
        self.sessions = {self.last, self.start, self.next, self.end}
        self.bars = {self.last, self.end}
        self.missing = {self.start, self.next}
        self.case = dict(symbol="000001", halt="2024-01-08", resume="2024-01-10")
        self.halt = "证券代码：000001公司股票自2024年1月8日开市起停牌"
        self.resume = "股票代码：000001公司股票自2024年1月10日（星期三）开市起复牌"

    def test_notice_pair_requires_the_same_security_and_exact_dates(self):
        pair = [self.halt, self.resume]
        self.assertEqual(validate(self.case, pair, self.sessions, self.bars, self.missing), self.missing)
        for changed in (self.resume.replace("000001", "000002"), self.resume.replace("10日", "11日"),
                        self.resume.replace("复牌", "继续停牌")):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                validate(self.case, [self.halt, changed], self.sessions, self.bars, self.missing)

    def test_active_bar_missing_resumption_or_unregistered_day_is_a_conflict(self):
        for bars, missing in ((self.bars | {self.start}, self.missing), ({self.last}, self.missing),
                              (self.bars, {self.start})):
            with self.subTest(bars=bars, missing=missing), self.assertRaises(ValueError):
                validate(self.case, [self.halt, self.resume], self.sessions, bars, missing)

    def test_single_day_notice_can_never_cover_a_longer_gap(self):
        case = dict(self.case, one_session=True)
        notice = self.halt + "1个交易日"
        with self.assertRaises(ValueError):
            validate(case, [notice], self.sessions, self.bars, self.missing)
        case["resume"] = self.next.isoformat()
        self.assertEqual(validate(case, [notice], self.sessions, self.bars | {self.next}, {self.start}),
                         {self.start})

    def test_weekend_is_continuous_but_an_explained_session_splits_gaps(self):
        # Friday and Monday are consecutive. Tuesday has a known cause.
        remaining = {"000001": {self.last, self.start, self.end}, "000002": {self.end}}
        result = remaining_work(remaining, {"000001": "SZSE", "000002": "SZSE"},
                                {"SZSE": sorted(self.sessions)})
        self.assertEqual((result["intervals"], result["days"]), (3, 4))
        groups = result["by_consecutive_sessions"]
        self.assertEqual(groups["one"], {"intervals": 2, "days": 2})
        self.assertEqual(groups["two_to_nine"], {"intervals": 1, "days": 2})

    def test_last_day_anchor_requires_prior_bar(self):
        case = dict(self.case, last_trade="2024-01-05")
        notice = self.resume + "A股股票暂停上市前最后交易日（2024年1月5日）"
        self.assertEqual(validate(case, [notice], self.sessions, self.bars, self.missing), self.missing)
        with self.assertRaises(ValueError):
            validate(case, [notice], self.sessions, {self.end}, self.missing)
