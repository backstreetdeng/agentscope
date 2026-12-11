# -*- coding: utf-8 -*-
"""深度调研 DAG 执行器单测（utils/research_dag.py，MKT-003 补测 2026-12-10）。

覆盖：依赖顺序、动态补证 insert_before（目标等待/依赖继承）、条件跳过、
FatalError 中止、普通失败不拖垮全图。纯编排逻辑，不依赖网络与模型。
"""
import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils.research_dag import FatalError, ResearchDAG  # noqa: E402


def _ok(status: str = "completed", summary: str = "ok"):
    async def run(ctx):
        return status, summary
    return run


class TestResearchDag(unittest.TestCase):
    def test_dependency_order(self):
        dag = ResearchDAG()
        order: list[str] = []

        def runner(name):
            async def run(ctx):
                order.append(name)
                return "completed", name
            return run

        dag.add("a", "A", [], runner("a"))
        dag.add("b", "B", ["a"], runner("b"))
        dag.add("c", "C", ["b"], runner("c"))
        results = asyncio.run(dag.run({}))
        self.assertEqual(order, ["a", "b", "c"])
        self.assertEqual({k: v["status"] for k, v in results.items()},
                         {"a": "completed", "b": "completed", "c": "completed"})

    def test_insert_before_target_waits_for_gapfill(self):
        dag = ResearchDAG()
        order: list[str] = []

        def runner(name):
            async def run(ctx):
                order.append(name)
                return "completed", name
            return run

        dag.add("t2", "取证", [], runner("t2"))
        dag.add("t2b", "收敛", ["t2"], runner("t2b"))
        dag.add("t3", "撰写", ["t2b"], runner("t3"))
        dag.insert_before("t2b", "t2x", "补证", runner("t2x"))
        self.assertIn("t2x", dag._nodes["t2b"]["deps"])
        asyncio.run(dag.run({}))
        self.assertEqual(order, ["t2", "t2x", "t2b", "t3"])
        self.assertEqual(dag.results["t2b"]["deps"], ["t2", "t2x"])

    def test_insert_before_parallel_gapfills_with_explicit_deps(self):
        dag = ResearchDAG()
        dag.add("t2", "取证", [], _ok())
        dag.add("t2b", "收敛", ["t2"], _ok())
        dag.insert_before("t2b", "g1", "补证1", _ok(), deps=["t2"])
        dag.insert_before("t2b", "g2", "补证2", _ok(), deps=["t2"])
        self.assertEqual(dag._nodes["t2b"]["deps"], ["t2", "g1", "g2"])
        self.assertEqual(dag._nodes["g1"]["deps"], ["t2"])
        self.assertEqual(dag._nodes["g2"]["deps"], ["t2"])

    def test_condition_false_marks_skipped(self):
        dag = ResearchDAG()
        dag.add("a", "A", [], _ok())
        dag.add("b", "B", ["a"], _ok(), condition=lambda ctx: ctx.get("go"), skip_reason="DB 已覆盖")
        results = asyncio.run(dag.run({"go": False}))
        self.assertEqual(results["b"]["status"], "skipped")
        self.assertIn("DB 已覆盖", results["b"]["summary"])

    def test_node_failure_blocks_downstream(self):
        """M1.5-D2：普通节点失败必须阻断下游，下游不得读空 ctx 继续跑成「完成」。"""
        dag = ResearchDAG()
        ran = []

        async def boom(ctx):
            raise RuntimeError("工具超时")

        async def downstream(ctx):
            ran.append("b")
            return "completed", "ok"

        dag.add("a", "A", [], boom)
        dag.add("b", "B", ["a"], downstream)
        results = asyncio.run(dag.run({}))
        self.assertEqual(results["a"]["status"], "failed")
        self.assertIn("工具超时", results["a"]["summary"])
        self.assertEqual(results["b"]["status"], "blocked")
        self.assertEqual(ran, [], "下游节点不得在上游失败后执行")

    def test_blocked_propagates_transitively(self):
        dag = ResearchDAG()
        ran = []

        async def boom(ctx):
            raise RuntimeError("上游异常")

        def downstream(name):
            async def run(ctx):
                ran.append(name)
                return "completed", name
            return run

        dag.add("a", "A", [], boom)
        dag.add("b", "B", ["a"], downstream("b"))
        dag.add("c", "C", ["b"], downstream("c"))
        results = asyncio.run(dag.run({}))
        self.assertEqual({k: v["status"] for k, v in results.items()},
                         {"a": "failed", "b": "blocked", "c": "blocked"})
        self.assertEqual(ran, [])

    def test_missing_required_input_blocks_node(self):
        """节点入节点前校验必需键；缺键即 blocked，不得带着空 ctx 执行。"""
        dag = ResearchDAG()
        ran = []

        async def needs_sources(ctx):
            ran.append("node")
            return "completed", "ok"

        dag.add("a", "A", [], needs_sources, requires=["sources"])
        results = asyncio.run(dag.run({}))
        self.assertEqual(results["a"]["status"], "blocked")
        self.assertEqual(ran, [])

    def test_required_input_present_runs_normally(self):
        dag = ResearchDAG()
        dag.add("a", "A", [], _ok(), requires=["sources"])
        results = asyncio.run(dag.run({"sources": [1]}))
        self.assertEqual(results["a"]["status"], "completed")

    def test_missing_declared_output_marks_failed(self):
        """节点声明输出键却未产出，视为契约不满足（failed），不得静默完成。"""
        dag = ResearchDAG()

        async def forget(ctx):
            ctx["partial"] = 1
            return "completed", "ok"

        dag.add("a", "A", [], forget, outputs=["report"])
        results = asyncio.run(dag.run({}))
        self.assertEqual(results["a"]["status"], "failed")
        self.assertIn("report", results["a"]["summary"])

    def test_declared_output_present_completes(self):
        dag = ResearchDAG()

        async def produce(ctx):
            ctx["report"] = "正文"
            return "completed", "ok"

        dag.add("a", "A", [], produce, outputs=["report"])
        results = asyncio.run(dag.run({}))
        self.assertEqual(results["a"]["status"], "completed")

    def test_fatal_error_aborts_graph(self):
        dag = ResearchDAG()

        async def fatal(ctx):
            raise FatalError("取证完全失败")

        ran = []

        async def late(ctx):
            ran.append("b")
            return "completed", "ok"

        dag.add("a", "A", [], fatal)
        dag.add("b", "B", ["a"], late)
        with self.assertRaises(FatalError):
            asyncio.run(dag.run({}))
        self.assertEqual(ran, [])
        self.assertEqual(dag.results["a"]["status"], "failed")

    def test_duplicate_and_missing_registration_rejected(self):
        dag = ResearchDAG()
        dag.add("a", "A", [], _ok())
        with self.assertRaises(ValueError):
            dag.add("a", "A2", [], _ok())
        with self.assertRaises(ValueError):
            dag.insert_before("nope", "x", "X", _ok())

    def test_trace_records_attempts_and_duration(self):
        dag = ResearchDAG()
        dag.add("a", "A", [], _ok(summary="done"))
        asyncio.run(dag.run({}))
        self.assertEqual(len(dag.trace), 1)
        entry = dag.trace[0]
        self.assertEqual(entry["node_id"], "a")
        self.assertEqual(entry["attempt"], 1)
        self.assertGreaterEqual(entry["duration_ms"], 0)
        self.assertTrue(dag.trace_payload())


if __name__ == "__main__":
    unittest.main()
