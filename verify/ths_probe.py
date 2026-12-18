"""Bounded official Tonghuashun API pilot; never changes the research database."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import time
from uuid import uuid4

BASE = "https://fuyao.aicubes.cn"
CHINA = timezone(timedelta(hours=8))
CASES = [
    ("normal", "600000.SH", "2024-06-01", "2024-08-01"),
    ("halt_candidate", "600027.SH", "2024-01-01", "2024-12-31"),
    ("dividend_candidate", "600519.SH", "2024-01-01", "2024-12-31"),
    ("rule_transition", "300750.SZ", "2020-08-01", "2020-09-15"),
    ("delisted", "600001.SH", "2009-01-01", "2010-01-01"),
    ("delisted_recent", "600068.SH", "2021-01-01", "2021-12-31"),
]
MISSING = ["preclose", "turn", "tradestatus", "is_st", "limit_up", "limit_down"]


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, value):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)


def api_key():
    value = os.environ.get("HITHINK_FINANCE_API_KEY", "").strip()
    if value or os.name != "nt":
        return value
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as registry:
            return str(winreg.QueryValueEx(registry, "HITHINK_FINANCE_API_KEY")[0]).strip()
    except FileNotFoundError:
        return ""


def epoch(day):
    return int(datetime.combine(date.fromisoformat(day), datetime.min.time(), CHINA).timestamp() * 1000)


def number(value, name, positive=False):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0 or positive and value == 0:
        raise ValueError(f"Invalid or missing {name}; never replace it with zero")
    return value


def normalize(payload, symbol, start, end):
    if type(payload.get("code")) is not int or payload["code"] != 0:
        raise ValueError("API business result is not success")
    rows = payload.get("data", {}).get("item")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Empty history is unresolved, not proof of no historical trading")
    output, previous = [], None
    for row in rows:
        stamp = row.get("date_ms")
        if type(stamp) is not int:
            raise ValueError("Missing integer bar date")
        day = datetime.fromtimestamp(stamp / 1000, CHINA).date().isoformat()
        if not start <= day <= end or previous is not None and day <= previous:
            raise ValueError("Dates must be unique, ascending and inside the requested interval")
        previous = day
        prices = {key: number(row.get(key + "_price"), key, True) for key in ("open", "high", "low", "close")}
        if prices["low"] > min(prices["open"], prices["close"]) or prices["high"] < max(prices["open"], prices["close"]) or prices["low"] > prices["high"]:
            raise ValueError("Invalid OHLC; keep source evidence and reject the sample")
        output.append({"date": day, "code": symbol, **prices,
                       "volume": number(row.get("volume"), "volume"),
                       "amount": number(row.get("turnover"), "turnover"),
                       **{key: None for key in MISSING}, "available_at": None})
    return output


def compare_local(root, symbol, rows):
    import pyarrow.parquet as pq
    old_code = ("sh." if symbol.endswith(".SH") else "sz.") + symbol[:6]
    originals = {}
    sources = []
    for year in sorted({row["date"][:4] for row in rows}):
        for path in sorted((root / "data/raw" / f"year={year}").glob("part-*.parquet")):
            table = pq.ParquetFile(path).read(columns=["code", "date", "open", "high", "low", "close", "volume", "amount"])
            import pyarrow.compute as pc
            selected = table.filter(pc.equal(table["code"], old_code)).to_pylist()
            selected = [row for row in selected if rows[0]["date"] <= str(row["date"]) <= rows[-1]["date"]]
            if selected:
                sources.append({"path": str(path), "sha256": sha(path)})
            for row in selected:
                day = str(row["date"])
                if day in originals and originals[day] != row:
                    raise ValueError("Conflicting local records; do not silently keep the last row")
                originals[day] = row
    shared = [row for row in rows if row["date"] in originals]
    mismatches = []
    for row in shared:
        for key in ("open", "high", "low", "close", "volume", "amount"):
            old, new = originals[row["date"]][key], row[key]
            if old is None or not math.isfinite(old) or abs(old - new) > (0.0001 if key in ("open", "high", "low", "close") else 0.01) + abs(new) * 1e-6:
                mismatches.append({"date": row["date"], "field": key, "local": old if old is not None and math.isfinite(old) else None, "ths": new})
    return {"local_code": old_code, "state": "compared" if shared else "no_shared_dates_not_validated", "shared_dates": len(shared), "mismatched_cells": len(mismatches),
            "differences": mismatches, "source_files": sources,
            "ths_dates_missing_locally": sorted({row["date"] for row in rows} - originals.keys()),
            "local_dates_absent_from_ths": sorted(originals.keys() - {row["date"] for row in rows})}


class Capture:
    def __init__(self, output, key):
        import requests
        self.session = requests.Session()
        self.key, self.output, self.evidence = key, output, []

    def get(self, name, path, params):
        headers = {"Accept": "application/json"}
        if self.key:
            headers["X-api-key"] = self.key
        response = self.session.get(BASE + path, params=params, headers=headers, timeout=(10, 30), allow_redirects=False)
        body = response.content
        redacted = bool(self.key and self.key.encode() in body)
        if redacted:
            body = body.replace(self.key.encode(), b"[REDACTED]")
        raw = self.output / (name + ".response.bin")
        with raw.open("xb") as handle:
            handle.write(body)
        evidence = {"endpoint": BASE + path, "params": params, "retrieved_at": now(), "http_status": response.status_code,
                    "response_headers": {key: response.headers[key] for key in ("Content-Type", "Date", "Content-Length") if key in response.headers},
                    "body": str(raw), "body_sha256": sha(raw), "credential_redacted": redacted}
        save(self.output / (name + ".http.json"), evidence)
        self.evidence.append(evidence)
        if response.status_code != 200:
            raise ValueError(f"HTTP {response.status_code}; body saved")
        payload = json.loads(body)
        if not isinstance(payload, dict):
            raise ValueError("API response must be an object")
        return payload


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--cases", nargs="+", choices=[case[0] for case in CASES])
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if not (root / "collect/collect.py").is_file():
        raise ValueError("Expected factor-lab project root")
    output = root / "data/provider_pilots/ths" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
    output.mkdir(parents=True, exist_ok=False)
    key = api_key()
    capture = Capture(output, key)
    report = {"started_at": now(), "key_configured": bool(key), "state": "in_progress", "backtest_ready": False,
              "script_sha256": sha(Path(__file__)), "samples": [], "evidence": capture.evidence,
              "unverified_fields": MISSING + ["historical_universe", "financial_original_vintages", "cash_payment_dates"],
              "research_database_modified": False, "errors": []}
    try:
        for label, symbol, start, end in CASES:
            if args.cases and label not in args.cases:
                continue
            sample = {"case": label, "symbol": symbol, "start": start, "end": end}
            report["samples"].append(sample)
            params = {"thscode": symbol, "interval": "1d", "start": epoch(start), "end": epoch(end), "adjust": "none"}
            try:
                payload = capture.get(label + "_raw", "/api/a-share/prices/historical", params)
                code = payload.get("code")
                sample["business_code"] = code
                if code in (2002, 2003, 2004):
                    report["state"] = "authentication_required_or_invalid"
                    break
                raw = normalize(payload, symbol, start, end)
                sample["raw_rows"] = len(raw)
                normalized_path = output / (label + "_normalized.json")
                save(normalized_path, {"price_basis": "unadjusted", "backtest_ready": False, "rows": raw})
                sample["normalized_file"] = {"path": str(normalized_path), "sha256": sha(normalized_path)}
                sample["local_comparison"] = compare_local(root, symbol, raw)
                adjusted_payload = capture.get(label + "_backward", "/api/a-share/prices/historical", {**params, "adjust": "backward"})
                adjusted = normalize(adjusted_payload, symbol, start, end)
                if [row["date"] for row in raw] != [row["date"] for row in adjusted]:
                    raise ValueError("Raw and adjusted dates differ; do not forward-fill")
                sample["adjusted_rows"] = len(adjusted)
                sample["positive_adjustment_ratios"] = all(b["close"] / a["close"] > 0 for a, b in zip(raw, adjusted))
                sample["state"] = "price_sample_acquired_not_engine_ready"
            except Exception as exc:
                sample["state"] = "unresolved"
                # Request exceptions may include proxy configuration; never persist their text.
                sample["error_type"] = type(exc).__name__
                report["errors"].append({"case": label, "type": type(exc).__name__})
                if not capture.evidence:
                    report["state"] = "network_failed"
                    break
            if not key:
                report["state"] = "authentication_required_or_invalid"
                break
            time.sleep(0.5)
        if report["state"] == "in_progress":
            report["state"] = "pilot_finished_with_gaps" if report["errors"] else "price_pilot_finished_other_fields_unverified"
    finally:
        capture.session.close()
        report["finished_at"] = now()
        save(output / "report.json", report)
        print(json.dumps({"report": str(output / "report.json"), "state": report["state"], "samples": len(report["samples"]), "errors": len(report["errors"])}))
    return 2 if report["state"] in ("authentication_required_or_invalid", "network_failed") or report["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
