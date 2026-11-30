"""Fetch first-party listing-history documents (exchange-hosted charters).

The 600555 charter hosted on SSE states both the B-share listing date
(1999-01-18) and the A-share additional issue date, corroborating the
definition-difference nature of the provider/official date conflict.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import requests

PROJECT = Path(__file__).resolve().parents[1]
OUT = PROJECT / "data/external/listing_charter_documents"
SOURCES = {
    "600555_maozhihua_charter_2005": (
        "https://static.sse.com.cn/disclosure/listedinfo/announcement/c/"
        "2005-05-28/600555_20050528_g.pdf",
        "SSE-hosted company charter: B shares listed 1999-01-18; "
        "A-share additional issue approved 2001-02-06"),
    "600555_maozhihua_2001_annual_report": (
        "https://www.sse.com.cn/disclosure/listedinfo/announcement/c/"
        "600555_2001_n.pdf",
        "SSE-hosted 2001 annual report (listing/issue history background)"),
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
        except Exception as exc:
            errors.append({"key": key, "url": url, "error": repr(exc)})
    manifest = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_kind": "exchange_hosted_first_party_company_documents",
        "purpose": "first-party corroboration of A/B dual listing dates",
        "gate_action": "unchanged", "backtest_ready": False,
        "files": files, "errors": errors,
    }
    path = directory / "manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    print(json.dumps({"output": str(directory), "files": len(files),
                      "errors": len(errors)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
