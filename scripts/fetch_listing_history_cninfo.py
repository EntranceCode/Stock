"""Fetch first-party listing-history documents from Cninfo (no JS challenge).

Exchange-hosted SSE PDFs are behind an acw_sc__v2 challenge; the same
company announcements are mirrored by Cninfo, the CSRC-designated disclosure
site. Downloads are evidence-only, stored with sha256.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import requests

PROJECT = Path(__file__).resolve().parents[1]
OUT = PROJECT / "data/external/listing_history_cninfo"
SOURCES = {
    "600614_dingli_2013_annual_report": (
        "https://static.cninfo.com.cn/finalpage/2014-04-26/63927834.PDF",
        "CSRC-designated disclosure: 600614 company profile states 1992 "
        "listing and A/B share codes"),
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
        "source_kind": "csrc_designated_disclosure_company_announcements",
        "purpose": "first-party listing-history corroboration",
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
