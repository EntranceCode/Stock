"""Register the first-party charter evidence for the 600614 listing conflict.

Cninfo-hosted company charter states:
  A shares (4395万) listed on SSE 1992-08-28 (the official date);
  B shares (2500万) listed on SSE 1992-07-28.
This corroborates the official date and reveals an A/B dual-date mechanism,
but the provider's 1992-06-13 is not printed in the charter (it is close to the
1992-05-19 approval-to-issue date). No conflict closure is asserted.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
OUT = PROJECT / "data/external/listing_history_cninfo"


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    manifest = json.loads(
        (OUT / "20261202T103823Z_3d59db45/manifest.json").read_text(
            encoding="utf-8"))
    entry = next(f for f in manifest["files"]
                 if f["symbol"] == "600614" and "1451318400000" in f["path"])
    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    directory = OUT / run
    directory.mkdir(parents=True)
    payload = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "kind": "first_party_charter_listing_evidence",
        "symbol": "600614",
        "artifact": entry["path"], "artifact_sha256": entry["sha256"],
        "source_url": entry["url"],
        "evidence_quote": (
            "公司于1992年5月19日经中国人民银行上海市分行批准，首次向社会公众"
            "发行人民币普通股6895万股。其中，公司向境内投资人发行的以人民币"
            "认购的内资股为4395万股，于1992年8月28日在上海证券交易所上市；"
            "公司向境外投资人发行的以外币认购并且在境内上市的境内上市外资股"
            "为2500万股，于1992年7月28日在上海证券交易所上市"),
        "mapping": {
            "official_1992-08-28": "A-share listing (charter confirms)",
            "charter_1992-07-28": "B-share listing",
            "provider_1992-06-13": ("not printed in charter; near the "
                                    "1992-05-19 approval-to-issue date; "
                                    "unresolved"),
        },
        "conclusion": ("official A-share listing date corroborated by "
                       "first-party document; A/B dual-date mechanism "
                       "confirmed; provider date still unreconciled - "
                       "conflict stays open"),
        "gate_action": "unchanged", "backtest_ready": False,
    }
    path = directory / "listing_evidence.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    print(json.dumps({"output": str(path), "sha256": sha(path)},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
