"""Register the browser-rendering attempt for per-security industry mapping.

The CAPCO results page is an SPA; its JS bundle URL returns an HTML fallback
with MIME text/html, so neither static fetch nor a real Chromium can execute
the application (body stays <div id="app"></div>). This closes the last
self-service route for first-party per-security industry exposures. D5 remains
BLOCKED; no guessed labels are permitted.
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
    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    directory = OUT / run
    directory.mkdir(parents=True)
    payload = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "kind": "industry_mapping_browser_attempt",
        "attempt": ("real Chromium via agent-browser 0.45.0; opened CAPCO "
                    "行业分类结果 SPA; network requests returned JS asset 200 "
                    "but the asset is served as text/html (SPA fallback)"),
        "observation": ("document.body remains <div id=\"app\"></div>; "
                        "no rendered industry rows, no console errors"),
        "conclusion": ("browser rendering does not recover the per-security "
                       "industry mapping; static and rendered routes exhausted"),
        "d5_status": "BLOCKED - first-party per-security mapping unavailable",
        "gate_action": "unchanged", "backtest_ready": False,
    }
    path = directory / "browser_attempt.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    print(json.dumps({"output": str(path), "sha256": sha(path)},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
