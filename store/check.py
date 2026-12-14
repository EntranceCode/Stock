"""Versioned cache-consistency checks; failing gates return a nonzero exit."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq


def assess(frame):
    required = {"code", "date", "open", "high", "low", "close", "volume", "amount", "tradestatus", "adj_ratio", "limit_up", "limit_down"}
    if required - set(frame):
        raise ValueError(f"Missing quality-check columns: {sorted(required - set(frame))}")
    stock = frame["code"].str.match(r"^(sh\.(60|68)|sz\.(00|30))\d{4}$").fillna(False)
    data = frame.loc[stock].sort_values(["code", "date"]).reset_index(drop=True).copy()
    duplicate = data.duplicated(["code", "date"], keep=False)
    for column in required - {"code", "date"}:
        data[column] = pd.to_numeric(data[column], errors="coerce")
    ratio = data["adj_ratio"]
    invalid_ratio = ~np.isfinite(ratio) | (ratio <= 0)
    neg = data.groupby("code")["adj_ratio"].diff() < -1e-6
    prices = data[["open", "high", "low", "close"]]
    invalid_price = (~np.isfinite(prices).all(axis=1) | (prices <= 0).any(axis=1)
                     | (data["high"] < prices.max(axis=1)) | (data["low"] > prices.min(axis=1)))
    volume = data[["volume", "amount"]]
    invalid_volume = ~np.isfinite(volume).all(axis=1) | (volume < 0).any(axis=1)
    active_bad = (data["tradestatus"] == 1) & (invalid_price | invalid_volume)
    missing_status = ~data["tradestatus"].isin([0, 1])
    missing_band = (data["tradestatus"] == 1) & (~np.isfinite(data[["limit_up", "limit_down"]]).all(axis=1))
    violation = ((data["high"] > data["limit_up"] + .011) | (data["low"] < data["limit_down"] - .011))
    bad = []
    for reason, mask in (("invalid_adjustment", invalid_ratio), ("adj_ratio_neg_jump", neg),
                         ("invalid_active_bar", active_bad), ("unknown_status", missing_status),
                         ("duplicate_observation", duplicate), ("missing_cached_band", missing_band), ("limit_band_violation", violation)):
        rows = data.loc[mask, ["code", "date"]].copy()
        rows["reason"] = reason
        bad.append(rows)
    report = {"input_rows": len(frame), "input_codes": int(frame["code"].nunique()),
              "excluded_non_stock_rows": int((~stock).sum()), "rows": len(data), "codes": int(data["code"].nunique()), "backtest_ready": False,
              "scope": "cached_field_consistency_not_exchange_rule_or_vintage_verification",
              "invalid_adjustment_rows": int(invalid_ratio.sum()), "negative_ratio_rows": int(neg.sum()),
              "invalid_active_rows": int(active_bad.sum()), "unknown_status_rows": int(missing_status.sum()),
              "duplicate_rows": int(duplicate.sum()), "missing_band_rows": int(missing_band.sum()),
              "cached_band_violation_rows": int(violation.sum())}
    report["checks_pass"] = bool(len(data) and not (invalid_ratio.any() or active_bad.any() or missing_status.any() or duplicate.any() or missing_band.any())
                                and data.loc[neg, "code"].nunique() / max(data["code"].nunique(), 1) <= .05
                                and violation.sum() / len(data) <= .005)
    return report, pd.concat(bad, ignore_index=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    root = args.root.resolve()
    paths = sorted((root / "data/raw").glob("year=*/part-*.parquet"))
    if not paths:
        raise ValueError("No raw partitions")
    frame = pd.concat([pq.ParquetFile(path).read().to_pandas() for path in paths], ignore_index=True)
    report, bad = assess(frame)
    output = root / "reports/quality" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    output.mkdir(parents=True, exist_ok=False)
    bad["date"] = pd.to_datetime(bad["date"]).dt.date
    pq.write_table(pa.Table.from_pandas(bad, preserve_index=False), output / "bad_returns.parquet", compression="zstd")
    digest = hashlib.sha256((output / "bad_returns.parquet").read_bytes()).hexdigest()
    report.update(evaluated_at=datetime.now(timezone.utc).isoformat(), bad_returns={"path": str(output / "bad_returns.parquet"), "sha256": digest},
                  source_files=[{"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()} for path in paths])
    (output / "audit.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (output.parent / "latest.json").write_text(json.dumps(report["bad_returns"], indent=2), encoding="utf-8")
    print(json.dumps({"report": str(output / "audit.json"), "checks_pass": report["checks_pass"], "backtest_ready": False}))
    return 0 if report["checks_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
