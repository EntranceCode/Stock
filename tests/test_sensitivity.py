"""Self-contained tests of execution shocks and the reviewed offline report."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hybrid_quant import annual, cli, research
from hybrid_quant.replay import D, Ledger
from hybrid_quant.server import DashboardApplication
from scripts import run_sensitivity as study

FUND = "sh.510300"
DAYS = ("2024-01-02", "2024-01-03", "2024-02-01", "2024-02-02", "2024-02-05")


class SensitivityTests(unittest.TestCase):
    def setUp(self):
        bars = {d: {code: dict(open=10, close=10, limit_down=9, limit_up=11,
                                tradestatus=1, is_st=0, adj_ratio=1)
                    for code in annual.FUND | {"stock"}} for d in DAYS}
        self.data = (bars, [], {DAYS[0]: {"stock": .1}},
                     {DAYS[0]: {"chosen": FUND}, DAYS[2]: {"chosen": None}})
        self.baseline, _ = study.scenario_books(study.COSTS[0], *self.data)

    def test_baseline_and_single_failure_use_the_original_book_rules(self):
        self.assertIs(annual.Ledger, Ledger)
        self.assertIs(research.Ledger, Ledger)
        hits = study.shocks(self.baseline)
        self.assertEqual(hits[DAYS[1], FUND, "buy"], {"mixed", "dynamic", "hold_510300"})
        self.assertEqual(hits[DAYS[1], "stock", "buy"], set(annual.GROUPS))
        original = deepcopy(self.data)
        for key, affected in hits.items():
            case = study.Scenario("one", "one", missed=key)
            books, _ = study.scenario_books(case, *self.data)
            result = study.evaluate(case, books, self.data, self.baseline, affected)
            self.assertEqual(sum(s["misses"] for s in result["groups"].values()), len(affected))
            if key == (DAYS[1], FUND, "buy"):
                self.assertEqual(books["hold_510300"].equity, books["stocks_cash"].equity)
            if key == (DAYS[3], FUND, "sell"):
                self.assertEqual(books["mixed"].fills[-1]["date"], DAYS[4])
                self.assertEqual(books["mixed"].equity[3]["holdings"][FUND]["shares"], 1000)
        self.assertEqual(self.data, original)

    def test_slippage_is_paid_on_top_of_minimum_and_can_reduce_size(self):
        fees = study.CostSchedule(bps=10)
        account = study.CostAccount(D("1005"), fees)
        self.assertEqual(fees.charge(D(1000), "buy"), D("6.00"))
        self.assertEqual(fees.charge(D(1000), "sell"), D("6.50"))
        self.assertEqual(account.affordable_buy(200, D(5), 100, fees.commission, fees.minimum,
                                                round_to_cents=True), 100)
        case = study.Scenario("high", "high", bps=20)
        books, _ = study.scenario_books(case, *self.data)
        result = study.evaluate(case, books, self.data, self.baseline, set())
        self.assertEqual(result["groups"]["mixed"]["slippage"], D(42))
        self.assertEqual(result["groups"]["mixed"]["fees"], D(57))

    def test_different_shock_and_noncausal_history_are_rejected(self):
        key = DAYS[3], FUND, "sell"
        case = study.Scenario("one", "one", missed=key)
        books, _ = study.scenario_books(case, *self.data)
        with self.assertRaises(ValueError):
            study.evaluate(case, books, self.data, self.baseline, {"mixed"})
        books["mixed"].decisions[0]["scope"] = sorted(annual.FUND | {"stock"})
        with self.assertRaisesRegex(ValueError, "Prior orders"):
            study.evaluate(case, books, self.data, self.baseline, study.shocks(self.baseline)[key])
        with self.assertRaises(ValueError):
            study.Scenario("bad", "bad", bps=-1)

    def test_equal_assets_share_a_rank(self):
        groups = {k: {"nav": D(v)} for k, v in zip("abc", ("400.00", "99.99", "400"))}
        study.ranks(groups)
        self.assertEqual([s["rank"] for s in groups.values()], [1, 3, 1])

    def test_cli_check_does_not_publish(self):
        with patch("subprocess.call", return_value=2) as call:
            self.assertEqual(cli.main(["sensitivity", "--check"]), 2)
            self.assertEqual(call.call_args.args[0][-2:], [str(study.ROOT / "scripts/run_sensitivity.py"), "--check"])


class PublishedReportTests(unittest.TestCase):
    def test_summary_matches_frozen_figures_and_covers_every_fill_once(self):
        html = study.REPORT.read_text(encoding="utf-8")
        result = json.loads(html.split('id="data">')[1].split("</script>")[0])
        self.assertEqual(study.render(result), html)
        self.assertIs(result["backtest_ready"], False)
        summary = study.read(study.ROOT / "docs/annual-results.json")
        self.assertEqual(set(summary["years"]), set(result["years"]))
        for year, cases in result["years"].items():
            original = summary["years"][year]["groups"]
            self.assertEqual([c["id"] for c in cases if not c["missed"]], [c.id for c in study.COSTS])
            self.assertEqual(len({c["id"] for c in cases}), len(cases))
            for group, row in original.items():
                base = cases[0]["groups"][group]
                self.assertEqual(D(base["nav"]), D(row["closing_nav"]))
                self.assertEqual(base["drawdown"], abs(row["max_drawdown"]))
                self.assertEqual(sum(c["groups"][group]["misses"] for c in cases), row["fills"])
        result["years"]["2024"][0]["groups"]["mixed"]["nav"] = "0"
        with self.assertRaisesRegex(ValueError, "reviewed results"):
            study.render(result)

    def test_dashboard_serves_only_pinned_data_and_local_scripts(self):
        headers = {"Host": "127.0.0.1:8765"}
        app = DashboardApplication(study.ROOT, store=object())
        response = app.dispatch("GET", "/sensitivity", headers)
        self.assertEqual(response.status, 200)
        self.assertIn(b'<script src="/sensitivity.js">', response.body)
        self.assertNotIn(b"__REPORT_JSON__", response.body)
        self.assertEqual(app.dispatch("GET", "/sensitivity.js", headers).status, 200)
        self.assertEqual(app.dispatch("GET", "/sensitivity?path=alternate", headers).status, 404)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = DashboardApplication(root, store=object())
            self.assertEqual(app.dispatch("GET", "/sensitivity", headers).status, 404)
            (root / "reports").mkdir()
            (root / "reports" / study.REPORT.name).write_text('<script id="data">{}</script>')
            self.assertEqual(app.dispatch("GET", "/sensitivity", headers).status, 409)
