"""Quarantine local OHLC only. Keep all candidate data outside data/raw."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
FIELDS = ["open", "high", "low", "close"]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stage(folder, local):
    index = json.loads(local.read_bytes())["observed"]
    cache = set()
    inputs = {}
    for file in sorted((ROOT / "data/raw/year=2024").glob("part-*.parquet")):
        inputs[file.name] = digest(file)
        cache.update((r["code"], str(r["date"])) for r in pq.ParquetFile(file).read(columns=["code", "date"]).to_pylist())
    if not cache or len(index) != 242:
        raise ValueError("Expected the 2024 market cache and complete local date index")
    missing = defaultdict(set)
    for day, codes in index.items():
        for code in set(codes):
            if (code, day) not in cache:
                missing[code].add(day)
    output = ROOT / "data/local_candidates" / uuid4().hex[:12]
    output.mkdir(parents=True)
    total = rejected = 0
    schema = pa.schema([("code", pa.string()), ("date", pa.string())] + [(k, pa.float64()) for k in FIELDS])
    sources = {}
    path = output / "ohlc.parquet"
    with pq.ParquetWriter(path, schema, compression="zstd") as writer:
        buffer = []
        for code, wanted in sorted(missing.items()):
            source = folder / (code[3:] + "_daily.parquet")
            if source.resolve().parent != folder.resolve():
                raise ValueError("Unexpected local price path")
            sources[source.name] = digest(source)
            seen = set()
            for row in pq.ParquetFile(source).read(columns=["time", *FIELDS]).to_pylist():
                if not 1704067 <= row["time"] <= 1735689:
                    continue
                day = datetime.fromtimestamp(row["time"] * 1000, timezone.utc).date().isoformat()
                if day not in wanted:
                    continue
                if day in seen:
                    raise ValueError("Duplicate candidate")
                seen.add(day)
                prices = [row[k] for k in FIELDS]
                if (any(v is None or not math.isfinite(v) or v <= 0 for v in prices)
                        or min(prices) != row["low"] or max(prices) != row["high"]):
                    rejected += 1
                    continue
                buffer.append(dict(code=code, date=day, **{k: row[k] for k in FIELDS}))
                total += 1
            if seen != wanted or digest(source) != sources[source.name]:
                raise ValueError("Local source changed during staging")
            if len(buffer) >= 30000:
                writer.write_table(pa.Table.from_pylist(buffer, schema=schema))
                buffer.clear()
        if buffer:
            writer.write_table(pa.Table.from_pylist(buffer, schema=schema))
    if pq.ParquetFile(path).metadata.num_rows != total or total + rejected != sum(map(len, missing.values())):
        raise ValueError("Candidate count mismatch")
    result = dict(rows=total, rejected=rejected, symbols_with_gaps=len(missing), backtest_ready=False,
                  sha256=digest(path), local_index_sha256=digest(local), cache=inputs, sources=sources)
    (output / "manifest.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(output, total, rejected, len(missing), digest(path))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("local", type=Path)
    args = parser.parse_args()
    stage(args.folder, args.local)
