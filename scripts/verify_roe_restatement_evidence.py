"""Record candidate restatement evidence for weighted-ROE differences.

The EPS/ROE verifiers log a stored value that differs from every printed cell
as ``differs_review_required`` and stop there. For 600265/2018-06-30 the
difference has persisted through three source-checks without explanation,
while the deducted-ROE cross-check surfaced a decisive hint: the issuer's
next-year same-period report prints a prior-year column carrying exactly the
snapshot values. A restated prior-year column would do that, so this script
checks every weighted-ROE difference against the next-year same-period report
and records whether its printed row contains the stored figure. The
classification names candidate evidence only - it never claims a restatement
happened, and the difference itself stays unreconciled. Evidence layer only -
no snapshot change, no gate change.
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

SNAPSHOT_FIELD = rv.SNAPSHOT_FIELD
TOLERANCE = rv.TOLERANCE


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def next_year_same_period(period: str) -> str:
    """2018-06-30 -> 2019-06-30; the prior-year column of the next report."""
    return f"{int(period[:4]) + 1}{period[4:]}"


def classify_prior_year_evidence(plain_values, stored_value, next_period):
    """Pure classification of the next-year report's printed ROE row.

    ``prior_year_column_prints_stored_value`` records candidate evidence that
    the snapshot figure equals what the issuer later showed for the same
    prior period - it does not assert why the two reports disagree.
    """
    evidence = {"next_period_report": next_period,
                "prior_year_roe_row": plain_values,
                "stored_value_found": False}
    if next_period is None:
        return "no_next_year_same_period_report", evidence
    printed = [v for v in (plain_values or []) if v is not None]
    evidence["stored_value_found"] = (stored_value is not None
                                      and any(abs(v - stored_value) <= TOLERANCE
                                              for v in printed))
    return ("prior_year_column_prints_stored_value"
            if evidence["stored_value_found"]
            else "prior_year_column_does_not_print_stored_value"), evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/roe-restatement-evidence")
    args = parser.parse_args()

    acquired = json.loads(args.manifest.read_text(encoding="utf-8"))
    if acquired.get("source_kind") != "official_announcement_documents":
        raise ValueError("Expected an official announcement manifest")
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf
    import pyarrow.parquet as pq

    registry = json.loads((PROJECT / "config/datasets.json").read_text(encoding="utf-8"))
    fin = json.loads((PROJECT / registry["datasets"]["financials"]["manifest"]).read_text(encoding="utf-8"))
    stored = {}
    for entry in fin["files"]:
        for row in pq.read_table(entry["path"], columns=["REPORT_DATE", SNAPSHOT_FIELD]).to_pylist():
            if row["REPORT_DATE"] is not None:
                stored[(entry["symbol"], str(row["REPORT_DATE"])[:10])] = row[SNAPSHOT_FIELD]

    chosen = vv.choose_comparison_document(acquired["files"])

    # Re-derive the weighted-ROE differences with the shared extractor, so the
    # evidence rests on the same classification the verifier published.
    results, counts = [], {}
    differences = []
    for (symbol, period), entry in sorted(chosen.items()):
        pdf = Path(entry["path"])
        if sha(pdf) != entry["sha256"]:
            raise ValueError("Original document changed after acquisition")
        with pymupdf.open(pdf) as document:
            published, page = rv.extract_roe(document)
        value_stored = stored.get((symbol, period))
        outcome = rv.compare_rows(published, value_stored)
        counts[outcome] = counts.get(outcome, 0) + 1
        if outcome == "differs_review_required":
            differences.append((symbol, period, value_stored))
        results.append({"symbol": symbol, "report_period": period,
                        "outcome": outcome, "roe_values_on_label_row": published,
                        "roe_stored": value_stored})

    evidence_records = {}
    for symbol, period, value_stored in differences:
        target = next_year_same_period(period)
        plain, later_period_used = None, None
        if (symbol, target) in chosen:
            with pymupdf.open(Path(chosen[(symbol, target)]["path"])) as document:
                plain, _ = rv.extract_roe(document)
            later_period_used = target
        classification, evidence = classify_prior_year_evidence(
            plain, value_stored, later_period_used)
        evidence_records[f"{symbol}|{period}"] = {
            "stored_value": value_stored, "classification": classification, **evidence}

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True)
    report = {
        "run_id": run, "generated_at": datetime.now(timezone.utc).isoformat(),
        "figure": "weighted-average ROE differences (snapshot ROEJQ) vs "
                  "next-year same-period prior-year column",
        "tolerance": TOLERANCE,
        "source_manifest": str(args.manifest.resolve()), "source_manifest_sha256": sha(args.manifest.resolve()),
        "financials_manifest": registry["datasets"]["financials"]["manifest"],
        "selection_rule": vv.SELECTION_RULE,
        "outcome_counts": counts,
        "restatement_evidence": evidence_records,
        "readiness_gaps": [
            "evidence_shows_the_snapshot_figure_was_printed_later_not_why_reports_disagree",
            "accounting_nature_of_any_restatement_not_verified_from_special_announcements",
            "periods_without_a_next_year_same_period_report_in_corpus_stay_unexplained",
            "difference_classification_differs_review_required_unchanged",
        ],
        "gate_action": "unchanged", "backtest_ready": False, "financial_values_verified": 0,
        "comparisons": results,
    }
    (output / "comparison.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "comparisons": len(results),
                      "outcome_counts": counts, "restatement_evidence": evidence_records},
                     ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
