"""Locked annual development replays with matched stock sleeves and no capital carry."""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from . import __version__
from .accounting import money, target_quantity
from .dividends import verify_pdf
from .etf_data import CODES, price_panel
from .market_inputs import LIMITATIONS, load_raw, save, sessions_from_frame, sha
from .models import RiskConfig, RiskState
from .portfolio import drawdown_budget, update_drawdown
from .replay import Action, D, Fees, Ledger
from .research import ETF_FEES, FUND, digest, exposure, read, rotation, simulate

SCHEMA = "stock.annual.v1"
PACKAGE = Path(__file__).parent
WINDOWS = {2023: "2022-09-23", 2024: "2023-09-01", 2025: "2024-09-01"}
COUNTS = {2023: 242, 2024: 242, 2025: 243}
SELECTION = "8fae232503cc8a9abfaf2e24b0f5288ec251f3b56f2901733c83da34618d8891"
NOTICES = "090d6293e32ee761501905a5261150ac39d422fbdce2039788791c92e26e156f"
CALENDAR = "f46339b2652d4289ddb5ea617522a4f686a1dac9230e675abecd7720e485b688"
SINA = "b817eb9a27e850a5bc547721c52798fc8356670e806e40f745bfd211d734c869"
ORIGINAL_EQUITY = {
    "mixed": "aa641ebe17c318ccbcb98a7d23cde7c1947dc108e505343cea3c7191fd0db4e1",
    "stocks_cash": "8da41f4cd476bf48c63befa2a4583562f7a6cb44f69a06171565ceecbbb4eca5",
}
GROUPS = ("stocks_cash", "mixed", "dynamic", *("hold_" + code for code in CODES))
CAPITAL = 20000


def pinned(path, expected):
    obj = read(path)
    if digest(obj) != expected:
        raise ValueError(f"Reviewed input changed: {path.name}")
    return obj


def catalog():
    return pinned(PACKAGE / "annual_notices.json", NOTICES)


def confirmed_actions(root, calendar):
    """Check original notices and record dates before using any cash amounts."""
    prior = dict(zip(calendar[1:], calendar))
    events = {}
    for row in catalog():
        code, ex, pay = row["code"], row["ex_date"], row["pay_date"]
        verify_pdf(row, (root / "pdf" / (row["sha256"] + ".pdf")).read_bytes())
        available = str(date.fromisoformat(row["published"]) + timedelta(days=1))
        if ((code, ex) in events or prior.get(ex) != row["record_date"] or pay not in calendar
                or available != row["available_on"] or available > row["record_date"]):
            raise ValueError(f"Disputed distribution chronology: {code} {ex}")
        events[code, ex] = Action(code, ex, available, D(row["cash_per_share"]), pay_date=pay)
    return events


def stock_panel(raw, year, days, targets, events):
    """Keep the sample fixed, and fail on unexplained adjustments even for unfilled slots."""
    frame = raw.loc[raw.code.isin(targets)]
    bars, _ = sessions_from_frame(frame, days[0], days[-1])
    if sorted(bars) != days or any(set(row) != set(targets) for row in bars.values()):
        raise ValueError(f"Missing selected stock observations in {year}")
    deductions = {(r["code"], r["ex_date"]): D(r["reference_deduction"])
                  for r in catalog() if r["code"] not in FUND and r["ex_date"][:4] == str(year)}
    if {code for code, _ in deductions} - set(targets):
        raise ValueError("Distribution not in selected sample")
    for i, day in enumerate(days):
        for code, bar in bars[day].items():
            if (bar["tradestatus"] not in (0, 1) or bar["is_st"] not in (0, 1)
                    or any(not D(bar[k]).is_finite() or D(bar[k]) <= 0
                           for k in ("open", "high", "low", "close", "adj_ratio"))
                    or not bar["low"] <= min(bar["open"], bar["close"]) <= max(bar["open"], bar["close"]) <= bar["high"]):
                raise ValueError(f"Invalid daily observation {code} {day}")
            if not i:
                continue
            prev = bars[days[i-1]][code]
            jump = abs(bar["adj_ratio"] / prev["adj_ratio"] - 1) > .0001
            if jump != ((code, day) in events):
                raise ValueError(f"Unreconciled adjustment {code} {day}")
            if jump and money(D(prev["close"]) - deductions[code, day]) != D(bar["preclose"]):
                raise ValueError(f"Ex-date reference price conflict {code} {day}")
    return bars


def inputs(lab, evidence, funds):
    selections = pinned(PACKAGE / "annual_selection.json", SELECTION)
    calendar = [r["calendar_date"] for r in pinned(evidence / "calendar.json", CALENDAR)
                if r["is_trading_day"] == "1"]
    events = confirmed_actions(evidence, calendar)
    raw, files, _ = load_raw(lab, "2025-12-31")
    if digest(sorted((f["sha256"], f["rows"]) for f in files)) != selections["stock_partitions"]:
        raise ValueError("Stock selection partitions changed")
    sina = {code + ".sina": (funds / (code + ".sina")).read_bytes() for code in CODES}
    if digest({k: sha256(v).hexdigest() for k, v in sina.items()}) != SINA:
        raise ValueError("Original Sina evidence changed")
    dividends = {key: value.cash_per_share for key, value in events.items() if key[0] in FUND}
    for year, start in WINDOWS.items():
        end = f"{year}-12-31"
        warm = [day for day in calendar if start <= day <= end]
        days = [day for day in warm if day[:4] == str(year)]
        stock = selections["years"][str(year)]
        targets = stock["targets"]
        if (len(days) != COUNTS[year] or stock["selection"]["date"] != days[0]
                or len(targets) != 10 or set(targets) & FUND or set(targets.values()) != {.1}):
            raise ValueError("Unexpected decision calendar or budget")
        bodies = dict(sina)
        for code in CODES:
            path = funds / f"{code}.qq" if year == 2024 else evidence / f"{year}_{code}.qq"
            bodies[code + ".qq"] = path.read_bytes()
        panel = price_panel(bodies, warm, dividends, start=start, end=end)
        signals = rotation(panel, year=year)
        if len(signals) != 12 or min(signals) != days[0]:
            raise ValueError("Missing monthly decision")
        sessions = stock_panel(raw, year, days, targets, events)
        for day in days:
            sessions[day].update(panel[day])
        actions = [event for (_, ex), event in events.items() if ex in days]
        proof = dict(source_hashes={k: sha256(v).hexdigest() for k, v in bodies.items()},
                     etf_bars_checked=len(warm) * len(FUND), stock_rows_checked=len(days) * len(targets),
                     stock_selection=stock, distributions=len(actions),
                     stocks_available=int(raw.loc[raw.date.dt.year == year, "code"].nunique()))
        yield year, sessions, actions, {days[0]: targets}, signals, proof


def dynamic(sessions, actions, stock_targets, signals):
    """Scale only the ETF budget. Outside monthly rotation, a cut may sell but never buy."""
    book = Ledger(D(CAPITAL), fee_overrides={c: ETF_FEES for c in FUND})
    state = RiskState(high_watermark=CAPITAL)
    config = RiskConfig()
    log = []
    chosen = None
    for day, bars in sorted(sessions.items()):
        book.start_session(day, bars, actions)
        book.execute_open(day, bars)
        book.mark_close(day, bars)
        previous = state.drawdown_level
        dd = update_drawdown(state, float(book.nav()), config)
        level, scale = drawdown_budget(state)
        budget = D(".5") * D(scale)
        monthly = day in signals
        if monthly:
            chosen = signals[day]["chosen"]
        targets = {c: D(w) * D(".5") for c, w in stock_targets.get(day, {}).items()}
        if chosen and budget:
            targets[chosen] = budget
        reason = "none"
        if monthly or day in stock_targets:
            # Scheduled rotation keeps the same universe and ordering as the fixed book.
            book.plan_close(day, bars, targets, scope=None if day in stock_targets else FUND)
            reason = "scheduled"
        elif level > previous or state.locked:
            # Keep a queued exit unless the new level requires a larger sale.
            # plan_close replaces the old intent in this fund's scope only.
            for code in sorted(FUND & book.positions.keys()):
                queued = sum(o["shares"] for o in book.pending if o["code"] == code and o["side"] == "sell")
                weight = targets.get(code, D(0))
                desired = target_quantity(book.nav(), weight, D(bars[code]["close"]), book.lot)
                if book.positions[code].shares - desired > queued:
                    book.plan_close(day, bars, {code: weight} if weight else {}, scope={code})
                    reason = "reduce_only"
        log.append(dict(date=day, drawdown=dd, level=level, locked=state.locked,
                        max_etf_target=budget, chosen=chosen, decision=reason))
    return book, log


def compare(year, sessions, actions, targets, signals):
    first = min(sessions)
    books = {
        "stocks_cash": simulate(sessions, actions, targets, {}, .5, 0),
        "mixed": simulate(sessions, actions, targets, signals, .5, .5),
    }
    books["dynamic"], decisions = dynamic(sessions, actions, targets, signals)
    for code in CODES:
        hold = {first: {"chosen": "sh." + code}}
        books["hold_" + code] = simulate(sessions, actions, targets, hold, .5, .5)
    if year == 2024:
        for name, expected in ORIGINAL_EQUITY.items():
            if digest(books[name].equity) != expected:
                raise ValueError("Mismatch with approved 2024 journal: " + name)
    for name, book in books.items():
        if book.issues or len(book.equity) != COUNTS[year]:
            raise ValueError(f"Unresolved {year} {name} book: {sorted(book.issues)}")
        for left, right in zip(book.equity, books["stocks_cash"].equity, strict=True):
            stocks = {c: p for c, p in left["holdings"].items() if c not in FUND}
            if left["date"] != right["date"] or stocks != right["holdings"]:
                raise ValueError(f"Different stock sleeves at {year} {name} {left['date']}")
    return books, decisions


def etf_pnl(book):
    """Reconcile each ETF's trading cash flows, final mark and accrued distributions."""
    result = {}
    for code in sorted(FUND):
        trades = [f for f in book.fills if f["code"] == code]
        flow = sum((D(f["notional"]) * (-1 if f["side"] == "buy" else 1) for f in trades), D(0))
        mark = D(book.equity[-1]["holdings"].get(code, {}).get("value", 0))
        dividends = sum((D(e["receivable"]) for e in book.events
                         if e["code"] == code and e["reason"] == "explicit_action"), D(0))
        fees = sum((D(f["fee"]) for f in trades), D(0))
        result[code] = dict(price_pnl=flow + mark, dividends=dividends, fees=fees,
                            net=flow + mark + dividends - fees)
    return result


def summarize(book):
    nav = book.nav()
    weights = exposure(book.equity)
    etfs = etf_pnl(book)
    return dict(closing_nav=nav, etf_pnl=etfs,
                etf_net=sum((leg["net"] for leg in etfs.values()), D(0)),
                etf_fees=sum((leg["fees"] for leg in etfs.values()), D(0)),
                net_change=float(nav / book.initial_cash - 1),
                max_drawdown=min(r["drawdown"] for r in book.equity),
                fees=sum((D(f["fee"]) for f in book.fills), D(0)), fills=len(book.fills),
                pending=len(book.pending), mean_etf_weight=sum(r["etf"] for r in weights) / len(weights),
                peak_etf_weight=max(r["etf"] for r in weights),
                mean_stock_weight=sum(r["stocks"] for r in weights) / len(weights))


def run(lab, evidence, funds, output_root):
    summary = dict(schema=SCHEMA, backtest_ready=False, investment_verdict="not_evaluated",
                   core_version=__version__, capital=CAPITAL, reinitialize_each_year=True,
                   sealed_sessions=0, years={}, limitations=[
                       s for s in LIMITATIONS if not s.startswith("calendar_")] + [
                       "calendar_baostock", "previously_used_development_data",
                       "ETF_halts_and_depth_unverified", "no_slippage_scenario",
                       "drawdown_overlay_only_on_ETF", "independent_annual_accounts"])
    inputs_log = dict(calendar=CALENDAR, selection=SELECTION, notices=NOTICES, sina=SINA, years={})
    payload = {}
    for year, sessions, actions, targets, signals, proof in inputs(lab, evidence, funds):
        books, decisions = compare(year, sessions, actions, targets, signals)
        inputs_log["years"][str(year)] = proof
        groups = {name: summarize(book) for name, book in books.items()}
        for name, stats in groups.items():
            if stats["closing_nav"] - groups["stocks_cash"]["closing_nav"] != stats["etf_net"]:
                raise ValueError(f"Unexplained cash difference in {year} {name}")
        summary["years"][str(year)] = dict(
            sessions=len(sessions), groups=groups, stocks_held=len(books["stocks_cash"].positions),
            peak_level=max(row["level"] for row in decisions),
            reduction_days=sum(row["decision"] == "reduce_only" for row in decisions),
            idle_signal_months=sum(not item["chosen"] for item in signals.values()),
            rotation_minus_cash=groups["mixed"]["closing_nav"] - groups["stocks_cash"]["closing_nav"],
            dynamic_minus_rotation=groups["dynamic"]["closing_nav"] - groups["mixed"]["closing_nav"])
        payload[f"{year}/signals.json"] = signals
        payload[f"{year}/risk.json"] = decisions
        payload[f"{year}/actions.json"] = [asdict(a) for a in actions]
        for name, book in books.items():
            for kind in ("equity", "orders", "fills", "decisions", "events", "pending"):
                payload[f"{year}/{name}_{kind}.json"] = getattr(book, kind)
    payload["config.json"] = dict(capital=CAPITAL, stock_budget=.5, etf_budget=.5, lookback=60,
                                  lot=100, stock_fees=asdict(Fees()), etf_fees=asdict(ETF_FEES),
                                  recovery_sessions=RiskConfig().recovery_sessions,
                                  groups=GROUPS, slippage_bps=0, reset_each_year=True)
    payload["inputs.json"] = inputs_log
    payload["summary.json"] = summary
    # Write only after every account and the historic reference have reconciled.
    # The manifest is the completion marker and is always written last.
    output = output_root / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    output.mkdir(parents=True, exist_ok=False)
    hashes = {}
    for name, value in sorted(payload.items()):
        path = output / name
        path.parent.mkdir(exist_ok=True)
        save(path, value)
        hashes[name] = sha(path)
    files = ("__init__.py", "annual.py", "annual_selection.json", "annual_notices.json", "accounting.py",
             "research.py", "replay.py", "market_inputs.py", "models.py", "etf_data.py", "dividends.py", "portfolio.py")
    save(output / "manifest.json", dict(schema=SCHEMA, backtest_ready=False, outputs=hashes,
                                        code={name: sha(PACKAGE / name) for name in files}))
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lab-root", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, default=Path("data/research/annual"))
    parser.add_argument("--funds", type=Path, help="Archived 2024 pilot ETF source directory")
    parser.add_argument("--out", type=Path, default=Path("reports/research/annual"))
    args = parser.parse_args()
    print(run(args.lab_root, args.evidence, args.funds or args.lab_root / "data/etf_2024/cfe09f08c82e", args.out))


if __name__ == "__main__":
    main()
