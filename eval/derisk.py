"""Old return-scaling grid withdrawn pending event-ledger revalidation.

Multiplying a precomputed net-return series by an exposure is not an order,
cash, fee, or blocked-exit simulation. Historical reports remain archived.
"""


def simulate(*args, **kwargs):
    raise RuntimeError("旧回撤网格已撤回：使用 eval/run_causal.py 验收账户后再扩展组合风控，不再缩放旧净收益序列。")


def run_ext(*args, **kwargs):
    return simulate()


def run_main(*args, **kwargs):
    return simulate()


def main():
    print("旧回撤网格结论待复核。请先运行 python eval/run_causal.py；未重生成可持有/不可持有结论。")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
