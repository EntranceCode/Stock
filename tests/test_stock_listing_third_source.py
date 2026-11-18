"""Third-party listing-date captures are parsed but never resolve a conflict."""
import importlib.util
from pathlib import Path
import unittest

PROJECT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "third_src", PROJECT / "scripts/fetch_stock_listing_third_source.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class Parsers(unittest.TestCase):
    def test_sina_inmarketdate_month_precision(self):
        html = '<a href="/corp/view/vCI_CorpInfoLink.php?stockid=600018&InMarketDate=20000719&x=1">'
        r = mod.parse_sina(html)
        self.assertEqual(r["in_market_date_raw"], "20000719")
        self.assertEqual(r["in_market_date_iso"], "2000-07")
        self.assertEqual(r["precision"], "month")

    def test_sina_missing(self):
        self.assertEqual(mod.parse_sina("no date here")["in_market_date_raw"], None)

    def test_eastmoney_f189(self):
        self.assertEqual(mod.parse_eastmoney({"data": {"f189": 20061026}})["f189_iso"],
                         "2006-10-26")
        self.assertIsNone(mod.parse_eastmoney({"data": {}})["f189_raw"])

    def test_conflict_symbols_are_the_six_on_record(self):
        self.assertEqual(sorted(mod.CONFLICT_SYMBOLS),
                         sorted(["000003", "000004", "600018", "600555", "600614", "600625"]))


if __name__ == "__main__":
    unittest.main()
