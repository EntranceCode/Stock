"""Offline checks for inventory movement, integrity and refusal to overwrite."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from parquet_support import PARQUET_STACK_AVAILABLE, PARQUET_STACK_SKIP_REASON
from scripts import evidence_archive as archive


class EvidenceArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "stock.zip"
        self.target = self.root / "recovered"

    def pack(self, files, extra=None):
        old = self.root / "original"
        index = dict(schema=archive.VERSION, roots=dict(project=str(old),
                     lab=str(self.root / "lab"), quotes=str(self.root / "quotes")),
                     files={name: archive.digest(body) for name, body in files.items()},
                     registry_entries=1)
        with ZipFile(self.path, "x") as bundle:
            for name, body in files.items():
                bundle.writestr(name, body)
            if extra:
                bundle.writestr(extra, b"not indexed")
            bundle.writestr(archive.INDEX, json.dumps(index))
        self.path.with_suffix(".sha256").write_text(archive.file_hash(self.path), encoding="ascii")

    def test_historical_roots_are_provenance_only(self):
        original = self.root / "unavailable"
        base = self.root / "current"
        for rel in ("data/raw/year=2025/part-01.parquet", "data/ext2005root/data/raw/year=2020/part-01.parquet",
                    "stocks/000001_daily.parquet"):
            with self.subTest(rel=rel):
                path, src = archive.local_input(original / rel, original, base, rel.startswith("stocks/"))
                self.assertEqual(src, base / rel)
                self.assertEqual(path.as_posix(), rel)
        for rel in ("../stocks/a.parquet", "data/raw/year=2020/../secret.parquet", "data/raw/year=2020/x.txt"):
            with self.assertRaises(ValueError):
                archive.local_input(original / rel, original, base, False)

    def test_archive_and_external_checksum_must_agree(self):
        self.pack({"payload": b"data"})
        self.assertEqual(len(archive.unpack(self.path)["files"]), 1)
        with self.path.open("ab") as stream:
            stream.write(b"changed")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            archive.unpack(self.path)

    def test_extra_files_are_rejected_before_extraction(self):
        self.pack({"payload": b"data"}, "extra")
        with self.assertRaisesRegex(ValueError, "inventory"):
            archive.unpack(self.path, self.target)
        self.assertFalse(self.target.exists())

    def test_no_overwriting_original_or_previous_restore(self):
        self.target.mkdir()
        user_file = self.target / "keep"
        user_file.write_bytes(b"keep")
        with self.assertRaises(FileExistsError):
            archive.restore(self.path, self.target)
        self.assertEqual(user_file.read_bytes(), b"keep")

    def test_unsafe_paths(self):
        for path in ("../escape", "data/../user", "C:/test", "data\\test", "data/CON.txt",
                     "a/b:stream", "/absolute", "root//name", "data/a."):
            with self.subTest(path=path), self.assertRaises(ValueError):
                archive.safe_name(path)

    def test_same_pass_count_does_not_hide_different_failures(self):
        check = dict(dataset="stock_daily", criterion="coverage", passed=False,
                     detail="3 days missing", evidence="old/data")
        expected = archive.criterion_results([{"criteria": [check]}], "old")
        check["evidence"] = "new/data"
        self.assertEqual(expected, archive.criterion_results([{"criteria": [check]}], "new"))
        check["detail"] = "4 days missing"
        self.assertNotEqual(expected, archive.criterion_results([{"criteria": [check]}], "new"))
        check["evidence"] = "evaluation error"
        with self.assertRaises(ValueError):
            archive.criterion_results([{"criteria": [check]}], "new")

    @unittest.skipUnless(PARQUET_STACK_AVAILABLE, PARQUET_STACK_SKIP_REASON)
    def test_restore_rebases_paths_and_only_updates_matching_hashes(self):
        def encode(data):
            return json.dumps(data).encode()
        payload = b'{"row": 1}\n'
        path = self.root / "original/data/test.jsonl"
        manifest = encode({"files": [{"path": str(path), "rows": 1, "sha256": archive.digest(payload)}]})
        reference = encode({"path": str(path), "sha256": archive.digest(manifest), "stale": "0" * 64})
        self.pack({"config/datasets.json": encode({"datasets": {"test": {"manifest": "data/manifest.json"}}}),
                   "data/manifest.json": manifest, "data/test.jsonl": payload,
                   archive.REPORTS[0]: reference, archive.REPORTS[1]: reference})
        self.assertTrue(archive.restore(self.path, self.target)["passed"])
        report = archive.read(self.target / archive.REPORTS[0])
        self.assertEqual(report["path"], str(self.target / "data/test.jsonl"))
        self.assertEqual(report["sha256"], archive.file_hash(self.target / "data/manifest.json"))
        self.assertEqual(report["stale"], "0" * 64)
        with ZipFile(self.path) as bundle:
            self.assertEqual(bundle.read("data/manifest.json"), manifest)
