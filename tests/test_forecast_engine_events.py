"""CHRONOS-004 T005：未评审事件不进入 base P50。"""
import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "forecast-engine"))

from events.adjust import apply_events, is_reviewed  # noqa: E402


def _forecast():
    columns = pd.MultiIndex.from_product(
        [["bev", "phev", "hev", "ice", "total"], [0.1, 0.5, 0.9]])
    return pd.DataFrame(100.0, index=["2026-10", "2026-11"], columns=columns)


def _events():
    return pd.DataFrame([
        {"event_id": "unreviewed", "date_start": "2026-10", "date_end": "2026-11",
         "scope": "all", "mult_base": 1.10, "mult_bull": 1.1, "mult_bear": 0.9,
         "evidence_url": ""},
        {"event_id": "reviewed", "date_start": "2026-10", "date_end": "2026-11",
         "scope": "bev", "mult_base": 2.00, "mult_bull": 2.0, "mult_bear": 1.5,
         "evidence_url": "https://example.org/policy"},
    ])


class EventReviewTests(unittest.TestCase):
    def test_is_reviewed_requires_evidence(self):
        events = _events()
        status = is_reviewed(events)
        self.assertFalse(bool(status.loc[0]))
        self.assertTrue(bool(status.loc[1]))

    def test_base_skips_unreviewed_events(self):
        result, log = apply_events(_forecast(), _events(), "base")
        self.assertEqual(result.loc["2026-10", ("bev", 0.5)], 200.0)
        self.assertEqual(result.loc["2026-10", ("phev", 0.5)], 100.0)
        self.assertEqual(result.loc["2026-10", ("total", 0.5)], 500.0)
        self.assertEqual(sorted(log["event_id"].unique()), ["reviewed"])
        self.assertEqual(log.attrs["skipped_unreviewed"], ["unreviewed"])

    def test_override_can_include_unreviewed(self):
        result, log = apply_events(_forecast(), _events(), "base", include_unreviewed=True)
        self.assertAlmostEqual(result.loc["2026-10", ("bev", 0.5)], 220.0)
        self.assertAlmostEqual(result.loc["2026-10", ("phev", 0.5)], 110.0)
        self.assertAlmostEqual(result.loc["2026-10", ("total", 0.5)], 550.0)
        self.assertEqual(set(log["event_id"].unique()), {"reviewed", "unreviewed"})


if __name__ == "__main__":
    unittest.main()
