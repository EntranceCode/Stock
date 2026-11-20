"""The vintage check decides whether stored values are the published ones."""
import importlib.util
from pathlib import Path
import unittest

PROJECT = Path(__file__).resolve().parents[1]

try:
    SPEC = importlib.util.spec_from_file_location(
        "verify_financial_vintages", PROJECT / "scripts/verify_financial_vintages.py")
    checker = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(checker)
except ImportError as exc:
    checker = None
    SKIP_REASON = "optional dependency unavailable: " + str(exc)
else:
    SKIP_REASON = ""


def span(x0, y0, text, x1=None):
    return (float(x0), float(y0), float(x1 if x1 is not None else x0 + 40), text)


@unittest.skipUnless(checker is not None, SKIP_REASON)
class VintageCheckTests(unittest.TestCase):
    def test_label_row_takes_the_cells_printed_after_the_label(self):
        spans = [span(10, 100, "基本每股收益"), span(70, 100, "（元/股）"),
                 span(100, 100, "1.44"), span(130, 100, "1.45"),
                 span(10, 120, "稀释每股收益"), span(70, 120, "1.44")]
        self.assertEqual(checker.label_row(spans, checker.EPS_LABEL), ["（元/股）", "1.44", "1.45"])

    def test_deducted_variant_is_not_mistaken_for_the_plain_label(self):
        spans = [span(10, 100, "扣除非经常性损益后的基本每股收益"), span(200, 100, "1.00"),
                 span(10, 140, "基本每股收益"), span(80, 140, "9.99")]
        self.assertEqual(checker.label_row(spans, checker.EPS_LABEL), ["9.99"])

    def test_combined_basic_and_diluted_row_is_recognised(self):
        # Some issuers print both figures in one row: 基本/稀释每股收益（元/每股）.
        spans = [span(81, 443, "基本"), span(99, 443, "/"), span(102, 443, "稀释每股收益（元/每股）"),
                 span(355, 443, "0.33 "), span(452, 443, "0.31 ")]
        self.assertEqual(checker.label_row(spans, checker.EPS_LABEL), ["（元/每股）", "0.33 ", "0.31 "])

    def test_row_values_ignores_labels_units_and_percentage_cells(self):
        self.assertEqual(checker.row_values(["（元/股）", "1.44", "1.45", "-0.69%"]), [1.44, 1.45])
        self.assertEqual(checker.row_values([]), [])

    def test_compare_requires_the_stored_value_to_appear_among_printed_cells(self):
        self.assertEqual(checker.compare([1.44, 1.45], 1.44), "match")
        self.assertEqual(checker.compare([1.44, 1.45], 9.99), "mismatch")
        self.assertEqual(checker.compare([], 1.44), "not_extracted")
        self.assertEqual(checker.compare([1.44], None), "no_snapshot_row")


def _dict_page(text, rows):
    """Build a fake page: get_text('text') -> text, get_text('dict') -> spans.

    rows is a list of visual lines, each a list of (x0, y, text) tuples.
    """
    class Page:
        def get_text(self, mode, sort=False):
            if mode == "text":
                return text
            blocks = []
            for y, row in enumerate(rows):
                spans = [{"bbox": (x, y * 20, x + 40, y * 20 + 10), "text": t}
                         for x, _, t in row]
                blocks.append({"lines": [{"spans": spans}]})
            return {"blocks": blocks}
    return Page()


class FakeDocument(list):
    pass


@unittest.skipUnless(checker is not None, SKIP_REASON)
class ExtractTwoPassTests(unittest.TestCase):
    def test_strict_page_wins_over_later_fallback_page(self):
        # page 1: EPS label + ROE marker on the same page with a 2-number row.
        p1 = _dict_page("基本每股收益 加权平均净资产收益率",
                        [[(10, 0, "基本每股收益"), (100, 0, "0.5"), (130, 0, "0.6")]])
        # page 2: EPS label with numbers but no ROE marker (fallback only).
        p2 = _dict_page("基本每股收益",
                        [[(10, 0, "基本每股收益"), (100, 0, "0.9"), (130, 0, "0.8")]])
        values, page = checker.extract_published_values(FakeDocument([p1, p2]))
        self.assertEqual(values, [0.5, 0.6])
        self.assertEqual(page, 1)  # strict pass resolved it, page 2 never used

    def test_fallback_recovers_when_strict_marker_absent(self):
        # Only a page with EPS label and a 2-number row, no ROE marker.
        p = _dict_page("基本每股收益",
                       [[(10, 0, "基本每股收益"), (100, 0, "0.16"), (130, 0, "0.18")]])
        values, page = checker.extract_published_values(FakeDocument([p]))
        self.assertEqual(values, [0.16, 0.18])
        self.assertEqual(page, 1)

    def test_fallback_rejects_single_narrative_number(self):
        # A narrative line: one unit-bearing token, not a two-column table row.
        p = _dict_page("基本每股收益",
                       [[(10, 0, "基本每股收益"), (100, 0, "0.16元/股")]])
        values, page = checker.extract_published_values(FakeDocument([p]))
        self.assertIsNone(values)
        self.assertIsNone(page)


@unittest.skipUnless(checker is not None, SKIP_REASON)
class ChooseComparisonDocumentTests(unittest.TestCase):
    """User decision 2026-11-20: prefer the issuer's updated re-issue."""

    def entry(self, kind, title, bytes_, symbol="000695", period="2018-09-30"):
        return {"symbol": symbol, "report_period_candidate": period,
                "document_kind": kind, "title": title, "bytes": bytes_,
                "path": "x", "sha256": "y", "publication_date": "2018-10-20"}

    def test_updated_reissue_wins_even_when_smaller(self):
        files = [self.entry("original_report_candidate", "正文（已取消）", 499820),
                 self.entry("correction_or_supplement_candidate", "正文（更新后）", 488874)]
        chosen = checker.choose_comparison_document(files)
        self.assertEqual(chosen[("000695", "2018-09-30")]["title"], "正文（更新后）")

    def test_largest_updated_version_within_tier(self):
        files = [self.entry("correction_or_supplement_candidate", "正文（更新后）", 488874),
                 self.entry("correction_or_supplement_candidate", "全文（更新后）", 369728)]
        chosen = checker.choose_comparison_document(files)
        self.assertEqual(chosen[("000695", "2018-09-30")]["title"], "正文（更新后）")

    def test_bare_correction_notice_never_becomes_the_basis(self):
        # A 更正公告 is a notice, not the re-issued report: fall back to originals.
        files = [self.entry("original_report_candidate", "第三季度报告", 100),
                 self.entry("correction_or_supplement_candidate", "更正公告", 50)]
        chosen = checker.choose_comparison_document(files)
        self.assertEqual(chosen[("000695", "2018-09-30")]["title"], "第三季度报告")

    def test_without_updated_version_the_original_rule_is_unchanged(self):
        files = [self.entry("original_report_candidate", "a", 100),
                 self.entry("original_report_candidate", "b", 300)]
        chosen = checker.choose_comparison_document(files)
        self.assertEqual(chosen[("000695", "2018-09-30")]["title"], "b")

    def test_other_document_kinds_are_ignored(self):
        files = [self.entry("something_else", "c", 999),
                 self.entry("original_report_candidate", "a", 100)]
        chosen = checker.choose_comparison_document(files)
        self.assertEqual(chosen[("000695", "2018-09-30")]["title"], "a")

    def test_periods_are_independent(self):
        files = [self.entry("original_report_candidate", "a", 100, period="2018-03-31"),
                 self.entry("correction_or_supplement_candidate", "u（更新后）", 90,
                            period="2018-09-30")]
        chosen = checker.choose_comparison_document(files)
        self.assertEqual(chosen[("000695", "2018-03-31")]["title"], "a")
        self.assertEqual(chosen[("000695", "2018-09-30")]["title"], "u（更新后）")


if __name__ == "__main__":
    unittest.main()
