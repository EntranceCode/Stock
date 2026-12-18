"""Capture public BaoStock security metadata and inventory the provider's ETF candidates."""
import argparse
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import socket
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq

PROJECT = Path(__file__).resolve().parents[1]


def capture():
    import baostock as bs

    socket.setdefaulttimeout(60)
    if bs.login().error_code != "0":
        raise RuntimeError("BaoStock login failed")
    try:
        result = bs.query_stock_basic()
        rows = []
        while result.error_code == "0" and result.next():
            rows.append(result.get_row_data())
        if result.error_code != "0" or not rows:
            raise ValueError("Incomplete security list")
        return dict(provider="BaoStock", client_version=bs.__version__, query="query_stock_basic()",
                    retrieved_at=datetime.now(timezone.utc).isoformat(), fields=result.fields, rows=rows)
    finally:
        bs.logout()


def records(source):
    if source["fields"] != ["code", "code_name", "ipoDate", "outDate", "type", "status"]:
        raise ValueError("Unexpected security list schema")
    result = {}
    for code, name, listed, out, kind, status in source["rows"]:
        if kind != "5":
            continue
        if (code in result or not re.fullmatch(r"(sh|sz)\.\d{6}", code) or not name
                or not listed or (out and date.fromisoformat(out) < date.fromisoformat(listed))):
            raise ValueError(f"Conflicting ETF record: {code}")
        result[code] = dict(code=code, symbol=code[:2] + code[3:], code_name=name,
                            ipo_date=date.fromisoformat(listed).isoformat(),
                            out_date=date.fromisoformat(out).isoformat() if out else None, status=status)
    if not result:
        raise ValueError("No ETF candidates")
    return list(result.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="Reprocess the retained query_stock_basic.json")
    args = parser.parse_args()
    run = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8]
    output = PROJECT / "data/external/etf_universe" / run
    body = args.source.read_bytes() if args.source else json.dumps(capture(), ensure_ascii=False).encode()
    source = json.loads(body)
    rows = records(source)
    output.mkdir(parents=True)
    raw = output / "query_stock_basic.json"
    raw.write_bytes(body)
    path = output / "etf_universe.parquet"
    pq.write_table(pa.Table.from_pylist(rows), path, compression="zstd")
    files = [dict(path=str(p), rows=n, sha256=hashlib.sha256(p.read_bytes()).hexdigest())
             for p, n in ((raw, len(source["rows"])), (path, len(rows)))]
    manifest = dict(run_id=run, output=str(output), files=files, rows=len(rows), provider=source["provider"],
                    retrieved_at=source["retrieved_at"], backtest_ready=False,
                    readiness_gaps=["provider_type_5_candidates_only", "historical_listing_intervals_unverified"])
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(output, len(rows))


if __name__ == "__main__":
    main()
