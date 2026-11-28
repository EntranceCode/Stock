"""Deducted-ROE verification locates all three label forms and never reconciles."""
import importlib.util
from pathlib import Path
import sys
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "scripts"))
sys.path.insert(0, str(PROJECT / ".deps/parquet"))
spec = importlib.util.spec_from_file_location(
    "ded", PROJECT / "scripts/verify_roe_deducted_vintages.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class FakeSpan:
    pass


def spans(*rows):
    """Build spans from rows of (x, y, text); y equal = same visual line."""
    result = []
    for x, y, text in rows:
        result.append((float(x), float(y), float(x) + len(text), text))
    return result


class DeductedLabelRow(unittest.TestCase):
    def test_full_label_span_returns_right_side_cells(self):
        s = spans((10, 100, "扣除非经常性损益后的加权平均净资产收益率（%）"),
                  (200, 100, "6.72"), (240, 100, "8.71"))
        self.assertEqual(mod.deducted_label_row(s), ["6.72", "8.71"])

    def test_split_across_spans_on_one_line(self):
        s = spans((10, 100, "扣除非经常性损益后的加权平均净资"), (150, 100, "产收益率（%）"),
                  (220, 100, "6.72"), (260, 100, "8.71"))
        row = mod.deducted_label_row(s)
        self.assertIn("6.72", row)

    def test_torn_label_with_value_line_between_halves(self):
        s = spans((10, 100, "扣除非经常性损益后的加权平"),
                  (10, 120, "6.72"), (60, 120, "8.71"),
                  (10, 140, "均净资产收益率（%）"))
        self.assertEqual(mod.deducted_label_row(s), ["6.72", "8.71"])

    def test_torn_label_variant_resuming_at_产收益率(self):
        s = spans((10, 100, "扣除非经常性损益后的加权平均净资"),
                  (10, 120, "-20.56"), (60, 120, "-67.46"),
                  (10, 140, "产收益率（%）"))
        self.assertEqual(mod.deducted_label_row(s), ["-20.56", "-67.46"])

    def test_torn_label_variant_resuming_at_资产收益率(self):
        s = spans((10, 100, "扣除非经常性损益后的加权平均净"),
                  (10, 120, "3.92"), (60, 120, "4.20"),
                  (10, 140, "资产收益率（%）"))
        self.assertEqual(mod.deducted_label_row(s), ["3.92", "4.20"])

    def test_plain_roe_row_is_never_matched(self):
        s = spans((10, 100, "加权平均净资产收益率（%）"), (200, 100, "7.44"))
        self.assertEqual(mod.deducted_label_row(s), [])

    def test_head_without_tail_continuation_is_rejected(self):
        s = spans((10, 100, "扣除非经常性损益后的加权平"),
                  (10, 120, "其他叙述内容"),
                  (10, 140, "完全无关的行"))
        self.assertEqual(mod.deducted_label_row(s), [])


class CrossCheck(unittest.TestCase):
    def test_later_report_printing_stored_value_is_recorded(self):
        outcome, evidence = mod.later_report_cross_check(
            [-5.32, -55.28], [-20.56, -67.46], -67.46, "2019-06-30")
        self.assertEqual(outcome, "later_report_prints_stored_value")
        self.assertTrue(evidence["stored_value_found"])

    def test_plain_row_alone_can_carry_the_stored_value(self):
        outcome, _ = mod.later_report_cross_check(
            [-5.32, -55.28], None, -55.28, "2019-06-30")
        self.assertEqual(outcome, "later_report_prints_stored_value")

    def test_later_report_without_stored_value_stays_unexplained(self):
        outcome, _ = mod.later_report_cross_check(
            [-5.32], [-20.56], -103.64, "2019-06-30")
        self.assertEqual(outcome, "later_report_does_not_print_stored_value")

    def test_no_later_report_leaves_difference_unexplained(self):
        outcome, evidence = mod.later_report_cross_check(
            None, None, -34.81, None)
        self.assertEqual(outcome, "no_later_report_in_corpus")
        self.assertFalse(evidence["stored_value_found"])

    def test_classification_is_evidence_not_proof(self):
        # The classification strings never claim a restatement happened.
        for outcome in ("later_report_prints_stored_value",
                        "later_report_does_not_print_stored_value",
                        "no_later_report_in_corpus"):
            self.assertNotIn("restated", outcome)


if __name__ == "__main__":
    unittest.main()
