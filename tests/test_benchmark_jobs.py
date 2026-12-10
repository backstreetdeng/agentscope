"""竞品对标后台任务层测试：落盘、事件序号、取消、续跑、重启恢复。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest import mock

from utils.benchmark_jobs import (
    BenchmarkJobCancelled,
    BenchmarkJobManager,
    JOB_ID_RE,
)


def wait_for(predicate, timeout: float = 5.0, interval: float = 0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError("等待任务状态超时")


class BenchmarkJobTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def make_manager(self, executor) -> BenchmarkJobManager:
        return BenchmarkJobManager(self.root, executor, concurrency=1)

    def test_start_persists_required_fields_and_emits_terminal_final(self):
        def executor(jobs, run_id, payload, emit):
            self.assertEqual(payload["question"], "零跑B10 对 铂智3X 续航快充")
            emit({"type": "start", "run_id": "skill-test-20261203-000000-abcdef12"})
            emit({"type": "dag_progress", "message": "规划查询"})
            emit({
                "type": "final",
                "run_id": "skill-test-20261203-000000-abcdef12",
                "workspace": str(self.root),
                "blocked": False,
                "history_id": "h-1",
            })

        manager = self.make_manager(executor)
        job = manager.start({"question": "零跑B10 对 铂智3X 续航快充"})
        self.assertTrue(JOB_ID_RE.fullmatch(job["job_id"]))
        self.assertEqual(job["status"], "queued")
        self.assertFalse(job["terminal"])
        self.assertNotIn("events", job)

        state = wait_for(lambda: (lambda item: item if item and item["terminal"] else None)(
            manager.get(job["job_id"])))
        self.assertEqual(state["status"], "completed")
        self.assertEqual(state["progress"], 100)
        self.assertEqual(state["result"]["history_id"], "h-1")
        self.assertEqual(state["skill_run_id"], "skill-test-20261203-000000-abcdef12")

        saved = json.loads((self.root / f"{job['job_id']}.json").read_text(encoding="utf-8"))
        for key in (
            "status", "phase", "progress", "seq", "events", "result",
            "artifacts", "cancel_requested", "created_at", "updated_at",
        ):
            self.assertIn(key, saved)
        self.assertTrue(saved["seq"] >= 4)

    def test_events_after_seq_is_incremental_and_ordered(self):
        def executor(jobs, run_id, payload, emit):
            for index in range(5):
                emit({"type": "dag_progress", "message": f"step-{index}"})
            emit({"type": "final", "run_id": "skill-x", "blocked": False})

        manager = self.make_manager(executor)
        job = manager.start({"question": "测试题面"})
        wait_for(lambda: (manager.get(job["job_id"]) or {}).get("terminal"))
        payload = manager.events_payload(job["job_id"], 0)
        seqs = [item["seq"] for item in payload["events"]]
        self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(len(seqs), len(set(seqs)))
        after = seqs[2]
        tail = manager.events_payload(job["job_id"], after)
        self.assertTrue(all(item["seq"] > after for item in tail["events"]))
        self.assertTrue(tail["terminal"])
        self.assertTrue(all("duration_ms" in item for item in payload["events"]))

        page = manager.events_payload(job["job_id"], 0, limit=2)
        self.assertEqual(len(page["events"]), 2)
        self.assertTrue(page["has_more"])
        self.assertEqual(page["last_seq"], page["events"][-1]["seq"])

        snapshot = manager.session_payload(job["job_id"])
        self.assertEqual(snapshot["last_seq"], page["seq"])
        self.assertEqual(len(snapshot["events"]), len(seqs))
        self.assertIn("result", snapshot)

    def test_blocked_final_is_blocked_not_completed(self):
        def executor(jobs, run_id, payload, emit):
            emit({"type": "final", "run_id": "skill-blocked", "blocked": True})

        manager = self.make_manager(executor)
        job = manager.start({"question": "门禁测试"})
        state = wait_for(lambda: (lambda item: item if item and item["terminal"] else None)(
            manager.get(job["job_id"])))
        self.assertEqual(state["status"], "blocked")

    def test_missing_final_marks_needs_repair_and_resume_reruns(self):
        attempts: list[dict] = []

        def executor(jobs, run_id, payload, emit):
            attempts.append(dict(payload))
            emit({"type": "start", "run_id": "skill-resume-1"})
            if not payload.get("resume_run_id"):
                emit({"type": "error", "stage": "report", "message": "报告阶段超时"})
                return
            emit({"type": "final", "run_id": payload["resume_run_id"], "blocked": False})

        manager = self.make_manager(executor)
        job = manager.start({"question": "续跑测试"})
        state = wait_for(lambda: (lambda item: item if item and item["terminal"] else None)(
            manager.get(job["job_id"])))
        self.assertEqual(state["status"], "needs_repair")
        self.assertEqual(state["error"]["type"], "needs_repair")

        resumed = manager.resume(job["job_id"])
        self.assertEqual(resumed["status"], "queued")
        final = wait_for(lambda: (lambda item: item if item and item["status"] == "completed" else None)(
            manager.get(job["job_id"])))
        self.assertEqual(final["status"], "completed")
        self.assertEqual(attempts[-1]["resume_run_id"], "skill-resume-1")

    def test_cancel_running_job_stops_without_final(self):
        started = {}

        def executor(jobs, run_id, payload, emit):
            started["run_id"] = run_id
            emit({"type": "start", "run_id": "skill-cancel-1"})
            while True:
                job = jobs.get(run_id) or {}
                if job.get("cancel_requested"):
                    raise BenchmarkJobCancelled("cancelled")
                time.sleep(0.01)

        manager = self.make_manager(executor)
        job = manager.start({"question": "取消测试"})
        wait_for(lambda: (manager.get(job["job_id"]) or {}).get("status") == "running")
        manager.cancel(job["job_id"])
        state = wait_for(lambda: (lambda item: item if item and item["terminal"] else None)(
            manager.get(job["job_id"])))
        self.assertEqual(state["status"], "cancelled")
        payload = manager.events_payload(job["job_id"], 0)
        self.assertFalse(any(item.get("type") == "final" for item in payload["events"]))
        cancel_events = [item for item in payload["events"] if item.get("cancelled")]
        self.assertTrue(cancel_events)
        self.assertIsNone(state["result"])

    def test_cancel_queued_job_never_executes(self):
        release = __import__("threading").Event()
        executed: list[str] = []

        def executor(jobs, run_id, payload, emit):
            executed.append(payload["question"])
            if payload["question"] == "阻塞任务":
                release.wait(3)
            emit({"type": "final", "run_id": "skill-q", "blocked": False})

        manager = self.make_manager(executor)
        first = manager.start({"question": "阻塞任务"})
        wait_for(lambda: (manager.get(first["job_id"]) or {}).get("status") == "running")
        second = manager.start({"question": "排队任务"})
        cancelled = manager.cancel(second["job_id"])
        self.assertEqual(cancelled["status"], "cancelled")
        release.set()
        wait_for(lambda: (manager.get(first["job_id"]) or {}).get("terminal"))
        time.sleep(0.2)
        self.assertNotIn("排队任务", executed)

    def test_startup_write_failure_marks_failed_with_error_and_traceback(self):
        def executor(jobs, run_id, payload, emit):
            emit({"type": "final", "run_id": "skill-never", "blocked": False})

        class StartupFailManager(BenchmarkJobManager):
            def _write(self, state):
                if state.get("status") == "running" and state.get("phase") == "starting":
                    raise OSError("模拟启动写盘失败")
                super()._write(state)

        manager = StartupFailManager(self.root, executor, concurrency=1)
        job = manager.start({"question": "启动失败测试"})
        state = wait_for(lambda: (lambda item: item if item and item["terminal"] else None)(
            manager.get(job["job_id"])))
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["error"]["type"], "OSError")
        self.assertEqual(state["error"]["stage"], "startup")
        self.assertIn("模拟启动写盘失败", state["error"]["traceback"])

        error_events = [
            item for item in manager.events_payload(job["job_id"], 0)["events"]
            if item.get("type") == "error"
        ]
        self.assertTrue(error_events)
        self.assertEqual(error_events[-1]["stage"], "startup")
        self.assertIn("模拟启动写盘失败", error_events[-1]["traceback"])

        saved = json.loads((self.root / f"{job['job_id']}.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "failed")
        self.assertEqual(saved["error"]["stage"], "startup")
        self.assertIn("traceback", saved["error"])

    def test_cancel_after_worker_exit_marks_cancelled(self):
        release = __import__("threading").Event()

        def executor(jobs, run_id, payload, emit):
            emit({"type": "start", "run_id": "skill-dead-worker"})
            while not release.wait(0.02):
                job = jobs.get(run_id) or {}
                if job.get("cancel_requested"):
                    return

        manager = self.make_manager(executor)
        job = manager.start({"question": "worker 已退出取消测试"})
        wait_for(lambda: (manager.get(job["job_id"]) or {}).get("status") == "running")
        # 模拟 worker 线程已退出：从活动集合移除，cancel 必须当场收口。
        manager._active_runs.discard(job["job_id"])
        cancelled = manager.cancel(job["job_id"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["phase"], "cancelled")
        self.assertIsNone(cancelled["result"])
        release.set()
        events = manager.events_payload(job["job_id"], 0)["events"]
        self.assertTrue(any(item.get("cancelled") for item in events))
        self.assertFalse(any(item.get("type") == "final" for item in events))

    def test_job_and_events_survive_manager_restart(self):
        def executor(jobs, run_id, payload, emit):
            emit({"type": "start", "run_id": "skill-persist-1"})
            emit({"type": "final", "run_id": "skill-persist-1", "blocked": False})

        manager = self.make_manager(executor)
        job = manager.start({"question": "持久化测试"})
        wait_for(lambda: (manager.get(job["job_id"]) or {}).get("terminal"))

        reloaded = BenchmarkJobManager(self.root, executor, concurrency=1)
        state = reloaded.get(job["job_id"])
        self.assertEqual(state["status"], "completed")
        events = reloaded.events_payload(job["job_id"], 0)["events"]
        self.assertTrue(any(item.get("type") == "final" for item in events))
        self.assertEqual(events[0]["seq"], 1)


class ReportStreamRetryTests(unittest.IsolatedAsyncioTestCase):
    """报告段瞬断重试：只重试瞬断，超时与确定性异常不重试。"""

    async def test_transient_read_error_retries_then_succeeds(self):
        from app import await_with_transient_retry

        class ReadError(Exception):
            pass

        calls: list[int] = []
        retries: list[tuple[int, float]] = []

        async def pump():
            calls.append(1)
            if len(calls) == 1:
                raise ReadError("peer closed connection without sending complete message body")

        await await_with_transient_retry(
            pump, timeout=5, retries=2, backoff=0.01,
            on_retry=lambda attempt, delay, exc: retries.append((attempt, delay)),
        )
        self.assertEqual(len(calls), 2)
        self.assertEqual(retries[0][0], 1)

    async def test_retries_are_bounded(self):
        from app import await_with_transient_retry

        class ReadError(Exception):
            pass

        calls: list[int] = []

        async def pump():
            calls.append(1)
            raise ReadError("connection reset by peer")

        with self.assertRaises(ReadError):
            await await_with_transient_retry(
                pump, timeout=5, retries=2, backoff=0.01,
            )
        self.assertEqual(len(calls), 3)

    async def test_timeout_and_deterministic_errors_are_not_retried(self):
        from app import await_with_transient_retry

        timeout_calls: list[int] = []

        async def slow():
            timeout_calls.append(1)
            await asyncio.sleep(1)

        with self.assertRaises((TimeoutError, asyncio.TimeoutError)):
            await await_with_transient_retry(slow, timeout=0.05, retries=2, backoff=0.01)
        self.assertEqual(len(timeout_calls), 1)

        error_calls: list[int] = []

        async def broken():
            error_calls.append(1)
            raise ValueError("bad report payload")

        with self.assertRaises(ValueError):
            await await_with_transient_retry(broken, timeout=5, retries=2, backoff=0.01)
        self.assertEqual(len(error_calls), 1)


class SnapshotWriteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _state(self, run_id: str = "bm-20261210-000000-abcdef12") -> dict:
        now = "2026-12-10T00:00:00+08:00"
        return {
            "version": 1,
            "job_id": run_id,
            "kind": "competitor_benchmark",
            "status": "running",
            "phase": "report",
            "progress": 55,
            "seq": 5000,
            "events": [],
            "result": None,
            "artifacts": {},
            "payload": {"question": "x"},
            "created_at": now,
            "updated_at": now,
            "created_ts": time.monotonic(),
            "error": None,
        }

    def test_snapshot_drops_full_dag_and_caps_events(self):
        manager = BenchmarkJobManager(self.root, lambda *args: None)
        state = self._state()
        state["events"] = [
            {"type": "tool_result", "seq": index, "text": "x" * 20000}
            for index in range(5000)
        ]
        state["result"] = {
            "answer": "y" * 20000,
            "delivery": "delivered",
            "dag": {
                "status": "completed",
                "nodes": [{"id": f"N{index}"} for index in range(20000)],
                "coverage_missing": [],
            },
            "report_check": {"trace": "z" * 500000},
        }
        snapshot = manager._snapshot(state)
        self.assertNotIn("dag", snapshot["result"])
        self.assertNotIn("report_check", snapshot["result"])
        self.assertEqual(snapshot["result"]["dag_summary"]["nodes"], 20000)
        self.assertEqual(len(snapshot["events"]), manager._JSON_EVENT_TAIL)
        self.assertEqual(snapshot["event_count"], 5000)
        payload = json.dumps(snapshot, ensure_ascii=False, default=str).encode("utf-8")
        self.assertLessEqual(len(payload), manager._MAX_SNAPSHOT_BYTES)

    def test_replace_retries_on_shared_read_lock(self):
        manager = BenchmarkJobManager(self.root, lambda *args: None)
        snapshot = manager._snapshot(self._state())
        real_replace = Path.replace
        calls = {"count": 0}

        def flaky(source, target):
            calls["count"] += 1
            if calls["count"] <= 2:
                raise PermissionError(5, "拒绝访问")
            return real_replace(source, target)

        with mock.patch.object(Path, "replace", flaky):
            manager._write_snapshot(snapshot)
        self.assertGreaterEqual(calls["count"], 3)
        self.assertTrue(manager._job_path(snapshot["job_id"]).is_file())

    def test_write_failure_marks_failed_and_persists_minimal(self):
        manager = BenchmarkJobManager(self.root, lambda *args: None)
        state = self._state()
        manager._jobs[state["job_id"]] = state
        real = manager._write_snapshot
        calls: list[dict] = []

        def flaky(snapshot: dict) -> None:
            calls.append(snapshot)
            if len(calls) == 1:
                raise OSError("disk full")
            real(snapshot)

        manager._write_snapshot = flaky  # type: ignore[method-assign]
        self.assertFalse(manager._write(state))
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["error"]["type"], "snapshot_write_failed")
        self.assertTrue(any(item.get("stage") == "persist" for item in state["events"]))
        disk = json.loads(
            manager._job_path(state["job_id"]).read_text(encoding="utf-8")
        )
        self.assertEqual(disk["status"], "failed")
        self.assertEqual(disk["error"]["type"], "snapshot_write_failed")
        self.assertNotIn("result", disk)


if __name__ == "__main__":
    unittest.main()
