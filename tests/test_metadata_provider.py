"""Provider dates must respect the registered research horizon in both builders."""
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest

from parquet_support import PARQUET_STACK_AVAILABLE, PARQUET_STACK_SKIP_REASON, pa, pq
from scripts import build_delisting_boundary_evidence as boundaries
from scripts import build_listing_supplement_evidence as supplement


@unittest.skipUnless(PARQUET_STACK_AVAILABLE, PARQUET_STACK_SKIP_REASON)
class ProviderMetadataTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "config").mkdir()
        self.provider = self.root / "query_stock_basic.json"
        rows = [
            ["sz.000001", "A", "1991-04-03", "2024-07-01", "1", "0"],
            ["sh.000001", "Index", "1991-07-15", "", "2", "1"],
            ["sz.000002", "B", "2024-07-01", "", "1", "1"],
            ["sh.600000", "C", "2024-06-30", "", "1", "1"],
            ["sh.000003", "Wrong venue", "2001-01-02", "", "1", "1"],
            ["sz.000004", "Fund", "2001-01-02", "", "5", "1"],
            ["sz.000005", "D", "2001-01-02", "2024-06-30", "1", "0"],
            ["sh.000005", "Wrong venue", "2001-01-02", "2024-06-01", "1", "0"],
            ["sz.000006", "E", "2001-01-02", "2024-07-01", "1", "0"],
        ]
        self.provider.write_text(json.dumps({"rows": rows}), encoding="utf8")
        candidates = self.root / "listing_candidates.parquet"
        pq.write_table(pa.Table.from_pylist([
            dict(symbol=code, exchange="SZSE", source_listing_date=date(2001, 1, 2),
                 source_termination_date=date(2024, 6, 30),
                 termination_boundary_verified=False, source_file="official.xlsx")
            for code in ("000005", "000006")
        ]), candidates)
        self.config = {"as_of": "2024-12-31", "datasets": {}}
        self.metadata = {"as_of": "2024-06-30", "files": [
            dict(dataset="listing_candidates", path=str(candidates), rows=2,
                 sha256=supplement.sha256(candidates))]}
        for key, manifest in {
            "stock_daily": {"files": [dict(symbol=s) for s in
                                      ("000001", "000002", "000003", "000004", "600000")]},
            "security_metadata": self.metadata,
            "etf_universe": {"files": [dict(path=str(self.provider), rows=len(rows),
                                             sha256=supplement.sha256(self.provider))]},
        }.items():
            path = self.root / (key + ".json")
            path.write_text(json.dumps(manifest), encoding="utf8")
            self.config["datasets"][key] = {"manifest": path.name}
        (self.root / "config/datasets.json").write_text(json.dumps(self.config), encoding="utf8")

    def records(self, builder):
        manifest, _ = builder.build(self.root)
        self.assertEqual(manifest["as_of"], "2024-06-30")
        rows = Path(manifest["files"][0]["path"]).read_text(encoding="utf8").splitlines()
        return manifest, {row["symbol"]: row for row in map(json.loads, rows)}

    def test_no_future_dates_current_status_or_wrong_security_in_listing_references(self):
        manifest, rows = self.records(supplement)
        self.assertEqual(manifest["still_without_reference"], ["000002", "000003", "000004"])
        self.assertEqual(rows["600000"]["provider_listing_date"], "2024-06-30")
        self.assertEqual(rows["000001"]["provider_code"], "sz.000001")
        self.assertEqual(rows["000001"]["provider_listing_date"], "1991-04-03")
        self.assertIsNone(rows["000001"]["provider_out_date"])
        self.assertNotIn("provider_status", rows["000001"])

    def test_earlier_config_cutoff_and_exchange_specific_boundary_comparison(self):
        self.config["as_of"], self.metadata["as_of"] = self.metadata["as_of"], self.config["as_of"]
        (self.root / "config/datasets.json").write_text(json.dumps(self.config), encoding="utf8")
        (self.root / "security_metadata.json").write_text(json.dumps(self.metadata), encoding="utf8")
        manifest, rows = self.records(boundaries)
        self.assertIs(rows["000005"]["provider_agrees_with_official"], True)
        self.assertEqual(rows["000005"]["provider_termination_date"], "2024-06-30")
        self.assertIsNone(rows["000006"]["provider_termination_date"])
        self.assertIsNone(rows["000006"]["provider_agrees_with_official"])
        self.assertEqual(manifest["boundary_decidable"], 0)

    def test_tampered_provider_file_blocks_both_builders(self):
        with self.provider.open("ab") as output:
            output.write(b" ")
        for builder in (supplement, boundaries):
            with self.subTest(builder=builder.__name__), self.assertRaisesRegex(ValueError, "SHA-256"):
                builder.build(self.root)
        self.assertFalse((self.root / "data/external").exists())
