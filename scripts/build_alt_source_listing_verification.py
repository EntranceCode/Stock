"""Verify B-share listing dates with Eastmoney f189 as the second source.

BaoStock's ``query_stock_basic`` has no ipoDate for B shares, leaving 28 B-share
codes unverified in the primary cross-check. This script uses the already
captured Eastmoney ``f189`` response (same definition as BaoStock ipoDate,
independent upstream) as an explicitly-labelled alternative second source.

Only exact date agreement is accepted. The primary report is NOT modified;
the builder must be explicitly handed this report to open any identity gate.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
PROVIDER = "Eastmoney push2 f189 (alternative second source; same definition as BaoStock ipoDate)"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--third-source", type=Path, required=True)
    parser.add_argument("--primary", type=Path, required=True)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/stock-listing-verification/alt-source")
    args = parser.parse_args()

    third = json.loads(args.third_source.read_text(encoding="utf-8"))
    primary = json.loads(args.primary.read_text(encoding="utf-8"))
    official = {}
    for row in primary["comparisons"]:
        official[row["symbol"]] = (row.get("registered_listing_date")
                                   or row.get("official_listing_date"))

    checks = []
    for record in third["records"]:
        symbol = record["symbol"]
        em = record.get("eastmoney", {}).get("f189_iso")
        em_date = str(em)[:10] if em else None
        off = official.get(symbol)
        if not em_date:
            outcome = "missing_alternative_second_source"
        elif off and em_date == str(off)[:10]:
            outcome = "match"
        else:
            outcome = "mismatch"
        checks.append({
            "symbol": symbol,
            "official_listing_date": off,
            "alternative_second_source_date": em_date,
            "second_source_provider": PROVIDER,
            "outcome": outcome,
            "verified": outcome == "match",
            "evidence_sha256": record.get("eastmoney", {}).get("raw_sha256"),
        })

    counts = dict(Counter(c["outcome"] for c in checks))
    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    directory = args.out / run
    directory.mkdir(parents=True)
    payload = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "kind": "alternative_second_source_listing_verification",
        "purpose": ("verify B-share listing dates excluded from the primary "
                    "BaoStock cross-check; explicit alternative provider"),
        "primary_report": str(args.primary), "primary_sha256": sha(args.primary),
        "third_source_manifest": str(args.third_source),
        "third_source_sha256": sha(args.third_source),
        "caution": ("Eastmoney and BaoStock share the same listing-date "
                    "definition; this is an alternative independent provider, "
                    "NOT an official exchange record and NOT a change to the "
                    "primary report or any gate"),
        "gate_action": "unchanged", "backtest_ready": False,
        "outcome_counts": counts, "checks": checks,
    }
    path = directory / "verification.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    print(json.dumps({"output": str(path), "counts": counts}, ensure_ascii=False))


if __name__ == "__main__":
    main()
