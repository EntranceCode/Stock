"""Offline tests for annual controls and the drawdown-only ETF overlay."""
from pathlib import Path
import json
import tempfile
from unittest import TestCase
from unittest.mock import patch

from hybrid_quant import annual as a
from hybrid_quant.etf_data import checked_rows
from hybrid_quant.replay import Action, D
from hybrid_quant.research import rotation


FUND = "sh.510300"
FIRST = "2025-01-02"
NEXT = "2025-01-03"


def bar(price, opening=10):
    return dict(open=opening, close=price, tradestatus=1, is_st=0, adj_ratio=1, limit_up=99, limit_down=.01)


def trial(prices):
    days = [FIRST, NEXT, "2025-01-06", "2025-01-07", "2025-01-08"]
    observed = {d: {FUND: bar(p), "S": bar(10)} for d, p in zip(days, prices)}
    return a.dynamic(observed, [], {FIRST: {"S": .5}}, {FIRST: {"chosen": FUND}})


class AnnualTests(TestCase):
    def test_selection_and_distributions_are_frozen(self):
        selection = a.pinned(a.PACKAGE / "annual_selection.json", a.SELECTION)
        rows = a.catalog()
        self.assertEqual(len({(r["ex_date"], r["code"]) for r in rows}), 31)
        for year in ("2023", "2024", "2025"):
            self.assertEqual(len(selection["years"][year]["targets"]), 10)
        self.assertEqual(next(r["cash_per_share"] for r in rows if r["code"] == "sz.300055"), "0.015")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "changes.json"
            rows[0]["cash_per_share"] = "0"
            path.write_text(json.dumps(rows))
            with self.assertRaisesRegex(ValueError, "Reviewed input changed"):
                a.pinned(path, a.NOTICES)

    def test_extended_etf_dates_must_reconcile(self):
        q = [[FIRST, "1", "1.1", "1.1", "1", "20"]]
        s = [dict(day=FIRST, open="1", close="1.1", high="1.1", low="1", volume="20")]
        self.assertEqual(len(list(checked_rows(q, s, [FIRST], start=FIRST, end=NEXT))), 1)
        s[0]["close"] = "1.01"
        with self.assertRaisesRegex(ValueError, "Disputed"):
            list(checked_rows(q, s, [FIRST], start=FIRST, end=NEXT))

    def test_future_month_cannot_rewrite_prior_signal(self):
        def panel_day(level):
            return {c: dict(total_return=D(level)) for c in a.FUND}
        panel = {"2024-12-31": panel_day(1), FIRST: panel_day(2)}
        before = rotation(panel, 1, year=2025)
        panel["2025-02-05"] = panel_day(.9)
        result = rotation(panel, 1, year=2025)
        self.assertEqual(result[FIRST], before[FIRST])
        self.assertIsNone(result["2025-02-05"]["chosen"])
        self.assertEqual(result[FIRST]["chosen"], min(a.FUND))

    def test_drawdown_cut_at_close_never_fills_on_the_trigger_day(self):
        first, risk = trial([10, 8.2])
        self.assertEqual(risk[-1]["level"], 1)
        self.assertEqual(risk[-1]["max_etf_target"], D(".4"))
        self.assertEqual(len(first.pending), 1)
        self.assertEqual(first.pending[0]["side"], "sell")
        self.assertEqual(first.pending[0]["decision_date"], NEXT)
        later, _ = trial([10, 8.2, 11])
        self.assertEqual(later.fills[-1]["date"], "2025-01-06")
        self.assertEqual(later.orders, first.orders)
        self.assertEqual(later.equity[:2], first.equity)

    def test_stricter_cut_replaces_a_sell_blocked_at_limit_down(self):
        days = [FIRST, NEXT, "2025-01-06", "2025-01-07", "2025-01-08"]
        prices = [(10, 10, 9), (10, 9, 9), (9, 8.1, 8.1), (7.29, 7.29, 7.29), (7.29, 7.29, 6.561)]
        bars = {day: {FUND: dict(bar(close, opening), limit_down=limit)}
                for day, (opening, close, limit) in zip(days, prices)}
        book, risk = a.dynamic(bars, [], {}, {FIRST: {"chosen": FUND}})
        self.assertEqual([r["level"] for r in risk[2:4]], [1, 2])
        self.assertEqual([o["shares"] for o in book.orders if o["side"] == "sell"], [200, 500])
        self.assertEqual([(f["date"], f["shares"]) for f in book.fills if f["side"] == "sell"],
                         [(days[-1], 500)])
        self.assertEqual(book.account.holdings(), {FUND: 500})
        self.assertEqual(book.pending, [])

    def test_no_accidental_purchase_after_a_drawdown(self):
        # A gap down leaves the position well below 40% even after a 10% account loss.
        bars = {FIRST: {FUND: bar(10)}, NEXT: {FUND: bar(3.5, 5.5)}}
        book, risk = a.dynamic(bars, [], {}, {FIRST: {"chosen": FUND}})
        self.assertEqual(risk[-1]["level"], 1)
        self.assertEqual(book.pending, [])
        self.assertEqual(len(book.fills), 1)

    def test_lock_sells_only_funds_and_preserves_stock_positions(self):
        book, risk = trial([10, 5, 6, 10])
        self.assertTrue(risk[-1]["locked"])
        self.assertEqual(book.account.holdings(), {"S": 500})
        self.assertEqual(book.fills[-1]["side"], "sell")
        self.assertEqual(book.fills[-1]["code"], FUND)

    def test_cash_and_hold_controls_do_not_rerank_or_trade_monthly(self):
        sessions = {day: {c: bar(v) for c in a.FUND | {"S"}}
                    for day, v in ((FIRST, 10), (NEXT, 10), ("2025-02-05", 11), ("2025-02-06", 12))}
        signals = {FIRST: {"chosen": FUND}, "2025-02-05": {"chosen": None}}
        action = Action(FUND, "2025-02-05", FIRST, D(".012"), pay_date="2025-02-06")
        with patch.dict(a.COUNTS, {2025: 4}):
            books, _ = a.compare(2025, sessions, [action], {FIRST: {"S": .5}}, signals)
        self.assertEqual(set(books), set(a.GROUPS))
        hold = books["hold_510300"]
        self.assertEqual(len(hold.fills), 2)
        self.assertEqual(hold.account.holdings()[FUND], 1000)
        self.assertEqual(a.etf_pnl(hold)[FUND]["dividends"], D(12))
        self.assertEqual(a.etf_pnl(hold)[FUND]["net"], hold.nav() - books["stocks_cash"].nav())
        self.assertNotIn(FUND, books["mixed"].account.holdings())
        self.assertEqual(books["stocks_cash"].account.holdings(), {"S": 500})
