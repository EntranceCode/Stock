"""Cross-check registered ETF listing dates against a captured second source.

Only exact ISO date equality counts as a match. Missing or disagreeing
captures stay in the report as evidence; this script never opens a security
master. A builder must be explicitly pointed at a verification report, and
only the symbols recorded here as verified may be treated as cross-checked.
"""
from __future__ import annotations

import argparse
import collections
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]


def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _latest(directory: Path) -> Path:
    runs = sorted(p for p in Path(directory).iterdir() if p.is_dir())
    if not runs:
        raise FileNotFoundError(f"no runs under {directory}")
    return runs[-1]


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def compare_listings(evidence_files, quote_files):
    quotes = {str(item["symbol"]): item for item in quote_files}
    rows, counts = [], collections.Counter()
    for entry in evidence_files:
        symbol = str(entry["symbol"])
        registered = str(entry.get("listed_on") or "") or None
        quote = quotes.get(symbol)
        observed = quote.get("listing_date") if quote else None
        if not registered:
            outcome = "missing_registered_date"
        elif not observed:
            outcome = "missing_or_unparsed_quote"
        elif registered == observed:
            outcome = "match"
        else:
            outcome = "mismatch"
        counts[outcome] += 1
        rows.append({"symbol": symbol, "registered_listed_on": registered,
                     "quote_listing_date": observed, "outcome": outcome,
                     "verified": outcome == "match",
                     "quote_sha256": quote.get("sha256") if quote else None})
    return rows, dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--etf-evidence", type=Path, default=None)
    parser.add_argument("--quotes", type=Path, default=None)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/etf-listing-verification")
    args = parser.parse_args()

    evidence_dir = args.etf_evidence or _latest(PROJECT / "data/external/etf_evidence")
    evidence_path = evidence_dir / "manifest.json"
    quotes_dir = args.quotes or _latest(PROJECT / "data/external/etf_listing_quotes")
    quotes_path = quotes_dir / "manifest.json"
    evidence, quotes = _read_json(evidence_path), _read_json(quotes_path)
    rows, counts = compare_listings(evidence.get("files", []), quotes.get("files", []))

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True)
    report = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "etf_evidence_manifest": str(evidence_path),
        "etf_evidence_sha256": sha(evidence_path),
        "listing_quotes_manifest": str(quotes_path),
        "listing_quotes_sha256": sha(quotes_path),
        "quote_capture_errors": len(quotes.get("errors", [])),
        "symbols": len(rows),
        "outcome_counts": counts,
        "readiness_gaps": [
            "quote_provider_is_not_an_official_exchange_fund_list",
            "no_security_master_is_opened_by_this_comparison",
        ],
        "gate_action": "unchanged",
        "backtest_ready": False,
        "comparisons": rows,
    }
    (output / "verification.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "outcome_counts": counts},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
