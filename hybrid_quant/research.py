"""Fixed 2024 comparison. Use reviewed stock archive and verify unchanged raw files."""
import argparse
import hashlib
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import uuid4

from . import __version__
from .replay import Action, Ledger, Fees, D
from .dividends import load_actions
from .etf_data import CODES, load_panel
from .market_inputs import LIMITATIONS, load_raw, metrics, safe, save, sha, sessions_from_frame

SCHEMA = "stock.research.2024.v1"
BASE_MANIFEST = "91f3f1f640a16be17e271d68a9122f44730dbae6a78f7be481b47cc594fc0948"
# Pin the reviewed decisions and economic inputs independently of a snapshot's filename.
# Retrieval timestamps and optional coverage diagnostics do not affect trading.
TRADING_DIGEST = "3f4bea9e2e33d27dbffd26882ebcf1fcbef012cb62eb8b4ddcce4c2525bcaae4"
TRADING_FIELDS = ("stocks", "funds", "targets", "actions", "equity_hash")
INPUT_FIELDS = {"stock_baseline", "stock_manifest_sha256", "history_sha256",
                "snapshots_sha256", "sources", "local_dates_sha256"}
FUND = {"sh." + c for c in CODES}
ETF_FEES = Fees(sell_tax=D(0))
BASELINE = "20261215T113203Z_a2635e0e"
GROUPS = {"stocks": (1, 0), "etf": (0, 1), "mixed": (.5, .5), "stocks_cash": (.5, 0)}


def rotation(panel, lookback=60, *, year=2024):
    days = sorted(panel)
    signals = {}
    month = None
    for i, day in enumerate(days):
        if not day.startswith(f"{year}-") or day[:7] == month:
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


def encode(value):
    return json.dumps(safe(value), sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def validate_contract(data):
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or data.get("backtest_ready") is not False:
        raise ValueError("Unsupported research contract")
    if set(data) != {*TRADING_FIELDS, "schema", "inputs", "coverage", "daily", "backtest_ready"}:
        raise ValueError("Unexpected snapshot fields")
    inputs = data["inputs"]
    if (not isinstance(inputs, dict) or set(inputs) != INPUT_FIELDS
            or inputs["stock_manifest_sha256"] != BASE_MANIFEST or inputs["stock_baseline"] != BASELINE):
        raise ValueError("Wrong research baseline or provenance fields")
    if digest({key: data[key] for key in TRADING_FIELDS}) != TRADING_DIGEST:
        raise ValueError("Trading inputs differ from reviewed 2024 comparison")


def build(root, history, funds, out, local_dates=None):
    """Import frozen evidence, never import executable code from the evidence directory."""
    root = root.resolve()
    base = root / "reports/causal" / BASELINE
    if sha(base / "manifest.json") != BASE_MANIFEST:
        raise ValueError("Unrecognized stock evidence manifest")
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
    if sorted(sessions) != trading or sorted(stock_targets) != trading[:1]:
        raise ValueError("Inconsistent decision dates or trading days")
    actions = load_actions((base / "dividends.json").read_bytes(), root, sessions) + fund_actions
    snapshots = snapshot["snapshots"]
    if not snapshots:
        snapshots = {p.stem: read(p) for p in history.parent.glob("2024-??-??.json")}
    gaps = coverage(raw, snapshots)
    local_bytes = local_dates.read_bytes() if local_dates else None
    fields = ("open", "close", "adj_ratio", "tradestatus", "is_st", "limit_up", "limit_down")
    stocks = {day: {code: {k: row[k] for k in fields} for code, row in bars.items()}
              for day, bars in sessions.items()}
    inputs = dict(stock_baseline=BASELINE, stock_manifest_sha256=BASE_MANIFEST,
                  history_sha256=hashlib.sha256(history_raw).hexdigest(), sources=sources,
                  snapshots_sha256=hashlib.sha256(json.dumps(snapshots, sort_keys=True).encode()).hexdigest(),
                  local_dates_sha256=hashlib.sha256(local_bytes).hexdigest() if local_bytes else None)
    payload = dict(schema=SCHEMA, backtest_ready=False, inputs=inputs, stocks=stocks, funds=panel,
                   actions=[asdict(a) for a in actions], targets=stock_targets, coverage=gaps,
                   equity_hash=digest(read(base / "size_equity.json")),
                   daily=compare_dates(raw, json.loads(local_bytes), trading) if local_bytes else None)
    validate_contract(payload)
    content = encode(payload)
    path = out / (hashlib.sha256(content).hexdigest() + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb") as handle:
            handle.write(content)
    except FileExistsError:
        if path.read_bytes() != content:
            raise ValueError("Snapshot collision or corruption")
    return path


def load_snapshot(path):
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != path.stem:
        raise ValueError("Snapshot checksum mismatch")
    data = json.loads(content)
    validate_contract(data)
    panel, sessions, targets = data["funds"], data["stocks"], data["targets"]
    days = sorted(panel)
    trading = [day for day in days if day.startswith("2024-")]
    if (len(days) != 322 or len(trading) != 242 or trading != days[-242:]
            or sorted(sessions) != trading or sorted(targets) != trading[:1]
            or len(targets[trading[0]]) != 10 or set(targets[trading[0]]) & FUND):
        raise ValueError("Snapshot calendar or targets inconsistent")
    for bars in panel.values():
        if set(bars) != FUND:
            raise ValueError("Incomplete fund panel")
        for bar in bars.values():
            for field in ("open", "close", "limit_up", "limit_down", "total_return"):
                if bar[field] is not None:
                    value = D(bar[field])
                    if not value.is_finite() or value <= 0:
                        raise ValueError("Invalid fund observation")
                    bar[field] = value
    data["actions"] = [Action(**{**a, "cash_per_share": D(a["cash_per_share"]),
                                "multiplier": D(a["multiplier"])}) for a in data["actions"]]
    return data


def run_snapshot(path, output_root):
    data = load_snapshot(path)
    sessions, panel, stock_targets = data["stocks"], data["funds"], data["targets"]
    actions, gaps = data["actions"], data["coverage"]
    signals = rotation(panel)
    if len(signals) != 12:
        raise ValueError("Inconsistent rotation calendar")
    for day in sessions:
        sessions[day].update(panel[day])
    summary = dict(backtest_ready=False, investment_verdict="not_evaluated", sessions=len(sessions),
                   roster_dates=sorted(gaps), etf_ohlc_rows_cross_checked=len(panel) * len(FUND),
                   limitations=[s for s in LIMITATIONS if not s.startswith("calendar_")] + [
                       "calendar_from_baostock", "dated_rosters_for_diagnostics_only",
                       "fixed_four_funds_no_independent_halt_feed", "ETF_bands_and_fees_are_scenarios",
                       "retrospective_one_year_comparison"], groups={})
    books, allocations = {}, {}
    for name, weights in GROUPS.items():
        ledger = simulate(sessions, actions, stock_targets, signals, *weights)
        books[name] = ledger
        allocation = exposure(ledger.equity)
        allocations[name] = allocation
        summary["groups"][name] = dict(metrics=metrics(ledger), fills=len(ledger.fills),
                                       mean_exposure={k: sum(r[k] for r in allocation)/len(allocation)
                                                      for k in ("stocks","etf","cash","receivables")},
                                       issues=sorted(ledger.issues),
                                       fees=sum((D(f["fee"]) for f in ledger.fills), D(0)),
                                       closing_nav=ledger.equity[-1]["nav"], closing_cash=ledger.equity[-1]["cash"],
                                       idle_fund_months=sum(s["chosen"] is None for s in signals.values()) if weights[1] else None)
    if digest(books["stocks"].equity) != data["equity_hash"]:
        raise ValueError("Stock replay diverged from reviewed baseline")
    for left, right in zip(books["mixed"].equity, books["stocks_cash"].equity, strict=True):
        if {c: p for c, p in left["holdings"].items() if c not in FUND} != right["holdings"]:
            raise ValueError("Stock quantities diverge between matched groups")
    if any(book.issues for book in books.values()):
        raise ValueError("Unresolved account issues. Do not publish a comparison")
    output = output_root / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    output.mkdir(parents=True)
    save(output / "signals.json", signals)
    save(output / "coverage.json", gaps)
    if data["daily"] is not None:
        save(output / "daily_coverage.json", data["daily"])
    save(output / "actions.json", [asdict(a) for a in actions])
    for name, ledger in books.items():
        save(output / f"{name}_exposure.json", allocations[name])
        for kind in ("equity", "orders", "fills", "decisions", "events", "pending"):
            save(output / f"{name}_{kind}.json", getattr(ledger, kind))
    save(output / "summary.json", summary)
    save(output / "config.json", dict(**data["inputs"], schema=SCHEMA, snapshot_sha256=path.stem,
         core_version=__version__, trading_sha256=TRADING_DIGEST, backtest_ready=False,
         stock_fees=asdict(Fees()), etf_fees=asdict(ETF_FEES), groups=GROUPS, lookback=60, capital=20000))
    files = sorted(output.glob("*.json"))
    package = Path(__file__).parent
    dependencies = ("__init__.py", "research.py", "market_inputs.py", "etf_data.py", "replay.py",
                    "accounting.py", "models.py", "dividends.py", "dividends_2024.json")
    save(output / "manifest.json", dict(schema=SCHEMA, backtest_ready=False, outputs={p.name: sha(p) for p in files},
         code={name: sha(package / name) for name in dependencies}))
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("build")
    for arg in ("root", "history", "funds"):
        create.add_argument("--" + arg, type=Path, required=True)
    create.add_argument("--local-dates", type=Path)
    create.add_argument("--out", type=Path, default=Path("data/research"))
    replay = commands.add_parser("replay")
    replay.add_argument("--snapshot", type=Path, required=True)
    replay.add_argument("--out", type=Path, default=Path("reports/research"))
    args = parser.parse_args()
    if args.command == "build":
        print(build(args.root, args.history, args.funds, args.out, args.local_dates))
    else:
        print(run_snapshot(args.snapshot, args.out))


if __name__ == "__main__":
    main()
