"""ROE vintage check is independent and never reconciles a difference away."""
import importlib.util
from pathlib import Path
import sys
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "scripts"))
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


class RoePercentExtraction(unittest.TestCase):
    def test_percent_suffixed_cells_are_parsed(self):
        # Issuers print ROE cells with a trailing '%'; EPS parser rejects these.
        self.assertEqual(mod.roe_row_values(["0.53%", "-5.19%", "110.21%"]),
                         [0.53, -5.19, 110.21])

    def test_plain_cells_still_parse_no_regression(self):
        # 600265's interim report prints bare numbers; must stay unchanged.
        self.assertEqual(mod.roe_row_values(["-54.74", "-103.64"]),
                         [-54.74, -103.64])

    def test_non_numeric_tokens_rejected(self):
        self.assertEqual(mod.roe_row_values(["增加", "个百分点", "--", ""]), [])

    def test_value_among_multi_columns_matches(self):
        # 000695/2018Q3 stored 10.46 is the 3rd printed column.
        self.assertEqual(
            mod.compare_rows(mod.roe_row_values(["14.43%", "12.1%", "10.46%", "12.81%"]), 10.46),
            "match")

    def test_percent_cells_still_flag_a_difference(self):
        self.assertEqual(
            mod.compare_rows(mod.roe_row_values(["-54.74%", "-103.64%"]), -55.28),
            "differs_review_required")


if __name__ == "__main__":
    unittest.main()
