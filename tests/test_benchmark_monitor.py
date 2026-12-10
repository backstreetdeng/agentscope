"""监工条件唤醒：只用 stage-state 心跳与 failed，不读 run-state。"""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from utils.benchmark_monitor import check, commit_marker


def _stage(root: Path, run_id: str, stages: dict, age_minutes: float) -> Path:
    path = root / "runtime" / "skill-runs" / run_id / "stage-state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"stages": stages}, ensure_ascii=False), encoding="utf-8")
    stamp = time.time() - age_minutes * 60
    os.utime(path, (stamp, stamp))
    return path


def _report(root: Path) -> Path:
    path = root / "outputs" / "decisions" / "monitor-2026-12-10.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# 巡检\n\n上一轮记录。\n", encoding="utf-8")
    return path


class MonitorCheckTests(unittest.TestCase):
    def test_idle_without_recent_write_does_not_wake(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _stage(root, "run-a", {"matrix": {"status": "completed",
                                              "started_at": "2026-12-10T10:00:00"}},
                   age_minutes=120)
            _report(root)
            result = check(root, window_minutes=30)
            self.assertFalse(result["wake"])
            self.assertFalse(result["heartbeat_recent"])
            self.assertEqual(result["new_failed_stages"], [])

    def test_recent_stage_state_write_wakes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _stage(root, "run-a", {"board:cockpit": {"status": "running",
                                                     "started_at": "2026-12-10T10:00:00"}},
                   age_minutes=1)
            _report(root)
            result = check(root, window_minutes=30)
            self.assertTrue(result["wake"])
            self.assertTrue(result["heartbeat_recent"])

    def test_new_failed_stage_wakes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _stage(root, "run-a", {"board:cockpit": {
                "status": "failed", "started_at": "2026-12-10T10:00:00",
                "error": "预算越线",
            }}, age_minutes=120)
            _report(root)
            result = check(root, window_minutes=30)
            self.assertTrue(result["wake"])
            self.assertEqual(len(result["new_failed_stages"]), 1)
            self.assertFalse(result["signature_unchanged"])

    def test_committed_failure_does_not_rewake(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _stage(root, "run-a", {"board:cockpit": {
                "status": "failed", "started_at": "2026-12-10T10:00:00",
                "error": "预算越线",
            }}, age_minutes=120)
            report = _report(root)
            first = check(root, window_minutes=30, report=report)
            self.assertTrue(first["wake"])
            commit_marker(report, first)

            second = check(root, window_minutes=30, report=report)
            self.assertFalse(second["wake"])
            self.assertEqual(second["new_failed_stages"], [])
            self.assertTrue(second["signature_unchanged"])

    def test_marker_is_single_and_does_not_touch_body(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _stage(root, "run-a", {"matrix": {"status": "completed",
                                              "started_at": "2026-12-10T10:00:00"}},
                   age_minutes=120)
            report = _report(root)
            result = check(root, window_minutes=30, report=report)
            commit_marker(report, result)
            commit_marker(report, result)
            text = report.read_text(encoding="utf-8")
            self.assertEqual(text.count("benchmark-monitor-state"), 1)
            self.assertIn("上一轮记录。", text)


if __name__ == "__main__":
    unittest.main()
