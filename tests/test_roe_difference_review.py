"""ROE difference review never claims a third source that is missing can arbitrate."""
import importlib.util
from pathlib import Path
import unittest

PROJECT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "roe_diff", PROJECT / "scripts/review_roe_difference.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

HTML = """
<table><tr><td>报告期</td><td>2018-09-30</td><td>2018-06-30</td></tr>
<tr><td>净资产收益率(%)</td><td>-280.28</td><td>-76.4</td></tr>
<tr><td>加权平均净资产收益率(%)</td><td>-116.72</td><td>--</td></tr></table>
"""


class RoeDifference(unittest.TestCase):
    def test_parse_sina_two_definitions(self):
        ind = mod.parse_sina_indicators(HTML, "2018-06-30")
        self.assertEqual(ind[mod.ROE_DILUTED], "-76.4")
        self.assertEqual(ind[mod.ROE_WEIGHTED], "--")

    def test_missing_weighted_means_cannot_arbitrate(self):
        ind = {mod.ROE_WEIGHTED: "--", mod.ROE_DILUTED: "-76.4"}
        kind, detail = mod.classify(-55.28, -54.74, ind)
        self.assertEqual(kind, "third_source_weighted_roe_missing_diluted_is_different_definition")
        self.assertEqual(detail["weighted"], "--")
        self.assertEqual(detail["fully_diluted"], "-76.4")

    def test_present_weighted_would_allow_compare(self):
        ind = {mod.ROE_WEIGHTED: "-54.74", mod.ROE_DILUTED: "-76.4"}
        kind, val = mod.classify(-55.28, -54.74, ind)
        self.assertEqual(kind, "third_source_has_weighted_roe_can_compare")
        self.assertEqual(val, "-54.74")


if __name__ == "__main__":
    unittest.main()
