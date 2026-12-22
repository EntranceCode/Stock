"""Independent replay of the annual scenarios from close targets and raw bars."""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP


def require(valid, reason):
    if not valid:
        raise ValueError(reason)


def number(value):
    result = Decimal(str(value))
    require(result.is_finite(), "Non-finite amount")
    return result


def cents(value):
    return value.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)


def audit_book(book, sessions, actions, *, funds, slippage_bps, minimum, commission, missed=None):
    """Supply (day, code, side) only for a book expected to miss that open."""
    try:
        events = [e for e in book.events if e["reason"] == "scenario_missed_open"]
        require([(e["date"], e["code"], e["side"]) for e in events] == ([] if missed is None else [missed]),
                "Scenario event does not match the intended missed open")
        return _audit(book, sessions, actions, funds, number(slippage_bps), number(minimum), number(commission), events)
    except (KeyError, IndexError, TypeError, AttributeError, ArithmeticError, StopIteration) as exc:
        raise ValueError("Incomplete or invalid scenario journal") from exc


def _audit(book, sessions, actions, funds, bps, minimum, commission, misses):
    days = sorted(sessions)
    require(days and min(bps, minimum, commission) >= 0 and not book.issues, "Invalid scenario")
    require([r["date"] for r in book.equity] == days, "Missing daily valuation")
    require(book.initial_cash == 20000 and book.lot == 100, "Annual account parameters changed")
    cash = peak = Decimal(20000)
    worst = fees = slip = Decimal(0)
    decisions, due, dividends = defaultdict(list), defaultdict(Decimal), defaultdict(dict)
    for action in actions:
        require(action.multiplier == 1 and action.ex_date in sessions and action.pay_date >= action.ex_date
                and action.code not in dividends[action.ex_date], "Invalid dividend")
        dividends[action.ex_date][action.code] = action
    for decision in book.decisions:
        require(decision["date"] in sessions, "Off-calendar decision")
        decisions[decision["date"]].append(decision)
    pending, orders, held = [], [], {}
    fills = iter(book.fills)
    for row in book.equity:
        day = row["date"]
        bars, settled = sessions[day], dict(held)
        for code, a in dividends[day].items():
            due[a.pay_date] += cents(held.get(code, 0) * number(a.cash_per_share))
        queue, pending = pending, []
        for o in sorted(queue, key=lambda x: (x["side"] == "buy", x["id"])):
            code, buy = o["code"], o["side"] == "buy"
            if code in dividends[day]:
                continue
            bar = bars[code]
            price, up, down = map(number, (bar["open"], bar["limit_up"], bar["limit_down"]))
            allowed = (bar["tradestatus"] == 1 and 0 < down <= price <= up and
                       (price < up and bar["is_st"] == 0 if buy else price > down))
            if misses and (misses[0]["date"], misses[0]["order_id"]) == (day, o["id"]):
                event = misses.pop(0)
                require(allowed and event["code"] == code and event["side"] == o["side"],
                        "Invalid missed open")
                allowed = False
            qty = o["shares"] if buy else min(o["shares"], settled.get(code, 0))
            while allowed and qty > 0:
                gross = cents(price * qty)
                penalty = cents(gross * bps / 10000)
                tax = 0 if buy or code in funds else gross * Decimal(".0005")
                fee = cents(max(minimum, gross * commission) + tax) + penalty
                balance = cash + (-gross if buy else gross) - fee
                if balance < 0:
                    qty = qty - 100 if buy else 0
                    continue
                fill = next(fills)
                require((fill["date"], fill["order_id"], fill["code"], fill["side"], fill["shares"])
                        == (day, o["id"], code, o["side"], qty), "Fill identity, date or size mismatch")
                require(tuple(number(fill[k]) for k in ("price", "notional", "fee", "cash_after"))
                        == (price, gross, fee, balance), "Fill price, fee or cash mismatch")
                cash, fees, slip = balance, fees + fee, slip + penalty
                if not buy:
                    settled[code] -= qty
                held[code] = held.get(code, 0) + (qty if buy else -qty)
                if not held[code]:
                    del held[code]
                break
            else:
                if not buy:
                    pending.append(o)
        for pay in [d for d in due if d <= day]:
            cash += due.pop(pay)
        owed = sum(due.values(), Decimal(0))
        nav = cash + owed
        require(not row["stale_codes"] and set(held) == row["holdings"].keys(), "Closing holdings mismatch")
        for code, qty in held.items():
            price, item = number(bars[code]["close"]), row["holdings"][code]
            require(price > 0 and item["shares"] == qty and number(item["mark"]) == price
                    and number(item["value"]) == price * qty, "Closing mark mismatch")
            nav += price * qty
        peak = max(peak, nav)
        loss = nav / peak - 1
        worst = min(worst, loss)
        require((number(row["cash"]), number(row["receivables"]), number(row["nav"])) == (cash, owed, nav)
                and abs(row["drawdown"] - float(loss)) < 1e-12, "Closing account mismatch")
        for decision in decisions[day]:
            targets = {code: number(weight) for code, weight in decision["targets"].items()}
            scope = set(decision.get("scope", bars))
            require(targets.keys() <= scope and number(decision["nav"]) == nav, "Decision mismatch")
            require(all(w >= 0 for w in targets.values()) and sum(targets.values()) <= 1, "Invalid budget")
            pending = [o for o in pending if o["code"] not in scope]
            planned = []
            for code in sorted((held.keys() | targets.keys()) & scope):
                weight = targets.get(code, Decimal(0))
                if weight and (bars[code]["tradestatus"] != 1 or bars[code]["is_st"] != 0):
                    continue
                diff = int(nav * weight / number(bars[code]["close"]) / 100) * 100 - held.get(code, 0)
                if diff:
                    order = dict(id=len(orders) + 1, code=code, side="buy" if diff > 0 else "sell",
                                 decision_date=day, shares=abs(diff))
                    orders.append(order)
                    planned.append(order)
            require(planned == decision["orders"], "Order sizing mismatch")
            pending.extend(planned)
    require(not misses and pending == book.pending and orders == book.orders and not list(fills),
            "Unexpected order, fill, missed open or pending balance")
    return dict(sessions=len(days), fills=len(book.fills), closing_nav=nav, max_drawdown=float(worst),
                fees=fees, slippage=slip)
