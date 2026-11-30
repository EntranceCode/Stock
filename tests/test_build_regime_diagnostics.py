"""Regime diagnostics describe labels, never strategy performance."""
import importlib.util
from pathlib import Path
import unittest

PROJECT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "brd", PROJECT / "scripts/build_regime_diagnostics.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class Diagnostics(unittest.TestCase):
    def test_episode_durations_and_transitions(self):
        labels = [
            {"date": "d1", "regime": "bull", "close": 100},
            {"date": "d2", "regime": "bull", "close": 110},
            {"date": "d3", "regime": "bear", "close": 90},
            {"date": "d4", "regime": "bear", "close": 80},
        ]
        stats = mod.diagnostics(labels)
        self.assertEqual(stats["state_summary"]["bull"]["episodes"], 1)
        self.assertEqual(stats["state_summary"]["bull"]["total_sessions"], 2)
        self.assertEqual(stats["transitions"]["bull->bear"], 1)
        self.assertAlmostEqual(
            stats["state_summary"]["bull"]["index_daily_return_mean"], 0.10)

    def test_null_regime_does_not_create_transition(self):
        labels = [
            {"date": "d1", "regime": "bull", "close": 100},
            {"date": "d2", "regime": None, "close": 100},
            {"date": "d3", "regime": "bull", "close": 110},
        ]
        stats = mod.diagnostics(labels)
        self.assertEqual(stats["state_summary"]["bull"]["episodes"], 2)
        self.assertEqual(stats["transitions"]["bull->bull"], 0)

    def test_no_performance_claim(self):
        source = Path(PROJECT / "scripts/build_regime_diagnostics.py").read_text(
            encoding="utf-8")
        self.assertIn("NOT strategy performance", source)
        self.assertIn("no strategy ledger", source)


if __name__ == "__main__":
    unittest.main()
