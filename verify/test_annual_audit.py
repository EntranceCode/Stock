"""Offline independent-ledger regression checks using synthetic source quotes."""
import json
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest

from audit_annual import GROUPS, SELECTION, audit_group, checked_outputs, check_signals


class AnnualAuditTests(unittest.TestCase):
    def setUp(self):
        self.days = ["2024-01-02", "2024-01-03", "2024-01-04"]
        code = "sh.600000"
        self.prices = {(day, code): (Decimal(10), Decimal(10)) for day in self.days}
        self.events = {self.days[-1]: [(code, self.days[-1], Decimal(".0565"))]}
        self.orders = [dict(id=1, code=code, shares=100, decision_date=self.days[0], side="buy")]
        self.fills = [dict(order_id=1, code=code, shares=100, date=self.days[1], side="buy",
                           price="10", notional="1000", fee="5", cash_after="18995")]
        self.equity = [
            dict(date=day, holdings={code: dict(shares=100, mark="10", value="1000")} if i else {},
                 cash=cash, nav=nav, drawdown=dd, receivables="0", stale_codes=[])
            for i, (day, cash, nav, dd) in enumerate(zip(
                self.days, ["20000", "18995", "19000.65"], ["20000", "19995", "20000.65"], [0, -.00025, 0]))
        ]
        self.stats = dict(fees="5", fills=1, closing_nav="20000.65", max_drawdown=-.00025)

    def reconcile(self, fills):
        return audit_group("stocks_cash", self.days, self.prices, self.events, {"sh.600000"},
                           self.orders, fills, self.equity, self.stats)

    def test_recomputed_hash_cannot_approve_a_forged_fill(self):
        self.assertEqual(self.reconcile(self.fills)["dividends"], "5.65")
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp)
            outputs = {}

            def write(name, data):
                path = run / name
                path.parent.mkdir(exist_ok=True)
                body = json.dumps(data).encode()
                path.write_bytes(body)
                outputs[name] = sha256(body).hexdigest()

            write("config.json", {})
            write("inputs.json", {})
            for year in SELECTION:
                for kind in ("signals", "risk", "actions"):
                    write(f"{year}/{kind}.json", [])
                for group in GROUPS:
                    for kind in ("orders", "equity", "fills", "pending", "events", "decisions"):
                        write(f"{year}/{group}_{kind}.json", [])
            write("summary.json", {})
            filename = "2024/stocks_cash_fills.json"
            write(filename, [dict(self.fills[0], price="10.01")])
            (run / "manifest.json").write_text(json.dumps({"outputs": outputs}))
            files = checked_outputs(run)
            with self.assertRaisesRegex(ValueError, "price or notional"):
                self.reconcile(files[filename])

    def test_cannot_sell_shares_acquired_at_the_same_open(self):
        self.orders.append(dict(self.orders[0], id=2, side="sell"))
        self.fills.append(dict(self.fills[0], order_id=2, side="sell"))
        with self.assertRaisesRegex(ValueError, "settled shares"):
            self.reconcile(self.fills)

    def test_incorrect_mark_and_missing_distribution(self):
        self.equity[1]["holdings"]["sh.600000"]["mark"] = "9.99"
        with self.assertRaisesRegex(ValueError, "Mark mismatch"):
            self.reconcile(self.fills)
        self.equity[1]["holdings"]["sh.600000"]["mark"] = "10"
        self.events.clear()
        with self.assertRaisesRegex(ValueError, "Closing account"):
            self.reconcile(self.fills)

    def test_signal_reinvestment_cutoff_and_tampered_ranking(self):
        from datetime import date, timedelta

        warm = [(date(2024, 1, 1) - timedelta(days=n)).isoformat() for n in range(60, 0, -1)]
        days = [f"2024-{month:02d}-02" for month in range(1, 13)]
        sessions = warm + days
        codes = ("sh.510050", "sh.510300", "sh.510500", "sh.512100")
        closes = {(d, c): Decimal(10) for d in sessions for c in codes}
        notices = [dict(code=codes[1], available_on=warm[0], ex_date=warm[1], cash_per_share="0.5")]
        signals = {d: dict(scores=dict.fromkeys(codes, "0"), chosen=None) for d in days}
        # The distribution is inside January's window, at the starting close in February.
        january = signals[days[0]]
        january["scores"][codes[1]] = ".05"
        january["chosen"] = codes[1]
        check_signals("2024", signals, sessions, closes, notices)
        january["chosen"] = None
        with self.assertRaisesRegex(ValueError, "selection mismatch"):
            check_signals("2024", signals, sessions, closes, notices)
        january["chosen"] = codes[1]
        january["scores"][codes[2]] = ".01"
        with self.assertRaisesRegex(ValueError, "score mismatch"):
            check_signals("2024", signals, sessions, closes, notices)
