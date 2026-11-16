"""Cross-check name-derived ETF tracking indices against independent profiles.

Neither source is taken as truth on its own: a name-derived label is not
evidence because it came from the registered product, and a profile field is
not authoritative because the provider is third-party. Both are normalised
and every symbol is classified. Only an exact match after removing generic
suffixes is recorded as verified; disagreements stay in the report as data-
quality evidence, never reconciled away. No admission gate is changed here.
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

GENERIC = ("交易型开放式指数证券投资基金", "开放式指数证券投资基金",
           "交易型开放式指数基金", "指数证券投资基金", "指数型证券投资基金",
           "ETF", "etf", "指数", "基金", "（", "）", "(", ")", " ", "　")


def normalize(text) -> str:
    value = str(text or "").strip()
    for token in GENERIC:
        value = value.replace(token, "")
    return value.strip()


def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _latest(directory: Path) -> Path:
    runs = sorted(p for p in Path(directory).iterdir() if p.is_dir())
    if not runs:
        raise FileNotFoundError(f"no runs under {directory}")
    return runs[-1]


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def classify(derived, profile) -> str:
    if not derived:
        return "no_derived_index"
    if not profile or not profile.get("tracking_index"):
        return "missing_or_unparsed_profile"
    return "match" if normalize(derived) == normalize(profile["tracking_index"]) else "mismatch"


def build_verification(evidence, profiles):
    derived = {str(entry["symbol"]): entry.get("tracking_index")
               for entry in evidence.get("files", [])}
    by_symbol = {str(entry["symbol"]): entry for entry in profiles.get("files", [])}
    rows, counts = [], {}
    for symbol in sorted(derived):
        profile = by_symbol.get(symbol)
        outcome = classify(derived[symbol], profile)
        counts[outcome] = counts.get(outcome, 0) + 1
        rows.append({
            "symbol": symbol,
            "registered_derived_index": derived[symbol],
            "profile_tracking_index": profile.get("tracking_index") if profile else None,
            "normalized_registered": normalize(derived[symbol]),
            "normalized_profile": normalize(profile.get("tracking_index")) if profile else None,
            "outcome": outcome,
            "profile_sha256": profile.get("sha256") if profile else None,
            "verified": outcome == "match",
        })
    return rows, counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--etf-evidence", type=Path, default=None)
    parser.add_argument("--profiles", type=Path, default=None)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/etf-index-verification")
    args = parser.parse_args()

    evidence_dir = args.etf_evidence or _latest(PROJECT / "data/external/etf_evidence")
    evidence_path = evidence_dir / "manifest.json"
    profiles_dir = args.profiles or _latest(PROJECT / "data/external/etf_fund_profiles")
    profiles_path = profiles_dir / "manifest.json"
    evidence, profiles = _read_json(evidence_path), _read_json(profiles_path)
    rows, counts = build_verification(evidence, profiles)

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True)
    report = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "etf_evidence_manifest": str(evidence_path),
        "etf_evidence_sha256": sha(evidence_path),
        "fund_profiles_manifest": str(profiles_path),
        "fund_profiles_sha256": sha(profiles_path),
        "normalization_removes": list(GENERIC),
        "symbols": len(rows),
        "outcome_counts": counts,
        "readiness_gaps": [
            "profile_provider_is_third_party_not_official_fund_document",
            "listing_date_gate_remains_single_source_and_unchanged",
            "normalized_exact_match_only_partial_index_names_are_mismatches",
        ],
        "gate_action": "unchanged",
        "backtest_ready": False,
        "comparisons": rows,
    }
    (output / "verification.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "outcome_counts": counts},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
