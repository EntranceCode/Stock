"""Index financial snapshots without overwriting source records or filling unknown dates."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
sys.path.append(str(PROJECT / ".deps" / "parquet"))
import pyarrow.parquet as pq


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifests", nargs="+", type=Path)
    args = parser.parse_args()
    registry = json.loads((PROJECT / "config/datasets.json").read_bytes())
    stock_path = PROJECT / registry["datasets"]["stock_daily"]["manifest"]
    stock = json.loads(stock_path.read_bytes())
    expected = {item["symbol"] for item in stock["files"]}
    files, sources, errors = {}, [], []
    unknown_dates = 0
    pages = []
    cutoff = None
    inputs = {}
    for path in args.manifests:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        if not snapshot.get("as_of") or (cutoff and snapshot["as_of"] != cutoff):
            raise ValueError("Financial snapshots have different cutoffs")
        cutoff = snapshot["as_of"]
        if snapshot.get("pages"):
            if pages or snapshot.get("report_name") != "RPT_LICO_FN_CPD":
                raise ValueError("Expected one performance report archive")
            pages = snapshot["pages"]
            if snapshot["stock_manifest_sha256"] != hashlib.sha256(stock_path.read_bytes()).hexdigest():
                raise ValueError("Stock universe changed")
            for page in pages:
                if hashlib.sha256(Path(page["path"]).read_bytes()).hexdigest() != page["sha256"]:
                    raise ValueError("Changed raw financial page")
        sources.append(str(path.resolve()))
        inputs[str(path.resolve())] = hashlib.sha256(path.read_bytes()).hexdigest()
        errors.extend(snapshot.get("errors", []))
        for item in snapshot["files"]:
            symbol = item["symbol"]
            if symbol in files:
                raise ValueError(f"Overlapping snapshots need explicit version resolution: {symbol}")
            if symbol not in expected:
                raise ValueError(f"Unexpected stock outside source pool: {symbol}")
            metadata = pq.ParquetFile(item["path"]).metadata
            if metadata.num_rows != item["rows"]:
                raise ValueError(f"Financial file row count mismatch: {symbol}")
            unknown_dates += item.get("unknown_announcement_rows", 0)
            digest = hashlib.sha256(Path(item["path"]).read_bytes()).hexdigest()
            if item.get("output_sha256", digest) != digest:
                raise ValueError(f"Financial output changed: {symbol}")
            if not snapshot.get("pages"):
                raw = path.resolve().parent / "raw" / f"{symbol}.json"
                if hashlib.sha256(raw.read_bytes()).hexdigest() != item["source_sha256"]:
                    raise ValueError(f"Financial source changed: {symbol}")
                item["source_original_file"] = str(raw)
            files[symbol] = dict(item, output_sha256=digest, report_name=snapshot["report_name"])
            if len(files) % 1000 == 0:
                print("Verified financial file headers", len(files), flush=True)
    missing = sorted(expected - set(files))
    run = "merged_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8]
    output = PROJECT / "data" / "external" / "financials" / run
    output.mkdir(parents=True)
    manifest = {"run_id": run, "output": str(output), "source_manifests": sources,
                "source_manifest_hashes": inputs, "as_of": cutoff, "pages": pages,
                "provider": "Eastmoney current snapshots", "original_vintage_verified": False,
                "rows": sum(item["rows"] for item in files.values()),
                "reports": sorted({item["report_name"] for item in files.values()}),
                "source_error_history": errors, "missing_symbols": missing,
                "complete_snapshot_coverage": not missing, "backtest_ready": False,
                "unknown_announcement_rows": unknown_dates,
                "readiness_gaps": ["original_announcement_vintages_and_restatements", "unknown_announcement_dates",
                                   "historical_share_counts_and_corporate_actions"],
                "files": [files[symbol] for symbol in sorted(files)], "errors": []}
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {"output": str(output), "financial_symbols": len(files), "rows": sum(item["rows"] for item in files.values()),
               "unknown_announcement_rows": unknown_dates, "missing_symbols": missing, "backtest_ready": False}
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=True, indent=2), flush=True)
    if missing:
        raise ValueError("Financial snapshot coverage incomplete")


if __name__ == "__main__":
    main()
