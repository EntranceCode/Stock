"""Descriptive diagnostics for the locally-built regime label.

User directive (2026-11-30): complete all outstanding to-dos. Performance
comparisons by regime are NOT performed - there is no strategy ledger in this
repository (§10.2/§10.3), and presenting index returns as strategy performance
would be misleading. This script only characterizes the label itself:
episode durations, transition counts, and index-level return distributions
inside each regime, with an explicit disclaimer.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
STATES = ("bull", "bear", "sideways")


def diagnostics(labels):
    """labels: list of {date, regime, close}; returns pure descriptive stats."""
    episodes = []
    transitions = {f"{a}->{b}": 0 for a in STATES for b in STATES}
    last = None
    for item in labels:
        regime = item["regime"]
        if regime is None:
            last = None
            continue
        if regime == last:
            episodes[-1]["sessions"] += 1
        else:
            if last is not None:
                transitions[f"{last}->{regime}"] += 1
            episodes.append({"regime": regime, "sessions": 1,
                             "start": item["date"]})
            last = regime

    daily = {}
    for i in range(1, len(labels)):
        prev, curr = labels[i - 1], labels[i]
        regime = curr["regime"]
        if regime is None or prev["close"] <= 0:
            continue
        daily.setdefault(regime, []).append(
            curr["close"] / prev["close"] - 1.0)

    summary = {}
    for state in STATES:
        durations = [e["sessions"] for e in episodes if e["regime"] == state]
        returns = daily.get(state, [])
        summary[state] = {
            "episodes": len(durations),
            "total_sessions": sum(durations),
            "max_episode_sessions": max(durations) if durations else 0,
            "index_daily_return_count": len(returns),
            "index_daily_return_mean": (
                sum(returns) / len(returns) if returns else None),
        }
    return {"episodes": episodes, "transitions": transitions,
            "state_summary": summary}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/regime-diagnostics")
    args = parser.parse_args()

    payload = json.loads(args.labels.read_text(encoding="utf-8"))
    if payload.get("kind") != "locally_built_mechanical_regime_label":
        raise ValueError("regime label run required")
    stats = diagnostics(payload["labels"])

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True)
    result = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "kind": "regime_label_descriptive_diagnostics",
        "disclaimer": ("describes the self-made label and index-level returns "
                       "only; NOT strategy performance; no strategy ledger "
                       "exists in this repository"),
        "source_label_run": str(args.labels),
        "gate_action": "unchanged", "backtest_ready": False,
        **stats,
    }
    path = output / "diagnostics.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=1),
                    encoding="utf-8")
    print(json.dumps({"output": str(path),
                      "state_summary": stats["state_summary"]},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
