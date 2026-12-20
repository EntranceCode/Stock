"""The public review is portable. Private market data are never required by the suite."""
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from hybrid_quant.first_bars import checked, load_reviews, REVIEW, SOURCES
from scripts.audit_first_bars import classify, compare_feeds, diagnose, quotes


ROOT = Path(__file__).resolve().parents[1]
DAYS = [date(1993, 7, day) for day in (9, 12, 13, 14, 15, 16)]
BAR = ((10., 11., 9., 10.), 100.)


class FirstBarTests(unittest.TestCase):
    def test_published_review_and_documents_are_pinned_without_local_data(self):
        config = json.loads((ROOT / "config/datasets.json").read_bytes())
        review = json.loads(checked(ROOT, REVIEW, config["first_bar_review"]["sha256"]))
        sources = json.loads(checked(ROOT, SOURCES, review["sources_sha256"]))
        self.assertFalse(review["backtest_ready"])
        for symbol, case in review["cases"].items():
            self.assertEqual(sources["stocks"][symbol]["listed_on"], case["listed_on"])
            self.assertLess(case["pre_listing_dates"][-1], case["listed_on"])
            last = max(case["pre_listing_dates"] + sum(case["differences"].values(), []))
            self.assertEqual(last, case["quarantine_through"])
            self.assertLessEqual(last, case["checked_until"])

    def test_asymmetric_quotes_missing_days_and_scale_changes_are_not_filled(self):
        early, listing, gap, scale, other, ok = DAYS
        local = {early: BAR, listing: BAR, scale: ((100., 110., 90., 100.), 10.),
                 other: ((10., 11., 9., 10.01), 100.), ok: BAR}
        public = dict.fromkeys(DAYS[1:], BAR)
        case = classify(local, public, listing)
        self.assertEqual(case["differences"], {"missing_local": [str(gap)], "tenfold_price_basis": [str(scale)],
                                                "price_disagreement": [str(other)]})
        self.assertEqual(case["pre_listing_dates"], [str(early)])
        self.assertEqual(case["quarantine_through"], str(other))
        self.assertEqual(case["withheld_local_rows"], 4)
        self.assertNotIn(gap, local)
        self.assertEqual(local[scale][0][0], 100.)
        with self.assertRaisesRegex(ValueError, "boundary"):
            classify(local, {**public, early: BAR}, listing)

    def test_clean_listing_day_is_inclusive_and_not_a_quarantined_observation(self):
        case = classify(dict.fromkeys(DAYS, BAR), dict.fromkeys(DAYS[1:], BAR), DAYS[1])
        self.assertEqual(case["quarantine_through"], str(DAYS[0]))
        self.assertEqual(case["withheld_local_rows"], 1)

    def test_feed_rounding_allowed_but_reordering_duplicates_and_mismatches_fail(self):
        args = (range(1, 6), DAYS[0], DAYS[-1])
        row = [str(DAYS[1]), 10, 11, 9, 10, 100]
        feed = quotes([row], *args)
        compare_feeds(feed, quotes([[*row[:4], 10.005, 100.5]], *args))
        with self.assertRaisesRegex(ValueError, "disagree"):
            compare_feeds(feed, quotes([[*row[:4], 10.01, 100]], *args))
        with self.assertRaisesRegex(ValueError, "day sets"):
            compare_feeds(feed, {DAYS[2]: BAR})
        for values in ([row, row], [row, [str(DAYS[0]), *row[1:]]], [[*row[:4], float("nan"), 100]]):
            with self.assertRaises(ValueError):
                quotes(values, *args)

    def test_cross_code_and_cross_year_matches_remain_diagnostics(self):
        peer = {DAYS[0]: (BAR[0], 99.)}
        local = {DAYS[0]: BAR}
        result = diagnose("000028", local, {"000024": peer}, DAYS[0])
        self.assertEqual(result["same_ohlc"], 1)
        self.assertEqual(result["same_ohlc_and_raw_volume"], 0)
        year = {DAYS[0].replace(year=1994): BAR}
        self.assertEqual(diagnose("001872", local, {"001872": year}, DAYS[0])["next_year_same_ohlc"], 1)
        self.assertEqual(local, {DAYS[0]: BAR})

    def test_missing_or_replaced_receipt_is_an_error(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            registry = SimpleNamespace(project_root=root, config={})
            self.assertEqual(load_reviews(registry), {})
            registry.config["first_bar_review"] = {"sha256": sha256(b"original").hexdigest()}
            with self.assertRaises(FileNotFoundError):
                load_reviews(registry)
            (root / REVIEW).parent.mkdir()
            (root / REVIEW).write_bytes(b"altered")
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                load_reviews(registry)
            with self.assertRaisesRegex(ValueError, "outside"):
                checked(root, "../external", "0" * 64)
