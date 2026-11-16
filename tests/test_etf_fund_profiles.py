"""Independent ETF profile capture and index cross-check, without opening gates.

The second source must be captured verbatim, parsed conservatively, and
compared by exact normalised equality. A disagreement is evidence of a bad
name-derived label, never something to reconcile away or to treat as a pass.
"""
from pathlib import Path
import sys
import unittest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

import importlib.util


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, PROJECT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fetch = load("etf_fund_profiles", "scripts/fetch_etf_fund_profiles.py")
check = load("etf_index_verification", "scripts/build_etf_index_verification.py")


class ProfileParsing(unittest.TestCase):
    def test_adjacent_labels_are_parsed_without_guessing(self):
        html = ("<html>基金全称 测试交易型开放式指数证券投资基金 基金简称 测试ETF "
                "基金代码 510000 基金类型 指数型-股票 发行日期 2009年08月31日 "
                "成立日期/规模 2009年09月25日 / 10亿份 净资产规模 2亿元 "
                "基金管理人 测试基金 业绩比较基准 测试指数 跟踪标的 测试指数 ◆ ◆ "
                "管理费率 0.50%（每年） 托管费率 0.10%（每年） 销售服务费率 ---</html>")
        parsed = fetch.parse_profile(html)
        self.assertEqual(parsed["fund_code"], "510000")
        self.assertEqual(parsed["tracking_index"], "测试指数")
        self.assertEqual(parsed["established_on"], "2009-09-25")
        self.assertEqual(parsed["parse_gaps"], [])

    def test_missing_label_is_a_gap_not_an_invented_value(self):
        parsed = fetch.parse_profile("<html>基金全称 只有名称</html>")
        self.assertIsNone(parsed["tracking_index"])
        self.assertIn("跟踪标的", parsed["parse_gaps"])


class Normalisation(unittest.TestCase):
    def test_generic_suffixes_are_removed_but_modifiers_stay(self):
        self.assertEqual(check.normalize("上证50指数"), "上证50")
        self.assertEqual(check.normalize("上证180公司治理指数"), "上证180公司治理")
        self.assertEqual(check.normalize("中证180 ESG指数"), "中证180ESG")


class Classification(unittest.TestCase):
    def test_all_four_outcomes(self):
        self.assertEqual(check.classify("上证50", {"tracking_index": "上证50指数"}), "match")
        self.assertEqual(check.classify("上证180", {"tracking_index": "上证180公司治理指数"}),
                         "mismatch")
        self.assertEqual(check.classify(None, {"tracking_index": "x"}), "no_derived_index")
        self.assertEqual(check.classify("x", None), "missing_or_unparsed_profile")
        self.assertEqual(check.classify("x", {"tracking_index": None}),
                         "missing_or_unparsed_profile")


class VerificationRows(unittest.TestCase):
    def test_partial_derived_label_is_not_accepted(self):
        evidence = {"files": [
            {"symbol": "510050", "tracking_index": "上证50"},
            {"symbol": "510010", "tracking_index": "上证180"},
            {"symbol": "510020", "tracking_index": None},
        ]}
        profiles = {"files": [
            {"symbol": "510050", "tracking_index": "上证50指数", "sha256": "a"},
            {"symbol": "510010", "tracking_index": "上证180公司治理指数", "sha256": "b"},
            {"symbol": "510020", "tracking_index": "上证超级大盘指数", "sha256": "c"},
        ]}
        rows, counts = check.build_verification(evidence, profiles)
        self.assertEqual(counts, {"match": 1, "mismatch": 1, "no_derived_index": 1})
        by_symbol = {row["symbol"]: row for row in rows}
        self.assertTrue(by_symbol["510050"]["verified"])
        bad = by_symbol["510010"]
        self.assertFalse(bad["verified"])
        self.assertEqual(bad["registered_derived_index"], "上证180")
        self.assertEqual(bad["profile_tracking_index"], "上证180公司治理指数")
        self.assertEqual(bad["profile_sha256"], "b")
        self.assertEqual(by_symbol["510020"]["outcome"], "no_derived_index")


if __name__ == "__main__":
    unittest.main()
