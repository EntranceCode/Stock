"""Answer the missing-days question from enumerated evidence instead of a re-read."""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from typing import Mapping

DATASET = "session_gaps"


def recorded_dates(records):
    by_symbol, invalid = {}, []
    for item in records:
        if (not isinstance(item, dict) or not isinstance(item.get("symbol"), str) or not item["symbol"]
                or not isinstance(item.get("cause"), str) or not item["cause"].strip()
                or item["cause"].strip() in {"no_provider_observation", "active_provider_row_absent_from_series", "unverified"}
                or not isinstance(item.get("dates"), list) or not item["dates"]
                or not all(isinstance(d, str) and d for d in item["dates"])):
            invalid.append(item)
            continue
        by_symbol.setdefault(item["symbol"], set()).update(item["dates"])
    return by_symbol, invalid


def dependencies(registry):
    """Invalidate precomputed dates on any change to their registered inputs."""
    from . import readiness as gate

    sources = {}
    for name in (gate.STOCK_DATASET, *gate.CALENDAR_DATASETS, gate.METADATA_DATASET, "stock_status_reference"):
        path, _ = gate._manifest(registry, name)
        if path:
            sources[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return sources


def summarise(registry, dataset: str, daily_manifest: Mapping, recorded: list,
              stock_dataset: str):
    """(passed, detail, evidence) from the enumerated product, or None.

    The product is trusted only when it reconciles with the registered inventory:
    compare the source digests and the per-symbol and overall counts.
    A stale product forces a fresh enumeration.
    """
    if dataset != stock_dataset:
        return None
    from . import readiness as gate

    gap_path, gap_manifest = gate._manifest(registry, DATASET)
    if gap_path is None or not isinstance(gap_manifest, Mapping):
        return None
    if gap_manifest.get("source_hashes") != dependencies(registry):
        return None
    try:
        sources = {}
        for entry in gate._file_entries(gap_manifest):
            path = registry._inside(gate._entry_path(gap_path, entry))
            if path.name in sources or hashlib.sha256(path.read_bytes()).hexdigest() != entry.get("sha256"):
                return None
            sources[path.name] = (path, entry["rows"])
        summary, summary_count = sources["symbols.parquet"]
        gaps, gap_count = sources["gaps.parquet"]
        rows = gate._rows(summary, ("symbol", "expected_sessions", "bar_rows", "missing_count",
                                   "unexplained_count"))
        details = gate._rows(gaps, ("symbol", "trade_date", "cause", "unexplained")) if gap_count else []
        if len(rows) != summary_count or len(details) != gap_count:
            return None
        by_symbol = {str(row["symbol"]): row for row in rows}
        inventory = {str(entry["symbol"]): entry for entry in gate._file_entries(daily_manifest)}
    except (OSError, ValueError, KeyError, TypeError):
        return None

    expected_hash = hashlib.sha256(
        json.dumps(recorded, sort_keys=True, separators=(",", ":"), default=str
                   ).encode("utf-8")).hexdigest()
    if gap_manifest.get("session_gap_records_sha256") != expected_hash:
        # The artifact was built against different gap records, so its answer is
        # stale even if the inventory still matches.
        return None
    if len(by_symbol) != len(rows) or set(by_symbol) != set(inventory):
        return None
    known, incomplete = recorded_dates(recorded)
    counts, unexplained_counts, seen = Counter(), Counter(), set()
    for item in details:
        key = item["symbol"], item["trade_date"]
        halted = item["cause"] == "provider_halt_observation"
        if (key in seen or key[0] not in inventory or not key[1]
                or item["unexplained"] is not (not halted) or str(key[1]) in known.get(key[0], ())):
            return None
        seen.add(key)
        counts[key[0]] += 1
        unexplained_counts[key[0]] += int(not halted)
    if gap_count - sum(unexplained_counts.values()) != gap_manifest.get("provider_halts"):
        return None
    unexplained_total = 0
    missing_total, affected, unrecorded = 0, [], []
    for symbol in inventory:
        row = by_symbol[symbol]
        missing = int(row["missing_count"])
        unexplained = int(row["unexplained_count"])
        # A registered series may hold dates that were not scheduled sessions,
        # so bars + missing need not equal expected; the verdict only needs the
        # enumerated counts to be self-consistent and the symbol sets to match.
        if (missing < 0 or unexplained < 0 or unexplained > missing
                or row["bar_rows"] != inventory[symbol].get("rows")
                or unexplained != unexplained_counts[symbol] or counts[symbol] > missing
                or missing > counts[symbol] + len(known.get(symbol, ()))
                or missing > row["expected_sessions"]):
            return None
        if missing:
            missing_total += missing
            affected.append(symbol)
            unexplained_total += unexplained
            if unexplained:
                unrecorded.append(symbol)
    if (missing_total != gap_manifest.get("missing_sessions")
            or unexplained_total != gap_manifest.get("unexplained_sessions")):
        return None
    passed = not unrecorded and not incomplete
    names = ", ".join(sorted(set(unrecorded))[:6])
    detail = (str(missing_total) + " missing session(s) across " + str(len(affected))
              + " securities (from registered " + DATASET + " evidence); "
              + str(len(recorded)) + " session_gap record(s) registered; "
              + str(unexplained_total) + " unexplained session(s) across " + str(len(unrecorded)) + " securities (" + (names or "none") + "); "
              + str(len(incomplete)) + " record(s) lack symbol/dates/cause")
    return passed, detail, str(gap_path)
