"""CHRONOS-004 T001：数据源过滤与版本可追溯。"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

ENGINE = Path(__file__).resolve().parents[1] / "forecast-engine"
sys.path.insert(0, str(ENGINE))

from ingest.ingest import select_source  # noqa: E402
from eval import backtest  # noqa: E402

COLUMNS = ["series_id", "ym", "value", "source", "collected_at"]


def frame(rows):
    return pd.DataFrame(rows, columns=COLUMNS)


class SelectSourceTests(unittest.TestCase):
    def test_mixed_sources_require_explicit_source(self):
        df = frame([
            ("retail.total", "2026-08", 1.0, "REAL_V1", "2026-09-10T00:00:00"),
            ("retail.total", "2026-08", 9.0, "SAMPLE_PLACEHOLDER", "2026-09-11T00:00:00"),
        ])
        with self.assertRaises(ValueError):
            select_source(df)
        picked, used = select_source(df, "REAL_V1")
        self.assertEqual(used, "REAL_V1")
        self.assertEqual(list(picked["value"]), [1.0])

    def test_unknown_source_rejected(self):
        df = frame([
            ("retail.total", "2026-08", 1.0, "REAL_V1", "2026-09-10T00:00:00"),
        ])
        with self.assertRaises(ValueError):
            select_source(df, "SAMPLE_PLACEHOLDER")

    def test_latest_collected_at_wins_per_series_month(self):
        df = frame([
            ("retail.total", "2026-08", 1.0, "REAL_V1", "2026-09-10T00:00:00"),
            ("retail.total", "2026-08", 2.0, "REAL_V1", "2026-09-12T00:00:00"),
            ("retail.total", "2026-08", 3.0, "REAL_V1", None),
        ])
        picked, _ = select_source(df, "REAL_V1")
        self.assertEqual(len(picked), 1)
        self.assertEqual(float(picked["value"].iloc[0]), 2.0)

    def test_empty_frame_rejected(self):
        with self.assertRaises(ValueError):
            select_source(frame([]))


class SummarizeVersionTests(unittest.TestCase):
    def test_summarize_carries_data_version(self):
        err = {("m1", c): [0.1] for c in backtest.COLS}
        version = {"source": "REAL_V1", "data_cutoff": "2026-09", "source_sha256": "abc"}
        with patch.object(backtest, "data_version", return_value=version):
            out = backtest.summarize(err, {})
        self.assertEqual(out["source"], "REAL_V1")
        self.assertEqual(out["data_cutoff"], "2026-09")
        self.assertEqual(out["source_sha256"], "abc")
        self.assertEqual(out["models"], ["m1"])


if __name__ == "__main__":
    unittest.main()
