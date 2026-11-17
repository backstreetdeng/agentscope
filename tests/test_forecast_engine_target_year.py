"""CHRONOS-004 T002：目标年参数化。"""
import importlib.util
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "forecast-engine"
sys.path.insert(0, str(ENGINE))

from features.build_features import COLS, next_ym  # noqa: E402
from run_forecast import default_end_ym, forecast_window  # noqa: E402
from agent import tools  # noqa: E402


def _months(start, count):
    out, ym = [], start
    for _ in range(count):
        out.append(ym)
        ym = next_ym(ym)
    return out


def _frame(months):
    columns = pd.MultiIndex.from_product([COLS, [0.1, 0.5, 0.9]])
    return pd.DataFrame(np.ones((len(months), len(columns))), index=months, columns=columns)


def _worker():
    path = ROOT / "scripts/forecast_engine_worker.py"
    spec = importlib.util.spec_from_file_location("forecast_engine_worker", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TargetYearTests(unittest.TestCase):
    def test_default_end_ym_uses_data_cutoff_plus_twelve(self):
        df = pd.DataFrame(index=["2026-09"])
        self.assertEqual(default_end_ym(df), "2027-09")

    def test_default_end_ym_handles_non_december_cutoff(self):
        df = pd.DataFrame(index=["2026-03"])
        self.assertEqual(default_end_ym(df), "2027-03")

    def test_forecast_window_rejects_short_horizon(self):
        with self.assertRaises(ValueError):
            forecast_window(_frame(_months("2026-10", 11)))

    def test_payload_uses_first_twelve_months_of_24(self):
        fc = _frame(_months("2026-10", 24))
        data = _worker().forecast_payload(
            fc, pd.DataFrame(), "2026-09", "base", "test", forecast_window)
        self.assertEqual(data["target_year"], 2027)
        self.assertEqual(data["year_range"],
                         {"start": "2026-10", "end": "2027-09", "months": 12})
        self.assertAlmostEqual(data["total_p50"], 12.0)
        self.assertNotIn("y2027_total_p50", data)
        self.assertNotIn("y2027_nev_penetration_pct", data)

    def test_tools_expose_dynamic_fields_without_old_year_keys(self):
        fc = _frame(_months("2026-10", 12))
        with patch.object(tools, "run_pipeline", return_value=(fc, [], "2026-09")):
            out = tools.run_forecast_tool("base")
        self.assertEqual(out["target_year"], 2027)
        self.assertEqual(out["year_range"]["start"], "2026-10")
        self.assertAlmostEqual(out["total_p50"], 12.0)
        self.assertNotIn("y2027_total_p50", out)
        self.assertNotIn("y2027_nev_penetration_pct", out)


if __name__ == "__main__":
    unittest.main()
