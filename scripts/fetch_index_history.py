"""Fetch index daily bars from BaoStock for mechanical regime labelling.

The local stock_daily universe deliberately contains no index codes, so a
separate staging root keeps the registered equity data purely primary-provider.
Indices fetched here (sh.000001 SSE Composite) are market-level aggregates,
not tradable securities: they are inputs to a locally-built regime label, not
an asset universe.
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
sys.path.append(str(PROJECT / ".deps/baostock"))

INDEXES = {"sh.000001": "上证综合指数"}
FIELDS = "date,code,open,high,low,close,volume,amount"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default="2017-01-01")
    parser.add_argument("--end", default="2026-11-28")
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "data/external/index_history")
    args = parser.parse_args()

    import baostock as bs

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    directory = args.out / run
    directory.mkdir(parents=True)

    login = bs.login()
    if str(login.error_code) not in ("0", " 0"):
        raise SystemExit(f"baostock login failed: {login.error_msg}")
    files, errors = [], []
    try:
        for code, name in INDEXES.items():
            result = bs.query_history_k_data_plus(
                code, FIELDS, start_date=args.start, end_date=args.end,
                frequency="d", adjustflag="3")
            rows = []
            while result.error_code == "0" and result.next():
                rows.append(dict(zip(FIELDS.split(","), result.get_row_data())))
            if result.error_code != "0":
                errors.append({"code": code, "error": result.error_msg})
                continue
            path = directory / f"{code.replace('.', '_')}.json"
            payload = json.dumps(rows, ensure_ascii=False, indent=1).encode("utf-8")
            path.write_bytes(payload)
            files.append({"code": code, "name": name, "path": str(path),
                          "sha256": sha(payload), "rows": len(rows),
                          "window": [args.start, args.end]})
    finally:
        bs.logout()

    manifest = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_kind": "public_market_aggregate_daily_bars",
        "purpose": ("input for a locally-built mechanical regime label; not "
                    "tradable securities, not part of the asset universe"),
        "gate_action": "unchanged", "backtest_ready": False,
        "files": files, "errors": errors,
    }
    manifest_path = directory / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                             encoding="utf-8")
    print(json.dumps({"output": str(directory), "files": len(files),
                      "errors": len(errors),
                      "rows": [f["rows"] for f in files]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
