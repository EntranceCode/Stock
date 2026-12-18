import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
from causal_engine import D, Ledger, Fees
from etf_data import checked_rows
from run_hybrid import FUND, rotation, simulate


def bar(price):
    return dict(open=price, close=price, limit_up=100, limit_down=.001, adj_ratio=1., tradestatus=1, is_st=0)


class HybridTests(unittest.TestCase):
    def test_broken_calendar_disputed_prices_and_duplicates_fail(self):
        day = "2024-01-02"
        a = [day, "3", "3.001", "3.001", "3", "5"]
        b = dict(day=day, open="3", close="3.001", high="3.001", low="3", volume="500")
        self.assertEqual(list(checked_rows([a], [b], [day]))[0][1][1], D("3.001"))
        for b_rows in ([], [b, b], [dict(b, close="3.002")], [dict(b, volume=0)]):
            with self.assertRaises(ValueError):
                list(checked_rows([a], b_rows, [day]))

    def test_rotation_is_causal_deterministic_and_can_go_to_cash(self):
        days = ["2023-12-28", "2023-12-29", "2024-01-02", "2024-01-03", "2024-02-01"]
        panel = {d: {c: {"total_return": D(n)} for c in FUND} for d, n in zip(days, [10, 9, 11, 12, 9])}
        signals = rotation(panel, 2)
        self.assertEqual(signals[days[2]]["chosen"], min(FUND))
        self.assertIsNone(signals[days[-1]]["chosen"])
        panel[days[3]][min(FUND)]["total_return"] = D(1000)
        self.assertEqual(signals[days[2]], rotation(panel, 2)[days[2]])
        self.assertNotIn(days[3], signals)
        with self.assertRaises(ValueError):
            rotation(panel, 60)

    def test_monthly_sale_has_no_stock_tax_or_hidden_stock_rebalance(self):
        a, b = sorted(FUND)[:2]
        days = ["2024-01-02", "2024-01-03", "2024-02-01", "2024-02-02"]
        sessions = {d: {"S": bar(10 if i < 2 else 20), a: bar(4), b: bar(2)} for i, d in enumerate(days)}
        book = simulate(sessions, [], {days[0]: {"S": 1}}, {days[0]: {"chosen": a}, days[2]: {"chosen": b}}, .5, .5)
        self.assertEqual(book.positions["S"].shares, 1000)
        self.assertEqual(len([f for f in book.fills if f["code"] == "S"]), 1)
        sale = next(f for f in book.fills if f["side"] == "sell")
        self.assertEqual(sale["date"], days[3])
        self.assertEqual(D(sale["fee"]), D("5"))
        self.assertGreater(Fees().charge(D(sale["notional"]), "sell"), D(sale["fee"]))
        self.assertTrue(all(D(f["cash_after"]) >= 0 for f in book.fills))
        self.assertNotIn(a, book.positions)
        self.assertIn(b, book.positions)

    def test_monthly_rotation_does_not_cancel_pending_stock_sale(self):
        book = Ledger()
        book.pending = [{"id": 1, "side": "sell", "code": "S", "shares": 100, "decision_date": "2024-01-02"}]
        book.start_session("2024-02-01", {})
        book.execute_open("2024-02-01", {})
        book.mark_close("2024-02-01", {})
        book.plan_close("2024-02-01", {}, {}, scope=FUND)
        self.assertEqual(book.pending[0]["code"], "S")
        with self.assertRaises(ValueError):
            book.plan_close("2024-02-01", {}, {"S": .5}, scope=FUND)
