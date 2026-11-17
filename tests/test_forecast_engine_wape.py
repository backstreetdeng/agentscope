"""CHRONOS-004 T003：WAPE 与有效样本。"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

ENGINE = Path(__file__).resolve().parents[1] / "forecast-engine"
sys.path.insert(0, str(ENGINE))

from eval import backtest, backtest_province  # noqa: E402

VERSION = {"source": "REAL_V1", "data_cutoff": "2026-09", "source_sha256": "abc"}


class NationalWapeTests(unittest.TestCase):
    def test_summarize_carries_wape_and_mape(self):
        err = {("m1", c): [0.1] * 12 for c in backtest.COLS}
        wape = {("m1", c): 12.5 for c in backtest.COLS}
        with patch.object(backtest, "data_version", return_value=VERSION):
            out = backtest.summarize(err, {}, wape)
        self.assertEqual(out["wape_pct"]["m1"]["total"], 12.5)
        self.assertEqual(out["mape_pct"]["m1"]["total"], 10.0)

    def test_summarize_without_wape_reports_none(self):
        err = {("m1", c): [0.1] * 12 for c in backtest.COLS}
        with patch.object(backtest, "data_version", return_value=VERSION):
            out = backtest.summarize(err, {})
        self.assertIsNone(out["wape_pct"]["m1"]["total"])


class ProvinceWapeTests(unittest.TestCase):
    def test_zero_actual_is_not_computable(self):
        self.assertIsNone(backtest_province._wape(1.0, 0.0))
        self.assertEqual(backtest_province._wape(1.0, 4.0), 25.0)

    def test_summarize_aggregates_wape(self):
        rdf = pd.DataFrame([
            {"province": "广东", "tier": "大省(>=5%)", "share_mape": 3.0,
             "naive_mape": 20.0, "share_wape": 4.0, "naive_wape": 25.0},
            {"province": "湖北", "tier": "中部(2-5%)", "share_mape": 5.0,
             "naive_mape": 30.0, "share_wape": 6.0, "naive_wape": 35.0},
        ])
        out = backtest_province.summarize(rdf, origins=6)
        self.assertEqual(out["overall"]["share_wape_pct"], 5.0)
        self.assertEqual(out["overall"]["naive_wape_pct"], 30.0)
        self.assertEqual(out["rows"][0]["share_wape_pct"], 4.0)
        tier_big = [t for t in out["tier_summary"] if t["tier"].startswith("大省")][0]
        self.assertEqual(tier_big["share_wape_pct"], 4.0)


if __name__ == "__main__":
    unittest.main()
