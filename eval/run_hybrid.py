"""Fixed 2024 comparison. Use reviewed stock archive and verify unchanged raw files."""
import argparse
import hashlib
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import uuid4

from causal_engine import Ledger, Fees, D
from causal_research import sessions_from_frame
from dividends import load_actions
from etf_data import CODES, load_panel
from run_causal import PROJECT, LIMITATIONS, load_raw, metrics, save, sha

FUND = {"sh." + c for c in CODES}
ETF_FEES = Fees(sell_tax=D(0))
BASELINE = "20261215T113203Z_a2635e0e"
GROUPS = {"stocks": (1, 0), "etf": (0, 1), "mixed": (.5, .5), "stocks_cash": (.5, 0)}


def rotation(panel, lookback=60):
    days = sorted(panel)
    signals = {}
    month = None
    for i, day in enumerate(days):
        if not day.startswith("2024-") or day[:7] == month:
            continue
        if i < lookback:
            raise ValueError("Insufficient ETF warm-up")
        month = day[:7]
        scores = {c: panel[day][c]["total_return"] / panel[days[i-lookback]][c]["total_return"] - 1
                  for c in sorted(FUND)}
        top = max(scores, key=scores.get)
        signals[day] = {"scores": scores, "chosen": top if scores[top] > 0 else None}
    return signals


def simulate(sessions, actions, stock_targets, signals, stock_weight, fund_weight):
    ledger = Ledger(D("20000"), fee_overrides={code: ETF_FEES for code in FUND})
    for day, bars in sorted(sessions.items()):
        ledger.start_session(day, bars, actions)
        ledger.execute_open(day, bars)
        ledger.mark_close(day, bars)
        annual = stock_weight and day in stock_targets
        monthly = fund_weight and day in signals
        if not annual and not monthly:
            continue
        targets = {c: D(w) * D(stock_weight) for c, w in stock_targets[day].items()} if annual else {}
        if monthly and signals[day]["chosen"]:
            targets[signals[day]["chosen"]] = D(fund_weight)
        ledger.plan_close(day, bars, targets, scope=None if annual else FUND)
    return ledger


def coverage(raw, snapshots):
    result = {}
    for day, status in sorted(snapshots.items()):
        local = raw.loc[raw.date.eq(day), ["code", "tradestatus"]].set_index("code").tradestatus.to_dict()
        common = set(status) & set(local)
        result[day] = dict(roster=len(status), local=len(local), common=len(common),
                           missing=sorted(set(status) - set(local)), extra=sorted(set(local) - set(status)),
                           disputed=sorted(c for c in common if str(status[c]) not in ("0", "1")
                                           or int(status[c]) != local[c]))
    return result


def compare_dates(raw, local, days):
    dates = local["observed"]
    if sorted(dates) != days:
        raise ValueError("Local coverage dates differ from calendar")
    observed = {str(day.date()): set(group.code) for day, group in
                raw.loc[raw.date.between(days[0], days[-1])].groupby("date")}
    result = {}
    for day in days:
        other, cache = set(dates[day]), observed.get(day, set())
        result[day] = dict(local_files=len(other), cache=len(cache), common=len(cache & other),
                           only_local=len(other - cache), only_cache=len(cache - other))
    return result


def exposure(rows):
    result = []
    for row in rows:
        holdings = row["holdings"]
        nav = D(row["nav"])
        stocks = sum((D(p["value"]) for c, p in holdings.items() if c not in FUND), D(0))
        funds = sum((D(p["value"]) for c, p in holdings.items() if c in FUND), D(0))
        if stocks + funds + D(row["cash"]) + D(row["receivables"]) != nav:
            raise ValueError("Unbalanced closing book")
        result.append(dict(date=row["date"], stocks=float(stocks/nav), etf=float(funds/nav),
                           cash=float(D(row["cash"])/nav), receivables=float(D(row["receivables"])/nav)))
    return result


def read(path):
    return json.loads(path.read_bytes())


def run(root, history, funds, local_dates=None):
    base = root / "reports/causal" / BASELINE
    manifest = read(base / "manifest.json")
    for entry in manifest["outputs"]:
        path = (base / entry["path"].replace("\\", "/")).resolve()
        if not path.is_relative_to(base) or sha(path) != entry["sha256"]:
            raise ValueError("Original stock evidence changed")
    history_raw = history.read_bytes()
    snapshot = json.loads(history_raw)
    days = snapshot["sessions"]
    if days != sorted(set(days)) or len(days) != 322 or sum(d.startswith("2024-") for d in days) != 242:
        raise ValueError("Inconsistent session calendar")
    panel, fund_actions, sources = load_panel(funds, days)
    signals = rotation(panel)
    raw, inventory, _ = load_raw(root, "2024-12-31")
    def identities(files):
        return sorted((f["sha256"], f["rows"]) for f in files)
    if identities(inventory) != identities(read(base / "inputs.json")["files"]):
        raise ValueError("Stock inputs differ from the reviewed baseline")
    stock_targets = {r["date"]: r["targets"] for r in read(base / "size_decisions.json")}
    codes = set().union(*stock_targets.values())
    sample = raw.loc[raw.code.isin(codes)]
    sessions, _ = sessions_from_frame(sample, "2024-01-01", "2024-12-31")
    trading = [d for d in days if d.startswith("2024-")]
    if sorted(sessions) != trading or sorted(stock_targets) != trading[:1] or len(signals) != 12:
        raise ValueError("Inconsistent decision dates or trading days")
    for day in trading:
        sessions[day].update(panel[day])
    actions = load_actions((base / "dividends.json").read_bytes(), root, sessions) + fund_actions
    snapshots = snapshot["snapshots"]
    if not snapshots:
        snapshots = {p.stem: read(p) for p in history.parent.glob("2024-??-??.json")}
    gaps = coverage(raw, snapshots)
    local_bytes = local_dates.read_bytes() if local_dates else None
    output = root / "reports/hybrid" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    output.mkdir(parents=True)
    save(output / "signals.json", signals)
    save(output / "coverage.json", gaps)
    if local_bytes:
        save(output / "daily_coverage.json", compare_dates(raw, json.loads(local_bytes), trading))
    save(output / "actions.json", [asdict(a) for a in actions])
    summary = dict(backtest_ready=False, investment_verdict="not_evaluated", sessions=len(sessions),
                   roster_dates=sorted(gaps), etf_ohlc_rows_cross_checked=len(days) * len(FUND),
                   limitations=[s for s in LIMITATIONS if not s.startswith("calendar_")] + [
                       "calendar_from_baostock", "dated_rosters_for_diagnostics_only",
                       "fixed_four_funds_no_independent_halt_feed", "ETF_bands_and_fees_are_scenarios",
                       "retrospective_one_year_comparison"], groups={})
    books = {}
    for name, weights in GROUPS.items():
        ledger = simulate(sessions, actions, stock_targets, signals, *weights)
        books[name] = ledger
        allocation = exposure(ledger.equity)
        save(output / f"{name}_exposure.json", allocation)
        for kind in ("equity", "orders", "fills", "decisions", "events", "pending"):
            save(output / f"{name}_{kind}.json", getattr(ledger, kind))
        summary["groups"][name] = dict(metrics=metrics(ledger), fills=len(ledger.fills),
                                       mean_exposure={k: sum(r[k] for r in allocation)/len(allocation)
                                                      for k in ("stocks","etf","cash","receivables")},
                                       issues=sorted(ledger.issues),
                                       fees=sum((D(f["fee"]) for f in ledger.fills), D(0)),
                                       closing_nav=ledger.equity[-1]["nav"], closing_cash=ledger.equity[-1]["cash"],
                                       idle_fund_months=sum(s["chosen"] is None for s in signals.values()) if weights[1] else None)
    if books["stocks"].equity != read(base / "size_equity.json"):
        raise ValueError("Stock replay diverged from reviewed baseline")
    for left, right in zip(books["mixed"].equity, books["stocks_cash"].equity, strict=True):
        if {c: p for c, p in left["holdings"].items() if c not in FUND} != right["holdings"]:
            raise ValueError("Stock quantities diverge between matched groups")
    if any(book.issues for book in books.values()):
        raise ValueError("Unresolved account issues. Do not publish a comparison")
    save(output / "summary.json", summary)
    save(output / "config.json", dict(stock_baseline=BASELINE, stock_manifest_sha256=sha(base / "manifest.json"),
         history_sha256=hashlib.sha256(history_raw).hexdigest(), sources=sources,
         snapshots_sha256=hashlib.sha256(json.dumps(snapshots, sort_keys=True).encode()).hexdigest(),
         local_dates_sha256=hashlib.sha256(local_bytes).hexdigest() if local_bytes else None,
         stock_fees=asdict(Fees()), etf_fees=asdict(ETF_FEES), groups=GROUPS, lookback=60, capital=20000))
    files = sorted(output.glob("*.json"))
    save(output / "manifest.json", dict(outputs={p.name: sha(p) for p in files},
         code={p: sha(root / "eval" / p) for p in ["run_hybrid.py", "etf_data.py", "causal_engine.py",
                                                   "causal_research.py", "dividends.py", "run_causal.py"]}))
    print(output)
    print((output / "summary.json").read_text(encoding="utf-8"))
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", type=Path, required=True)
    parser.add_argument("--funds", type=Path, required=True)
    parser.add_argument("--local-dates", type=Path)
    args = parser.parse_args()
    run(PROJECT, args.history, args.funds, args.local_dates)
