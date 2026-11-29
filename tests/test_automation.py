"""Phase 3：规则幂等、dry-run 执行器、调度器安全开关。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from automation.events import scan_knowledge_events
from automation.executor import execute_task
from automation.rules import decide, fingerprint
from automation.scheduler import run_cycle
from automation.state import default_state, today_key


def _event(target: str = "理想L7", confidence: str = "high", event_id: str = "e1") -> dict:
    return {
        "event_id": event_id,
        "type": "miit_new_model",
        "title": "款型配置新增",
        "target_model": target,
        "confidence": confidence,
        "source": "miit",
        "detected_at": "2026-11-27T02:00:00",
        "evidence": [{"name": "miit", "url": "", "published_at": "2026-11-26"}],
    }


class RuleTests(unittest.TestCase):
    def test_fingerprint_stable(self):
        self.assertEqual(fingerprint(_event()), fingerprint(_event()))
        self.assertNotEqual(fingerprint(_event("理想L7")), fingerprint(_event("小鹏G6")))

    def test_decide_and_idempotency(self):
        event = _event()
        state = default_state()
        first = decide(event, state)
        self.assertTrue(first["trigger"])
        state["seen"][first["fingerprint"]] = "2026-11-27T02:01:00"
        self.assertFalse(decide(event, state)["trigger"])

    def test_cooldown_and_daily_limit(self):
        event = _event()
        state = default_state()
        state["cooldown"]["理想L7"] = "2026-11-27T02:01:00"
        self.assertFalse(decide(event, state)["trigger"])
        state = default_state()
        state["daily"] = {"date": today_key(), "count": 3}
        self.assertFalse(decide(event, state)["trigger"])

    def test_low_confidence_goes_to_manual(self):
        self.assertFalse(decide(_event(confidence="low"), default_state())["trigger"])

    def test_circuit_breaker_after_three_failures(self):
        event = _event()
        state = default_state()
        state["failures"][fingerprint(event)] = 3
        decision = decide(event, state)
        self.assertFalse(decision["trigger"])
        self.assertIn("熔断", decision["reason"])


class ExecutorTests(unittest.TestCase):
    def test_dry_run_writes_task_and_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("automation.executor.TASKS_DIR", Path(tmp)):
                result = execute_task(
                    {"task_id": "auto-test", "question": "q", "event": _event()},
                    "dry-run",
                )
                self.assertEqual(result["status"], "dry_run")
                task_dir = Path(tmp) / "auto-test"
                self.assertTrue((task_dir / "task.json").is_file())
                self.assertTrue((task_dir / "result.json").is_file())


class SchedulerTests(unittest.TestCase):
    def test_dry_run_cycle_and_idempotent_task_id(self):
        calls: list[tuple[str, str]] = []

        def fake_execute(task, mode):
            calls.append((task["task_id"], mode))
            return {"task_id": task["task_id"], "status": "dry_run"}

        with tempfile.TemporaryDirectory() as tmp:
            with patch("automation.scheduler.RUNS_DIR", Path(tmp)), \
                 patch("automation.scheduler.load_state", return_value=default_state()), \
                 patch("automation.scheduler.save_state"):
                first = run_cycle(dry_run=True, events=[_event()], execute=fake_execute)
                second = run_cycle(dry_run=True, events=[_event()], execute=fake_execute)
                self.assertEqual(first["triggered"], 1)
                self.assertEqual(second["triggered"], 1)
                self.assertEqual(calls[0][0], calls[1][0])
                self.assertEqual(calls[0][1], "dry-run")
                ledgers = list(Path(tmp).glob("*.json"))
                self.assertEqual(len(ledgers), 2)

    def test_failures_increment_for_retry(self):
        state = default_state()

        def failing_execute(task, mode):
            raise RuntimeError("model timeout")

        with tempfile.TemporaryDirectory() as tmp:
            with patch("automation.scheduler.RUNS_DIR", Path(tmp)), \
                 patch("automation.scheduler.load_state", return_value=state), \
                 patch("automation.scheduler.save_state"):
                run_cycle(dry_run=False, enable=True, events=[_event()], execute=failing_execute)
                run_cycle(dry_run=False, enable=True, events=[_event()], execute=failing_execute)
                self.assertEqual(state["failures"][fingerprint(_event())], 2)

    def test_success_writes_idempotent_state(self):
        state = default_state()

        def success_execute(task, mode):
            return {"task_id": task["task_id"], "status": "success"}

        with tempfile.TemporaryDirectory() as tmp:
            with patch("automation.scheduler.RUNS_DIR", Path(tmp)), \
                 patch("automation.scheduler.load_state", return_value=state), \
                 patch("automation.scheduler.save_state"):
                summary = run_cycle(
                    dry_run=False, enable=True, events=[_event()], execute=success_execute,
                )
                self.assertEqual(summary["status"], "success")
                self.assertIn(fingerprint(_event()), state["seen"])
                self.assertIn("理想L7", state["cooldown"])
                self.assertEqual(state["daily"]["count"], 1)

    def test_real_execution_requires_enable(self):
        called = []
        with tempfile.TemporaryDirectory() as tmp:
            with patch("automation.scheduler.RUNS_DIR", Path(tmp)), \
                 patch("automation.scheduler.load_state", return_value=default_state()), \
                 patch("automation.scheduler.save_state"), \
                 patch.dict("os.environ", {"AUTO_BENCHMARK_ENABLED": "0"}):
                summary = run_cycle(
                    dry_run=False, enable=False, events=[_event()],
                    execute=lambda task, mode: called.append(task),
                )
                self.assertEqual(summary["status"], "blocked")
                self.assertEqual(called, [])


class EventTests(unittest.TestCase):
    def test_knowledge_launch_event(self):
        class FakeStore:
            docs = [
                {
                    "doc_id": "d1",
                    "title": "阿维塔06T Max先锋版上市",
                    "published_at": "2026-11-26T08:55:00",
                    "url": "https://example.com/a",
                    "source_name": "42号车库",
                    "models": ["阿维塔06T"],
                    "brands": ["阿维塔"],
                    "tags": ["上市"],
                },
            ]

        result = scan_knowledge_events(since_days=30, store=FakeStore())
        self.assertEqual(len(result["events"]), 1)
        event = result["events"][0]
        self.assertEqual(event["target_model"], "阿维塔06T")
        self.assertEqual(event["confidence"], "medium")
        self.assertEqual(event["evidence"][0]["url"], "https://example.com/a")


if __name__ == "__main__":
    unittest.main()
