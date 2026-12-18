"""Repaired backtest entry; legacy future-filtered return panels are withdrawn."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = str(Path(__file__).resolve().parents[1])


def turnover_series(previous, current):
    return 0.5 * sum(abs(current.get(code, 0) - previous.get(code, 0)) for code in set(previous) | set(current))


def weights(codes):
    return {code: 1 / len(codes) for code in codes} if codes else {}


def eligible(*args, **kwargs):
    raise RuntimeError("旧的未来状态筛选面板已撤回。请运行 eval/run_causal.py；选股与成交必须分离。")


def build_panel(*args, **kwargs):
    return eligible()


def run_backtest(*args, **kwargs):
    return eligible()


def selfcheck():
    tests = Path(__file__).resolve().parents[1] / "verify"
    suite = unittest.defaultTestLoader.discover(str(tests), pattern="test_causal*.py")
    if suite.countTestCases() == 0:
        raise RuntimeError("Causal regression checks are missing")
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


def main():
    if "--selfcheck" in sys.argv[1:]:
        return selfcheck()
    from run_causal import main as run
    print("运行修复后的纯多头账户基线；旧分层多空结果待复核，不沿用旧绩效口径。")
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
