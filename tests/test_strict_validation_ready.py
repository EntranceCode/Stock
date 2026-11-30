"""Contract for evidence-as-is strategy validation readiness.

This does NOT assert any return, effectiveness, or module-complementarity
claim. It only pins that a strict (non-relaxed) validation run exists and
reports the full section 10.2/10.3 grid, actual limit breaches and caveats.
"""
import json
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
RUN = PROJECT / "reports/full-validation/20261130T120119Z_7962fb77.json"


class StrictValidationReady(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(RUN.read_text(encoding="utf-8"))

    def test_strict_gates_not_relaxed(self):
        self.assertEqual(self.data["gates"], "as_evidence_leaves_them")
        self.assertEqual(self.data["relaxation_scope"], [])

    def test_real_orders_were_placed(self):
        self.assertGreater(self.data["strategy_gate_diagnostics"]["orders"], 0)
        self.assertGreater(self.data["ablations"]["hybrid_full"]["fills"], 0)

    def test_section_10_2_grid_complete(self):
        self.assertEqual(set(self.data["ablations"]),
                         {"hybrid_full", "stock_only", "etf_only",
                          "defensive_only", "no_stock"})
        self.assertTrue(self.data["benchmark"])
        self.assertTrue(self.data["risk_matched_static"])
        self.assertGreaterEqual(len(self.data["slippage_sensitivity"]), 4)
        self.assertGreaterEqual(len(self.data["pressure_scenarios"]), 9)

    def test_sealed_out_of_sample_window(self):
        split = self.data["time_split"]
        self.assertEqual(set(split), {"full", "train_60", "sealed_oos_20"})
        self.assertGreater(split["sealed_oos_20"]["sessions"], 90)
        self.assertGreater(split["sealed_oos_20"]["orders"], 0)

    def test_actual_limit_breaches_are_disclosed(self):
        self.assertGreater(self.data["time_split"]["full"]["actual_limit_violations"], 0)
        self.assertTrue(any("Not evidence of strategy effectiveness" in c
                            for c in self.data["caveats"]))

    def test_no_effectiveness_claim_in_caveats(self):
        for caveat in self.data["caveats"]:
            self.assertNotIn("策略有效", caveat)


if __name__ == "__main__":
    unittest.main()
