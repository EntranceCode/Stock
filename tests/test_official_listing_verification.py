"""Official listing-date cross-check opens only explicitly verified ETFs.

An exact equality is required; a missing official entry is never a match. The
series builder must be handed a verification report explicitly, and only the
symbols recorded there as matched may leave fail-closed. Other verification
booleans are not inferred from this cross-check.
"""
from datetime import date
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

PROJECT = Path(__file__).resolve().parents[1]
from hybrid_quant.models import AssetType
from hybrid_quant.snapshot_series import (
    SeriesError, SymbolSource, _build_securities, _load_verified_listing_symbols)

spec = importlib.util.spec_from_file_location(
    "official_listing", PROJECT / "scripts/build_official_listing_verification.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class OfficialComparison(unittest.TestCase):
    def test_exact_equal_dates_only(self):
        evidence = [
            {"symbol": "510010", "listed_on": "2009-12-15"},
            {"symbol": "510050", "listed_on": "2005-02-23"},
            {"symbol": "512390", "listed_on": "2016-02-22"},
        ]
        official = [
            {"FUND_CODE": "510010", "LISTING_DATE": "2009-12-15"},
            {"FUND_CODE": "510050", "LISTING_DATE": "2005-02-24"},
        ]
        rows, counts = check.compare(evidence, official)
        self.assertEqual(counts, {"match": 1, "mismatch": 1,
                                  "missing_official_entry": 1})
        by_symbol = {row["symbol"]: row for row in rows}
        self.assertTrue(by_symbol["510010"]["verified"])
        self.assertFalse(by_symbol["510050"]["verified"])
        self.assertEqual(by_symbol["510050"]["official_listing_date"], "2005-02-24")
        self.assertIsNone(by_symbol["512390"]["official_listing_date"])


class ExplicitReport(unittest.TestCase):
    def test_default_and_empty_report_behaviour(self):
        self.assertEqual(_load_verified_listing_symbols(None), frozenset())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "verification.json"
            path.write_text(json.dumps({"comparisons": [
                {"symbol": "510010", "outcome": "match", "verified": True},
                {"symbol": "510050", "outcome": "mismatch", "verified": False},
                {"symbol": "512390", "outcome": "missing_official_entry",
                 "verified": False},
            ]}), encoding="utf-8")
            self.assertEqual(_load_verified_listing_symbols(path), frozenset({"510010"}))
            path.write_text(json.dumps({"comparisons": []}), encoding="utf-8")
            with self.assertRaises(SeriesError):
                _load_verified_listing_symbols(path)


class BuilderGate(unittest.TestCase):
    def sources(self):
        return [
            SymbolSource(symbol="510010", dataset="etf_evidence",
                         asset_type=AssetType.EQUITY_ETF, rows=(),
                         source_path=Path("x"), exchange="SSE",
                         provider_listed_on=date(2009, 12, 15),
                         provider_tracking_index="上证180"),
            SymbolSource(symbol="600000", dataset="stock_daily",
                         asset_type=AssetType.STOCK, rows=(),
                         source_path=Path("y"), exchange="SSE"),
        ]

    def build(self, verified):
        candidates = {"600000": {"listed_on": date(1999, 11, 10),
                                 "exchange": "SSE", "delist_date": None}}
        assume = frozenset({"lot_size_conventional_default",
                            "settlement_conventional_default"})
        return _build_securities(self.sources(), candidates, assume, verified)

    def test_only_verified_etf_is_opened(self):
        securities, excluded = self.build(frozenset({"510010"}))
        self.assertEqual(excluded, [])
        self.assertTrue(securities["510010"].historical_metadata_verified)
        self.assertTrue(securities["510010"].eligible_for_new_positions)
        self.assertFalse(securities["600000"].eligible_for_new_positions)
        self.assertFalse(securities["600000"].historical_metadata_verified)
        self.assertFalse(securities["510010"].lookthrough_verified)
        self.assertEqual(securities["510010"].tracking_index, "上证180")

    def test_without_a_report_everything_stays_fail_closed(self):
        securities, _ = self.build(frozenset())
        self.assertFalse(securities["510010"].eligible_for_new_positions)
        self.assertFalse(securities["600000"].eligible_for_new_positions)


if __name__ == "__main__":
    unittest.main()
