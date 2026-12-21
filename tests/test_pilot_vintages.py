"""No live credentials, PDFs, or financial parquet required."""
from datetime import date, datetime
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hybrid_quant.factors import FactorError, _symbol_factors, load_factor_index, VERIFIED_CLASSIFICATIONS
from scripts import pilot_vintages as pilot


class VintagePilotTests(unittest.TestCase):
    def setUp(self):
        self.first = date(2023, 4, 29)
        self.change = date(2023, 7, 14)
        self.title = "2023年第一季度报告"
        old = pilot.Q1 + pilot.LABEL + "（元） -123.45 9.87"
        new = pilot.Q1 + pilot.LABEL + "（元） -234.56 9.87"
        self.docs = dict(first=(self.first, self.title, [old]),
                         change=(self.change, "关于2023年第一季度报告的更正公告"
                                 "2023年4月29日披露了《2023年第一季度报告》",
                                 ["1、更正前" + old, "2、更正后" + new]),
                         revised=(self.change, self.title + "（更正后）", [new]),
                         year=(date(2024, 4, 29), "2023年年度报告摘要",
                               [pilot.ANNUAL + pilot.LABEL + "-234.56 99.00"]))

    def test_no_backfill_on_first_or_correction_day(self):
        history = pilot.reconcile(self.docs)
        self.assertIsNone(pilot.known_on(history, self.first))
        self.assertEqual(pilot.known_on(history, self.change), Decimal("-123.45"))
        self.assertEqual(pilot.known_on(history, date(2023, 7, 15)), Decimal("-234.56"))

    def test_disagreement_or_changed_unit_fails(self):
        for wrong in ("（万元）-123.45", "（元）-123.46", "（元）--"):
            self.docs["first"][2][0] = pilot.Q1 + pilot.LABEL + wrong + " 9.87"
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                pilot.reconcile(self.docs)

    def test_reversed_table_order_or_inconsistent_date_fails(self):
        self.docs["change"][2].reverse()
        with self.assertRaises(ValueError):
            pilot.reconcile(self.docs)
        self.docs["change"][2].reverse()
        self.docs["revised"] = (self.first, *self.docs["revised"][1:])
        with self.assertRaises(ValueError):
            pilot.reconcile(self.docs)

    def test_invalid_download_does_not_poison_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notice.body"
            with self.assertRaises(ValueError):
                pilot.evidence(path, True, lambda: b"bad response", json.loads)
            self.assertFalse(path.exists())

    def test_snapshot_update_dates_are_never_version_evidence(self):
        day = date(2022, 12, 31)
        row = dict(REPORT_DATE=day, PARENTNETPROFIT=100, BPS=5, TOTAL_SHARE=100)
        for tag in ("next_year_comparable", "unrevised", "snapshot_unverified"):
            with self.subTest(tag=tag):
                self.assertNotIn(tag, VERIFIED_CLASSIFICATIONS)
                availability = {("000545", day): (self.first, tag)}
                record, = _symbol_factors([row], [], availability, "000545")
                self.assertFalse(record["original_version_verified"])

    def test_old_snapshot_claim_is_refused_on_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "manifest.json").write_text(json.dumps({
                "files": [{"symbol": "000545", "path": "legacy.parquet"}]}), encoding="utf-8")
            (folder / "legacy.parquet").touch()
            row = dict(report_date=self.first, available_at=datetime(2023, 4, 30),
                       original_version_verified=True)
            with patch("hybrid_quant.factors._read_rows", return_value=[row]):
                with self.assertRaisesRegex(FactorError, "Rebuild"):
                    load_factor_index(folder)

    def test_midnight_factor_excludes_later_close(self):
        day, announcement = date(2022, 12, 31), date(2023, 4, 26)
        row = dict(REPORT_DATE=day, PARENTNETPROFIT=100, BPS=5, TOTAL_SHARE=100)
        prices = [dict(trade_date=announcement, close=3), dict(trade_date=date(2023, 4, 27), close=7)]
        record, = _symbol_factors([row], prices, {("000545", day): (announcement, None)}, "000545")
        self.assertEqual(record["price_basis"], 3)
