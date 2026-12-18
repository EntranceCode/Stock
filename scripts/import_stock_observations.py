"""Stage daily provider observations from local partitions. Never overwrite local prices or infer missing dates."""
import argparse
from datetime import datetime, date, timezone
from pathlib import Path
import json
import sys
from uuid import uuid4

import pandas as pd
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hybrid_quant.market_inputs import load_raw, sha


def validate(group):
    active = group.tradestatus.eq(1)
    daily = group.loc[active, ["open", "high", "low", "close"]]
    if (not group.tradestatus.isin([0, 1]).all() or not group.is_st.dropna().isin([0, 1]).all()
            or not group.date.is_monotonic_increasing or group.date.duplicated().any()
            or not np.isfinite(daily).all().all() or not daily.gt(0).all().all()
            or not daily.max(axis=1).eq(daily.high).all() or not daily.min(axis=1).eq(daily.low).all()):
        raise ValueError("Invalid observation, status or ordering")
    activity = group.loc[active, ["volume", "amount"]]
    if (not np.isfinite(activity).all().all() or not activity.ge(0).all().all()
            or not activity.volume.mod(1).eq(0).all()):
        raise ValueError("Invalid active volume or amount")


def import_data(lab, start, end, supplements=()):
    registry = json.loads((ROOT / "config/datasets.json").read_bytes())
    stock_path = ROOT / registry["datasets"]["stock_daily"]["manifest"]
    stock = {r["symbol"]: r for r in json.loads(stock_path.read_bytes())["files"]}
    raw, inventory, repeated = load_raw(lab, end)
    raw = raw.loc[raw.date >= start].copy()
    skipped = []
    for root in supplements:
        more, files, repeats = load_raw(root, end)
        more = more.loc[more.date >= start]
        # Never splice overlapping symbols from two provider snapshots.
        overlap = set(raw.code) & set(more.code)
        skipped.append(dict(source=str(root), overlapping_symbols=sorted(overlap)))
        raw = pd.concat([raw, more.loc[~more.code.isin(overlap)]], ignore_index=True)
        inventory.extend(files)
        repeated += repeats
    if raw.empty:
        raise ValueError("No observations in window")
    run = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8]
    output = ROOT / "data/external/baostock_history" / run
    (output / "observations").mkdir(parents=True)
    (output / "prices").mkdir()
    files, prices, conflicts, rejected = [], [], [], []
    compared, matched = 0, 0
    cols = ["open", "high", "low", "close"]
    for code, group in raw.groupby("code", sort=True):
        symbol = code[3:]
        group = group.sort_values("date").reset_index(drop=True)
        try:
            validate(group)
        except ValueError as exc:
            rejected.append(dict(code=code, reason=str(exc)))
            continue
        frame = group[["date", *cols, "preclose", "volume", "amount", "tradestatus", "is_st"]].copy()
        frame.columns = ["trade_date", *cols, "preclose", "volume_shares_reported", "turnover_cny_reported",
                         "provider_trade_status", "provider_is_st"]
        frame["trade_date"] = frame.trade_date.dt.date
        frame["symbol"] = symbol
        frame["exchange"] = "SSE" if code.startswith("sh.") else "SZSE"
        active = frame[frame.provider_trade_status == 1].copy()
        if symbol in stock:
            local = stock[symbol]
            if sha(Path(local["output"])) != local["output_sha256"]:
                raise ValueError("Changed normalized daily file")
            bars = pq.read_table(local["output"], columns=["trade_date", *cols]).to_pandas()
            common = bars.merge(active, on="trade_date", validate="one_to_one", suffixes=("_local", ""))
            same = np.ones(len(common), dtype=bool)
            for k in cols:
                same &= common[k].to_numpy(dtype="float32") == common[k+"_local"].to_numpy(dtype="float32")
            compared += len(common)
            matched += int(same.sum())
            if not same.all():
                conflicts.append(dict(symbol=symbol, dates=common.trade_date[~same].astype(str).tolist()))
        target = output / "observations" / f"{code}_observations.parquet"
        pq.write_table(pa.Table.from_pandas(frame, preserve_index=False), target, compression="zstd")
        files.append(dict(symbol=symbol, path=str(target), rows=len(frame), sha256=sha(target)))
        if active.empty:
            continue
        target = output / "prices" / f"{symbol}_daily.parquet"
        pq.write_table(pa.Table.from_pandas(active, preserve_index=False), target, compression="zstd")
        prices.append(dict(symbol=symbol, output=str(target), output_sha256=sha(target), rows=len(active)))
    if not prices:
        raise ValueError("No usable prices")
    manifest = dict(run_id=run, output=str(output), source="lab daily partitions", start=start, as_of=end,
                    source_partitions=inventory, skipped=skipped, identical_repeats=repeated, source_manifest=str(stock_path),
                    source_manifest_sha256=sha(stock_path), backtest_ready=False, files=files, prices=prices,
                    rows=sum(r["rows"] for r in files), matched=matched, compared=compared,
                    local_price_conflicts=conflicts, rejected_symbols=rejected,
                    readiness_gaps=["sample_only", "provider_flags_not_verified", "no_historical_eligibility",
                                    "local_price_differences_not_repaired"])
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf8")
    print(output, len(files), manifest["rows"], matched, "/", compared, "rejected", len(rejected),
          "symbols with price differences", len(conflicts))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lab-root", default=ROOT, type=Path)
    parser.add_argument("--supplement", type=Path, action="append", default=[])
    parser.add_argument("--start", type=date.fromisoformat, default=date(2018, 1, 1))
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    args = parser.parse_args()
    import_data(args.lab_root, str(args.start), str(args.end), args.supplement)
