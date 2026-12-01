"""Register the manual review of the three material security-limit breaches.

All three are the same ETF (512070) across the 2024-09-24/26/27 market rally:
order quantities were fixed at the decision close while execution prices rose
sharply the next session. Evidence-only; no engine or gate change.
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
    source = OUT / "20261130T130156Z_9afcc14d/diagnosis.json"
    diagnosis = json.loads(source.read_text(encoding="utf-8"))
    material = []
    for inc in diagnosis["incidents"]:
        for v in inc["violations"]:
            limit = v.get("limit")
            if (v["constraint"] == "security_cap" and limit
                    and (v["actual"] - limit) > limit * 0.02):
                symbol = v["symbol"]
                orders = [o for o in inc["orders_executed_today"]
                          if o["symbol"] == symbol]
                fills = [f for f in inc["fills_today"]
                         if f["symbol"] == symbol]
                material.append({
                    "decision_date": inc["decision_date"],
                    "symbol": symbol,
                    "actual_weight": v["actual"], "limit": limit,
                    "approved_weight": inc["approved_weights"].get(symbol),
                    "orders": orders, "fills": fills,
                    "unexecutable_reductions": inc["unexecutable_reductions"],
                })
    if len(material) != 3 or {m["symbol"] for m in material} != {"512070"}:
        raise AssertionError("expected three 512070 incidents; source changed")

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    payload = {
        "run_id": str(run),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "kind": "material_breach_manual_review",
        "source_diagnosis": str(source), "source_sha256": sha(source),
        "incidents": material,
        "review": (
            "all three are 512070 during the 2024-09-24/27 market rally: "
            "order quantities were fixed at the decision close (0.599 / "
            "0.645 / 0.684) but execution prices rose next session "
            "(0.6053 / 0.6397 / 0.7096). The final sell of 10,900 shares "
            "still left weight 0.2115 > 0.20 because the price rose faster "
            "than the reduction. Engine freezes additions and submits "
            "successive sells; no fabricated fill, no data error, no "
            "unexecuted reduction recorded."),
        "classification": "price_drift_during_extreme_rally_not_engine_bug",
        "limitation": ("daily-open-plus-slippage execution cannot reconstruct "
                       "intraday liquidity/queues; fast markets can keep "
                       "actual weights above cap for several sessions"),
        "resolution": "registered as known model limitation; no engine change",
        "gate_action": "unchanged", "backtest_ready": False,
    }
    output = OUT / run
    output.mkdir(parents=True)
    path = output / "material_review.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    print(json.dumps({"output": str(path), "sha256": sha(path)},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
