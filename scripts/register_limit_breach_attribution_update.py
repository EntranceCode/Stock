"""Correct the preliminary breach note with the official attribution pipeline.

The repository already has diagnose_limit_violations.py (cap_drift /
portfolio_drift / material classification) and RiskConfig.cap_buffer. This
registration supersedes the preliminary note that called all 39 breaches drift:
official attribution is 32 cap_pinning + 4 portfolio + 3 material, and a 2%
cap buffer reduces the strict replay from 39 to 8 breaches (sealed OOS 13 -> 2)
without relaxing any evidence gate. Engine stays unchanged.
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
    official = OUT / "20261130T133516Z_29a28101/diagnostic.json"
    buffered = OUT / "20261130T134127Z_0d22e49c/diagnostic.json"
    strict_report = PROJECT / "reports/full-validation/20261130T120119Z_7962fb77.json"
    buffer_report = (PROJECT / "reports/full-validation/cap-buffer-098"
                     / "20261130T120119Z_7962fb77.json")
    for path in (official, buffered, strict_report, buffer_report):
        if not path.is_file():
            raise FileNotFoundError(path)

    d_official = json.loads(official.read_text(encoding="utf-8"))
    d_buffer = json.loads(buffered.read_text(encoding="utf-8"))
    r_strict = json.loads(strict_report.read_text(encoding="utf-8"))
    r_buffer = json.loads(buffer_report.read_text(encoding="utf-8"))

    if r_strict["time_split"]["full"]["actual_limit_violations"] != 39:
        raise AssertionError("strict baseline report changed; refusing to register")
    if r_buffer["gates"] != r_strict["gates"] or r_buffer["relaxation_scope"]:
        raise AssertionError("buffer run must keep strict gates")

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    payload = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "kind": "limit_breach_attribution_update",
        "supersedes": "20261130T130304Z_92aff350/root_cause.json (preliminary)",
        "correction": ("preliminary note called all 39 breaches design drift; "
                       "official attribution classifies 3 as material security "
                       "breaches needing review"),
        "official_diagnosis": {
            "run": official.parent.name, "sha256": sha(official),
            "cap_buffer": d_official["cap_buffer"],
            "attribution": d_official["attribution_counts"],
        },
        "buffer_2pct_diagnosis": {
            "run": buffered.parent.name, "sha256": sha(buffered),
            "cap_buffer": d_buffer["cap_buffer"],
            "attribution": d_buffer["attribution_counts"],
        },
        "validation_comparison": {
            "baseline": {"report": str(strict_report), "sha256": sha(strict_report),
                         "gates": r_strict["gates"],
                         "violations": r_strict["time_split"]["full"]["actual_limit_violations"],
                         "sealed_oos_violations": r_strict["time_split"]["sealed_oos_20"]["actual_limit_violations"]},
            "cap_buffer_0_98": {"report": str(buffer_report), "sha256": sha(buffer_report),
                                "gates": r_buffer["gates"],
                                "violations": r_buffer["time_split"]["full"]["actual_limit_violations"],
                                "sealed_oos_violations": r_buffer["time_split"]["sealed_oos_20"]["actual_limit_violations"]},
        },
        "conclusion": ("cap-at-target plus next-session price drift explains "
                       "most breaches; 3 remain material and unreconciled; "
                       "engine's existing cap_buffer=0.98 reduces but does not "
                       "eliminate breaches - it is a parameter-neighbourhood "
                       "run, NOT an evidence-gate relaxation or proof of "
                       "strategy effectiveness"),
        "policy": "evidence_only; engine unchanged; no gate or snapshot modified",
        "gate_action": "unchanged", "backtest_ready": False,
    }
    output = OUT / run
    output.mkdir(parents=True)
    path = output / "attribution_update.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    print(json.dumps({"output": str(path), "sha256": sha(path)},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
