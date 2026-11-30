"""Register the root-cause analysis of 39 actual limit breaches (evidence-only).

Findings from the strict as-evidence replay:
  35/39 security_cap: 30 had approved_weight exactly equal to the 0.15 cap;
                     18 had no order for that symbol that day (stock-drift
                     only); max excess ~1.5% relative.
   4/39 equity_cap+min_cash: equity budget filled to the 0.80 cap; price drift
                     pushed equity to 0.83 and cash below the 0.05 floor.
This is a design-level "target equals cap with no buffer" interaction with
next-session price drift, not a fill-engine bug and not fabricated data.
No engine code, gate, or report is changed by this script.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
OUT = PROJECT / "reports/limit-violation-diagnostics"


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    sources = sorted(OUT.glob("*/diagnosis.json"))
    if not sources:
        raise FileNotFoundError("no limit-breach diagnosis found")
    diagnosis_path = sources[-1]
    diagnosis = json.loads(diagnosis_path.read_text(encoding="utf-8"))

    security = [v for inc in diagnosis["incidents"] for v in inc["violations"]
                if v["constraint"] == "security_cap"]
    at_cap = sum(1 for inc in diagnosis["incidents"]
                 for v in inc["violations"]
                 if v["constraint"] == "security_cap"
                 and inc["approved_weights"].get(v.get("symbol"), 0) >= v["limit"] - 1e-9)
    no_order = sum(1 for inc in diagnosis["incidents"]
                   for v in inc["violations"]
                   if v["constraint"] == "security_cap"
                   and not [o for o in inc["orders_executed_today"]
                            if o["symbol"] == v.get("symbol")])

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    payload = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "kind": "limit_breach_root_cause_registration",
        "diagnosis_run": diagnosis_path.parent.name,
        "diagnosis_sha256": sha(diagnosis_path),
        "violation_counts": diagnosis["by_constraint"],
        "security_cap_evidence": {
            "total": len(security),
            "approved_exactly_at_cap": at_cap,
            "no_order_for_symbol_that_day": no_order,
            "max_relative_excess": max(round((v["actual"] - v["limit"]) / v["limit"], 4)
                                       for v in security),
            "mechanism": ("risk target is approved at the cap with no buffer; "
                          "an unchanged holding then drifts above the cap when "
                          "the next-session price rises, so the independent "
                          "actual-holding observer flags a breach"),
        },
        "equity_cash_evidence": {
            "count": 4,
            "mechanism": ("equity budget approved at the 0.80 cap; price drift "
                          "raised equity to 0.83/0.805 and pushed cash below "
                          "the 0.05 floor; one blocked reduction per date"),
        },
        "root_cause_classification": ("design-level cap-at-target interaction "
                                      "with next-session price drift; not a "
                                      "fill-engine bug, not fabricated data"),
        "candidate_fixes_not_applied": [
            "introduce an explicit relative/absolute cap buffer in RiskConfig "
            "so approved targets stay below hard caps",
            "on a detected actual breach, force a reduction target on the next "
            "decision instead of only freezing additions",
            "plan orders with the cash floor as a first-class constraint at "
            "decision prices and again at execution prices",
        ],
        "policy": ("evidence_only; engine/gates/reports unchanged; fixes need "
                   "a separate user-approved change with tests"),
        "gate_action": "unchanged", "backtest_ready": False,
    }
    output = OUT / run
    output.mkdir(parents=True)
    path = output / "root_cause.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    print(json.dumps({"output": str(path), "sha256": sha(path),
                      "at_cap": at_cap, "no_order": no_order},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
