"""Independent exchange recheck on miniature source sheets, without a live provider."""
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from parquet_support import PARQUET_STACK_AVAILABLE, PARQUET_STACK_SKIP_REASON, pd

if PARQUET_STACK_AVAILABLE:
    from scripts import audit_security_cutoff as audit


@unittest.skipUnless(PARQUET_STACK_AVAILABLE, PARQUET_STACK_SKIP_REASON)
class CutoffAuditTests(unittest.TestCase):
    def setUp(self):
        try:
            import openpyxl
        except ImportError as exc:
            self.skipTest(f"Exchange spreadsheet dependency unavailable: {exc}")
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        sheets = {
            "szse_current": {"A股代码": "001381", "A股上市日期": "2026-11-03"},
            "szse_delisted": {"证券代码": "200016", "上市日期": "1992-03-27", "终止上市日期": "2026-10-23"},
            "szse_name_changes": {"证券代码": "000016", "变更日期": "2026-10-08"},
            "sse_delisted_main": {"原公司代码": "601059", "上市日期": "20230201", "终止上市日期": "20261019"},
            "sse_current": {"A_STOCK_CODE": "600000", "LIST_DATE": "20261007", "DELIST_DATE": "-"},
        }
        files = []
        refs = {}
        for source, row in sheets.items():
            if source == "sse_current":
                path = root / "current.json"
                path.write_text(json.dumps({"pageHelp": {"data": [row]}}), encoding="utf-8")
            else:
                path = root / (source + ".xlsx")
                pd.DataFrame([row]).to_excel(path, engine="openpyxl", index=False)
            digest = sha256(path.read_bytes()).hexdigest()
            refs[source] = sha256(f"{digest}:2".encode()).hexdigest()
            files.append(dict(dataset=source, path=str(path), sha256=digest, http_status=200,
                              retrieved_at="2026-12-17T04:00:00+00:00"))
        provider = audit.provider_index({
            "fields": ["code", "code_name", "ipoDate", "outDate", "type", "status"],
            "rows": [["sh.001381", "", "2026-11-03", "", "1", "1"],
                     ["sz.001381", "", "2026-11-03", "", "2", "1"],
                     ["sh.601059", "", "2023-02-01", "2026-10-20", "1", "0"]],
        })
        self.cutoff = date(2026, 10, 7)
        exports = dict(files=files, all_requests_succeeded=True)
        self.expected, self.masked, self.events = audit.scan(root, root, exports, self.cutoff, provider)
        self.tables = dict(name_events=[], current_metadata_snapshot=[], listing_candidates=[
            dict(exchange=exchange, symbol=code, source_listing_date=start, source_termination_date=None,
                 termination_boundary_verified=False, all_listing_intervals_verified=False, source_ref=refs[key])
            for exchange, code, start, key in (
                ("SZSE", "200016", date(1992, 3, 27), "szse_delisted"),
                ("SSE", "601059", date(2023, 2, 1), "sse_delisted_main"),
                ("SSE", "600000", self.cutoff, "sse_current"))])

    def test_source_recheck_detects_omission_duplicate_and_wrong_row(self):
        reported = [event for event, _ in self.events.values()]
        rows = audit.reconcile_events(self.events, reported)
        self.assertEqual({r["symbol"]: r["baostock"] for r in rows},
                         {"001381": "missing", "200016": "missing", "601059": "mismatch", "000016": "not_applicable"})
        for altered in (reported[1:], reported + reported[:1], [dict(reported[0], source_row=3)] + reported[1:],
                        [dict(reported[0], event_date="2026-11-04")] + reported[1:]):
            with self.assertRaises(ValueError):
                audit.reconcile_events(self.events, altered)

    def test_disclosure_hash_and_event_date_are_both_required(self):
        try:
            import pymupdf
        except ImportError as exc:
            self.skipTest(f"Issuer PDF dependency unavailable: {exc}")
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root / "config").mkdir()
            pdf = root / "notice.pdf"
            with pymupdf.open() as document:
                page = document.new_page()
                page.insert_text((72, 72), "股票代码：200706 编号：2026-41 摘牌日期：2026年10月16日",
                                 fontname="china-s")
                document.save(pdf)
            record = dict(symbol="200706", exchange="SZSE", event_type="termination", event_date="2026-10-16")
            notice = dict(record, notice_id="2026-41", source_url="fixture", path=pdf.name,
                          sha256=sha256(pdf.read_bytes()).hexdigest())
            path = root / "config/security-cutoff-notices.json"
            path.write_text(json.dumps({"notices": [notice]}), encoding="utf8")
            audit.confirm_notices(root, [record])
            self.assertEqual(record["issuer_notice"], "fixture")
            notice["event_date"] = "2026-10-17"
            path.write_text(json.dumps({"notices": [notice]}), encoding="utf8")
            wrong = dict(record, event_date=notice["event_date"])
            with self.assertRaisesRegex(ValueError, "Issuer notice differs"):
                audit.confirm_notices(root, [wrong])
            pdf.write_bytes(b"not the original notice")
            with self.assertRaisesRegex(ValueError, "Hash mismatch"):
                audit.confirm_notices(root, [wrong])

    def test_cutoff_is_inclusive_and_later_events_cannot_change_status(self):
        audit.reconcile(self.tables, self.expected, self.masked, self.cutoff)
        candidate = self.tables["listing_candidates"][1]
        for key, value in (("listed_at_snapshot", False), ("source_termination_date", date(2026, 10, 19)),
                           ("source_dataset", "sse_delisted_main"), ("display_name_at_collection", "退市"),
                           ("source_listing_date", date(2023, 2, 2))):
            altered = self.tables["listing_candidates"].copy()
            altered[1] = {**candidate, key: value}
            with self.subTest(key=key), self.assertRaises(ValueError):
                audit.reconcile(dict(self.tables, listing_candidates=altered), self.expected, self.masked, self.cutoff)
        self.tables["current_metadata_snapshot"].append(dict(exchange="SZSE", symbol="001381"))
        with self.assertRaisesRegex(ValueError, "Current snapshot"):
            audit.reconcile(self.tables, self.expected, self.masked, self.cutoff)
