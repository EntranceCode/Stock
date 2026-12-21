"""Check order chronology and directional rejections independently of private data."""
from hashlib import sha256
import json
from pathlib import Path
import unittest

from scripts.audit_annual_openings import SOURCES, reconcile_group


class OpeningAuditTests(unittest.TestCase):
    def setUp(self):
        self.days = ["2024-01-05", "2024-01-08", "2024-01-09"]
        self.order = dict(code="sh.512100", decision_date=self.days[0], id=1, side="buy", shares=100)
        self.fill = dict(code="sh.512100", date=self.days[1], order_id=1, side="buy", price="1.000", shares=100)
        self.opening = dict(open=1.0, preclose=1.0, provider_trade_status=1, provider_is_st=0)
        self.rows = {("sh.512100", self.days[0]): {"close": 1.0}, ("sh.512100", self.days[1]): self.opening}

    def check(self):
        return reconcile_group(self.days, [self.order], [self.fill], [], self.rows)

    def test_first_open_after_weekend_and_pending_at_year_boundary(self):
        self.assertEqual(self.check(), [("sh.512100", self.days[1], "buy")])
        later = dict(self.order, decision_date=self.days[-1], id=2)
        self.assertEqual(reconcile_group(self.days, [later], [], [later], self.rows), [])
        with self.assertRaisesRegex(ValueError, "pending"):
            reconcile_group(self.days, [later], [], [], self.rows)

    def test_bad_chronology_party_and_quantity_cannot_be_reconciled(self):
        for key, value in [("date", self.days[0]), ("date", self.days[2]), ("side", "sell"),
                           ("code", "sh.510500"), ("shares", 200), ("price", "1.001")]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                reconcile_group(self.days, [self.order], [dict(self.fill, **{key: value})], [], self.rows)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            reconcile_group(self.days, [self.order], [self.fill] * 2, [], self.rows)

    def test_status_and_previous_close_have_to_support_the_fill(self):
        self.opening.update(provider_trade_status=0)
        with self.assertRaisesRegex(ValueError, "halt_reported"):
            self.check()
        self.opening.update(provider_trade_status=1, preclose=0.99)
        with self.assertRaisesRegex(ValueError, "reference close"):
            self.check()

    def test_open_at_lower_limit_rejects_sale_but_does_not_block_buy(self):
        self.opening.update(open=0.9)
        self.fill.update(price="0.900")
        self.assertEqual(len(self.check()), 1)
        self.order.update(side="sell")
        self.fill.update(side="sell")
        with self.assertRaisesRegex(ValueError, "at_lower_limit"):
            self.check()

    def test_published_totals_match_frozen_receipt(self):
        root = Path(__file__).resolve().parents[1]
        review = json.loads((root / "reports/annual-openings.json").read_bytes())
        source = (root / SOURCES).read_bytes()
        self.assertEqual(review["sources_sha256"], sha256(source).hexdigest())
        self.assertEqual(len(json.loads(source)["registered"]), 27)
        frozen = json.loads((root / "docs/annual-audit.json").read_bytes())
        self.assertEqual(frozen["fills"], review["simulated_fills"])
        self.assertEqual(review["stocks"] + review["etfs"], frozen["fills"])
        self.assertEqual(sum(review["sides"].values()), frozen["fills"])
        self.assertEqual(review["actual_fills"], "unknown")
        self.assertFalse(review["backtest_ready"])
        self.assertEqual(len(review["pending"]), 1)
