"""Capture a second provider's ETF listing dates for cross-checking.

The registered ETF evidence has listing dates from one provider only. This
captures the listing date published by an independent market-data quote
service, preserving each raw response before parsing. A captured date is not
accepted as truth by itself: it only becomes evidence when a separate build
step compares it with the registered value. No admission gate is changed here.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import time
from uuid import uuid4

import requests

PROJECT = Path(__file__).resolve().parents[1]
URL = "https://push2.eastmoney.com/api/qt/stock/get"
FIELDS = "f57,f58,f189"


def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _latest(directory: Path) -> Path:
    runs = sorted(p for p in Path(directory).iterdir() if p.is_dir())
    if not runs:
        raise FileNotFoundError(f"no runs under {directory}")
    return runs[-1]


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def secid(symbol: str) -> str:
    return ("1." if symbol[:1] in ("5", "6") else "0.") + symbol


def parse_listing_date(payload: dict, symbol: str):
    """Return an ISO listing date only when the provider returns one."""
    data = payload.get("data") or {}
    if payload.get("rc") != 0 or data.get("f57") != symbol:
        return None, "response_symbol_or_status_mismatch"
    raw = data.get("f189")
    if not isinstance(raw, int) or len(str(raw)) != 8:
        return None, "listing_date_missing_or_unexpected_format"
    text = str(raw)
    try:
        return f"{text[:4]}-{text[4:6]}-{text[6:]}", None
    except ValueError:
        return None, "listing_date_invalid"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--etf-evidence", type=Path, default=None)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--delay", type=float, default=0.2)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "data/external/etf_listing_quotes")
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
    session.headers.update({"User-Agent": "Mozilla/5.0",
                            "Referer": "https://quote.eastmoney.com/"})
    manifest = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "provider": "Eastmoney public quote service",
        "url": URL,
        "fields": FIELDS,
        "etf_evidence_manifest": str(evidence_path),
        "etf_evidence_sha256": sha(evidence_path),
        "symbols_requested": len(symbols),
        "readiness_gaps": [
            "quote_provider_is_not_an_official_exchange_fund_list",
            "captured_dates_unverified_until_cross_check",
        ],
        "backtest_ready": False,
        "files": [],
        "errors": [],
    }
    for symbol in symbols:
        identifier = secid(symbol)
        raw = output / "raw" / f"{symbol}.json"
        try:
            response = session.get(URL, params={"secid": identifier, "fields": FIELDS},
                                   timeout=15)
            raw.write_bytes(response.content)
            if response.status_code != 200:
                raise ValueError(f"HTTP {response.status_code}")
            payload = json.loads(response.text)
            listed_on, gap = parse_listing_date(payload, symbol)
            manifest["files"].append({
                "symbol": symbol, "secid": identifier, "url": response.url,
                "path": str(raw), "sha256": sha(raw),
                "status_code": response.status_code,
                "listing_date": listed_on, "parse_gap": gap,
                "retrieved_at": datetime.now(timezone.utc).isoformat(),
            })
            print(symbol, listed_on or gap, flush=True)
        except Exception as exc:
            manifest["errors"].append({"symbol": symbol, "error": str(exc),
                                       "raw": str(raw) if raw.exists() else None})
            print(symbol, "ERROR", str(exc)[:80], flush=True)
        time.sleep(args.delay)

    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "captured": len(manifest["files"]),
                      "errors": len(manifest["errors"])}, ensure_ascii=False))


if __name__ == "__main__":
    main()
