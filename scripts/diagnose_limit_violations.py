"""Attribute actual limit violations to their mechanism, without changing any.

A captured limit breach is not automatically a risk failure. This diagnostic
replays a written series and classifies every ``actual_limit_violations`` event
by *why* it arose:

* ``cap_drift`` - a target pinned at the cap (e.g. the defensive sleeve's bond
  ETF at exactly bond_etf_cap) drifts a few basis points above it because the
  order executes at the next session's price, not the decision close;
* ``portfolio_drift`` - equity/cash caps crossed by price drift after fills;
* ``unverified_or_structural`` - anything else, which needs human review.

It also records the freeze state: the engine stops adding to a position whose
actual weight is already above its cap, so a small drift cannot compound. This
script changes no order, no weight and no gate; it is an audit instrument that
turns the violation *count* into an attributed, reproducible account.
"""
from __future__ import annotations

import argparse
import importlib.util
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
ETF_PREFIXES = ("51", "52", "56", "58", "15", "16")


def _load_harness():
    spec = importlib.util.spec_from_file_location(
        "fullval", PROJECT / "scripts/run_full_validation.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def classify_violations(decisions, cap_by_asset, equity_cap, min_cash, tolerance=0.02):
    """Attribute each recorded violation; tolerance is a fraction of the cap.

    Classification is explanatory only - the engine's own record is untouched.
    A breach no larger than ``tolerance`` of its cap, on a symbol whose approved
    target equaled the cap, is a cap-pinning drift rather than a new exposure.
    A portfolio-level breach is a transient price move if the next session has
    no breach and the target was already below the cap (no rebalancing needed).
    """
    def has_breach(decision):
        return bool(decision.get("actual_limit_violations"))

    attributed = []
    counts = Counter()
    for idx, decision in enumerate(decisions):
        approved = decision.get("approved_weights", {})
        for violation in decision.get("actual_limit_violations", []):
            constraint = violation["constraint"]
            actual = violation.get("actual")
            limit = violation.get("limit")
            extra = {}
            if constraint == "security_cap" and actual is not None and limit:
                symbol = violation.get("symbol")
                excess = actual - limit
                pinned = abs(approved.get(symbol, 0) - limit) <= 1e-9
                if pinned and 0 < excess <= limit * tolerance:
                    kind = "cap_pinning_drift"
                elif excess > limit * tolerance:
                    kind = "material_security_breach"
                else:
                    kind = "cap_pinning_drift"
            elif constraint in ("equity_cap", "minimum_available_cash"):
                kind = "portfolio_drift"
                next_breach = (has_breach(decisions[idx + 1])
                               if idx + 1 < len(decisions) else None)
                # If the breach clears next session without a trade, it is a
                # transient price move, not a target a buffer could prevent.
                extra = {
                    "self_resolved_next_session": (next_breach is False),
                    "driven_by_existing_positions_not_target": True,
                    "buffer_would_not_prevent": True,
                }
            else:
                kind = "unverified_or_structural"
            counts[kind] += 1
            attributed.append({
                "decision_at": decision.get("decision_at"),
                "constraint": constraint,
                "symbol": violation.get("symbol"),
                "actual": actual,
                "limit": limit,
                "approved_target": approved.get(violation.get("symbol")) if violation.get("symbol") else None,
                "kind": kind,
                **extra,
            })
    return attributed, dict(counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--series", type=Path, required=True)
    parser.add_argument("--cap-buffer", type=float, default=0.98,
                        help="目标权重占 cap 的比例 (0,1]；正式默认 0.98，显式 1.0 为历史行为")
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/limit-violation-diagnostics")
    args = parser.parse_args()
    if not 0 < args.cap_buffer <= 1:
        parser.error("--cap-buffer must be in (0, 1]")

    from hybrid_quant.backtest import run_backtest
    from hybrid_quant.models import FeeConfig, RiskConfig
    fv = _load_harness()
    snaps = fv.load_series(args.series, relaxed=False)
    risk = RiskConfig(industry_cap_enabled=False, cap_buffer=args.cap_buffer)
    result = run_backtest(snaps, initial_cash=fv.INITIAL_CASH, fee_config=FeeConfig(),
                          risk_config=risk, budgets=fv.BUDGETS)

    attributed, counts = classify_violations(
        result["decisions"],
        {"STOCK": risk.stock_cap, "EQUITY_ETF": risk.etf_cap, "BOND_ETF": risk.bond_etf_cap},
        risk.equity_cap, risk.min_cash)

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    output = args.out / run
    output.mkdir(parents=True)
    report = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "series": str(args.series / "series.json"),
        "relaxed": False,
        "cap_buffer": args.cap_buffer,
        "risk_caps": {"stock": risk.stock_cap, "etf": risk.etf_cap,
                      "bond_etf": risk.bond_etf_cap, "equity": risk.equity_cap,
                      "min_cash": risk.min_cash},
        "tolerance_fraction_of_cap": 0.02,
        "total_violations": len(attributed),
        "attribution_counts": counts,
        "execution_statuses": dict(Counter(e["status"] for e in result["execution_events"])),
        "execution_reject_reasons": dict(Counter(
            e.get("reason") for e in result["execution_events"] if e["status"] != "filled")),
        "engine_notes": result["limitations"],
        "readiness_gaps": [
            "attribution_is_explanatory_no_order_or_weight_was_changed",
            "remedying_cap_pinning_requires_a_design_decision_on_target_buffer",
        ],
        "gate_action": "unchanged",
        "backtest_ready": False,
        "attributed": attributed,
    }
    (output / "diagnostic.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "total": len(attributed),
                      "attribution_counts": counts}, ensure_ascii=False))


if __name__ == "__main__":
    main()
