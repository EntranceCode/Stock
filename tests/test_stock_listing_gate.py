"""Stock identity gate opens only on an exact two-provider listing cross-check.

The report is supplied explicitly; matched stocks leave fail-closed, while a
disagreement or a stock absent from the report stays closed. No other boolean
or the stock's tracking index is inferred from the listing cross-check.
"""
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest

from hybrid_quant.models import AssetType
from hybrid_quant.snapshot_series import (
    SeriesError, SymbolSource, _build_securities, _load_verified_stock_symbols)


class StockListingGate(unittest.TestCase):
    def sources(self):
        return [
            SymbolSource(symbol="600000", dataset="stock_daily",
                         asset_type=AssetType.STOCK, rows=(),
                         source_path=Path("x"), exchange="SSE"),
            SymbolSource(symbol="600018", dataset="stock_daily",
                         asset_type=AssetType.STOCK, rows=(),
                         source_path=Path("y"), exchange="SSE"),
            SymbolSource(symbol="510010", dataset="etf_evidence",
                         asset_type=AssetType.EQUITY_ETF, rows=(),
                         source_path=Path("z"), exchange="SSE",
                         provider_listed_on=date(2009, 12, 15),
                         provider_tracking_index="上证180"),
        ]

    def build(self, stock_verified=()):
        candidates = {
            "600000": {"listed_on": date(1999, 11, 10), "exchange": "SSE", "delist_date": None},
            "600018": {"listed_on": date(2000, 7, 19), "exchange": "SSE", "delist_date": None},
        }
        assume = frozenset({"lot_size_conventional_default",
                            "settlement_conventional_default"})
        return _build_securities(self.sources(), candidates, assume,
                                 frozenset(), None, frozenset(stock_verified))

    def test_only_verified_stock_is_opened(self):
        securities, excluded = self.build(stock_verified=["600000"])
        self.assertEqual(excluded, [])
        self.assertTrue(securities["600000"].historical_metadata_verified)
        self.assertTrue(securities["600000"].eligible_for_new_positions)
        self.assertFalse(securities["600000"].lookthrough_verified)
        self.assertIsNone(securities["600000"].tracking_index)
        # The mismatch (600018) and the ETF stay fail-closed without an ETF report.
        self.assertFalse(securities["600018"].eligible_for_new_positions)
        self.assertFalse(securities["510010"].eligible_for_new_positions)

    def test_without_a_report_all_stocks_fail_closed(self):
        securities, _ = self.build()
        self.assertFalse(securities["600000"].eligible_for_new_positions)
        self.assertFalse(securities["600018"].eligible_for_new_positions)


class ExplicitStockReport(unittest.TestCase):
    def test_default_and_empty_report_behaviour(self):
        self.assertEqual(_load_verified_stock_symbols(None), frozenset())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "verification.json"
            path.write_text(json.dumps({"comparisons": [
                {"symbol": "600000", "outcome": "match", "verified": True},
                {"symbol": "600018", "outcome": "mismatch", "verified": False},
            ]}), encoding="utf-8")
            self.assertEqual(_load_verified_stock_symbols(path), frozenset({"600000"}))
            path.write_text(json.dumps({"comparisons": []}), encoding="utf-8")
            with self.assertRaises(SeriesError):
                _load_verified_stock_symbols(path)


if __name__ == "__main__":
    unittest.main()
