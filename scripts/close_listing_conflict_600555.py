"""Register the user-approved closure of the 600555 listing-date conflict.

The Cninfo-hosted 2005 charter (first-party PDF, sha256 stored) states in
Article 3 that B shares listed 1999-01-18 and A shares listed 2001-03-28,
matching the official and provider dates respectively. The original
definition-difference resolution is therefore confirmed. Official date stays
authoritative; no other conflict or gate is changed.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
OUT = PROJECT / "reports/listing-conflict-resolution"
RESOLUTION_RUN = "20261118T125947Z_a2bd1cf4"
UPGRADE_RUN = "20261130T104750Z_fee28b68"


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    resolution_path = (OUT / RESOLUTION_RUN / "resolution.json")
    resolution = json.loads(resolution_path.read_text(encoding="utf-8"))
    row = next(r for r in resolution["rows"] if r["symbol"] == "600555")
    upgrade_path = OUT / UPGRADE_RUN / "evidence_upgrade.json"
    upgrade = json.loads(upgrade_path.read_text(encoding="utf-8"))
    if not Path(upgrade["artifact_path"]).exists() or not upgrade["artifact_sha256"]:
        raise FileNotFoundError("upgraded charter evidence artifact missing")

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    payload = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "kind": "conflict_closure_user_approved",
        "symbol": "600555",
        "closure": ("A/B dual listing dates confirmed by first-party company "
                    "charter; definition difference, not a data error; "
                    "official exchange date stays authoritative"),
        "approved_by": "user decision (2026-11-30)",
        "resolution_run": RESOLUTION_RUN,
        "resolution_run_sha256": sha(resolution_path),
        "evidence_upgrade_run": UPGRADE_RUN,
        "evidence_upgrade_sha256": sha(upgrade_path),
        "evidence_artifact": upgrade["artifact_path"],
        "evidence_artifact_sha256": upgrade["artifact_sha256"],
        "evidence_quote": upgrade["evidence_quote"],
        "mapping": upgrade["mapping"],
        "classification_kept": row["classification"],
        "resolution_kept": row["resolution"],
        "readiness_gaps_change": (
            "600555 no longer relies on 'no official historical relisting "
            "document obtained'; the four remaining conflicts stay open "
            "(000003/000004/600614/600625)"),
        "gate_action": "unchanged",
        "backtest_ready": False,
    }
    output = OUT / run
    output.mkdir(parents=True)
    path = output / "closure.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    print(json.dumps({"output": str(path), "sha256": sha(path)},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
