"""Normalize the acquired BaoStock ETF staging into the registered etf_daily bars.

The ETF sleeve needs at least the readiness turnover floor (30 covered products)
registered as ``etf_daily``. The base ETF sample (``fetch_etf_daily.py``) only
names six engineering symbols, so this builder reads the registered ``etf_universe``
(40 established, active funds after the universe expansion), pulls each fund's
BaoStock staging price file (which already carries open/high/low/close, previous
close, reported share volume, reported turnover and trade status), keeps the
active sessions, and writes one daily bar file per fund. A sample is
cross-verified against the currently registered ``etf_daily`` for the symbols the
two share, so the new price record cannot silently diverge from the one in use.

Usage:
    python -B scripts/normalize_baostock_etf.py
    python -B scripts/normalize_baostock_etf.py --register
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
sys.path.append(str(PROJECT / ".deps/parquet"))
sys.path.insert(0, str(PROJECT))
import pyarrow as pa
import pyarrow.parquet as pq

STAGING_ROOT = PROJECT / "data/external/baostock_history"
CROSS_CHECK_LIMIT = 200


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def day_of(value) -> str:
    return str(value)[:10]


def newest_prices() -> dict[str, Path]:
    """Newest staging price file per bare symbol (ETF and stock share the layout)."""
    newest: dict[str, tuple[str, Path]] = {}
    for run in sorted(STAGING_ROOT.iterdir()):
        prices = run / "prices"
        if not prices.is_dir():
            continue
        for path in prices.iterdir():
            symbol = path.name.split("_")[0]
            if symbol.startswith(("sh", "sz")) and "." in symbol:
                symbol = symbol.split(".", 1)[1]
            if symbol not in newest or run.name > newest[symbol][0]:
                newest[symbol] = (run.name, path)
    return {symbol: path for symbol, (_, path) in newest.items()}


def etf_universe_symbols() -> list[str]:
    """Bare symbols declared in the registered ETF universe."""
    cfg = json.loads((PROJECT / "config/datasets.json").read_text(encoding="utf-8"))
    manifest_path = PROJECT / cfg["datasets"]["etf_universe"]["manifest"]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    # The universe artifact is a single parquet listed in the manifest's files.
    parquet_rel = next((f["path"] for f in manifest.get("files", [])
                        if str(f["path"]).endswith(".parquet")), None)
    if parquet_rel is None:
        parquet_rel = "etf_universe.parquet"
    table = pq.read_table(manifest_path.parent / parquet_rel)
    return [str(row["symbol"]) for row in table.to_pylist()]


def build() -> tuple[dict, Path, list[str], int]:
    universe = etf_universe_symbols()
    staging = newest_prices()
    output = PROJECT / "data/external/etf_daily_baostock" / (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    (output / "stocks").mkdir(parents=True)
    files, problems, missing = [], [], []
    for symbol in sorted(universe):
        path = staging.get(symbol)
        if path is None:
            missing.append(symbol)
            continue
        rows = [r for r in pq.read_table(path).to_pylist()
                if r.get("provider_trade_status") == 1]
        rows.sort(key=lambda r: r["trade_date"])
        if not rows:
            missing.append(symbol)
            continue
        exchange = rows[0]["exchange"]
        bars = [{
            "trade_date": datetime.strptime(str(r["trade_date"])[:10], "%Y-%m-%d").date(),
            "symbol": symbol,
            "exchange": exchange,
            "open": r["open"], "high": r["high"], "low": r["low"], "close": r["close"],
            "preclose": r.get("preclose"),
            "volume_shares_reported": r.get("volume_shares_reported"),
            "turnover_cny_reported": r.get("turnover_cny_reported"),
            "provider_trade_status": r["provider_trade_status"],
            "provider_is_st": r.get("provider_is_st"),
        } for r in rows]
        dest = output / "stocks" / (symbol + "_daily.parquet")
        table = pa.Table.from_pylist(bars).replace_schema_metadata({
            b"stock.provenance": json.dumps({
                "source": str(path), "sha256": sha(path),
                "price_basis": "provider reported, unadjusted; research window",
                "backtest_ready": False, "available_at_unknown": True,
            }).encode()})
        pq.write_table(table, dest, compression="zstd")
        files.append({"symbol": symbol, "rows": len(bars),
                      "path": str(dest), "sha256": sha(dest),
                      "start": day_of(bars[0]["trade_date"]), "end": day_of(bars[-1]["trade_date"]),
                      "rows_with_turnover": sum(1 for b in bars
                                                if b.get("turnover_cny_reported") is not None)})
    if missing:
        problems.append(f"{len(missing)} universe symbols had no staging: {missing[:10]}")
    manifest = {
        "run_id": output.name, "output": str(output),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "backtest_ready": False,
        "purpose": "ETF daily bars normalized from the BaoStock acquisition; "
                   "carries reported turnover, share volume, previous close and trade status",
        "source_root": str(STAGING_ROOT),
        "universe_size": len(universe), "symbols": len(files),
        "rows": sum(f["rows"] for f in files),
        "rows_with_turnover": sum(f["rows_with_turnover"] for f in files),
        "missing_staging": missing,
        "files": files,
    }
    manifest_path = output / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest, manifest_path, problems, len(missing)


def cross_verify(manifest_path: Path) -> dict:
    """Sample the new ETF bars against the currently registered etf_daily."""
    from hybrid_quant.data_registry import DatasetRegistry
    registry = DatasetRegistry(PROJECT / "config/datasets.json", PROJECT)
    if "etf_daily" not in registry.config["datasets"]:
        return {"checked": 0, "mismatches": 0, "note": "no registered etf_daily to verify against"}
    registered = json.loads((PROJECT / registry.config["datasets"]["etf_daily"]["manifest"]).read_text(encoding="utf-8"))
    registered_by = {str(e["symbol"])[2:] if str(e["symbol"]).startswith(("sh", "sz")) else str(e["symbol"]): e
                     for e in registered.get("files", [])}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    checked = mismatches = 0
    for entry in manifest["files"][:CROSS_CHECK_LIMIT]:
        reg = registered_by.get(str(entry["symbol"]))
        if not reg:
            continue
        new_rows = pq.read_table(entry["path"]).to_pylist()
        reg_rows = {day_of(r["trade_date"]): r for r in
                    pq.read_table(reg.get("path") or reg["output"]).to_pylist()}
        for row in new_rows:
            day = day_of(row["trade_date"])
            if day in reg_rows:
                checked += 1
                for field in ("open", "high", "low", "close"):
                    if abs(float(row[field]) - float(reg_rows[day][field])) > 0.01:
                        mismatches += 1
                        break
    return {"checked": checked, "mismatches": mismatches}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--register", action="store_true",
                        help="replace the registered etf_daily dataset with this run")
    args = parser.parse_args()

    manifest, manifest_path, problems, missing = build()
    verification = cross_verify(manifest_path)
    print(json.dumps({"output": str(manifest_path), "universe": manifest["universe_size"],
                      "symbols": manifest["symbols"], "rows": manifest["rows"],
                      "rows_with_turnover": manifest["rows_with_turnover"],
                      "missing_staging": missing, "sample_cross_verification": verification,
                      "problems": problems}, ensure_ascii=False))
    if missing:
        print(f"WARNING: {missing} universe symbols had no staging; run --mode etf first.")
    if not args.register:
        print(f"Evidence written to {manifest_path}; rerun with --register to activate it.")
        return 0
    if verification.get("mismatches", 0) > 0:
        print("OHLC cross-verification against the registered ETF series failed; "
              "config left untouched")
        return 2
    config_path = PROJECT / "config/datasets.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["datasets"]["etf_daily"] = {
        "manifest": str(manifest_path.relative_to(PROJECT)),
        "purpose": "ETF daily bars normalized from the BaoStock acquisition; "
                   "carries reported turnover, share volume, previous close and trade status",
    }
    config["updated_on"] = datetime.now(timezone.utc).date().isoformat()
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Registered etf_daily -> {manifest_path.relative_to(PROJECT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
