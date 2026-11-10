"""Normalize the acquired BaoStock staging into the registered stock_daily bars.

The full-universe acquisition (`fetch_baostock_history.py --mode all`) is the
local daily source: every staging price file already carries the open/high/low/
close, previous close, reported share volume, reported turnover, trade status
and ST flag. This script reshapes those files into the canonical per-symbol daily
bars the engine reads, keeping only the active (traded) sessions. A sample is
cross-verified against the currently registered stock_daily before the run is
allowed to replace the registration - the new price record must not silently
diverge from the one already in use.

Usage:
    python -B scripts/normalize_baostock_daily.py
    python -B scripts/normalize_baostock_daily.py --limit 20
    python -B scripts/normalize_baostock_daily.py --register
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
    """Newest staging price file per bare symbol."""
    newest: dict[str, tuple[str, Path]] = {}
    for run in sorted(STAGING_ROOT.iterdir()):
        prices = run / "prices"
        if not prices.is_dir():
            continue
        for path in prices.iterdir():
            symbol = path.name.split("_")[0]
            if symbol.startswith(("sh.", "sz.")):
                symbol = symbol[3:]
            if symbol not in newest or run.name > newest[symbol][0]:
                newest[symbol] = (run.name, path)
    return {symbol: path for symbol, (_, path) in newest.items()}


def build(limit: int | None = None) -> tuple[dict, Path, list[str]]:
    staging = newest_prices()
    paths = sorted(staging.values(), key=lambda p: p.name)
    if limit is not None:
        paths = paths[:limit]
    output = PROJECT / "data/external/stock_daily_baostock" / (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    (output / "stocks").mkdir(parents=True)
    files, cross, problems = [], [], []
    for path in paths:
        rows = [r for r in pq.read_table(path).to_pylist()
                if r.get("provider_trade_status") == 1]
        rows.sort(key=lambda r: r["trade_date"])
        if not rows:
            continue
        symbol = rows[0]["symbol"]
        exchange = rows[0]["exchange"]
        bars = [{
            # Stored as a real date so the readiness criteria can read the series:
            # a string trade_date is invisible to them and reads as "no dated bar".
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
                      "start": day_of(bars[0]["trade_date"]),
                      "end": day_of(bars[-1]["trade_date"])})
    manifest = {
        "run_id": output.name, "output": str(output),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "backtest_ready": False,
        "purpose": "stock daily bars normalized from the BaoStock acquisition; "
                   "carries reported turnover, share volume, previous close and trade status",
        "source_root": str(STAGING_ROOT),
        "symbols": len(files), "rows": sum(f["rows"] for f in files),
        "files": files,
    }
    manifest_path = output / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest, manifest_path, problems


def cross_verify(manifest_path: Path) -> dict:
    """Sample the new bars against the currently registered stock_daily."""
    from hybrid_quant.data_registry import DatasetRegistry
    registry = DatasetRegistry(PROJECT / "config/datasets.json", PROJECT)
    if "stock_daily" not in registry.config["datasets"]:
        return {"checked": 0, "mismatches": 0, "note": "no registered stock_daily to verify against"}
    registered = json.loads((PROJECT / registry.config["datasets"]["stock_daily"]["manifest"]).read_text(encoding="utf-8"))
    registered_by = {str(e["symbol"]): e for e in registered.get("files", [])}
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
            # Normalize to the day string: the new series now stores real dates
            # while the registered series may still hold strings, so both sides are
            # compared as quoted days (otherwise the guard would silently check
            # nothing and pass vacuously).
            day = day_of(row["trade_date"])
            if day in reg_rows:
                checked += 1
                for field in ("open", "high", "low", "close"):
                    # A-share prices are quoted to two decimals; a difference below
                    # the quotation unit is sub-tick noise (e.g. a 15.835 close that
                    # rounds to 15.84 on one feed and 15.83 on another), not a real
                    # price divergence the daily dataset must reject.
                    # Each side is rounded to the quotation precision first: the
                    # registered series stores prices as float32, so an exact one-unit
                    # difference (15.84 vs 15.83) is held as 15.829999923706055 and
                    # computes as 0.010000076, i.e. just over the threshold. Comparing
                    # the quoted values keeps the documented one-unit tolerance intact
                    # while a genuine divergence of two units or more still fails.
                    if abs(round(float(row[field]), 2)
                           - round(float(reg_rows[day][field]), 2)) > 0.01:
                        mismatches += 1
                        break
    return {"checked": checked, "mismatches": mismatches}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--register", action="store_true",
                        help="replace the registered stock_daily dataset with this run")
    args = parser.parse_args()

    manifest, manifest_path, _ = build(args.limit)
    verification = cross_verify(manifest_path)
    print(json.dumps({"output": str(manifest_path), "symbols": manifest["symbols"],
                      "rows": manifest["rows"], "sample_cross_verification": verification},
                     ensure_ascii=False))
    if not args.register:
        print(f"Evidence written to {manifest_path}; rerun with --register to activate it.")
        return 0
    if verification.get("mismatches", 0) > 0:
        print("OHLC cross-verification against the registered series failed; "
              "config left untouched")
        return 2
    config_path = PROJECT / "config/datasets.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["datasets"]["stock_daily"] = {
        "manifest": str(manifest_path.relative_to(PROJECT)),
        "purpose": "stock daily bars normalized from the BaoStock acquisition; "
                   "carries reported turnover, share volume, previous close and trade status",
    }
    config["updated_on"] = datetime.now(timezone.utc).date().isoformat()
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Registered stock_daily -> {manifest_path.relative_to(PROJECT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
