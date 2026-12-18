"""Read-only overlap audit. No volume conversion, price replacement or inferred statuses."""
import argparse
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import json
import math
from uuid import uuid4

import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
FIELDS = ["open", "high", "low", "close"]


def audit(folder, history, local):
    index = json.loads(local.read_bytes())["observed"]
    snapshots = json.loads(history.read_bytes())["snapshots"]
    by_code = {}
    cache = {}
    for file in sorted((ROOT / "data/raw/year=2024").glob("part-*.parquet")):
        for r in pq.ParquetFile(file).read(columns=["code", "date", "tradestatus", *FIELDS]).to_pylist():
            code, day = r["code"], str(r["date"])
            if not code.startswith(("sh.60", "sh.68", "sz.00", "sz.30")):
                continue
            if code in cache.setdefault(day, set()):
                raise ValueError("Duplicate cached bar")
            cache[day].add(code)
            if r["tradestatus"] == 1:
                by_code.setdefault(code, {})[day] = r
    counts = Counter()
    examples = []
    for code, original in sorted(by_code.items()):
        path = folder / (code[3:] + "_daily.parquet")
        if not path.exists():
            continue
        for r in pq.ParquetFile(path).read(columns=["time", *FIELDS]).to_pylist():
            if not 1704067 <= r["time"] <= 1735689:
                continue
            day = datetime.fromtimestamp(r["time"] * 1000, timezone.utc).date().isoformat()
            if day not in original or code not in index.get(day, []):
                continue
            counts["common_active"] += 1
            bad = [k for k in FIELDS if any(v is None or not math.isfinite(v) or v <= 0
                                           for v in (r[k], original[day][k])) or abs(r[k]-original[day][k]) > .0001]
            if bad:
                counts["disputed_bars"] += 1
                for field in bad:
                    counts["disputed_" + field] += 1
                if len(examples) < 10:
                    examples.append(dict(code=code, day=day, fields=bad))
    if not counts["common_active"]:
        raise ValueError("No comparable active observations")
    gaps = {}
    for day, roster in snapshots.items():
        missing = set(roster) - cache[day]
        gaps[day] = dict(roster=len(roster), cache=len(cache[day]), local_only=len(missing & set(index[day])),
                         absent_from_both=len(missing-set(index[day])))
    result = dict(year=2024, tolerance=.0001, counts=dict(counts), examples=examples,
                  snapshot_coverage=gaps, imported_rows=0)
    output = ROOT / "reports/local_overlap" / uuid4().hex[:12]
    output.mkdir(parents=True)
    (output / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(output, counts, gaps)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("folder", "history", "local"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    audit(args.folder, args.history, args.local)
