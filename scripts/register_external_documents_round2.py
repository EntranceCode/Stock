"""Register round-2 external first-party document acquisition (evidence-only).

Outcome:
  600555 - primary-document excerpts indexed from the SSE-hosted charter and
           the company's A/B listing announcements support A/B dual dates.
  600614 - Cninfo-hosted annual report (sha256 stored) confirms 1992 listing
           and A/B codes but no exact date; conflict stays open.
  000003/000004/600625 - 1990s paper-era records remain unavailable online.
  Eastmoney historical-row data contract - no public first-party document
           covers per-report-period snapshot rows; long-term gap stands.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
OUT = PROJECT / "data/external/external_evidence_registry"


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    directory = OUT / run
    directory.mkdir(parents=True)

    cninfo = json.loads(
        (PROJECT / "data/external/listing_history_cninfo"
         / "20261130T104647Z_e47acb66/manifest.json").read_text(
             encoding="utf-8"))
    artifact = cninfo["files"][0]

    payload = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "kind": "external_first_party_document_acquisition_round2",
        "gate_action": "unchanged", "backtest_ready": False,
        "acquisitions": [
            {
                "symbol": "600614", "tier": "first_party_pdf_stored",
                "artifact": artifact["path"], "sha256": artifact["sha256"],
                "source_url": artifact["url"],
                "evidence_text": ("公司2013年报：股票简况 A股600614/B股900907；"
                                  "1992年股票首次公开发行上市"),
                "conclusion": ("1992 listing and A/B dual codes confirmed; "
                               "exact date not printed — conflict stays open"),
            },
            {
                "symbol": "600555", "tier": "search_index_excerpt_of_primary_document",
                "source_urls": [
                    ("https://static.sse.com.cn/disclosure/listedinfo/"
                     "announcement/c/2005-05-28/600555_20050528_g.pdf"),
                    ("http://app.finance.china.com.cn/stock/data/"
                     "view_notice.php?symbol=600555&id=4203156"),
                    ("http://app.finance.china.com.cn/stock/data/"
                     "view_notice.php?symbol=600555&id=30706"),
                ],
                "evidence_text": (
                    "章程第三条：境内上市外资股11000万股于1999年1月18日在上交所上市；"
                    "2001-02-06证监公司字[2001]26号批准增发A股；"
                    "增发A股上市公告：2001年3月28日起上市流通，代码600555；"
                    "B股上市公告书：900955 B股发行结构"),
                "acquisition_limit": (
                    "SSE-hosted PDF blocked by acw_sc__v2 JS challenge; China.com.cn "
                    "notice pages return empty body; excerpts retrieved via search "
                    "index only — full first-party PDF NOT obtained"),
                "conclusion": ("A/B dual-date definition difference strongly "
                               "corroborated; closure candidate, requires "
                               "user approval as with 600018"),
            },
        ],
        "unavailable": [
            {"symbol": "000003/000004/600625",
             "reason": ("1990-1994 paper-era listing records; no official "
                        "electronic filing accessible online")},
            {"item": "eastmoney_historical_snapshot_row_contract",
             "reason": ("official F10 glossary covers only the 'latest metrics' "
                        "panel; no first-party document states the processing "
                        "rules for historical per-report-date snapshot rows, "
                        "including Q3; long-term gap maintained")},
        ],
        "acquisition_attempts_failed": [
            {"url": ("https://static.sse.com.cn/disclosure/listedinfo/"
                     "announcement/c/2005-05-28/600555_20050528_g.pdf"),
             "reason": "acw_sc__v2 anti-bot JS challenge; web_fetch declined to execute"},
            {"url": ("http://app.finance.china.com.cn/stock/data/"
                     "view_notice.php?symbol=600555&id=30706"),
             "reason": "HTTP 200 with empty body"},
        ],
    }
    path = directory / "registry.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    print(json.dumps({"output": str(path), "sha256": sha(path)},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
