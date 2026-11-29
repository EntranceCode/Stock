"""Deducted-profit locator covers every observed tear form; plain rows excluded."""
import importlib.util
from pathlib import Path
import sys
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "scripts"))
sys.path.insert(0, str(PROJECT / ".deps/parquet"))
spec = importlib.util.spec_from_file_location(
    "dpv", PROJECT / "scripts/verify_deducted_profit_vintages.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def spans(*rows):
    return [(float(x), float(y), float(x) + len(t), t) for x, y, t in rows]


class Locator(unittest.TestCase):
    def test_full_label_span_returns_right_side_cells(self):
        s = spans((10, 100, "归属于上市公司股东的扣除非经常性损益的净利润（元）"),
                  (300, 100, "-13,998,316.55"), (420, 100, "-18,860,015.70"))
        self.assertEqual(mod.net_row_values(mod.deducted_profit_row(s)),
                         [-13998316.55, -18860015.70])

    def test_values_right_of_head_half_on_the_same_line(self):
        s = spans((10, 100, "归属于上市公司股东的扣除非经常性损益"),
                  (200, 100, "-13,998,316.55"), (320, 100, "25.78%"),
                  (10, 120, "益的净利润（元）"))
        self.assertEqual(mod.net_row_values(mod.deducted_profit_row(s)),
                         [-13998316.55, 25.78])

    def test_first_value_glued_inside_the_head_span(self):
        s = spans((10, 100, "扣除非经常性损益的净-13,645,175.56-38,669,977.03不适用"),
                  (10, 120, "利润（元）"))
        self.assertEqual(mod.net_row_values(mod.deducted_profit_row(s)),
                         [-13645175.56, -38669977.03])

    def test_mid_segment_line_takes_values_from_the_line_above(self):
        s = spans((10, 80, "归属于上市公司股东的"), (200, 80, "57,635.03"),
                  (320, 80, "-6,723,120.19"),
                  (10, 100, "扣除非经常性损益的净"),
                  (10, 120, "利润"))
        self.assertEqual(mod.net_row_values(mod.deducted_profit_row(s)),
                         [57635.03, -6723120.19])

    def test_value_line_between_head_and_tail_halves(self):
        s = spans((10, 100, "归属于上市公司股东的扣除非"),
                  (10, 120, "-80,218,734.49"), (200, 120, "-60,778,591.10"),
                  (10, 140, "经常性损益的净利润（元）"))
        self.assertEqual(mod.net_row_values(mod.deducted_profit_row(s)),
                         [-80218734.49, -60778591.10])

    def test_plain_net_profit_row_is_never_matched(self):
        s = spans((10, 100, "归属于上市公司股东的净利润（元）"),
                  (300, 100, "2,478,794.94"))
        self.assertEqual(mod.deducted_profit_row(s), [])

    def test_deducted_eps_row_is_never_matched(self):
        s = spans((10, 100, "扣除非经常性损益后的基本每股收益（元／股）"),
                  (300, 100, "0.33"), (360, 100, "0.41"))
        self.assertEqual(mod.deducted_profit_row(s), [])

    def test_narrative_mention_line_is_not_treated_as_the_row(self):
        # A footnote repeating the label with a value in narrative form
        # ("…净利润为41,660万元") must not be harvested as the row.
        s = spans((10, 300, "注(2):剔除股权激励费用分摊影响后，2018年1-6月归属于"
                            "上市公司股东的扣除非经常性损益的净利润为41,660万元"))
        self.assertEqual(mod.deducted_profit_row(s), [])

    def test_anchor_branch_falls_through_when_only_narrative_cells_exist(self):
        s = spans((10, 300, "归属于上市公司股东的扣除非经常性损益的净利润为41,660万元"),
                  (10, 100, "归属于上市公司股东的扣除非经常性损益"),
                  (300, 120, "416,600,000.00"),
                  (10, 140, "的净利润（元）"))
        self.assertEqual(mod.net_row_values(mod.deducted_profit_row(s)),
                         [416600000.00])


class Comparison(unittest.TestCase):
    def test_exact_yuan_match(self):
        outcome, unit = mod.compare_values([5414139.6], 5414139.6)
        self.assertEqual(outcome, "match")
        self.assertFalse(unit)

    def test_wan_scale_is_recorded_not_reconciled(self):
        outcome, unit = mod.compare_values([541.41], 5414139.6)
        self.assertEqual(outcome, "printed_at_wan_scale_manual_review_required")
        self.assertTrue(unit)

    def test_different_value_stays_a_difference(self):
        self.assertEqual(mod.compare_values([12345.0], 9876543.21)[0],
                         "differs_review_required")

    def test_no_printed_row_and_no_snapshot_row_are_separate(self):
        self.assertEqual(mod.compare_values(None, 100.0)[0], "not_extracted")
        self.assertEqual(mod.compare_values([100.0], None)[0], "no_snapshot_row")

    def test_classification_never_claims_reconciliation(self):
        for outcome, _ in (mod.compare_values([541.41], 5414139.6),
                           mod.compare_values([12345.0], 9876543.21)):
            self.assertNotIn("reconciled", outcome)
            self.assertNotIn("restat", outcome)


if __name__ == "__main__":
    unittest.main()
