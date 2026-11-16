"""Cross-check registered ETF listing dates against the official SSE fund list.

A listing date is treated as cross-checked only when the exchange-published
date exactly equals the registered one. Missing or disagreeing entries stay
in the report unverified. This script does not change any security master:
a builder must be explicitly pointed at this report, and only symbols
recorded here as verified may be opened.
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


def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _latest(directory: Path) -> Path:
    runs = sorted(p for p in Path(directory).iterdir() if p.is_dir())
    if not runs:
        raise FileNotFoundError(f"no runs under {directory}")
    return runs[-1]


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def compare(evidence_files, official_rows):
    by_code = {str(row["FUND_CODE"]): str(row.get("LISTING_DATE") or "")
               for row in official_rows}
    rows, counts = [], collections.Counter()
    for entry in evidence_files:
        symbol = str(entry["symbol"])
        registered = str(entry.get("listed_on") or "") or None
        published = by_code.get(symbol) or None
        if not published:
            outcome = "missing_official_entry"
        elif registered == published:
            outcome = "match"
        else:
            outcome = "mismatch"
        counts[outcome] += 1
        rows.append({"symbol": symbol, "registered_listed_on": registered,
                     "official_listing_date": published, "outcome": outcome,
                     "verified": outcome == "match"})
    return rows, dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--etf-evidence", type=Path, default=None)
    parser.add_argument("--sse-fund-list", type=Path, default=None)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/official-listing-verification")
    args = parser.parse_args()

    evidence_dir = args.etf_evidence or _latest(PROJECT / "data/external/etf_evidence")
    evidence_path = evidence_dir / "manifest.json"
    official_dir = args.sse_fund_list or _latest(PROJECT / "data/external/sse_fund_list")
    official_manifest = _read_json(official_dir / "manifest.json")
    payload = _read_json(official_manifest["raw_path"])
    official_rows = (payload.get("pageHelp") or {}).get("data") or payload.get("result") or []
    evidence = _read_json(evidence_path)

    rows, counts = compare(evidence.get("files", []), official_rows)
    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True)
    report = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "etf_evidence_manifest": str(evidence_path),
        "etf_evidence_sha256": sha(evidence_path),
        "official_fund_list_manifest": str(official_dir / "manifest.json"),
        "official_fund_list_sha256": sha(official_dir / "manifest.json"),
        "official_raw_sha256": official_manifest["raw_sha256"],
        "official_rows": len(official_rows),
        "symbols": len(rows),
        "outcome_counts": counts,
        "readiness_gaps": [
            "only_shareholder_rights_are_cross_checked_tracking_indices_remain_name_derived",
            "factor_versions_and_industry_lookthrough_are_unchanged",
        ],
        "gate_action": "unchanged_until_explicitly_supplied_to_a_builder",
        "backtest_ready": False,
        "comparisons": rows,
    }
    (output / "verification.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "outcome_counts": counts},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
