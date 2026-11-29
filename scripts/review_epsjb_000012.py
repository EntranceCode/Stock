"""Ad-hoc review of the 000012 EPSJB data-problem candidate (user approved).

AKShare's field table documents EPSJB as basic EPS, yet snapshot values equal
the diluted row on several periods. This script re-opens every 000012 period,
extracts the basic and diluted EPS rows separately, and registers per-period
evidence. Evidence only: outcomes, gates and snapshots stay untouched.
"""
from __future__ import annotations

import argparse
import re
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
sys.path.append(str(PROJECT / ".deps/parquet"))
sys.path.append(str(PROJECT / "scripts"))

import pyarrow.parquet as pq
import verify_financial_vintages as vv

TOLERANCE = 0.005
BASIC = re.compile(r"基本每股收益")
DILUTED = re.compile(r"稀释每股收益")


def row_lines(document, page_1based):
    return vv._lines(vv.page_spans(document[page_1based - 1]))


def classify(basic_values, diluted_values, epsjb, epsxs):
    def near(values, target):
        return target is not None and any(abs(v - target) <= TOLERANCE
                                          for v in values)
    if epsjb is None:
        return "no_snapshot_epsjb"
    if near(diluted_values, epsjb) and not near(basic_values, epsjb):
        return "epsjb_equals_diluted_row_data_problem_candidate"
    if near(basic_values, epsjb):
        return "epsjb_matches_basic_row_consistent"
    return "epsjb_printed_nowhere_on_page"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--comparison", type=Path, required=True)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/epsjb-000012-review")
    args = parser.parse_args()

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    chosen = vv.choose_comparison_document(manifest["files"])
    comparison = json.loads(args.comparison.read_text(encoding="utf-8"))

    snapshot = {}
    reg = json.loads((PROJECT / "config/datasets.json").read_text(
        encoding="utf-8"))
    fin = json.loads(Path(reg["datasets"]["financials"]["manifest"]).read_text(
        encoding="utf-8"))
    for entry in fin["files"]:
        if entry["symbol"] != "000012":
            continue
        for row in pq.read_table(
                entry["path"], columns=["REPORT_DATE", "EPSJB", "EPSXS"]
        ).to_pylist():
            if row["REPORT_DATE"]:
                snapshot[str(row["REPORT_DATE"])[:10]] = {
                    "EPSJB": row["EPSJB"], "EPSXS": row["EPSXS"]}

    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf

    checks = []
    for row in comparison["comparisons"]:
        if row["symbol"] != "000012":
            continue
        period = row["report_period"]
        entry = chosen.get(("000012", period))
        basic_values, diluted_values, page = [], [], None
        if entry:
            with pymupdf.open(Path(entry["path"])) as document:
                page = row.get("pdf_page_1based")
                if page:
                    for line in row_lines(document, page):
                        joined = re.sub(
                            r"\s+", "", "".join(p[3] for p in line))
                        values = [v for v in vv.row_values(
                            [p[3] for p in line]) if abs(v) < 100]
                        if BASIC.search(joined):
                            basic_values = values
                        elif DILUTED.search(joined):
                            diluted_values = values
        snap = snapshot.get(period, {})
        outcome = classify(basic_values, diluted_values,
                           snap.get("EPSJB"), snap.get("EPSXS"))
        checks.append({
            "report_period": period, "pdf_page_1based": page,
            "snapshot_EPSJB": snap.get("EPSJB"), "snapshot_EPSXS": snap.get("EPSXS"),
            "basic_row_values": basic_values, "diluted_row_values": diluted_values,
            "classification": outcome,
            "original_outcome": row["outcome"],
        })

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True)
    counts = {}
    for check in checks:
        counts[check["classification"]] = counts.get(
            check["classification"], 0) + 1
    payload = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "purpose": ("000012 EPSJB field-value review approved by user; "
                    "evidence registration only"),
        "policy": ("evidence_only; gate_action=unchanged; snapshot untouched; "
                   "original outcomes kept as-is"),
        "gate_action": "unchanged", "backtest_ready": False,
        "outcome_counts": counts,
        "checks": checks,
    }
    path = output / "review.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    print(json.dumps({"output": str(path), "checks": len(checks),
                      "outcome_counts": counts}, ensure_ascii=False))


if __name__ == "__main__":
    main()
