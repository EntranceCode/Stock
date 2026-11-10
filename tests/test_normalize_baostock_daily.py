"""Tests for normalize_baostock_daily (staging -> registered stock_daily bars)."""
from __future__ import annotations

import importlib
import sys
import unittest
from datetime import date
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))
sys.path.append(str(PROJECT / ".deps/parquet"))
from parquet_support import pa, pq


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(name.replace(".", "_"), PROJECT / "scripts" / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


normalizer = load_script("normalize_baostock_daily.py")


def _write_staging(root: Path, symbol: str, exchange: str, rows: list[dict]) -> None:
    run = root / "data/external/baostock_history" / "run1"
    prices = run / "prices"
    prices.mkdir(parents=True)
    pq.write_table(pa.Table.from_pylist(rows), prices / f"{symbol}_daily.parquet")


class NormalizeBaoStockDailyTest(unittest.TestCase):
    def test_build_keeps_only_active_rows_and_carries_turnover(self):
        normalizer.STAGING_ROOT = self._tmp / "data/external/baostock_history"
        _write_staging(self._tmp, "600000", "SSE", [
            {"trade_date": date(2018, 1, 2), "symbol": "600000", "exchange": "SSE",
             "open": 12.6, "high": 12.7, "low": 12.5, "close": 12.6, "preclose": 12.5,
             "volume_shares_reported": 1000, "turnover_cny_reported": 12600.0,
             "provider_trade_status": 1, "provider_is_st": 0},
            # a halt day: excluded from the traded daily bars.
            {"trade_date": date(2018, 1, 3), "symbol": "600000", "exchange": "SSE",
             "open": 12.6, "high": 12.7, "low": 12.5, "close": 12.6, "preclose": 12.6,
             "volume_shares_reported": 0, "turnover_cny_reported": 0.0,
             "provider_trade_status": 0, "provider_is_st": 0},
        ])
        manifest, manifest_path, problems = normalizer.build(limit=1)
        self.assertEqual(manifest["symbols"], 1)
        self.assertEqual(manifest["rows"], 1)
        record = manifest["files"][0]
        table = pq.read_table(record["path"])
        self.assertEqual(table.column_names, ["trade_date", "symbol", "exchange", "open",
                                              "high", "low", "close", "preclose",
                                              "volume_shares_reported", "turnover_cny_reported",
                                              "provider_trade_status", "provider_is_st"])
        self.assertEqual(table.column("turnover_cny_reported")[0].as_py(), 12600.0)
        self.assertTrue(manifest_path.exists())

    def test_cross_verification_reports_a_dict_without_a_real_registry(self):
        normalizer.STAGING_ROOT = self._tmp / "data/external/baostock_history"
        _write_staging(self._tmp, "600000", "SSE", [
            {"trade_date": date(2018, 1, 2), "symbol": "600000", "exchange": "SSE",
             "open": 12.6, "high": 12.7, "low": 12.5, "close": 12.6, "preclose": 12.5,
             "volume_shares_reported": 1000, "turnover_cny_reported": 12600.0,
             "provider_trade_status": 1, "provider_is_st": 0}])
        manifest, manifest_path, _ = normalizer.build(limit=1)
        result = normalizer.cross_verify(manifest_path)
        self.assertIn("checked", result)
        self.assertIn("mismatches", result)

    def setUp(self):
        import tempfile
        self._tmp = Path(tempfile.mkdtemp())


if __name__ == "__main__":
    unittest.main()
