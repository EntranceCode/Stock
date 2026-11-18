"""Conflict resolution explains definitional splits, never changes the date."""
import importlib.util
from pathlib import Path
import unittest

PROJECT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "resolve", PROJECT / "scripts/build_listing_conflict_resolution.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class Resolution(unittest.TestCase):
    def test_definitional_split(self):
        conflicts = [{"symbol": "600018", "official_listing_date": "2000-07-19",
                      "provider_listing_date": "2006-10-26"}]
        third = [{"symbol": "600018",
                  "sina": {"in_market_date_iso": "2000-07"},
                  "eastmoney": {"f189_iso": "2006-10-26"}}]
        rows, counts = mod.resolve(conflicts, third)
        self.assertEqual(rows[0]["classification"],
                         "third_parties_split_definitional_conflict")
        self.assertEqual(rows[0]["resolution"], "official_exchange_date_stays_authoritative")
        self.assertEqual(rows[0]["official_listing_date"], "2000-07-19")
        self.assertEqual(counts, {"third_parties_split_definitional_conflict": 1})

    def test_all_third_parties_on_provider(self):
        conflicts = [{"symbol": "600555", "official_listing_date": "1999-01-18",
                      "provider_listing_date": "2001-03-28"}]
        third = [{"symbol": "600555",
                  "sina": {"in_market_date_iso": "2001-03"},
                  "eastmoney": {"f189_iso": "2001-03-28"}}]
        rows, counts = mod.resolve(conflicts, third)
        self.assertEqual(rows[0]["classification"],
                         "third_parties_on_provider_relisting_date")
        self.assertEqual(rows[0]["official_listing_date"], "1999-01-18")

    def test_missing_third_source_is_indeterminate_but_official_kept(self):
        conflicts = [{"symbol": "600625", "official_listing_date": "1994-11-10",
                      "provider_listing_date": "1993-01-06"}]
        rows, _ = mod.resolve(conflicts, [])
        self.assertEqual(rows[0]["classification"], "third_parties_indeterminate")
        self.assertEqual(rows[0]["official_listing_date"], "1994-11-10")


if __name__ == "__main__":
    unittest.main()
