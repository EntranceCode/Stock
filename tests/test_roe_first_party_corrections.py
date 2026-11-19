"""First-party ROE correction check never infers an orgId or over-claims absence."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import sys

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "scripts"))
spec = importlib.util.spec_from_file_location(
    "roe_first_party", PROJECT / "scripts/verify_roe_first_party_corrections.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def row(aid, title):
    return {"announcement_id": aid, "title": title,
            "publication_date": "2018-08-31", "url": "u/" + aid}


class RoeFirstParty(unittest.TestCase):
    def test_org_id_recovered_from_archived_evidence(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "q.http.json"
            p.write_text(json.dumps({"request_form": {"stock": "600265,gssh0600265"},
                                     "response_body_sha256": "abc"}), encoding="utf-8")
            org, prov = mod.resolve_org_id(p, "600265")
            self.assertEqual(org, "gssh0600265")
            self.assertEqual(prov["stock_field"], "600265,gssh0600265")

    def test_org_id_symbol_mismatch_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "q.http.json"
            p.write_text(json.dumps({"request_form": {"stock": "600265,gssh0600265"}}), encoding="utf-8")
            with self.assertRaises(ValueError):
                mod.resolve_org_id(p, "000001")

    def test_interim_year_and_correction_mark(self):
        self.assertTrue(mod.is_target_interim("2018年半年度报告", 2018))
        self.assertFalse(mod.is_target_interim("2019年半年度报告", 2018))
        self.assertTrue(mod.has_correction_mark("关于2018年半年度报告的更正公告"))
        self.assertFalse(mod.has_correction_mark("2018年半年度报告"))

    def test_only_unrelated_corrections_is_no_filing(self):
        rows = [
            row("1", "2018年半年度报告"),
            row("2", "关于2017年年度股东大会更正补充公告"),
            row("3", "关于股东简式权益变动报告书更正的公告"),
        ]
        cls = mod.classify_filings(rows, 2018)
        self.assertEqual(cls["correction_candidates"], [])
        self.assertEqual(len(cls["target_interim_versions"]), 1)
        self.assertEqual(len(cls["unrelated_corrections"]), 2)
        self.assertEqual(mod.decide(cls), "no_first_party_corrected_filing_for_target_period")

    def test_correction_marked_interim_is_candidate(self):
        rows = [row("1", "2018年半年度报告"), row("2", "2018年半年度报告（更新后）")]
        cls = mod.classify_filings(rows, 2018)
        self.assertEqual(mod.decide(cls),
                         "first_party_correction_candidate_found_manual_review_required")
        self.assertEqual(cls["correction_candidates"][0]["announcement_id"], "2")

    def test_standalone_interim_correction_without_year_is_flagged(self):
        rows = [row("1", "2018年半年度报告"), row("2", "关于半年度报告的更正公告")]
        cls = mod.classify_filings(rows, 2018)
        self.assertEqual(cls["correction_candidates"][0]["announcement_id"], "2")


if __name__ == "__main__":
    unittest.main()
