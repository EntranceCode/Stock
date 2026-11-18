"""Restatement review classifies version differences without editing anything."""
import importlib.util
from pathlib import Path
import unittest

PROJECT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "restatement", PROJECT / "scripts/review_financial_restatements.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def doc(kind, date, values, path="x"):
    return {"document_kind": kind, "publication_date": date,
            "title": "t", "path": path, "bytes": 100, "_vals": values}


def extract_by_path(versions):
    by_path = {d["path"]: d["_vals"] for d in versions}
    return lambda p: (by_path.get(str(p), []), 3)


class RestatementReview(unittest.TestCase):
    def test_correction_present_eps_unchanged(self):
        versions = [doc("original_report_candidate", "2018-10-30", [0.2281, 0.1653], "orig"),
                    doc("correction_or_supplement_candidate", "2019-04-17", [0.2281, 0.1653], "corr")]
        r = mod.classify_versions(versions, 0.1653, extract_by_path(versions))
        self.assertEqual(r["classification"], "correction_present_eps_unchanged")
        self.assertTrue(r["stored_matches_any_original"])
        self.assertTrue(r["stored_matches_any_correction"])
        self.assertEqual(r["correction_count"], 1)

    def test_correction_changes_eps(self):
        versions = [doc("original_report_candidate", "2018-10-30", [0.2], "orig"),
                    doc("correction_or_supplement_candidate", "2019-04-17", [0.3], "corr")]
        r = mod.classify_versions(versions, 0.3, extract_by_path(versions))
        self.assertEqual(r["classification"], "correction_changes_eps")
        self.assertFalse(r["stored_matches_any_original"])
        self.assertTrue(r["stored_matches_any_correction"])

    def test_correction_without_eps_is_unresolved_not_a_change(self):
        versions = [doc("original_report_candidate", "2018-03-24", [-0.24, 0.26], "orig"),
                    doc("correction_or_supplement_candidate", "2018-03-27", [], "notice")]
        r = mod.classify_versions(versions, None, extract_by_path(versions))
        self.assertEqual(r["classification"], "correction_unresolved_no_eps_in_correction")

    def test_body_and_full_duplicate_has_no_correction(self):
        versions = [doc("original_report_candidate", "2018-04-27", [0.011], "a"),
                    doc("original_report_candidate", "2018-04-27", [0.011], "b")]
        r = mod.classify_versions(versions, 0.011, extract_by_path(versions))
        self.assertEqual(r["classification"], "single_version_or_body_full_duplicate")
        self.assertEqual(r["correction_count"], 0)

    def test_group_versions_only_periods_with_candidate(self):
        files = [{"symbol": "000695", "report_period_candidate": "2018-09-30", "publication_date": "2018-10-30"},
                 {"symbol": "000695", "report_period_candidate": "2018-09-30", "publication_date": "2019-04-17"},
                 {"symbol": "000695", "report_period_candidate": None}]
        g = mod.group_versions(files)
        self.assertEqual(len(g), 1)
        self.assertEqual(len(g[("000695", "2018-09-30")]), 2)


if __name__ == "__main__":
    unittest.main()
