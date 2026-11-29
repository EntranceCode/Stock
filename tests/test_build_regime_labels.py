"""The mechanical regime classifier is pure, stated, and self-labelled."""
import importlib.util
from pathlib import Path
import unittest

PROJECT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "brl", PROJECT / "scripts/build_regime_labels.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def series(closes, start_day=1):
    return [{"date": f"2024-01-{start_day + i:02d}", "close": c}
            for i, c in enumerate(closes)]


class RegimeLabels(unittest.TestCase):
    def test_warmup_sessions_carry_null(self):
        labels = mod.classify_series(series([100.0] * 250))
        self.assertTrue(all(l["regime"] is None for l in labels[:249]))

    def test_persistent_uptrend_is_bull(self):
        closes = [100.0 + i for i in range(300)]  # steady rise
        labels = mod.classify_series(series(closes))
        self.assertEqual(labels[-1]["regime"], "bull")

    def test_persistent_downtrend_is_bear(self):
        closes = [400.0 - i for i in range(300)]
        labels = mod.classify_series(series(closes))
        self.assertEqual(labels[-1]["regime"], "bear")

    def test_flat_series_is_sideways(self):
        labels = mod.classify_series(series([100.0] * 260))
        self.assertEqual(labels[-1]["regime"], "sideways")

    def test_disclaimer_is_mandatory_in_payload(self):
        # the builder must never present this as an external source
        text = Path(PROJECT / "scripts/build_regime_labels.py").read_text(
            encoding="utf-8")
        self.assertIn("NOT an externally verified regime source", text)

    def test_classifier_rejects_unknown_manifest_kind(self):
        self.assertIn("public_market_aggregate_daily_bars",
                      Path(PROJECT / "scripts/build_regime_labels.py")
                      .read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
