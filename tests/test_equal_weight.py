"""The equal-weight control must leave every original experiment intact."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hybrid_quant import annual, cli
from hybrid_quant.replay import Action, D
from hybrid_quant.server import DashboardApplication
from scripts import run_sensitivity as study


def published(path):
    html = path.read_text(encoding="utf-8")
    return json.loads(html.split('id="data">')[1].split("</script>")[0])


class EqualWeightTests(unittest.TestCase):
    def setUp(self):
        self.days = ("2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05")
        self.bars = {day: {c: dict(open=10, close=10, limit_down=9, limit_up=11,
                                   tradestatus=1, is_st=0, adj_ratio=1)
                           for c in annual.FUND | {"stock"}} for day in self.days}
        self.targets = {self.days[0]: {"stock": .1}}
        self.fund = "sh.510300"
        self.actions = [Action(self.fund, self.days[2], self.days[0], D(".1"), pay_date=self.days[3])]

    def test_first_close_sizes_next_open_and_dividends_are_not_reinvested(self):
        self.bars[self.days[0]][self.fund]["close"] = 8
        book = study.equal_book(study.COSTS[0], self.bars, self.actions, self.targets)
        self.assertEqual({f["date"] for f in book.fills}, {self.days[1]})
        self.assertEqual({f["code"]: f["shares"] for f in book.fills},
                         {**dict.fromkeys(annual.FUND, 200), self.fund: 300, "stock": 100})
        self.assertEqual(len(book.fills), 5)
        self.assertEqual(book.nav(), D(20000) - 5 * 5 + 30)
        self.assertEqual(annual.etf_pnl(book)[self.fund]["dividends"], D(30))

    def test_failed_first_buy_expires_and_gives_no_dividend(self):
        case = study.Scenario("miss", "miss", missed=(self.days[1], self.fund, "buy"))
        book = study.equal_book(case, self.bars, self.actions, self.targets)
        self.assertNotIn(self.fund, book.positions)
        self.assertEqual(book.nav(), D(20000) - 4 * 5)
        self.assertFalse(book.pending)
        self.targets[self.days[2]] = {"stock": .2}
        with self.assertRaisesRegex(ValueError, "annual basket"):
            study.equal_book(case, self.bars, self.actions, self.targets)

    def test_all_original_scenarios_and_relative_ranks_survive(self):
        old, new = published(study.REPORT), published(study.EQUAL_REPORT)
        self.assertEqual(study.render(new), study.EQUAL_REPORT.read_text(encoding="utf-8"))
        self.assertFalse(new["backtest_ready"])
        self.assertEqual(new["account_days"] * 7, old["account_days"] * 8)
        self.assertEqual(new["years"].keys(), old["years"].keys())
        for year, cases in new["years"].items():
            for case, original in zip(cases, old["years"][year], strict=True):
                info = case.pop("allocation")
                self.assertEqual(set(info["shares"]), annual.FUND)
                eq = case["groups"].pop("equal")
                missed = case["missed"]
                missing = {missed["code"]} if missed and missed["initial"] and missed["asset"] == "etf" else set()
                self.assertEqual({c for c, n in info["shares"].items() if n == 0}, missing)
                self.assertEqual(eq["misses"], int(bool(missed and missed["initial"])))
                for g in case["groups"].values():
                    g["rank"] -= int(D(g["nav"]) < D(eq["nav"]))
                self.assertEqual(case, original)

    def test_only_nav_win_costs_more_drawdown(self):
        wins = []
        for cases in published(study.EQUAL_REPORT)["years"].values():
            for case in cases:
                eq = case["groups"]["equal"]
                for k in ("mixed", "dynamic"):
                    g = case["groups"][k]
                    gap = D(g["nav"]) - D(eq["nav"])
                    if gap > 0:
                        wins.append((case["id"], k, gap))
                        self.assertGreater(g["drawdown"], eq["drawdown"])
        self.assertEqual(wins, [("2025-01-03_sh.510500_buy", "mixed", D("7.10"))])

    def test_separate_route_rejects_even_the_original_reviewed_report(self):
        headers = {"Host": "127.0.0.1:8765"}
        app = DashboardApplication(study.ROOT, store=object())
        self.assertIn(b'stock.equal.v1', app.dispatch("GET", "/equal", headers).body)
        self.assertEqual(app.dispatch("GET", "/equal?file=other", headers).status, 404)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "reports").mkdir()
            (root / "reports" / study.EQUAL_REPORT.name).write_bytes(study.REPORT.read_bytes())
            app = DashboardApplication(root, store=object())
            self.assertEqual(app.dispatch("GET", "/equal", headers).status, 409)

    def test_cli_combines_both_flags(self):
        with patch("subprocess.call", return_value=0) as call:
            self.assertEqual(cli.main(["sensitivity", "--equal-weight", "--check"]), 0)
            self.assertEqual(call.call_args.args[0][-2:], ["--check", "--equal-weight"])
