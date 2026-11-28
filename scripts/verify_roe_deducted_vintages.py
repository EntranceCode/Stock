"""Compare snapshot deducted-weighted ROE (ROEKCJQ) with published reports.

A third verified figure alongside basic EPS and weighted-average ROE. The
deducted label takes three printed forms, so its locator handles all of them
while the plain ROE row stays excluded: a full-label span, a label split
across spans on one line, and a label torn around the value line (head half,
numbers, tail half). Quarterly reports print no deducted row, which the
snapshot mirrors (no ROEKCJQ row) - both sides record that honestly. A stored
value that differs from every printed cell stays a difference for review; for
each difference the corpus is cross-checked against a later report of the
same symbol, whose prior-year column may carry a restated value. Evidence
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
import verify_roe_vintages as rv

DEDUCTED_LABEL = re.compile(r"扣除非经常性损益后的加权平均净资产收益率")
PLAIN_ROE_LABEL = re.compile(r"加权平均净资产收益率")
# The issuer tears the label at different points; the head half always carries
# this stable prefix, and the tail half resumes with one of these continuations.
HEAD_HALF = re.compile(r"扣除非经常性损益后的加权平")
TAIL_HALF = re.compile(r"^(均净资产收益率|净资产收益率|资产收益率|产收益率)")
SNAPSHOT_FIELD = "ROEKCJQ"
TOLERANCE = rv.TOLERANCE


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _same_line(spans, anchor):
    row = sorted((span for span in spans if abs(span[1] - anchor[1]) <= 3),
                 key=lambda span: span[0])
    return [span[3] for span in row if span[0] > anchor[0] + 1]


def deducted_label_row(spans):
    """Value cells right of the deducted label; the plain row never matches.

    Three printed forms: the whole label on one span, the label split across
    spans of one line, and the label torn around the numbers - head half on
    one line, the values on the next, the tail half after. The torn form is
    only accepted when the head is followed within two lines by a tail
    continuation, so an unrelated line ending in 加权平 cannot match.
    """
    anchors = [span for span in spans
               if DEDUCTED_LABEL.search(re.sub(r"\s+", "", span[3]))]
    if anchors:
        anchor = min(anchors, key=lambda span: (len(span[3]), span[0]))
        return _same_line(spans, anchor)
    lines = vv._lines(spans)
    for index, line in enumerate(lines):
        joined = re.sub(r"\s+", "", "".join(piece[3] for piece in line))
        match = DEDUCTED_LABEL.search(joined)
        if match:
            remainder = joined[match.end():]
            return ([remainder] if remainder else []) + [piece[3] for piece in line[1:]]
        if HEAD_HALF.search(joined):
            for offset in (1, 2):
                if index + offset >= len(lines):
                    break
                tail = re.sub(r"\s+", "", "".join(p[3] for p in lines[index + offset]))
                if TAIL_HALF.match(tail):
                    return [re.sub(r"\s+", "", p[3]) for p in lines[index + 1]]
    return []


def extract_deducted_roe(document, max_pages=60):
    """First page whose deducted ROE label row prints numbers.

    The page pre-filter accepts the torn label too: on a page where the label
    wraps around the value line, the compressed text no longer contains the
    full label, only the head half followed by numbers.
    """
    for index in range(min(len(document), max_pages)):
        content = re.sub(r"\s+", "", document[index].get_text("text", sort=True))
        if not (DEDUCTED_LABEL.search(content) or HEAD_HALF.search(content)):
            continue
        values = rv.roe_row_values(deducted_label_row(vv.page_spans(document[index])))
        if values:
            return values, index + 1
    return None, None


def extract_plain_and_deducted(document, max_pages=60):
    """Both ROE rows of one document, for the restatement cross-check."""
    plain, deducted, page_seen = None, None, None
    for index in range(min(len(document), max_pages)):
        if plain is None:
            plain, page_plain = rv.extract_roe(document, max_pages=max_pages)
            if plain is not None:
                page_seen = page_plain
        if deducted is None:
            deducted, page_ded = extract_deducted_roe(document, max_pages=max_pages)
            if deducted is not None and page_seen is None:
                page_seen = page_ded
        if plain is not None and deducted is not None:
            break
    return plain, deducted


def later_report_cross_check(plain, deducted, stored_value, later_period):
    """Does a later report print the stored value? Pure classification.

    A restated prior-year column would carry exactly the snapshot figure, so
    the check records evidence for a restatement explanation without claiming
    one: absence of a later report leaves the difference unexplained.
    """
    evidence = {"later_period": later_period, "later_plain_roe": plain,
                "later_deducted_roe": deducted, "stored_value_found": False}
    if later_period is None:
        return "no_later_report_in_corpus", evidence
    printed = [v for v in (plain or []) + (deducted or []) if v is not None]
    evidence["stored_value_found"] = (stored_value is not None
                                      and any(abs(v - stored_value) <= TOLERANCE
                                              for v in printed))
    return ("later_report_prints_stored_value" if evidence["stored_value_found"]
            else "later_report_does_not_print_stored_value"), evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/roe-deducted-vintage-checks")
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

    results, counts = [], {}
    differences = []
    for (symbol, period), entry in sorted(chosen.items()):
        pdf = Path(entry["path"])
        if sha(pdf) != entry["sha256"]:
            raise ValueError("Original document changed after acquisition")
        with pymupdf.open(pdf) as document:
            published, page = extract_deducted_roe(document)
        value_stored = stored.get((symbol, period))
        outcome = rv.compare_rows(published, value_stored)
        counts[outcome] = counts.get(outcome, 0) + 1
        if outcome == "differs_review_required":
            differences.append((symbol, period, value_stored))
        results.append({"symbol": symbol, "report_period": period,
                        "title": entry["title"], "document_kind": entry.get("document_kind"),
                        "deducted_roe_values_on_label_row": published,
                        "deducted_roe_stored": value_stored,
                        "pdf_page_1based": page, "outcome": outcome})

    cross_checks = {}
    for symbol, period, value_stored in differences:
        # The restated prior-year column lives in the same-period report of the
        # next year; fall back to any later report, latest first.
        same_period_next_year = f"{int(period[:4]) + 1}{period[4:]}"
        candidates = [key for key in chosen if key[0] == symbol and key[1] > period]
        ordered = ([k for k in candidates if k[1] == same_period_next_year]
                   + sorted((k for k in candidates if k[1] != same_period_next_year),
                            reverse=True))
        plain, deducted, later_period = None, None, None
        for key in ordered:
            with pymupdf.open(Path(chosen[key]["path"])) as document:
                plain, deducted = extract_plain_and_deducted(document)
            later_period = key[1]
            if any(abs(v - value_stored) <= TOLERANCE
                   for v in (plain or []) + (deducted or []) if v is not None):
                break
        classification, evidence = later_report_cross_check(
            plain, deducted, value_stored, later_period)
        cross_checks[f"{symbol}|{period}"] = {
            "stored_value": value_stored, "classification": classification, **evidence}

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True)
    report = {
        "run_id": run, "generated_at": datetime.now(timezone.utc).isoformat(),
        "figure": "deducted weighted-average ROE (percent, snapshot ROEKCJQ)",
        "tolerance": TOLERANCE,
        "source_manifest": str(args.manifest.resolve()), "source_manifest_sha256": sha(args.manifest.resolve()),
        "financials_manifest": registry["datasets"]["financials"]["manifest"],
        "selection_rule": vv.SELECTION_RULE,
        "outcome_counts": counts,
        "difference_cross_checks": cross_checks,
        "readiness_gaps": [
            "deducted_roe_row_absent_from_quarterly_reports_by_issuer_format",
            "some_interim_and_annual_reports_never_print_the_deducted_roe_row",
            "restatement_cross_check_is_candidate_evidence_not_proof",
            "non_headline_figures_other_than_eps_and_roe_not_reviewed",
        ],
        "gate_action": "unchanged", "backtest_ready": False, "financial_values_verified": 0,
        "comparisons": results,
    }
    (output / "comparison.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "comparisons": len(results),
                      "outcome_counts": counts, "cross_checks": cross_checks},
                     ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
