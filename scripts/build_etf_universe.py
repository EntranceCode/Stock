"""Build the ETF universe artifact from the cached BaoStock security snapshot.

The turnover readiness floor for the ETF sleeve is 30 covered products, so the
ETF universe must name at least that many established, actively traded funds.
The cached ``query_stock_basic.json`` carries every security the provider
exposes; this selects the long-listed, still-active ETFs so a later
``--mode etf`` acquisition and the enriched rebuild produce a denominator that
clears the floor. It is a pure offline reshape of local evidence - no provider
connection is opened.

Usage:
    python -B scripts/build_etf_universe.py
    python -B scripts/build_etf_universe.py --min 40 --before 2019-01-01
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
sys_path = PROJECT / ".deps/parquet"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--min", type=int, default=40, help="target universe size")
    parser.add_argument("--before", default="2019-01-01", help="only ETFs listed on/before this date")
    parser.add_argument("--register", action="store_true", help="register the new universe")
    args = parser.parse_args()

    import sys
    sys.path.append(str(sys_path))
    import pyarrow as pa
    import pyarrow.parquet as pq

    cache = next(PROJECT.glob("data/external/etf_universe/*/query_stock_basic.json"))
    raw = json.loads(cache.read_text(encoding="utf-8"))
    fields = raw["fields"]
    rows = [dict(zip(fields, row)) for row in raw["rows"]]
    before = args.before
    # BaoStock types: 1 stock, 2 index, 4 bond, 5 ETF.
    eligible = [r for r in rows
                if r.get("type") == "5" and r.get("status") == "1"
                and r.get("outDate") in (None, "")
                and r.get("ipoDate") and r["ipoDate"] <= before]
    # Prefer funds that carry a recognizable index family in the name, then fill
    # with the longest-listed remaining funds so the universe stays representative.
    keywords = ("沪深300", "中证", "上证", "深证", "创业", "科创", "500", "50", "100", "180",
                "800", "1000", "国企", "红利", "医药", "消费", "金融", "军工", "科技", "新能源",
                "半导体", "银行", "证券", "ETF")
    def score(r):
        name = r.get("code_name", "")
        return sum(k in name for k in keywords)
    eligible.sort(key=lambda r: (score(r), r["ipoDate"]), reverse=True)
    chosen = eligible[:max(args.min, 30)]
    # Always carry the symbols already registered as etf_daily, so the universe
    # reconstruction criterion keeps resolving their listing dates. Dropping a
    # registered product from the universe would make etf_daily fail readiness.
    try:
        reg_cfg = json.loads((PROJECT / "config/datasets.json").read_text(encoding="utf-8"))
        reg_etf = reg_cfg["datasets"].get("etf_daily", {}).get("manifest")
        if reg_etf:
            reg_manifest = json.loads((PROJECT / reg_etf).read_text(encoding="utf-8"))
            # Normalize to digits only so dot/prefix differences between the
            # registered etf_daily symbols and the provider codes never mismatch.
            reg_syms = {re.sub(r"\D", "", str(f.get("symbol") or f.get("code") or ""))
                        for f in reg_manifest.get("files", [])}
            forced = [r for r in eligible if re.sub(r"\D", "", r["code"]) in reg_syms]
            forced_codes = {re.sub(r"\D", "", r["code"]) for r in forced}
            chosen = forced + [r for r in chosen if re.sub(r"\D", "", r["code"]) not in forced_codes]
    except Exception:  # noqa: BLE001 - selection is best-effort; fall back to scored set
        pass
    # Stable ordering by code for reproducible manifests.
    chosen.sort(key=lambda r: r["code"])

    output = PROJECT / "data/external/etf_universe" / (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    output.mkdir(parents=True)
    table = pa.Table.from_pylist([{
        "code": r["code"], "code_name": r["code_name"], "symbol": r["code"][3:],
        "exchange": "SSE" if r["code"].startswith("sh.") else "SZSE",
        "ipo_date": r["ipoDate"], "out_date": r.get("outDate") or None,
        "provider_status": r.get("status"),
    } for r in chosen])
    table = table.replace_schema_metadata({b"stock.provenance": json.dumps({
        "source": str(cache), "selection": f"active ETFs listed on/before {before}; "
        f"{len(chosen)} chosen to clear the turnover floor of 30",
        "backtest_ready": False}).encode()})
    pq.write_table(table, output / "etf_universe.parquet", compression="zstd")
    manifest = {
        "run_id": output.name, "output": str(output),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": str(cache), "selection": f"active ETFs listed on/before {before}",
        "count": len(chosen), "symbols": [r["code"][3:] for r in chosen],
        "files": [{"path": "etf_universe.parquet", "rows": len(chosen)}],
    }
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    # Keep the original snapshot alongside for traceability.
    (output / "query_stock_basic.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"output": str(output), "count": len(chosen)}, ensure_ascii=False))
    if args.register:
        config_path = PROJECT / "config/datasets.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["datasets"]["etf_universe"] = {
            "manifest": Path(output / "manifest.json").relative_to(PROJECT).as_posix(),
            "purpose": "ETF universe: actively traded funds for the rotation sleeve",
        }
        config["updated_on"] = datetime.now(timezone.utc).date().isoformat()
        config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Registered etf_universe -> {output / 'manifest.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
