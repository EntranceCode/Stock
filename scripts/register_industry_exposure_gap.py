"""Register the industry-neutralisation (D5) evidence status.

Obtained: CSRC JR/T 0020-2024 official industry classification CODE SYSTEM
(first-party PDF, sha256 stored). Not obtainable: per-security historical
industry exposures. SSE publishes aggregates only; CAPCO publishes results via
an SPA whose JS bundle is served through the SPA fallback, exposing no static
API or download. D5 therefore stays BLOCKED: no guessed industry labels.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
OUT = PROJECT / "data/external/industry_standard"


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    standard = OUT / "20261201T122404Z_29322830/manifest.json"
    manifest = json.loads(standard.read_text(encoding="utf-8"))
    artifact = manifest["files"][0]

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    directory = OUT / run
    directory.mkdir(parents=True)
    payload = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "kind": "industry_neutralisation_evidence_status",
        "obtained": {
            "document": "JR/T 0020-2024 上市公司行业统计分类与代码",
            "source": "csrc.gov.cn (CSRC official standard)",
            "artifact": artifact["path"], "sha256": artifact["sha256"],
            "scope": "classification code system only, NOT per-security mapping",
        },
        "not_obtainable": [
            {"source": "SSE 上市公司地区/行业分类列表",
             "url": "https://www.sse.com.cn/assortment/stock/areatrade/trade",
             "reason": "aggregates by industry only, no per-security codes in static page"},
            {"source": "中国上市公司协会 行业分类结果",
             "url": "https://www.capco.org.cn/xhgg/hyfl/hyfljg/index.html",
             "reason": "SPA; JS bundle request returns HTML fallback; no static API or csv/xlsx"},
        ],
        "d5_status": ("blocked: no first-party per-security historical industry "
                      "exposures; do NOT fill with guessed or name-derived labels"),
        "gate_action": "unchanged", "backtest_ready": False,
    }
    path = directory / "d5_status.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    print(json.dumps({"output": str(path), "sha256": sha(path)},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
