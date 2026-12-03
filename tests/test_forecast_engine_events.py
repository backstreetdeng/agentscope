"""CHRONOS-004 T005：未评审事件不进入 base P50。"""
import datetime as dt
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "forecast-engine"))

from events.adjust import apply_events, is_reviewed  # noqa: E402
from events import evidence_status as ev  # noqa: E402
from events import scenario_semantics as sem  # noqa: E402
from integrations import forecast_labels as labels  # noqa: E402


def _forecast():
    columns = pd.MultiIndex.from_product(
        [["bev", "phev", "hev", "ice", "total"], [0.1, 0.5, 0.9]])
    return pd.DataFrame(100.0, index=["2026-10", "2026-11"], columns=columns)


def _events():
    return pd.DataFrame([
        {"event_id": "unreviewed", "date_start": "2026-10", "date_end": "2026-11",
         "scope": "all", "mult_base": 1.10, "mult_bull": 1.1, "mult_bear": 0.9,
         "evidence_tier": "T4", "evidence_url": ""},
        {"event_id": "reviewed", "date_start": "2026-10", "date_end": "2026-11",
         "scope": "bev", "mult_base": 2.00, "mult_bull": 2.0, "mult_bear": 1.5,
         "evidence_tier": "T1", "evidence_url": "https://example.org/policy"},
    ])


class EventReviewTests(unittest.TestCase):
    def test_only_t1_is_reviewed(self):
        events = _events()
        status = is_reviewed(events)
        self.assertFalse(bool(status.loc[0]))   # T4 无出处
        self.assertTrue(bool(status.loc[1]))    # T1 已核验

    def test_link_without_quote_is_t2_and_blocked(self):
        events = _events().iloc[[1]].copy()
        events.loc[events.index[0], "evidence_tier"] = "T2"
        self.assertFalse(is_reviewed(events).any())
        result, log = apply_events(_forecast(), events, "base")
        self.assertEqual(result.loc["2026-10", ("bev", 0.5)], 100.0)
        self.assertEqual(log.attrs["skipped_unreviewed"], ["reviewed"])

    def test_missing_tier_column_fails_closed(self):
        events = _events().drop(columns=["evidence_tier"])
        self.assertFalse(is_reviewed(events).any())

    def test_base_skips_unreviewed_events(self):
        result, log = apply_events(_forecast(), _events(), "base")
        self.assertEqual(result.loc["2026-10", ("bev", 0.5)], 200.0)
        self.assertEqual(result.loc["2026-10", ("phev", 0.5)], 100.0)
        self.assertEqual(result.loc["2026-10", ("total", 0.5)], 500.0)
        self.assertEqual(sorted(log["event_id"].unique()), ["reviewed"])
        self.assertEqual(log.attrs["skipped_unreviewed"], ["unreviewed"])

    def test_override_can_include_unreviewed(self):
        # what-if 放开评审门后，all(1.10) 与 bev(2.00) 同组同月口径重叠，
        # 按 R2 分量优先，all 让位给 bev，因此只乘 2.00
        result, log = apply_events(_forecast(), _events(), "base", include_unreviewed=True)
        self.assertAlmostEqual(result.loc["2026-10", ("bev", 0.5)], 200.0)
        self.assertAlmostEqual(result.loc["2026-10", ("phev", 0.5)], 100.0)
        self.assertAlmostEqual(result.loc["2026-10", ("total", 0.5)], 500.0)
        self.assertEqual(set(log["event_id"].unique()), {"reviewed"})
        self.assertEqual({x["event_id"] for x in log.attrs["excluded"]}, {"unreviewed"})


class ScenarioSemanticsTests(unittest.TestCase):
    def test_labels_mirror_engine_constants(self):
        self.assertEqual(labels.SCENARIO_MODE, sem.SCENARIO_MODE)
        self.assertEqual(labels.SCENARIO_MODE_TEXT, sem.SCENARIO_MODE_TEXT)
        self.assertEqual(labels.NO_VERIFIED_COEF_NOTE, sem.NO_VERIFIED_COEF_NOTE)
        self.assertEqual(labels.ASSUMPTION_DISCLAIMER, sem.ASSUMPTION_DISCLAIMER)
        self.assertEqual(labels.SCENARIO_DEFINITIONS, sem.SCENARIO_DEFINITIONS)

    def test_no_verified_coefficient_declares_no_difference(self):
        self.assertEqual(sem.scenario_note(0, 0), sem.NO_VERIFIED_COEF_NOTE)
        self.assertIn("3 条", sem.scenario_note(3, 12))

    def test_assumption_payload_labels_source(self):
        payload = sem.assumption_payload("user", {"event_id": "x"}, verified=False)
        self.assertEqual(payload["disclaimer"], "假设推演，非预测输出")
        self.assertEqual(payload["specified_by"], "user")
        self.assertFalse(payload["assumption_verified"])


class EvidenceBannerTests(unittest.TestCase):
    """横幅随空窗天数升级；有 T1 时消失。"""

    def setUp(self):
        # 直接替换读写函数：STATE_PATH 是定义时默认参数，patch 它不会改变 _read_state/_write_state，
        # 会读写生产 config/evidence_state.json。
        self.state = {"t1_empty_since": "2026-11-30"}
        self.patch_read = mock.patch.object(
            ev, "_read_state", side_effect=lambda path=None: dict(self.state))
        self.patch_read.start()
        self.patch_write = mock.patch.object(
            ev, "_write_state",
            side_effect=lambda state, path=None: self.state.update(state))
        self.patch_write.start()
        self.patch_t1 = mock.patch.object(ev, "t1_row_count", return_value=0)
        self.patch_t1.start()

    def tearDown(self):
        self.patch_t1.stop()
        self.patch_write.stop()
        self.patch_read.stop()

    def _banner(self, day):
        return ev.compute_banner(dt.date(2026, 11, 30) + dt.timedelta(days=day))

    def test_day0_is_notice_with_counter(self):
        b = self._banner(0)
        self.assertTrue(b["visible"])
        self.assertEqual(b["severity"], "notice")
        self.assertEqual(b["status_label"], "待补检")
        self.assertIn("自 11 月 30 日起 T1 持续为空 0 天", b["message"])

    def test_day8_escalates_to_warning(self):
        self.assertEqual(self._banner(8)["severity"], "warning")

    def test_day31_escalates_to_critical_and_renames_status(self):
        b = self._banner(31)
        self.assertEqual(b["severity"], "critical")
        self.assertEqual(b["status_label"], "当前无经核验的政策证据")
        self.assertIn("月报与交付物必须写明", b["message"])

    def test_has_t1_clears_banner(self):
        self.patch_t1.stop()
        self.patch_t1 = mock.patch.object(ev, "t1_row_count", return_value=5)
        self.patch_t1.start()
        b = self._banner(40)
        self.assertFalse(b["visible"])
        self.assertIsNone(b["since"])


if __name__ == "__main__":
    unittest.main()
