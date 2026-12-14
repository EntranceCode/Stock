import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

EVAL = Path(__file__).resolve().parents[1] / "eval"
sys.path.insert(0, str(EVAL))
import ic
import bt
import size_decomp
import derisk
import size10_oos
from causal_engine import D, Fees, replay
from causal_research import features, price_limits, select_targets, sessions_from_frame
from audit_causal_run import audit


def raw_fixture(days=70, codes=20):
    rows = []
    for day in pd.bdate_range("2024-01-01", periods=days):
        for n in range(codes):
            price = 10 + n / 100
            rows.append({"date": day.date(), "code": f"sh.600{n:03d}", "open": price, "high": price,
                         "low": price, "close": price, "preclose": price, "adj_ratio": 1.,
                         "volume": 100000, "amount": 1000000 + 50000 * n, "turn": 1., "tradestatus": 1,
                         "is_st": 0, "limit_up": 11., "limit_down": 9.})
    return pd.DataFrame(rows)


class CausalityTests(unittest.TestCase):
    def test_future_changes_and_added_future_columns_do_not_change_past_features_or_selections(self):
        raw = raw_fixture()
        cutoff = sorted(raw["date"].unique())[62]
        changed = raw.copy()
        mask = changed["date"] > cutoff
        changed.loc[mask, ["open", "high", "low", "close", "amount"]] *= 3
        changed.loc[mask, "tradestatus"] = 0
        changed["next_open"] = 123456
        full, modified = features(raw), features(changed)
        past = lambda f: f[f["date"].dt.date <= cutoff].reset_index(drop=True)
        pd.testing.assert_frame_equal(past(full), past(modified))
        self.assertNotIn("next_open", full)
        self.assertEqual(select_targets(past(full), n_hold=2, min_xs=20, rebalance="daily"),
                         select_targets(past(modified), n_hold=2, min_xs=20, rebalance="daily"))

    def test_truncation_covers_order_intentions_and_equity_prefix_not_only_formula(self):
        raw = raw_fixture()
        cutoff = sorted(raw["date"].unique())[63]
        records = []
        for source in (raw, raw[raw["date"] <= cutoff]):
            frame = features(source)
            sessions, _ = sessions_from_frame(frame, "2024-01-01", "2024-12-31")
            targets, _ = select_targets(frame, n_hold=2, min_xs=20, rebalance="daily")
            book = replay(sessions, targets, capital=D(20000), fees=Fees(D(0), D(0), D(0)))
            records.append(([r for r in book.decisions if r["date"] <= str(cutoff)], [r for r in book.equity if r["date"] <= str(cutoff)]))
        self.assertTrue(records[0][0])
        self.assertEqual(records[0], records[1])

    def test_next_day_limit_does_not_remove_current_IC_observation(self):
        raw = raw_fixture(codes=1)
        raw["adj"] = raw["close"] * raw["adj_ratio"]
        cutoff = raw.iloc[62]["date"]
        changed = raw.copy()
        changed.loc[63, "close"] = 11
        changed.loc[63, "adj"] = 11
        f1 = ic.build_features(raw, pd.DataFrame())
        f2 = ic.build_features(changed, pd.DataFrame())
        self.assertIn(cutoff, f1["date"].tolist())
        self.assertIn(cutoff, f2["date"].tolist())
        self.assertEqual(f1.loc[f1["date"] == cutoff, "f_size"].iloc[0], f2.loc[f2["date"] == cutoff, "f_size"].iloc[0])

    def test_bad_day_invalidates_all_crossing_labels_without_filtering_prior_signal(self):
        raw = raw_fixture(codes=1)
        raw["adj"] = raw["close"]
        bad = pd.DataFrame([{"code": raw.iloc[61]["code"], "date": raw.iloc[61]["date"]}])
        frame = ic.build_features(raw, bad, filter_tradable=False)
        self.assertTrue(frame.loc[56:61, "fwd5"].isna().all())
        self.assertTrue(np.isfinite(frame.loc[55, "fwd5"]))
        self.assertTrue(np.isfinite(frame.loc[60, "f_size"]))
        self.assertTrue(pd.isna(frame.loc[61, "f_size"]))

    def test_duplicate_input_is_not_silently_keep_last(self):
        raw = raw_fixture(codes=1)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            features(pd.concat([raw, raw.iloc[:1]], ignore_index=True))

    def test_missing_session_starts_new_factor_warmup_without_filling_a_bar(self):
        raw = raw_fixture()
        missing = sorted(raw["date"].unique())[62]
        raw = raw[~((raw["code"] == "sh.600000") & (raw["date"] == missing))]
        frame = features(raw)
        after = frame[(frame["code"] == "sh.600000") & (frame["date"].dt.date > missing)]
        self.assertEqual(after.iloc[0]["n_obs"], 1)
        self.assertTrue(after["f_size"].isna().all())
        self.assertFalse(after["decision_eligible"].any())

    def test_empty_slots_keep_their_cash_budget(self):
        frame = features(raw_fixture())
        targets, _ = select_targets(frame, n_hold=10, min_xs=20)
        self.assertTrue(targets)
        first = next(iter(targets.values()))
        self.assertLess(len(first), 10)
        self.assertAlmostEqual(sum(first.values()), len(first) / 10)

    def test_price_bands_change_on_GEM_reform_date_and_round_half_up(self):
        self.assertEqual(price_limits("sz.300001", "2020-08-21", 10, 0), (11, 9))
        self.assertEqual(price_limits("sz.300001", "2020-08-24", 10, 0), (12, 8))
        self.assertEqual(price_limits("sh.600000", "2024-01-02", 10.15, 0)[0], 11.17)
        self.assertEqual(price_limits("sh.600000", "2024-01-02", 10, 1), (None, None))

    def test_known_biased_library_paths_fail_explicitly(self):
        for function in (bt.eligible, size_decomp.eligible, derisk.simulate, size10_oos.pick):
            with self.assertRaises(RuntimeError):
                function(pd.DataFrame())

    def test_real_command_entry_archives_logs_hashes_and_observed_dates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / "data/raw/year=2024"
            folder.mkdir(parents=True)
            pq.write_table(pa.Table.from_pandas(raw_fixture(), preserve_index=False), folder / "part-00000.parquet")
            result = subprocess.run([sys.executable, "-B", str(EVAL / "bt.py"), "--root", str(root),
                                     "--start", "2024-03-25", "--end", "2024-04-05", "--min-xs", "20", "--n-hold", "2"],
                                    capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
            output = next((root / "reports/causal").iterdir())
            summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
            self.assertFalse(summary["backtest_ready"])
            self.assertEqual(summary["investment_verdict"], "not_evaluated")
            self.assertGreater(summary["factors"]["size"]["fills"], 0)
            self.assertEqual(summary["observed_window"], ["2024-03-25", "2024-04-05"])
            equity = json.loads((output / "size_equity.json").read_text(encoding="utf-8"))
            self.assertEqual(equity[0]["holdings"], {})
            manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
            for entry in manifest["outputs"]:
                self.assertEqual(hashlib.sha256((output / entry["path"]).read_bytes()).hexdigest(), entry["sha256"])
            check = audit(root, output)
            self.assertTrue(check["account_checks_pass"])
            self.assertEqual(check["factors"]["size"]["sessions_reconciled"], len(equity))
            # A forged checksum cannot make a false NAV reconcile with cash.
            equity[-1]["nav"] = str(D(equity[-1]["nav"]) + 1)
            (output / "size_equity.json").write_text(json.dumps(equity), encoding="utf-8")
            for entry in manifest["outputs"]:
                if entry["path"] == "size_equity.json":
                    entry["sha256"] = hashlib.sha256((output / entry["path"]).read_bytes()).hexdigest()
            (output / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "NAV"):
                audit(root, output)
            equity[-1]["nav"] = str(D(equity[-1]["nav"]) - 1)
            holding = next(iter(equity[-1]["holdings"].values()))
            holding["mark"] = str(D(holding["mark"]) + 1)
            equity[-1]["nav"] = str(D(equity[-1]["nav"]) + holding["shares"])
            (output / "size_equity.json").write_text(json.dumps(equity), encoding="utf-8")
            for entry in manifest["outputs"]:
                if entry["path"] == "size_equity.json":
                    entry["sha256"] = hashlib.sha256((output / entry["path"]).read_bytes()).hexdigest()
            (output / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Fresh mark"):
                audit(root, output)


if __name__ == "__main__":
    unittest.main()
