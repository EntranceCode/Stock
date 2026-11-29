"""Restatement-evidence classification names candidate evidence, never proof."""
import importlib.util
from pathlib import Path
import sys
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "scripts"))
sys.path.insert(0, str(PROJECT / ".deps/parquet"))
spec = importlib.util.spec_from_file_location(
    "rse", PROJECT / "scripts/verify_roe_restatement_evidence.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class NextYearSamePeriod(unittest.TestCase):
    def test_half_year_report(self):
        self.assertEqual(mod.next_year_same_period("2018-06-30"), "2019-06-30")

    def test_year_end_report(self):
        self.assertEqual(mod.next_year_same_period("2018-12-31"), "2019-12-31")


class Classification(unittest.TestCase):
    def test_prior_year_column_printing_stored_value_is_candidate_evidence(self):
        # 600265/2018-06-30: stored -55.28; the 2019 report prints -5.32 and -55.28.
        outcome, evidence = mod.classify_prior_year_evidence(
            [-5.32, -55.28], -55.28, "2019-06-30")
        self.assertEqual(outcome, "prior_year_column_prints_stored_value")
        self.assertTrue(evidence["stored_value_found"])
        self.assertEqual(evidence["prior_year_roe_row"], [-5.32, -55.28])

    def test_row_without_stored_value_stays_unexplained(self):
        outcome, evidence = mod.classify_prior_year_evidence(
            [-5.32, -54.74], -55.28, "2019-06-30")
        self.assertEqual(outcome, "prior_year_column_does_not_print_stored_value")
        self.assertFalse(evidence["stored_value_found"])

    def test_missing_next_year_report_leaves_difference_unexplained(self):
        outcome, evidence = mod.classify_prior_year_evidence(None, -55.28, None)
        self.assertEqual(outcome, "no_next_year_same_period_report")
        self.assertFalse(evidence["stored_value_found"])

    def test_none_row_with_existing_report_is_not_evidence(self):
        # A report that never prints the ROE row cannot support the candidate.
        outcome, _ = mod.classify_prior_year_evidence(None, -55.28, "2019-06-30")
        self.assertEqual(outcome, "prior_year_column_does_not_print_stored_value")

    def test_tolerance_matches_verifier_scale(self):
        outcome, _ = mod.classify_prior_year_evidence([-5.32, -55.2804], -55.28, "2019-06-30")
        self.assertEqual(outcome, "prior_year_column_prints_stored_value")

    def test_classification_never_claims_restatement_happened(self):
        for outcome in ("prior_year_column_prints_stored_value",
                        "prior_year_column_does_not_print_stored_value",
                        "no_next_year_same_period_report"):
            self.assertNotIn("restated", outcome)
            self.assertNotIn("restatement", outcome)


class DifferenceUnchanged(unittest.TestCase):
    def test_shared_compare_rows_still_logs_difference(self):
        # The evidence layer never reconciles: the verifier classification stays.
        self.assertEqual(
            mod.rv.compare_rows([-5.32, -54.74], -55.28), "differs_review_required")
        self.assertEqual(mod.rv.compare_rows([-5.32, -55.28], -55.28), "match")


if __name__ == "__main__":
    unittest.main()
