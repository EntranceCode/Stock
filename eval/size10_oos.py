"""Annual price-factor ledger entry. Previously viewed data is not fresh OOS."""
from __future__ import annotations

import sys


def pick(*args, **kwargs):
    raise RuntimeError("旧 next_open/r_hold 选股接口已撤回，使用 causal_research.select_targets。")


def build(*args, **kwargs):
    return pick()


def run(*args, **kwargs):
    return pick()


def main():
    from run_causal import main as run_ledger
    print("冻结后历史重算，不称独立样本外；历史行业未核验，行业约束未应用。")
    return run_ledger()


if __name__ == "__main__":
    raise SystemExit(main())
