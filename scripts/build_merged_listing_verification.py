"""Merge primary and alternative-source listing verifications for the builder.

The snapshot-series builder accepts one verification report. This produces an
explicitly-composed report: primary BaoStock matches (4861) plus the 16 B-share
matches from the labelled Eastmoney f189 alternative source. Provenance and
sha256 of both inputs are preserved. Conflicts and the 12 still-unverified
B shares stay out; no gate or date is changed.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    primary_path = PROJECT / (
        "reports/stock-listing-verification/full/20261117T103904Z_cb6ddb62"
        "/verification.json")
    alt_path = PROJECT / (
        "reports/stock-listing-verification/alt-source/20261202T044807Z_e531e4cb"
        "/verification.json")
    primary = json.loads(primary_path.read_text(encoding="utf-8"))
    alternative = json.loads(alt_path.read_text(encoding="utf-8"))

    rows = []
    for row in primary["comparisons"]:
        if row.get("verified") is True:
            entry = dict(row)
            entry["verification_source"] = "primary_baostock"
            rows.append(entry)
    additional = 0
    for row in alternative["checks"]:
        if row.get("verified") is True:
            rows.append({
                "symbol": row["symbol"],
                "registered_listing_date": row["official_listing_date"],
                "second_source_listing_date": row["alternative_second_source_date"],
                "second_source_provider": row["second_source_provider"],
                "outcome": "match", "verified": True,
                "verification_source": "alternative_eastmoney_f189",
                "evidence_sha256": row["evidence_sha256"],
            })
            additional += 1

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    directory = PROJECT / "reports/stock-listing-verification/merged" / run
    directory.mkdir(parents=True)
    payload = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "kind": "merged_listing_verification",
        "purpose": "one builder-compatible report from two labelled sources",
        "primary": {"path": str(primary_path), "sha256": sha(primary_path)},
        "alternative": {"path": str(alt_path), "sha256": sha(alt_path)},
        "primary_match_count": len(rows) - additional,
        "alternative_match_count": additional,
        "caution": ("two distinct second-source providers are recorded per-row; "
                    "12 B shares and 6 conflicts remain unverified; no gate change"),
        "gate_action": "unchanged", "backtest_ready": False,
        "comparisons": rows,
    }
    path = directory / "verification.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    print(json.dumps({"output": str(path), "comparisons": len(rows),
                      "additional": additional}, ensure_ascii=False))


if __name__ == "__main__":
    main()
