"""Admission-gate audit: the gates stay fail-closed and the audit proves it.

The audit must never flip a verification boolean. These tests pin the pure
gate logic: upstream endpoint classification, per-symbol source counting, and
the report structure that keeps every gate ``backtest_ready=False`` with an
explicit ``fail_closed_kept`` action.
"""
from pathlib import Path
import sys
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

import importlib.util

spec = importlib.util.spec_from_file_location(
    "audit_admission_gates", PROJECT / "scripts/audit_admission_gates.py")
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def evidence_files():
    return [
        {"symbol": "510010", "listed_on": "2009-12-15", "tracking_index": "上证180"},
        {"symbol": "511990", "listed_on": "2013-01-15", "tracking_index": None},
    ]


def supplement_rows():
    return [
        {"symbol": "510010", "provider_listing_date": "2009-12-15",
         "source_file": "d:/x/etf_universe/20261029T100916Z_run/query_stock_basic.json"},
        {"symbol": "600000", "provider_listing_date": "1999-11-10",
         "source_file": "d:/x/etf_universe/other_run/query_stock_basic.json"},
    ]


def official_rows():
    return {"600000": {"source_listing_date": "1999-11-10"}}


class UpstreamClassification(unittest.TestCase):
    def test_same_endpoint_pulls_are_one_source(self):
        self.assertEqual(
            audit.upstream_label("d:/x/etf_universe/run/query_stock_basic.json"),
            "baostock_stock_basic")
        self.assertEqual(
            audit.upstream_label("d:/x/etf_universe/other-run/basic.json"),
            "baostock_stock_basic")
        self.assertEqual(audit.upstream_label("d:/x/security_metadata/run/a.parquet"),
                         audit.OFFICIAL_SOURCE)
        self.assertEqual(audit.upstream_label("d:/x/other.json"), "other.json")

    def test_collect_listing_sources_counts_endpoints_not_runs(self):
        sources = audit.collect_listing_sources(
            official_rows(), supplement_rows(), evidence_files())
        self.assertEqual(sources["510010"]["sources"], ["baostock_stock_basic"])
        self.assertEqual(sources["600000"]["sources"],
                         [audit.OFFICIAL_SOURCE, "baostock_stock_basic"])
        self.assertEqual(sources["511990"]["sources"], ["baostock_stock_basic"])


class ListingGate(unittest.TestCase):
    def test_etf_is_single_source_and_official_covers_zero(self):
        sources = audit.collect_listing_sources(
            official_rows(), supplement_rows(), evidence_files())
        gate, per_symbol = audit.audit_listing_gate(
            sources, ["510010", "511990", "600000"], [],
            {"total": 1, "flags": {"False": 1}})
        self.assertEqual(gate["status"], "open_single_source")
        self.assertEqual(gate["independent_source_distribution"], {"1": 2, "2": 1})
        self.assertEqual(gate["official_coverage_of_etf_like_symbols_in_scope"], 0)
        self.assertEqual(gate["gate_action"], "fail_closed_kept")
        self.assertFalse(gate["backtest_ready"])
        self.assertEqual(len(per_symbol), 3)
        etf = next(item for item in per_symbol if item["symbol"] == "510010")
        self.assertEqual(etf["kind"], "etf")
        self.assertEqual(etf["independent_source_count"], 1)


class TrackingGate(unittest.TestCase):
    def test_name_derived_index_stays_unverified(self):
        manifest = {"files": evidence_files(),
                    "readiness_gaps": ["tracking_index_derived_from_name_unverified",
                                       "other_gap"]}
        gate = audit.audit_tracking_gate(manifest, ["510010", "511990"])
        self.assertEqual(gate["with_any_tracking_index"], 1)
        self.assertEqual(gate["without_tracking_index"], ["511990"])
        self.assertEqual(gate["declared_gaps"],
                         ["tracking_index_derived_from_name_unverified"])
        self.assertEqual(gate["status"], "derived_from_name_unverified")
        self.assertFalse(gate["second_source_available"])
        self.assertEqual(gate["gate_action"], "fail_closed_kept")


class FinancialGate(unittest.TestCase):
    def test_comparisons_are_counted_and_gaps_are_kept_open(self):
        vintage = {"figure": "basic EPS", "comparisons": [
            {"symbol": "000695", "outcome": "match"},
            {"symbol": "000695", "outcome": "match"},
            {"symbol": "000001", "outcome": "mismatch"},
            {"symbol": "000002", "outcome": "not_extracted"},
            {"symbol": "000003", "outcome": "no_snapshot_row"}],
            "financial_values_verified": 0,
            "readiness_gaps": ["tolerance_and_rounding_review"]}
        gate = audit.audit_financial_gate(vintage, {"files": list(range(66))})
        self.assertEqual(gate["outcome_counts"],
                         {"match": 2, "mismatch": 1, "not_extracted": 1,
                          "no_snapshot_row": 1})
        self.assertEqual(gate["symbols_covered"], 4)
        self.assertEqual(gate["original_documents_available"], 66)
        self.assertEqual(gate["verified_declared_by_comparator"], 0)
        self.assertEqual(gate["what_would_close_it"], ["tolerance_and_rounding_review"])
        self.assertFalse(gate["backtest_ready"])
        self.assertEqual(gate["status"], "comparison_available_but_declared_gaps_open")


class ReportStructure(unittest.TestCase):
    def build(self, scope):
        registry = {"datasets": {"security_metadata": {}, "listing_supplement": {}}}
        official = {"rows": official_rows(), "flags": {"False": 1}, "total": 1}
        supplement = {"rows": supplement_rows(),
                      "conflicts": [{"symbol": "600018"}]}
        vintage = {"figure": "basic EPS",
                   "comparisons": [{"symbol": "s", "outcome": "match"}],
                   "financial_values_verified": 0, "readiness_gaps": ["g1"]}
        return audit.build_audit(
            registry, official, supplement,
            {"files": evidence_files(), "readiness_gaps": []},
            {"files": []}, vintage, scope)

    def test_audit_keeps_every_gate_fail_closed(self):
        report = self.build(None)
        for gate in report["gates"].values():
            self.assertEqual(gate["gate_action"], "fail_closed_kept")
            self.assertFalse(gate["backtest_ready"])
        self.assertEqual(report["as_evidence_orders_expected"], 0)
        self.assertFalse(report["backtest_ready"])
        self.assertNotIn("per_symbol", report)
        self.assertIn("fail-closed", report["conclusion"])

    def test_scope_adds_a_per_symbol_listing_view(self):
        report = self.build({"series_id": "s", "included_symbols": ["510010"],
                             "excluded_entries": 0})
        self.assertEqual(report["series_scope"]["series_id"], "s")
        self.assertEqual(report["per_symbol"][0]["symbol"], "510010")
        self.assertEqual(report["per_symbol"][0]["independent_source_count"], 1)


if __name__ == "__main__":
    unittest.main()
