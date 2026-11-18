"""Tolerance review reports whether any match actually needed the tolerance."""
import importlib.util
from pathlib import Path
import unittest

PROJECT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "tolerance", PROJECT / "scripts/review_financial_tolerance.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class ToleranceReview(unittest.TestCase):
    def test_all_exact_means_tolerance_unused(self):
        rows = [{"symbol": "a", "report_period": "2018", "eps_stored": 0.11,
                 "eps_values_on_label_row": [0.11, 0.2]},
                {"symbol": "b", "report_period": "2019", "eps_stored": -0.06,
                 "eps_values_on_label_row": [-0.06, -0.07]}]
        counts, details = mod.classify_gaps(rows, 0.005)
        self.assertEqual(counts, {"exact": 2, "nonzero_within_tolerance": 0,
                                  "outside_tolerance": 0})
        self.assertEqual([d["bucket"] for d in details], ["exact", "exact"])

    def test_nonzero_within_tolerance_is_detected(self):
        rows = [{"symbol": "a", "report_period": "2018", "eps_stored": 0.1101,
                 "eps_values_on_label_row": [0.11]}]
        counts, _ = mod.classify_gaps(rows, 0.005)
        self.assertEqual(counts["nonzero_within_tolerance"], 1)

    def test_outside_tolerance_flagged(self):
        rows = [{"symbol": "a", "report_period": "2018", "eps_stored": 9.9,
                 "eps_values_on_label_row": [1.0]}]
        counts, _ = mod.classify_gaps(rows, 0.005)
        self.assertEqual(counts["outside_tolerance"], 1)


if __name__ == "__main__":
    unittest.main()
