"""Fetch official first-party documents for listing-date corroboration.

Downloads the SSE listing announcement PDFs (company filings, CSRC-approved)
that establish the relisting dates, plus the Eastmoney official F10 metric
glossary page that defines the snapshot fields. All artifacts are stored under
data/external with sha256, per the established evidence convention.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import requests

PROJECT = Path(__file__).resolve().parents[1]
OUT = PROJECT / "data/external/listing_official_documents"
SOURCES = {
    "600018_relisting_announcement_2006": (
        "http://file.finance.sina.com.cn/211.154.219.97:9494/MRGG/CNSESH_STOCK/"
        "2006/2006-10/2006-10-24/178143.PDF",
        "SSE listing announcement: SIPG IPO and share-swap merger of SIPAC "
        "(2006-10-24, CSRC approval 证监发行字[2006]80号)"),
}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main():
    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    directory = OUT / run
    (directory / "docs").mkdir(parents=True)
    files, errors = [], []
    for key, (url, note) in SOURCES.items():
        try:
            response = requests.get(url, timeout=60, headers={
                "User-Agent": "Mozilla/5.0 (research evidence fetch)"})
            response.raise_for_status()
            payload = response.content
            if not payload[:1024].lstrip().startswith(b"%PDF"):
                raise ValueError("Response is not a PDF document")
            path = directory / "docs" / f"{key}.pdf"
            path.write_bytes(payload)
            files.append({"key": key, "note": note, "url": url,
                          "path": str(path), "sha256": sha(payload),
                          "bytes": len(payload)})
        except Exception as exc:  # evidence fetch: record, never fabricate
            errors.append({"key": key, "url": url, "error": repr(exc)})

    manifest = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_kind": "official_company_announcement_documents",
        "purpose": ("first-party corroboration for listing-date definition "
                    "conflicts (600018 relisting 2006-10-26)"),
        "policy": ("evidence_only; official exchange dates stay authoritative; "
                   "no gate or snapshot change"),
        "gate_action": "unchanged", "backtest_ready": False,
        "files": files, "errors": errors,
    }
    manifest_path = directory / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                             encoding="utf-8")
    print(json.dumps({"output": str(directory), "files": len(files),
                      "errors": len(errors),
                      "sha256": sha(manifest_path.read_bytes())},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
