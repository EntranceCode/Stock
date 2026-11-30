"""Upgrade 600555 evidence from search-index excerpt to stored first-party PDF.

The Cninfo-hosted charter (2005-05, sha256 stored) states in Article 3:
  - B shares (110,000,000) listed on SSE 1999-01-18  -> official listing date
  - A shares (81,000,000) listed on SSE 2001-03-28  -> provider listing date
This closes the A/B dual-date definition difference with a first-party
document. No gate, snapshot or classification is changed by this script.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
OUT = PROJECT / "reports/listing-conflict-resolution"


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    manifest = json.loads(
        (PROJECT / "data/external/listing_history_cninfo"
         / "20261130T104738Z_8ba7c188/manifest.json").read_text(
             encoding="utf-8"))
    artifact = manifest["files"][0]

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    payload = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "kind": "first_party_evidence_upgrade",
        "symbol": "600555",
        "prior_tier": "search_index_excerpt_of_primary_document",
        "new_tier": "stored_first_party_pdf",
        "artifact_path": artifact["path"],
        "artifact_sha256": artifact["sha256"],
        "source_url": artifact["url"],
        "cninfo_org_id": manifest["org_id"],
        "evidence_quote": (
            "境内上市外资股为11000万股,于1999年1月18日在上海证券交易所上市。"
            "公司于2001年二月六日经证监公司字[2001]26号文批准，向社会公开发行"
            "人民币普通股8100万股，于2001年3月28日在上海证券交易所上市"),
        "mapping": {
            "official_listing_date_1999-01-18": "B-share listing",
            "provider_listing_date_2001-03-28": "A-share listing",
        },
        "conclusion": ("A/B dual-date definition difference confirmed by "
                       "first-party document; closure candidate for user "
                       "approval, mirroring the 600018 closure procedure"),
        "gate_action": "unchanged", "backtest_ready": False,
        "resolution_change": "none until user approval",
    }
    output = OUT / run
    output.mkdir(parents=True)
    path = output / "evidence_upgrade.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    print(json.dumps({"output": str(path), "sha256": sha(path)},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
