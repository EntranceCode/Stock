from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
from causal_engine import Action, D, Fees, Ledger, replay
from run_causal import metrics

FREE = Fees(D(0), D(0), D(0))


def bar(price=10, status=1, ratio=1):
    return {"open": price, "close": price, "high": price, "low": price,
            "tradestatus": status, "is_st": 0, "limit_up": 1000, "limit_down": 0.01, "adj_ratio": ratio}


class LedgerTests(unittest.TestCase):
    def test_decision_day_never_has_a_fill(self):
        book = replay({"2024-01-02": {"A": bar()}, "2024-01-03": {"A": bar(11)}},
                      {"2024-01-02": {"A": .5}}, capital=D(10000), fees=FREE)
        self.assertEqual(book.equity[0]["holdings"], {})
        self.assertEqual(book.orders[0]["shares"], 500)
        self.assertEqual(book.fills[0]["date"], "2024-01-03")
        self.assertEqual(book.positions["A"].shares, 500)
        self.assertEqual(book.cash_balance, D(4500))

    def test_future_open_changes_fill_price_not_prior_order_quantity(self):
        def one(price):
            return replay({"2024-01-02": {"A": bar()}, "2024-01-03": {"A": bar(price)}},
                          {"2024-01-02": {"A": .5}}, capital=D(10000), fees=FREE)
        self.assertEqual(one(10).decisions, one(15).decisions)
        self.assertEqual(one(10).orders, one(15).orders)
        self.assertNotEqual(one(10).fills, one(15).fills)

    def test_failed_buy_leaves_cash_and_does_not_promote_another_stock(self):
        sessions = {"2024-01-02": {"A": bar(), "B": bar()}, "2024-01-03": {"A": bar(status=0), "B": bar()}}
        book = replay(sessions, {"2024-01-02": {"A": .5, "B": .5}}, capital=D(10000), fees=FREE)
        self.assertEqual(book.positions["B"].shares, 500)
        self.assertNotIn("A", book.positions)
        self.assertEqual(book.cash_balance, D(5000))

    def test_fixed_shares_drift_without_free_daily_rebalancing(self):
        sessions = {"2024-01-02": {"A": bar(), "B": bar()}, "2024-01-03": {"A": bar(20), "B": bar()},
                    "2024-01-04": {"A": bar(30), "B": bar()}}
        # Buy at 10; subsequent close changes do not change share counts.
        sessions["2024-01-03"]["A"]["open"] = 10
        book = replay(sessions, {"2024-01-02": {"A": .5, "B": .5}}, capital=D(10000), fees=FREE)
        self.assertEqual(book.positions["A"].shares, 500)
        self.assertEqual(book.positions["B"].shares, 500)
        self.assertEqual(D(book.equity[-1]["nav"]), D(20000))
        self.assertEqual(len(book.fills), 2)

    def test_halted_sale_remains_a_position_and_retries_on_resume(self):
        sessions = {"2024-01-02": {"A": bar(), "B": bar()}, "2024-01-03": {"A": bar(), "B": bar()},
                    "2024-01-04": {"A": bar(20), "B": bar(status=0)}, "2024-01-05": {"B": bar(5)}}
        book = replay(sessions, {"2024-01-02": {"A": .5, "B": .5}, "2024-01-03": {}}, capital=D(10000), fees=FREE)
        self.assertEqual(book.equity[2]["holdings"]["B"]["shares"], 500)
        self.assertEqual(D(book.equity[2]["nav"]), D(15000))
        self.assertEqual(book.cash_balance, D(12500))
        self.assertEqual(book.positions, {})
        self.assertTrue(any(e["reason"] == "halted_or_unknown_status" and e["side"] == "sell" for e in book.events))

    def test_lower_limit_blocks_sell(self):
        blocked = {**bar(5), "limit_down": 5}
        book = replay({"2024-01-02": {"A": bar()}, "2024-01-03": {"A": bar()}, "2024-01-04": {"A": blocked}},
                      {"2024-01-02": {"A": .5}, "2024-01-03": {}}, capital=D(10000), fees=FREE)
        self.assertEqual(book.positions["A"].shares, 500)
        self.assertEqual(len(book.pending), 1)

    def test_missing_held_quote_is_stale_not_zero_or_weight_redistribution(self):
        sessions = {"2024-01-02": {"A": bar(), "B": bar()}, "2024-01-03": {"A": bar(), "B": bar()},
                    "2024-01-04": {"A": bar(20)}}
        book = replay(sessions, {"2024-01-02": {"A": .5, "B": .5}}, capital=D(10000), fees=FREE)
        self.assertEqual(D(book.equity[-1]["nav"]), D(15000))
        self.assertEqual(book.equity[-1]["stale_codes"], ["B"])
        self.assertTrue(metrics(book)["withheld"])

    def test_costs_apply_to_actual_fills_and_cash_cannot_be_borrowed(self):
        book = replay({"2024-01-02": {"A": bar(), "B": bar()}, "2024-01-03": {"A": bar(), "B": bar()}},
                      {"2024-01-02": {"A": .5, "B": .5}}, capital=D(10000))
        self.assertEqual([f["shares"] for f in book.fills], [500, 400])
        self.assertEqual(book.cash_balance, D(990))
        self.assertEqual(D(book.equity[-1]["nav"]), D(9990))
        self.assertEqual(sum(D(f["fee"]) for f in book.fills), D(10))

    def test_gap_up_can_reduce_filled_quantity_but_never_resize_the_order_up(self):
        book = replay({"2024-01-02": {"A": bar()}, "2024-01-03": {"A": bar(20)}},
                      {"2024-01-02": {"A": 1}}, capital=D(10000))
        self.assertEqual(book.orders[0]["shares"], 1000)
        self.assertEqual(book.fills[0]["shares"], 400)
        self.assertEqual(book.cash_balance, D(1995))

    def test_T_plus_one_settlement_blocks_same_session_resale(self):
        book = Ledger(D(2000), FREE)
        for day in ("2024-01-02", "2024-01-03"):
            book.start_session(day, {"A": bar()})
            book.execute_open(day, {"A": bar()})
            book.mark_close(day, {"A": bar()})
            if day == "2024-01-02":
                book.plan_close(day, {"A": bar()}, {"A": .5})
        self.assertEqual(book.account.available_quantity("A", 1), 0)
        with self.assertRaisesRegex(ValueError, "current session open"):
            book.execute_open("2024-01-03", {"A": bar()})
        book.plan_close("2024-01-03", {"A": bar()}, {})
        self.assertEqual(book.positions["A"].shares, 100)
        book.start_session("2024-01-04", {"A": bar()})
        book.execute_open("2024-01-04", {"A": bar()})
        self.assertNotIn("A", book.positions)

    def test_dividend_receivable_does_not_fund_buys_before_payment(self):
        sessions = {"2024-01-02": {"A": bar()}, "2024-01-03": {"A": bar()},
                    "2024-01-04": {"A": bar(9, ratio=10/9)}, "2024-01-05": {"A": bar(9, ratio=10/9)}}
        action = Action("A", "2024-01-04", "2024-01-02", D(1), D(1), "2024-01-05")
        book = replay(sessions, {"2024-01-02": {"A": .5}}, capital=D(2000), fees=FREE, actions=[action])
        self.assertEqual(D(book.equity[2]["cash"]), D(1000))
        self.assertEqual(D(book.equity[2]["receivables"]), D(100))
        self.assertEqual(D(book.equity[2]["nav"]), D(2000))
        self.assertEqual(book.cash_balance, D(1100))
        self.assertEqual(book.issues, set())

    def test_explicit_split_changes_shares_not_cash_and_cancels_stale_orders(self):
        action = Action("A", "2024-01-04", "2024-01-02", multiplier=D(2))
        book = replay({"2024-01-02": {"A": bar()}, "2024-01-03": {"A": bar()}, "2024-01-04": {"A": bar(5, ratio=2)}},
                      {"2024-01-02": {"A": .5}, "2024-01-03": {}}, capital=D(2000), fees=FREE, actions=[action])
        self.assertEqual(book.positions["A"].shares, 200)
        self.assertEqual(book.cash_balance, D(1000))
        self.assertEqual(D(book.equity[-1]["nav"]), D(2000))
        self.assertEqual(len(book.fills), 1)

    def test_unknown_adjustment_change_withholds_metrics_even_after_full_sale(self):
        book = replay({"2024-01-02": {"A": bar()}, "2024-01-03": {"A": bar()}, "2024-01-04": {"A": bar(9, ratio=1.1)}},
                      {"2024-01-02": {"A": .5}, "2024-01-03": {}}, capital=D(2000), fees=FREE)
        self.assertEqual(book.positions, {})
        self.assertIn("unresolved_corporate_action", book.issues)
        self.assertTrue(metrics(book)["withheld"])

    def test_unknown_limit_and_unknown_ST_do_not_allow_a_buy(self):
        for change in ({"limit_up": None}, {"is_st": None}, {"open": 0}):
            book = replay({"2024-01-02": {"A": bar()}, "2024-01-03": {"A": {**bar(), **change}}},
                          {"2024-01-02": {"A": 1}}, capital=D(2000), fees=FREE)
            self.assertEqual(book.fills, [])
            self.assertEqual(book.cash_balance, D(2000))

    def test_action_requires_payment_date_and_valid_chronology(self):
        with self.assertRaises(ValueError):
            Action("A", "2024-01-04", "2024-01-02", D(1))
        with self.assertRaises(ValueError):
            Action("A", "2024-01-04", "2024-01-05")

    def test_cash_and_positions_reconstruct_all_closing_NAVs(self):
        book = replay({"2024-01-02": {"A": bar()}, "2024-01-03": {"A": bar()}, "2024-01-04": {"A": bar(12)}},
                      {"2024-01-02": {"A": .5}}, capital=D(2000))
        cash_balance = book.initial_cash
        shares = {}
        for row in book.equity:
            for fill in (f for f in book.fills if f["date"] == row["date"]):
                direction = 1 if fill["side"] == "buy" else -1
                cash_balance -= direction * D(fill["notional"]) + D(fill["fee"])
                shares[fill["code"]] = shares.get(fill["code"], 0) + direction * fill["shares"]
            self.assertEqual(cash_balance, D(row["cash"]))
            self.assertEqual({c: p["shares"] for c, p in row["holdings"].items()}, {c: n for c, n in shares.items() if n})
            self.assertEqual(cash_balance + sum((D(p["mark"]) * p["shares"] for p in row["holdings"].values()), D(0)), D(row["nav"]))


if __name__ == "__main__":
    unittest.main()
