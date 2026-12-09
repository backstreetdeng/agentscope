"""板块超时两分法与预算台账字段的回归测试（unittest）。"""
import asyncio
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from utils import benchmark_research_dag as dag_module
from utils.benchmark_research_dag import BenchmarkResearchDAG


class BoardTimeoutPhaseTests(unittest.TestCase):
    def setUp(self):
        # 分类方法不依赖实例状态，直接构造空实例即可。
        self.dag = BenchmarkResearchDAG.__new__(BenchmarkResearchDAG)

    def test_nodes_not_finished_keeps_original_copy(self):
        phase, note = self.dag.board_timeout_state(
            nodes_finished=False,
            wrapup={"step": "reflection", "elapsed_ms": 1200, "timed_out": True},
            nodes_run=3,
            nodes_total=8,
        )
        self.assertEqual(phase, "nodes")
        self.assertIn("取证未完成·预算耗尽", note)
        self.assertIn("3/8", note)

    def test_nodes_finished_reflection_timeout_is_separated(self):
        phase, note = self.dag.board_timeout_state(
            nodes_finished=True,
            wrapup={"step": "reflection", "elapsed_ms": 1500, "timed_out": True},
            nodes_run=8,
            nodes_total=8,
        )
        self.assertEqual(phase, "wrapup")
        self.assertIn("节点已完成，收尾（复盘）超时", note)
        self.assertIn("reflection", note)
        self.assertIn("1500ms", note)
        self.assertNotIn("已跑 8/8 节点", note)

    def test_nodes_finished_recheck_timeout_labels_recheck(self):
        phase, note = self.dag.board_timeout_state(
            nodes_finished=True,
            wrapup={"step": "recheck", "elapsed_ms": 900, "timed_out": True},
            nodes_run=8,
            nodes_total=8,
        )
        self.assertEqual(phase, "wrapup")
        self.assertIn("收尾（重验）超时", note)
        self.assertIn("recheck", note)


class BoardBudgetLedgerTests(unittest.TestCase):
    def test_budget_exposes_formula_allocated_and_remaining(self):
        with TemporaryDirectory() as tmp:
            dag = BenchmarkResearchDAG(
                path=Path(tmp) / "benchmark-dag.json",
                run_id="skill-test-20261204-000000-abcdef12",
                target="测试车型",
                questions=[],
                tools=[],
                planner=lambda *_args, **_kwargs: {"actions": [], "evidence": [], "gaps": []},
                max_seconds=540,
            )
            dag.react_plans["price"] = {"research_questions": [{}, {}, {}]}
            budget = dag.board_budget({"key": "price", "label": "价格与权益"})
            self.assertIn("clamp(", budget["formula"])
            self.assertGreater(budget["allocated_seconds"], 0)
            self.assertGreaterEqual(budget["remaining_dag_seconds"], 0)
            self.assertLessEqual(budget["effective_seconds"], budget["remaining_dag_seconds"])


class HardBoardBudgetTests(unittest.TestCase):
    """P0-3：价格等硬约束板块必须预留最小节点，截断写进 skip 台账。"""

    def _dag(self, tmp: str, *, max_nodes: int = 10) -> BenchmarkResearchDAG:
        return BenchmarkResearchDAG(
            path=Path(tmp) / "benchmark-dag.json",
            run_id="skill-test-20261206-000000-abcdef12",
            target="测试车型",
            questions=[],
            tools=[],
            planner=lambda *_args, **_kwargs: {"actions": [], "evidence": [], "gaps": []},
            max_nodes=max_nodes,
            react_boards={"powertrain", "price", "size", "adas", "cockpit", "chassis"},
            react_plans={
                "powertrain": {"research_questions": [{"id": f"p{i}"} for i in range(6)]},
                "price": {"research_questions": [{"id": f"x{i}"} for i in range(8)]},
                "size": {"research_questions": [{"id": f"s{i}"} for i in range(4)]},
                "adas": {"research_questions": [{"id": f"a{i}"} for i in range(2)]},
                "cockpit": {"research_questions": [{"id": f"c{i}"} for i in range(2)]},
                "chassis": {"research_questions": [{"id": f"h{i}"} for i in range(2)]},
            },
        )

    def test_price_kept_when_budget_only_allows_min_nodes(self):
        with TemporaryDirectory() as tmp:
            dag = self._dag(tmp)
            kept = dag.select_react_board_specs()
            keys = [spec["key"] for spec in kept]
            self.assertIn("price", keys)
            # 软板块在预算耗尽时整块截断，但必须留痕，不能静默消失。
            self.assertNotIn("size", keys)
            trim_reasons = [
                item.get("reason", "")
                for item in dag.state.get("skips") or []
                if item.get("reason") == "budget_board_trim"
            ]
            self.assertTrue(trim_reasons)
            self.assertTrue(any(
                item.get("board") == "size" or "尺寸" in str(item.get("query") or "")
                for item in dag.state.get("skips") or []
            ))

    def test_tier_scan_is_capped_to_reserve_node_time(self):
        with TemporaryDirectory() as tmp:
            dag = self._dag(tmp)
            dag.max_seconds = 10
            dag.board_seconds = 10
            dag.board_min_seconds = 10
            dag.board_max_seconds = 10
            dag.board_overhead_seconds = 0
            dag.board_node_seconds = 1
            dag.deadline = time.monotonic() + 10
            observed: dict[str, float] = {}

            async def fake_tier(spec):
                observed["tier"] = dag_module._BOARD_DEADLINE.get()

            async def fake_react(spec):
                observed["react"] = dag_module._BOARD_DEADLINE.get()

            dag.run_board_tier_scan = fake_tier
            dag.run_react_board = fake_react
            asyncio.run(dag._run_one_board({"key": "price", "label": "价格与权益"}))
            self.assertIn("tier", observed)
            self.assertIn("react", observed)
            # tier scan 只能占板块预算的 40%，剩余时间必须留给 ReAct 节点。
            self.assertLess(observed["tier"], observed["react"])

    def test_board_timeout_enters_skip_ledger(self):
        with TemporaryDirectory() as tmp:
            dag = self._dag(tmp)
            dag.note_board_timeout({"key": "price", "label": "价格与权益"}, reason="测试超时")
            skips = dag.state.get("skips") or []
            self.assertTrue(any(
                item.get("reason") == "budget_board_timeout" for item in skips
            ))


if __name__ == "__main__":
    unittest.main()
