"""Special-announcement search classifies candidates and never claims restatement."""
import importlib.util
from pathlib import Path
import sys
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "scripts"))
sys.path.insert(0, str(PROJECT / ".deps/parquet"))
spec = importlib.util.spec_from_file_location(
    "rsa", PROJECT / "scripts/verify_roe_restatement_special_announcements.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class SpecialTitle(unittest.TestCase):
    def test_policy_change_title_matches(self):
        self.assertTrue(mod.is_special_title("关于会计政策变更的公告"))

    def test_error_correction_title_matches(self):
        self.assertTrue(mod.is_special_title("前期会计差错更正公告"))

    def test_new_standards_title_matches(self):
        self.assertTrue(mod.is_special_title("关于执行新金融工具准则的公告"))

    def test_retrospective_adjustment_title_matches(self):
        self.assertTrue(mod.is_special_title("关于会计政策追溯调整的说明"))

    def test_ordinary_report_title_does_not_match(self):
        self.assertFalse(mod.is_special_title("2019年半年度报告（更新后）"))

    def test_html_markup_is_stripped_before_matching(self):
        self.assertTrue(mod.is_special_title("关于<em>会计政策变更</em>的公告"))


class ValueHits(unittest.TestCase):
    def test_snapshot_values_are_detected_with_context(self):
        hits = mod.value_hits("上年同期加权平均净资产收益率为-55.28%，系追溯调整后数据")
        self.assertEqual([h["value"] for h in hits], ["-55.28"])
        self.assertIn("追溯", hits[0]["context"])

    def test_all_four_disputed_values_can_hit(self):
        text = "原披露-54.74 调整为-55.28，扣非由-103.64 调整为-67.46"
        self.assertEqual(sorted(h["value"] for h in mod.value_hits(text)),
                         sorted(["-54.74", "-55.28", "-103.64", "-67.46"]))

    def test_unrelated_text_has_no_hits(self):
        self.assertEqual(mod.value_hits("营业收入较上年增长51.65%"), [])


class Decision(unittest.TestCase):
    def test_no_candidates_is_recorded_without_explanation(self):
        self.assertEqual(mod.decide([], []),
                         "no_special_announcement_in_window")

    def test_candidates_without_pdf_require_manual_review(self):
        outcome = mod.decide([{"announcement_id": "1"}], [])
        self.assertEqual(outcome,
                         "candidates_found_but_no_pdf_extracted_manual_review_required")

    def test_printed_values_trigger_manual_review_classification(self):
        report = [{"value_hits": [{"value": "-55.28"}]}]
        self.assertEqual(
            mod.decide([{"announcement_id": "1"}], report),
            "special_announcement_prints_disputed_values_manual_review_required")

    def test_candidates_without_printed_values_stay_unclassified(self):
        self.assertEqual(mod.decide([{"announcement_id": "1"}], [{"value_hits": []}]),
                         "special_announcements_found_values_not_printed_manual_review_required")

    def test_decisions_never_claim_a_restatement_happened(self):
        for outcome in (mod.decide([], []),
                        mod.decide([{"announcement_id": "1"}], [{"value_hits": []}])):
            self.assertNotIn("restat", outcome)


if __name__ == "__main__":
    unittest.main()
