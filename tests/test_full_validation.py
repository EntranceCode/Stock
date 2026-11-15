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
import shutil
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


    def test_section_10_3_metric_set_is_complete_per_run(self):
        required = ("annualized_return_net_of_fees", "calmar_zero_rf", "turnover",
                    "drawdown_recovery", "concentration", "fee_ratio",
                    "unexecutable_ratio", "max_drawdown", "annualized_volatility",
                    "sharpe_zero_rf")
        for report in (self.gated, self.relaxed):
            for name, run in report["ablations"].items():
                for key in required:
                    self.assertIn(key, run, (name, key))
                self.assertEqual(run["turnover"]["status"], "reported")
                self.assertIn("basis", run["turnover"])
                self.assertIn("basis", run["concentration"])
                self.assertGreaterEqual(run["concentration"]["hhi"], 0.0)
                self.assertLessEqual(run["concentration"]["hhi"], 1.0)

    def test_annualised_helpers_declare_the_252_session_convention(self):
        doubled = [1.0 + index / 252 for index in range(253)]
        self.assertAlmostEqual(full_validation.annualized_return_net(doubled), 1.0, places=6)
        self.assertIsNone(full_validation.calmar_zero_rf([1.0] * 10))

    def test_drawdown_recovery_reports_peak_trough_and_unresolved_paths(self):
        recovered = full_validation.drawdown_recovery([100.0, 110.0, 88.0, 99.0, 110.0, 115.0])
        self.assertEqual(recovered["status"], "recovered")
        self.assertEqual((recovered["peak_session_index"], recovered["trough_session_index"]), (1, 2))
        self.assertEqual(recovered["sessions"], 2)
        self.assertAlmostEqual(recovered["max_drawdown"], 0.2, places=6)
        unresolved = full_validation.drawdown_recovery([100.0, 110.0, 88.0, 95.0])
        self.assertEqual(unresolved["status"], "not_recovered_within_window")
        self.assertIsNone(unresolved["sessions"])
        self.assertEqual(full_validation.drawdown_recovery([100.0] * 5)["status"], "no_drawdown")

    def test_correlation_and_drawdown_flags_are_deterministic(self):
        self.assertAlmostEqual(full_validation.correlation([1.0, 2.0, 3.0], [2.0, 4.0, 6.0]),
                               1.0, places=9)
        self.assertIsNone(full_validation.correlation([1.0, 1.0], [1.0, 2.0]))
        self.assertEqual(full_validation.drawdown_flags([100.0, 110.0, 99.0, 115.0]),
                         [False, False, True, False])

    def test_module_attribution_and_split_methodology_are_declared(self):
        for report in (self.gated, self.relaxed):
            attribution = report["module_attribution"]
            self.assertEqual(attribution["status"], "diagnostic_only")
            self.assertEqual(set(attribution["per_module"]),
                             {"stock_only", "etf_only", "defensive_only", "no_stock"})
            for name, detail in attribution["per_module"].items():
                self.assertIn("full_sample_correlation_with_hybrid", detail, name)
                self.assertIn("last_window_correlation_with_hybrid", detail, name)
                self.assertGreaterEqual(detail["drawdown_overlap_ratio"], 0.0, name)
                self.assertLessEqual(detail["drawdown_overlap_ratio"], 1.0, name)
            methodology = report["time_split_methodology"]
            self.assertFalse(methodology["sealed_oos_is_independent_dataset"])
            self.assertFalse(methodology["parameter_selection_window_used"])
            self.assertFalse(methodology["carry_in_holdings_at_split"])
            target = methodology["drawdown_research_target"]
            self.assertEqual((target["lower"], target["upper"]), (0.15, 0.20))
            self.assertIn(target["status"],
                          ("not_evaluable", "not_met", "within_target", "below_target"))


    def test_pressure_scenarios_report_every_cell_without_selection(self):
        for report in (self.gated, self.relaxed):
            pressure = report["pressure_scenarios"]
            self.assertEqual(pressure["status"], "all_reported")
            self.assertIn("none", pressure["selection"])
            self.assertEqual(set(pressure["commission_sensitivity"]), {"0.5x", "1x", "2x"})
            neighborhood = pressure["parameter_neighborhood"]
            self.assertEqual(set(neighborhood["budgets"]),
                             {"35_40_25", "40_35_25", "45_30_25"})
            self.assertEqual(set(neighborhood["target_annual_vol"]), {"0.1", "0.12", "0.14"})
            self.assertEqual(pressure["market_phases"]["segments"], 3)
            self.assertEqual(len(pressure["market_phases"]["detail"]), 3)
            self.assertEqual(set(pressure["execution_delay"]), {"extra_delay_0", "extra_delay_1"})
            assessment = pressure["vol_target_assessment"]
            self.assertIn(assessment["status"],
                          ("indistinguishable_in_this_window", "differentiated"))
            self.assertEqual(len(assessment["comparison_keys"]), 5)
            self.assertTrue(any("regime labels" in text for text in report["caveats"]))
            cells = (list(pressure["commission_sensitivity"].values())
                     + list(neighborhood["budgets"].values())
                     + list(neighborhood["target_annual_vol"].values())
                     + list(pressure["market_phases"]["detail"].values())
                     + list(pressure["execution_delay"].values()))
            for cell in cells:
                self.assertIn("final_nav", cell)
                self.assertIn("cash_difference", cell)

    def test_extra_execution_delay_is_disclosed_and_validated(self):
        snapshots = full_validation.load_series(self.series, True, SESSIONS[0], SESSIONS[9])
        delayed = full_validation.engine_run(snapshots, full_validation.BUDGETS, 5.0,
                                             execution_delay_sessions=1)
        self.assertEqual(delayed["config"]["extra_execution_delay_sessions"], 1)
        with self.assertRaises(ValueError):
            full_validation.engine_run(snapshots, full_validation.BUDGETS, 5.0,
                                       execution_delay_sessions=2)
        for report in (self.gated, self.relaxed):
            pressure = report["pressure_scenarios"]
            cells = pressure["execution_delay"]
            self.assertEqual(cells["extra_delay_0"]["extra_execution_delay_sessions"], 0)
            self.assertEqual(cells["extra_delay_1"]["extra_execution_delay_sessions"], 1)
            self.assertIn(pressure["execution_delay_timing_check"],
                          ("not_comparable", "shifted_later", "not_shifted"))
            for cell in cells.values():
                self.assertIn("first_fill_trade_date", cell)
                self.assertIn("last_fill_trade_date", cell)
                self.assertIsInstance(cell["rejection_reasons"], dict)
                self.assertIn("actual_limit_violations_by_constraint", cell)

    def test_memory_slices_equal_reloading_the_same_sessions_from_disk(self):
        full = full_validation.load_series(self.series, True)
        for start, end in ((SESSIONS[0], SESSIONS[9]),
                           (SESSIONS[-10], None), (None, SESSIONS[4])):
            from_disk = full_validation.load_series(self.series, True, start, end)
            in_memory = full_validation.slice_snapshots(full, start, end)
            self.assertEqual(len(in_memory), len(from_disk))
            for left, right in zip(from_disk, in_memory):
                self.assertEqual(left.decision_at, right.decision_at)
                self.assertEqual(left.securities, right.securities)
                self.assertEqual(left.histories, right.histories)
                self.assertEqual(left.stock_factors, right.stock_factors)
                self.assertEqual(left.listing_age_sessions, right.listing_age_sessions)

    def test_series_scope_never_invents_symbols(self):
        for report in (self.gated, self.relaxed):
            self.assertTrue(any("candidate subset" in text for text in report["caveats"]))
            self.assertFalse(report["universe_scope"]["is_full_registered_universe"])
        index = json.loads((self.series / "series.json").read_text(encoding="utf-8"))
        scope = full_validation.series_scope(index, ("600000", "600004"))
        self.assertEqual(scope["mode"], "symbol_subset")
        self.assertEqual(scope["loaded_symbols"], 2)
        self.assertEqual(scope["selected_symbols"], ["600000", "600004"])
        self.assertFalse(scope["is_full_registered_universe"])
        limit = full_validation.series_scope(index, symbol_limit=2)
        self.assertEqual(limit["selection"], "first 2 declared symbols in sorted order")
        self.assertEqual(limit["selected_symbols"], ["600000", "600004"])
        whole = full_validation.series_scope(index)
        self.assertEqual(whole["mode"], "all_declared_symbols")
        self.assertEqual(whole["loaded_symbols"], whole["declared_symbols"])
        with self.assertRaises(ValueError):
            full_validation.series_scope(index, ("999999",))
        with self.assertRaises(ValueError):
            full_validation.series_scope(index, ("600000",), 1)
        with self.assertRaises(ValueError):
            full_validation.series_scope(index, symbol_limit=0)

    def test_symbol_subset_loads_only_declared_symbols_and_is_value_identical(self):
        full = full_validation.load_series(self.series, True)
        subset = full_validation.load_series(self.series, True, symbols=("600000",))
        self.assertEqual(len(subset), len(full))
        for whole, part in zip(full, subset):
            for mapping in (part.securities, part.histories, part.stock_factors,
                            part.listing_age_sessions):
                self.assertEqual(set(mapping), {"600000"})
            self.assertEqual(part.securities["600000"], whole.securities["600000"])
            self.assertEqual(part.histories["600000"], whole.histories["600000"])
            self.assertEqual(part.stock_factors["600000"], whole.stock_factors["600000"])
        # The trailing window repeats across sessions; immutable parsed values
        # are shared instead of allocating one object per repeated bar.
        self.assertIs(subset[0].histories["600000"][0].trade_date,
                      subset[1].histories["600000"][0].trade_date)
        self.assertIs(subset[0].histories["600000"][0].available_at,
                      subset[1].histories["600000"][0].available_at)

    def test_incompatible_bundle_schema_is_rejected_without_inventing_fields(self):
        root = Path(tempfile.mkdtemp(dir=PROJECT / ".test-tmp"))
        self.addCleanup(remove_tree, root)
        index = json.loads((self.series / "series.json").read_text(encoding="utf-8"))
        chosen = index["sessions"][:2]
        for entry in chosen:
            source = (self.series / entry["manifest"]).parent
            target = root / Path(entry["manifest"]).parent
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy(source / "manifest.json", target / "manifest.json")
            payload = json.loads((source / "payload.json").read_text(encoding="utf-8"))
            payload["securities"][0].pop("exchange")
            (target / "payload.json").write_text(json.dumps(payload), encoding="utf-8")
        (root / "series.json").write_text(json.dumps({
            "series_id": "old-schema", "sessions": chosen,
            "symbols": index["symbols"], "self_check": index["self_check"]}), encoding="utf-8")
        with self.assertRaises(ValueError) as failure:
            full_validation.load_series(root, True)
        self.assertIn("incompatible bundle schema", str(failure.exception))
        self.assertIn("exchange", str(failure.exception))
        self.assertIn("never invented", str(failure.exception))

    def test_subset_report_declares_scope_and_disclaims_full_universe(self):
        output = self.root / "subset"
        code = full_validation.main(["--series", str(self.series), "--out", str(output),
                                     "--symbol-limit", "2"])
        self.assertEqual(code, 0)
        report = json.loads((output / "test-series.json").read_text(encoding="utf-8"))
        scope = report["universe_scope"]
        self.assertEqual(scope["mode"], "symbol_subset")
        self.assertEqual(scope["loaded_symbols"], 2)
        self.assertEqual(scope["declared_symbols"], 3)
        self.assertEqual(report["series"]["symbols"], 2)
        self.assertEqual(report["series"]["declared_symbols"], 3)
        self.assertTrue(any("symbol subset" in text for text in report["caveats"]))
        self.assertEqual(set(report["pressure_scenarios"]["commission_sensitivity"]),
                         {"0.5x", "1x", "2x"})


if __name__ == "__main__":
    unittest.main()
