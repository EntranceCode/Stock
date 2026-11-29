"""Hypothesis check: do snapshot figures live in the next year's prior-year column?

For every difference period found by the vintage checks, this reopens the
next-year same-period report (e.g. 2018-06-30 -> 2019-06-30) and runs the same
field extractor. A hit is recorded as
`next_year_same_period_prints_stored_value` - evidence supporting the
candidate hypothesis that the snapshot side systematically carries restated /
adjusted figures rather than the original report's values. It is evidence
only: no outcome flips, no reconciliation, no snapshot change.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
sys.path.append(str(PROJECT / ".deps/parquet"))
sys.path.append(str(PROJECT / "scripts"))

import verify_financial_vintages as vv
import verify_roe_vintages as rv
import verify_roe_deducted_vintages as rd
import verify_deducted_profit_vintages as dp

TOLERANCES = {"eps": 0.005, "roe": 0.005, "deducted_profit": 0.5}
EXTRACTORS = {"eps": vv.extract_published_values, "roe": rv.extract_roe,
              "deducted_profit": dp.extract_deducted_profit}
STORED_KEYS = {"eps": "eps_stored", "roe": "roe_stored",
               "deducted_profit": "deducted_profit_stored"}
DIFF_OUTCOMES = {"mismatch", "differs_review_required"}
NEXT_YEAR_SAME_PERIOD = re.compile(r"^(\d{4})(-.+)$")


def figure_tag(figure: str):
    text = figure.lower()
    if "deducted" in text or "非经常" in figure:
        return "deducted_profit"
    if "roe" in text or "收益率" in figure:
        return "roe"
    if "earnings per share" in text or "每股收益" in figure:
        return "eps"
    return None


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def next_year_same_period(period: str):
    match = NEXT_YEAR_SAME_PERIOD.match(period)
    if not match:
        return None
    return f"{int(match.group(1)) + 1}{match.group(2)}"


def classify_hypothesis(next_year_values, stored, tolerance):
    """Evidence-only classification for the restated-vintage hypothesis."""
    if stored is None:
        return "no_stored_value"
    if next_year_values is None:
        return "no_next_year_same_period_report"
    if any(abs(v - stored) <= tolerance for v in next_year_values):
        return "next_year_same_period_prints_stored_value"
    return "next_year_same_period_does_not_print_stored_value"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifests", type=Path, nargs="+", required=True)
    parser.add_argument("--reports", type=Path, nargs="+", required=True,
                        help="figure-tagged comparison.json files (eps/roe/deducted_profit)")
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/snapshot-vintage-hypothesis")
    args = parser.parse_args()

    chosen = {}
    for manifest_path in args.manifests:
        acquired = json.loads(manifest_path.read_text(encoding="utf-8"))
        if acquired.get("source_kind") != "official_announcement_documents":
            raise ValueError("Expected an official announcement manifest")
        chosen.update(vv.choose_comparison_document(acquired["files"]))

    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf

    checks, counts = [], {}
    for report_path in args.reports:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        figure = figure_tag(report.get("figure", ""))
        if figure is None:
            raise ValueError(f"Unrecognized figure tag: {report.get('figure')!r}")
        extractor, tolerance = EXTRACTORS[figure], TOLERANCES[figure]
        for row in report.get("comparisons", []):
            if row.get("outcome") not in DIFF_OUTCOMES:
                continue
            symbol, period = row["symbol"], row["report_period"]
            stored = row.get(STORED_KEYS[figure])
            target = next_year_same_period(period)
            values, used = None, None
            if target and (symbol, target) in chosen:
                entry = chosen[(symbol, target)]
                with pymupdf.open(Path(entry["path"])) as document:
                    values, page = extractor(document)
                used = target
            outcome = classify_hypothesis(values, stored, tolerance)
            counts[outcome] = counts.get(outcome, 0) + 1
            checks.append({
                "figure": figure, "source_report": str(report_path),
                "symbol": symbol, "report_period": period, "stored": stored,
                "next_year_period": used,
                "next_year_values": values,
                "classification": outcome,
                "original_report_outcome": row.get("outcome"),
            })

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True)
    summary = {
        "run_id": run, "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_manifests": [str(p.resolve()) for p in args.manifests],
        "source_manifests_sha256": [sha(p.resolve()) for p in args.manifests],
        "hypothesis": ("snapshot side may systematically carry restated/adjusted "
                       "figures; a next-year prior-year-column hit supports this "
                       "candidate hypothesis but proves nothing on its own"),
        "outcome_counts": counts,
        "resolution": "evidence_recorded_only; maintain_differs_review_required",
        "gate_action": "unchanged", "backtest_ready": False,
        "financial_values_verified": 0, "snapshot_changed": False,
        "checks": checks,
    }
    (output / "check.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "checks": len(checks),
                      "outcome_counts": counts}, ensure_ascii=False))


if __name__ == "__main__":
    main()
