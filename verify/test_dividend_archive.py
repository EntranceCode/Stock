"""Offline acceptance check for the published 2024 pair. No personal data or live APIs."""
import hashlib
import json
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
WITH = ROOT / "reports/causal/20261215T113203Z_a2635e0e"
CONTROL = ROOT / "reports/causal/20261215T113221Z_8e5d8bcb"
AUDIT = ROOT / "reports/causal_validation/20261215T113215Z_2ed2f1e7/audit.json"


def read(folder, name):
    return json.loads((folder / (name + ".json")).read_bytes())


class PublishedDividendPair(unittest.TestCase):
    def test_only_dividends_change_the_annual_book(self):
        for folder in (WITH, CONTROL):
            for item in read(folder, "manifest")["outputs"]:
                path = (folder / item["path"].replace("\\", "/")).resolve()
                self.assertTrue(path.is_relative_to(folder))
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), item["sha256"])
        audit = json.loads(AUDIT.read_bytes())
        self.assertEqual(audit["run_manifest_sha256"], hashlib.sha256((WITH / "manifest.json").read_bytes()).hexdigest())
        for key in ("inputs", "size_selections", "size_orders", "size_decisions", "size_fills"):
            self.assertEqual(read(WITH, key), read(CONTROL, key))
        baseline = read(CONTROL, "summary")["factors"]["size"]
        repaired = read(WITH, "summary")["factors"]["size"]
        self.assertTrue(baseline["metrics"]["withheld"])
        self.assertFalse(repaired["metrics"]["withheld"])
        self.assertFalse(read(WITH, "summary")["backtest_ready"])
        rows = read(WITH, "dividends")
        gaps = [(e["date"], e["code"]) for e in read(CONTROL, "size_events")
                if e["reason"] == "unresolved_corporate_action_mark_frozen"]
        self.assertEqual(gaps, [(r["ex_date"], r["code"]) for r in rows])
        equity = read(WITH, "size_equity")
        control = read(CONTROL, "size_equity")
        self.assertEqual(len(equity), 242)
        self.assertTrue(all(not r["stale_codes"] for r in equity))
        self.assertEqual(sum(bool(r["stale_codes"]) for r in control), 154)
        book = {r["date"]: r["holdings"] for r in equity}
        paid = Decimal(0)
        for day, old in zip(equity, control, strict=True):
            self.assertEqual(day["date"], old["date"])
            if day["date"] < gaps[0][0]:
                self.assertEqual(day, old)
            for row in rows:
                if day["date"] == row["pay_date"]:
                    shares = book[row["record_date"]][row["code"]]["shares"]
                    paid += (shares * Decimal(row["cash_per_share"])).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            self.assertEqual(Decimal(day["cash"]) - Decimal(old["cash"]), paid)
        self.assertEqual(paid, Decimal("351.56"))
        self.assertEqual(paid, Decimal(audit["factors"]["size"]["gross_dividends_paid"]))
        self.assertEqual(Decimal(equity[-1]["nav"]), Decimal("21105.56"))
