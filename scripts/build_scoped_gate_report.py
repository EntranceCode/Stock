"""Aggregate the official ETF verification reports onto one series' scope.

The listing and index verification reports cover the whole 157-ETF evidence
product. A series uses only a subset, so this script reports exactly how many
of that subset the exchange evidence can open (listing date matched) and how
many tracking indices it can replace, while naming the symbols that stay
fail-closed. It is an audit view only: it neither opens a gate nor edits any
verification report or bundle. The builder is still handed the full reports
explicitly and applies them itself.
"""
from __future__ import annotations

import argparse
import collections
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
ETF_PREFIXES = ("51", "52", "56", "58", "15", "16")


def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def is_etf(symbol: str) -> bool:
    return str(symbol)[:2] in ETF_PREFIXES


def scope_report(scope_symbols, listing_report, index_report):
    listing = {c["symbol"]: c for c in listing_report.get("comparisons", [])}
    index = {c["symbol"]: c for c in index_report.get("comparisons", [])}
    etfs = sorted(s for s in scope_symbols if is_etf(s))
    listing_counts, index_counts = collections.Counter(), collections.Counter()
    openable, unopenable = [], []
    replaced = []
    for symbol in etfs:
        lrow = listing.get(symbol)
        irow = index.get(symbol)
        listing_counts[lrow.get("outcome", "absent") if lrow else "absent"] += 1
        index_counts[irow.get("outcome", "absent") if irow else "absent"] += 1
        (openable if lrow and lrow.get("verified") is True else unopenable).append(symbol)
        if irow and irow.get("replace_with_official") is True:
            replaced.append(symbol)
    return {
        "scope_symbols": len(scope_symbols),
        "etf_symbols": len(etfs),
        "stock_symbols": len(scope_symbols) - len(etfs),
        "listing_outcome_counts": dict(sorted(listing_counts.items())),
        "index_outcome_counts": dict(sorted(index_counts.items())),
        "openable_etf_count": len(openable),
        "openable_etf_symbols": openable,
        "fail_closed_etf_symbols": [
            {"symbol": s, "listing_outcome": listing.get(s, {}).get("outcome", "absent")}
            for s in unopenable],
        "official_index_replacements_available": len(replaced),
        "stock_gate_note": "stocks have no official listing/index cross-check and stay fail-closed",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--series", type=Path, required=True, help="快照序列目录")
    parser.add_argument("--listing-verification", type=Path, required=True)
    parser.add_argument("--index-verification", type=Path, required=True)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/scoped-gate-report")
    args = parser.parse_args()

    index = _read_json(args.series / "series.json")
    scope_symbols = index["symbols"]["included"]
    scope = scope_report(scope_symbols,
                         _read_json(args.listing_verification),
                         _read_json(args.index_verification))
    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True)
    report = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "series_id": index["series_id"],
        "series_index": str(args.series / "series.json"),
        "series_index_sha256": sha(args.series / "series.json"),
        "listing_verification": str(args.listing_verification),
        "listing_verification_sha256": sha(args.listing_verification),
        "index_verification": str(args.index_verification),
        "index_verification_sha256": sha(args.index_verification),
        "readiness_gaps": [
            "scope_view_only_does_not_open_any_gate",
            "stock_metadata_and_financial_gates_unchanged",
        ],
        "gate_action": "unchanged",
        "backtest_ready": False,
        **scope,
    }
    (output / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "series_id": index["series_id"],
                      "etf": scope["etf_symbols"],
                      "openable": scope["openable_etf_count"],
                      "replacements": scope["official_index_replacements_available"]},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
