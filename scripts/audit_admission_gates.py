"""Audit the evidence behind the admission gates that keep replays in cash.

The series builder writes ``historical_metadata_verified``,
``lookthrough_verified`` and ``eligible_for_new_positions`` as False, and the
engine refuses new positions without them (fail-closed). Nothing in the
repository currently holds evidence strong enough to justify True, and this
script does not try to manufacture any: per gate it enumerates what evidence
exists, how many independent upstream providers back it, and what would have
to be acquired before the gate could close. It changes no gate behaviour.
"""
from __future__ import annotations

import argparse
import collections
import json
from datetime import datetime, timezone
from pathlib import Path
import sys
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
sys.path.append(str(PROJECT / ".deps/parquet"))

BAOSTOCK_STOCK_BASIC_MARKER = "query_stock_basic.json"
OFFICIAL_SOURCE = "official_exchange_lists"
ETF_PREFIXES = ("51", "52", "56", "58", "15", "16")


def asset_kind(symbol: str) -> str:
    return "etf" if symbol[:2] in ETF_PREFIXES else "stock"


def _read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _latest(directory: Path) -> Path:
    runs = sorted(p for p in Path(directory).iterdir() if p.is_dir())
    if not runs:
        raise FileNotFoundError(f"no runs under {directory}")
    return runs[-1]


def upstream_label(source_file: str) -> str:
    """Classify a reference by its upstream provider endpoint.

    Two pulls from the same provider endpoint are not independent evidence,
    so the label is the endpoint, never the acquisition run.
    """
    text = str(source_file)
    if BAOSTOCK_STOCK_BASIC_MARKER in text or "etf_universe" in text:
        return "baostock_stock_basic"
    if "security_metadata" in text:
        return OFFICIAL_SOURCE
    return Path(text).name or "unknown"


def load_official_listing_candidates(registry):
    manifest = _read_json(PROJECT / registry["datasets"]["security_metadata"]["manifest"])
    entry = next(f for f in manifest["files"] if f.get("dataset") == "listing_candidates")
    import pyarrow.parquet as pq
    table = pq.read_table(entry["path"], columns=[
        "symbol", "source_listing_date", "all_listing_intervals_verified"]).to_pylist()
    rows = {row["symbol"]: row for row in table if row.get("source_listing_date")}
    flags = collections.Counter(str(r.get("all_listing_intervals_verified")) for r in table)
    return {"rows": rows, "flags": dict(flags), "total": len(table)}


def load_listing_supplement(registry):
    manifest = _read_json(PROJECT / registry["datasets"]["listing_supplement"]["manifest"])
    rows = [json.loads(line) for line in Path(manifest["files"][0]["path"])
            .read_text(encoding="utf-8").splitlines() if line.strip()]
    return {"manifest": manifest, "rows": rows,
            "conflicts": manifest.get("date_conflicts_with_official") or []}


def collect_listing_sources(official_rows, supplement_rows, evidence_files):
    """Per-symbol upstream sources and dates, classified by provider endpoint."""
    sources = {}

    def note(symbol, source, listed_on):
        record = sources.setdefault(symbol, {"sources": [], "dates": {}})
        if source not in record["sources"]:
            record["sources"].append(source)
        if listed_on:
            record["dates"][source] = str(listed_on)

    for symbol, row in official_rows.items():
        note(symbol, OFFICIAL_SOURCE, row.get("source_listing_date"))
    for row in supplement_rows:
        note(str(row.get("symbol")), upstream_label(row.get("source_file", "")),
             row.get("provider_listing_date"))
    for entry in evidence_files:
        note(str(entry.get("symbol")), "baostock_stock_basic", entry.get("listed_on"))
    return sources


def audit_listing_gate(sources, scope_symbols, conflicts, official):
    symbols = list(scope_symbols) if scope_symbols else sorted(sources)
    per_symbol, counts, single = [], collections.Counter(), []
    for symbol in symbols:
        record = sources.get(symbol, {"sources": [], "dates": {}})
        counts[len(record["sources"])] += 1
        if len(record["sources"]) <= 1:
            single.append(symbol)
        per_symbol.append({"symbol": symbol, "kind": asset_kind(symbol),
                           "sources": record["sources"],
                           "independent_source_count": len(record["sources"])})
    etf_symbols = [s for s in symbols if asset_kind(s) == "etf"]
    official_etf = sum(1 for s in etf_symbols
                       if OFFICIAL_SOURCE in sources.get(s, {}).get("sources", []))
    gate = {
        "symbols_in_scope": len(symbols),
        "independent_source_distribution":
            {str(k): v for k, v in sorted(counts.items())},
        "symbols_backed_by_at_most_one_provider": len(single),
        "single_source_symbols_preview": single[:12],
        "official_listing_candidates_rows": official["total"],
        "official_interval_verification_flags": official["flags"],
        "official_coverage_of_etf_like_symbols_in_scope": official_etf,
        "official_provider_date_conflicts_on_record": len(conflicts),
        "status": "open_single_source" if single else "unaudited_scope",
        "what_would_close_it": [
            "an official exchange fund list covering ETF listing dates "
            "(current official metadata covers zero ETFs)",
            "a second provider for ETF listing metadata to cross-check",
            "closure of the recorded official-vs-provider date conflicts",
        ],
        "gate_action": "fail_closed_kept",
        "backtest_ready": False,
    }
    return gate, per_symbol


def audit_tracking_gate(evidence_manifest, scope_symbols):
    by_symbol = {str(entry.get("symbol")): entry.get("tracking_index")
                 for entry in evidence_manifest.get("files", [])}
    symbols = [s for s in (scope_symbols or sorted(by_symbol)) if s in by_symbol]
    without = [s for s in symbols if not by_symbol.get(s)]
    return {
        "etf_symbols_in_scope": len(symbols),
        "with_any_tracking_index": len(symbols) - len(without),
        "without_tracking_index": without,
        "declared_gaps": [gap for gap in evidence_manifest.get("readiness_gaps", [])
                          if "tracking" in gap],
        "second_source_available": False,
        "status": "derived_from_name_unverified",
        "what_would_close_it": [
            "an official fund-profile source stating each ETF's tracking "
            "index, replacing the name-derived label",
        ],
        "gate_action": "fail_closed_kept",
        "backtest_ready": False,
    }


def audit_financial_gate(vintage, originals_manifest):
    comparisons = vintage.get("comparisons", [])
    counts = collections.Counter(item["outcome"] for item in comparisons)
    return {
        "figure": vintage.get("figure"),
        "comparisons": len(comparisons),
        "outcome_counts": {key: counts.get(key, 0) for key in
                           ("match", "mismatch", "not_extracted", "no_snapshot_row")},
        "symbols_covered": len({item["symbol"] for item in comparisons}),
        "original_documents_available": len(originals_manifest.get("files", [])),
        "declared_gaps": vintage.get("readiness_gaps", []),
        "verified_declared_by_comparator": vintage.get("financial_values_verified"),
        "status": "comparison_available_but_declared_gaps_open",
        "what_would_close_it": list(vintage.get("readiness_gaps", [])),
        "gate_action": "fail_closed_kept",
        "backtest_ready": False,
    }


def audit_lookthrough_gate(registry):
    return {
        "registered_industry_datasets": [name for name in registry["datasets"]
                                         if "industry" in name.lower()],
        "status": "no_evidence",
        "note": "industry_exposure stays {} and lookthrough_verified False; "
                "the harness keeps the industry cap disabled so this does not "
                "block orders today, but the boolean stays False",
        "what_would_close_it": [
            "a verified industry-classification dataset able to fill "
            "industry_exposure per security",
        ],
        "gate_action": "fail_closed_kept",
        "backtest_ready": False,
    }


def build_audit(registry, official, supplement, evidence_manifest,
                originals_manifest, vintage, scope):
    scope_symbols = scope["included_symbols"] if scope else None
    sources = collect_listing_sources(official["rows"], supplement["rows"],
                                      evidence_manifest.get("files", []))
    listing_gate, per_symbol = audit_listing_gate(
        sources, scope_symbols, supplement["conflicts"], official)
    report = {
        "run_id": None,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "series_scope": scope,
        "gates": {
            "listing_metadata": listing_gate,
            "tracking_index": audit_tracking_gate(evidence_manifest, scope_symbols),
            "financial_original_versions":
                audit_financial_gate(vintage, originals_manifest),
            "industry_lookthrough": audit_lookthrough_gate(registry),
        },
        "as_evidence_orders_expected": 0,
        "conclusion": "Every gate stays fail-closed: no evidence in the "
                      "repository today is strong enough to flip any "
                      "verification boolean, and this audit changes nothing.",
        "backtest_ready": False,
    }
    if scope:
        report["per_symbol"] = per_symbol
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--series", type=Path, default=None,
                        help="snapshot series directory to scope the audit to")
    parser.add_argument("--etf-evidence", type=Path, default=None)
    parser.add_argument("--vintage-run", type=Path, default=None)
    parser.add_argument("--out", type=Path,
                        default=PROJECT / "reports/admission-gate-audit")
    args = parser.parse_args()

    registry = _read_json(PROJECT / "config/datasets.json")
    official = load_official_listing_candidates(registry)
    supplement = load_listing_supplement(registry)
    evidence_dir = args.etf_evidence or _latest(PROJECT / "data/external/etf_evidence")
    evidence = _read_json(evidence_dir / "manifest.json")
    originals = _read_json(
        _latest(PROJECT / "data/external/financial_originals") / "manifest.json")
    vintage = _read_json(
        (args.vintage_run or _latest(PROJECT / "data/external/financial_vintage_checks"))
        / "comparison.json")
    scope = None
    if args.series:
        index = _read_json(args.series / "series.json")
        scope = {"series_id": index["series_id"],
                 "included_symbols": list(index["symbols"]["included"]),
                 "excluded_entries": len(index["symbols"].get("excluded", []))}
    report = build_audit(registry, official, supplement, evidence,
                         originals, vintage, scope)
    run_id = (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
              + "_" + uuid4().hex[:8])
    output = args.out / run_id
    report["run_id"] = run_id
    report["output"] = str(output)
    output.mkdir(parents=True)
    (output / "audit.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    gates = {name: gate["status"] for name, gate in report["gates"].items()}
    print(json.dumps({"output": str(output), "gates": gates}, ensure_ascii=False))


if __name__ == "__main__":
    main()
