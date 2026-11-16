"""Capture the official SSE fund list, including exchange-published listing dates.

The registered ETF evidence carries listing dates from one provider only.
This captures the Shanghai Stock Exchange's own fund list as an independent
official source, preserving the raw response before any filtering. A captured
listing date is not accepted by itself; a separate build step must compare it
with the registered evidence before any security is treated as verified.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import requests

PROJECT = Path(__file__).resolve().parents[1]
URL = "https://query.sse.com.cn/commonQuery.do"
SQL_ID = "COMMON_JJZWZ_JJLB_L"
REFERER = "https://etf.sse.com.cn/fundlist"


def extract_rows(payload: dict) -> list:
    """Return the fund rows exactly as published, or fail on a changed shape."""
    helper = payload.get("pageHelp") or {}
    rows = helper.get("data") or payload.get("result")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Official fund list returned no rows")
    required = ("FUND_CODE", "LISTING_DATE")
    if any(not isinstance(row, dict) or any(key not in row for key in required)
           for row in rows):
        raise ValueError("Official fund list schema changed; refusing to guess")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "data/external/sse_fund_list")
    args = parser.parse_args()

    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0", "Referer": REFERER})
    response = session.get(URL, params={"sqlId": SQL_ID}, timeout=30)
    response.raise_for_status()
    payload = response.json()
    rows = extract_rows(payload)

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True, exist_ok=False)
    raw = output / "raw.json"
    raw.write_bytes(response.content)
    manifest = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "provider": "Shanghai Stock Exchange (official fund list)",
        "url": response.url,
        "sql_id": SQL_ID,
        "referer": REFERER,
        "raw_path": str(raw),
        "raw_sha256": hashlib.sha256(raw.read_bytes()).hexdigest(),
        "rows": len(rows),
        "columns": sorted(rows[0].keys()),
        "readiness_gaps": ["captured_listing_dates_unverified_until_cross_check",
                           "shenzhen_listed_funds_not_covered_by_this_source"],
        "backtest_ready": False,
    }
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "rows": len(rows)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
