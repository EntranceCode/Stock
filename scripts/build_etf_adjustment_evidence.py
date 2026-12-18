"""Build ETF adjustment factors and reconcile each session with reported preclose."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import json
import math
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.build_adjusted_prices import build_factors, sha
from scripts.register_evidence_dataset import inside, register_dataset

DATASET = "etf_adjustment_residuals"
HALF_TICK = 0.0005


def reconcile(bars, events, splits):
    """Check factor changes independently using next-session preclose, even on non-event days."""
    dates = [r["trade_date"] for r in bars]
    if not dates or sorted(set(dates)) != dates:
        raise ValueError("ETF sessions must be unique and increasing")
    closes = [float(r["close"]) for r in bars]
    if not all(math.isfinite(x) and x > 0 for x in closes):
        raise ValueError("Invalid ETF close")
    positions = {day: i for i, day in enumerate(dates)}
    plans = {}
    for event in events:
        day = event["ex_date"]
        ratio = event["shares_multiplier"]
        cash = event["cash_per_old_unit_gross"]
        if event["event_type"] == "split":
            effective = event["source_event_date"]
            proof = splits.get((event["symbol"], effective))
            if not proof or proof["effective_phase"] != "end_of_day":
                raise ValueError("Missing issuer split details")
            day = date.fromisoformat(proof["first_adjusted_session"])
            ratio = proof["shares_multiplier"]
            if (not positions.get(day) or dates[positions[day] - 1] != effective
                    or date.fromisoformat(proof["announcement_date"]) > effective):
                raise ValueError("Split must be supported by adjacent ETF trading sessions")
        elif event["event_type"] != "distribution" or event.get("effective_date_unknown"):
            raise ValueError("Unresolved ETF action")
        if not positions.get(day) or day in plans:
            raise ValueError("ETF action has no exact session with a preceding bar, or is duplicated")
        plans[day] = (day, cash, ratio)
    factors, applied, skipped = build_factors(dates, closes, plans.values())
    if skipped or len(applied) != len(plans):
        raise ValueError("Unusable ETF adjustment inputs")
    residuals, checks = [], []
    for i, row in enumerate(bars[1:], 1):
        reference = closes[i - 1] * factors[i - 1] / factors[i]
        reported = float(row["preclose"])
        if not math.isfinite(reported) or reported <= 0:
            raise ValueError("ETF preclose is missing or invalid")
        check = {"symbol": row["symbol"], "trade_date": dates[i].isoformat(),
                 "previous_close": closes[i - 1], "implied_preclose": reference,
                 "reported_preclose": reported, "has_event": dates[i] in plans}
        if abs(reference - reported) > HALF_TICK + 1e-9:
            residuals.append(check)
        if check["has_event"]:
            checks.append(check)
    return factors, checks, residuals


def build(root: Path):
    import pyarrow as pa
    import pyarrow.parquet as pq

    registry = json.loads((root / "config/datasets.json").read_bytes())["datasets"]
    sources = {name: inside(registry[name]["manifest"], root) for name in ("action_samples", "etf_daily")}
    sources["split_evidence"] = root / "config/etf-split-evidence.json"
    hashes = {name: sha(path) for name, path in sources.items()}
    splits = {}
    for proof in json.loads(sources["split_evidence"].read_bytes())["splits"]:
        key = (proof["symbol"], date.fromisoformat(proof["effective_date"]))
        if key in splits or sha(inside(proof["path"], root)) != proof["sha256"]:
            raise ValueError("Duplicate split or changed issuer evidence")
        splits[key] = proof

    def read_rows(dataset, item):
        path = inside(sources[dataset].parent / item["path"], root)
        if sha(path) != item["sha256"]:
            raise ValueError("Input hash mismatch")
        rows = pq.read_table(path).to_pylist()
        if len(rows) != item["rows"]:
            raise ValueError("Input row count mismatch")
        return rows

    actions = json.loads(sources["action_samples"].read_bytes())
    action_file, = actions["files"]
    events = [r for r in read_rows("action_samples", action_file) if r["asset_type"] == "etf"]
    daily = json.loads(sources["etf_daily"].read_bytes())
    if daily.get("cross_verification_problems") or not daily["files"]:
        raise ValueError("Unverified ETF daily data")
    output = root / "data/external" / DATASET / (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    output.mkdir(parents=True)
    files, checks, residuals, symbols = [], [], [], set()
    for item in daily["files"]:
        symbol = item["symbol"]
        bare = symbol.removeprefix("sh").removeprefix("sz")
        rows = read_rows("etf_daily", item)
        if symbol in symbols or any(row["symbol"] != bare for row in rows):
            raise ValueError("Duplicate or mismatched ETF")
        symbols.add(symbol)
        factors, audited, mismatches = reconcile(rows, [e for e in events if e["symbol"] == bare], splits)
        checks.extend(audited)
        residuals.extend(mismatches)
        path = output / f"{symbol}_adjusted.parquet"
        table = pa.table({"symbol": [symbol] * len(rows), "trade_date": [r["trade_date"] for r in rows],
                          "adjustment_factor": factors, "close_raw": [r["close"] for r in rows],
                          "close_adjusted": [r["close"] * f for r, f in zip(rows, factors)]})
        pq.write_table(table, path, compression="zstd")
        files.append(dict(symbol=symbol, path=path.name, sha256=sha(path), rows=len(rows)))
    for name, items in (("events.jsonl", checks), ("residual_jumps.jsonl", residuals)):
        path = output / name
        path.write_text("".join(json.dumps(r, allow_nan=False) + "\n" for r in items), encoding="utf-8")
        files.append(dict(path=name, sha256=sha(path), rows=len(items)))
    if not checks or any(sha(path) != hashes[name] for name, path in sources.items()):
        raise ValueError("No ETF events verified or registered inputs changed")
    manifest = dict(run_id=output.name, audited_datasets=["etf_daily"], backtest_ready=False,
                    source_hashes=hashes, files=files, rows=sum(e["rows"] for e in daily["files"]),
                    ex_dates_checked=len(checks), residual_jump_evidence="residual_jumps.jsonl",
                    preclose_conflicts=len(residuals), half_tick_tolerance=HALF_TICK,
                    session_pairs_checked=sum(e["rows"] - 1 for e in daily["files"]),
                    readiness_gaps=["provider_preclose_only", "cash_payment_and_tax_unverified"])
    path = output / "manifest.json"
    path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest, path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--register", action="store_true")
    args = parser.parse_args()
    manifest, path = build(ROOT)
    print(path, manifest["ex_dates_checked"], manifest["session_pairs_checked"], manifest["preclose_conflicts"])
    if args.register:
        register_dataset(ROOT, DATASET, path, "ETF factors checked against provider preclose and issuer split evidence.",
                         replace=True)
    return 2 if manifest["preclose_conflicts"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
