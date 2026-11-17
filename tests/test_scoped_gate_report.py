"""Scope aggregation reports only what the official reports already certify."""
import importlib.util
from pathlib import Path
import unittest

PROJECT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "scoped_gate", PROJECT / "scripts/build_scoped_gate_report.py")
scoped = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scoped)


class ScopeReport(unittest.TestCase):
    def setUp(self):
        self.listing = {"comparisons": [
            {"symbol": "510010", "outcome": "match", "verified": True},
            {"symbol": "510020", "outcome": "match", "verified": True},
            {"symbol": "512390", "outcome": "missing_official_entry", "verified": False},
        ]}
        self.index = {"comparisons": [
            {"symbol": "510010", "outcome": "mismatch", "replace_with_official": True,
             "replacement_index": "上证180公司治理指数"},
            {"symbol": "510020", "outcome": "no_derived_index",
             "replace_with_official": True, "replacement_index": "上证超级大盘指数"},
            {"symbol": "512390", "outcome": "missing_official_index",
             "replace_with_official": False, "replacement_index": None},
        ]}

    def test_counts_openable_and_fail_closed(self):
        symbols = ["510010", "510020", "512390", "600000"]
        r = scoped.scope_report(symbols, self.listing, self.index)
        self.assertEqual(r["etf_symbols"], 3)
        self.assertEqual(r["stock_symbols"], 1)
        self.assertEqual(r["listing_outcome_counts"],
                         {"match": 2, "missing_official_entry": 1})
        self.assertEqual(r["index_outcome_counts"],
                         {"mismatch": 1, "no_derived_index": 1,
                          "missing_official_index": 1})
        self.assertEqual(r["openable_etf_count"], 2)
        self.assertEqual(r["openable_etf_symbols"], ["510010", "510020"])
        self.assertEqual(r["fail_closed_etf_symbols"],
                         [{"symbol": "512390",
                           "listing_outcome": "missing_official_entry"}])
        self.assertEqual(r["official_index_replacements_available"], 2)

    def test_absent_from_report_stays_fail_closed(self):
        r = scoped.scope_report(["510010", "159915"], self.listing, self.index)
        self.assertEqual(r["openable_etf_symbols"], ["510010"])
        self.assertEqual(r["fail_closed_etf_symbols"],
                         [{"symbol": "159915", "listing_outcome": "absent"}])
        self.assertEqual(r["index_outcome_counts"], {"mismatch": 1, "absent": 1})

    def test_stock_prefix_is_not_treated_as_etf(self):
        self.assertFalse(scoped.is_etf("600000"))
        self.assertTrue(scoped.is_etf("510010"))
        self.assertTrue(scoped.is_etf("159915"))


if __name__ == "__main__":
    unittest.main()
