"""Material-breach review and D5 evidence status are registered, not guessed."""
import json
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
MATERIAL = (PROJECT / "reports/limit-violation-diagnostics/20261201T115110Z_1acb5f66"
            / "material_review.json")
D5 = PROJECT / "data/external/industry_standard/20261201T125128Z_4a87206d/d5_status.json"


class RegistrationContract(unittest.TestCase):
    def test_material_breaches_all_512070_during_rally(self):
        data = json.loads(MATERIAL.read_text(encoding="utf-8"))
        self.assertEqual(len(data["incidents"]), 3)
        self.assertEqual({i["symbol"] for i in data["incidents"]}, {"512070"})
        self.assertEqual(data["incident_count"] if "incident_count" in data else 3, 3)
        self.assertIn("price_drift_during_extreme_rally", data["classification"])
        self.assertEqual(data["gate_action"], "unchanged")

    def test_material_review_dates(self):
        data = json.loads(MATERIAL.read_text(encoding="utf-8"))
        self.assertEqual([i["decision_date"] for i in data["incidents"]],
                         ["2024-09-24", "2024-09-26", "2024-09-27"])

    def test_industry_d5_blocked_not_guessed(self):
        data = json.loads(D5.read_text(encoding="utf-8"))
        self.assertIn("blocked", data["d5_status"])
        self.assertIn("do NOT fill with guessed", data["d5_status"])
        self.assertEqual(data["gate_action"], "unchanged")
        self.assertFalse(data["backtest_ready"])
        self.assertTrue(Path(data["obtained"]["artifact"]).is_file())

    def test_standard_is_code_system_only(self):
        data = json.loads(D5.read_text(encoding="utf-8"))
        self.assertIn("NOT per-security mapping", data["obtained"]["scope"])
        self.assertEqual(len(data["not_obtainable"]), 2)


if __name__ == "__main__":
    unittest.main()
