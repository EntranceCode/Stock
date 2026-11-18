"""ROE vintage check is independent and never reconciles a difference away."""
import importlib.util
from pathlib import Path
import unittest

PROJECT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "roe", PROJECT / "scripts/verify_roe_vintages.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class RoeComparison(unittest.TestCase):
    def test_classification(self):
        self.assertEqual(mod.compare_rows([-24.7, -36.64], -24.7), "match")
        self.assertEqual(mod.compare_rows([-54.74], -55.28), "differs_review_required")
        self.assertEqual(mod.compare_rows([], -55.28), "not_extracted")
        self.assertEqual(mod.compare_rows([-24.7], None), "no_snapshot_row")

    def test_difference_is_not_treated_as_match(self):
        # A 0.54 gap exceeds tolerance and stays a flagged difference.
        self.assertNotEqual(mod.compare_rows([-54.74], -55.28), "match")


if __name__ == "__main__":
    unittest.main()
