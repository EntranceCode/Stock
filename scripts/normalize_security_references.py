"""Stage official listing dates and name events without inventing historical status."""
from __future__ import annotations
import argparse
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
import unicodedata
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
sys.path.append(str(PROJECT / ".deps/parquet"))
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq


def security_code(value) -> str:
    text = str(value).strip()
    if not re.fullmatch(r"[0-9]{6}", text):
        raise ValueError(f"Invalid security code; do not silently pad or repair: {text}")
    return text


def decode_query_payload(text: str) -> dict:
    """Parse an SSE query payload, tolerating the JSONP-style wrapper."""
    body = text.strip()
    if body.startswith("(") and body.endswith(")"):
        body = body[1:-1]
    return json.loads(body)


def source_date(value, as_of: date) -> date:
    text = str(value).strip()
    if re.fullmatch(r"[0-9]{8}", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        raise ValueError(f"Invalid source date: {text}")
    parsed = date.fromisoformat(text)
    if not date(1990, 1, 1) <= parsed <= as_of:
        raise ValueError(f"Source date outside supported snapshot bounds: {parsed}")
    return parsed


def name_marker(value) -> str:
    if value is None or pd.isna(value):
        return "unknown"
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value))).upper()
    if not text or text == "NAN":
        return "unknown"
    for prefix, marker in [("*ST", "star_ST_name"), ("ST", "ST_name"), ("PT", "PT_name"), ("N", "N_name"), ("C", "C_name")]:
        if text.startswith(prefix):
            return marker
    return "unmarked_name_not_proof_of_normal_status"


def listing_record(row, code_column, name_column, listed_column, terminated_column, exchange, as_of):
    listed = source_date(row[listed_column], as_of)
    terminated = source_date(row[terminated_column], as_of) if terminated_column else None
    if terminated is not None and terminated < listed:
        raise ValueError("Termination precedes listing")
    if pd.isna(row[name_column]) or not str(row[name_column]).strip():
        raise ValueError("Missing security name")
    return {"symbol": security_code(row[code_column]), "exchange": exchange, "source_listing_date": listed,
            "source_termination_date": terminated, "display_name_at_collection": str(row[name_column]),
            "listed_at_snapshot": terminated is None, "termination_boundary_verified": False,
            "all_listing_intervals_verified": False}


def name_event(row, as_of):
    before, after = row["变更前简称"], row["变更后简称"]
    if pd.isna(before) or pd.isna(after) or not str(before).strip() or not str(after).strip():
        raise ValueError("Name event lacks its historical before/after names")
    return {"symbol": security_code(row["证券代码"]), "exchange": "SZSE", "change_date": source_date(row["变更日期"], as_of),
            "name_before": str(before), "name_after": str(after),
            "name_marker_before": name_marker(before), "name_marker_after": name_marker(after),
            "display_name_at_collection": str(row["证券简称"]),
            "regulatory_status_verified": False, "announcement_time_verified": False}


def collection_day(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("Source timestamp must include its timezone")
    return stamp.astimezone(timezone(timedelta(hours=8))).date()


def project_row(row, identity, as_of, collected):
    """Validate the complete export row before separating out-of-window events."""
    dataset = identity["source_dataset"]
    ref = hashlib.sha256(f"{identity['source_sha256']}:{identity['source_row']}".encode()).hexdigest()

    def exclusion(record, kind, day, disposition="exclude_event"):
        return {**identity, "source_ref": ref, "symbol": record["symbol"], "exchange": record["exchange"],
                "event_type": kind, "event_date": day.isoformat(), "disposition": disposition}

    if dataset == "szse_name_changes":
        event = name_event(row, collected)
        if event["change_date"] > as_of:
            return None, None, None, exclusion(event, "name_change", event["change_date"])
        if collected > as_of:
            event["display_name_at_collection"] = None
        return None, {**event, **identity}, None, None

    if dataset == "sse_current":
        end = None if str(row.get("DELIST_DATE") or "-").strip() in ("", "-") else "DELIST_DATE"
        columns = ("A_STOCK_CODE", "COMPANY_ABBR", "LIST_DATE", end, "SSE")
    elif dataset == "szse_current":
        columns = ("A股代码", "A股简称", "A股上市日期", None, "SZSE")
    elif dataset == "szse_delisted":
        columns = ("证券代码", "证券简称", "上市日期", "终止上市日期", "SZSE")
    elif dataset == "sse_delisted_main":
        columns = ("原公司代码", "原公司简称", "上市日期", "终止上市日期", "SSE")
    else:
        raise ValueError("Unexpected source dataset")
    record = listing_record(row, *columns, collected)
    listed, terminated = record["source_listing_date"], record["source_termination_date"]
    if listed > as_of:
        return None, None, None, exclusion(record, "listing", listed)
    excluded = None
    if terminated and terminated > as_of:
        excluded = exclusion(record, "termination", terminated, "retain_listing_only")
        record["source_termination_date"] = None

    snapshot = None
    if dataset == "szse_current":
        snapshot = {**identity, "symbol": record["symbol"], "exchange": "SZSE",
                    "industry_current_snapshot_only": row.get("所属行业"),
                    "total_A_shares_current_snapshot_only": row.get("A股总股本"),
                    "float_A_shares_current_snapshot_only": row.get("A股流通股本"),
                    "name_current_snapshot_only": record["display_name_at_collection"],
                    "historical_values_verified": False}

    record.update(identity, source_ref=ref)
    if collected > as_of:
        record["display_name_at_collection"] = None
        if record["source_termination_date"] is None:
            # Both export lists get the same treatment. A filename or even the
            # presence of a status mask could otherwise reveal later delistings.
            record["listed_at_snapshot"] = None
            for key in ("source_file", "source_sha256", "source_row", "source_retrieved_at", "source_dataset"):
                record[key] = None
    return record, None, snapshot, excluded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--excel-library-path", type=Path, help="Bundled pure-Python openpyxl package directory")
    args = parser.parse_args()
    if args.excel_library_path:
        sys.path.append(str(args.excel_library_path.resolve()))
    source = args.source.resolve()
    source_manifest = (source / "manifest.json").read_bytes()
    original = json.loads(source_manifest)
    as_of = date.fromisoformat(original["as_of"])
    registry = json.loads((PROJECT / "config/datasets.json").read_bytes())
    if registry.get("as_of") and as_of != date.fromisoformat(registry["as_of"]):
        raise ValueError("Source and registry cutoffs differ")
    required = {"szse_current", "sse_current", "szse_delisted", "sse_delisted_main", "szse_name_changes"}
    if (original.get("errors") or original.get("all_requests_succeeded") is not True
            or Counter(f["dataset"] for f in original["files"]) != Counter(required)):
        raise ValueError("Incomplete exchange exports or acquisition errors")
    run = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8]
    output = PROJECT / "data/external/security_metadata" / run
    output.mkdir(parents=True)
    listings, events, current_snapshots, errors, sheets, exclusions = [], [], [], [], [], []
    for entry in original["files"]:
        path = (source / Path(entry["path"]).name).resolve()
        if path.parent != source or entry.get("http_status") != 200:
            raise ValueError("Invalid source file or unsuccessful request")
        collected = collection_day(entry["retrieved_at"])
        if collected < as_of:
            raise ValueError("Source collected before the requested cutoff")
        if hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
            raise ValueError("Source export hash changed")
        dataset = entry["dataset"]
        try:
            if path.suffix == ".json":
                # The SSE current list is a JSON query, not an Excel export.
                payload = decode_query_payload(path.read_text(encoding="utf-8"))
                rows = (payload.get("pageHelp") or {}).get("data")
                if not isinstance(rows, list) or not rows:
                    raise ValueError("SSE current query payload carries no rows")
                frame = pd.DataFrame(rows, dtype=str)
                sheets.append({"dataset": dataset, "sheet": "pageHelp.data", "rows": len(frame),
                               "columns": list(frame.columns)})
            else:
                frames = pd.read_excel(path, sheet_name=None, dtype=str, engine="xlrd" if path.suffix == ".xls" else "openpyxl")
                if len(frames) != 1:
                    raise ValueError("Unexpected multiple sheets; inspect mapping explicitly")
                sheet_name, frame = next(iter(frames.items()))
                sheets.append({"dataset": dataset, "sheet": sheet_name, "rows": len(frame), "columns": list(frame.columns)})
            if frame.empty or entry.get("rows", len(frame)) != len(frame):
                raise ValueError("Source export is empty or has an unexpected row count")
            for source_row, (_, row) in enumerate(frame.iterrows(), 2):
                identity = {"source_file": str(path), "source_sha256": entry["sha256"], "source_row": source_row,
                            "source_retrieved_at": entry["retrieved_at"], "snapshot_as_of": str(as_of), "source_dataset": dataset}
                try:
                    listing, event, snapshot, excluded = project_row(row, identity, as_of, collected)
                    if listing:
                        listings.append(listing)
                    if event:
                        events.append(event)
                    if snapshot:
                        current_snapshots.append(snapshot)
                    if excluded:
                        exclusions.append(excluded)
                except (ValueError, KeyError) as exc:
                    errors.append({**identity, "reason": str(exc), "raw_record": row.fillna("").to_dict()})
        except Exception as exc:
            errors.append({"source_file": str(path), "dataset": dataset, "reason": str(exc)})
    # Hide source file grouping without reordering multiple intervals of one symbol.
    listings.sort(key=lambda item: item["symbol"])
    listing_frame, event_frame, snapshot_frame = map(pd.DataFrame, (listings, events, current_snapshots))
    if listing_frame.empty or event_frame.empty:
        raise ValueError("No listing/name event data staged; inspect source and dependencies")
    listing_frame["source_row"] = listing_frame["source_row"].astype("Int64")
    listing_frame["multiple_listing_records_require_review"] = listing_frame.duplicated(["exchange", "symbol"], keep=False)
    event_frame["multiple_events_same_day_require_review"] = event_frame.duplicated(["exchange", "symbol", "change_date"], keep=False)
    provenance = {"source_snapshot": str(source), "as_of": str(as_of), "backtest_ready": False,
                  "readiness_gaps": ["full_exchange_and_lifecycle_coverage", "delisting_date_boundary_and_relisting",
                                     "historical_initial_status_and_risk_warning", "historical_suspensions_and_execution_eligibility",
                                     "historical_industry_and_share_counts", "original_status_announcement_time"],
                  "usage": "Listing dates are candidates; name prefixes are observations, not verified regulatory or trading status"}
    files = []
    for name, frame in [("listing_candidates", listing_frame), ("name_events", event_frame), ("current_metadata_snapshot", snapshot_frame)]:
        table = pa.Table.from_pandas(frame, preserve_index=False)
        table = table.replace_schema_metadata({**(table.schema.metadata or {}), b"stock.provenance": json.dumps(provenance).encode()})
        destination = output / f"{name}.parquet"
        pq.write_table(table, destination, compression="zstd")
        files.append({"dataset": name, "rows": len(frame), "path": str(destination), "sha256": hashlib.sha256(destination.read_bytes()).hexdigest()})
    local_manifest = json.loads((PROJECT / registry["datasets"]["stock_daily"]["manifest"]).read_text(encoding="utf-8"))
    local = {item["symbol"]: item for item in local_manifest["files"]}
    codes = set(listing_frame.symbol)
    retired_a = set(listing_frame.loc[listing_frame.source_termination_date.notna() & listing_frame.symbol.str.startswith(("00", "30", "60", "68")), "symbol"])
    research_start = date(2018, 1, 1)
    research_end = min(as_of, max(date.fromisoformat(item["end"]) for item in local.values()))
    retired_during_research = {row["symbol"] for row in listings if row["symbol"] in retired_a
                              and row["source_termination_date"] is not None
                              and row["source_termination_date"] >= research_start and row["source_listing_date"] <= research_end}
    conflicts = []
    for row in listings:
        if row["symbol"] in local:
            start, end = map(date.fromisoformat, (local[row["symbol"]]["start"], local[row["symbol"]]["end"]))
            if start < row["source_listing_date"] or (row["source_termination_date"] and end > row["source_termination_date"]):
                conflicts.append({"symbol": row["symbol"], "local_first": str(start), "local_last": str(end),
                                  "source_listing": str(row["source_listing_date"]), "source_termination": str(row["source_termination_date"]) if row["source_termination_date"] else None,
                                  "reason": "Dates disagree; source/venue/prelisting/relisting semantics require review, no bars removed"})
    cutoff_counts = dict(sorted(Counter(item["event_type"] for item in exclusions).items()))
    report = {"generated_at": datetime.now(timezone.utc).isoformat(), "output": str(output), "as_of": str(as_of), "backtest_ready": False,
              "source_manifest_sha256": hashlib.sha256(source_manifest).hexdigest(),
              "source_sheets": sheets, "staged_counts": {item["dataset"]: item["rows"] for item in files},
              "name_event_start": str(event_frame.change_date.min()), "name_event_end": str(event_frame.change_date.max()),
              "local_codes_with_listing_reference": len(set(local) & codes), "local_codes_without_listing_reference": sorted(set(local) - codes),
              "delisted_A_codes_in_sources": len(retired_a), "delisted_A_codes_missing_local_prices": sorted(retired_a - set(local)),
              "research_window_candidate": [str(research_start), str(research_end)],
              "retired_A_codes_overlapping_research": len(retired_during_research),
              "retired_A_codes_overlapping_research_missing_local_prices": sorted(retired_during_research - set(local)),
              "multiple_listing_record_rows": int(listing_frame.multiple_listing_records_require_review.sum()),
              "multiple_name_events_same_day_rows": int(event_frame.multiple_events_same_day_require_review.sum()),
              "post_cutoff_events": exclusions, "post_cutoff_counts": cutoff_counts,
              "date_conflicts": conflicts, "quarantined_rows": errors, "readiness_gaps": provenance["readiness_gaps"]}
    # Each version keeps its own audit; the reports directory is only a latest-view copy.
    audit_path = output / "audit.json"
    audit_text = json.dumps(report, ensure_ascii=False, indent=2)
    audit_path.write_text(audit_text, encoding="utf-8")
    coverage = {
        "local_codes_with_listing_reference": report["local_codes_with_listing_reference"],
        "local_codes_without_listing_reference": len(report["local_codes_without_listing_reference"]),
        "research_window_candidate": report["research_window_candidate"],
        "retired_A_codes_overlapping_research": report["retired_A_codes_overlapping_research"],
        "retired_A_codes_overlapping_research_missing_local_prices": len(report["retired_A_codes_overlapping_research_missing_local_prices"]),
        "post_cutoff_counts": cutoff_counts,
        "listing_date_conflicts": len(conflicts),
        "multiple_listing_record_rows": report["multiple_listing_record_rows"],
    }
    manifest = {**provenance, "cutoff_policy": "exchange_events_v1", "output": str(output), "files": files, "errors": errors,
                "coverage": coverage, "report": str(audit_path),
                "report_sha256": hashlib.sha256(audit_path.read_bytes()).hexdigest()}
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    labels = {"listing": "上市", "termination": "退市", "name_change": "更名"}
    detail = "\n".join(
        f"| {item['exchange']} | {item['symbol']} | {item['event_date']} | {labels[item['event_type']]} | "
        f"{item['source_dataset']} #{item['source_row']} | "
        f"{'仅保留上市日候选' if item['disposition'] == 'retain_listing_only' else '整条排除'} |"
        for item in exclusions)
    markdown = f"""# 交易所证券元信息审计

生成于 {report['generated_at']}，研究截止日为 {as_of}。仅用于核验。正式历史回测仍受准入限制。

| 产物 | 行数 |
| --- | ---: |
| 上市及终止日期候选 | {len(listing_frame):,} |
| 历史名称事件 | {len(event_frame):,} |
| 采集时行业与股本快照 | {len(snapshot_frame):,} |

## 截止日隔离

共有 {len(exclusions)} 条期后事件。另有 {len(errors)} 条未解决的来源异常。完整证据见[逐行审计](security-reference-audit.json)。

| 交易所 | 代码 | 事件日 | 类型 | 来源与行号 | 处理 |
| --- | --- | --- | --- | --- | --- |
{detail}

期后上市与更名事件不进入历史表。期后退市只保留截止日前的上市日候选。对截止日后采集且截止日尚无终止记录的证券，名称、状态和能识别退市文件的字段统一留空。可用原文件 SHA-256 和行号计算 source_ref 核对出处。行业、股本和当前名称快照不能回填历史。

## 剩余限制

历史名称区间为 {report['name_event_start']} 至 {report['name_event_end']}。名称前缀无法证明监管状态或成交资格。

本地 {len(local):,} 个股票代码中，{report['local_codes_with_listing_reference']:,} 个取得交易所上市日期候选，{len(report['local_codes_without_listing_reference']):,} 个未匹配。交易所来源中有 {len(retired_a):,} 个退市 A 股代码，其中 {len(report['delisted_A_codes_missing_local_prices']):,} 个没有本地价格文件。

在 {research_start} 至 {research_end} 区间，{len(retired_during_research):,} 个退市 A 股代码的挂牌区间与研究期重叠，其中 {len(retired_during_research - set(local)):,} 个缺本地行情。来源仍未覆盖所有板块及多次挂牌历史。

价格日期与候选挂牌区间冲突 {len(conflicts):,} 条，重复挂牌记录 {report['multiple_listing_record_rows']:,} 条，同日名称事件 {report['multiple_name_events_same_day_rows']:,} 条。保留冲突和原始价格。最后可交易日需要公告与停复牌证据。
"""
    (output / "audit.md").write_text(markdown, encoding="utf-8")
    if errors:
        raise SystemExit(f"{len(errors)} unresolved exchange errors. Inspect {audit_path}")
    (PROJECT / "reports/security-reference-audit.json").write_text(audit_text, encoding="utf-8")
    (PROJECT / "reports/security-reference-audit.md").write_text(markdown, encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("output", "staged_counts", "local_codes_with_listing_reference", "delisted_A_codes_in_sources", "multiple_listing_record_rows", "multiple_name_events_same_day_rows")}, ensure_ascii=True, indent=2))
    print("Post-cutoff events", cutoff_counts, "quarantined", len(errors), "date conflicts", len(conflicts), "missing retired A-share prices", len(retired_a - set(local)))


if __name__ == "__main__":
    main()
