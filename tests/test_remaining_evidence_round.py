"""Latest first-party evidence registrations and their honesty boundaries."""
import json
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
CHARTER = (PROJECT / "data/external/listing_history_cninfo/20261202T103904Z_c3f8db11"
           / "listing_evidence.json")
CH09614 = (PROJECT / "data/external/listing_history_cninfo/20261202T103823Z_3d59db45"
           / "manifest.json")


class RemainingEvidence(unittest.TestCase):
    def test_600614_charter_confirms_official_a_share_date(self):
        data = json.loads(CHARTER.read_text(encoding="utf-8"))
        self.assertEqual(data["symbol"], "600614")
        self.assertIn("1992年8月28日", data["evidence_quote"])
        self.assertIn("1992年7月28日", data["evidence_quote"])
        self.assertIn("A-share listing", data["mapping"]["official_1992-08-28"])
        self.assertIn("unresolved", data["mapping"]["provider_1992-06-13"])
        self.assertEqual(data["gate_action"], "unchanged")

    def test_600614_charter_files_are_stored(self):
        manifest = json.loads(CH09614.read_text(encoding="utf-8"))
        files = [f for f in manifest["files"] if f["symbol"] == "600614"]
        self.assertGreaterEqual(len(files), 3)
        for item in files:
            self.assertTrue(Path(item["path"]).is_file())
            self.assertEqual(len(item["sha256"]), 64)


if __name__ == "__main__":
    unittest.main()
