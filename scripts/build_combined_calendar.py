"""Combine the independently verified SSE and SZSE calendars into one product.

The snapshot-series builder marks ``calendar_exchange_unverified:SZSE`` when
its calendar file covers only one exchange. Both exchange calendars are
registered as separate evidence products; stacking their rows preserving the
``exchange`` column removes the gap without inventing any session.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(PROJECT / ".deps/parquet"))

SOURCES = {
    "sse": PROJECT / "data/external/calendar/20261009T102739Z_8a620589/manifest.json",
    "szse": PROJECT / "data/external/calendar_szse/20261012T121628Z_5c189baf/manifest.json",
}
OUT = PROJECT / "data/external/combined_calendar"


def main():
    import pyarrow as pa
    import pyarrow.parquet as pq

    runs = {}
    tables = []
    for exchange, manifest_path in SOURCES.items():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        entry = manifest["files"][0]
        path = Path(entry["path"])
        table = pq.read_table(path)
        # Only the columns the series builder reads are shared; each source's
        # exchange-specific observation flag is dropped, never renamed/reused.
        tables.append(table.select(["calendar_date", "exchange", "is_scheduled_open"]))
        runs[exchange] = {"manifest": str(manifest_path), "path": str(path),
                          "sha256": entry.get("sha256"), "rows": table.num_rows}

    combined = pa.concat_tables(tables)
    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    directory = OUT / run
    directory.mkdir(parents=True)
    path = directory / "calendar.parquet"
    pq.write_table(combined, path)

    manifest = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_kind": "combined_official_exchange_calendars",
        "purpose": "both exchanges declared in one session calendar for the series builder",
        "sources": runs,
        "rows": combined.num_rows,
        "exchanges": sorted(set(combined["exchange"].to_pylist())),
        "gate_action": "unchanged", "backtest_ready": False,
    }
    manifest_path = directory / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                             encoding="utf-8")
    print(json.dumps({"output": str(manifest_path),
                      "rows": combined.num_rows,
                      "exchanges": manifest["exchanges"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
