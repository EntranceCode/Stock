"""Offline contract for the single-repository study command."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from hybrid_quant import cli
from scripts import run_study as study


class StudyTests(unittest.TestCase):
    def test_cli_uses_own_checkout_and_forwards_failure(self):
        with patch("subprocess.call", return_value=1) as launch:
            self.assertEqual(cli.main(["study"]), 1)
        self.assertEqual(launch.call_args.kwargs["cwd"], study.ROOT)
        self.assertEqual(Path(launch.call_args.args[0][-1]), study.ROOT / "scripts/run_study.py")

    def test_good_audit_cannot_override_a_changed_frozen_output(self):
        baseline, receipt = study.reference()
        self.assertEqual(len(baseline["outputs"]), 138)
        with TemporaryDirectory() as temp, patch("subprocess.check_output", return_value=json.dumps(receipt)) as audit:
            run = Path(temp)
            changed = dict(baseline, outputs=dict(baseline["outputs"], **{"inputs.json": "0" * 64}))
            (run / "manifest.json").write_text(json.dumps(changed))
            with self.assertRaisesRegex(ValueError, "inputs.json"):
                study.check_run(run, baseline, receipt)
            self.assertIn("-I", audit.call_args.args[0])

    def test_audit_discrepancy_stops_publication(self):
        baseline, receipt = study.reference()
        with patch("subprocess.check_output", return_value=json.dumps(dict(receipt, fills=257))):
            with self.assertRaisesRegex(ValueError, "fills"):
                study.check_run(Path("unused"), baseline, receipt)
