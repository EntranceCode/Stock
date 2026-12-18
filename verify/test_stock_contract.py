"""Offline tests for the core package boundary and the independent archive comparison."""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "eval"))
import causal_engine
import causal_research
import dividends
import run_hybrid
from hybrid_quant import accounting, market_inputs, replay, research
from compare_stock import BASE, SCHEMA, TRADING, compare


class StockBoundaryTests(unittest.TestCase):
    def test_existing_entry_points_use_stock(self):
        self.assertIs(causal_engine.Ledger, replay.Ledger)
        self.assertIs(type(causal_engine.Ledger().account), accounting.Account)
        self.assertIs(causal_research.sessions_from_frame, market_inputs.sessions_from_frame)
        self.assertIs(run_hybrid.run_snapshot, research.run_snapshot)
        self.assertIs(run_hybrid.simulate, research.simulate)
        self.assertEqual(TRADING, research.TRADING_DIGEST)
        self.assertEqual(SCHEMA, research.SCHEMA)
        self.assertEqual(dividends.CATALOG, ROOT / "hybrid_quant/dividends_2024.json")
        with self.assertRaisesRegex(ValueError, "mutually exclusive"):
            run_hybrid.run(ROOT, history=Path("history"), snapshot=Path("snapshot"))

    def test_local_installation_matches_reconciled_core(self):
        receipt = json.loads((ROOT / "docs/stock-parity.json").read_bytes())
        self.assertEqual(Path(research.__file__).resolve().parent, ROOT / "hybrid_quant")
        self.assertNotIn("git+https://github.com/EntranceCode/Stock", (ROOT / "pyproject.toml").read_text("utf8"))
        for name, expected in receipt["code"].items():
            self.assertEqual(hashlib.sha256(Path(research.__file__).with_name(name).read_bytes()).hexdigest(),
                             expected, name)

        for name, expected in receipt["checks"].items():
            body = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(hashlib.sha256(body).hexdigest(), expected, name)

    def test_annual_package_matches_reviewed_selection_and_account(self):
        from hybrid_quant import annual

        receipt = json.loads((ROOT / "docs/annual-audit.json").read_bytes())
        base = json.loads((ROOT / "docs/stock-parity.json").read_bytes())
        self.assertEqual(receipt["stock_commit"], base["stock_commit"])
        self.assertEqual(receipt["core_version"], annual.__version__)
        self.assertEqual(receipt["schema"], annual.SCHEMA)
        self.assertFalse(receipt["backtest_ready"])
        self.assertTrue(receipt["reinitialize_each_year"])
        self.assertEqual(receipt["sealed_sessions"], 0)
        self.assertEqual(receipt["selection_sha256"], annual.SELECTION)
        self.assertEqual(receipt["notices_sha256"], receipt["code"]["annual_notices.json"])
        for name, expected in receipt["code"].items():
            self.assertEqual(hashlib.sha256(annual.PACKAGE.joinpath(name).read_bytes()).hexdigest(), expected, name)
        for name, expected in receipt["checks"].items():
            body = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(hashlib.sha256(body).hexdigest(), expected, name)
        self.assertEqual(set(receipt["years"]), {str(y) for y in annual.COUNTS})
        for year, groups in receipt["years"].items():
            self.assertEqual(set(groups), set(annual.GROUPS))
            self.assertTrue(all(v["sessions"] == annual.COUNTS[int(year)] for v in groups.values()))
        rows = [v for groups in receipt["years"].values() for v in groups.values()]
        self.assertEqual(receipt["account_days"], sum(v["sessions"] for v in rows))
        self.assertEqual(receipt["fills"], sum(v["fills"] for v in rows))

    def test_against_frozen_run_even_if_checksum_is_recomputed(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp) / "run"
            shutil.copytree(BASE, run)
            path = run / "manifest.json"
            manifest = json.loads(path.read_bytes())
            manifest.update(schema=SCHEMA, backtest_ready=False)

            def replace(name, obj):
                data = json.dumps(obj).encode()
                (run / name).write_bytes(data)
                manifest["outputs"][name] = hashlib.sha256(data).hexdigest()
                path.write_text(json.dumps(manifest))

            cfg = json.loads((run / "config.json").read_bytes())
            cfg.update(schema=SCHEMA, backtest_ready=False, trading_sha256=TRADING,
                       snapshot_sha256="0" * 64, core_version="fixture")
            replace("config.json", cfg)
            result = compare(run)
            self.assertEqual((result["matched_result_files"], result["account_days"], result["fills"]),
                             (33, 968, 42))
            orders = json.loads((run / "mixed_orders.json").read_bytes())
            orders[0]["shares"] += 100
            replace("mixed_orders.json", orders)
            with self.assertRaisesRegex(ValueError, "mixed_orders"):
                compare(run)
