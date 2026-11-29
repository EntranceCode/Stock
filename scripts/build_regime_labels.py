"""Build a mechanical market-regime label from a local index series.

User decision (2026-11-29, option b): the regime label is derived locally from
the fetched SSE Composite daily closes. It is a self-made convention, NOT an
externally verified regime source, and every report carrying it must say so.

Method (deliberately simple and fully stated):
  MA250      = trailing 250-session mean of the close (fewer sessions -> null)
  MA20       = trailing 20-session mean of the close
  bull       = close > MA250 and MA20 > MA250
  bear       = close < MA250 and MA20 < MA250
  sideways   = everything else
Purity: the classifier is a pure function over (date, close) pairs; tests pin
its behaviour. Nothing here feeds or changes any gate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import sys
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
sys.path.append(str(PROJECT / ".deps/parquet"))

MA_LONG, MA_SHORT = 250, 20


def classify_series(rows):
    """rows: list of dicts with 'date' and 'close' (float). Returns labels."""
    closes = [r["close"] for r in rows]
    labels = []
    for i, row in enumerate(rows):
        if i + 1 < MA_LONG:
            labels.append({"date": row["date"], "regime": None,
                           "close": row["close"]})
            continue
        ma_long = sum(closes[i + 1 - MA_LONG:i + 1]) / MA_LONG
        ma_short = sum(closes[i + 1 - MA_SHORT:i + 1]) / MA_SHORT
        if row["close"] > ma_long and ma_short > ma_long:
            regime = "bull"
        elif row["close"] < ma_long and ma_short < ma_long:
            regime = "bear"
        else:
            regime = "sideways"
        labels.append({"date": row["date"], "regime": regime,
                       "close": row["close"]})
    return labels


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index-manifest", type=Path, required=True)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/regime-labels")
    args = parser.parse_args()

    manifest = json.loads(args.index_manifest.read_text(encoding="utf-8"))
    if manifest.get("source_kind") != "public_market_aggregate_daily_bars":
        raise ValueError("expected an index_history manifest")
    entry = manifest["files"][0]
    rows = json.loads(Path(entry["path"]).read_text(encoding="utf-8"))
    series = [{"date": r["date"], "close": float(r["close"])} for r in rows]

    labels = classify_series(series)
    counts = {}
    for label in labels:
        counts[label["regime"] or "warmup_null"] = counts.get(
            label["regime"] or "warmup_null", 0) + 1

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True)
    payload = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "kind": "locally_built_mechanical_regime_label",
        "disclaimer": ("self-made convention from the SSE Composite index "
                       "closes; NOT an externally verified regime source; "
                       "method stated in 'method'"),
        "method": {"ma_long": MA_LONG, "ma_short": MA_SHORT,
                   "bull": "close>MA250 and MA20>MA250",
                   "bear": "close<MA250 and MA20<MA250",
                   "sideways": "otherwise",
                   "warmup": "first MA_LONG-1 sessions carry regime=null"},
        "index_source": {"run": str(args.index_manifest),
                         "sha256": entry["sha256"],
                         "code": entry["code"], "rows": entry["rows"]},
        "gate_action": "unchanged", "backtest_ready": False,
        "regime_session_counts": counts,
        "labels": labels,
    }
    path = output / "regime_labels.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                    encoding="utf-8")
    print(json.dumps({"output": str(path), "sessions": len(labels),
                      "counts": counts}, ensure_ascii=False))


if __name__ == "__main__":
    main()
