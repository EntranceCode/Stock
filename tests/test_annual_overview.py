"""Annual comparison archives are optional, evidence-checked dashboard inputs."""
from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from hybrid_quant.dashboard_store import ANNUAL_GROUPS, ANNUAL_SCHEMA, ANNUAL_SESSIONS, DashboardStore


class AnnualOverviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = DashboardStore(Path(temp.name))
        self.folder = self.store.project_root / "reports/research/annual/20261217T102000Z_12345678"
        self.folder.mkdir(parents=True)
        self.manifest = dict(schema=ANNUAL_SCHEMA, backtest_ready=False, outputs={})
        self.summary = dict(schema=ANNUAL_SCHEMA, backtest_ready=False, investment_verdict="not_evaluated",
                            capital=20000, years={}, reinitialize_each_year=True, sealed_sessions=0)
        self.record("config.json", {})
        self.record("inputs.json", {})
        for year, sessions in ANNUAL_SESSIONS.items():
            days = [(date(int(year), 1, 1) + timedelta(days=i)).isoformat() for i in range(sessions)]
            rows = [dict(date=d, nav="20000.00", drawdown=0) for d in days]
            rows[2].update(nav="18000.00", drawdown=-0.1)
            rows[-1].update(nav="21000.00")
            for kind in ("actions", "signals", "risk"):
                self.record(f"{year}/{kind}.json", [])
            groups = {}
            for name in ANNUAL_GROUPS:
                groups[name] = dict(closing_nav="21000.00", max_drawdown=-0.1, fills=1, fees="5.00")
                for kind in ("orders", "decisions", "events", "pending"):
                    self.record(f"{year}/{name}_{kind}.json", [])
                self.record(f"{year}/{name}_equity.json", rows)
                self.record(f"{year}/{name}_fills.json", [dict(date=days[1], fee="5.00")])
            self.summary["years"][year] = dict(sessions=sessions, groups=groups)
        self.record("summary.json", self.summary)
        self.write_manifest()

    def record(self, name, data):
        path = self.folder / name
        path.parent.mkdir(exist_ok=True)
        body = json.dumps(data).encode()
        path.write_bytes(body)
        self.manifest["outputs"][name] = hashlib.sha256(body).hexdigest()

    def write_manifest(self):
        (self.folder / "manifest.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def test_valid_report_does_not_admit_history_or_create_demo(self):
        newer = self.folder.with_name("20261217T103000Z_deadbeef")
        newer.mkdir()
        (newer / "manifest.json").write_bytes(b'{"schema":')
        overview = self.store.overview()
        report = overview["annual_research"]
        self.assertEqual(report["run_id"], self.folder.name)
        self.assertEqual(len(report["years"]), 3)
        self.assertEqual(len(report["years"]["2025"]["groups"]), 7)
        self.assertEqual(report["years"]["2023"]["groups"]["dynamic"]["closing_nav"], 21000)
        self.assertFalse(overview["historical_data_admitted"])
        self.assertIsNone(overview["latest_run"])
        self.assertIsNone(overview["research_2024"])

    def test_bad_flags_paths_or_files_block_display(self):
        for field, value in (("schema", "old"), ("backtest_ready", True)):
            previous = self.manifest[field]
            self.manifest[field] = value
            self.write_manifest()
            self.assertIsNone(self.store._latest_research(annual=True))
            self.manifest[field] = previous
        name = "2023/risk.json"
        expected = self.manifest["outputs"].pop(name)
        self.write_manifest()
        self.assertIsNone(self.store._latest_research(annual=True))
        self.manifest["outputs"][name] = expected
        for path in ("../summary.json", "2025/../summary.json", r"2025\mixed_equity.json"):
            self.manifest["outputs"][path] = self.manifest["outputs"]["summary.json"]
            self.write_manifest()
            self.assertIsNone(self.store._latest_research(annual=True))
            del self.manifest["outputs"][path]
        self.write_manifest()
        (self.folder / "2023/dynamic_fills.json").write_bytes(b"[]")
        self.assertIsNone(self.store._latest_research(annual=True))

    def test_rehashed_misstatements_are_detected(self):
        group = self.summary["years"]["2024"]["groups"]["hold_510500"]
        for obj, field, value in ((self.summary, "investment_verdict", "passed"),
                                  (self.summary, "sealed_sessions", 10),
                                  (self.summary, "reinitialize_each_year", False),
                                  (self.summary, "capital", 10000), (group, "closing_nav", "22000"),
                                  (group, "max_drawdown", -0.04), (group, "fills", 5), (group, "fees", "0")):
            with self.subTest(field=field):
                previous = obj[field]
                obj[field] = value
                self.record("summary.json", self.summary)
                self.write_manifest()
                self.assertIsNone(self.store._latest_research(annual=True))
                obj[field] = previous
        group["max_drawdown"] = -0.04
        self.record("summary.json", self.summary)
        name = "2024/hold_510500_equity.json"
        rows = json.loads((self.folder / name).read_bytes())
        rows[2]["drawdown"] = -0.04
        self.record(name, rows)
        self.write_manifest()
        self.assertIsNone(self.store._latest_research(annual=True))
