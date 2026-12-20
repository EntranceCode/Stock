"""Portable regressions for the limited January 2024 evidence replay."""
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import unittest

from scripts.build_daily_window import (CASH, OHLC, PAGES, SOURCES, check_events, checked,
                                        reconcile)

ROOT = Path(__file__).resolve().parents[1]


class WindowReconciliation(unittest.TestCase):
    def setUp(self):
        self.days = [date(2023, 6, 27), date(2023, 6, 28)]
        self.ticker = "sh.600744"
        self.rows = [dict(trade_date=d, symbol="600744", exchange="SSE", open=10, high=10,
                          low=10, close=10, preclose=10, volume_shares_reported=100,
                          turnover_cny_reported=1000, provider_trade_status=1, provider_is_st=0)
                     for d in self.days]
        self.local = [dict(r) for r in self.rows]
        self.reference = [[str(d), self.ticker, "30", "30", "30", "30", "1"] for d in self.days]

    def verify(self):
        return reconcile(self.ticker, self.days, self.rows, self.local, None, self.reference, {})

    def test_anchor_not_published_and_no_inherited_price_scale(self):
        enriched, prices = self.verify()
        self.assertEqual([r["trade_date"] for r in enriched], self.days[1:])
        self.assertEqual(prices[0]["close_adjusted"], 10)
        self.assertNotIn("buyable", enriched[0])
        self.assertNotIn("sellable", enriched[0])

    def test_stale_reply_wrong_exchange_and_duplicate_date_rejected(self):
        for column, value in [(0, str(self.days[0])), (1, "sz.001872"), (1, "sz.600744"), (6, "3")]:
            with self.subTest(column=column, value=value), self.assertRaisesRegex(ValueError, "Identity"):
                original = self.reference[1][column]
                self.reference[1][column] = value
                try:
                    self.verify()
                finally:
                    self.reference[1][column] = original

    def test_absent_anchor_or_date_gap_cannot_be_filled(self):
        self.rows.pop(0)
        with self.assertRaisesRegex(ValueError, "Date or identity gap"):
            self.verify()

    def test_no_synthetic_halt_turnover_or_unexplained_reference_close(self):
        for key, value in [("provider_trade_status", 0), ("provider_is_st", None),
                           ("volume_shares_reported", 0), ("turnover_cny_reported", 5000),
                           ("preclose", 9.99), ("close", 9.98)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.rows[1] = dict(self.local[1], **{key: value})
                self.verify()

    def test_single_adjusted_field_drift_even_without_event_fails(self):
        self.reference[1][2] = "30.01"
        with self.assertRaisesRegex(ValueError, "Adjustment drift"):
            self.verify()

    def test_cash_transition_needs_both_price_paths_and_reviewed_event(self):
        for i in range(2):
            self.local[i]["symbol"] = self.rows[i]["symbol"] = "001872"
            self.local[i]["exchange"] = self.rows[i]["exchange"] = "SZSE"
            self.reference[i][1] = "sz.001872"
        self.rows[1]["preclose"] = 9.55
        self.reference[1][2:6] = [str(30 * 10 / 9.55)] * len(OHLC)
        product = [dict(symbol="001872", trade_date=d, adjustment_factor=f,
                        close_raw=10, close_adjusted=10*f)
                   for d, f in zip(self.days, (2, 2 * 10 / 9.55))]
        event = dict(symbol="001872", ex_date=self.days[1], shares_multiplier=1, asset_type="stock",
                     effective_date_unknown=False, cash_per_old_unit_gross=0.45)
        cash = check_events("001872", self.days, [event])
        for events in ([], [event, event], [dict(event, shares_multiplier=2)],
                       [dict(event, cash_per_old_unit_gross=0.3)]):
            with self.assertRaises(ValueError):
                check_events("001872", self.days, events)
        args = ("sz.001872", self.days, self.rows, self.local, product, self.reference, cash)
        self.assertEqual(reconcile(*args)[1][0]["close_adjusted"], product[1]["close_adjusted"])
        product[1]["close_adjusted"] = 20
        with self.assertRaisesRegex(ValueError, "Registered adjustment drift"):
            reconcile(*args)

    def test_public_summary_matches_pins_counts_and_scope_without_raw_data(self):
        review = json.loads((ROOT / "reports/daily-window-review.json").read_bytes())
        body = checked(ROOT, SOURCES, review["research_window"]["evidence_sha256"])
        pins = json.loads(body)
        self.assertEqual(set(pins["notices"]), set(PAGES))
        self.assertEqual(set(review["evidence"]), set(CASH))
        self.assertEqual(review["after"]["included"], pins["symbols"])
        self.assertEqual(set(review["before"]["included"]), set(pins["symbols"]) - set(CASH))
        self.assertFalse(review["backtest_ready"])
        self.assertIn("window_limited_evidence_research_only", review["gaps"])
        self.assertEqual((review["sessions"], review["trailing_window"]), (22, 260))
        self.assertEqual(review["unchanged_bar_references"], 5 * 22 * 260)
        self.assertEqual(review["total_bar_references"], 8 * 22 * 260)
        for code, record in review["evidence"].items():
            self.assertEqual(record["cash_ex_dates"], [str(d) for d in CASH[code]])
            self.assertEqual(record["enriched_rows"], 281)
            self.assertEqual(record["verified_preclose_transitions"], 281)
            self.assertEqual(record["wire_rows"], 282)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            checked(ROOT, SOURCES, sha256(b"foreign batch").hexdigest())
