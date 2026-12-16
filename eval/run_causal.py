"""Run the repaired long-only ledger and archive evidence in a unique folder.

This is a causal price-factor research baseline. Historical universe/industry,
reference price bands, fees and original corporate actions remain unverified.
No statistical PASS or investment-readiness verdict is produced.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pandas as pd

from hybrid_quant import __version__, accounting, dividends, market_inputs, models, replay as engine
from hybrid_quant.dividends import CATALOG, load_actions
from hybrid_quant.market_inputs import LIMITATIONS, load_raw, metrics, save, sha
from hybrid_quant.replay import D, Fees, replay

from causal_research import features, select_targets, sessions_from_frame

PROJECT = Path(__file__).resolve().parents[1]


def run(root, output_root, *, start="2024-01-01", end="2024-12-31", factors=("size",), n_hold=10,
        capital=D(20000), min_xs=100, rebalance="annual", action_path=None, fees=None):
    root, output_root = root.resolve(), output_root.resolve()
    if not output_root.is_relative_to(root / "reports"):
        raise ValueError("Results must be archived under this project's reports directory")
    if pd.Timestamp(start) > pd.Timestamp(end) or pd.Timestamp(end).date() > datetime.now(timezone.utc).date():
        raise ValueError("Invalid or future research end date")
    raw, inventory, exact_repeats = load_raw(root, end)
    frame = features(raw)
    sessions, corrected_bands = sessions_from_frame(frame, start, end)
    if not sessions:
        raise ValueError("No observations in requested interval")
    first, last = min(sessions), max(sessions)
    action_bytes = action_path.read_bytes() if action_path else None
    actions = load_actions(action_bytes, root, sessions)
    output = output_root / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    output.mkdir(parents=True, exist_ok=False)
    config = {"core_version": __version__, "requested_window": [start, end], "observed_window": [first, last], "factors": list(factors),
              "n_hold": n_hold, "capital": str(capital), "min_xs": min_xs, "rebalance": rebalance, "seed": 7,
              "fees": asdict(fees or Fees()), "industry_policy": "excluded_unverified_current_snapshot",
              "action_file": "dividends.json" if action_path else None,
              "action_file_sha256": hashlib.sha256(action_bytes).hexdigest() if action_path else None}
    if action_path:
        (output / "dividends.json").write_bytes(action_bytes)
    save(output / "config.json", config)
    invalid = frame.loc[~frame["valid_observation"], ["code", "date"]].copy()
    invalid["date"] = invalid["date"].dt.strftime("%Y-%m-%d")
    save(output / "inputs.json", {"files": inventory, "exact_repeats_coalesced": exact_repeats,
                                  "excluded_from_warmup_and_selection": invalid.to_dict("records")})
    summary = {"source_kind": "real_data_engineering_research", "backtest_ready": False, "investment_verdict": "not_evaluated",
               "limitations": LIMITATIONS, "requested_window": [start, end], "observed_window": [first, last],
               "archived_band_rows_changed": corrected_bands, "factors": {}}
    for factor in factors:
        # Warm-up contributes features only, never an imaginary pre-window book.
        targets, selections = select_targets(frame.loc[(frame["date"] >= first) & (frame["date"] <= last)], factor=factor,
            n_hold=n_hold, min_xs=min_xs, rebalance=rebalance)
        ledger = replay(sessions, targets, capital=capital, fees=fees, actions=actions)
        for name, value in (("selections", selections), ("decisions", ledger.decisions), ("orders", ledger.orders),
                            ("fills", ledger.fills), ("events", ledger.events), ("equity", ledger.equity), ("pending", ledger.pending)):
            save(output / f"{factor}_{name}.json", value)
        summary["factors"][factor] = {"decision_count": len(ledger.decisions), "orders": len(ledger.orders), "fills": len(ledger.fills),
                                      "event_count": len(ledger.events), "unresolved_issues": sorted(ledger.issues),
                                      "gross_dividends_paid": str(sum((D(e["amount"]) for e in ledger.events
                                                                       if e["reason"] == "dividend_paid"), D(0))),
                                      "metrics": metrics(ledger)}
    save(output / "summary.json", summary)
    code_files = [Path(__file__), Path(__file__).with_name("causal_research.py"),
                  Path(__file__).with_name("ic.py"), CATALOG, CATALOG.with_name("__init__.py")]
    code_files.extend(Path(module.__file__) for module in (engine, accounting, models, dividends, market_inputs))
    (output / "code").mkdir()
    code_inventory = []
    for path in code_files:
        prefix = "hybrid_quant" if path.parent == CATALOG.parent else "eval"
        snapshot = output / "code" / prefix / path.name
        snapshot.parent.mkdir(exist_ok=True)
        with snapshot.open("xb") as handle:
            handle.write(path.read_bytes())
        code_inventory.append({"path": str(path), "snapshot": str(snapshot.relative_to(output)), "sha256": sha(snapshot)})
    save(output / "manifest.json", {"generated_at": datetime.now(timezone.utc).isoformat(), "backtest_ready": False,
         "code": code_inventory,
         "outputs": [{"path": str(path.relative_to(output)), "sha256": sha(path)} for path in sorted(output.rglob("*")) if path.is_file()]})
    print(json.dumps({"report": str(output / "summary.json"), "observed_window": [first, last], "factors": summary["factors"]}, ensure_ascii=True))
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=PROJECT)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--start", default="2024-01-01")
    parser.add_argument("--end", default="2024-12-31")
    parser.add_argument("--factors", default="size")
    parser.add_argument("--n-hold", type=int, default=10)
    parser.add_argument("--capital", type=D, default=D(20000))
    parser.add_argument("--min-xs", type=int, default=100)
    parser.add_argument("--rebalance", choices=("annual", "monthly", "daily"), default="annual")
    parser.add_argument("--actions", type=Path, help="Reviewed dividend JSON. Fetch notice PDFs with eval/dividends.py first.")
    args = parser.parse_args(argv)
    run(args.root, args.out or args.root / "reports/causal", start=args.start, end=args.end,
        factors=tuple(args.factors.split(",")), n_hold=args.n_hold, capital=args.capital, min_xs=args.min_xs,
        rebalance=args.rebalance, action_path=args.actions)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
