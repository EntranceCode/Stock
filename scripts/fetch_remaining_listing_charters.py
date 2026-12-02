"""Fetch Cninfo-hosted charters for the two remaining listing-date conflicts.

600614 and 000004 have charter filings on Cninfo; their 'company profile'
articles may state a precise listing date (mirroring the 600555 success).
000003 and 600625 have no such filings. Evidence only; no gate/date change.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from datetime import datetime, timezone
from uuid import uuid4

import requests

PROJECT = Path(__file__).resolve().parents[1]
OUT = PROJECT / "data/external/listing_history_cninfo"
TARGETS = {"600614": "gssh0600614", "000004": "gssz0000004"}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main():
    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    directory = OUT / run
    (directory / "docs").mkdir(parents=True)
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (research evidence fetch)",
        "Referer": "https://www.cninfo.com.cn/",
        "X-Requested-With": "XMLHttpRequest",
    })
    files, errors = [], []
    for symbol, org in TARGETS.items():
        try:
            response = session.post(
                "https://www.cninfo.com.cn/new/hisAnnouncement/query",
                timeout=60, data={
                    "stock": f"{symbol},{org}", "searchkey": "章程", "secid": "",
                    "plate": "sh" if symbol.startswith("6") else "sz",
                    "category": "", "trade": "",
                    "seDate": "2004-01-01~2015-12-31", "sortName": "",
                    "sortType": "", "isHLtitle": "true", "pageNum": 1,
                    "pageSize": 10})
            response.raise_for_status()
            items = response.json().get("announcements") or []
            for item in items[:4]:
                url = "https://static.cninfo.com.cn/" + item["adjunctUrl"]
                pdf = session.get(url, timeout=60)
                pdf.raise_for_status()
                if not pdf.content[:1024].lstrip().startswith(b"%PDF"):
                    raise ValueError("not a PDF")
                path = directory / "docs" / (
                    f"{symbol}_{item['announcementTime']}_charter.pdf")
                path.write_bytes(pdf.content)
                files.append({"symbol": symbol, "url": url, "path": str(path),
                              "sha256": sha(pdf.content),
                              "bytes": len(pdf.content)})
        except Exception as exc:
            errors.append({"symbol": symbol, "error": repr(exc)})

    manifest = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_kind": "csrc_designated_disclosure_company_charters",
        "purpose": "first-party listing-date evidence for remaining conflicts",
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
