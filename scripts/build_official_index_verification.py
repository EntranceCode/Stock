"""Replace name-derived ETF tracking indices with the exchange's own index names.

A tracking index guessed from a fund name is not evidence. The SSE fund list
publishes each fund's benchmark index (INDEX_NAME); where it is present this
report records the official value as the replacement. A disagreement is kept
with both values instead of being silently reconciled. This script never
changes a security master: a builder must be explicitly handed this report.
"""
from __future__ import annotations

import argparse
import collections
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
GENERIC = ("交易型开放式指数证券投资基金", "开放式指数证券投资基金",
           "交易型开放式指数基金", "指数证券投资基金", "指数型证券投资基金",
           "ETF", "etf", "指数", "基金", "（", "）", "(", ")", " ", "　")
EMPTY_MARKERS = ("", "-", "--", "—")


def normalize(text) -> str:
    value = str(text or "").strip()
    for token in GENERIC:
        value = value.replace(token, "")
    return value.strip()


def replacement_index(value) -> str | None:
    text = str(value or "").strip()
    return None if text in EMPTY_MARKERS else text


def build_comparisons(evidence_files, official_rows):
    by_code = {str(row["FUND_CODE"]): row.get("INDEX_NAME") for row in official_rows}
    rows, counts = [], collections.Counter()
    for entry in evidence_files:
        symbol = str(entry["symbol"])
        derived = entry.get("tracking_index")
        official = replacement_index(by_code.get(symbol))
        if not derived:
            outcome = "no_derived_index"
        elif not official:
            outcome = "missing_official_index"
        elif normalize(derived) == normalize(official):
            outcome = "match"
        else:
            outcome = "mismatch"
        counts[outcome] += 1
        rows.append({
            "symbol": symbol,
            "registered_derived_index": derived,
            "official_index_name": official,
            "normalized_registered": normalize(derived),
            "normalized_official": normalize(official),
            "outcome": outcome,
            "replace_with_official": official is not None,
            "replacement_index": official,
        })
    return rows, dict(counts)


def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _latest(directory: Path) -> Path:
    runs = sorted(p for p in Path(directory).iterdir() if p.is_dir())
    if not runs:
        raise FileNotFoundError(f"no runs under {directory}")
    return runs[-1]


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--etf-evidence", type=Path, default=None)
    parser.add_argument("--sse-fund-list", type=Path, default=None)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/official-index-verification")
    args = parser.parse_args()

    evidence_dir = args.etf_evidence or _latest(PROJECT / "data/external/etf_evidence")
    evidence_path = evidence_dir / "manifest.json"
    official_dir = args.sse_fund_list or _latest(PROJECT / "data/external/sse_fund_list")
    official_manifest = _read_json(official_dir / "manifest.json")
    payload = _read_json(official_manifest["raw_path"])
    official_rows = (payload.get("pageHelp") or {}).get("data") or payload.get("result") or []
    evidence = _read_json(evidence_path)

    rows, counts = build_comparisons(evidence.get("files", []), official_rows)
    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True)
    report = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "etf_evidence_manifest": str(evidence_path),
        "etf_evidence_sha256": sha(evidence_path),
        "official_fund_list_manifest": str(official_dir / "manifest.json"),
        "official_raw_sha256": official_manifest["raw_sha256"],
        "symbols": len(rows),
        "outcome_counts": counts,
        "replacements_available": sum(1 for row in rows if row["replace_with_official"]),
        "readiness_gaps": [
            "only_sse_listed_funds_are_covered",
            "this_report_does_not_open_any_gate_or_change_any_bundle",
        ],
        "gate_action": "unchanged_until_explicitly_supplied_to_a_builder",
        "backtest_ready": False,
        "comparisons": rows,
    }
    (output / "verification.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "outcome_counts": counts,
                      "replacements": report["replacements_available"]},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
