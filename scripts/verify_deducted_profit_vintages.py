"""Compare snapshot deducted net profit (KCFJCXSYJLR) with published reports.

A fourth verified figure alongside basic EPS and the two ROE variants. The
label "归属于上市公司股东的扣除非经常性损益的净利润（元）" is torn by issuers
into more forms than the ROE labels: whole-span rows, values on the same line
right of the head half, a first value glued inside the head span, a
mid-segment line whose values sit on the line above, and head/tail halves
with the value line between. The locator handles each form while the plain
net-profit row and the deducted-EPS row stay excluded ("损益的净" never
matches "损益后的"). Issuers printing the table in 万元 produce values at
1/10000 scale; that is recorded as an un-compared unit mismatch, never
silently reconciled. Evidence layer only - no snapshot change, no gate change.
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

DEDUCTED_LABEL = re.compile(r"归属于上市公司股东的扣除非经常性损益的净利润")
# Two tear points: before 扣除 (label front torn off) and mid-label
# (损益的净). The deducted-EPS row reads 损益后的, so it never matches.
HEAD = re.compile(r"归属于上市公司股东的扣除|扣除非经常性损益的净")
TAIL = re.compile(r"^[益的经常损非性]*(?:净)?利润")
NET_NUMBER = re.compile(r"-?\d[\d,]*(?:\.\d+)?")
STRICT_NUMBER = re.compile(r"^-?[\d,]+(?:\.\d+)?$")
SNAPSHOT_FIELD = "KCFJCXSYJLR"
TOLERANCE = 0.5
WAN_SCALE_TOLERANCE = 0.001


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def net_row_values(tokens):
    """All numeric cells on the row, including values glued inside a span."""
    values = []
    for token in tokens:
        for match in NET_NUMBER.finditer(token):
            try:
                values.append(float(match.group(0).replace(",", "")))
            except ValueError:
                continue
    return values


def strict_values(tokens):
    """Only token-shaped numbers (no narrative text glued around digits)."""
    values = []
    for token in tokens:
        text = token.strip()
        if not STRICT_NUMBER.match(text):
            continue
        try:
            values.append(float(text.replace(",", "")))
        except ValueError:
            continue
    return values


def deducted_profit_row(spans):
    """Value tokens of the deducted net-profit row; plain rows never match.

    Narrative lines that merely mention the label ("注(2):…净利润为41,660万
    元") carry the full label text, so the anchor branch accepts only clean
    number-shaped cells; a mention line without such cells is skipped.
    """
    anchors = [span for span in spans
               if DEDUCTED_LABEL.search(re.sub(r"\s+", "", span[3]))]
    if anchors:
        for anchor in sorted(anchors, key=lambda span: (len(span[3]), span[0])):
            # a table-cell label ends right after the label text (optionally a
            # unit suffix); a narrative mention continues with prose
            # ("…净利润为41,660万元")
            compact = re.sub(r"\s+", "", anchor[3])
            remainder = re.sub(r"[（）元／股]", "",
                               compact[DEDUCTED_LABEL.search(compact).end():])
            if remainder and not NET_NUMBER.match(remainder):
                continue
            row = sorted((span for span in spans if abs(span[1] - anchor[1]) <= 3),
                         key=lambda span: span[0])
            tokens = [span[3] for span in row if span[0] > anchor[0] + 1]
            if strict_values(tokens):
                return tokens
    lines = vv._lines(spans)
    for index, line in enumerate(lines):
        joined = re.sub(r"\s+", "", "".join(piece[3] for piece in line))
        match = DEDUCTED_LABEL.search(joined)
        if match:
            remainder = joined[match.end():]
            tokens = ([remainder] if remainder else []) + [piece[3] for piece in line[1:]]
            if strict_values(tokens):
                return tokens
        head_match = HEAD.search(joined)
        if head_match:
            head = next((p for p in line if HEAD.search(re.sub(r"\s+", "", p[3]))), None)
            right = [p[3].strip() for p in line if head and p[0] > head[2] - 1]
            if any(NET_NUMBER.search(t) for t in right):
                return right
            tail_in_head = joined[head_match.end():]
            # the first value must start right where the label half ends
            # (glued-cell form); "…净利润为41,660万元" has text in between
            if NET_NUMBER.match(tail_in_head):
                return [tail_in_head] + right
            if "扣除非经常性损益的净" in joined and index >= 1:
                above = [p[3].strip() for p in lines[index - 1]]
                if any(NET_NUMBER.search(t) for t in above):
                    return above
            for offset in (1, 2):
                if index + offset >= len(lines):
                    break
                tail = re.sub(r"\s+", "", "".join(p[3] for p in lines[index + offset]))
                if TAIL.match(tail):
                    return [re.sub(r"\s+", "", p[3]) for p in lines[index + 1]]
    return []


def extract_deducted_profit(document, max_pages=60):
    """First page whose deducted profit row prints numbers."""
    for index in range(min(len(document), max_pages)):
        content = re.sub(r"\s+", "", document[index].get_text("text", sort=True))
        if not (DEDUCTED_LABEL.search(content) or HEAD.search(content)):
            continue
        values = net_row_values(deducted_profit_row(vv.page_spans(document[index])))
        if values:
            return values, index + 1
    return None, None


def compare_values(published, stored,
                   tolerance=TOLERANCE, wan_tolerance=WAN_SCALE_TOLERANCE):
    """match / unit-mismatch / difference; nothing is reconciled."""
    if stored is None:
        return "no_snapshot_row", False
    if not published:
        return "not_extracted", False
    if any(abs(v - stored) <= tolerance for v in published):
        return "match", False
    if any(abs(v * 10000 - stored) <= abs(stored) * wan_tolerance + tolerance
           for v in published):
        return "printed_at_wan_scale_manual_review_required", True
    return "differs_review_required", False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/deducted-profit-vintage-checks")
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
    for (symbol, period), entry in sorted(chosen.items()):
        pdf = Path(entry["path"])
        if sha(pdf) != entry["sha256"]:
            raise ValueError("Original document changed after acquisition")
        with pymupdf.open(pdf) as document:
            published, page = extract_deducted_profit(document)
        value_stored = stored.get((symbol, period))
        outcome, unit_flag = compare_values(published, value_stored)
        counts[outcome] = counts.get(outcome, 0) + 1
        results.append({"symbol": symbol, "report_period": period,
                        "title": entry["title"], "document_kind": entry.get("document_kind"),
                        "deducted_profit_values_on_label_row": published,
                        "deducted_profit_stored": value_stored,
                        "unit_mismatch_flag": unit_flag,
                        "pdf_page_1based": page, "outcome": outcome})

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True)
    report = {
        "run_id": run, "generated_at": datetime.now(timezone.utc).isoformat(),
        "figure": "deducted net profit attributable to shareholders (yuan, snapshot KCFJCXSYJLR)",
        "tolerance": TOLERANCE,
        "source_manifest": str(args.manifest.resolve()), "source_manifest_sha256": sha(args.manifest.resolve()),
        "financials_manifest": registry["datasets"]["financials"]["manifest"],
        "selection_rule": vv.SELECTION_RULE,
        "outcome_counts": counts,
        "readiness_gaps": [
            "sse_report_formats_print_no_deducted_profit_row_in_the_main_data_table",
            "torn_label_locator_covers_observed_forms_not_a_proven_complete_set",
            "line_above_rule_relies_on_the_lossy_gain_distinct_prefix_segment",
            "wan_scale_matches_are_unit_inferences_recorded_for_manual_review_not_compared",
            "non_headline_figures_other_than_eps_and_the_roe_pair_not_reviewed",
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
