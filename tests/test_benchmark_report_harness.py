import asyncio
import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from agentscope.message import TextBlock, ToolResultState
from agentscope.tool import ToolResponse

from utils.benchmark_report_harness import (
    ReportBudgetMiddleware,
    ReportTrace,
    evaluate_report_draft,
    is_allowed_report_tool,
    snapshot_report_draft,
)


class _ToolCall:
    def __init__(self, name):
        self.name = name


class ReportBudgetMiddlewareTests(unittest.IsolatedAsyncioTestCase):
    async def test_read_only_tool_rejected_without_execution(self):
        rejected = []
        middleware = ReportBudgetMiddleware(
            deadline=time.monotonic() + 300, max_steps=80,
            on_reject=lambda name, reason: rejected.append((name, reason)),
        )
        executed = []

        async def handler(**kwargs):
            executed.append(kwargs)
            yield ToolResponse(content=[TextBlock(text="should-not-run")])

        items = [
            item async for item in middleware.on_acting(
                agent=None,
                input_kwargs={"tool_call": _ToolCall("web_search")},
                next_handler=handler,
            )
        ]
        self.assertEqual(executed, [])
        self.assertEqual(len(items), 1)
        self.assertIsInstance(items[0], ToolResponse)
        self.assertEqual(items[0].state, ToolResultState.DENIED)
        self.assertEqual(rejected[0][0], "web_search")
        self.assertIn("禁止取数", rejected[0][1])

    async def test_write_tool_passes_through(self):
        middleware = ReportBudgetMiddleware(
            deadline=time.monotonic() + 300, max_steps=80,
        )
        executed = []

        async def handler(**kwargs):
            executed.append(kwargs)
            yield ToolResponse(content=[TextBlock(text="written")])

        items = [
            item async for item in middleware.on_acting(
                agent=None,
                input_kwargs={"tool_call": _ToolCall("workspace_write_text")},
                next_handler=handler,
            )
        ]
        self.assertEqual(len(executed), 1)
        self.assertEqual(items[0].state, ToolResultState.SUCCESS)

    async def test_system_prompt_injects_remaining_budget(self):
        middleware = ReportBudgetMiddleware(
            deadline=time.monotonic() + 120, max_steps=80,
        )
        middleware.steps = 5
        prompt = await middleware.on_system_prompt(None, "SYS")
        self.assertIn("剩余报告预算", prompt)
        self.assertIn("剩余轮次：75", prompt)
        self.assertIn("search", prompt)

    def test_tool_whitelist(self):
        self.assertTrue(is_allowed_report_tool("workspace_write_text"))
        # 报告阶段只放写入类；执行脚本/取数/只读一律拒绝。
        self.assertFalse(is_allowed_report_tool("mcp__skill_run_script"))
        self.assertFalse(is_allowed_report_tool("workspace_list"))
        self.assertFalse(is_allowed_report_tool("web_fetch"))
        self.assertFalse(is_allowed_report_tool("skill_package_inspect"))


class ReportDraftSchemaTests(unittest.TestCase):
    def test_empty_draft_fails_schema(self):
        result = evaluate_report_draft("", None)
        self.assertFalse(result["passed"])
        self.assertIn("报告正文为空", result["problems"])
        self.assertIn("正文过短", " ".join(result["problems"]))

    def test_placeholder_and_short_draft_fails(self):
        text = "# 结论先行\n续航数据 [待补充]\nTODO\n"
        result = evaluate_report_draft(text, None)
        self.assertFalse(result["passed"])
        joined = " ".join(result["problems"])
        self.assertIn("残留占位符", joined)
        self.assertIn("正文过短", joined)
        self.assertIn("七段结构不齐", joined)


class StageCostAttributionTests(unittest.TestCase):
    def test_stage_costs_split_and_unattributed(self):
        from utils.harness import RunHarness, record_agent_usage, set_active_harness, stage_scope

        class Reply:
            class Usage:
                input_tokens = 1000
                output_tokens = 100
            usage = Usage()

        harness = RunHarness("run-1", "competitor_benchmark")
        set_active_harness(harness)
        harness.touch_stage("入口与运行态")
        with stage_scope("节点内ReAct"):
            record_agent_usage(Reply(), "节点内ReAct")
        harness.add_model_call(input_tokens=500, output_tokens=50)
        summary = harness.summary([
            {"name": "board_react", "status": "ok"},
            {"name": "searxng_search", "status": "ok"},
            {"name": "unknown_tool", "status": "ok"},
        ])
        stages = summary["stage_costs"]
        self.assertEqual(stages["节点内ReAct"]["model_calls"], 1)
        self.assertEqual(stages["节点内ReAct"]["input_tokens"], 1000)
        self.assertEqual(stages["未归因"]["model_calls"], 1)
        self.assertEqual(stages["节点内ReAct"]["tool_calls"], 1)
        self.assertEqual(stages["三级检索"]["tool_calls"], 1)
        self.assertEqual(stages["未归因"]["tool_calls"], 1)
        self.assertEqual(summary["total_tokens"], 1650)
        self.assertGreater(summary["cost_cny"], 0)


class ReportTraceAndSnapshotTests(unittest.TestCase):
    def test_trace_records_rounds_and_final(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "report-trace.jsonl"
            trace = ReportTrace(path, max_steps=80)
            trace.record(round_no=1, text="abc", tools=["workspace_list"],
                         rejected=["web_search"], remaining_seconds=600)
            trace.record(round_no=2, text="abcdef", tools=["workspace_write_text"],
                         remaining_seconds=580)
            final = trace.finalize(reason="SCHEMA_FAIL", snapshot_path="snap.md",
                                   schema={"passed": False, "problems": ["x"]})
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([row["type"] for row in rows], ["round", "round", "final"])
            self.assertEqual(rows[0]["draft_chars"], 3)
            self.assertEqual(rows[1]["delta_chars"], 3)
            self.assertEqual(rows[0]["rejected_calls"], ["web_search"])
            self.assertEqual(rows[2]["tool_call_counts"]["workspace_write_text"], 1)
            self.assertEqual(rows[2]["rejected_tool_counts"]["web_search"], 1)
            self.assertEqual(final["termination_reason"], "SCHEMA_FAIL")

    def test_snapshot_marks_missing_sections(self):
        with TemporaryDirectory() as tmp:
            path = snapshot_report_draft(
                tmp, "草稿正文", reason="SCHEMA_FAIL", round_no=7,
                schema={"missing_sections": ["竞品矩阵"]},
            )
            content = path.read_text(encoding="utf-8")
            self.assertIn("竞品矩阵（未完成，因预算终止）", content)
            self.assertIn("草稿正文", content)
            self.assertIn("report-versions", str(path))


if __name__ == "__main__":
    unittest.main()
