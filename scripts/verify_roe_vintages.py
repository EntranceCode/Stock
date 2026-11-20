"""Compare snapshot ROE (diluted, weighted-average) with published reports.

A second, unit-unambiguous figure alongside basic EPS. The report prints ROE as
a percentage (e.g. -24.7) and the snapshot stores the same scale, so no unit
inference is needed. This reuses the EPS verifier's span extraction but is a
separate script: the EPS comparison stays untouched and each field is
classified independently. A stored value that differs from every printed cell
is recorded as a difference for review, never silently reconciled. Evidence
layer only - no snapshot change, no gate change.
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

ROE_LABEL = re.compile(r"加权平均净资产收益率")
SNAPSHOT_FIELD = "ROEJQ"
TOLERANCE = 0.005
# ROE is printed as a percentage; issuers suffix the numeric cell with '%'.
# The shared EPS parser (vv.row_values) rejects such tokens because EPS never
# carries a percent sign. Keep a ROE-only parser so the EPS script is untouched.
ROE_NUMBER = re.compile(r"^-?\d[\d,]*(?:\.\d+)?%?$|^-?\.\d+%?$")


def roe_row_values(tokens):
    """Numeric cells on the ROE label row, accepting an optional percent sign."""
    values = []
    for token in tokens:
        text = token.strip()
        if not ROE_NUMBER.match(text):
            continue
        try:
            values.append(float(text.rstrip("%").replace(",", "")))
        except ValueError:
            continue
    return values


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def compare_rows(published, stored, tolerance=TOLERANCE):
    """Independent ROE classification; difference is recorded, not resolved."""
    if stored is None:
        return "no_snapshot_row"
    if not published:
        return "not_extracted"
    if any(abs(v - stored) <= tolerance for v in published):
        return "match"
    return "differs_review_required"


def extract_roe(document, max_pages=60):
    """First page whose ROE label row prints numbers, using the shared extractor."""
    import verify_financial_vintages as vv
    for index in range(min(len(document), max_pages)):
        content = re.sub(r"\s+", "", document[index].get_text("text", sort=True))
        if not ROE_LABEL.search(content):
            continue
        values = roe_row_values(vv.label_row(vv.page_spans(document[index]), ROE_LABEL))
        if values:
            return values, index + 1
    return None, None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/roe-vintage-checks")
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

    # Shared rule with the EPS verifier: prefer the issuer's updated re-issue.
    chosen = vv.choose_comparison_document(acquired["files"])

    results, counts = [], {}
    for (symbol, period), entry in sorted(chosen.items()):
        pdf = Path(entry["path"])
        if sha(pdf) != entry["sha256"]:
            raise ValueError("Original document changed after acquisition")
        with pymupdf.open(pdf) as document:
            published, page = extract_roe(document)
        value_stored = stored.get((symbol, period))
        outcome = compare_rows(published, value_stored)
        counts[outcome] = counts.get(outcome, 0) + 1
        results.append({"symbol": symbol, "report_period": period,
                        "title": entry["title"], "document_kind": entry.get("document_kind"),
                        "roe_values_on_label_row": published, "roe_stored": value_stored,
                        "pdf_page_1based": page, "outcome": outcome})

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True)
    report = {
        "run_id": run, "generated_at": datetime.now(timezone.utc).isoformat(),
        "figure": "weighted-average ROE (percent, snapshot ROEJQ)",
        "tolerance": TOLERANCE,
        "source_manifest": str(args.manifest.resolve()), "source_manifest_sha256": sha(args.manifest.resolve()),
        "financials_manifest": registry["datasets"]["financials"]["manifest"],
        "selection_rule": vv.SELECTION_RULE,
        "outcome_counts": counts,
        "readiness_gaps": [
            "roe_not_extracted_in_six_quarterlies_where_label_mixes_with_deducted_profit_narrative",
            "extraction_accepts_percent_suffixed_cells_only_for_roe_not_generic",
            "one_difference_requires_review_not_reconciled",
            "non_headline_figures_other_than_roe_not_reviewed",
        ],
        "gate_action": "unchanged", "backtest_ready": False, "financial_values_verified": 0,
        "comparisons": results,
    }
    (output / "comparison.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "comparisons": len(results),
                      "outcome_counts": counts}, ensure_ascii=False))


if __name__ == "__main__":
    main()
