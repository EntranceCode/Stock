"""Measure observed date coverage only. Never import prices or infer listing status."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import pyarrow.parquet as pq

def compare(folder, calendar):
    days = {x for x in json.loads(calendar.read_bytes())["sessions"] if x.startswith("2024-")}
    observed = defaultdict(set)
    invalid = []
    for path in sorted(folder.glob("*_daily.parquet")):
        if not re.fullmatch(r"(?:60|68|00|30)\d{4}_daily\.parquet", path.name):
            continue
        digits = path.name[:6]
        code = ("sh." if digits.startswith("6") else "sz.") + digits
        try:
            times = pq.ParquetFile(path).read(columns=["time"])["time"].to_pylist()
            # Local export has truncated epoch seconds / 1000. Validate the resulting dates.
            dates = [datetime.fromtimestamp(t * 1000, timezone.utc).date().isoformat()
                     for t in times if 1704067 <= t <= 1735689]
            dates = [d for d in dates if d.startswith("2024-")]
            if dates != sorted(set(dates)) or set(dates) - days:
                raise ValueError("Unexpected local dates")
        except (ValueError, OSError, TypeError, OverflowError):
            invalid.append(code)
            continue
        for day in dates:
            observed[day].add(code)
    if set(observed) != days:
        raise ValueError("Local observations do not cover the calendar")
    result = dict(scope="local_observations_only_not_listing_or_halt_evidence",
                  invalid=invalid, observed={day: sorted(observed[day]) for day in sorted(days)})
    dest = calendar.parent / "local_dates.json"
    with dest.open("x", encoding="utf-8") as handle:
        json.dump(result, handle)
    print(dest, len(days), len(invalid))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("calendar", type=Path)
    args = parser.parse_args()
    compare(args.folder, args.calendar)
