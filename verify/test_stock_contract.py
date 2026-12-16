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
        self.assertEqual(json.loads(dividends.CATALOG.read_bytes()),
                         json.loads((ROOT / "eval/dividends_2024.json").read_bytes()))
        with self.assertRaisesRegex(ValueError, "mutually exclusive"):
            run_hybrid.run(ROOT, history=Path("history"), snapshot=Path("snapshot"))

    def test_pinned_installation_matches_reconciled_core(self):
        receipt = json.loads((ROOT / "docs/stock-parity.json").read_bytes())
        requirement = "stock-hybrid-quant @ git+https://github.com/EntranceCode/Stock.git@" + receipt["stock_commit"]
        self.assertIn(requirement, (ROOT / "requirements.txt").read_text().splitlines())
        for name, expected in receipt["code"].items():
            self.assertEqual(hashlib.sha256(Path(research.__file__).with_name(name).read_bytes()).hexdigest(),
                             expected, name)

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
