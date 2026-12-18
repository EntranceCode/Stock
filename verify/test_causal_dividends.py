import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import pyarrow as pa
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
from causal_engine import Action, D, Fees, replay
from causal_research import features
from dividends import CATALOG, load_actions, reviewed_rows, verify_pdf
from run_causal import run
from audit_causal_run import audit
from test_causal_engine import bar
from test_causal_research import raw_fixture


class DividendTests(unittest.TestCase):
    def test_reviewed_terms_and_evidence_required(self):
        rows = reviewed_rows(CATALOG.read_bytes())
        differential = next(item for item in rows if item["code"] == "sh.600308")
        self.assertEqual(D(differential["cash_per_share"]) * 500, D("23.90"))
        for modified in ({"original_event_verified": True},
                         dict(differential, cash_per_share=differential["reference_deduction"]),
                         dict(differential, pay_date="2024-06-28")):
            with self.assertRaisesRegex(ValueError, "reviewed"):
                reviewed_rows(json.dumps([modified]))
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            reviewed_rows(json.dumps([differential] * 2))
        with self.assertRaisesRegex(ValueError, "hash"):
            verify_pdf(differential, b"%PDF-incorrect")
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, "Missing notice"):
            load_actions(CATALOG.read_bytes(), Path(tmp), ["2024-05-17", "2024-05-20"])

    def test_payment_cannot_fund_open_and_new_order_is_cancelled_on_ex_date(self):
        days = ["2024-01-02", "2024-01-03", "2024-01-04"]
        sessions = {day: {"A": bar(), "B": bar(9), "C": bar(9)} for day in days}
        sessions[days[2]]["B"] = bar(10)
        book = replay(sessions, {days[0]: {"A": .6}, days[1]: {"B": .5, "C": .5}},
                      capital=D(1900), fees=Fees(D(0), D(0), D(0)),
                      actions=[Action(code, days[2], days[0], D(1), pay_date=days[2]) for code in ("A", "C")])
        self.assertNotIn("C", book.positions)
        self.assertTrue(any(e["reason"] == "order_cancelled_for_action" and e["code"] == "C" for e in book.events))
        self.assertNotIn("B", book.positions)
        self.assertEqual(book.cash_balance, D(1000))

    def test_frozen_position_records_each_distinct_jump_once(self):
        days = [f"2024-01-0{i}" for i in range(1, 7)]
        sessions = {day: {"A": bar(ratio=ratio)} for day, ratio in zip(days, [1, 1, 1.1, 1.1, 1.2, 1.2])}
        book = replay(sessions, {days[0]: {"A": 1}})
        self.assertEqual([e["date"] for e in book.events if e["reason"].startswith("unresolved_")],
                         [days[2], days[4]])
        self.assertEqual(book.equity[-1]["stale_codes"], ["A"])

    def test_broken_active_bar_resets_history_without_changing_previous_signals(self):
        raw = raw_fixture(codes=1)
        for field in ("open", "amount", "adj_ratio"):
            changed = raw.copy()
            changed.loc[62, field] = float("nan")
            frame = features(changed)
            self.assertTrue(frame.loc[61, "decision_eligible"])
            self.assertFalse(frame.loc[62, "valid_observation"])
            self.assertEqual(frame.loc[63, "n_obs"], 1)
            self.assertFalse(frame.loc[63:, "decision_eligible"].any())

    def test_reconciliation_rejects_forged_events_even_with_updated_checksums(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "data/raw/year=2024/part-1.parquet"
            path.parent.mkdir(parents=True)
            data = raw_fixture()
            pq.write_table(pa.Table.from_pandas(data, preserve_index=False), path)
            pdf = b"%PDF-fixture"
            digest = hashlib.sha256(pdf).hexdigest()
            (root / "data/cninfo").mkdir()
            (root / "data/cninfo" / (digest + ".pdf")).write_bytes(pdf)
            row = dict(json.loads(CATALOG.read_bytes())[0], record_date="2024-03-26", ex_date="2024-03-27",
                       pay_date="2024-03-28", published="2024-03-20", available_on="2024-03-21",
                       sha256=digest, source_url="https://static.cninfo.com.cn/finalpage/2024-03-20/123.PDF")
            catalog = root / "fixture.json"
            catalog.write_text(json.dumps([dict(row, code=c) for c in data.code.unique()]))
            pin = hashlib.sha256(json.dumps(json.loads(catalog.read_bytes()), sort_keys=True).encode()).hexdigest()
            with patch("hybrid_quant.dividends.CATALOG", catalog), patch("hybrid_quant.dividends.REVIEW_SHA256", pin):
                out = run(root, root / "reports/test", start="2024-03-25", end="2024-04-05",
                          min_xs=20, n_hold=2, action_path=catalog)
                self.assertGreater(audit(root, out)["factors"]["size"]["dividend_payments_reconciled"], 0)
                path = out / "size_events.json"
                original = json.loads(path.read_bytes())
                for reason, field, msg in [("explicit_action", "receivable", "entitlement"),
                                           ("dividend_paid", "amount", "payments")]:
                    events = [dict(event) for event in original]
                    event = next(e for e in events if e["reason"] == reason)
                    event[field] = "0.01"
                    path.write_text(json.dumps(events))
                    manifest = json.loads((out / "manifest.json").read_bytes())
                    next(m for m in manifest["outputs"] if m["path"] == path.name)["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
                    (out / "manifest.json").write_text(json.dumps(manifest))
                    with self.assertRaisesRegex(ValueError, msg):
                        audit(root, out)
