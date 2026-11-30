"""Official breach attribution and the parameter-neighbourhood comparison."""
import json
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
UPDATE = (PROJECT / "reports/limit-violation-diagnostics/20261130T135851Z_fa854a82"
          / "attribution_update.json")


class AttributionUpdate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(UPDATE.read_text(encoding="utf-8"))

    def test_preliminary_note_was_corrected(self):
        self.assertIn("3 as material", self.data["correction"])
        self.assertEqual(
            self.data["official_diagnosis"]["attribution"]["material_security_breach"], 3)

    def test_buffer_reduces_but_keeps_strict_gates(self):
        comparison = self.data["validation_comparison"]
        self.assertEqual(comparison["baseline"]["violations"], 39)
        self.assertEqual(comparison["cap_buffer_0_98"]["violations"], 8)
        self.assertLess(comparison["cap_buffer_0_98"]["sealed_oos_violations"],
                        comparison["baseline"]["sealed_oos_violations"])
        self.assertEqual(comparison["cap_buffer_0_98"]["gates"],
                         comparison["baseline"]["gates"])

    def test_no_engine_change_or_effectiveness_claim(self):
        self.assertEqual(self.data["gate_action"], "unchanged")
        self.assertFalse(self.data["backtest_ready"])
        self.assertIn("NOT an evidence-gate relaxation", self.data["conclusion"])


if __name__ == "__main__":
    unittest.main()
