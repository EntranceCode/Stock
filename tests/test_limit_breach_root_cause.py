"""Root cause of actual limit breaches is registered, never silently fixed."""
import json
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
ROOT = PROJECT / "reports/limit-violation-diagnostics/20261130T130304Z_92aff350/root_cause.json"


class BreachRootCause(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(ROOT.read_text(encoding="utf-8"))

    def test_counts_match_full_validation(self):
        self.assertEqual(sum(self.data["violation_counts"].values()), 39)
        self.assertEqual(self.data["violation_counts"]["security_cap"], 35)

    def test_cap_at_target_is_dominant(self):
        evidence = self.data["security_cap_evidence"]
        self.assertEqual(evidence["total"], 35)
        self.assertGreaterEqual(evidence["approved_exactly_at_cap"], 30)
        self.assertGreaterEqual(evidence["no_order_for_symbol_that_day"], 18)

    def test_fixes_are_candidates_not_applied(self):
        self.assertEqual(self.data["gate_action"], "unchanged")
        self.assertFalse(self.data["backtest_ready"])
        self.assertIn("design-level", self.data["root_cause_classification"])
        source = (PROJECT / "scripts/register_limit_breach_root_cause.py").read_text(
            encoding="utf-8")
        self.assertIn("engine/gates/reports unchanged", source)


if __name__ == "__main__":
    unittest.main()
