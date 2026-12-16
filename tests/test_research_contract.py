"""Shared ledgers and the offline frozen comparison. No real data is required."""
from datetime import date, timedelta
from importlib.util import find_spec
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hybrid_quant import research as r
from hybrid_quant.accounting import Account
from hybrid_quant.dividends import CATALOG, reviewed_rows
from hybrid_quant.replay import Action, D, Fees, Ledger, replay


FREE = Fees(D(0), D(0), D(0))


def bar(value=10):
    return dict(open=value, close=value, tradestatus=1, is_st=0, adj_ratio=1, limit_up=100, limit_down=.01)


class ResearchBookTests(unittest.TestCase):
    def test_current_open_precedes_current_close(self):
        book = Ledger()
        day, future = "2024-01-02", "2024-01-03"
        with self.assertRaises(ValueError):
            book.mark_close(day, {})
        book.start_session(day, {})
        with self.assertRaises(ValueError):
            book.execute_open(future, {})
        book.execute_open(day, {})
        with self.assertRaises(ValueError):
            book.mark_close(future, {})
        book.mark_close(day, {})
        with self.assertRaises(ValueError):
            book.execute_open(day, {})
        book.start_session(future, {})
        with self.assertRaises(ValueError):
            book.plan_close(day, {}, {})

    def test_shared_book_preserves_ex_date_rights_and_rounds_only_once(self):
        days = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"]
        sessions = {day: {"A": bar(), "B": bar(9)} for day in days}
        sessions[days[-1]]["B"] = bar(9.50)
        # The sale of A is blocked. 900 available + 75.66 due cannot fund B at the open.
        sessions[days[-1]]["A"]["tradestatus"] = 0
        action = Action("A", days[2], days[0], D(".75655"), pay_date=days[3])
        book = replay(sessions, {days[0]: {"A": .6}, days[2]: {"B": .5}},
                      actions=[action], capital=D(1900), fees=FREE)
        self.assertIsInstance(book.account, Account)
        self.assertEqual(book.account.available_quantity("A", 1), 0)
        self.assertEqual(book.account.available_quantity("A", 2), 100)
        self.assertEqual(book.equity[2]["receivables"], "75.66")
        self.assertEqual(book.account.holdings(), {"A": 100})
        self.assertEqual(book.cash_balance, D("975.66"))
        self.assertEqual(book.account.receivable_balance, 0)
        self.assertEqual(len(book.fills), 1)
        self.assertEqual(len(book.pending), 1)

    def test_affordability_respects_fee_precision(self):
        account = Account(D("1000.00"), {})
        args = 200, D("9.997"), 100, D(".000301"), D(0)
        self.assertEqual(account.affordable_buy(*args), 0)
        self.assertEqual(account.affordable_buy(*args, round_to_cents=True), 100)

    def test_reviewed_catalog_shipped(self):
        self.assertEqual(len(reviewed_rows(CATALOG.read_bytes())), 7)

    def test_etf_only_month_preserves_stock_shares(self):
        days = ["2024-01-02", "2024-01-03", "2024-02-01", "2024-02-02"]
        a, b = sorted(r.FUND)[:2]
        sessions = {day: {"S": bar(10 if i < 2 else 20), a: bar(4), b: bar(2)}
                    for i, day in enumerate(days)}
        book = r.simulate(sessions, [], {days[0]: {"S": 1}},
                          {days[0]: {"chosen": a}, days[2]: {"chosen": b}}, .5, .5)
        self.assertEqual(book.account.holdings()["S"], 1000)
        self.assertEqual(sum(f["code"] == "S" for f in book.fills), 1)
        self.assertEqual(next(f["fee"] for f in book.fills if f["side"] == "sell"), "5.00")


def fixture():
    # Synthetic 80-session warmup and 242 observations across all twelve months.
    def weekdays(start, end):
        return [(start + timedelta(i)).isoformat() for i in range((end - start).days)
                if (start + timedelta(i)).weekday() < 5]

    warmup = weekdays(date(2023, 9, 1), date(2024, 1, 1))[-80:]
    days = weekdays(date(2024, 1, 1), date(2025, 1, 1))[:242]
    weights = {f"S{i}": .1 for i in range(10)}
    targets = {days[0]: weights}
    stocks = {day: {code: bar() for code in weights} for day in days}
    panel = {d: {c: dict(bar(), total_return=str(i + 1)) for c in r.FUND}
             for i, d in enumerate(warmup + days)}
    baseline = r.simulate(stocks, [], targets, {}, 1, 0)
    return dict(schema=r.SCHEMA, backtest_ready=False, inputs=dict.fromkeys(r.INPUT_FIELDS) |
                dict(stock_baseline=r.BASELINE, stock_manifest_sha256=r.BASE_MANIFEST),
                stocks=stocks, funds=panel, targets=targets, actions=[],
                equity_hash=r.digest(baseline.equity), coverage={}, daily=None)


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.data = fixture()
        pin = patch.object(r, "TRADING_DIGEST", r.digest({k: self.data[k] for k in r.TRADING_FIELDS}))
        pin.start()
        self.addCleanup(pin.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def save(self):
        path = self.root / (r.digest(self.data) + ".json")
        path.write_bytes(r.encode(self.data))
        return path

    def test_forged_filename_does_not_approve_changed_signal(self):
        path = self.save()
        r.load_snapshot(path)
        self.data["funds"]["2024-01-01"][min(r.FUND)]["total_return"] = "0.001"
        path.write_bytes(r.encode(self.data))
        with self.assertRaisesRegex(ValueError, "checksum"):
            r.load_snapshot(path)
        with self.assertRaisesRegex(ValueError, "Trading inputs"):
            r.run_snapshot(self.save(), self.root / "runs")
        self.assertFalse((self.root / "runs").exists())

    def test_readiness_cannot_be_injected(self):
        self.data["inputs"]["backtest_ready"] = True
        with self.assertRaisesRegex(ValueError, "provenance"):
            r.load_snapshot(self.save())
        self.data["backtest_ready"] = True
        with self.assertRaisesRegex(ValueError, "contract"):
            r.load_snapshot(self.save())

    @unittest.skipUnless(find_spec("numpy"), "Research metrics require numpy")
    def test_self_contained_four_way_replay_and_manifest(self):
        path = self.save()
        out = r.run_snapshot(path, self.root / "runs")
        summary = r.read(out / "summary.json")
        self.assertIs(summary["backtest_ready"], False)
        self.assertEqual(set(summary["groups"]), set(r.GROUPS))
        self.assertEqual(summary["sessions"], 242)
        self.assertEqual(r.read(out / "config.json")["snapshot_sha256"], path.stem)
        manifest = json.loads((out / "manifest.json").read_bytes())
        self.assertIs(manifest["backtest_ready"], False)
        for name, expected in manifest["outputs"].items():
            self.assertEqual(r.sha(out / name), expected)
