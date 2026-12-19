from datetime import date
from pathlib import Path
import sys
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "scripts"))
sys.path.insert(0, str(PROJECT / "tests"))
from parquet_support import PARQUET_STACK_AVAILABLE, PARQUET_STACK_SKIP_REASON, pa, pd, pq

try:
    from normalize_security_references import (security_code, source_date, name_marker, listing_record,
                                               name_event, collection_day, project_row)
except ImportError as exc:
    AVAILABLE, SKIP_REASON = False, "optional dependency unavailable: " + str(exc)
else:
    AVAILABLE, SKIP_REASON = PARQUET_STACK_AVAILABLE, PARQUET_STACK_SKIP_REASON


@unittest.skipUnless(AVAILABLE, SKIP_REASON)
class SecurityReferenceTests(unittest.TestCase):
    cutoff = date(2026, 10, 7)
    observed = date(2026, 12, 17)

    def project(self, dataset, row):
        identity = dict(source_dataset=dataset, source_sha256="a" * 64, source_row=3,
                        source_retrieved_at="2026-12-17T04:00:00+00:00",
                        snapshot_as_of=str(self.cutoff), source_file=dataset + ".xlsx")
        return project_row(row, identity, self.cutoff, self.observed)

    def test_cutoff_includes_the_day_and_drops_later_listings_from_both_tables(self):
        row = {"A股代码": "001381", "A股简称": "样本", "A股上市日期": "2026-10-08"}
        listing, event, snapshot, excluded = self.project("szse_current", row)
        self.assertEqual((listing, event, snapshot), (None, None, None))
        self.assertEqual(excluded["event_type"], "listing")
        row["A股上市日期"] = "2026-10-07"
        listing, _, snapshot, excluded = self.project("szse_current", row)
        self.assertIsNone(excluded)
        self.assertEqual(listing["source_listing_date"], self.cutoff)
        self.assertIsNone(listing["listed_at_snapshot"])
        self.assertIsNone(listing["display_name_at_collection"])
        self.assertEqual(snapshot["name_current_snapshot_only"], "样本")
        self.assertFalse(snapshot["historical_values_verified"])

    def test_termination_after_cutoff_preserves_only_the_prior_listing(self):
        row = {"原公司代码": "601059", "原公司简称": "退市样本", "上市日期": "20230201",
               "终止上市日期": "20261019"}
        listing, _, _, excluded = self.project("sse_delisted_main", row)
        self.assertEqual(excluded["disposition"], "retain_listing_only")
        self.assertEqual(excluded["event_date"], "2026-10-19")
        self.assertEqual(listing["source_ref"], excluded["source_ref"])
        self.assertEqual(listing["source_listing_date"], date(2023, 2, 1))
        for field in ("source_termination_date", "source_dataset", "source_file", "source_row",
                      "source_sha256", "display_name_at_collection", "listed_at_snapshot"):
            self.assertIsNone(listing[field], field)
        row["终止上市日期"] = "20261007"
        listing, _, _, excluded = self.project("sse_delisted_main", row)
        self.assertFalse(listing["listed_at_snapshot"])
        self.assertEqual(listing["source_termination_date"], self.cutoff)
        self.assertIsNone(excluded)

    def test_late_record_still_requires_valid_code_chronology_and_observation_time(self):
        row = {"证券代码": "000016", "证券简称": "样本", "上市日期": "1992-03-27", "终止上市日期": "2026-10-23"}
        for key, value in (("上市日期", "2026-11-01"), ("终止上市日期", "2026-12-18"),
                           ("证券代码", "16"), ("证券简称", ""), ("上市日期", "2026-02-30")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.project("szse_delisted", {**row, key: value})
        self.assertEqual(collection_day("2026-10-06T16:01:00+00:00"), self.cutoff)
        with self.assertRaises(ValueError):
            collection_day("2026-10-07T12:00:00")

    def test_historical_name_changes_do_not_disclose_current_names(self):
        row = {"证券代码": "002731", "证券简称": "未来退市名", "变更日期": "2026-07-07",
               "变更前简称": "ST样本", "变更后简称": "*ST样本"}
        _, event, _, excluded = self.project("szse_name_changes", row)
        self.assertIsNone(excluded)
        self.assertIsNone(event["display_name_at_collection"])
        self.assertEqual(event["name_after"], "*ST样本")
        row["变更日期"] = "2026-10-08"
        _, event, _, excluded = self.project("szse_name_changes", row)
        self.assertIsNone(event)
        self.assertEqual(excluded["event_type"], "name_change")

    def test_codes_keep_leading_zeros_and_reject_implicit_repair(self):
        self.assertEqual(security_code("000001"), "000001")
        for value in (1, "1.0", "SZ000001", "000001.0"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                security_code(value)

    def test_source_date_formats_and_bounds(self):
        self.assertEqual(source_date("19980122", date(2026, 10, 9)), date(1998, 1, 22))
        for value in ("2026-10-10", "2025-02-30", "nan", "1989-12-31"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                source_date(value, date(2026, 10, 9))

    def test_listing_dates_are_not_tradability_or_verified_boundaries(self):
        row = {"证券代码": "000004", "证券简称": "国华退", "上市日期": "1990-12-01", "终止上市日期": "2026-07-14"}
        record = listing_record(row, "证券代码", "证券简称", "上市日期", "终止上市日期", "SZSE", date(2026, 10, 9))
        self.assertFalse(record["listed_at_snapshot"])
        self.assertFalse(record["termination_boundary_verified"])
        self.assertNotIn("tradable", record)
        row["终止上市日期"] = "1990-11-30"
        with self.assertRaises(ValueError):
            listing_record(row, "证券代码", "证券简称", "上市日期", "终止上市日期", "SZSE", date(2026, 10, 9))

    def test_historical_name_does_not_use_current_display_name(self):
        row = {"证券代码": "000403", "证券简称": "派林生物", "变更日期": "2018-11-22", "变更前简称": "ST生化", "变更后简称": "振兴生化"}
        event = name_event(row, date(2026, 10, 9))
        self.assertEqual(event["name_before"], "ST生化")
        self.assertEqual(event["name_after"], "振兴生化")
        self.assertEqual(event["name_marker_before"], "ST_name")
        self.assertEqual(event["name_marker_after"], "unmarked_name_not_proof_of_normal_status")
        self.assertFalse(event["regulatory_status_verified"])

    def test_missing_name_cannot_become_normal_status(self):
        self.assertEqual(name_marker(""), "unknown")
        self.assertEqual(name_marker(None), "unknown")
        self.assertEqual(name_marker("＊ＳＴ 样本"), "star_ST_name")
        self.assertEqual(name_marker("PT样本"), "PT_name")
        with self.assertRaises(ValueError):
            name_event({"证券代码": "000001", "证券简称": "当前名", "变更日期": "2020-01-01", "变更前简称": "", "变更后简称": "新名"}, date(2026, 10, 9))


if __name__ == "__main__":
    unittest.main()
