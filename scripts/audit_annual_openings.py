"""Check the frozen annual study's simulated fills against recorded opening constraints."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import sys
import zlib

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from hybrid_quant.annual import FUND
from hybrid_quant.data_registry import DatasetRegistry
from hybrid_quant.market_inputs import price_limits
from scripts.audit_trade_constraints import opening, require
from scripts.build_daily_bar_enriched import ETF_TICK, limit_prices, limit_ratio
from scripts.build_daily_window import FIELDS, checked, normalize_rows, parquet, protocol_rows
from scripts.run_study import reference

SOURCES = "config/annual-opening-sources.json"


def wire_rows(root, source):
    capture = json.loads(checked(root, source["path"], source["sha256"]))
    params = dict(code="sh.512100", fields=FIELDS, frequency="d", adjustflag="3",
                  start=source["start"], end=source["end"])
    require(capture["params"] == params and all(source[k] == v for k, v in params.items()),
            "Unexpected 512100 response")
    return normalize_rows(FIELDS.split(","), protocol_rows(capture), "sh.512100", source["start"], source["end"])


def observations(registry, pins):
    root = registry.project_root
    full, initial = (wire_rows(root, pins[k]) for k in ("wire", "first_query"))
    require(len(full) == len(initial) + 1 and str(full[0]["trade_date"]) == "2023-01-03"
            and all(a == dict(b, source_row=b["source_row"] + 1) for a, b in zip(full[1:], initial, strict=True)),
            "512100 responses disagree")
    datasets = {key: registry._manifest(key)[1]["files"] for key in ("etf_daily", "stock_status_reference")}
    groups = {"sh.512100": full}
    for code, digest in pins["registered"].items():
        dataset = "etf_daily" if code in FUND else "stock_status_reference"
        symbol = code.replace(".", "") if code in FUND else code[3:]
        entry, = [e for e in datasets[dataset] if e["symbol"] == symbol]
        require(entry["sha256"] == digest, f"Status batch changed: {code}")
        rows = parquet(checked(root, entry["path"], digest))
        require(len(rows) == entry["rows"], f"Observation count changed: {code}")
        groups[code] = rows
    result = {}
    for code, rows in groups.items():
        for row in rows:
            key = code, str(row["trade_date"])
            require(key not in result and row["symbol"] == code[3:]
                    and row["exchange"] == {"sh": "SSE", "sz": "SZSE"}[code[:2]],
                    f"Duplicate or wrong observation: {key}")
            result[key] = row
    return result


def reconcile_fill(order, fill, following_day, observations):
    code, side, decision = order["code"], order["side"], order["decision_date"]
    label = f"{code} {following_day} {side}"
    require(side in ("buy", "sell") and following_day and decision < following_day
            and fill["order_id"] == order["id"] and fill["date"] == following_day
            and all(fill[k] == order[k] for k in ("code", "side", "shares")), f"Unexpected fill: {label}")
    previous = observations[code, decision]
    row = observations[code, following_day]
    require(row["preclose"] == previous["close"] and row["preclose"] > 0,
            f"Unexplained reference close: {label}")
    require(Decimal(str(row["open"])) == Decimal(fill["price"]), f"Opening price mismatch: {label}")
    status, st, base = row["provider_trade_status"], row["provider_is_st"], row["preclose"]
    if code in FUND:
        # Same tick and assumed 10% as the four funds in the frozen annual experiment.
        up, down = limit_prices(base, 0.10, ETF_TICK)
    else:
        up, down = price_limits(code, following_day, base, st)
        require((up, down) == limit_prices(base, limit_ratio(code[3:], date.fromisoformat(following_day),
                                                             st == 1, "stock")),
                f"Stock band disagreement: {label}")
    reason = opening(status, st, row["open"], up, down)[0 if side == "buy" else 1]
    require(reason == "no_model_block", f"Opening constraint {reason}: {label}")
    return (code, following_day, side)


def reconcile_group(days, orders, fills, pending, observations):
    require(days == sorted(set(days)) and days, "Bad annual sessions")
    following = dict(zip(days, days[1:]))
    by_id = {f["order_id"]: f for f in fills}
    require(len(by_id) == len(fills) and len({o["id"] for o in orders}) == len(orders),
            "Duplicate annual order or fill")
    result, waiting = [], []
    for order in orders:
        decision = order["decision_date"]
        if decision == days[-1]:
            waiting.append(order)
            continue
        require(decision in following and order["id"] in by_id, "Missing next-open attempt")
        result.append(reconcile_fill(order, by_id.pop(order["id"]), following[decision], observations))
    require(not by_id and waiting == pending, "Unmatched fill or pending order")
    return result


def annual_review(root):
    """Use an exact copy of the frozen journal, even if unrelated newer runs exist."""
    from verify.audit_annual import checked_outputs
    baseline, receipt = reference()
    folder = root / "reports/research/annual"
    match = next((f.parent for f in sorted(folder.glob("*/manifest.json"), reverse=True)
                  if json.loads(f.read_bytes()) == baseline), None)
    require(match is not None and match.resolve().is_relative_to(root), "No frozen study found")
    files = checked_outputs(match)
    source = checked(root, SOURCES, sha256((PROJECT / SOURCES).read_bytes()).hexdigest())
    rows = observations(DatasetRegistry(root / "config/datasets.json", root), json.loads(source))
    keys, pending = [], []
    for name, orders in files.items():
        if not name.endswith("_orders.json"):
            continue
        tag = name.removesuffix("_orders.json")
        days = [x["date"] for x in files[tag + "_equity.json"]]
        # checked_outputs validates every archive member but only returns selected fields.
        path = tag + "_pending.json"
        waiting = json.loads(checked(root, match / path, baseline["outputs"][path]))
        keys.extend(reconcile_group(days, orders, files[tag + "_fills.json"], waiting, rows))
        pending.extend(waiting)
    require(len(keys) == receipt["fills"] and len(pending) == 1, "Annual coverage changed")
    return dict(sources_sha256=sha256(source).hexdigest(), backtest_ready=False, actual_fills="unknown",
                simulated_fills=len(keys), distinct_security_days=len({k[:2] for k in keys}),
                stocks=sum(code not in FUND for code, _, _ in keys),
                etfs=sum(code in FUND for code, _, _ in keys),
                sides=dict(sorted(Counter(k[2] for k in keys).items())),
                additional_512100_fills=sum(code == "sh.512100" for code, _, _ in keys),
                additional_512100_days=len({d for c, d, _ in keys if c == "sh.512100"}),
                pending=[{k: row[k] for k in ("decision_date", "code", "side")} for row in pending])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=PROJECT, help="Stock root or restored archive")
    args = parser.parse_args(argv)
    try:
        result = annual_review(args.root.resolve())
        expected = json.loads((PROJECT / "reports/annual-openings.json").read_bytes())
        require(result == expected, "Annual opening review changed")
    except (OSError, ValueError, TypeError, ArithmeticError, KeyError, IndexError, ImportError, zlib.error) as exc:
        print(f"Annual opening audit failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
