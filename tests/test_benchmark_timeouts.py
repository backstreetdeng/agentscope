"""超时预算与中断续跑标记的单元测试（unittest，不依赖 pytest）。"""
import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from utils.benchmark_board_react import BoardReActRuntime, ReactDecisionTimeout
from utils.benchmark_timeouts import (
    BenchmarkStageTimeout,
    benchmark_timeouts,
    mark_benchmark_interrupted,
    mark_benchmark_stage_completed,
    mark_stage_completed_file,
    resume_stage,
    run_stage,
    stage_seconds,
)


class TimeoutConfigTests(unittest.TestCase):
    def test_defaults_are_used_without_config(self):
        values = benchmark_timeouts(None)
        self.assertEqual(values["dag_seconds"], 600)
        self.assertEqual(values["report_seconds"], 900)
        self.assertEqual(values["validate_seconds"], 120)
        self.assertEqual(values["total_seconds"], 1800)
        self.assertEqual(values["react_decision_seconds"], 90)
        self.assertEqual(values["react_decision_retries"], 2)

    def test_config_overrides_and_invalid_values_fall_back(self):
        values = benchmark_timeouts({
            "benchmark_timeouts": {
                "report_seconds": 1200,
                "dag_seconds": "bad",
                "react_decision_retries": 0,
            }
        })
        self.assertEqual(values["report_seconds"], 1200)
        self.assertEqual(values["dag_seconds"], 600)
        # 重试次数允许为 0；只有阶段秒数会被抬到最小 1 秒。
        self.assertEqual(values["react_decision_retries"], 0)
        self.assertEqual(stage_seconds(None, "validate"), 120)


class StageRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_reports_stage_and_completed_stages(self):
        async def slow():
            await asyncio.sleep(5)

        with self.assertRaises(BenchmarkStageTimeout) as ctx:
            await run_stage("report", slow(), 1, completed_stages=["dag"])
        self.assertEqual(ctx.exception.stage, "report")
        self.assertEqual(ctx.exception.seconds, 1)
        self.assertEqual(ctx.exception.completed_stages, ["dag"])
        self.assertIn("report", str(ctx.exception))

    async def test_result_passes_through(self):
        async def quick():
            return {"ok": True}

        self.assertEqual(await run_stage("dag", quick(), 5), {"ok": True})


class FakeContext:
    def __init__(self, root: Path):
        self.root = root
        self.run_id = "skill-test-20261201-000000-abcdef12"
        self.state_path = root / "run-state.json"
        self.checkpoints_path = root / "checkpoints.jsonl"
        self.state_path.write_text(json.dumps({
            "schema_version": 1,
            "run_id": self.run_id,
            "skill_id": "competitor-benchmarking",
            "status": "running",
            "plan": [{"id": "inspect", "status": "completed"}],
        }, ensure_ascii=False), encoding="utf-8")
        self.checkpoints = []

    def load_state(self):
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def save_state(self, state):
        self.state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

    def checkpoint(self, message, data=None):
        self.checkpoints.append((message, data or {}))


class InterruptMarkTests(unittest.TestCase):
    def test_marks_needs_repair_and_keeps_run_id(self):
        with TemporaryDirectory() as tmp:
            context = FakeContext(Path(tmp))
            state = mark_benchmark_interrupted(
                context,
                stage="report",
                timeout_seconds=900,
                completed_stages=["dag"],
                reason="报告阶段超过 900s",
                artifacts={"matrix": "outputs/benchmark-matrix.json"},
            )
            self.assertEqual(state["status"], "needs_repair")
            self.assertEqual(state["run_id"], context.run_id)
            resume = state["resume"]
            self.assertEqual(resume["run_id"], context.run_id)
            self.assertEqual(resume["failed_stage"], "report")
            self.assertEqual(resume["completed_stages"], ["dag"])
            self.assertEqual(resume["attempts"], 1)
            self.assertEqual(resume["artifacts"]["matrix"], "outputs/benchmark-matrix.json")
            self.assertEqual(resume_stage(state), "report")
            self.assertTrue(context.checkpoints)
            self.assertIn("report", context.checkpoints[0][0])

    def test_second_interrupt_increments_attempts(self):
        with TemporaryDirectory() as tmp:
            context = FakeContext(Path(tmp))
            mark_benchmark_interrupted(context, stage="dag", timeout_seconds=600, completed_stages=[])
            state = mark_benchmark_interrupted(
                context, stage="report", timeout_seconds=900, completed_stages=["dag"],
            )
            self.assertEqual(state["resume"]["attempts"], 2)
            self.assertEqual(state["resume"]["failed_stage"], "report")

    def test_stage_completed_clears_resume_and_advances_status(self):
        with TemporaryDirectory() as tmp:
            context = FakeContext(Path(tmp))
            mark_benchmark_interrupted(
                context, stage="dag", timeout_seconds=600, completed_stages=[],
            )
            state = mark_benchmark_stage_completed(context, stage="dag", status="running")
            self.assertEqual(state["status"], "running")
            self.assertEqual(state["completed_stages"], ["dag"])
            self.assertNotIn("resume", state)
            self.assertEqual(resume_stage(state), "")
            self.assertTrue(any("阶段完成" in item[0] for item in context.checkpoints))

    def test_stage_completed_keeps_previous_stages(self):
        with TemporaryDirectory() as tmp:
            context = FakeContext(Path(tmp))
            mark_benchmark_stage_completed(context, stage="dag", status="running")
            state = mark_benchmark_stage_completed(context, stage="report", status="running")
            self.assertEqual(state["completed_stages"], ["dag", "report"])
            self.assertEqual(state["status"], "running")
            # completed 必须先有 validation=passed，否则拒绝写入。
            with self.assertRaises(ValueError):
                mark_benchmark_stage_completed(
                    context, stage="validate", status="completed", final_blocked=False,
                )
            state["validation"] = {"status": "passed"}
            context.save_state(state)
            state = mark_benchmark_stage_completed(
                context, stage="validate", status="completed", final_blocked=False,
            )
            self.assertEqual(state["status"], "completed")
            self.assertEqual(state["completed_stages"], ["dag", "report", "validate"])
            self.assertNotIn("resume", state)

    def test_completed_rejected_when_final_blocked(self):
        with TemporaryDirectory() as tmp:
            context = FakeContext(Path(tmp))
            state = context.load_state()
            state["validation"] = {"status": "passed"}
            context.save_state(state)
            with self.assertRaises(ValueError):
                mark_benchmark_stage_completed(
                    context, stage="validate", status="completed", final_blocked=True,
                )
            with self.assertRaises(ValueError):
                mark_benchmark_stage_completed(
                    context, stage="validate", status="completed",
                )

    def test_stage_completed_file_clears_resume(self):
        with TemporaryDirectory() as tmp:
            context = FakeContext(Path(tmp))
            mark_benchmark_interrupted(context, stage="dag", timeout_seconds=600, completed_stages=[])
            state = mark_stage_completed_file(context.state_path, stage="dag", status="running")
            self.assertEqual(state["status"], "running")
            self.assertEqual(state["completed_stages"], ["dag"])
            self.assertNotIn("resume", state)
            lines = context.checkpoints_path.read_text(encoding="utf-8").splitlines() \
                if context.checkpoints_path.is_file() else []
            self.assertTrue(any("阶段完成" in line for line in lines))

    def test_stage_completed_file_ignores_missing_state(self):
        with TemporaryDirectory() as tmp:
            self.assertIsNone(
                mark_stage_completed_file(Path(tmp) / "run-state.json", stage="dag"),
            )


class DeliveryFailedStateTests(unittest.TestCase):
    """交付门禁阻断必须落 failed，不能把 run-state 留在 running。"""

    def test_blocked_branch_writes_failed_state_and_reason(self):
        from app import mark_benchmark_delivery_failed

        with TemporaryDirectory() as tmp:
            context = FakeContext(Path(tmp))
            state = mark_benchmark_delivery_failed(context, {
                "matrix_failures": ["a"],
                "coverage_failures": ["b", "c"],
                "conclusions": {"passed": 1, "checked": 3},
            })
            self.assertEqual(state["status"], "failed")
            self.assertEqual(state["failure"]["code"], "delivery_blocked")
            self.assertEqual(state["failure"]["stage"], "validate")
            self.assertIn("matrix_failures=1", state["failure"]["reason"])
            self.assertIn("coverage=2", state["failure"]["reason"])
            self.assertIn("conclusions=1/3", state["failure"]["reason"])
            self.assertEqual(context.load_state()["status"], "failed")
            self.assertTrue(any("failed" in item[0] for item in context.checkpoints))


class ReactDecisionTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_decision_timeout_is_recorded_as_error(self):
        calls = []

        async def slow_decider(payload):
            calls.append(payload)
            await asyncio.sleep(1.2)
            return {"action": "done"}

        runtime = BoardReActRuntime(
            board="powertrain",
            research_object="零跑B10",
            questions=[{"question": "续航多少"}],
            call_tool=lambda tool, args: {},
            decide=slow_decider,
            allowed_tools=["miit_search_models"],
            max_calls=1,
            max_seconds=30,
            decision_timeout_seconds=1,
            decision_retries=1,
        )
        with self.assertRaises(ReactDecisionTimeout):
            await runtime._ask([], [], 1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(runtime.decision_errors), 2)
        self.assertTrue(all(item["status"] == "error" for item in runtime.decision_errors))
        self.assertTrue(all(item["kind"] == "decision" for item in runtime.decision_errors))

    async def test_run_stops_with_timeout_reason(self):
        async def slow_decider(payload):
            await asyncio.sleep(1.2)
            return {"action": "done"}

        runtime = BoardReActRuntime(
            board="powertrain",
            research_object="零跑B10",
            questions=[{"question": "续航多少"}],
            call_tool=lambda tool, args: {},
            decide=slow_decider,
            allowed_tools=["miit_search_models"],
            max_calls=3,
            max_seconds=30,
            decision_timeout_seconds=1,
            decision_retries=0,
        )
        result = await runtime.run()
        self.assertIn("超时", result["stop_reason"])
        self.assertTrue(result["decision_errors"])


if __name__ == "__main__":
    unittest.main()
