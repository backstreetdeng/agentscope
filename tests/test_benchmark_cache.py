"""结果级缓存与预算到点转部分交付的离线回放测试（unittest）。"""
import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from utils.benchmark_cache import BenchmarkResultCache
from utils.benchmark_partial_report import build_timeout_delivery
from utils.benchmark_research_dag import BenchmarkResearchDAG
from utils.benchmark_timeouts import BenchmarkStageTimeout, run_stage


class FakeTool:
    """最小只读工具替身：调用次数可核对，返回固定 JSON 文本。"""

    is_error = False

    def __init__(self, name: str, payload: dict) -> None:
        self.name = name
        self.description = name
        self.payload = payload
        self.calls = 0
        self.input_schema = {
            "type": "object",
            "properties": {
                "car_id": {"type": "string"},
                "model": {"type": "string"},
                "keyword": {"type": "string"},
            },
        }

    async def call(self, **kwargs):
        self.calls += 1
        text = json.dumps(self.payload, ensure_ascii=False)
        return SimpleNamespace(content=[SimpleNamespace(text=text)])


def _cache(tmp: Path, batch: str = "B1") -> BenchmarkResultCache:
    return BenchmarkResultCache(
        {"benchmark_cache": {"enabled": True, "batch": batch}},
        root=tmp / "cache",
    )


def _dag(tmp: Path, tools: list, cache: BenchmarkResultCache) -> BenchmarkResearchDAG:
    return BenchmarkResearchDAG(
        path=tmp / "benchmark-dag.json",
        run_id="skill-test-20261204-000000-abcdef12",
        target="测试车型",
        questions=[],
        tools=tools,
        planner=lambda *_args, **_kwargs: {"actions": [], "evidence": [], "gaps": []},
        max_seconds=60,
        result_cache=cache,
    )


class DagCacheReplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_query_second_call_hits_cache(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            tool = FakeTool("miit_get_model_detail", {"items": [{"pz_name": "车长", "pz_value": "4600"}]})
            dag = _dag(root, [tool], _cache(root))
            first = await dag._react_call_tool("miit_get_model_detail", {"car_id": "75165"})
            second = await dag._react_call_tool("miit_get_model_detail", {"car_id": "75165"})
            self.assertEqual(tool.calls, 1)
            self.assertFalse(first["cache_hit"])
            self.assertTrue(second["cache_hit"])
            self.assertEqual(second["status"], "hit")

    async def test_empty_result_is_cached_with_short_ttl(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            tool = FakeTool("miit_get_model_detail", {"items": [], "total": 0})
            dag = _dag(root, [tool], _cache(root))
            await dag._react_call_tool("miit_get_model_detail", {"car_id": "0"})
            second = await dag._react_call_tool("miit_get_model_detail", {"car_id": "0"})
            self.assertEqual(tool.calls, 1)
            self.assertTrue(second["cache_hit"])
            self.assertEqual(second["status"], "empty")

    async def test_batch_change_invalidates_cache(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = _cache(root, "B1")
            self.assertTrue(first.put("miit_get_model_detail", {"car_id": "1"},
                                      '{"items":[1]}', status="ok"))
            self.assertIsNotNone(first.get("miit_get_model_detail", {"car_id": "1"}))
            second = _cache(root, "B2")
            self.assertIsNone(second.get("miit_get_model_detail", {"car_id": "1"}))


class SalesNotCachedTests(unittest.IsolatedAsyncioTestCase):
    async def test_sales_query_never_cached(self):
        from agents.benchmark_agent import ToolResultCache
        from agentscope.message import TextBlock
        from agentscope.tool import ToolChunk

        with TemporaryDirectory() as tmp:
            cache = ToolResultCache(_cache(Path(tmp)))
            calls = {"n": 0}

            async def handler(**_kwargs):
                calls["n"] += 1
                yield ToolChunk(content=[TextBlock(text='{"items":[{"month":"2026-05"}]}')])

            tool = SimpleNamespace(name="benchmark_monthly_sales")
            for _ in range(2):
                async for _chunk in cache.on_tool_call(
                    tool, {"model": "零跑D19"}, handler,
                ):
                    pass
            self.assertEqual(calls["n"], 2)
            self.assertEqual(cache.hits, 0)
            self.assertIsNone(cache.cache.classify("benchmark_monthly_sales", {"model": "零跑D19"}))

    async def test_trim_query_hits_cache_in_report_middleware(self):
        from agents.benchmark_agent import ToolResultCache
        from agentscope.message import TextBlock
        from agentscope.tool import ToolChunk

        with TemporaryDirectory() as tmp:
            cache = ToolResultCache(_cache(Path(tmp)))
            calls = {"n": 0}

            async def handler(**_kwargs):
                calls["n"] += 1
                yield ToolChunk(content=[TextBlock(text='{"items":[{"pz_name":"车长"}]}')])

            tool = SimpleNamespace(name="miit_get_model_detail")
            for _ in range(2):
                async for _chunk in cache.on_tool_call(
                    tool, {"car_id": "75165", "keyword": "车长"}, handler,
                ):
                    pass
            self.assertEqual(calls["n"], 1)
            self.assertEqual(cache.hits, 1)


class BudgetPartialDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_stage_timeout_turns_into_partial_delivery(self):
        async def slow():
            await asyncio.sleep(5)

        with self.assertRaises(BenchmarkStageTimeout):
            await run_stage("report", slow(), 0.05, completed_stages=["dag"])

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            delivery = build_timeout_delivery(
                run_id="skill-test-20261204-000000-abcdef12",
                question="零跑D19 对标",
                root=root,
                stage="report",
                timeout_seconds=600,
                elapsed_ms=1234,
                dag_result={"evidence": [], "gaps": ["数据缺口"]},
                completed_stages=["dag"],
            )
            self.assertIn("部分交付", delivery["partial_report"]["label"])
            self.assertTrue(Path(delivery["partial_report"]["path"]).is_file())
            self.assertIn("report", delivery["answer"])
            self.assertTrue(delivery["gate_failures"])


if __name__ == "__main__":
    unittest.main()
