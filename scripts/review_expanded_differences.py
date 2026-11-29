"""Re-review expanded-batch differences: does the page print the stored value?

Every mismatch/differs period from the vintage checks is reopened and the
label-row page is scanned for the snapshot figure anywhere on the page. A hit
is recorded as `same_page_prints_stored_value` - candidate evidence for an
annualized/non-annualized, basic/diluted, or column-attribution mismatch, in
the same evidence-only spirit as the restatement checks; it never reconciles
the values or changes the outcome. No hit leaves the difference unexplained.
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

NUMBER = re.compile(r"-?\d[\d,]*(?:\.\d+)?")
STORED_KEYS = ("eps_stored", "roe_stored", "deducted_profit_stored")
OUTCOME_KEYS = ("outcome",)
DIFF_OUTCOMES = {"mismatch", "differs_review_required"}
FIELD_TOLERANCE = {"eps_stored": 0.005, "roe_stored": 0.005,
                   "deducted_profit_stored": 0.5}


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def page_numbers(page_text):
    values = []
    for match in NUMBER.finditer(page_text):
        try:
            values.append(float(match.group(0).replace(",", "")))
        except ValueError:
            continue
    return values


def classify_page_evidence(numbers, stored, tolerance):
    """Evidence-only: does the snapshot figure appear anywhere on the page?"""
    if stored is None:
        return "no_stored_value", False
    hit = any(abs(v - stored) <= tolerance for v in numbers)
    return ("same_page_prints_stored_value" if hit
            else "stored_value_not_printed_on_page"), hit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--reports", type=Path, nargs="+", required=True)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/expanded-difference-reviews")
    args = parser.parse_args()

    acquired = json.loads(args.manifest.read_text(encoding="utf-8"))
    if acquired.get("source_kind") != "official_announcement_documents":
        raise ValueError("Expected an official announcement manifest")
    chosen = vv.choose_comparison_document(acquired["files"])
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf

    reviews, counts = [], {}
    for report_path in args.reports:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        figure = report.get("figure", "unknown")
        for row in report.get("comparisons", []):
            if row.get("outcome") not in DIFF_OUTCOMES:
                continue
            stored = next((row[k] for k in STORED_KEYS if k in row), None)
            key = next((k for k in STORED_KEYS if k in row), None)
            if key is None or stored is None:
                continue
            entry = chosen.get((row["symbol"], row["report_period"]))
            if entry is None:
                continue
            page = row.get("pdf_page_1based") or 1
            with pymupdf.open(Path(entry["path"])) as document:
                if page > len(document):
                    raise ValueError("Stored page number outside the document")
                text = document[page - 1].get_text("text", sort=True)
            outcome, hit = classify_page_evidence(
                page_numbers(text), stored, FIELD_TOLERANCE[key])
            counts[outcome] = counts.get(outcome, 0) + 1
            reviews.append({
                "figure": figure, "source_report": str(report_path),
                "symbol": row["symbol"], "report_period": row["report_period"],
                "stored": stored, "stored_field": key,
                "page_1based": page, "page_evidence": outcome,
                "prior_outcome": row.get("outcome"),
                "prior_values_on_label_row": (
                    row.get("eps_values_on_label_row")
                    or row.get("roe_values_on_label_row")
                    or row.get("deducted_profit_values_on_label_row")),
            })

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True)
    summary = {
        "run_id": run, "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_manifest": str(args.manifest.resolve()),
        "source_manifest_sha256": sha(args.manifest.resolve()),
        "outcome_counts": counts,
        "resolution": ("evidence_recorded_only; candidates for annualized/basic-vs-"
                       "diluted/column-attribution mismatches stay unreconciled; "
                       "maintain_differs_review_required"),
        "gate_action": "unchanged", "backtest_ready": False, "financial_values_verified": 0,
        "snapshot_changed": False,
        "reviews": reviews,
    }
    (output / "review.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "reviews": len(reviews),
                      "outcome_counts": counts}, ensure_ascii=False))


if __name__ == "__main__":
    main()
