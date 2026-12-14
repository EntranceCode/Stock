import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("ths_probe", Path(__file__).with_name("ths_probe.py"))
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class ProbeTests(unittest.TestCase):
    def row(self):
        return {"date_ms": probe.epoch("2024-06-03"), "open_price": 10, "high_price": 11,
                "low_price": 9, "close_price": 10.5, "volume": 123, "turnover": 1280}

    def normalize(self, rows, code=0):
        return probe.normalize({"code": code, "data": {"item": rows}}, "600000.SH", "2024-06-01", "2024-06-30")

    def test_units_and_unknown_state_remain_explicit(self):
        row = self.normalize([self.row()])[0]
        self.assertEqual((row["date"], row["volume"], row["amount"]), ("2024-06-03", 123, 1280))
        self.assertTrue(all(row[key] is None for key in probe.MISSING))

    def test_duplicate_and_outside_dates_are_rejected(self):
        for rows in ([self.row(), self.row()], [{**self.row(), "date_ms": probe.epoch("2024-07-01")} ]):
            with self.assertRaises(ValueError):
                self.normalize(rows)

    def test_missing_turnover_does_not_become_zero(self):
        with self.assertRaises(ValueError):
            self.normalize([{**self.row(), "turnover": None}])

    def test_http_success_does_not_override_business_failure(self):
        for code in (2003, False):
            with self.assertRaises(ValueError):
                self.normalize([self.row()], code)

    def test_bad_ohlc_and_nonfinite_values_are_rejected(self):
        for changes in ({"low_price": 12}, {"close_price": float("nan")}, {"volume": -1}):
            with self.assertRaises(ValueError):
                self.normalize([{**self.row(), **changes}])

    def test_capture_blocks_redirects_and_redacts_echoed_credential(self):
        with tempfile.TemporaryDirectory() as directory, patch("requests.Session") as factory:
            response = Mock(status_code=200, content=b'{"code":2003,"debug":"secret-fixture"}', headers={"Set-Cookie": "private", "Content-Type": "application/json"})
            factory.return_value.get.return_value = response
            capture = probe.Capture(Path(directory), "secret-fixture")
            result = capture.get("auth", "/api/a-share/prices/historical", {})
            self.assertEqual(result["code"], 2003)
            self.assertFalse(factory.return_value.get.call_args.kwargs["allow_redirects"])
            self.assertTrue(capture.evidence[0]["credential_redacted"])
            self.assertNotIn("Set-Cookie", capture.evidence[0]["response_headers"])
            self.assertNotIn("secret-fixture", (Path(directory) / "auth.response.bin").read_text())

    def test_missing_key_stops_after_first_auth_failure_and_preserves_report(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(probe, "api_key", return_value=""), patch.object(probe, "Capture") as factory:
            root = Path(directory)
            (root / "collect").mkdir()
            (root / "collect/collect.py").touch()
            factory.return_value.evidence = []
            factory.return_value.get.return_value = {"code": 2003, "data": None}
            self.assertEqual(probe.main(["--root", str(root)]), 2)
            factory.return_value.get.assert_called_once()
            report = json.loads(next((root / "data/provider_pilots/ths").glob("*/report.json")).read_text(encoding="utf-8"))
            self.assertEqual(report["state"], "authentication_required_or_invalid")
            self.assertFalse(report["backtest_ready"])


if __name__ == "__main__":
    unittest.main()
