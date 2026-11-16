"""Official SSE index names replace name-derived tracking indices explicitly.

The builder must be handed a verification report; only symbols with an
official replacement change their tracking_index. No gate boolean is inferred
from an index name, and a stock never gains one from this report.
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
    SeriesError, SymbolSource, _build_securities, _load_official_index_map)

spec = importlib.util.spec_from_file_location(
    "official_index", PROJECT / "scripts/build_official_index_verification.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class OfficialIndexComparison(unittest.TestCase):
    def test_outcomes_and_replacements(self):
        evidence = [
            {"symbol": "510050", "tracking_index": "上证50"},
            {"symbol": "510010", "tracking_index": "上证180"},
            {"symbol": "510020", "tracking_index": None},
            {"symbol": "512390", "tracking_index": "某指数"},
        ]
        official = [
            {"FUND_CODE": "510050", "INDEX_NAME": "上证50指数"},
            {"FUND_CODE": "510010", "INDEX_NAME": "上证180公司治理指数"},
            {"FUND_CODE": "510020", "INDEX_NAME": "上证超级大盘指数"},
        ]
        rows, counts = check.build_comparisons(evidence, official)
        self.assertEqual(counts, {"match": 1, "mismatch": 1,
                                  "no_derived_index": 1,
                                  "missing_official_index": 1})
        by_symbol = {row["symbol"]: row for row in rows}
        self.assertEqual(by_symbol["510050"]["outcome"], "match")
        self.assertEqual(by_symbol["510010"]["outcome"], "mismatch")
        self.assertEqual(by_symbol["510020"]["outcome"], "no_derived_index")
        self.assertEqual(by_symbol["512390"]["outcome"], "missing_official_index")
        # Only rows with a usable official name carry a replacement.
        self.assertTrue(by_symbol["510010"]["replace_with_official"])
        self.assertEqual(by_symbol["510010"]["replacement_index"],
                         "上证180公司治理指数")
        self.assertFalse(by_symbol["512390"]["replace_with_official"])
        self.assertIsNone(by_symbol["512390"]["replacement_index"])

    def test_empty_markers_are_not_replacements(self):
        self.assertIsNone(check.replacement_index(None))
        self.assertIsNone(check.replacement_index("--"))
        self.assertEqual(check.replacement_index("上证50指数"), "上证50指数")

    def test_normalisation_keeps_modifiers(self):
        self.assertEqual(check.normalize("上证180公司治理指数"), "上证180公司治理")
        self.assertNotEqual(check.normalize("上证180"),
                            check.normalize("上证180公司治理指数"))


class ExplicitIndexReport(unittest.TestCase):
    def test_default_and_empty_report_behaviour(self):
        self.assertEqual(_load_official_index_map(None), {})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "verification.json"
            path.write_text(json.dumps({"comparisons": [
                {"symbol": "510010", "replace_with_official": True,
                 "replacement_index": "上证180公司治理指数"},
                {"symbol": "512390", "replace_with_official": False,
                 "replacement_index": None},
            ]}), encoding="utf-8")
            self.assertEqual(_load_official_index_map(path),
                             {"510010": "上证180公司治理指数"})
            path.write_text(json.dumps({"comparisons": []}), encoding="utf-8")
            with self.assertRaises(SeriesError):
                _load_official_index_map(path)


class BuilderIndexReplacement(unittest.TestCase):
    def sources(self):
        return [
            SymbolSource(symbol="510010", dataset="etf_evidence",
                         asset_type=AssetType.EQUITY_ETF, rows=(),
                         source_path=Path("x"), exchange="SSE",
                         provider_listed_on=date(2009, 12, 15),
                         provider_tracking_index="上证180"),
            SymbolSource(symbol="510020", dataset="etf_evidence",
                         asset_type=AssetType.EQUITY_ETF, rows=(),
                         source_path=Path("z"), exchange="SSE",
                         provider_listed_on=date(2010, 1, 1),
                         provider_tracking_index=None),
            SymbolSource(symbol="600000", dataset="stock_daily",
                         asset_type=AssetType.STOCK, rows=(),
                         source_path=Path("y"), exchange="SSE"),
        ]

    def build(self, official_index, verified=frozenset()):
        candidates = {"600000": {"listed_on": date(1999, 11, 10),
                                 "exchange": "SSE", "delist_date": None}}
        assume = frozenset({"lot_size_conventional_default",
                            "settlement_conventional_default"})
        return _build_securities(self.sources(), candidates, assume,
                                 verified, official_index)

    def test_official_value_replaces_derived_without_opening_any_gate(self):
        securities, excluded = self.build({"510010": "上证180公司治理指数",
                                           "510020": "上证超级大盘指数"})
        self.assertEqual(excluded, [])
        self.assertEqual(securities["510010"].tracking_index, "上证180公司治理指数")
        self.assertEqual(securities["510020"].tracking_index, "上证超级大盘指数")
        # No boolean changed: nothing is opened by an index replacement.
        self.assertFalse(securities["510010"].eligible_for_new_positions)
        self.assertFalse(securities["510010"].historical_metadata_verified)
        self.assertFalse(securities["510010"].lookthrough_verified)
        self.assertIsNone(securities["600000"].tracking_index)
        self.assertFalse(securities["600000"].eligible_for_new_positions)

    def test_without_a_report_the_derived_value_stays(self):
        securities, _ = self.build({})
        self.assertEqual(securities["510010"].tracking_index, "上证180")
        self.assertIsNone(securities["510020"].tracking_index)


if __name__ == "__main__":
    unittest.main()
