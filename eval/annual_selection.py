"""Export annual first-close selections for the Stock 2023–25 development comparison."""
import argparse
from pathlib import Path

from causal_research import features, select_targets
from hybrid_quant.market_inputs import load_raw, save
from hybrid_quant.research import digest, read

ROOT = Path(__file__).resolve().parents[1]
FIRST = {"2023": "2023-01-03", "2024": "2024-01-02", "2025": "2025-01-02"}


def select(root):
    raw, files, _ = load_raw(root, "2025-12-31")
    # The features at each close use only trailing observations. Each year's
    # selection receives exactly one cross section, with the same independent seed.
    frame = features(raw[raw.date <= FIRST["2025"]])
    result = {"stock_partitions": digest(sorted((item["sha256"], item["rows"]) for item in files)),
              "years": {}, "schema": "stock.selection.v1"}
    for year, day in FIRST.items():
        decisions, choices = select_targets(frame[frame.date == day], factor="size", seed=7)
        if list(decisions) != [day] or len(decisions[day]) != 10:
            raise ValueError("Unexpected selection " + day)
        result["years"][year] = dict(selection=choices[0], targets=decisions[day])
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--out", type=Path)
    mode.add_argument("--check", type=Path)
    args = parser.parse_args()
    selection = select(ROOT)
    if args.out:
        save(args.out, selection)
    elif selection != read(args.check):
        raise ValueError("Selection or stock partitions changed")
    print(digest(selection))
