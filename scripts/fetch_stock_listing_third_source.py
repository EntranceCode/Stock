"""Capture third-party listing-date evidence for the 6 on-record conflicts.

The official exchange snapshot and BaoStock ipoDate disagree on 6 symbols. This
captures two *independent third parties* (Sina corporate profile InMarketDate,
Eastmoney push2 f189) as additional non-authoritative evidence. Raw responses
are preserved with sha256 before parsing; nothing here resolves a conflict,
changes a listing date, or opens a gate. Resolution is a separate build step.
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
CONFLICT_SYMBOLS = ["000003", "000004", "600018", "600555", "600614", "600625"]
SINA_URL = ("https://vip.stock.finance.sina.com.cn/corp/go.php/"
            "vCI_CorpInfo/stockid/{symbol}.phtml")
EM_URL = "https://push2.eastmoney.com/api/qt/stock/get"


def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def parse_sina(html: str):
    """InMarketDate is a YYYYMM link parameter, month precision only."""
    m = re.search(r"InMarketDate=(\d{6,8})", html)
    raw = m.group(1) if m else None
    return {"in_market_date_raw": raw,
            "in_market_date_iso": (f"{raw[:4]}-{raw[4:6]}" if raw and len(raw) >= 6 else None),
            "precision": "month" if raw else None}


def parse_eastmoney(payload: dict):
    f189 = (payload.get("data") or {}).get("f189")
    raw = str(f189) if f189 else None
    return {"f189_raw": raw,
            "f189_iso": (f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}" if raw and len(raw) >= 8 else None)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbols", default=",".join(CONFLICT_SYMBOLS))
    parser.add_argument("--delay", type=float, default=0.4)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "data/external/stock_listing_third_source")
    args = parser.parse_args()
    if args.delay < 0:
        parser.error("--delay must be non-negative")
    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]

    run = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
           + "_" + uuid4().hex[:8])
    output = args.out / run
    (output / "raw" / "sina").mkdir(parents=True, exist_ok=False)
    (output / "raw" / "eastmoney").mkdir(parents=True, exist_ok=False)

    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 (data verification)"})

    records = []
    for symbol in symbols:
        rec = {"symbol": symbol}
        # Sina corporate profile HTML
        try:
            resp = session.get(SINA_URL.format(symbol=symbol), timeout=15)
            raw_path = output / "raw" / "sina" / f"{symbol}.html"
            raw_path.write_bytes(resp.content)
            resp.encoding = "gb18030"
            parsed = parse_sina(resp.text)
            rec["sina"] = {"raw_sha256": sha(raw_path), "http_status": resp.status_code,
                           "url": SINA_URL.format(symbol=symbol), **parsed}
        except Exception as exc:
            rec["sina"] = {"error": f"{type(exc).__name__}: {exc}"}
        time.sleep(args.delay)
        # Eastmoney push2 quote f189
        try:
            # SSE securities: 6xxxxx A shares, 5xxxxx funds, 900xxx B shares.
            # Everything else (000/002/200xxx) is SZSE.
            market = "1" if symbol.startswith(("6", "5", "9")) else "0"
            resp = session.get(EM_URL, params={"secid": f"{market}.{symbol}",
                                               "fields": "f57,f58,f189"}, timeout=15)
            raw_path = output / "raw" / "eastmoney" / f"{symbol}.json"
            raw_path.write_bytes(resp.content)
            parsed = parse_eastmoney(resp.json())
            rec["eastmoney"] = {"raw_sha256": sha(raw_path), "http_status": resp.status_code,
                                "url": EM_URL, "secid": f"{market}.{symbol}", **parsed}
        except Exception as exc:
            rec["eastmoney"] = {"error": f"{type(exc).__name__}: {exc}"}
        records.append(rec)
        time.sleep(args.delay)

    manifest = {
        "run_id": run,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "purpose": "third-party evidence for on-record listing-date conflicts (not authoritative)",
        "sina_url_template": SINA_URL,
        "eastmoney_url": EM_URL,
        "symbols_requested": len(symbols),
        "readiness_gaps": [
            "third_party_sources_are_not_official_exchange_records",
            "sina_inmarketdate_has_month_precision_only",
            "f189_and_baostock_ipoDate_share_the_same_definition",
            "conflicts_stay_open_until_a_separate_explicit_resolution",
        ],
        "gate_action": "unchanged",
        "backtest_ready": False,
        "records": records,
    }
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "symbols": len(symbols),
                      "records": len(records)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
