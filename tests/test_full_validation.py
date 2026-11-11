"""Full-validation harness checks on a synthetic series directory.

The harness reads a written series, so the fixture writes the same files the
builder produces. Assertions cover the report structure, the accounting red
lines, the slippage ordering, and the gate behaviour: with the gates as the
evidence leaves them the engine must hold cash, and every relaxed run must
reconcile.
"""
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))
from parquet_support import PARQUET_STACK_AVAILABLE, PARQUET_STACK_SKIP_REASON

import importlib.util

spec = importlib.util.spec_from_file_location("full_validation", PROJECT / "scripts/run_full_validation.py")
full_validation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(full_validation)

TZ = timezone(timedelta(hours=8))
SESSION_COUNT = 130
SESSIONS = [date(2024, 1, 2) + timedelta(days=offset) for offset in range(SESSION_COUNT)]
SYMBOLS = ("600000", "600004", "600006")


def write_series(root: Path) -> Path:
    """Write the same files the builder produces, with trailing windows."""
    series_dir = root / "series"
    (series_dir / "sessions").mkdir(parents=True)
    sessions = []
    for index, day in enumerate(SESSIONS):
        directory = series_dir / "sessions" / day.isoformat()
        directory.mkdir()
        securities = [{"symbol": symbol, "exchange": "SSE", "asset_type": "stock",
                       "listed_on": "1999-11-10", "delist_date": None, "buy_lot_size": 100,
                       "settlement_sessions": 1, "industry_exposure": {},
                       "tracking_index": None, "historical_metadata_verified": False,
                       "lookthrough_verified": False, "eligible_for_new_positions": False}
                      for symbol in SYMBOLS]
        window = SESSIONS[max(0, index - 129):index + 1]
        bars = []
        for symbol in SYMBOLS:
            for position, bar_day in enumerate(window):
                price = 10.0 + 0.01 * position + 0.02 * index
                bars.append({"symbol": symbol, "trade_date": bar_day.isoformat(),
                             "open": price, "high": price, "low": price, "close": price,
                             "turnover": 1e8,
                             "available_at": datetime.combine(bar_day, time(16, 30), TZ).isoformat(),
                             "adjusted_close": price, "volume": 100_000,
                             "tradable": True, "buyable": True, "sellable": True})
        factors = []
        for symbol in SYMBOLS:
            if index >= 2:
                factors.append({"symbol": symbol, "quality": 0.08 + 0.001 * SYMBOLS.index(symbol),
                                "value": 0.05,
                                "available_at": datetime.combine(SESSIONS[1], time(0, 0), TZ).isoformat(),
                                "original_version_verified": False})
        payload = {"decision_at": datetime.combine(day, time(16, 30), TZ).isoformat(),
                   "securities": securities, "bars": bars, "factors": factors,
                   "listing_age_sessions": {symbol: 5000 for symbol in SYMBOLS}}
        (directory / "payload.json").write_text(json.dumps(payload), encoding="utf-8")
        (directory / "manifest.json").write_text(json.dumps(
            {"trade_date": day.isoformat(), "payload_sha256": "0" * 64}), encoding="utf-8")
        sessions.append({"trade_date": day.isoformat(),
                         "manifest": f"sessions/{day.isoformat()}/manifest.json"})
    (series_dir / "series.json").write_text(json.dumps({
        "series_id": "test-series", "sessions": sessions,
        "symbols": {"included": list(SYMBOLS)},
        "self_check": {"engine_compatible": True}}), encoding="utf-8")
    return series_dir


def remove_tree(root: Path) -> None:
    if not root.exists():
        return
    for item in sorted(root.rglob("*"), key=lambda path: len(path.parts), reverse=True):
        if item.is_file():
            item.unlink()
        else:
            item.rmdir()


@unittest.skipUnless(PARQUET_STACK_AVAILABLE, PARQUET_STACK_SKIP_REASON)
class FullValidationTests(unittest.TestCase):
    """One gated and one relaxed harness run per class, shared by all checks."""

    @classmethod
    def setUpClass(cls):
        temporary_root = PROJECT / ".test-tmp"
        temporary_root.mkdir(exist_ok=True)
        cls.root = Path(tempfile.mkdtemp(dir=temporary_root))
        cls.addClassCleanup(remove_tree, cls.root)
        cls.series = write_series(cls.root)
        cls.gated = cls.run_harness(relaxed=False)
        cls.relaxed = cls.run_harness(relaxed=True)

    @classmethod
    def run_harness(cls, relaxed):
        output = cls.root / ("relaxed" if relaxed else "gated")
        code = full_validation.main(["--series", str(cls.series), "--out", str(output),
                                     *(["--relax-gates"] if relaxed else [])])
        assert code == 0
        return json.loads((output / "test-series.json").read_text(encoding="utf-8"))

    def test_gates_closed_produces_no_orders_and_records_the_mode(self):
        self.assertEqual(self.gated["gates"], "as_evidence_leaves_them")
        self.assertEqual(self.gated["relaxation_scope"], [])
        for name, run in self.gated["ablations"].items():
            self.assertEqual(run["orders"], 0, name)
            self.assertEqual(run["fills"], 0, name)

    def test_relaxed_runs_reconcile_and_cover_every_section(self):
        report = self.relaxed
        self.assertEqual(report["gates"], "relaxed_for_mechanics_check")
        self.assertEqual(len(report["relaxation_scope"]), 3)
        self.assertEqual(set(report["ablations"]),
                         {"hybrid_full", "stock_only", "etf_only", "defensive_only", "no_stock"})
        self.assertEqual(set(report["slippage_sensitivity"]), {"0bps", "5bps", "10bps", "20bps"})
        self.assertIn("sealed_oos_20", report["time_split"])
        self.assertIn("benchmark", report)
        for name, run in report["ablations"].items():
            self.assertTrue(run["holdings_match"], name)
            self.assertEqual(run["cash_difference"], 0, name)
            self.assertEqual(run["negative_cash_sessions"], 0, name)
        for step, run in report["slippage_sensitivity"].items():
            self.assertTrue(run["holdings_match"], step)
            self.assertEqual(run["negative_cash_sessions"], 0, step)

    def test_d5_records_the_disabled_industry_cap_and_its_limitation(self):
        for report in (self.gated, self.relaxed):
            self.assertEqual(report["industry_neutralization"]["status"], "not_performed")
            self.assertEqual(report["industry_neutralization"]["decision"], "D5")
            self.assertFalse(report["industry_neutralization"]["industry_cap_enabled"])
            self.assertIn("no industry neutralisation", " ".join(report["caveats"]).lower())
        # The synthetic bucket survives only as a declared statistic; it must
        # no longer be a way of silently binding the cap to the whole sleeve.
        self.assertIn("statistics only", self.relaxed["relaxation_scope"][2])

    def test_slippage_monotonically_reduces_final_nav(self):
        report = self.relaxed
        navs = [report["slippage_sensitivity"][step]["final_nav"]
                for step in ("0bps", "5bps", "10bps", "20bps")]
        self.assertEqual(navs, sorted(navs, reverse=True))
        # Trade counts must not change: slippage prices the same orders.
        counts = {report["slippage_sensitivity"][step]["fills"]
                  for step in ("0bps", "5bps", "10bps", "20bps")}
        self.assertEqual(len(counts), 1)

    def test_benchmark_holds_the_same_universe(self):
        benchmark = self.relaxed["benchmark"]
        self.assertEqual(benchmark["symbols_held"], len(SYMBOLS))
        self.assertGreater(benchmark["sessions"], 1)

    def test_risk_matched_static_is_honest_for_all_cash_runs(self):
        # The synthetic fixture has only 130 sessions of history, so no strategy
        # signal fires and even a relaxed run stays in cash. A risk comparison
        # must be declined rather than manufactured.
        for report in (self.gated, self.relaxed):
            static = report["risk_matched_static"]
            self.assertEqual(static["status"], "not_comparable")
            self.assertIsNone(static["exposure_scale"])
            self.assertIn("volatility", static["reason"])
            self.assertIn("zero", static["risk_free_rate"])
            self.assertIn("costless", static["financing_assumption"])

    def test_risk_matched_path_equalises_realised_volatility(self):
        static = [1_000_000.0 * (1 + 0.001 * i + (0.02 if i % 2 else -0.02))
                  for i in range(60)]
        hybrid = [1_000_000.0 * (1 + 0.0005 * i + (0.005 if i % 3 else -0.005))
                  for i in range(60)]
        static_vol = full_validation.annualized_volatility(static)
        hybrid_vol = full_validation.annualized_volatility(hybrid)
        self.assertNotAlmostEqual(static_vol, hybrid_vol, places=3)
        matched, scale = full_validation.risk_matched_path(static, hybrid)
        self.assertGreater(scale, 0)
        self.assertAlmostEqual(full_validation.annualized_volatility(matched),
                               hybrid_vol, places=10)
        self.assertEqual(len(matched), len(static))
        with self.assertRaises(ValueError):
            full_validation.risk_matched_path(static, [1_000_000.0] * 60)

    def test_section_10_3_metrics_are_reported_and_declare_zero_risk_free_rate(self):
        for name, run in self.relaxed["ablations"].items():
            for key in ("annualized_volatility", "sharpe_zero_rf", "fee_ratio"):
                self.assertIn(key, run, name)
            self.assertGreaterEqual(run["fee_ratio"], 0)
        self.assertIn("zero risk-free rate", " ".join(self.relaxed["caveats"]))
        for name, run in self.gated["ablations"].items():
            self.assertEqual(run["annualized_volatility"], 0.0, name)
            self.assertEqual(run["fee_ratio"], 0.0, name)

    def test_strategy_gate_diagnostics_explain_all_cash_runs(self):
        for report in (self.gated, self.relaxed):
            diagnostics = report["strategy_gate_diagnostics"]
            self.assertEqual(diagnostics["orders"], 0)
            self.assertEqual(set(diagnostics["per_sleeve"]),
                             {"stock", "etf_rotation", "defensive"})
            for sleeve, detail in diagnostics["per_sleeve"].items():
                self.assertIn("excluded_count", detail, sleeve)
                self.assertIsInstance(detail["distinct_exclusion_reasons"], list)
                self.assertIsInstance(detail["other_reasons"], list)

    def test_unexecutable_ratio_uses_every_desired_reduction_as_denominator(self):
        for report in (self.gated, self.relaxed):
            for name, run in report["ablations"].items():
                self.assertIn("desired_reductions", run, name)
                self.assertGreaterEqual(run["desired_reductions"],
                                        run["unexecutable_reductions"], name)
                self.assertGreaterEqual(run["unexecutable_ratio"], 0.0, name)
                self.assertLessEqual(run["unexecutable_ratio"], 1.0, name)

    def test_actual_limit_violations_are_reported_by_constraint(self):
        for report in (self.gated, self.relaxed):
            for name, run in report["ablations"].items():
                self.assertIn("actual_limit_violations_by_constraint", run, name)
                self.assertEqual(sum(run["actual_limit_violations_by_constraint"].values()),
                                 run["actual_limit_violations"], name)

    def test_tradability_evidence_is_reported_even_for_an_archived_series(self):
        evidence = self.relaxed["tradability_evidence"]
        self.assertEqual(set(evidence),
                         {"reasons", "reason_classes",
                          "post_holiday_limits_completed_in_product",
                          "post_holiday_limits_applied_in_series"})
        # A series written before the reason-code contract has no counts; the
        # harness must report that absence rather than inventing numbers.
        self.assertEqual(evidence["reasons"], {})
        self.assertEqual(evidence["post_holiday_limits_completed_in_product"], 0)
        self.assertEqual(evidence["post_holiday_limits_applied_in_series"], 0)

    def test_d3_reported_volume_reaches_the_engine_snapshot(self):
        snapshots = full_validation.load_series(self.series, True, SESSIONS[0], SESSIONS[0])
        bars = snapshots[0].known_history(SYMBOLS[0])
        self.assertTrue(bars)
        self.assertTrue(all(bar.volume == 100_000 for bar in bars))


if __name__ == "__main__":
    unittest.main()
