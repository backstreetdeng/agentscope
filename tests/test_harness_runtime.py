"""深研 Harness 执行控制层单测：终态 / 超时 / 白名单 / 门禁重试 / JSONL。"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from utils.harness_runtime import (  # noqa: E402
    CLASS_EMPTY,
    CLASS_INVALID_INPUT,
    CLASS_PERMISSION,
    CLASS_TIMEOUT,
    STOP_COMPLETED,
    STOP_FATAL,
    STOP_RETRIES,
    GateRegistry,
    GateResult,
    HarnessHalt,
    HarnessRun,
    RunBudget,
    ToolPolicy,
    ToolReceipt,
    ToolSpec,
)


def _read_events(path: Path) -> list[dict]:
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [json.loads(line) for line in lines]


class StateMachineTerminalTests(unittest.IsolatedAsyncioTestCase):
    async def test_retry_exhausted_writes_failed_not_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            event_path = Path(tmp) / "events.jsonl"
            run = HarnessRun(
                "retry-run",
                budget=RunBudget(max_stage_retries=1, retry_backoff_seconds=0),
                event_path=event_path,
            )

            async def always_fail(attempt: int, strategy: dict) -> tuple[str, str]:
                return "failed", f"attempt {attempt} failed"

            status, summary = await run.run_stage("s1", "阶段一", always_fail)

            self.assertEqual(status, "failed")
            node = run.state.nodes["s1"]
            self.assertEqual(node.status, "failed")
            self.assertEqual(node.attempts, 2)
            self.assertNotEqual(node.status, "pending")

            audit = run.finish(STOP_RETRIES, "重试耗尽")
            self.assertEqual(audit["status"], "failed")
            self.assertEqual(audit["termination_reason"], STOP_RETRIES)
            self.assertTrue(audit["fail_loud"])
            self.assertFalse(
                [item for item in audit["nodes"].values() if item["status"] == "pending"]
            )

            events = _read_events(event_path)
            self.assertEqual([item["event"] for item in events].count("stage_retry"), 1)
            self.assertEqual(events[-1]["event"], "run_end")

    async def test_unclosed_node_is_forced_failed_on_finish(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = HarnessRun(
                "terminal-run",
                budget=RunBudget(max_stage_retries=0),
                event_path=Path(tmp) / "events.jsonl",
            )
            run.begin_node("s2", "未收口节点")
            audit = run.finish(STOP_FATAL, "上游异常")

            node = audit["nodes"]["s2"]
            self.assertEqual(node["status"], "failed")
            self.assertTrue(node["terminal_enforced"])
            self.assertIn("terminal_enforced", node["reason"])
            self.assertEqual(audit["status"], "failed")


class ToolDisciplineTests(unittest.IsolatedAsyncioTestCase):
    async def test_single_call_timeout_is_classified(self):
        with tempfile.TemporaryDirectory() as tmp:
            event_path = Path(tmp) / "events.jsonl"
            spec = ToolSpec(
                "slow", "op",
                {"type": "object", "properties": {}, "additionalProperties": False},
                timeout_seconds=0.05,
            )
            run = HarnessRun(
                "timeout-run",
                budget=RunBudget(max_stage_retries=0, retry_backoff_seconds=0),
                tool_policy=ToolPolicy([spec]),
                event_path=event_path,
            )

            async def slow_runner(capability: str, tool: str, **payload):
                await asyncio.sleep(0.2)
                return {"status": "ok"}

            receipt = await run.call_tool("slow", "op", runner=slow_runner, max_attempts=1)

            self.assertFalse(receipt.ok)
            self.assertTrue(receipt.raised)
            self.assertEqual(receipt.classification, CLASS_TIMEOUT)
            self.assertEqual(receipt.error_type, "timeout")
            self.assertLess(receipt.elapsed_ms, 200)
            run.finish("ABORTED", "timeout test")

            tool_events = [item for item in _read_events(event_path)
                           if item["event"] == "tool_call"]
            self.assertEqual(len(tool_events), 1)
            self.assertEqual(tool_events[0]["error_class"], CLASS_TIMEOUT)
            self.assertEqual(tool_events[0]["step"], "run")

    async def test_whitelist_blocks_before_runner(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = ToolSpec(
                "secret", "read",
                {"type": "object", "properties": {}, "additionalProperties": False},
            )
            run = HarnessRun(
                "blocked-run",
                tool_policy=ToolPolicy([spec], allowed=[]),
                event_path=Path(tmp) / "events.jsonl",
            )
            called: list[str] = []

            def should_not_run(capability: str, tool: str, **payload):
                called.append(tool)
                return {"status": "ok"}

            receipt = await run.call_tool("secret", "read", runner=should_not_run)

            self.assertEqual(called, [])
            self.assertFalse(receipt.ok)
            self.assertTrue(receipt.raised)
            self.assertEqual(receipt.classification, CLASS_PERMISSION)
            run.finish(STOP_COMPLETED)

    async def test_schema_validation_rejects_bad_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = ToolSpec(
                "db", "search",
                {
                    "type": "object",
                    "properties": {"query": {"type": "string", "minLength": 1}},
                    "required": ["query"],
                    "additionalProperties": False,
                },
            )
            run = HarnessRun(
                "schema-run",
                tool_policy=ToolPolicy([spec]),
                event_path=Path(tmp) / "events.jsonl",
            )
            called: list[dict] = []

            def should_not_run(capability: str, tool: str, **payload):
                called.append(payload)
                return {"status": "ok"}

            receipt = await run.call_tool("db", "search", runner=should_not_run, query="")

            self.assertEqual(called, [])
            self.assertFalse(receipt.ok)
            self.assertEqual(receipt.classification, CLASS_INVALID_INPUT)
            run.finish(STOP_COMPLETED)

    async def test_tool_call_budget_halts_loudly(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = ToolSpec(
                "db", "search",
                {"type": "object", "properties": {},
                 "additionalProperties": False},
            )
            run = HarnessRun(
                "budget-run",
                budget=RunBudget(max_tool_calls=1, max_stage_retries=0),
                tool_policy=ToolPolicy([spec]),
                event_path=Path(tmp) / "events.jsonl",
            )

            def ok_runner(capability: str, tool: str, **payload):
                return {"status": "ok", "items": [1]}

            first = await run.call_tool("db", "search", runner=ok_runner)
            self.assertTrue(first.ok)
            with self.assertRaises(HarnessHalt) as ctx:
                await run.call_tool("db", "search", runner=ok_runner)
            self.assertEqual(ctx.exception.reason, "BUDGET_STEP")

            audit = run.finish("BUDGET_STEP", "工具预算耗尽")
            self.assertEqual(audit["status"], "failed")
            self.assertTrue(audit["fail_loud"])


class DegradedStatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_degraded_is_fail_loud_and_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            event_path = Path(tmp) / "events.jsonl"
            run = HarnessRun("degraded-run", event_path=event_path)
            run.begin_node("n1", "取证")
            run.end_node("n1", "completed", "ok")
            audit = run.finish("COMPLETED", degraded_reasons=["去重来源不足"])

            self.assertEqual(audit["status"], "degraded")
            self.assertTrue(audit["fail_loud"])
            self.assertEqual(audit["degraded_reasons"], ["去重来源不足"])

            rows = [json.loads(line) for line in event_path.read_text(
                encoding="utf-8").splitlines() if line.strip()]
            run_end = [row for row in rows if row["event"] == "run_end"][-1]
            self.assertEqual(run_end["status"], "degraded")
            self.assertEqual(run_end["degraded_reasons"], ["去重来源不足"])


class GateRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_gate_fail_changes_strategy_then_retries(self):
        with tempfile.TemporaryDirectory() as tmp:
            event_path = Path(tmp) / "events.jsonl"
            gates = GateRegistry()

            def coverage(ctx: dict) -> GateResult:
                passed = int(ctx.get("depth") or 1) >= 2
                return GateResult(
                    passed,
                    reason="覆盖深度不足" if not passed else "覆盖达标",
                    suggested_action="deepen_slot" if not passed else "none",
                )

            gates.register("coverage", coverage)
            run = HarnessRun(
                "gate-run",
                budget=RunBudget(max_stage_retries=1, retry_backoff_seconds=0),
                gates=gates,
                event_path=event_path,
            )
            ctx: dict = {"depth": 1}

            async def stage(attempt: int, strategy: dict) -> tuple[str, str]:
                if strategy.get("depth"):
                    ctx["depth"] = int(strategy["depth"])
                return "completed", f"attempt={attempt}; depth={ctx['depth']}"

            def strategy(gate: GateResult, current: dict, attempt: int) -> dict:
                return {"depth": 2, "because": gate.suggested_action}

            status, _summary = await run.run_stage(
                "g1", "覆盖门禁阶段", stage,
                gate="coverage", ctx=ctx, strategy_fn=strategy,
            )

            self.assertEqual(status, "succeeded")
            self.assertEqual(ctx["depth"], 2)
            self.assertEqual(run.state.nodes["g1"].attempts, 2)
            gate_events = [item for item in _read_events(event_path)
                           if item["event"] == "gate"]
            self.assertEqual([item["passed"] for item in gate_events], [False, True])
            self.assertTrue(any(item["event"] == "gate_retry"
                                for item in _read_events(event_path)))

            audit = run.finish(STOP_COMPLETED)
            self.assertEqual(audit["status"], "succeeded")


class EventStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_minimal_real_call_writes_parseable_jsonl_and_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            event_path = tmp_path / "events.jsonl"
            audit_path = tmp_path / "audit.json"
            payload_file = tmp_path / "real-call.txt"
            spec = ToolSpec(
                "local_fs", "write_read",
                {
                    "type": "object",
                    "properties": {"path": {"type": "string", "minLength": 1}},
                    "required": ["path"],
                    "additionalProperties": False,
                },
                timeout_seconds=5,
            )
            run = HarnessRun(
                "real-run",
                tool_policy=ToolPolicy([spec]),
                event_path=event_path,
                audit_path=audit_path,
            )

            async def real_file_runner(capability: str, tool: str, **payload):
                path = Path(payload["path"])
                path.write_text("harness-real-call", encoding="utf-8")
                return {
                    "status": "ok",
                    "items": [{"content": path.read_text(encoding="utf-8")}],
                }

            run.begin_node("n1", "本地真实读写")
            receipt = await run.call_tool(
                "local_fs", "write_read", runner=real_file_runner, path=str(payload_file),
            )
            run.end_node("n1", "completed", "real call ok")
            audit = run.finish(STOP_COMPLETED)

            self.assertTrue(receipt.ok)
            self.assertTrue(payload_file.is_file())
            self.assertTrue(event_path.is_file())
            self.assertTrue(audit_path.is_file())

            events = _read_events(event_path)
            names = [item["event"] for item in events]
            self.assertEqual(names[0], "run_start")
            self.assertIn("node_start", names)
            self.assertIn("tool_call", names)
            self.assertIn("node_end", names)
            self.assertEqual(names[-1], "run_end")

            tool_event = next(item for item in events if item["event"] == "tool_call")
            self.assertEqual(tool_event["step"], "n1")
            self.assertEqual(tool_event["tool"], "local_fs/write_read")
            self.assertIsInstance(tool_event["elapsed_ms"], int)
            self.assertEqual(tool_event["tokens"], {"input": 0, "output": 0})
            self.assertIn("item_count", tool_event["result_summary"])

            written_audit = json.loads(audit_path.read_text(encoding="utf-8"))
            self.assertEqual(written_audit["status"], "succeeded")
            self.assertEqual(written_audit["usage"]["tool_calls"], 1)
            self.assertIn("local_fs/write_read",
                          written_audit["usage"]["tool_calls_by_tool"])
            self.assertEqual(audit["run_id"], "real-run")


class ConcurrencyBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_calls_never_exceed_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = ToolSpec(
                "db", "search",
                {"type": "object", "properties": {}, "additionalProperties": False},
                max_attempts=1,
            )
            run = HarnessRun(
                "concurrent-budget",
                budget=RunBudget(max_tool_calls=5, max_stage_retries=0),
                tool_policy=ToolPolicy([spec]),
                event_path=Path(tmp) / "events.jsonl",
            )
            executed = 0

            async def runner(capability: str, tool: str, **payload):
                nonlocal executed
                executed += 1
                await asyncio.sleep(0.01)
                return {"status": "ok", "items": [1]}

            results = await asyncio.gather(
                *[run.call_tool("db", "search", runner=runner) for _ in range(20)],
                return_exceptions=True,
            )

            receipts = [item for item in results if isinstance(item, ToolReceipt)]
            halts = [item for item in results if isinstance(item, HarnessHalt)]
            self.assertEqual(executed, 5)
            self.assertEqual(len(receipts), 5)
            self.assertEqual(len(halts), 15)
            self.assertEqual(run.tool_calls, 5)
            self.assertTrue(all(item.ok for item in receipts))

            audit = run.finish("BUDGET_STEP", "并发预算耗尽")
            self.assertEqual(audit["usage"]["tool_calls"], 5)
            self.assertLessEqual(audit["usage"]["tool_calls"], 5)


class SyncEntryTests(unittest.IsolatedAsyncioTestCase):
    async def test_sync_entry_rejects_running_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = ToolSpec(
                "db", "search",
                {"type": "object", "properties": {}, "additionalProperties": False},
            )
            run = HarnessRun(
                "sync-loop",
                tool_policy=ToolPolicy([spec]),
                event_path=Path(tmp) / "events.jsonl",
            )
            with self.assertRaises(RuntimeError) as ctx:
                run.call_tool_sync("db", "search")
            self.assertIn("运行中的事件循环", str(ctx.exception))
            self.assertEqual(run.tool_calls, 0)
            run.finish("ABORTED", "sync in loop")


class SyncEntryNoLoopTests(unittest.TestCase):
    def test_sync_entry_runs_without_running_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = ToolSpec(
                "db", "search",
                {"type": "object", "properties": {}, "additionalProperties": False},
            )
            run = HarnessRun(
                "sync-no-loop",
                tool_policy=ToolPolicy([spec]),
                event_path=Path(tmp) / "events.jsonl",
                tool_runner=lambda capability, tool, **payload: {
                    "status": "ok", "items": [1]},
            )
            receipt = run.call_tool_sync("db", "search")
            self.assertTrue(receipt.ok)
            self.assertEqual(run.tool_calls, 1)
            audit = run.finish(STOP_COMPLETED)
            self.assertEqual(audit["usage"]["tool_calls"], 1)


class EmptyResultTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_list_is_not_success_and_needs_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            event_path = Path(tmp) / "events.jsonl"
            spec = ToolSpec(
                "db", "search",
                {"type": "object", "properties": {}, "additionalProperties": False},
            )
            run = HarnessRun(
                "empty-run",
                tool_policy=ToolPolicy([spec]),
                event_path=event_path,
            )

            def empty_runner(capability: str, tool: str, **payload):
                return {"status": "ok", "items": []}

            receipt = await run.call_tool("db", "search", runner=empty_runner)

            self.assertFalse(receipt.ok)
            self.assertFalse(receipt.raised)
            self.assertEqual(receipt.status, "empty")
            self.assertEqual(receipt.classification, CLASS_EMPTY)
            self.assertTrue(receipt.needs_review)

            audit = run.finish(STOP_COMPLETED)
            self.assertEqual(audit["usage"]["empty"], 1)
            self.assertEqual(audit["usage"]["needs_review"], 1)
            self.assertEqual(audit["usage"]["errors"], 1)
            self.assertEqual(audit["usage"]["error_classes"][CLASS_EMPTY], 1)

            tool_event = next(item for item in _read_events(event_path)
                              if item["event"] == "tool_call")
            self.assertFalse(tool_event["ok"])
            self.assertEqual(tool_event["error_class"], CLASS_EMPTY)
            self.assertTrue(tool_event["needs_review"])
            self.assertIn("needs_review", tool_event["result_summary"])


class HarnessSwitchTests(unittest.TestCase):
    def test_default_is_off(self):
        from utils import research_pipeline as rp

        old = os.environ.pop("RESEARCH_HARNESS", None)
        try:
            self.assertFalse(rp._harness_enabled())
        finally:
            if old is not None:
                os.environ["RESEARCH_HARNESS"] = old

    def test_on_values_enable_control_layer(self):
        from utils import research_pipeline as rp

        old = os.environ.get("RESEARCH_HARNESS")
        try:
            for value in ("on", "1", "true", "YES"):
                os.environ["RESEARCH_HARNESS"] = value
                self.assertTrue(rp._harness_enabled(), value)
            os.environ["RESEARCH_HARNESS"] = "off"
            self.assertFalse(rp._harness_enabled())
        finally:
            if old is None:
                os.environ.pop("RESEARCH_HARNESS", None)
            else:
                os.environ["RESEARCH_HARNESS"] = old


if __name__ == "__main__":
    unittest.main()
