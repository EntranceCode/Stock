"""ETF listing-date cross-check: exact equality only, no gate opening.

A quote capture that is missing, unparsed, or different from the registered
date must never be recorded as verified; the comparison itself has no side
effect on any security master.
"""
from pathlib import Path
import sys
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

import importlib.util

spec = importlib.util.spec_from_file_location(
    "etf_listing_verification", PROJECT / "scripts/build_etf_listing_verification.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class ListingComparison(unittest.TestCase):
    def test_exact_equality_only(self):
        evidence = [
            {"symbol": "510010", "listed_on": "2009-12-15"},
            {"symbol": "510050", "listed_on": "2005-02-23"},
            {"symbol": "510300", "listed_on": "2012-05-28"},
            {"symbol": "510500", "listed_on": None},
        ]
        quotes = [
            {"symbol": "510010", "listing_date": "2009-12-15", "sha256": "a"},
            {"symbol": "510050", "listing_date": "2005-02-24", "sha256": "b"},
            {"symbol": "510300", "sha256": "c"},
            {"symbol": "510500", "listing_date": "2013-03-15", "sha256": "d"},
        ]
        rows, counts = check.compare_listings(evidence, quotes)
        self.assertEqual(counts, {"match": 1, "mismatch": 1,
                                  "missing_or_unparsed_quote": 1,
                                  "missing_registered_date": 1})
        by_symbol = {row["symbol"]: row for row in rows}
        self.assertTrue(by_symbol["510010"]["verified"])
        self.assertEqual(by_symbol["510010"]["quote_sha256"], "a")
        self.assertFalse(by_symbol["510050"]["verified"])
        self.assertEqual(by_symbol["510050"]["quote_listing_date"], "2005-02-24")
        self.assertEqual(by_symbol["510300"]["outcome"], "missing_or_unparsed_quote")
        self.assertIsNone(by_symbol["510500"]["registered_listed_on"])

    def test_empty_capture_verifies_nothing(self):
        rows, counts = check.compare_listings(
            [{"symbol": "510010", "listed_on": "2009-12-15"}], [])
        self.assertEqual(counts, {"missing_or_unparsed_quote": 1})
        self.assertFalse(rows[0]["verified"])


if __name__ == "__main__":
    unittest.main()
