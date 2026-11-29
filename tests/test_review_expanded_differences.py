"""Page-evidence classification never reconciles; it only records a hit."""
import importlib.util
from pathlib import Path
import sys
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "scripts"))
spec = importlib.util.spec_from_file_location(
    "red", PROJECT / "scripts/review_expanded_differences.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class PageEvidence(unittest.TestCase):
    def test_annualized_row_hit_is_recorded(self):
        # 000001 prints 未年化 6.13 and 年化 12.36; the locator took 12.36.
        numbers = mod.page_numbers("加权平均净资产收益率（未年化）6.13\n"
                                   "加权平均净资产收益率（年化）12.36")
        outcome, hit = mod.classify_page_evidence(numbers, 6.13, 0.005)
        self.assertEqual(outcome, "same_page_prints_stored_value")
        self.assertTrue(hit)

    def test_diluted_row_hit_is_recorded(self):
        numbers = mod.page_numbers("基本每股收益（元/股）0.13\n稀释每股收益（元/股）0.12")
        outcome, _ = mod.classify_page_evidence(numbers, 0.12, 0.005)
        self.assertEqual(outcome, "same_page_prints_stored_value")

    def test_absent_value_stays_unexplained(self):
        # 000011/2018-12-31: the page prints 0.9945 but the snapshot has 1.1713.
        numbers = mod.page_numbers("基本每股收益（元/股）0.99451.0453-4.86%0.5954")
        outcome, hit = mod.classify_page_evidence(numbers, 1.1713, 0.005)
        self.assertEqual(outcome, "stored_value_not_printed_on_page")
        self.assertFalse(hit)

    def test_tolerance_matches_the_field_verifier(self):
        numbers = mod.page_numbers("6.13")
        self.assertEqual(mod.classify_page_evidence(numbers, 6.1301, 0.005)[1], True)
        self.assertEqual(mod.classify_page_evidence(numbers, 6.14, 0.005)[1], False)

    def test_no_stored_value_is_a_separate_outcome(self):
        self.assertEqual(mod.classify_page_evidence([1.0], None, 0.005)[0],
                         "no_stored_value")

    def test_classification_never_reconciles_or_claims_a_fix(self):
        for stored in (6.13, 1.1713, None):
            outcome, _ = mod.classify_page_evidence([6.13], stored, 0.005)
            self.assertNotIn("reconciled", outcome)
            self.assertNotIn("restated", outcome)


if __name__ == "__main__":
    unittest.main()
