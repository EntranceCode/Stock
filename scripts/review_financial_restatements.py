"""Attribute financial restatements across acquired document versions.

For periods with more than one acquired document (an original plus a later
correction / updated version), extract the reporting figure from every version
and record whether the correction changed it and which version the snapshot
value matches. This is an evidence-layer review: it does not edit the snapshot,
the vintage comparison, or any admission gate. It exists because the vintage
check selects the largest original_report_candidate and ignores correction
documents, which could silently compare against a cancelled older figure.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
sys.path.append(str(PROJECT / ".deps/parquet"))
sys.path.append(str(PROJECT / "scripts"))


def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def value_in(values, stored, tolerance=0.005):
    return stored is not None and any(abs(v - stored) <= tolerance for v in (values or []))


def group_versions(files):
    """Group acquired docs by (symbol, period), preserving publication order."""
    groups = defaultdict(list)
    for entry in files:
        if not entry.get("report_period_candidate"):
            continue
        groups[(entry["symbol"], entry["report_period_candidate"])].append(entry)
    for key in groups:
        groups[key].sort(key=lambda e: (e.get("publication_date") or "", e.get("bytes") or 0))
    return groups


def classify_versions(versions, stored, extract):
    """Extract EPS per version and classify the restatement relationship."""
    details = []
    for entry in versions:
        doc_type = entry.get("document_kind")
        values, page = extract(Path(entry["path"]))
        details.append({
            "document_kind": doc_type,
            "publication_date": entry.get("publication_date"),
            "title": entry.get("title"),
            "eps_values": values,
            "page": page,
            "matches_stored": value_in(values, stored),
        })
    originals = [d for d in details if d["document_kind"] == "original_report_candidate"]
    corrections = [d for d in details if d["document_kind"] != "original_report_candidate"]
    original_vals = [set(d["eps_values"] or ()) for d in originals]
    # Only a correction that actually reports the figure can evidence a
    # restatement; a correction notice with no EPS (e.g. a shareholder-meeting
    # notice mislabelled into this bucket) is unresolved, not a change.
    corrections_with_eps = [d for d in corrections if d["eps_values"]]
    if corrections and not corrections_with_eps:
        label = "correction_unresolved_no_eps_in_correction"
    elif corrections_with_eps:
        corr_vals = [set(d["eps_values"]) for d in corrections_with_eps]
        original_set = set().union(*original_vals) if original_vals else set()
        # changed only if a reported correction set shares no value with any original
        changed = bool(original_set) and any(not (c & original_set) for c in corr_vals)
        label = "correction_changes_eps" if changed else "correction_present_eps_unchanged"
    else:
        label = "single_version_or_body_full_duplicate"
    return {
        "stored": stored,
        "version_count": len(versions),
        "original_count": len(originals),
        "correction_count": len(corrections),
        "classification": label,
        "stored_matches_any_original": any(d["matches_stored"] for d in originals),
        "stored_matches_any_correction": any(d["matches_stored"] for d in corrections),
        "versions": details,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True,
                        help="official announcement manifest (source_kind=official_announcement_documents)")
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/financial-restatement-review")
    args = parser.parse_args()

    acquired = _read_json(args.manifest)
    if acquired.get("source_kind") != "official_announcement_documents":
        raise ValueError("Expected an official announcement manifest")

    group = group_versions(acquired["files"])
    multi = {k: v for k, v in group.items() if len(v) > 1}

    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf
    import pyarrow.parquet as pq
    import verify_financial_vintages as vv

    registry = _read_json(PROJECT / "config/datasets.json")
    fin = _read_json(PROJECT / registry["datasets"]["financials"]["manifest"])
    stored_map = {}
    for entry in fin["files"]:
        for row in pq.read_table(entry["path"], columns=["REPORT_DATE", "EPSJB"]).to_pylist():
            if row["REPORT_DATE"] is not None:
                stored_map[(entry["symbol"], str(row["REPORT_DATE"])[:10])] = row["EPSJB"]

    def extract(path):
        with pymupdf.open(path) as doc:
            return vv.extract_published_values(doc, 60)

    reviewed = []
    for (symbol, period), versions in sorted(multi.items()):
        reviewed.append({"symbol": symbol, "report_period": period,
                         **classify_versions(versions, stored_map.get((symbol, period)), extract)})

    counts = defaultdict(int)
    for row in reviewed:
        counts[row["classification"]] += 1

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True)
    report = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "figure": "basic earnings per share (yuan per share)",
        "source_manifest": str(args.manifest.resolve()),
        "source_manifest_sha256": sha(args.manifest.resolve()),
        "periods_with_multiple_versions": len(reviewed),
        "classification_counts": dict(counts),
        "readiness_gaps": [
            "evidence_layer_review_does_not_change_snapshot_or_vintage_comparison",
            "correction_documents_are_ignored_by_the_current_vintage_chosen_selector",
            "non_headline_figures_not_reviewed",
        ],
        "gate_action": "unchanged",
        "backtest_ready": False,
        "financial_values_verified": 0,
        "periods": reviewed,
    }
    (output / "review.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "periods": len(reviewed),
                      "classification_counts": dict(counts)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
