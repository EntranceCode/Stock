"""Violation attribution explains breaches without editing the engine record."""
import importlib.util
from pathlib import Path
import unittest

PROJECT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "diag", PROJECT / "scripts/diagnose_limit_violations.py")
diag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(diag)


def decision(day, violations, approved=None):
    return {"decision_at": day, "actual_limit_violations": violations,
            "approved_weights": approved or {}}


class Attribution(unittest.TestCase):
    def test_cap_pinning_drift_vs_material_breach(self):
        decisions = [
            decision("2024-01-18",
                     [{"constraint": "security_cap", "symbol": "511030",
                       "actual": 0.15011, "limit": 0.15}],
                     {"511030": 0.15}),
            decision("2024-02-01",
                     [{"constraint": "security_cap", "symbol": "511030",
                       "actual": 0.18, "limit": 0.15}],
                     {"511030": 0.15}),
        ]
        rows, counts = diag.classify_violations(decisions, {}, 0.8, 0.05)
        self.assertEqual(rows[0]["kind"], "cap_pinning_drift")
        self.assertEqual(rows[1]["kind"], "material_security_breach")
        self.assertEqual(counts, {"cap_pinning_drift": 1, "material_security_breach": 1})

    def test_portfolio_and_structural(self):
        decisions = [decision("2024-03-04", [
            {"constraint": "equity_cap", "actual": 0.8255, "limit": 0.8},
            {"constraint": "minimum_available_cash", "actual": 0.0348, "limit": 0.05},
            {"constraint": "historical_metadata_unverified", "symbol": "600000", "actual": 0.01},
        ])]
        rows, counts = diag.classify_violations(decisions, {}, 0.8, 0.05)
        kinds = [r["kind"] for r in rows]
        self.assertEqual(kinds, ["portfolio_drift", "portfolio_drift",
                                 "unverified_or_structural"])
        self.assertEqual(counts, {"portfolio_drift": 2,
                                  "unverified_or_structural": 1})

    def test_portfolio_drift_marked_transient_when_next_session_clear(self):
        decisions = [
            decision("2024-03-04",
                     [{"constraint": "equity_cap", "actual": 0.8255, "limit": 0.8}]),
            decision("2024-03-05", []),
        ]
        rows, _ = diag.classify_violations(decisions, {}, 0.8, 0.05)
        self.assertTrue(rows[0]["self_resolved_next_session"])
        self.assertTrue(rows[0]["buffer_would_not_prevent"])
        self.assertTrue(rows[0]["driven_by_existing_positions_not_target"])

    def test_portfolio_drift_persistent_not_marked_transient(self):
        decisions = [
            decision("2024-03-04",
                     [{"constraint": "equity_cap", "actual": 0.83, "limit": 0.8}]),
            decision("2024-03-05",
                     [{"constraint": "equity_cap", "actual": 0.82, "limit": 0.8}]),
        ]
        rows, _ = diag.classify_violations(decisions, {}, 0.8, 0.05)
        self.assertFalse(rows[0]["self_resolved_next_session"])

    def test_no_violations_empty(self):
        rows, counts = diag.classify_violations([], {}, 0.8, 0.05)
        self.assertEqual(rows, [])
        self.assertEqual(counts, {})


if __name__ == "__main__":
    unittest.main()
