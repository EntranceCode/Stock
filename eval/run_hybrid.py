"""Run the Stock 2024 comparison from an existing snapshot or original evidence."""
import argparse
from pathlib import Path

from hybrid_quant.research import BASELINE, ETF_FEES, FUND, GROUPS, build, exposure, rotation, run_snapshot, simulate

PROJECT = Path(__file__).resolve().parents[1]


def run(root, history=None, funds=None, local_dates=None, *, snapshot=None, out=None):
    if snapshot is None:
        if not history or not funds:
            raise ValueError("Supply both --history and --funds to build a snapshot")
        snapshot = build(root, history, funds, root / "data/research", local_dates)
    elif any(value is not None for value in (history, funds, local_dates)):
        raise ValueError("Snapshot and source files are mutually exclusive")
    output = run_snapshot(snapshot, out or root / "reports/hybrid")
    print(output)
    print((output / "summary.json").read_text(encoding="utf-8"))
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--snapshot", type=Path)
    source.add_argument("--history", type=Path)
    parser.add_argument("--funds", type=Path)
    parser.add_argument("--local-dates", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if bool(args.history) != bool(args.funds) or (args.snapshot and args.local_dates):
        parser.error("Choose --snapshot or --history with --funds and optional --local-dates")
    run(PROJECT, args.history, args.funds, args.local_dates, snapshot=args.snapshot, out=args.out)
