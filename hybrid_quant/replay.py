"""Causal daily research ledger. Prices and explicit actions never share a unit.

Selections and fixed share quantities use the decision close. The following
observed session attempts orders at its open. A failed sale stays in the book;
a failed purchase leaves cash. No future eligibility changes a ranking.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
import math

from .accounting import Account, charges, money as cash, target_quantity
from .models import CashDividend, Side


def D(value):
    return Decimal(str(value))


def finite(value, positive=False):
    return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool) and math.isfinite(value) and (value > 0 if positive else value >= 0)


@dataclass(frozen=True)
class Fees:
    commission: Decimal = D("0.0003")
    minimum: Decimal = D("5")
    sell_tax: Decimal = D("0.0005")

    def __post_init__(self):
        if any(not value.is_finite() or value < 0 for value in (self.commission, self.minimum, self.sell_tax)):
            raise ValueError("Fee assumptions must be finite and nonnegative")

    def charge(self, notional, side):
        return cash(sum(charges(notional, Side(side), self.commission, self.minimum, self.sell_tax)))


@dataclass
class Position:
    shares: int
    mark: Decimal
    ratio: float | None
    blocked_action: bool = False


@dataclass(frozen=True)
class Action:
    code: str
    ex_date: str
    available_on: str
    cash_per_share: Decimal = D(0)
    multiplier: Decimal = D(1)
    pay_date: str | None = None

    def __post_init__(self):
        for value in (self.ex_date, self.available_on, self.pay_date):
            if value is not None and date.fromisoformat(value).isoformat() != value:
                raise ValueError("Action dates must be ISO dates")
        if self.available_on > self.ex_date or self.pay_date is not None and self.pay_date < self.ex_date:
            raise ValueError("Action availability/payment chronology is invalid")
        if not self.cash_per_share.is_finite() or self.cash_per_share < 0 or not self.multiplier.is_finite() or self.multiplier <= 0:
            raise ValueError("Invalid action units")
        if self.cash_per_share and self.pay_date is None:
            raise ValueError("Cash dividends require an explicit payment date")


@dataclass
class Ledger:
    initial_cash: Decimal = D(20000)
    fees: Fees = field(default_factory=Fees)
    lot: int = 100
    fee_overrides: dict = field(default_factory=dict)
    account: Account = field(init=False)
    _session: int = field(default=-1, init=False)
    _phase: str = field(default="closed", init=False)
    positions: dict = field(default_factory=dict, init=False)
    pending: list = field(default_factory=list, init=False)
    decisions: list = field(default_factory=list, init=False)
    orders: list = field(default_factory=list, init=False)
    fills: list = field(default_factory=list, init=False)
    events: list = field(default_factory=list, init=False)
    equity: list = field(default_factory=list, init=False)
    issues: set = field(default_factory=set, init=False)
    _sequence: int = field(default=0, init=False)
    _peak: Decimal = field(init=False)
    _last_day: str | None = field(default=None, init=False)
    _opening_ratios: dict = field(default_factory=dict, init=False)

    def __post_init__(self):
        if not self.initial_cash.is_finite() or self.initial_cash <= 0 or type(self.lot) is not int or self.lot <= 0:
            raise ValueError("Invalid capital/lot")
        self.account = Account(self.initial_cash, {})
        self._peak = self.initial_cash

    @property
    def cash_balance(self):
        return self.account.cash_balance

    def nav(self):
        if {c: p.shares for c, p in self.positions.items()} != self.account.holdings():
            raise AssertionError("Marks and settled account disagree")
        return self.account.exact_nav({code: p.mark for code, p in self.positions.items()})

    def event(self, day, code, reason, **extra):
        self.events.append({"date": day, "code": code, "reason": reason, **extra})

    def start_session(self, day, bars, actions=()):
        if self._phase != "closed":
            raise ValueError("Close the current session before starting the next")
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError("Expected an ISO session date")
        if self._last_day is not None and day <= self._last_day:
            raise ValueError("Sessions must advance strictly; cannot process a day twice")
        self._phase = "started"
        self._last_day = day
        self._session += 1
        declared = set()
        for action in actions:
            if action.ex_date != day:
                continue
            if action.code in declared:
                raise ValueError("Multiple same-day actions must be explicitly consolidated")
            declared.add(action.code)
            for order in self.pending:
                if order["code"] == action.code:
                    self.event(day, action.code, "order_cancelled_for_action", order_id=order["id"])
            self.pending = [order for order in self.pending if order["code"] != action.code]
            position = self.positions.get(action.code)
            if position is None:
                continue
            quantity = D(position.shares) * action.multiplier
            if quantity != quantity.to_integral_value():
                raise ValueError("Fractional entitlement requires an explicit rounding policy")
            entitlement = cash(D(position.shares) * action.cash_per_share)
            if entitlement:
                ex = date.fromisoformat(day)
                self.account.accrue_dividends(ex, [CashDividend(action.code, ex, date.fromisoformat(action.pay_date),
                                                              action.cash_per_share)])
            if action.multiplier != 1:
                self.account._rescale_settled(action.code, int(quantity), self._session)
                position.shares = self.account.holdings()[action.code]
            self.event(day, action.code, "explicit_action", shares=position.shares, receivable=str(entitlement))
        self._opening_ratios = {code: p.ratio for code, p in self.positions.items() if code not in declared}

    def _settle_close(self, day):
        # A payment date alone does not establish availability at the open.
        for code, amount in self.account.settle_dividends(date.fromisoformat(day)):
            self.event(day, code, "dividend_paid", amount=str(amount))

    @staticmethod
    def execution_reason(bar, side, blocked):
        if blocked:
            return "unresolved_corporate_action"
        if bar is None:
            return "missing_bar"
        if bar.get("tradestatus") != 1:
            return "halted_or_unknown_status"
        if not finite(bar.get("open"), True):
            return "invalid_open"
        if side == "buy" and bar.get("is_st") != 0:
            return "ST_or_unknown"
        up, down = bar.get("limit_up"), bar.get("limit_down")
        if not finite(up, True) or not finite(down, True) or down >= up:
            return "unknown_price_limit"
        boundary = up if side == "buy" else down
        if D(bar["open"]) < D(down) or D(bar["open"]) > D(up):
            return "outside_reconstructed_price_band"
        if side == "buy" and D(bar["open"]) >= D(boundary):
            return "at_upper_limit"
        if side == "sell" and D(bar["open"]) <= D(boundary):
            return "at_lower_limit"
        return None

    def execute_open(self, day, bars):
        if day != self._last_day or self._phase != "started":
            raise ValueError("Execute only once at the current session open")
        self._phase = "open"
        retained = []
        for order in sorted(self.pending, key=lambda value: (value["side"] == "buy", value["id"])):
            if day <= order["decision_date"]:
                retained.append(order)
                continue
            code, side = order["code"], order["side"]
            position, bar = self.positions.get(code), bars.get(code)
            reason = self.execution_reason(bar, side, bool(position and position.blocked_action))
            if reason:
                self.event(day, code, reason, order_id=order["id"], side=side)
                if side == "sell":
                    retained.append(order)
                continue
            price, shares = D(bar["open"]), order["shares"]
            schedule = self.fee_overrides.get(code, self.fees)
            if side == "sell":
                shares = min(shares, self.account.available_quantity(code, self._session))
            else:
                shares = self.account.affordable_buy(shares, price, self.lot, schedule.commission,
                                                     schedule.minimum, round_to_cents=True)
            if shares <= 0:
                self.event(day, code, "insufficient_cash_or_settled_shares", order_id=order["id"])
                if side == "sell":
                    retained.append(order)
                continue
            notional = cash(price * shares)
            fee = schedule.charge(notional, side)
            if not self.account._post_fill(code, Side(side), shares, price, self._session, 1, notional, fee):
                self.event(day, code, "insufficient_cash_for_sale_fee", order_id=order["id"])
                retained.append(order)
                continue
            held = self.account.holdings().get(code, 0)
            if not held:
                del self.positions[code]
            elif position is None:
                ratio = bar.get("adj_ratio")
                self.positions[code] = Position(held, price, float(ratio) if finite(ratio, True) else None)
            else:
                position.shares = held
            if shares < order["shares"]:
                self.event(day, code, "partial_fill_remainder_expired", order_id=order["id"], unfilled=order["shares"] - shares)
            self.fills.append({"date": day, "order_id": order["id"], "code": code, "side": side,
                               "shares": shares, "price": str(price), "notional": str(notional), "fee": str(fee),
                               "cash_after": str(self.cash_balance)})
        self.pending = retained
        if self.cash_balance < 0:
            raise AssertionError("Ledger cannot borrow cash")

    def mark_close(self, day, bars):
        if day != self._last_day or self._phase != "open":
            raise ValueError("Mark only the current session after its open")
        self._settle_close(day)
        stale = []
        # Inferred ratio changes use the completed close and cannot gate opens.
        # Even an ex-day full sale may have an unrecorded dividend entitlement.
        for code, previous in self._opening_ratios.items():
            bar = bars.get(code)
            ratio = bar.get("adj_ratio") if bar else None
            if previous is not None and finite(ratio, True) and abs(float(ratio) / previous - 1) > 0.0001:
                if code in self.positions:
                    self.positions[code].blocked_action = True
                    # Track successive jumps even while the price stays frozen.
                    self.positions[code].ratio = float(ratio)
                self.issues.add("unresolved_corporate_action")
                self.event(day, code, "unresolved_corporate_action_mark_frozen")
        for code, position in self.positions.items():
            bar = bars.get(code)
            if (position.blocked_action or bar is None or not bar.get("valid_observation", True)
                    or not finite(bar.get("close"), True) or not finite(bar.get("adj_ratio"), True)):
                stale.append(code)
                self.issues.add("stale_held_valuation")
                self.event(day, code, "stale_held_valuation")
                continue
            position.mark = D(bar["close"])
            ratio = bar.get("adj_ratio")
            if finite(ratio, True):
                position.ratio = float(ratio)
        nav = self.nav()
        self._peak = max(self._peak, nav)
        self.equity.append({"date": day, "cash": str(self.cash_balance),
                            "receivables": str(self.account.receivable_balance),
                            "nav": str(nav), "drawdown": float(nav / self._peak - 1), "stale_codes": stale,
                            "holdings": {code: {"shares": p.shares, "mark": str(p.mark), "value": str(p.mark * p.shares)} for code, p in sorted(self.positions.items())}})

        self._phase = "closed"

    def plan_close(self, day, bars, targets, *, scope=None):
        if day != self._last_day or self._phase != "closed":
            raise ValueError("Plan only at the latest completed session close")
        if scope is not None and not set(targets).issubset(scope):
            raise ValueError("Target outside rebalance scope")
        if any(not finite(weight) or weight > 1 for weight in targets.values()) or sum(targets.values()) > 1 + 1e-10:
            raise ValueError("Long-only target weights must sum to at most one")
        if not self.equity or self.equity[-1]["date"] != day:
            raise ValueError("Mark the decision close before planning")
        # New decisions supersede outstanding intentions, never actual holdings.
        retained = []
        for order in self.pending:
            if scope is None or order["code"] in scope:
                self.event(day, order["code"], "superseded_order", order_id=order["id"])
            else:
                retained.append(order)
        self.pending = retained
        nav = self.nav()
        decision = {"date": day, "targets": dict(sorted(targets.items())), "nav": str(nav), "orders": []}
        if scope is not None:
            decision["scope"] = sorted(scope)
        for code in sorted(set(self.positions) | set(targets)):
            if scope is not None and code not in scope:
                continue
            position, bar = self.positions.get(code), bars.get(code)
            current = position.shares if position else 0
            weight = targets.get(code, 0)
            desired = 0
            if weight:
                if bar is None or not finite(bar.get("close"), True) or bar.get("tradestatus") != 1 or bar.get("is_st") != 0:
                    self.event(day, code, "unknown_or_ineligible_decision_bar")
                    continue
                desired = target_quantity(nav, D(weight), D(bar["close"]), self.lot)
            delta = desired - current
            if not delta:
                continue
            if delta > 0 and self.equity[-1]["stale_codes"]:
                self.event(day, code, "buy_blocked_by_stale_account")
                continue
            self._sequence += 1
            order = {"id": self._sequence, "decision_date": day, "code": code,
                     "side": "buy" if delta > 0 else "sell", "shares": abs(delta)}
            self.pending.append(order)
            self.orders.append(dict(order))
            decision["orders"].append(dict(order))
        self.decisions.append(decision)


def replay(sessions, decisions, *, capital=D(20000), fees=None, actions=()):
    ledger = Ledger(capital, fees or Fees())
    for day, bars in sorted(sessions.items()):
        ledger.start_session(day, bars, actions)
        ledger.execute_open(day, bars)
        ledger.mark_close(day, bars)
        if day in decisions:
            ledger.plan_close(day, bars, decisions[day])
    return ledger
