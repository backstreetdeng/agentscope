"""CHRONOS-004 T004：统一回测记分卡。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "forecast-engine"))

from eval import backtest, scorecard  # noqa: E402


def _row(horizon, actual, p50, p10=None, p90=None):
    row = {"horizon": horizon, "actual": actual, "p50": p50}
    if p10 is not None:
        row.update(p10=p10, p90=p90)
    return row


class ScorecardTests(unittest.TestCase):
    def test_wape_and_mape_ignore_zero_actual_in_denominator(self):
        result = scorecard.summarize_records([
            _row(1, 100, 110), _row(1, 0, 5), _row(1, 50, 45)])
        self.assertEqual(result["observations"], 3)
        self.assertEqual(result["n_effective"], 2)
        self.assertAlmostEqual(result["wape_pct"], 100 * (10 + 5 + 5) / 150, places=2)
        self.assertAlmostEqual(result["mape_pct"], 100 * (0.10 + 0.10) / 2, places=2)
        self.assertNotIn("coverage_pct", result)

    def test_coverage_only_when_quantiles_exist(self):
        result = scorecard.summarize_records([
            _row(1, 100, 100, 90, 110), _row(1, 130, 120, 90, 110)])
        self.assertEqual(result["coverage_pct"], 50.0)

    def test_by_horizon_groups_and_overall(self):
        records = [_row(1, 100, 100), _row(1, 100, 110),
                   _row(3, 100, 90), _row(3, 100, 100)]
        result = scorecard.by_horizon(records, horizons=(1, 3))
        self.assertEqual(result["by_horizon"]["1"]["observations"], 2)
        self.assertEqual(result["by_horizon"]["3"]["observations"], 2)
        self.assertEqual(result["overall"]["observations"], 4)

    def test_render_skips_models_without_horizon_metrics(self):
        payload = {
            "generated_at": "2026-11-17T18:00:00+08:00",
            "data": {"source": "S", "source_sha256": "h", "data_cutoff": "2026-09",
                     "months": 177, "national_series": "全国"},
            "protocol": {"origins": 12, "horizons": [1, 3, 6, 12],
                         "selection_policy": "只并列展示，不自动选优、不切换默认模型"},
            "models": [
                {"model": "分省份额法", "scope": "31 省", "status": "ok",
                 "metrics": {"overall": {"observations": 186, "share_wape_pct": 7.24,
                                         "share_mape_pct": 7.27, "naive_wape_pct": 29.41,
                                         "naive_mape_pct": 29.39}}},
                {"model": "X", "scope": "全国", "status": "unavailable", "error": "缺失"},
            ],
            "notes": ["说明"],
            "alignment": {"checked_months": 177, "last_24_max_abs_diff": 0.0},
        }
        text = scorecard.render_markdown(payload)
        self.assertIn("不自动选优", text)
        self.assertIn("分省份额法（h=1）", text)
        self.assertIn("- X：unavailable", text)
        self.assertNotIn("| X | ok |", text)

    def test_evaluate_rejects_horizon_longer_than_history(self):
        with self.assertRaises(ValueError):
            backtest.evaluate(verbose=False, include_m3=False, horizon=500, origins=12)


if __name__ == "__main__":
    unittest.main()
