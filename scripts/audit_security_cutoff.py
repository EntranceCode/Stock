"""Independently reconcile registered exchange events and their as-of projections, offline."""
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import sys

import pandas as pd
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
# Source-side column names, deliberately independent of the normalizer.
COLUMNS = {
    "szse_current": ("SZSE", "A股代码", "A股上市日期", None),
    "szse_delisted": ("SZSE", "证券代码", "上市日期", "终止上市日期"),
    "szse_name_changes": ("SZSE", "证券代码", "变更日期", None),
    "sse_current": ("SSE", "A_STOCK_CODE", "LIST_DATE", "DELIST_DATE"),
    "sse_delisted_main": ("SSE", "原公司代码", "上市日期", "终止上市日期"),
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def checked(root, path, digest):
    path = (root / path).resolve()
    require(path.is_relative_to(root), "Evidence outside project")
    body = path.read_bytes()
    require(sha256(body).hexdigest() == digest, f"Hash mismatch: {path.name}")
    return body


def source_rows(body, dataset):
    if dataset == "sse_current":
        text = body.decode("utf-8").strip()
        if text.startswith("(") and text.endswith(")"):
            text = text[1:-1]
        return json.loads(text)["pageHelp"]["data"]
    sheets = pd.read_excel(BytesIO(body), sheet_name=None, dtype=str)
    require(len(sheets) == 1, f"Unexpected sheet count: {dataset}")
    return next(iter(sheets.values())).fillna("").to_dict("records")


def provider_index(payload):
    require(payload["fields"] == ["code", "code_name", "ipoDate", "outDate", "type", "status"],
            "Unexpected BaoStock columns")
    stocks = {}
    for code, _, start, end, kind, _ in payload["rows"]:
        if kind == "1":
            require(code not in stocks, f"Duplicate BaoStock stock: {code}")
            stocks[code] = (start, end)
    return stocks


def scan(root, directory, exports, cutoff, stocks):
    expected = {key: Counter() for key in ("listing_candidates", "name_events", "current_metadata_snapshot")}
    events = {}
    masked = set()
    require(exports["all_requests_succeeded"] is True and
            Counter(e["dataset"] for e in exports["files"]) == Counter(COLUMNS.keys()),
            "Missing or duplicate exchange export")
    for entry in exports["files"]:
        dataset = entry["dataset"]
        exchange, code_col, day_col, end_col = COLUMNS[dataset]
        retrieved = datetime.fromisoformat(entry["retrieved_at"])
        require(retrieved.tzinfo is not None, "Missing retrieval timezone")
        observed = retrieved.astimezone(timezone(timedelta(hours=8))).date()
        require(observed >= cutoff and entry["http_status"] == 200, f"Invalid export: {dataset}")
        path = directory / Path(entry["path"]).name
        rows = source_rows(checked(root, path, entry["sha256"]), dataset)
        require(rows, f"Empty exchange export: {dataset}")
        for index, row in enumerate(rows, 2):
            symbol = str(row[code_col]).strip()
            start = date.fromisoformat(str(row[day_col]).strip())
            end = str(row[end_col]).strip() if end_col else ""
            if dataset == "sse_current" and row[end_col] in (None, "-"):
                end = ""
            stop = date.fromisoformat(end) if end else None
            require(re.fullmatch(r"[0-9]{6}", symbol) and date(1990, 1, 1) <= start <= observed
                    and (not stop or start <= stop <= observed)
                    and (dataset not in ("szse_delisted", "sse_delisted_main") or stop),
                    f"Invalid exchange record: {dataset} row {index}")
            name = dataset == "szse_name_changes"
            ref = sha256(f'{entry["sha256"]}:{index}'.encode()).hexdigest()
            if start <= cutoff:
                if name:
                    expected["name_events"][exchange, symbol, start, observed > cutoff] += 1
                else:
                    termination = stop if stop and stop <= cutoff else None
                    expected["listing_candidates"][exchange, symbol, start, termination] += 1
                    if observed > cutoff and termination is None:
                        masked.add((exchange, symbol, start, ref))
                    if dataset == "szse_current":
                        expected["current_metadata_snapshot"][exchange, symbol] += 1
            if start <= cutoff and (not stop or stop <= cutoff):
                continue
            kind = "name_change" if name else "listing" if start > cutoff else "termination"
            event = dict(exchange=exchange, symbol=symbol, event_type=kind,
                         event_date=str(stop if kind == "termination" else start),
                         disposition="retain_listing_only" if kind == "termination" else "exclude_event",
                         source_dataset=dataset, source_file=str(path), source_row=index, source_ref=ref,
                         source_sha256=entry["sha256"], source_retrieved_at=entry["retrieved_at"],
                         snapshot_as_of=str(cutoff))
            provider = stocks.get(("sh." if exchange == "SSE" else "sz.") + symbol)
            status = "not_applicable" if name else "missing"
            if not name and provider is not None:
                status = "match" if provider == (str(start), str(stop) if stop else "") else "mismatch"
            events[dataset, index] = event, status
    return expected, masked, events


def reconcile(tables, expected, masked, cutoff):
    listings = Counter()
    pending = masked.copy()
    for row in tables["listing_candidates"]:
        key = row["exchange"], row["symbol"], row["source_listing_date"]
        listings[(*key, row["source_termination_date"])] += 1
        identity = (*key, row.get("source_ref"))
        if identity in pending:
            fields = ("source_dataset", "source_file", "source_row", "source_sha256", "source_retrieved_at",
                      "display_name_at_collection", "listed_at_snapshot")
            require(all(row.get(k) is None for k in fields) and not row["termination_boundary_verified"]
                    and not row["all_listing_intervals_verified"], f"Exposed later status: {key}")
            pending.remove(identity)
    require(not pending and listings == expected["listing_candidates"], "Listing projection mismatch")
    names = Counter()
    for row in tables["name_events"]:
        stamp = datetime.fromisoformat(row["source_retrieved_at"])
        require(stamp.tzinfo is not None, "Missing name event retrieval timezone")
        late = stamp.astimezone(timezone(timedelta(hours=8))).date() > cutoff
        names[row["exchange"], row["symbol"], row["change_date"], late] += 1
        if late:
            require(row.get("display_name_at_collection") is None, "Later display name in historical events")
    require(names == expected["name_events"], "Name event projection mismatch")
    current = Counter((r["exchange"], r["symbol"]) for r in tables["current_metadata_snapshot"])
    require(current == expected["current_metadata_snapshot"], "Current snapshot projection mismatch")


def reconcile_events(events, reported):
    pending = events.copy()
    rows = []
    for item in reported:
        key = item["source_dataset"], item["source_row"]
        require(key in pending, f"Unexpected or duplicate event: {key}")
        original, status = pending.pop(key)
        require(all(item[k] == v for k, v in original.items()), f"Source record mismatch: {key}")
        rows.append({k: original[k] for k in ("exchange", "symbol", "event_type", "event_date",
                                              "disposition", "source_dataset", "source_row")}
                    | {"baostock": status})
    require(not pending, f"Unreported exchange events: {list(pending)[:3]}")
    return rows


def confirm_notices(root, rows):
    """Read pinned issuer disclosures separately from the historical data products."""
    notices = json.loads((root / "config/security-cutoff-notices.json").read_bytes())["notices"]
    evidence = {(n["exchange"], n["symbol"], n["event_date"]): n for n in notices}
    require(len(evidence) == len(notices), "Duplicate notice")
    for row in rows:
        key = row["exchange"], row["symbol"], row["event_date"]
        if row["event_type"] != "termination" or key not in evidence:
            continue
        import pymupdf
        notice = evidence[key]
        body = checked(root, notice["path"], notice["sha256"])
        with pymupdf.open(stream=body, filetype="pdf") as pdf:
            text = re.sub(r"\s+", "", "".join(page.get_text() for page in pdf))
        when = date.fromisoformat(row["event_date"])
        require(re.search(r"(?:证券|股票)代码[:：](?:[0-9]{6}、)*" + row["symbol"] + r"(?![0-9])", text)
                and f"摘牌日期：{when.year}年{when.month}月{when.day}日" in text
                and "编号：" + notice["notice_id"] in text,
                f"Issuer notice differs: {key}")
        row["issuer_notice"] = notice["source_url"]


def audit(root=ROOT):
    root = root.resolve()
    config = json.loads((root / "config/datasets.json").read_bytes())
    cutoff = date.fromisoformat(config["as_of"])

    def manifest(key):
        path = (root / config["datasets"][key]["manifest"]).resolve()
        require(path.is_relative_to(root), "Manifest outside project")
        return json.loads(path.read_bytes())

    meta = manifest("security_metadata")
    report = json.loads(checked(root, meta["report"], meta["report_sha256"]))
    directory = (root / meta["source_snapshot"]).resolve()
    exports = json.loads(checked(root, directory / "manifest.json", report["source_manifest_sha256"]))
    require(all(obj["as_of"] == str(cutoff) for obj in (meta, report, exports)), "Cutoff mismatch")
    require(not (meta["errors"] or report["quarantined_rows"] or exports["errors"]),
            "Unresolved input errors")
    basic, = [item for item in manifest("etf_universe")["files"]
              if Path(item["path"]).name == "query_stock_basic.json"]
    provider = json.loads(checked(root, basic["path"], basic["sha256"]))
    require(len(provider["rows"]) == basic["rows"], "BaoStock row count mismatch")
    expected, masked, events = scan(root, directory, exports, cutoff, provider_index(provider))
    totals = Counter(event["event_type"] for event, _ in events.values())
    require(totals == report["post_cutoff_counts"] == meta["coverage"]["post_cutoff_counts"],
            "Post-cutoff totals mismatch")
    rows = reconcile_events(events, report["post_cutoff_events"])
    confirm_notices(root, rows)
    tables = {}
    for entry in meta["files"]:
        key = entry["dataset"]
        require(key not in tables, f"Duplicate table: {key}")
        tables[key] = pq.read_table(BytesIO(checked(root, entry["path"], entry["sha256"]))).to_pylist()
        require(len(tables[key]) == entry["rows"] == report["staged_counts"][key], f"Row count mismatch: {key}")
    reconcile(tables, expected, masked, cutoff)
    counts = Counter(r["baostock"] for r in rows)
    unsupported = [r["symbol"] for r in rows if r["baostock"] != "match" and not r.get("issuer_notice")]
    return dict(as_of=str(cutoff), metadata_run=Path(meta["output"]).name,
                source_manifest_sha256=report["source_manifest_sha256"], audit_sha256=meta["report_sha256"],
                baostock_sha256=basic["sha256"], post_cutoff=len(rows), counts=totals, exchange_reconciled=True,
                issuer_notices=sum("issuer_notice" in row for row in rows), uncorroborated=unsupported,
                baostock=counts, events=rows, backtest_ready=False)


if __name__ == "__main__":
    try:
        result = audit()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        sys.exit(2 if result["baostock"]["mismatch"] or result["uncorroborated"] else 0)
    except (ValueError, KeyError, TypeError, OSError, ImportError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        sys.exit(2)
