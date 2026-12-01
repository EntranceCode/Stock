"""Expanded-universe strict validations are honest about universe scope."""
import json
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
EXPANDED = (PROJECT / "reports/full-validation/expanded-universe-1000"
            / "20261201T125445Z_dd488fe9.json")
FULL = (PROJECT / "reports/full-validation/full-registered-universe"
        / "20261201T130240Z_f7d2136c.json")


class UniverseExpansion(unittest.TestCase):
    def test_expanded_universe_strict_and_grid_complete(self):
        data = json.loads(EXPANDED.read_text(encoding="utf-8"))
        self.assertEqual(data["gates"], "as_evidence_leaves_them")
        self.assertFalse(data["relaxation_scope"])
        self.assertEqual(data["universe_scope"]["declared_symbols"], 920)
        self.assertGreater(data["time_split"]["full"]["orders"], 300)
        self.assertEqual(len(data["pressure_scenarios"]), 9)

    def test_full_pool_run_still_declares_candidate_scope(self):
        data = json.loads(FULL.read_text(encoding="utf-8"))
        self.assertEqual(data["universe_scope"]["declared_symbols"], 3944)
        self.assertFalse(data["universe_scope"]["is_symbol_subset"])
        self.assertFalse(data["universe_scope"]["is_full_registered_universe"],
                         "identity verification covers only 3816 stocks; "
                         "do not call this a full-universe result")
        self.assertEqual(data["gates"], "as_evidence_leaves_them")

    def test_no_effectiveness_claim(self):
        for path in (EXPANDED, FULL):
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertTrue(any("Not evidence of strategy effectiveness" in c
                                for c in data["caveats"]))
