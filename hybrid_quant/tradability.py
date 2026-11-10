"""D4 v1 (2026-11-10): derive the three tradability flags from registered evidence.

Only dimensions with registered evidence are decided:

1. provider trade status (``provider_trade_status == 1``);
2. the listing window (``listed_on`` / ``delist_date`` when the caller supplies
   the security master);
3. price-limit touches (``limit_up`` / ``limit_down`` / ``limit_model_applicable``
   from ``scripts/build_daily_bar_enriched.py``).

Dimension 4, the T+1 sell lock, depends on account state rather than on a bar;
it stays in ``accounting.available_quantity`` and the engine applies it on top
of ``bar.sellable``. Nothing here re-implements it.

Explicitly NOT modelled (T2 scope limitation, recorded in every bundle's
``readiness_gaps`` and written into conclusions): IPO / relisting first-day
limit exemptions, historical ST status, historical trading permissions.
A bar whose evidence is missing or whose price-limit model does not apply fails
closed: all three flags are False and ``reasons`` names exactly what was absent.
An unverified (but present) listing date is a recorded limitation, not a
missing field: the sequence builder already declares ``LISTING_GAP``.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import math

# Prices are stored as floats; a relative tolerance avoids treating cent
# rounding as a limit touch while still catching an exact touch.
_REL_TOL = 1e-9


@dataclass(frozen=True)
class BarEvidence:
    """The registered evidence needed to decide one bar's tradability."""

    trade_date: date
    high: float
    low: float
    provider_trade_status: int | None = None
    limit_up: float | None = None
    limit_down: float | None = None
    limit_model_applicable: bool | None = None
    listed_on: date | None = None
    delist_date: date | None = None
    listing_verified: bool = False


@dataclass(frozen=True)
class TradabilityVerdict:
    tradable: bool
    buyable: bool
    sellable: bool
    reasons: tuple[str, ...]


def _closed(reason: str) -> TradabilityVerdict:
    return TradabilityVerdict(False, False, False, (reason,))


def derive_tradability(evidence: BarEvidence) -> TradabilityVerdict:
    """Decide the three flags independently; missing evidence fails closed.

    A limit-up touch blocks only buying and a limit-down touch blocks only
    selling. Neither makes the bar untradable, and neither is ever copied from
    the provider flag.
    """
    status = evidence.provider_trade_status
    if status is None:
        return _closed("provider_trade_status_missing")
    try:
        halted = int(status) != 1
    except (TypeError, ValueError):
        return _closed("provider_trade_status_invalid")
    if halted:
        return _closed("provider_trade_status_halt")

    reasons: list[str] = []
    if evidence.listed_on is None:
        reasons.append("listing_window_not_supplied")
    else:
        if not evidence.listing_verified:
            reasons.append("listing_window_unverified")
        if evidence.trade_date < evidence.listed_on:
            return _closed("before_listing_date")
        if evidence.delist_date is not None and evidence.trade_date > evidence.delist_date:
            return _closed("after_delist_date")

    if evidence.limit_model_applicable is not True:
        return _closed("limit_model_not_applicable")
    up, down = evidence.limit_up, evidence.limit_down
    if up is None or down is None:
        return _closed("limit_prices_missing")
    values = (up, down, evidence.high, evidence.low)
    if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in values):
        return _closed("limit_or_bar_prices_invalid")
    if up <= 0 or down <= 0 or up < down:
        return _closed("limit_prices_invalid")

    touched_up = evidence.high >= up * (1 - _REL_TOL)
    touched_down = evidence.low <= down * (1 + _REL_TOL)
    if touched_up:
        reasons.append("limit_up_touched")
    if touched_down:
        reasons.append("limit_down_touched")
    return TradabilityVerdict(True, not touched_up, not touched_down, tuple(reasons))
