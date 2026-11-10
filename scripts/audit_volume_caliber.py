"""Audit the volume caliber of the registered stock_daily bars (decision D3).

For every registered bar, ``turnover / volume`` is an implied average price.
If volume is in shares that price must fall inside the day's low/high band;
if volume is in lots (100 shares) the implied price is 100x too large. This is
a falsifiable, reproducible test of the unit, not a declaration of it.

The audit only reads registered evidence. It never writes into the data tree,
never infers a missing value, and never silently drops an outlier: every
disagreement is enumerated with its own row values so it can be checked.

Usage:
    python -B scripts/audit_volume_caliber.py
    python -B scripts/audit_volume_caliber.py --limit 60
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.append(str(PROJECT / ".deps/parquet"))
sys.path.insert(0, str(PROJECT))
import pyarrow.parquet as pq

from hybrid_quant.readiness import STOCK_DATASET

REGISTRY = PROJECT / "config/datasets.json"
OUTPUT = PROJECT / "reports/volume-caliber-audit.json"
COLUMNS = ("trade_date", "symbol", "low", "high",
           "volume_shares_reported", "turnover_cny_reported")
TOLERANCE = 0.02
SHARES_PER_LOT = 100
MAX_EXAMPLES = 50
PROGRESS_EVERY = 500


def registered_manifest() -> Path:
    datasets = json.loads(REGISTRY.read_text(encoding="utf-8"))["datasets"]
    relative = datasets[STOCK_DATASET]["manifest"]
    path = (PROJECT / relative).resolve()
    if not path.is_relative_to(PROJECT):
        raise ValueError("Registered manifest escapes the project")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=0,
                        help="audit only the first N registered files (0 = full universe)")
    parser.add_argument("--tolerance", type=float, default=TOLERANCE,
                        help="relative band around low/high for quote rounding (default 0.02)")
    args = parser.parse_args(argv)
    if not 0 <= args.tolerance < 0.5:
        parser.error("tolerance must be in [0, 0.5)")
    if args.limit < 0:
        parser.error("limit must be nonnegative")

    path = registered_manifest()
    manifest = json.loads(path.read_text(encoding="utf-8"))
    files = [item for item in manifest.get("files", []) if item.get("path")]
    total_files = len(files)
    if args.limit:
        files = files[:args.limit]

    rows = valid = skipped = shares_matched = lots_matched = 0
    examples: list[dict] = []
    for index, item in enumerate(files, start=1):
        bar_path = Path(item["path"])
        for row in pq.read_table(bar_path, columns=list(COLUMNS)).to_pylist():
            rows += 1
            volume = row.get("volume_shares_reported")
            turnover = row.get("turnover_cny_reported")
            low, high = row.get("low"), row.get("high")
            if (not volume or not turnover or volume <= 0 or turnover <= 0
                    or low is None or high is None):
                skipped += 1
                continue
            valid += 1
            lo, hi = min(low, high), max(low, high)
            implied = turnover / volume
            low_bound, high_bound = lo * (1 - args.tolerance), hi * (1 + args.tolerance)
            hit = low_bound <= implied <= high_bound
            shares_matched += hit
            lots_matched += (low_bound <= implied / SHARES_PER_LOT <= high_bound)
            if not hit and len(examples) < MAX_EXAMPLES:
                examples.append({
                    "trade_date": str(row.get("trade_date")),
                    "symbol": row.get("symbol"),
                    "implied_price": round(implied, 4),
                    "low": low, "high": high,
                    "volume": volume, "turnover": turnover,
                })
        if index % PROGRESS_EVERY == 0 or index == len(files):
            print(f"audited {index}/{len(files)} files", flush=True)

    share_rate = shares_matched / valid if valid else None
    lot_rate = lots_matched / valid if valid else None
    if share_rate is not None and share_rate >= 0.99 and lot_rate is not None and lot_rate <= 0.01:
        conclusion = ("volume_shares_reported is in SHARES; the lot interpretation is "
                      "falsified by the implied average price")
    else:
        conclusion = "inconclusive: neither interpretation dominates; do not fix a caliber"
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "decision": "D3",
        "question": "is volume_shares_reported denominated in shares or in lots of 100 shares?",
        "dataset": STOCK_DATASET,
        "manifest": str(path),
        "files_in_manifest": total_files,
        "files_audited": len(files),
        "rows": rows,
        "valid_rows": valid,
        "skipped_rows": skipped,
        "tolerance": args.tolerance,
        "shares_matched": shares_matched,
        "shares_match_rate": round(share_rate, 8) if share_rate is not None else None,
        "lots_matched": lots_matched,
        "lots_match_rate": round(lot_rate, 8) if lot_rate is not None else None,
        "mismatch_count": valid - shares_matched,
        "mismatch_examples": examples,
        "conclusion": conclusion,
        "caveats": [
            "Only the registered stock_daily product (primary provider) is audited.",
            "The local-source volume_shares_estimate (tick_volume * 100) and the ETF side "
            "are out of scope and must never be promoted to a verified volume.",
            "The tolerance exists for quote rounding and floating point noise, not for hiding disagreements.",
            "Mismatches are enumerated, not removed; each needs its own evidence review.",
        ],
    }
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: report[key] for key in
                      ("files_audited", "rows", "valid_rows", "skipped_rows",
                       "shares_matched", "shares_match_rate", "lots_matched",
                       "lots_match_rate", "mismatch_count", "conclusion")},
                     ensure_ascii=False, indent=2))
    print(f"report: {OUTPUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
