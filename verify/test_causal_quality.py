import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "eval"))
import ic
spec = importlib.util.spec_from_file_location("causal_quality", ROOT / "store/check.py")
quality = importlib.util.module_from_spec(spec)
spec.loader.exec_module(quality)


class QualityTests(unittest.TestCase):
    def row(self):
        return {"code": "sh.600000", "date": "2024-01-02", "open": 10., "high": 10., "low": 10., "close": 10.,
                "volume": 100, "amount": 1000., "tradestatus": 1, "adj_ratio": 1., "limit_up": 11., "limit_down": 9.}

    def test_missing_adjustment_fails_gate_and_is_quarantined(self):
        report, bad = quality.assess(pd.DataFrame([{**self.row(), "adj_ratio": float("nan")}]))
        self.assertFalse(report["checks_pass"])
        self.assertEqual(report["invalid_adjustment_rows"], 1)
        self.assertIn("invalid_adjustment", bad["reason"].tolist())

    def test_bad_OHLC_missing_status_and_negative_volume_fail(self):
        for change in ({"high": 9}, {"tradestatus": None}, {"volume": -1}):
            report, _ = quality.assess(pd.DataFrame([{**self.row(), **change}]))
            self.assertFalse(report["checks_pass"])

    def test_index_data_is_counted_separately_from_stock_gate(self):
        frame = pd.DataFrame([self.row(), {**self.row(), "code": "sz.399008", "adj_ratio": None, "high": 0}])
        report, _ = quality.assess(frame)
        self.assertEqual((report["input_codes"], report["codes"], report["excluded_non_stock_rows"]), (2, 1, 1))
        self.assertTrue(report["checks_pass"])

    def test_quality_entry_returns_nonzero_and_preserves_previous_versions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / "data/raw/year=2024"
            folder.mkdir(parents=True)
            pq.write_table(pa.Table.from_pandas(pd.DataFrame([self.row()]), preserve_index=False), folder / "part-00000.parquet")
            self.assertEqual(quality.main(["--root", str(root)]), 0)
            original = next((root / "reports/quality").glob("*/audit.json"))
            content = original.read_bytes()
            pq.write_table(pa.Table.from_pandas(pd.DataFrame([{**self.row(), "adj_ratio": None}]), preserve_index=False), folder / "part-00000.parquet")
            self.assertEqual(quality.main(["--root", str(root)]), 1)
            self.assertEqual(original.read_bytes(), content)
            self.assertEqual(len(list((root / "reports/quality").glob("*/audit.json"))), 2)
            self.assertEqual(len(ic.load_bad_returns(str(root))), 1)

    def test_quality_pointer_hash_is_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "reports/quality").mkdir(parents=True)
            evidence = root / "bad.parquet"
            evidence.write_bytes(b"bad")
            (root / "reports/quality/latest.json").write_text(json.dumps({"path": str(evidence), "sha256": "0" * 64}), encoding="utf-8")
            with self.assertRaises(ValueError):
                ic.load_bad_returns(str(root))


if __name__ == "__main__":
    unittest.main()
