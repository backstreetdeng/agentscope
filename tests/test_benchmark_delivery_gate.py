"""交付判定收口：delivered 只能由 can_deliver=true 推出。

覆盖：
- 报告门禁 + 独立验收同时通过才 delivered；
- 任一门禁失败只能是 partial/blocked，不得 completed；
- mark_benchmark_final_decision 忽略调用方直接请求的 delivered；
- 调度器 _finalize_from_events 不因 final.blocked=false 越过 validation。
"""
from __future__ import annotations

import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import app
from utils.benchmark_jobs import BenchmarkJobManager


def _gate(*, passed: bool) -> dict:
    return {
        "gate_id": "benchmark-report-gate",
        "gate_version": 1,
        "passed": passed,
        "severity": "ok" if passed else "blocking",
        "can_continue": True,
        "can_deliver": passed,
        "required_actions": [] if passed else ["修正矩阵"],
        "matrix_failures": [] if passed else ["price/车型A: 缺少 receipt_id"],
    }


class _FakeContext:
    def __init__(self, root: Path, state: dict) -> None:
        self.root = root
        self.run_id = "skill-test-delivery"
        self.outputs_dir = root / "outputs"
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        self._state = state

    def load_state(self) -> dict:
        return json.loads(json.dumps(self._state))

    def save_state(self, state: dict) -> None:
        self._state = json.loads(json.dumps(state))

    def checkpoint(self, *_args, **_kwargs) -> None:
        pass


class DeliveryDecisionTests(unittest.TestCase):
    def test_delivered_requires_gate_and_validation(self):
        decision = app.benchmark_delivery_decision(
            _gate(passed=True), {"status": "passed"},
        )
        self.assertTrue(decision["can_deliver"])
        self.assertFalse(decision["blocked"])
        self.assertEqual(decision["delivery"], "delivered")

    def test_gate_passed_but_validation_failed_is_partial(self):
        decision = app.benchmark_delivery_decision(
            _gate(passed=True), {"status": "failed"},
        )
        self.assertFalse(decision["can_deliver"])
        self.assertTrue(decision["blocked"])
        self.assertEqual(decision["delivery"], "partial")

    def test_gate_failed_is_partial_even_if_validation_passed(self):
        decision = app.benchmark_delivery_decision(
            _gate(passed=False), {"status": "passed"},
        )
        self.assertFalse(decision["can_deliver"])
        self.assertTrue(decision["blocked"])
        self.assertEqual(decision["delivery"], "partial")


class FinalDecisionWriteTests(unittest.TestCase):
    def test_rejects_requested_delivered_when_validation_failed(self):
        with TemporaryDirectory() as tmp:
            context = _FakeContext(
                Path(tmp),
                {"status": "running", "validation": {"status": "failed", "checks": []}},
            )
            state = app.mark_benchmark_final_decision(
                context, blocked=False, report_check=_gate(passed=True), delivery="delivered",
            )
            self.assertFalse(state["final"]["can_deliver"])
            self.assertTrue(state["final"]["blocked"])
            self.assertEqual(state["final"]["delivery"], "partial")
            self.assertNotEqual(state["status"], "completed")

    def test_writes_completed_only_when_can_deliver(self):
        with TemporaryDirectory() as tmp:
            context = _FakeContext(
                Path(tmp),
                {"status": "running", "validation": {"status": "passed", "checks": []}},
            )
            state = app.mark_benchmark_final_decision(
                context, blocked=False, report_check=_gate(passed=True),
            )
            self.assertTrue(state["final"]["can_deliver"])
            self.assertEqual(state["final"]["delivery"], "delivered")
            self.assertEqual(state["status"], "completed")


def _wait_for(predicate, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("等待任务终态超时")


class JobFinalizeTests(unittest.TestCase):
    def _run(self, final_event: dict) -> dict:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)

            def executor(jobs, run_id, payload, emit):
                emit({"type": "start", "run_id": "skill-test-job"})
                emit({"type": "final", "run_id": "skill-test-job", **final_event})

            manager = BenchmarkJobManager(root, executor, concurrency=1)
            job = manager.start({"question": "交付判定测试"})
            return _wait_for(
                lambda: (lambda item: item if item and item.get("terminal") else None)(
                    manager.get(job["job_id"])
                )
            )

    def test_job_not_completed_when_validation_failed(self):
        state = self._run({
            "blocked": False,
            "delivery": "delivered",
            "can_deliver": False,
            "validation": {"status": "failed", "checks": []},
        })
        self.assertEqual(state["status"], "blocked")

    def test_job_completed_when_can_deliver(self):
        state = self._run({
            "blocked": False,
            "delivery": "delivered",
            "can_deliver": True,
            "validation": {"status": "passed", "checks": []},
        })
        self.assertEqual(state["status"], "completed")

    def test_legacy_final_without_validation_keeps_blocked_semantics(self):
        state = self._run({"blocked": False})
        self.assertEqual(state["status"], "completed")


if __name__ == "__main__":
    unittest.main()
