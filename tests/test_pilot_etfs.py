"""Synthetic failure cases for the ETF pilot. No private data or network needed."""
from datetime import date
import importlib.util
import unittest

from scripts.pilot_etfs import actions, compare, reconcile, verify_panel


class PilotETFTest(unittest.TestCase):
    def setUp(self):
        self.days = ["2024-03-29", "2024-04-01"]
        self.rows = [dict(trade_date=date.fromisoformat(day), symbol="159907", provider_trade_status=1,
                          open=1.3, high=1.3, low=1.3, close=1.3, preclose=1.3,
                          turnover_cny_reported=130, volume_shares_reported=100) for day in self.days]
        self.quote = [[self.days[1], "1.30", "1.30", "1.30", "1.30"]]

    def test_zero_turnover_and_absent_quote_are_not_a_halt(self):
        self.rows[1].update(volume_shares_reported=0, turnover_cny_reported=0)
        notes = compare(self.rows, [], self.days)
        self.assertEqual(notes["zero_active"], notes["missing_quote"])
        self.assertEqual(notes["missing_quote"], self.days[1:])
        self.assertFalse(notes["halted"])

    def test_conflicts_retained_even_at_half_yuan(self):
        self.rows[1]["turnover_cny_reported"] = 130.50
        self.quote[0][1] = "1.301"
        notes = compare(self.rows, self.quote, self.days)
        self.assertEqual(notes["turnover_outside_range"], self.days[1:])
        self.assertEqual(notes["price_conflict"], self.days[1:])
        self.assertFalse(notes["difference_above_half_yuan"])

    def test_missing_status_or_duplicate_quote_refused(self):
        with self.assertRaises(ValueError):
            compare(self.rows[:1], self.quote, self.days)
        with self.assertRaises(ValueError):
            compare(self.rows, self.quote * 2, self.days)

    @unittest.skipUnless(all(importlib.util.find_spec(k) for k in ("bs4", "pyarrow", "pandas")), "data extras")
    def test_split_requires_known_terms_and_next_session(self):
        html = """<title>ETF(159907)</title>
            <table><tr><th>年份</th><th>除息日</th></tr><tr><td>暂无分红信息!</td></tr></table>
            <table><tr><th>年份</th><th>拆分折算日</th><th>拆分折算比例</th></tr>
            <tr><td>2024</td><td>2024-03-29</td><td>1:2.0000</td></tr></table>"""
        proof = dict(symbol="159907", shares_multiplier=2, effective_date=self.days[0],
                     announcement_date="2024-03-26", first_adjusted_session=self.days[1],
                     effective_phase="end_of_day")
        cfg = dict(start="2023-12-29", end="2024-12-31", split=proof)
        events, proofs = actions(html, "159907", cfg)
        self.rows[1]["preclose"] = .65
        _, checks, failures = reconcile(self.rows, events, proofs)
        self.assertEqual([r["trade_date"] for r in checks], self.days[1:])
        self.assertFalse(failures)
        with self.assertRaises(ValueError):
            actions(html.replace("1:2", "1:3"), "159907", cfg)
        with self.assertRaises(ValueError):
            actions(html, "510050", cfg)

    def test_supplement_disallows_amount_changes_and_extra_zero_days(self):
        expected = {self.days[1]: self.rows[1]}
        fields = ["volume_shares_reported", "turnover_cny_reported"]
        quote = (self.days[1], 100, 130)
        self.assertIn(self.days[1], verify_panel(expected, [quote], fields))
        for attempt in ([quote, quote], [quote, (self.days[0], 0, 0)], [(self.days[1], 100, 130.01)]):
            with self.assertRaises(ValueError):
                verify_panel(expected, attempt, fields)
