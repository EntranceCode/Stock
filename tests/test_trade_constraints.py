"""Direction, timing and integrity checks that do not require the market archive."""
from collections import Counter
import csv
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import unittest

from scripts.audit_trade_constraints import (MATRIX, REPORT, SOURCES, check_legacy,
                                             day_record, opening, price_pair)

ROOT = Path(__file__).resolve().parents[1]
OK = "no_model_block"


def example(**updates):
    row = dict(symbol="000514", trade_date=date(2023, 8, 28), open=6.36,
               high=6.36, low=5.70, close=5.79, preclose=5.78,
               provider_trade_status=1, provider_is_st_reported=0)
    row.update(updates)
    return row


class TradeConstraints(unittest.TestCase):
    def test_opening_upper_limit_blocks_buy_even_after_reopening(self):
        for changes, tag in [({}, "intraday"), (dict(close=6.36), "close"),
                             (dict(low=6.36, close=6.36), "all_day")]:
            with self.subTest(tag=tag):
                row = day_record(example(**changes), 5.78, None, False)
                self.assertEqual((row["buy_open"], row["sell_open"]), ("at_upper_limit", OK))
                self.assertEqual(row["upper"], tag)
                self.assertEqual((row["buy_fill"], row["sell_fill"]), ("unknown", "unknown"))

    def test_opening_lower_limit_blocks_only_sell(self):
        self.assertEqual(opening(1, 0, 5.20, 6.36, 5.20), (OK, "at_lower_limit"))
        self.assertEqual(opening(1, 0, 5.21, 6.36, 5.20), (OK, OK))

    def test_closing_at_the_limit_does_not_reject_open_orders(self):
        for changes in [dict(open=5.90, close=6.36), dict(open=5.90, close=5.20, low=5.20)]:
            row = day_record(example(**changes), 5.78, None, False)
            self.assertEqual((row["buy_open"], row["sell_open"]), (OK, OK))

    def test_missing_or_flagged_status_is_never_implicitly_normal(self):
        for status, st, expected in [(None, 0, ("unknown_status",) * 2),
                                     (True, 0, ("unknown_status",) * 2),
                                     (0, None, ("halt_reported",) * 2),
                                     (1, 1, ("ST_buy_excluded", "unknown_ST_band")),
                                     (1, None, ("unknown_risk_warning",) * 2)]:
            self.assertEqual(opening(status, st, 5.90, 6.36, 5.20), expected)
        self.assertEqual(opening(1, 0, 5.90, None, None), ("unknown_price_limit",) * 2)
        self.assertEqual(opening(1, 0, 5.19, 6.36, 5.20), ("outside_reconstructed_price_band",) * 2)
        self.assertEqual(price_pair(example(provider_is_st_reported=1)), (None, None))

    def test_old_half_even_reference_cannot_override_touch_or_change_model(self):
        row = example(trade_date=date(2024, 1, 24), open=3.78, high=4.13, low=3.78,
                      close=4.05, preclose=3.75)
        result = day_record(row, 3.75, (4.12, 3.38), False)
        self.assertEqual(result["legacy_band"], "upper")
        self.assertEqual(result["legacy_outside"], "yes")
        self.assertEqual(result["legacy_open_changed"], "no")
        self.assertEqual(result["upper"], "intraday")
        at_limit = day_record(dict(row, open=4.12), 3.75, (4.12, 3.38), False)
        self.assertEqual(at_limit["legacy_open_changed"], "yes")
        self.assertEqual(at_limit["buy_open"], OK)

    def test_unexplained_price_or_partition_conflict_stops_audit(self):
        with self.assertRaisesRegex(ValueError, "reference close"):
            day_record(example(), 5.79, None, False)
        with self.assertRaisesRegex(ValueError, "outside reconstructed"):
            day_record(example(high=6.37), 5.78, None, False)
        with self.assertRaisesRegex(ValueError, "historical band discrepancy"):
            day_record(example(), 5.78, (6.32, 5.20), False)
        with self.assertRaisesRegex(ValueError, "Provider observations disagree"):
            check_legacy(example(), example(tradestatus=0, is_st=0))

    def test_published_matrix_has_all_sessions_and_keeps_control_separate(self):
        meta = json.loads((ROOT / REPORT).read_bytes())
        pins = (ROOT / SOURCES).read_bytes()
        self.assertEqual(meta["sources_sha256"], sha256(pins).hexdigest())
        self.assertEqual(json.loads(pins)["window_sha256"],
                         sha256((ROOT / "config/daily-window-sources.json").read_bytes()).hexdigest())
        body = (ROOT / MATRIX).read_bytes()
        self.assertEqual(meta["matrix_sha256"], sha256(body).hexdigest())
        rows = list(csv.DictReader(body.decode().splitlines()))
        self.assertIs(meta["backtest_ready"], False)
        self.assertEqual(len(rows), 176)
        self.assertEqual(len({(r["symbol"], r["trade_date"]) for r in rows}), 176)
        self.assertEqual(set(Counter(r["trade_date"] for r in rows).values()), {8})
        self.assertEqual(set(r["symbol"] for r in rows), set(meta["symbols"]))
        self.assertTrue(all(r["trade_date"].startswith("2024-01-") for r in rows))
        self.assertEqual(meta["positive_control"]["trade_date"], "2023-08-28")
        self.assertEqual(meta["positive_control"]["buy_open"], "at_upper_limit")
        self.assertTrue(all(r["buy_fill"] == r["sell_fill"] == "unknown" for r in rows))
        self.assertEqual(meta["counts"]["upper"], {"close": 2, "intraday": 3, "not_touched": 171})
        self.assertEqual(meta["counts"]["lower"]["intraday"], 1)
        for key, counts in meta["counts"].items():
            self.assertEqual(Counter(r[key] for r in rows), counts)
