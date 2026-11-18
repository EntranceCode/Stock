"""Check whether the vintage match tolerance is actually carrying any result.

A 0.005 tolerance is only safe if no classification depends on it. This reads a
vintage comparison and reports, for every match, the smallest absolute gap
between the stored figure and any printed figure. exact_count == match_count
means the tolerance is unused and rounding cannot be hiding a restatement.
Evidence-layer only: the comparison file is read, never modified.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]


def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def classify_gaps(matches, tolerance):
    """Bucket each match by its closest printed-vs-stored gap."""
    exact = within = outside = 0
    details = []
    for row in matches:
        stored = row.get("eps_stored")
        printed = row.get("eps_values_on_label_row") or []
        smallest = min((abs(v - stored) for v in printed), default=None)
        if smallest == 0:
            bucket = "exact"
            exact += 1
        elif smallest is not None and smallest <= tolerance:
            bucket = "nonzero_within_tolerance"
            within += 1
        else:
            bucket = "outside_tolerance"
            outside += 1
        details.append({"symbol": row.get("symbol"), "report_period": row.get("report_period"),
                        "stored": stored, "closest_gap": smallest, "bucket": bucket})
    return {"exact": exact, "nonzero_within_tolerance": within,
            "outside_tolerance": outside}, details


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--comparison", type=Path, required=True)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/financial-tolerance-review")
    args = parser.parse_args()

    data = _read_json(args.comparison)
    matches = [r for r in data.get("comparisons", []) if r.get("outcome") == "match"]
    tolerance = float(data.get("tolerance", 0.005))
    counts, details = classify_gaps(matches, tolerance)
    tolerance_unused = counts["nonzero_within_tolerance"] == 0

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True)
    report = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "comparison": str(args.comparison.resolve()),
        "comparison_sha256": sha(args.comparison.resolve()),
        "tolerance": tolerance,
        "match_count": len(matches),
        "gap_counts": counts,
        "tolerance_unused": tolerance_unused,
        "conclusion": ("every match is digit-for-digit exact; the tolerance carried no "
                       "classification in this sample" if tolerance_unused else
                       "at least one match relied on the tolerance; rounding review still open"),
        "readiness_gaps": [
            "sample_limited_to_the_acquired_periods",
            "non_headline_figures_not_reviewed",
        ],
        "gate_action": "unchanged",
        "backtest_ready": False,
        "details": details,
    }
    (output / "review.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "match_count": len(matches),
                      "gap_counts": counts, "tolerance_unused": tolerance_unused},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
