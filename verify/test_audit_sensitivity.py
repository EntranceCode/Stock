"""Exercise the independent annual execution audit without private data."""
from copy import deepcopy
from decimal import Decimal
import unittest

from hybrid_quant.replay import Action, Fees, replay
from verify.audit_sensitivity import audit_book


DAYS = ("2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07", "2025-01-08")
FUND = "sh.510300"


class ExecutionAuditTests(unittest.TestCase):
    def setUp(self):
        self.sessions = {d: {FUND: dict(open=1.5, close=1.5, tradestatus=1, is_st=0, adj_ratio=1,
                                      limit_up=1.65, limit_down=1.35)} for d in DAYS}
        self.actions = [Action(FUND, DAYS[2], DAYS[0], Decimal(".005"), pay_date=DAYS[4])]
        # At 150 yuan per fill a one-basis-point penalty rounds up from 0.015 to 0.02.
        self.fees = Fees(minimum=Decimal("5.02"), sell_tax=Decimal(0))
        self.orders = {DAYS[0]: {FUND: .01}, DAYS[2]: {}}

    def trial(self, missed=None):
        sessions = deepcopy(self.sessions)
        if missed:
            sessions[missed][FUND]["tradestatus"] = 0
        book = replay(sessions, self.orders, actions=self.actions, fees=self.fees)
        for event in book.events:
            if event["reason"] == "halted_or_unknown_status":
                event["reason"] = "scenario_missed_open"
        return book

    def check(self, book, **kwargs):
        return audit_book(book, self.sessions, self.actions, funds={FUND}, slippage_bps=1,
                          minimum=Decimal(5), commission=Decimal(".0003"), **kwargs)

    def test_missed_purchase_expires_sale_retries_and_dividend_is_paid_at_close(self):
        failed = self.trial(DAYS[1])
        self.assertEqual(self.check(failed, missed=(DAYS[1], FUND, "buy"))["fills"], 0)
        with self.assertRaises(ValueError):
            self.check(failed)
        with self.assertRaises(ValueError):
            self.check(failed, missed=(DAYS[1], FUND, "sell"))
        sale = self.trial(DAYS[3])
        self.assertEqual(sale.fills[-1]["date"], DAYS[4])
        outcome = self.check(sale, missed=(DAYS[3], FUND, "sell"))
        self.assertEqual(outcome, dict(sessions=5, fills=2, closing_nav=Decimal("19990.46"),
                                       fees=Decimal("10.04"), slippage=Decimal(".04"),
                                       max_drawdown=float(Decimal("19990.46") / 20000 - 1)))
        sale.events.clear()
        with self.assertRaises(ValueError):
            self.check(sale, missed=(DAYS[3], FUND, "sell"))

    def test_stock_sale_tax_and_missed_stock_purchase(self):
        self.fees = Fees(minimum=Decimal("5.02"))
        options = dict(funds=set(), slippage_bps=1, minimum=5, commission=".0003")
        stock = audit_book(self.trial(), self.sessions, self.actions, **options)
        self.assertEqual(stock["fees"], Decimal("10.12"))
        failed = audit_book(self.trial(DAYS[1]), self.sessions, self.actions, **options,
                            missed=(DAYS[1], FUND, "buy"))
        self.assertEqual(failed["closing_nav"], Decimal(20000))

    def test_edited_amounts_and_missing_fields_are_rejected(self):
        for table, index, key in (("equity", 2, "receivables"), ("equity", 3, "cash"), ("equity", 3, "nav"),
                                  ("equity", 3, "drawdown"), ("fills", 0, "shares"), ("fills", 1, "fee"),
                                  ("fills", 0, "price"), ("orders", 1, "decision_date")):
            with self.subTest(table=table, key=key), self.assertRaises(ValueError):
                book = self.trial()
                getattr(book, table)[index][key] = 0
                self.check(book)
        book = self.trial()
        del book.equity[1]["holdings"][FUND]["mark"]
        with self.assertRaises(ValueError):
            self.check(book)

    def test_slippage_can_reduce_the_affordable_lot_count(self):
        # 2,000 shares fit before a 10 bp charge. Only 1,900 fit with it.
        for bars in self.sessions.values():
            bars[FUND].update(open=9.99, close=9.99, limit_down=8, limit_up=11)
        orders = {DAYS[0]: {FUND: 1}}
        terms = dict(funds={FUND}, slippage_bps=10, minimum=5, commission=".0003")
        book = replay(self.sessions, orders, fees=Fees(minimum=Decimal("24.67")))
        self.assertEqual(book.fills[0]["shares"], 1900)
        self.assertEqual(audit_book(book, self.sessions, [], **terms)["slippage"], Decimal("18.98"))
        with self.assertRaises(ValueError):
            audit_book(replay(self.sessions, orders), self.sessions, [], **terms)

    def test_denied_purchase_or_forged_pending_order(self):
        book = self.trial()
        self.sessions[DAYS[1]][FUND]["limit_up"] = 1.5
        with self.assertRaises(ValueError):
            self.check(book)
        self.sessions[DAYS[1]][FUND]["limit_up"] = 1.65
        book.pending.append(book.orders[0])
        with self.assertRaises(ValueError):
            self.check(book)
