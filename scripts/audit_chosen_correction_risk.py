"""Audit whether a period's comparison basis spans divergent document versions.

Since the user decision of 2026-11-20 the vintage comparisons prefer a
correction re-issue titled 更新后 over the largest original document, so a
cancelled issue can no longer become the basis silently. This audit still
measures the residual risk: it re-extracts basic EPS and ROE from every
version of each period that carries correction documents or cancellation
markers, checks whether all versions print identical headline values, and
classifies how the snapshot relates to the version set. It changes no
snapshot, no gate, and no comparison behaviour; disagreements are recorded
for review, never resolved.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
sys.path.append(str(PROJECT / ".deps/parquet"))
sys.path.append(str(PROJECT / "scripts"))

CANCEL_MARKERS = ("已取消", "撤销", "作废")
UPDATE_MARKER = "更新后"
SHAREHOLDER_MEETING_MARKER = "股东大会"
EPS_FIELD = "EPSJB"
ROE_FIELD = "ROEJQ"


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def cancellation_markers(title: str) -> list[str]:
    return [marker for marker in CANCEL_MARKERS if marker in title]


def is_non_financial_correction(title: str) -> bool:
    """A mechanical title rule: shareholder-meeting notices are not statements."""
    return SHAREHOLDER_MEETING_MARKER in title


def group_periods(files):
    """Split manifest entries per (symbol, period) into originals/corrections."""
    periods = {}
    for entry in files:
        key = (entry["symbol"], entry.get("report_period_candidate"))
        slot = periods.setdefault(key, {"originals": [], "corrections": []})
        if entry.get("document_kind") == "original_report_candidate":
            slot["originals"].append(entry)
        elif entry.get("document_kind") == "correction_or_supplement_candidate":
            slot["corrections"].append(entry)
    return periods


def choose_original(originals):
    """Fallback tier of the shared rule: largest-bytes among originals.

    The comparisons now prefer the issuer's updated re-issue first (user
    decision 2026-11-20, see verify_financial_vintages.choose_comparison_document);
    this helper remains for auditing periods without one.
    """
    return max(originals, key=lambda entry: entry["bytes"])


def classify_version_consistency(version_values):
    """Compare extracted headline values across every version of one period.

    ``version_values`` maps a document label to {"eps": [...] | None,
    "roe": [...] | None}. Any failed extraction stays incomplete; the audit
    never treats a missing extraction as agreement.
    """
    if not version_values:
        return "no_versions_to_compare"
    if any(values["eps"] is None or values["roe"] is None
           for values in version_values.values()):
        return "extraction_incomplete"
    eps_sets = {tuple(sorted(set(values["eps"]))) for values in version_values.values()}
    roe_sets = {tuple(sorted(set(values["roe"]))) for values in version_values.values()}
    if len(eps_sets) == 1 and len(roe_sets) == 1:
        return "headline_values_identical"
    return "headline_values_differ"


def classify_snapshot_outcomes(version_values, stored_eps, stored_roe):
    """How the snapshot relates to the full version set, per figure."""
    eps_all = [v for values in version_values.values() for v in (values["eps"] or [])]
    roe_all = [v for values in version_values.values() for v in (values["roe"] or [])]

    def outcome(all_values, stored):
        if stored is None:
            return "no_snapshot_row"
        if not all_values:
            return "not_extracted"
        if any(abs(v - stored) <= 0.005 for v in all_values):
            return "matches_version_set"
        return "differs_from_every_version"

    return {"eps": outcome(eps_all, stored_eps), "roe": outcome(roe_all, stored_roe)}


def build_decision(per_period):
    """Aggregate period results into one audit decision, fail-closed wording."""
    risk_periods = [key for key, result in per_period.items()
                    if result["comparison_basis_risk"]]
    differing = [key for key, result in per_period.items()
                 if result.get("version_consistency") == "headline_values_differ"]
    if differing:
        decision = "comparison_basis_risk_materialized"
    elif risk_periods:
        decision = "risk_present_but_headline_values_stable"
    else:
        decision = "no_correction_risk_observed"
    return decision, risk_periods, differing


def load_snapshot_lookup():
    import pyarrow.parquet as pq
    registry = json.loads((PROJECT / "config/datasets.json").read_text(encoding="utf-8"))
    fin = json.loads((PROJECT / registry["datasets"]["financials"]["manifest"])
                     .read_text(encoding="utf-8"))
    stored = {}
    for entry in fin["files"]:
        rows = pq.read_table(entry["path"],
                             columns=["REPORT_DATE", EPS_FIELD, ROE_FIELD]).to_pylist()
        for row in rows:
            if row["REPORT_DATE"] is not None:
                stored[(entry["symbol"], str(row["REPORT_DATE"])[:10])] = {
                    "eps": row[EPS_FIELD], "roe": row[ROE_FIELD]}
    return stored, registry


def audit(manifest_path: Path):
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("source_kind") != "official_announcement_documents":
        raise ValueError("Expected an official announcement manifest")
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf
    import verify_financial_vintages as vv
    import verify_roe_vintages as rv

    stored, registry = load_snapshot_lookup()
    periods = group_periods(manifest["files"])
    chosen_map = vv.choose_comparison_document(manifest["files"])
    per_period, flagged = {}, []
    for key in sorted(periods):
        slot = periods[key]
        if not slot["originals"]:
            continue
        chosen = chosen_map.get(key) or choose_original(slot["originals"])
        financial_corrections = [entry for entry in slot["corrections"]
                                 if not is_non_financial_correction(entry["title"])]
        other_corrections = [entry for entry in slot["corrections"]
                             if is_non_financial_correction(entry["title"])]
        chosen_markers = cancellation_markers(chosen["title"])
        comparison_basis_risk = bool(financial_corrections) or bool(chosen_markers)
        result = {
            "chosen_document": {
                "path": chosen["path"], "title": chosen["title"],
                "document_kind": chosen.get("document_kind"),
                "bytes": chosen["bytes"],
                "cancellation_markers": chosen_markers,
            },
            "original_candidates": len(slot["originals"]),
            "financial_correction_candidates": [entry["title"]
                                                for entry in financial_corrections],
            "non_financial_statement_corrections": [entry["title"]
                                                    for entry in other_corrections],
            "comparison_basis_risk": comparison_basis_risk,
        }
        if comparison_basis_risk:
            version_values = {}
            for entry in slot["originals"] + financial_corrections:
                pdf = Path(entry["path"])
                if sha(pdf) != entry["sha256"]:
                    raise ValueError("Archived document changed after acquisition")
                with pymupdf.open(pdf) as document:
                    eps, _ = vv.extract_published_values(document)
                    roe, _ = rv.extract_roe(document)
                label = ("chosen:" if entry is chosen else "") + entry["title"]
                version_values[label] = {"eps": eps, "roe": roe}
            result["version_consistency"] = classify_version_consistency(version_values)
            snapshot = stored.get(key, {})
            result["snapshot_outcomes"] = classify_snapshot_outcomes(
                version_values, snapshot.get("eps"), snapshot.get("roe"))
            result["version_values"] = version_values
            flagged.append(key)
        per_period[f"{key[0]}|{key[1]}"] = result
    decision, risk_periods, differing = build_decision(
        {tuple(k.split("|")): v for k, v in per_period.items()})
    return {
        "source_manifest": str(manifest_path),
        "source_manifest_sha256": sha(manifest_path),
        "financials_manifest": registry["datasets"]["financials"]["manifest"],
        "decision": decision,
        "periods_with_comparison_basis_risk": [f"{k[0]}|{k[1]}" for k in risk_periods],
        "periods_where_versions_differ": [f"{k[0]}|{k[1]}" for k in differing],
        "chosen_rule": vv.SELECTION_RULE,
        "readiness_gaps": [
            "updated_version_preferred_but_correction_history_still_requires_consistency_check",
            "audit_covers_pilot_corpus_only_not_full_stock_universe",
        ],
        "snapshot_changed": False,
        "gate_action": "unchanged",
        "backtest_ready": False,
        "financial_values_verified": 0,
        "per_period": per_period,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=None)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/chosen-correction-risk")
    args = parser.parse_args()
    manifest_path = args.manifest
    if manifest_path is None:
        runs = sorted(p for p in (PROJECT / "data/external/financial_originals").iterdir()
                      if p.is_dir())
        manifest_path = runs[-1] / "manifest.json"
    report = audit(manifest_path)
    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    report["run_id"] = run
    output = args.out / run
    output.mkdir(parents=True)
    (output / "audit.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "decision": report["decision"],
                      "risk_periods": report["periods_with_comparison_basis_risk"],
                      "differing": report["periods_where_versions_differ"]},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
