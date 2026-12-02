"""B-share identity completion via an explicitly labelled alternative source."""
import json
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
ALT = (PROJECT / "reports/stock-listing-verification/alt-source"
       / "20261202T044807Z_e531e4cb/verification.json")
MERGED = (PROJECT / "reports/stock-listing-verification/merged"
          / "20261202T044822Z_c1640a98/verification.json")
PRIMARY = (PROJECT / "reports/stock-listing-verification/full"
           / "20261117T103904Z_cb6ddb62/verification.json")


class IdentityCompletion(unittest.TestCase):
    def test_alternative_source_exact_agreement_only(self):
        data = json.loads(ALT.read_text(encoding="utf-8"))
        self.assertEqual(data["outcome_counts"],
                         {"match": 16, "missing_alternative_second_source": 12})
        for row in data["checks"]:
            if row["verified"]:
                self.assertEqual(row["official_listing_date"],
                                 row["alternative_second_source_date"])
        self.assertIn("NOT an official exchange record", data["caution"])

    def test_merged_report_keeps_provenance_and_no_gate_change(self):
        data = json.loads(MERGED.read_text(encoding="utf-8"))
        self.assertEqual(data["primary_match_count"], 4861)
        self.assertEqual(data["alternative_match_count"], 16)
        self.assertEqual(len(data["comparisons"]), 4877)
        self.assertEqual(data["gate_action"], "unchanged")
        self.assertFalse(data["backtest_ready"])
        sources = {r["verification_source"] for r in data["comparisons"]}
        self.assertEqual(sources, {"primary_baostock",
                                   "alternative_eastmoney_f189"})

    def test_primary_report_unchanged(self):
        data = json.loads(PRIMARY.read_text(encoding="utf-8"))
        from collections import Counter
        counts = Counter(c["outcome"] for c in data["comparisons"])
        self.assertEqual(counts["match"], 4861)
        self.assertEqual(counts["missing_second_source"], 28)


if __name__ == "__main__":
    unittest.main()
