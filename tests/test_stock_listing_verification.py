"""Stock listing dates need a genuinely independent second provider."""
import importlib.util
from pathlib import Path
import unittest

PROJECT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "stock_listing", PROJECT / "scripts/build_stock_listing_verification.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class StockListingComparison(unittest.TestCase):
    def setUp(self):
        self.official = [
            {"symbol": "600000", "source_listing_date": "1999-11-10"},
            {"symbol": "600018", "source_listing_date": "2000-07-19"},
            {"symbol": "600030", "source_listing_date": "2003-01-06"},
            {"symbol": "600050", "source_listing_date": "2005-01-04"},
        ]
        self.bs = {"600000": "1999-11-10", "600018": "2006-10-26",
                   "600030": ""}

    def test_exact_match_only_verified(self):
        rows, counts = check.compare(self.official, self.bs)
        self.assertEqual(counts, {"match": 1, "mismatch": 1,
                                  "missing_second_source": 2})
        by = {r["symbol"]: r for r in rows}
        self.assertTrue(by["600000"]["verified"])
        self.assertFalse(by["600000"]["official_authoritative_on_conflict"])
        self.assertFalse(by["600018"]["verified"])
        self.assertTrue(by["600018"]["official_authoritative_on_conflict"])
        self.assertEqual(by["600018"]["official_listing_date"], "2000-07-19")
        self.assertEqual(by["600018"]["second_source_listing_date"], "2006-10-26")
        self.assertFalse(by["600030"]["verified"])
        self.assertFalse(by["600050"]["verified"])

    def test_scope_limits_symbols_and_flags_missing_official(self):
        rows, counts = check.compare(self.official, self.bs,
                                     scope_symbols=["600000", "600018", "699999"])
        self.assertEqual(counts, {"match": 1, "mismatch": 1,
                                  "missing_official_date": 1})
        by = {r["symbol"]: r for r in rows}
        self.assertFalse(by["699999"]["verified"])
        self.assertEqual(by["699999"]["outcome"], "missing_official_date")
        self.assertNotIn("600030", by)

    def test_second_source_is_labelled_independent(self):
        rows, _ = check.compare(self.official, self.bs, scope_symbols=["600000"])
        self.assertEqual(rows[0]["second_source_provider"],
                         "BaoStock query_stock_basic.ipoDate")

    def test_load_baostock_reads_ipoDate_column(self):
        import json
        import tempfile
        payload = {"fields": ["code", "code_name", "ipoDate", "outDate", "type", "status"],
                   "rows": [["sh.600000", "x", "1999-11-10", "", "1", "1"],
                            ["sz.000001", "y", "1991-04-03", "", "1", "1"]]}
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "query_stock_basic.json"
            p.write_text(json.dumps(payload), encoding="utf-8")
            self.assertEqual(check.load_baostock(p),
                             {"600000": "1999-11-10", "000001": "1991-04-03"})


if __name__ == "__main__":
    unittest.main()
