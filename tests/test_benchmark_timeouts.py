"""超时预算与中断续跑标记的单元测试（unittest，不依赖 pytest）。"""
import asyncio
import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from utils.benchmark_board_react import BoardReActRuntime, ReactDecisionTimeout
from utils.benchmark_timeouts import (
    BenchmarkStageTimeout,
    StageBudgetGate,
    benchmark_timeouts,
    closing_reserve_seconds,
    dag_extend_decision,
    flush_timeout_trace,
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
        self.assertEqual(values["dag_seconds"], 720)
        self.assertEqual(values["report_seconds"], 600)
        self.assertEqual(values["validate_seconds"], 120)
        self.assertEqual(values["closing_seconds"], 60)
        self.assertEqual(values["total_seconds"], 1500)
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
        self.assertEqual(values["dag_seconds"], 720)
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


class BudgetGateTests(unittest.TestCase):
    def test_dag_extend_decision_reads_node_state(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "benchmark-dag.json"
            path.write_text(json.dumps({
                "nodes": [{"id": "R1", "status": "completed"}],
            }), encoding="utf-8")
            allowed, reason = dag_extend_decision(path)
            self.assertTrue(allowed)
            self.assertIn("全部收口", reason)

            path.write_text(json.dumps({
                "nodes": [{"id": "R1", "status": "running"}],
            }), encoding="utf-8")
            allowed, reason = dag_extend_decision(path)
            self.assertFalse(allowed)
            self.assertIn("未收口", reason)

            self.assertFalse(dag_extend_decision(Path(tmp) / "missing.json")[0])

    def test_closing_reserve_is_fifteen_percent_of_dag_soft_limit(self):
        values = benchmark_timeouts(None)
        self.assertEqual(values["dag_hard_seconds"], 900)
        self.assertEqual(values["dag_closing_reserve_percent"], 15)
        self.assertEqual(values["react_node_watchdog_seconds"], 120)
        self.assertEqual(closing_reserve_seconds(None), int(720 * 0.15))

    def test_gate_extended_switches_to_closing_only(self):
        gate = StageBudgetGate(
            lambda: (True, "节点全部收口"), soft_seconds=720, hard_seconds=900,
        )
        self.assertTrue(gate.can_extend())
        self.assertEqual(gate.begin_extension(), 180)
        self.assertTrue(gate.extended)
        self.assertTrue(gate.closing_only)


class StageExtensionTests(unittest.IsolatedAsyncioTestCase):
    async def test_extends_when_only_closing_left(self):
        async def finishing():
            await asyncio.sleep(1.2)
            return {"ok": True}

        gate = StageBudgetGate(
            lambda: (True, "仅剩收口"), soft_seconds=1, hard_seconds=3,
        )
        started = time.monotonic()
        result = await run_stage("dag", finishing(), 1, hard_seconds=3, gate=gate)
        self.assertEqual(result, {"ok": True})
        self.assertTrue(gate.extended)
        self.assertTrue(gate.closing_only)
        self.assertGreaterEqual(time.monotonic() - started, 1.0)

    async def test_no_extension_when_nodes_still_running(self):
        async def still_running():
            await asyncio.sleep(10)

        gate = StageBudgetGate(
            lambda: (False, "仍有节点未收口"), soft_seconds=1, hard_seconds=2,
        )
        started = time.monotonic()
        with self.assertRaises(BenchmarkStageTimeout) as ctx:
            await run_stage("dag", still_running(), 1, hard_seconds=2, gate=gate)
        self.assertFalse(ctx.exception.extended)
        self.assertEqual(ctx.exception.seconds, 1)
        self.assertFalse(gate.extended)
        self.assertLess(time.monotonic() - started, 2.0)

    async def test_extended_timeout_uses_hard_limit(self):
        async def still_running():
            await asyncio.sleep(10)

        gate = StageBudgetGate(
            lambda: (True, "仅剩收口"), soft_seconds=1, hard_seconds=2,
        )
        with self.assertRaises(BenchmarkStageTimeout) as ctx:
            await run_stage("dag", still_running(), 1, hard_seconds=2, gate=gate)
        self.assertTrue(ctx.exception.extended)
        self.assertEqual(ctx.exception.seconds, 2)
        self.assertEqual(ctx.exception.soft_seconds, 1)
        self.assertTrue(gate.closing_only)


class TimeoutTraceTests(unittest.TestCase):
    class FakeHarness:
        def summary(self, events):
            return {
                "trace_id": "run-1", "model_calls": 2,
                "input_tokens": 30, "output_tokens": 10, "total_tokens": 40,
                "tool_calls": len(events),
            }

    def test_flush_writes_partial_trace_and_node_metrics(self):
        with TemporaryDirectory() as tmp:
            payload = flush_timeout_trace(
                self.FakeHarness(), tmp,
                stage="dag", timeout_seconds=900, reason="超时收口",
                dag_state={
                    "status": "running",
                    "evidence": [{"id": "E1"}],
                    "gaps": ["g1", "g2"],
                    "nodes": [
                        {"id": "R001", "tool": "miit_search_models", "board": "powertrain",
                         "status": "completed", "attempts": 1, "elapsed_ms": 1200},
                        {"id": "R002", "tool": "web_fetch", "board": "price",
                         "status": "failed", "attempts": 2, "elapsed_ms": 800,
                         "error": "看门狗"},
                    ],
                    "watchdog_timeouts": [{"node": "R002"}],
                },
                tool_events=[{"name": "miit_search_models", "status": "success"}],
                soft_seconds=720, extended=True,
            )
            self.assertTrue(payload["partial"])
            self.assertEqual(payload["timeout"]["stage"], "dag")
            self.assertTrue(payload["timeout"]["extended"])
            self.assertEqual(payload["evidence_count"], 1)
            self.assertEqual(payload["gap_count"], 2)
            self.assertEqual(len(payload["node_metrics"]), 2)
            self.assertEqual(payload["node_status_counts"], {"completed": 1, "failed": 1})
            self.assertEqual(payload["node_elapsed_ms_total"], 2000)
            written = json.loads((Path(tmp) / "harness-trace.json").read_text(encoding="utf-8"))
            self.assertEqual(written["total_tokens"], 40)
            self.assertEqual(written["watchdog_timeouts"], [{"node": "R002"}])


class NodeWatchdogTests(unittest.IsolatedAsyncioTestCase):
    async def test_hanging_node_marks_failed_and_continues(self):
        from unittest.mock import patch

        from utils.benchmark_research_dag import BenchmarkResearchDAG

        class HangingRuntime:
            def __init__(self, **_kwargs):
                pass

            async def run(self):
                await asyncio.sleep(30)

        with TemporaryDirectory() as tmp:
            dag = BenchmarkResearchDAG(
                path=Path(tmp) / "benchmark-dag.json", run_id="run-watchdog",
                target="目标车", questions=[], tools=[], planner=None,
                max_seconds=60, node_watchdog_seconds=1,
            )
            node = {
                "id": "R-001", "status": "pending", "attempts": 0,
                "question": "续航多少", "object": "目标车", "board": "price",
            }
            dag.state["nodes"].append(node)
            spec = {"key": "price", "label": "价格与权益"}
            plan = {
                "research_objects": [], "available_tools": [],
                "execution_limits": {"max_seconds_per_node": 1},
            }
            with patch("utils.benchmark_board_react.BoardReActRuntime", HangingRuntime):
                await dag.execute_react_node(node, spec, plan)
            self.assertEqual(node["status"], "failed")
            self.assertTrue(node.get("watchdog_timeout"))
            self.assertIn("看门狗", node["error"])
            self.assertEqual(dag.state["watchdog_timeouts"][0]["node"], "R-001")
            self.assertEqual(node["attempt_history"][-1]["runtime_status"], "timeout")


class TimeoutAssemblyTests(unittest.TestCase):
    def test_timeout_assembly_builds_matrix_and_report_without_model(self):
        from types import SimpleNamespace

        import app

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            outputs = root / "outputs"
            outputs.mkdir()
            (root / "working").mkdir()
            dag = {
                "target": "目标车", "competitors": ["竞品A"],
                "nodes": [{"id": "R001", "status": "completed", "board": "size"}],
                "evidence": [{
                    "id": "DAG-EV-001", "dimension": "轴距", "entity": "目标车",
                    "entities": ["目标车"], "summary": "目标车轴距 2800mm",
                    "quote": "轴距 2800mm", "source": "miit_pz_name",
                    "source_kind": "structured", "verdict": "supported",
                    "url_or_record_id": "MIIT-001", "node_id": "R001",
                }],
                "evidence_packs": {"R001": {
                    "research_object": "目标车",
                    "facts": [{
                        "metric": "轴距", "value": "2800", "unit": "mm",
                        "claim": "目标车轴距 2800mm", "quote": "轴距 2800mm",
                    }],
                }},
                "pool": {"members": [{"name": "目标车"}, {"name": "竞品A"}]},
            }
            (outputs / "benchmark-dag.json").write_text(
                json.dumps(dag, ensure_ascii=False), encoding="utf-8",
            )
            context = SimpleNamespace(
                run_id="run-timeout", outputs_dir=outputs,
                working_dir=root / "working", root=root,
            )
            result = app.assemble_benchmark_from_dag_evidence(context, dag)
            self.assertTrue(result["ok"])
            matrix = json.loads(
                (outputs / "benchmark-matrix.json").read_text(encoding="utf-8-sig"))
            self.assertTrue(str(matrix.get("generated_at") or "").strip())
            self.assertGreaterEqual(len(matrix.get("cells") or []), 1)
            self.assertTrue((outputs / "benchmark-report.md").is_file())
            self.assertIsInstance(result["report_check"], dict)


if __name__ == "__main__":
    unittest.main()
