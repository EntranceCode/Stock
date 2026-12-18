"""Regression checks for the local recovery and the public disclosure feeds."""
from datetime import date
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from parquet_support import PARQUET_STACK_AVAILABLE, PARQUET_STACK_SKIP_REASON
from scripts.build_daily_bar_enriched import limit_ratio
from scripts.build_etf_adjustment_evidence import reconcile
from scripts.register_evidence_dataset import audit_registry, verify_run
from hybrid_quant.session_gaps import recorded_dates


class AdjustmentEvidenceTests(unittest.TestCase):
    def test_issuer_ratio_is_applied_after_the_end_of_day_split(self):
        before, after = date(2022, 8, 26), date(2022, 8, 29)
        bars = [dict(trade_date=before, close=7.22, symbol="510500"),
                dict(trade_date=after, close=6.30, preclose=6.304, symbol="510500")]
        event = dict(symbol="510500", ex_date=None, source_event_date=before,
                     shares_multiplier=1.1454, cash_per_old_unit_gross=0, event_type="split")
        proof = {("510500", before): dict(effective_phase="end_of_day", shares_multiplier=1.14539,
                                          first_adjusted_session="2022-08-29", announcement_date="2022-08-23")}
        factors, checked, conflicts = reconcile(bars, [event], proof)
        self.assertEqual(factors[0], 1)
        self.assertAlmostEqual(factors[1], 1.14539)
        self.assertEqual(checked[0]["trade_date"], "2022-08-29")
        self.assertEqual(conflicts, [])
        with self.assertRaises(ValueError):
            reconcile(bars, [event], {})
        self.assertEqual(len(reconcile(bars, [], {})[2]), 1)
        bars[1]["preclose"] = 6.303
        self.assertEqual(len(reconcile(bars, [event], proof)[2]), 1)

    def test_code_change_does_not_change_the_board(self):
        for day, expected in [(date(2019, 5, 8), 0.1), (date(2025, 7, 1), 0.2)]:
            for symbol in ("300114", "302132"):
                self.assertEqual(limit_ratio(symbol, day, False), expected)

    def test_only_explained_dates_count(self):
        valid, invalid = recorded_dates([
            dict(symbol="000001", dates=["2024-02-02"], cause="provider_halt_observation"),
            dict(symbol="000001", dates=["2024-02-05"], cause="provider_halt_observation"),
            dict(symbol="000001", dates=["2024-02-06"], cause="no_provider_observation"),
            dict(symbol="000001", dates=["2024-02-07"], cause="active_provider_row_absent_from_series")])
        self.assertEqual(valid["000001"], {"2024-02-02", "2024-02-05"})
        self.assertEqual(len(invalid), 2)


@unittest.skipUnless(PARQUET_STACK_AVAILABLE, PARQUET_STACK_SKIP_REASON)
class RecoveryInputTests(unittest.TestCase):
    def test_check_all_continues_after_missing_manifest_and_invalid_jsonl(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            data = root / "bars.jsonl"
            data.write_bytes(b'{"symbol": "600000"}\n')
            item = dict(output=data.name, rows=1, output_sha256=hashlib.sha256(data.read_bytes()).hexdigest())
            manifest = root / "good.json"
            manifest.write_text(json.dumps({"files": [item]}), encoding="utf8")
            (root / "config/datasets.json").write_text(json.dumps({"datasets": {
                "bad": {"manifest": "missing.json"}, "good": {"manifest": manifest.name}}}), encoding="utf8")
            report = audit_registry(root)
            self.assertFalse(report["passed"])
            self.assertEqual(report["verified_files"], 1)
            self.assertTrue(report["datasets"]["bad"]["problems"])
            data.write_bytes(b'{}\n[]\n')
            item["output_sha256"] = hashlib.sha256(data.read_bytes()).hexdigest()
            manifest.write_text(json.dumps({"files": [item]}), encoding="utf8")
            self.assertEqual(audit_registry(root)["verified_files"], 0)
            item["output"] = "../bars.jsonl"
            manifest.write_text(json.dumps({"files": [item]}), encoding="utf8")
            with self.assertRaises(ValueError):
                verify_run(manifest, root)

    def test_partial_and_unstable_financial_pages_are_rejected(self):
        from scripts.fetch_performance_reports import page_rows
        payload = {"success": True, "result": {"pages": 1, "count": 1, "data": [{}]}}
        self.assertEqual(page_rows(payload, 1, None), ([{}], 1))
        with self.assertRaises(ValueError):
            page_rows(payload, 1, 2)
        payload["result"]["data"] = []
        with self.assertRaises(ValueError):
            page_rows(payload, 1, None)
        with self.assertRaises(ValueError):
            page_rows({"success": False, "code": 9701}, 1, None)

    def test_latest_snapshot_is_not_a_verified_first_disclosure(self):
        from scripts.fetch_performance_reports import KEEP, FIELDS, normalize
        row = dict.fromkeys([*KEEP, *FIELDS])
        row.update(SECURITY_CODE="000001", SECUCODE="000001.SZ", SECURITY_TYPE_CODE="058001001",
                   REPORTDATE="2023-12-31", NOTICE_DATE="2024-03-10")
        self.assertIsNone(normalize(row, date(2024, 3, 9), "snapshot"))
        result = normalize(row, date(2024, 3, 10), "snapshot")
        self.assertFalse(result["original_vintage_verified"])
        self.assertEqual(result["earliest_candidate_available_date"], date(2024, 3, 11))

    def test_duplicate_fund_candidate_is_rejected(self):
        from scripts.build_etf_universe import records
        source = {"fields": ["code", "code_name", "ipoDate", "outDate", "type", "status"],
                  "rows": [["sh.510500", "fund", "2019-01-01", "", "5", "1"]]}
        self.assertEqual(records(source)[0]["symbol"], "sh510500")
        source["rows"] *= 2
        with self.assertRaises(ValueError):
            records(source)
