"""Register the user-approved closure of the 600018 listing-date conflict.

The official listing announcement PDF (fetched with sha256, run
20261129T111948Z_a18a7534) confirms 上交所上字[2006]687号 approved the new
swap shares for trading on 2006-10-26, corroborating the definition-difference
resolution from reports/listing-conflict-resolution/20261118T125947Z_a2bd1cf4.
The official 2000-07-19 date stays authoritative; nothing else changes.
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
EVIDENCE_RUN = "20261129T111948Z_a18a7534"


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    resolution = json.loads(
        (PROJECT / "reports/listing-conflict-resolution" / RESOLUTION_RUN
         / "resolution.json").read_text(encoding="utf-8"))
    row = next(r for r in resolution["rows"] if r["symbol"] == "600018")
    evidence_dir = (PROJECT / "data/external/listing_official_documents"
                    / EVIDENCE_RUN)
    evidence_manifest = json.loads(
        (evidence_dir / "manifest.json").read_text(encoding="utf-8"))
    artifact = evidence_manifest["files"][0]

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    payload = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "kind": "conflict_closure_user_approved",
        "symbol": "600018",
        "closure": ("definition difference confirmed by first-party company "
                    "announcement; original exchange date stays authoritative"),
        "approved_by": "user decision (2026-11-29)",
        "resolution_run": RESOLUTION_RUN,
        "resolution_run_sha256": sha(
            PROJECT / "reports/listing-conflict-resolution" / RESOLUTION_RUN
            / "resolution.json"),
        "evidence_run": EVIDENCE_RUN,
        "evidence_artifact": artifact["path"],
        "evidence_artifact_sha256": artifact["sha256"],
        "evidence_quote": ("上交所上字[2006]687号文批准……2006年10月26日起上市"
                           "交易，股票简称为上港集团，股票代码为600018"),
        "classification_kept": row["classification"],
        "readiness_gaps_change": (
            "600018 no longer relies on "
            "'no_official_historical_relitisting_document_obtained'; the five "
            "remaining conflicts stay open unchanged"),
        "gate_action": "unchanged", "backtest_ready": False,
    }
    out = OUT / run
    out.mkdir(parents=True)
    path = out / "closure.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    print(json.dumps({"output": str(path), "sha256": sha(path)},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
