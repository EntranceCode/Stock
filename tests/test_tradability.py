"""D4 v1: the tradability decision is a pure, independently testable function."""
from datetime import date
import unittest

from hybrid_quant.tradability import (BarEvidence, complete_long_holiday_limit,
                                      derive_tradability, reason_class)

DAY = date(2024, 3, 4)


def evidence(**overrides) -> BarEvidence:
    values = dict(trade_date=DAY, high=10.5, low=9.5,
                  provider_trade_status=1, limit_up=11.0, limit_down=9.0,
                  limit_model_applicable=True, listed_on=date(2010, 1, 1),
                  delist_date=None, listing_verified=True)
    values.update(overrides)
    return BarEvidence(**values)


class TradabilityTests(unittest.TestCase):
    def test_clean_bar_is_tradable_buyable_and_sellable(self):
        verdict = derive_tradability(evidence())
        self.assertEqual((verdict.tradable, verdict.buyable, verdict.sellable), (True, True, True))
        self.assertEqual(verdict.reasons, ())

    def test_limit_up_touch_blocks_only_buying(self):
        verdict = derive_tradability(evidence(limit_up=10.5))
        self.assertEqual((verdict.tradable, verdict.buyable, verdict.sellable), (True, False, True))
        self.assertIn("limit_up_touched", verdict.reasons)

    def test_limit_down_touch_blocks_only_selling(self):
        verdict = derive_tradability(evidence(limit_down=9.5))
        self.assertEqual((verdict.tradable, verdict.buyable, verdict.sellable), (True, True, False))
        self.assertIn("limit_down_touched", verdict.reasons)

    def test_two_sided_touch_keeps_the_bar_tradable(self):
        verdict = derive_tradability(evidence(limit_up=10.5, limit_down=9.5))
        self.assertEqual((verdict.tradable, verdict.buyable, verdict.sellable), (True, False, False))

    def test_provider_halt_closes_all_three_flags(self):
        verdict = derive_tradability(evidence(provider_trade_status=0))
        self.assertEqual((verdict.tradable, verdict.buyable, verdict.sellable), (False, False, False))
        self.assertEqual(verdict.reasons, ("provider_trade_status_halt",))

    def test_missing_evidence_fails_closed_with_a_precise_reason(self):
        cases = [
            ({"provider_trade_status": None}, "provider_trade_status_missing"),
            ({"provider_trade_status": "unknown"}, "provider_trade_status_invalid"),
            ({"limit_model_applicable": False}, "limit_model_not_applicable"),
            ({"limit_model_applicable": None}, "limit_model_not_applicable"),
            ({"limit_up": None}, "limit_prices_missing"),
            ({"limit_down": None}, "limit_prices_missing"),
            ({"limit_up": float("nan")}, "limit_or_bar_prices_invalid"),
            ({"limit_up": -1.0}, "limit_prices_invalid"),
            ({"limit_up": 8.0}, "limit_prices_invalid"),
        ]
        for overrides, reason in cases:
            with self.subTest(overrides=overrides):
                verdict = derive_tradability(evidence(**overrides))
                self.assertEqual((verdict.tradable, verdict.buyable, verdict.sellable),
                                 (False, False, False))
                self.assertEqual(verdict.reasons, (reason,))

    def test_listing_window_is_checked_when_supplied(self):
        before = derive_tradability(evidence(listed_on=date(2025, 1, 1)))
        after = derive_tradability(evidence(delist_date=date(2023, 1, 1)))
        self.assertEqual(before.reasons, ("before_listing_date",))
        self.assertEqual(after.reasons, ("after_delist_date",))
        self.assertEqual((before.tradable, after.tradable), (False, False))

    def test_unverified_listing_is_recorded_not_invented(self):
        verdict = derive_tradability(evidence(listing_verified=False))
        self.assertTrue(verdict.tradable)
        self.assertIn("listing_window_unverified", verdict.reasons)

    def test_missing_listing_window_is_recorded_not_closed(self):
        verdict = derive_tradability(evidence(listed_on=None))
        self.assertTrue(verdict.tradable)
        self.assertIn("listing_window_not_supplied", verdict.reasons)


class HolidayLimitCompletionTests(unittest.TestCase):
    def test_cross_checked_preclose_produces_ordinary_limits(self):
        completion = complete_long_holiday_limit(10.0, 10.0, 0.10, 0.01,
                                                 high=10.5, low=9.5)
        self.assertIsNotNone(completion)
        self.assertEqual((completion.limit_up, completion.limit_down), (11.0, 9.0))
        self.assertEqual(completion.basis, "post_holiday_preclose_cross_checked")

    def test_disagreeing_preclose_stays_undecidable(self):
        # An ex-rights or relisting base is not the previous observed close.
        self.assertIsNone(complete_long_holiday_limit(2.95, 3.15, 0.10, 0.01))

    def test_missing_or_invalid_evidence_stays_undecidable(self):
        for values in ((None, 10.0, 0.10, 0.01), (10.0, None, 0.10, 0.01),
                       (10.0, 10.0, None, 0.01), (10.0, 10.0, 0.10, None),
                       (10.0, 10.0, 0.0, 0.01), (10.0, 10.0, 0.10, 0.0),
                       (float("nan"), 10.0, 0.10, 0.01), ("x", 10.0, 0.10, 0.01)):
            self.assertIsNone(complete_long_holiday_limit(*values))

    def test_observed_prices_outside_the_derived_band_are_rejected(self):
        self.assertIsNone(complete_long_holiday_limit(10.0, 10.0, 0.10, 0.01,
                                                      high=11.5, low=9.5))

    def test_reason_classes_separate_confirmed_halts_from_unknown_evidence(self):
        self.assertEqual(reason_class("provider_trade_status_halt"), "confirmed_untradable")
        self.assertEqual(reason_class("limit_model_not_applicable"), "evidence_undecidable")
        self.assertEqual(reason_class("listing_window_unverified"), "recorded_limitation")


if __name__ == "__main__":
    unittest.main()
