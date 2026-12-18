"""Archive paginated A-share performance disclosures and normalize one snapshot per security."""
import argparse
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import time
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq
import requests

ROOT = Path(__file__).resolve().parents[1]
URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
SIZE = 500
REPORT = "RPT_LICO_FN_CPD"
# Only mapped fields, no weighted ROE substitution for other profitability definitions.
FIELDS = {"REPORTDATE": "REPORT_DATE", "PARENT_NETPROFIT": "PARENTNETPROFIT",
          "TOTAL_OPERATE_INCOME": "TOTALOPERATEREVE", "BASIC_EPS": "EPSJB"}
KEEP = ("SECURITY_CODE", "SECUCODE", "NOTICE_DATE", "UPDATE_DATE", "BPS", "MGJYXJJE", "WEIGHTAVG_ROE")


def dump(path, value):
    with path.open("x", encoding="utf8") as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False)


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def normalize(row, cutoff, captured):
    code = row["SECURITY_CODE"]
    period = date.fromisoformat(row["REPORTDATE"][:10])
    notice = date.fromisoformat(row["NOTICE_DATE"][:10]) if row["NOTICE_DATE"] else None
    if (len(code) != 6 or not code.isdigit() or row["SECUCODE"].split(".")[0] != code
            or row["SECURITY_TYPE_CODE"] != "058001001" or not date(2018, 1, 1) <= period <= cutoff
            or (notice and notice < period)):
        raise ValueError(f"Invalid security, period or announcement: {code} {period}")
    if notice and notice > cutoff:
        return None
    return {**{k: row[k] for k in KEEP}, **{v: row[k] for k, v in FIELDS.items()},
            "report_period": period, "announcement_date": notice, "announcement_date_unknown": notice is None,
            "earliest_candidate_available_date": notice + timedelta(days=1) if notice else None,
            "source_retrieved_at": captured, "original_vintage_verified": False}


def page_rows(payload, n, count):
    result = payload.get("result") or {}
    total = result.get("count")
    if (payload.get("success") is not True or type(total) is not int or not 0 < total <= 500000
            or (count is not None and total != count) or result["pages"] != (total + SIZE - 1) // SIZE
            or not 1 <= n <= result["pages"] or len(result["data"]) != min(SIZE, total - (n - 1) * SIZE)):
        raise ValueError(f"Unstable or incomplete performance report page {n}")
    return result["data"], total


def retrieve(session, output, params):
    n = params["pageNumber"]
    path = output / "raw" / f"{n:04d}.json"
    if path.exists():
        envelope = json.loads(path.read_bytes())
        if envelope["params"] != params or digest_bytes(envelope["response_text"]) != envelope["response_sha256"]:
            raise ValueError("Changed cached financial page")
        return envelope, path
    for attempt in range(4):
        time.sleep(.45 if not attempt else 2 ** attempt)
        try:
            response = session.get(URL, params=params, timeout=(8, 35))
            response.raise_for_status()
            if response.json().get("success") is not True:
                raise ValueError("Financial provider unavailable")
            envelope = dict(provider=URL, params=params, retrieved_at=now(), http_status=response.status_code,
                            response_text=response.text, response_sha256=digest_bytes(response.text))
            dump(path, envelope)
            return envelope, path
        except (requests.RequestException, ValueError):
            if attempt == 3:
                raise


def digest_bytes(text):
    return sha256(text.encode("utf8")).hexdigest()


def acquire(stock, end, cutoff, resume=None):
    universe = json.loads(stock.read_bytes())
    if not universe.get("complete") or universe.get("limit") is not None or not date(2018, 1, 1) <= end <= cutoff:
        raise ValueError("Full stock inventory and ordered dates required")
    symbols = {f["symbol"] for f in universe["files"]}
    root = ROOT / "data/external/performance_reports"
    spec = dict(stock_manifest=str(stock), stock_manifest_sha256=digest(stock), end=str(end), cutoff=str(cutoff))
    if resume:
        output = resume.resolve()
        if output.parent != root or (output / "manifest.json").exists() or json.loads((output / "request.json").read_bytes()) != spec:
            raise ValueError("Resume requires a matching unfinished archive")
    else:
        output = root / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8])
        (output / "raw").mkdir(parents=True)
        dump(output / "request.json", spec)
    print(output, flush=True)
    inventory, records = [], {c: [] for c in symbols}
    last, total, n = None, None, 1
    with requests.Session() as session:
        while total is None or (n-1) * SIZE < total:
            params = dict(reportName=REPORT, columns="ALL", pageSize=SIZE, pageNumber=n,
                          sortColumns="REPORTDATE,SECURITY_CODE", sortTypes="1,1",
                          filter=f"""(REPORTDATE>='2018-01-01')(REPORTDATE<='{end}')(SECURITY_TYPE_CODE="058001001")""",
                          source="WEB", client="WEB")
            envelope, path = retrieve(session, output, params)
            rows, total = page_rows(json.loads(envelope["response_text"]), n, total)
            inventory.append(dict(path=str(path), sha256=digest(path), rows=len(rows), page=n))
            for row in rows:
                code = row["SECURITY_CODE"]
                key = (row["REPORTDATE"], code)
                if last is not None and key <= last:
                    raise ValueError(f"Duplicate or unordered row: {key} after {last}")
                last = key
                if code in symbols:
                    item = normalize(row, cutoff, envelope["retrieved_at"])
                    if item is not None:
                        records[code].append(dict(item, source_page=n))
            if n == 1 or n % 25 == 0:
                print(n, "pages of", (total+SIZE-1)//SIZE, last, flush=True)
            n += 1
    files = []
    for symbol, rows in sorted(records.items()):
        if not rows:
            continue
        rows.reverse()
        path = output / (symbol + "_financials.parquet")
        table = pa.Table.from_pylist(rows).replace_schema_metadata({
            b"stock.provenance": json.dumps(dict(report=REPORT, as_of=str(cutoff), backtest_ready=False,
                                                  field_map=FIELDS, original_vintage_verified=False)).encode()})
        pq.write_table(table, path, compression="zstd")
        files.append(dict(path=str(path), symbol=symbol, rows=len(rows), output_sha256=digest(path),
                          unknown_announcement_rows=sum(r["announcement_date_unknown"] for r in rows),
                          latest_report=str(rows[0]["report_period"]), earliest_report=str(rows[-1]["report_period"])))
    missing = sorted(symbols - {r["symbol"] for r in files})
    manifest = dict(**spec, as_of=str(cutoff), output=str(output), provider=URL, report_name=REPORT,
                    backtest_ready=False, requested_symbols=len(symbols), missing_symbols=missing,
                    readiness_gaps=["current_snapshot_not_original_vintages", "share_counts_unknown",
                                    "announcement_times_unverified", "historical_universe_incomplete"],
                    rows=sum(f["rows"] for f in files), files=files, pages=inventory, provider_rows=total,
                    field_map=FIELDS, complete_sample=not missing, errors=[])
    dump(output / "manifest.json", manifest)
    print(len(files), "symbols", manifest["rows"], "rows", len(missing), "missing")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stock-manifest", type=Path, required=True)
    parser.add_argument("--period-end", type=date.fromisoformat, required=True)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--resume", type=Path)
    args = parser.parse_args()
    acquire(args.stock_manifest.resolve(), args.period_end, args.as_of, args.resume)
