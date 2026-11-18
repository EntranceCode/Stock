"""Classify the 6 listing-date conflicts using third-party evidence.

This does NOT pick a different official date. It records that the third-party
sources use inconsistent definitions (IPO date vs later re-listing / rebrand
date), so no third party can authoritatively overturn the exchange record. The
resolution is a policy determination: the exchange date stays authoritative,
every provider date is preserved with its provenance, and each conflict is
labelled by its observed cross-source pattern. No gate or security field changes.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]


def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _latest(directory: Path) -> Path:
    runs = sorted(p for p in Path(directory).iterdir() if p.is_dir())
    if not runs:
        raise FileNotFoundError(f"no runs under {directory}")
    return runs[-1]


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def month_prefix(iso: str | None) -> str | None:
    return iso[:7] if iso else None


def resolve(conflicts, third_source_records):
    """Classify each conflict by how the three third-party dates relate.

    Patterns:
    - third_parties_split: at least one third party agrees with the official
      month and another agrees with the provider date -> definitional conflict,
      no third party can arbitrate.
    - all_third_parties_on_provider: every third party matches the provider date
      -> the provider date is probably a re-listing/rebrand date shared by feeds.
    - official_corroborated: all third parties match the official month.
    Official is authoritative in every case; the label explains why.
    """
    third = {r["symbol"]: r for r in third_source_records}
    rows = []
    counts = Counter()
    for c in conflicts:
        sym = c["symbol"]
        rec = third.get(sym, {})
        official = c["official_listing_date"]
        provider = c["provider_listing_date"]
        sina = (rec.get("sina") or {}).get("in_market_date_iso")
        em = (rec.get("eastmoney") or {}).get("f189_iso")
        off_m, prov_m = month_prefix(official), month_prefix(provider)
        sina_m, em_m = month_prefix(sina), month_prefix(em)
        agrees_off = [v for v in (sina_m, em_m) if v and v == off_m]
        agrees_prov = [v for v in (sina_m, em_m) if v and v == prov_m]
        if agrees_off and agrees_prov:
            label = "third_parties_split_definitional_conflict"
        elif agrees_prov and not agrees_off:
            label = "third_parties_on_provider_relisting_date"
        elif agrees_off and not agrees_prov:
            label = "official_month_corroborated"
        else:
            label = "third_parties_indeterminate"
        counts[label] += 1
        rows.append({
            "symbol": sym,
            "official_listing_date": official,
            "provider_listing_date": provider,
            "sina_in_market_date": sina,
            "eastmoney_f189": em,
            "official_month_corroborations": agrees_off,
            "provider_month_corroborations": agrees_prov,
            "classification": label,
            "resolution": "official_exchange_date_stays_authoritative",
            "rationale": "third-party feeds disagree among themselves about the "
                         "definition of listing date; provider date is recorded as "
                         "a probable re-listing/rebrand date, not substituted",
        })
    return rows, dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--supplement-manifest", type=Path, default=None)
    parser.add_argument("--third-source-manifest", type=Path, default=None)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/listing-conflict-resolution")
    args = parser.parse_args()

    sup_path = args.supplement_manifest or _latest(
        PROJECT / "data/external/listing_supplement") / "manifest.json"
    third_dir = args.third_source_manifest or _latest(
        PROJECT / "data/external/stock_listing_third_source") / "manifest.json"
    sup = _read_json(sup_path)
    third = _read_json(third_dir)
    rows, counts = resolve(sup["date_conflicts_with_official"], third["records"])

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True)
    report = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "supplement_manifest": str(sup_path), "supplement_sha256": sha(sup_path),
        "third_source_manifest": str(third_dir), "third_source_sha256": sha(third_dir),
        "conflicts": len(rows), "classification_counts": counts,
        "resolution_policy": "official_exchange_date_authoritative; provider and third-party dates preserved, never substituted",
        "gate_action": "unchanged",
        "backtest_ready": False,
        "readiness_gaps": [
            "no_official_historical_relitisting_document_obtained",
            "sina_month_precision_cannot_confirm_exact_day",
            "conflicts_remain_open_as_definition_differences",
        ],
        "rows": rows,
    }
    (output / "resolution.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "conflicts": len(rows),
                      "classification_counts": counts}, ensure_ascii=False))


if __name__ == "__main__":
    main()
