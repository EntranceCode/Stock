"""Fetch daily bars for securities the primary provider cannot serve.

The primary provider (BaoStock) has no B-share coverage at all: its security
master contains no ``sh.9*`` / ``sz.2*`` codes and a history query for them
returns an empty reply. Those B-shares are nevertheless present in the official
exchange delisting lists, so their termination boundary (last tradable day)
cannot be observed from the primary feed and the readiness criterion stays
undecidable.

This script acquires the same observation from a secondary public provider for
exactly those securities, into its own staging root so provenance stays honest:
the files record which provider produced them, and the series is explicitly
scoped to the provider's most-recent-N cap rather than full history (which is
all the boundary decision needs: the last session the market traded).

It never writes into ``baostock_history``, so the registered stock_daily
universe remains purely primary-provider data.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.append(str(PROJECT / ".deps/parquet"))

import pyarrow as pa  # noqa: E402
import pyarrow.parquet as pq  # noqa: E402
import requests  # noqa: E402

# Sina daily K-line: returns the most recent `datalen` raw (unadjusted) bars.
SINA_URL = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
            "CN_MarketData.getKLineData")
HEADERS = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36")}


def day_of(value: object) -> str:
    return str(value)[:10]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_id(now: datetime) -> str:
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    digest = hashlib.sha256(stamp.encode("utf-8")).hexdigest()[:8]
    return f"{stamp}_{digest}"


def exchange_prefix(code: str) -> str:
    return "sh" if code.startswith(("6", "9")) else "sz"


def undecidable_codes(project_root: Path) -> list[str]:
    """Codes whose termination boundary is currently undecidable."""
    cfg = json.loads((project_root / "config/datasets.json").read_text(encoding="utf-8"))
    manifest_path = project_root / cfg["datasets"]["delisting_boundaries"]["manifest"]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    codes: list[str] = []
    for entry in manifest.get("files", []):
        path = Path(entry["path"])
        if not path.is_absolute():
            path = project_root / path
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            record = json.loads(line)
            if record.get("decision_state") == "no_price_series":
                codes.append(str(record["symbol"]))
    return sorted(set(codes))


def fetch_sina(code: str, datalen: int, attempts: int = 3) -> list[dict]:
    symbol = exchange_prefix(code) + code
    params = {"symbol": symbol, "scale": "240", "ma": "no", "datalen": str(datalen)}
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            response = requests.get(SINA_URL, params=params, headers=HEADERS, timeout=25)
            text = response.text.strip()
            if not text or text in ("null", "[]"):
                return []
            return json.loads(text)
        except Exception as exc:  # noqa: BLE001 - retry the public endpoint
            last_error = exc
            time.sleep(2 + 2 * attempt)
    raise RuntimeError(f"{symbol}: {last_error}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codes", default="",
                        help="comma-separated codes; default = undecidable boundaries")
    parser.add_argument("--datalen", type=int, default=1023,
                        help="bars requested per security (provider cap ~1023)")
    parser.add_argument("--pause", type=float, default=0.4,
                        help="seconds between requests")
    args = parser.parse_args()

    codes = [c.strip() for c in args.codes.split(",") if c.strip()] \
        or undecidable_codes(PROJECT)
    if not codes:
        print("nothing to fetch: no undecidable boundaries")
        return 0
    print(f"targets: {len(codes)} -> {codes}")

    now = datetime.now(timezone.utc)
    output = PROJECT / "data/external/supplementary_history" / run_id(now)
    prices = output / "prices"
    prices.mkdir(parents=True, exist_ok=True)

    files: list[dict] = []
    failures: list[dict] = []
    for index, code in enumerate(codes, 1):
        try:
            raw = fetch_sina(code, args.datalen)
        except Exception as exc:  # noqa: BLE001
            failures.append({"code": code, "error": str(exc)})
            print(f"{index}/{len(codes)} {code} FAILED: {exc}", flush=True)
            continue
        if not raw:
            failures.append({"code": code, "error": "empty reply"})
            print(f"{index}/{len(codes)} {code} EMPTY", flush=True)
            time.sleep(args.pause)
            continue

        rows = []
        for item in raw:
            try:
                day = date.fromisoformat(str(item["day"])[:10])
            except ValueError:
                continue
            rows.append({
                "trade_date": day,
                "symbol": code,
                "open": float(item["open"]),
                "high": float(item["high"]),
                "low": float(item["low"]),
                "close": float(item["close"]),
                "volume_shares_reported": int(float(item["volume"])),
            })
        if not rows:
            failures.append({"code": code, "error": "no parseable rows"})
            continue
        rows.sort(key=lambda r: r["trade_date"])

        dest = prices / f"{code}_daily.parquet"
        table = pa.Table.from_pylist(rows)
        pq.write_table(table, dest)
        files.append({"symbol": code, "rows": len(rows),
                      "path": str(dest), "sha256": sha256(dest),
                      "start": day_of(rows[0]["trade_date"]),
                      "end": day_of(rows[-1]["trade_date"]),
                      "provider": "sina"})
        print(f"{index}/{len(codes)} {code}: {len(rows)} bars "
              f"({day_of(rows[0]['trade_date'])}..{day_of(rows[-1]['trade_date'])})", flush=True)
        time.sleep(args.pause)

    manifest = {
        "dataset": "supplementary_history",
        "purpose": ("last-tradable-day observation for terminated securities the "
                    "primary provider (BaoStock) does not cover (B-shares)"),
        "provider": {
            "name": "sina",
            "endpoint": SINA_URL,
            "adjustment": "none (raw bars)",
            "fields": "day,open,high,low,close,volume",
            # Honest scope: the endpoint returns the most recent N bars only.
            "series_scope": f"most recent {args.datalen} bars per security, not full history",
        },
        "created_utc": now.isoformat().replace("+00:00", "Z"),
        "requested": len(codes),
        "files": files,
        "errors": failures,
    }
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"symbols written: {len(files)} | failures: {len(failures)}")
    print(f"output: {output.relative_to(PROJECT).as_posix()}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
