"""Query Cninfo for 600555 historical charters/listing announcements.

Cninfo is the CSRC-designated disclosure mirror; unlike the SSE static server
it has no acw_sc__v2 challenge. The charter states the B-share listing date
(1999-01-18) and the A-share additional issue, corroborating the dual-date
definition difference. Evidence only; no gate change.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import requests

PROJECT = Path(__file__).resolve().parents[1]
QUERY = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
OUT = PROJECT / "data/external/listing_history_cninfo"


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
    # The SSE directory path returns 404; the query endpoint resolves orgId
    # directly, so no directory dependency is required.
    response = session.post(
        QUERY, timeout=60, data={
            "stock": "600555,gssh0600555",
            "searchkey": "章程",
            "secid": "", "plate": "sh", "category": "", "trade": "",
            "seDate": "2004-01-01~2007-12-31",
            "sortName": "", "sortType": "", "isHLtitle": "true",
            "pageNum": 1, "pageSize": 30,
        })
    response.raise_for_status()
    result = response.json()
    announcements = result.get("announcements") or []
    org_id = announcements[0].get("orgId") if announcements else None

    files, errors = [], []
    for item in announcements[:5]:
        url = "https://static.cninfo.com.cn/" + item["adjunctUrl"]
        try:
            pdf = session.get(url, timeout=60)
            pdf.raise_for_status()
            if not pdf.content[:1024].lstrip().startswith(b"%PDF"):
                raise ValueError("Response is not a PDF document")
            path = directory / "docs" / (
                f"600555_{item.get('announcementTime')}_charter.pdf")
            path.write_bytes(pdf.content)
            files.append({"title": item.get("announcementTitle"),
                          "url": url, "path": str(path),
                          "sha256": sha(pdf.content),
                          "bytes": len(pdf.content)})
        except Exception as exc:
            errors.append({"url": url, "error": repr(exc)})

    manifest = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_kind": "csrc_designated_disclosure_company_announcements",
        "purpose": "600555 A/B dual listing dates first-party corroboration",
        "org_id": org_id, "query_response_generated": bool(result),
        "announcement_count": result.get("totalAnnouncement"),
        "gate_action": "unchanged", "backtest_ready": False,
        "files": files, "errors": errors,
    }
    path = directory / "manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    print(json.dumps({"output": str(directory),
                      "announcements": len(announcements),
                      "files": len(files), "errors": len(errors),
                      "org_id": org_id}, ensure_ascii=False))


if __name__ == "__main__":
    main()
