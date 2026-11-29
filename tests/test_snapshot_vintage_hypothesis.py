"""Hypothesis classification is evidence-only and never flips an outcome."""
import importlib.util
from pathlib import Path
import sys
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "scripts"))
spec = importlib.util.spec_from_file_location(
    "svh", PROJECT / "scripts/verify_snapshot_vintage_hypothesis.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class Hypothesis(unittest.TestCase):
    def test_next_year_column_hit_supports_the_hypothesis(self):
        # 600265-style: the restated figure lives in next year's column.
        outcome = mod.classify_hypothesis([-5.32, -55.28], -55.28, 0.005)
        self.assertEqual(outcome, "next_year_same_period_prints_stored_value")

    def test_absence_does_not_refute_to_a_fix(self):
        outcome = mod.classify_hypothesis([-54.74], -55.28, 0.005)
        self.assertEqual(outcome, "next_year_same_period_does_not_print_stored_value")

    def test_missing_report_is_recorded_separately(self):
        self.assertEqual(mod.classify_hypothesis(None, -34.81, 0.005),
                         "no_next_year_same_period_report")

    def test_no_stored_value_is_separate(self):
        self.assertEqual(mod.classify_hypothesis([1.0], None, 0.005),
                         "no_stored_value")

    def test_next_year_period_arithmetic(self):
        self.assertEqual(mod.next_year_same_period("2018-06-30"), "2019-06-30")
        self.assertEqual(mod.next_year_same_period("2018-12-31"), "2019-12-31")
        self.assertIsNone(mod.next_year_same_period("bogus"))

    def test_classification_never_reconciles_or_claims_restated_fact(self):
        for values in ([6.13], None):
            outcome = mod.classify_hypothesis(values, 6.13, 0.005)
            self.assertNotIn("reconciled", outcome)
            self.assertNotIn("restated_", outcome)
            self.assertNotIn("verified", outcome)


if __name__ == "__main__":
    unittest.main()
