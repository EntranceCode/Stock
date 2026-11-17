"""Cross-check stock listing dates against a genuinely independent provider.

The official security-metadata snapshot (exchange Excel exports) and BaoStock's
``query_stock_basic.ipoDate`` are two distinct upstream providers. A stock's
listing date is treated as cross-checked only when the two agree exactly;
disagreements (already on record with the official date authoritative) and
missing second-source dates stay unverified. This script changes no gate: a
builder must be explicitly handed this report, and only symbols recorded here
as matched may leave fail-closed. It is deliberately limited to the *listing
date*: lifecycle interval verification, delisting boundaries, financial
vintages and industry lookthrough remain separate open gates.
"""
from __future__ import annotations

import argparse
import collections
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
PROVIDER = "BaoStock query_stock_basic.ipoDate"
OFFICIAL = "official_exchange_security_metadata"


def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _latest(directory: Path) -> Path:
    runs = sorted(p for p in Path(directory).iterdir() if p.is_dir())
    if not runs:
        raise FileNotFoundError(f"no runs under {directory}")
    return runs[-1]


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_baostock(path: Path) -> dict[str, str]:
    """Map bare 6-digit code -> ipoDate, preserving the raw payload separately."""
    payload = _read_json(path)
    fields = payload.get("fields") or []
    try:
        ipo_idx = fields.index("ipoDate")
    except ValueError as exc:
        raise ValueError("BaoStock payload has no ipoDate column") from exc
    basic: dict[str, str] = {}
    for row in payload.get("rows", []):
        code = str(row[0]).split(".")[-1]
        ipo = str(row[ipo_idx]).strip() if ipo_idx < len(row) else ""
        basic[code] = ipo
    return basic


def compare(official_rows, baostock, scope_symbols=None):
    """Strict ISO equality; the official date stays authoritative on conflict."""
    official = {str(r["symbol"]): str(r.get("source_listing_date") or "")
                for r in official_rows}
    symbols = sorted(scope_symbols) if scope_symbols else sorted(official)
    rows, counts = [], collections.Counter()
    for symbol in symbols:
        registered = official.get(symbol) or None
        provider = baostock.get(symbol) or None
        if not registered:
            outcome = "missing_official_date"
        elif not provider:
            outcome = "missing_second_source"
        elif registered == provider:
            outcome = "match"
        else:
            outcome = "mismatch"
        counts[outcome] += 1
        rows.append({
            "symbol": symbol,
            "official_listing_date": registered,
            "second_source_listing_date": provider,
            "second_source_provider": PROVIDER,
            "outcome": outcome,
            "verified": outcome == "match",
            "official_authoritative_on_conflict": outcome == "mismatch",
        })
    return rows, dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--security-metadata", type=Path, default=None,
                        help="目录，含 listing_candidates.parquet")
    parser.add_argument("--baostock-basic", type=Path, default=None,
                        help="query_stock_basic.json 路径")
    parser.add_argument("--series", type=Path, default=None,
                        help="可选：把比对限定到某序列的股票符号")
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/stock-listing-verification")
    args = parser.parse_args()

    meta_dir = args.security_metadata or _latest(PROJECT / "data/external/security_metadata")
    candidates_path = meta_dir / "listing_candidates.parquet"
    basic_path = args.baostock_basic or _latest(PROJECT / "data/external/etf_universe") / "query_stock_basic.json"

    import sys
    sys.path.append(str(PROJECT / ".deps/parquet"))
    import pyarrow.parquet as pq
    official_rows = pq.read_table(candidates_path, columns=["symbol", "source_listing_date"]).to_pylist()
    baostock = load_baostock(basic_path)

    scope_symbols = None
    if args.series:
        index = _read_json(args.series / "series.json")
        scope_symbols = [s for s in index["symbols"]["included"]
                         if s[:2] not in ("51", "52", "56", "58", "15", "16")]
    rows, counts = compare(official_rows, baostock, scope_symbols)

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True)
    report = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "official_candidates": str(candidates_path),
        "official_sha256": sha(candidates_path),
        "second_source_raw": str(basic_path),
        "second_source_sha256": sha(basic_path),
        "second_source_provider": PROVIDER,
        "series_scope": str(args.series / "series.json") if args.series else None,
        "symbols": len(rows),
        "outcome_counts": counts,
        "readiness_gaps": [
            "listing_interval_verification_and_delisting_boundaries_unchanged",
            "financial_vintages_and_industry_lookthrough_unchanged",
            "lifecycle_replay_before_listing_date_still_applied_by_engine",
        ],
        "gate_action": "unchanged_until_explicitly_supplied_to_a_builder",
        "backtest_ready": False,
        "comparisons": rows,
    }
    (output / "verification.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "outcome_counts": counts},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
