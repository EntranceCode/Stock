"""Fetch the CSRC official industry-classification standard (JR/T 0020-2024).

This is a first-party classification CODE SYSTEM, not a per-security mapping.
SSE's classification page shows aggregates only; CAPCO's results page is an SPA
whose JS bundle is served through an SPA fallback (no static API exposed to a
non-rendering fetcher). Therefore industry-neutralisation (D5) remains blocked
on per-security historical industry exposures. Evidence only.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import requests

PROJECT = Path(__file__).resolve().parents[1]
SOURCE = ("https://www.csrc.gov.cn/csrc/c101954/c7520291/7520291/files/"
          "附件1：《上市公司行业统计分类与代码》.pdf")
OUT = PROJECT / "data/external/industry_standard"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main():
    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    directory = OUT / run
    directory.mkdir(parents=True)
    files, errors = [], []
    try:
        response = requests.get(
            SOURCE, timeout=60, headers={"User-Agent": "Mozilla/5.0"})
        response.raise_for_status()
        payload = response.content
        if not payload[:1024].lstrip().startswith(b"%PDF"):
            raise ValueError("Response is not a PDF document")
        path = directory / "jrt_0020_2024_industry_classification.pdf"
        path.write_bytes(payload)
        files.append({"url": SOURCE, "path": str(path),
                      "sha256": sha(payload), "bytes": len(payload)})
    except Exception as exc:
        errors.append({"url": SOURCE, "error": repr(exc)})

    manifest = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_kind": "csrc_official_standard",
        "scope": "industry code system only; NOT a per-security mapping",
        "d5_status": ("blocked: per-security historical industry exposures "
                      "are not obtainable from the static official pages"),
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
