"""Correction-risk audit classifies honestly and never resolves a difference."""
import importlib.util
from pathlib import Path
import sys
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "scripts"))
spec = importlib.util.spec_from_file_location(
    "chosen_risk", PROJECT / "scripts/audit_chosen_correction_risk.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class TitleRules(unittest.TestCase):
    def test_cancellation_markers_detected(self):
        self.assertEqual(
            mod.cancellation_markers("2018年第三季度报告正文（已取消）"), ["已取消"])
        self.assertEqual(mod.cancellation_markers("2017年年度报告（更新后）"), [])
        self.assertEqual(mod.cancellation_markers("关于撤销部分公告"), ["撤销"])

    def test_shareholder_meeting_correction_is_not_a_statement(self):
        self.assertTrue(mod.is_non_financial_correction("关于2017年年度股东大会更正补充公告"))
        self.assertFalse(mod.is_non_financial_correction("关于2018年第三季度报告更正公告"))


class GroupingAndChoice(unittest.TestCase):
    def entries(self, kind, title, bytes_):
        return {"symbol": "000695", "report_period_candidate": "2018-09-30",
                "document_kind": kind, "title": title, "bytes": bytes_,
                "path": "x", "sha256": "y"}

    def test_group_periods_splits_kinds(self):
        files = [self.entries("original_report_candidate", "正文（已取消）", 100),
                 self.entries("correction_or_supplement_candidate", "正文（更新后）", 90)]
        slot = mod.group_periods(files)[("000695", "2018-09-30")]
        self.assertEqual(len(slot["originals"]), 1)
        self.assertEqual(len(slot["corrections"]), 1)

    def test_choose_original_keeps_largest_bytes_rule(self):
        originals = [self.entries("original_report_candidate", "a", 100),
                     self.entries("original_report_candidate", "b", 200)]
        self.assertEqual(mod.choose_original(originals)["title"], "b")


class VersionConsistency(unittest.TestCase):
    def values(self, eps, roe):
        return {"eps": eps, "roe": roe}

    def test_identical_across_versions(self):
        versions = {"a": self.values([0.2281, 0.1653], [14.43, 10.46]),
                    "b": self.values([0.1653, 0.2281], [10.46, 14.43])}
        self.assertEqual(mod.classify_version_consistency(versions),
                         "headline_values_identical")

    def test_differ_is_recorded_not_reconciled(self):
        versions = {"a": self.values([0.1653], [10.46]),
                    "b": self.values([0.1700], [10.46])}
        self.assertEqual(mod.classify_version_consistency(versions),
                         "headline_values_differ")

    def test_failed_extraction_is_never_treated_as_agreement(self):
        versions = {"a": self.values([0.1653], [10.46]),
                    "b": self.values(None, None)}
        self.assertEqual(mod.classify_version_consistency(versions),
                         "extraction_incomplete")

    def test_empty_versions(self):
        self.assertEqual(mod.classify_version_consistency({}),
                         "no_versions_to_compare")


class SnapshotOutcomes(unittest.TestCase):
    def test_matches_version_set(self):
        versions = {"a": {"eps": [0.2281, 0.1653], "roe": [10.46]}}
        outcomes = mod.classify_snapshot_outcomes(versions, 0.1653, 10.46)
        self.assertEqual(outcomes, {"eps": "matches_version_set",
                                    "roe": "matches_version_set"})

    def test_snapshot_in_only_one_version_still_matches_set(self):
        versions = {"a": {"eps": [0.1653], "roe": []},
                    "b": {"eps": [0.1700], "roe": []}}
        outcomes = mod.classify_snapshot_outcomes(versions, 0.1700, None)
        self.assertEqual(outcomes["eps"], "matches_version_set")
        self.assertEqual(outcomes["roe"], "no_snapshot_row")

    def test_differs_from_every_version(self):
        versions = {"a": {"eps": [0.1653], "roe": []}}
        self.assertEqual(
            mod.classify_snapshot_outcomes(versions, 0.5528, None)["eps"],
            "differs_from_every_version")

    def test_no_extracted_values(self):
        self.assertEqual(
            mod.classify_snapshot_outcomes({"a": {"eps": None, "roe": None}},
                                           0.1653, 10.46),
            {"eps": "not_extracted", "roe": "not_extracted"})


class Decision(unittest.TestCase):
    def test_differ_materializes_risk(self):
        per_period = {"k": {"comparison_basis_risk": True,
                            "version_consistency": "headline_values_differ"}}
        decision, risk, differing = mod.build_decision({"x": per_period["k"]})
        self.assertEqual(decision, "comparison_basis_risk_materialized")

    def test_identical_versions_with_risk_present(self):
        result = {"comparison_basis_risk": True,
                  "version_consistency": "headline_values_identical"}
        decision, risk, differing = mod.build_decision({"k": result})
        self.assertEqual(decision, "risk_present_but_headline_values_stable")
        self.assertEqual(differing, [])

    def test_no_risk_observed(self):
        result = {"comparison_basis_risk": False,
                  "version_consistency": "no_versions_to_compare"}
        decision, risk, _ = mod.build_decision({"k": result})
        self.assertEqual(decision, "no_correction_risk_observed")
        self.assertEqual(risk, [])


if __name__ == "__main__":
    unittest.main()
