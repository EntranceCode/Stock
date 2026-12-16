"""Read-only display of snapshot-backed research, independent of formal admission."""
from datetime import date, timedelta
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from hybrid_quant import research
from hybrid_quant.dashboard_store import DashboardStore


class ResearchOverviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.store = DashboardStore(self.root)
        self.folder = self.root / "reports/research/20261216T100000Z_12345678"
        self.folder.mkdir(parents=True)
        days = [(date(2024, 1, 1) + timedelta(days=i)).isoformat() for i in range(242)]
        inputs = dict.fromkeys(research.INPUT_FIELDS)
        inputs.update(stock_baseline=research.BASELINE, stock_manifest_sha256=research.BASE_MANIFEST)
        labels = dict(schema=research.SCHEMA, backtest_ready=False)
        trading = dict(stocks=dict.fromkeys(days), funds={}, targets={}, actions=[], equity_hash="fixture")
        pin = patch.object(research, "TRADING_DIGEST", research.digest(trading))
        pin.start()
        self.addCleanup(pin.stop)
        snapshot = dict(**labels, **trading, inputs=inputs, coverage={}, daily=None)
        fingerprint = research.digest(snapshot)
        self.snapshot = self.root / "data/research" / f"{fingerprint}.json"
        self.snapshot.parent.mkdir(parents=True)
        self.snapshot.write_bytes(research.encode(snapshot))
        config = dict(**labels, **inputs, trading_sha256=research.TRADING_DIGEST, groups=research.GROUPS,
                      snapshot_sha256=fingerprint, capital=20000)
        summary = dict(backtest_ready=False, investment_verdict="not_evaluated", sessions=242, groups={})
        self.results = {"config.json": config, "summary.json": summary, "actions.json": [],
                        "coverage.json": {}, "signals.json": {}}
        for name in research.GROUPS:
            summary["groups"][name] = dict(issues=[], fills=0, closing_nav="20000.00",
                                            metrics=dict(withheld=False, max_drawdown=0))
            for kind in ("orders", "events", "fills", "pending", "decisions", "exposure"):
                self.results[f"{name}_{kind}.json"] = []
            self.results[f"{name}_equity.json"] = [dict(date=d, nav="20000.00", drawdown=0) for d in days]
        self.write_results()

    def write_results(self):
        outputs = {}
        for name, value in self.results.items():
            path = self.folder / name
            path.write_bytes(research.encode(value))
            outputs[name] = research.sha(path)
        manifest = dict(schema=research.SCHEMA, backtest_ready=False, outputs=outputs)
        (self.folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    def test_overview_skips_newer_invalid_report_without_admitting_research_or_creating_a_demo(self):
        bad = self.folder.with_name("20261216T110000Z_12345678")
        shutil.copytree(self.folder, bad)
        (bad / "mixed_orders.json").write_bytes(b"[{}]")
        overview = self.store.overview()
        report = overview["research_2024"]
        self.assertEqual(report["run_id"], self.folder.name)
        self.assertEqual(set(report["groups"]), set(research.GROUPS))
        self.assertEqual(report["groups"]["mixed"]["closing_nav"], 20000)
        self.assertIs(report["backtest_ready"], False)
        self.assertIsNone(overview["latest_run"])
        self.assertFalse(overview["historical_data_admitted"])
        self.snapshot.write_bytes(b"{}")
        self.assertIsNone(self.store.overview()["research_2024"])

    def test_rehashed_outputs_cannot_change_admission_baseline_or_totals(self):
        for name, field, value in (("config.json", "schema", "new"), ("config.json", "trading_sha256", "0" * 64),
                                   ("summary.json", "backtest_ready", True), ("summary.json", "sessions", 241)):
            with self.subTest(field=field), patch.dict(self.results[name], {field: value}):
                self.write_results()
                self.assertIsNone(self.store._latest_research())
        self.results["summary.json"]["groups"]["mixed"]["closing_nav"] = "22222"
        self.write_results()
        self.assertIsNone(self.store._latest_research())

    def test_manifest_cannot_select_files_outside_archive(self):
        self.results["../other.json"] = []
        self.write_results()
        self.assertIsNone(self.store._latest_research())
