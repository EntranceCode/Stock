"""Capture independent fund-profile pages for ETF evidence cross-checks.

The registered ETF evidence derives tracking indices from fund names and has
only one provider for listing metadata. This captures fund profiles from a
different provider as a second source. Raw HTML is preserved before parsing;
every parsed field stays unverified until a separate build script compares it
with the registered evidence. Nothing here opens an admission gate.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
import time
from uuid import uuid4

import requests

PROJECT = Path(__file__).resolve().parents[1]
URL_TEMPLATE = "https://fundf10.eastmoney.com/jbgk_{symbol}.html"
PAIRS = {
    "fund_full_name": ("基金全称", "基金简称"),
    "fund_short_name": ("基金简称", "基金代码"),
    "fund_code": ("基金代码", "基金类型"),
    "fund_type": ("基金类型", "发行日期"),
    "issued_on": ("发行日期", "成立日期/规模"),
    "established_on": ("成立日期/规模", "净资产规模"),
    "benchmark": ("业绩比较基准", "跟踪标的"),
    "management_fee": ("管理费率", "托管费率"),
    "custody_fee": ("托管费率", "销售服务费率"),
}
DATE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")


def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _latest(directory: Path) -> Path:
    runs = sorted(p for p in Path(directory).iterdir() if p.is_dir())
    if not runs:
        raise FileNotFoundError(f"no runs under {directory}")
    return runs[-1]


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def parse_profile(html: str) -> dict:
    """Extract labelled fields from a profile page, never guessing a value."""
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)
                  .replace("&nbsp;", " "))
    fields, gaps = {}, []
    for key, (label, following) in PAIRS.items():
        match = re.search(re.escape(label) + r"\s*(.+?)\s*" + re.escape(following),
                          text)
        raw = match.group(1).strip().strip("：: ").strip() if match else None
        value = _iso(raw) if key in ("issued_on", "established_on") else raw
        fields[key] = value or None
        if not fields[key]:
            gaps.append(label)
    match = re.search(r"跟踪标的\s*([^◆]+)", text)
    fields["tracking_index"] = (match.group(1).strip().strip("：: ")
                                if match else None) or None
    if not fields["tracking_index"]:
        gaps.append("跟踪标的")
    fields["parse_gaps"] = gaps
    return fields


def _iso(text):
    if not text:
        return None
    match = DATE.search(text)
    if not match:
        return None
    year, month, day = (int(part) for part in match.groups())
    return f"{year:04d}-{month:02d}-{day:02d}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--etf-evidence", type=Path, default=None)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--delay", type=float, default=0.3)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "data/external/etf_fund_profiles")
    args = parser.parse_args()
    if args.delay < 0:
        raise ValueError("--delay must be non-negative")

    evidence_dir = args.etf_evidence or _latest(PROJECT / "data/external/etf_evidence")
    evidence_path = evidence_dir / "manifest.json"
    evidence = _read_json(evidence_path)
    symbols = [str(entry["symbol"]) for entry in evidence.get("files", [])]
    if args.limit:
        symbols = symbols[:args.limit]

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    output = args.out / run
    (output / "raw").mkdir(parents=True, exist_ok=False)
    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 (data verification)"})
    manifest = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "provider": "Eastmoney public fund-profile pages",
        "source_url_template": URL_TEMPLATE,
        "etf_evidence_manifest": str(evidence_path),
        "etf_evidence_sha256": sha(evidence_path),
        "symbols_requested": len(symbols),
        "readiness_gaps": [
            "provider_is_third_party_not_official_fund_document",
            "profile_has_founding_date_but_no_listing_date",
            "parsed_fields_unverified_until_cross_check",
        ],
        "backtest_ready": False,
        "files": [],
        "errors": [],
    }
    for symbol in symbols:
        url = URL_TEMPLATE.format(symbol=symbol)
        raw = output / "raw" / f"{symbol}.html"
        try:
            response = session.get(url, timeout=15)
            raw.write_bytes(response.content)
            if response.status_code != 200:
                raise ValueError(f"HTTP {response.status_code}")
            response.encoding = response.apparent_encoding or "utf-8"
            fields = parse_profile(response.text)
            manifest["files"].append({
                "symbol": symbol, "url": url, "path": str(raw),
                "sha256": sha(raw), "status_code": response.status_code,
                "retrieved_at": datetime.now(timezone.utc).isoformat(),
                **fields,
            })
            print(symbol, fields["tracking_index"], flush=True)
        except Exception as exc:
            manifest["errors"].append({"symbol": symbol, "url": url,
                                       "error": str(exc),
                                       "raw": str(raw) if raw.exists() else None})
            print(symbol, "ERROR", str(exc)[:80], flush=True)
        time.sleep(args.delay)

    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "captured": len(manifest["files"]),
                      "errors": len(manifest["errors"])}, ensure_ascii=False))


if __name__ == "__main__":
    main()
