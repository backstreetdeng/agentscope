# -*- coding: utf-8 -*-
"""检索层序回归：知识库 → 数据库 → 联网（用户口径）。

覆盖：
1. DAG 边序 n2_plan→n4_kb→n3_db→n5_web；
2. _should_run_kb 不因 DB 覆盖而跳过，仅纯结构化（无 kb 槽位）跳过且理由落 ledger；
3. n4_kb 对全部 kb 槽位前置检索（含已覆盖槽位）；
4. n5_web 厚度门触发时必须真实调用公网，不允许空转。
"""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils.research_pipeline import (  # noqa: E402
    WEB_MIN_INTERNAL_HITS,
    Collector,
    _n4_kb,
    _n5_web,
    _should_run_kb,
    _should_run_web,
    build_dag,
)
import utils.research_pipeline as rp  # noqa: E402


def _slot(slot_id: str, layers: list[str]) -> dict:
    return {"id": slot_id, "name": slot_id, "required": True,
            "min_evidence": 1, "must_include": [], "layers": layers}


class TestDagOrder(unittest.TestCase):
    """层序：知识库前置，数据库随后，公网最后。"""

    def test_kb_before_db_before_web(self) -> None:
        dag = build_dag()
        nodes = dag._nodes
        # M1.5 起 n2_plan 与 n4_kb 之间插入反方取证节点 n2c_counter（可条件跳过）。
        self.assertEqual(nodes["n2c_counter"]["deps"], ["n2_plan"])
        self.assertEqual(nodes["n4_kb"]["deps"], ["n2c_counter"])
        self.assertEqual(nodes["n3_db"]["deps"], ["n4_kb"])
        self.assertEqual(nodes["n5_web"]["deps"], ["n3_db"])


class TestShouldRunKb(unittest.TestCase):
    """KB 判定：默认执行；仅纯结构化题（无 kb 槽位）跳过。"""

    def test_runs_even_when_db_covered(self) -> None:
        ctx = {
            "slots": [_slot("sales", ["db", "kb", "web"])],
            "unresolved_required_slots": [],  # DB 已覆盖全部槽位
        }
        self.assertTrue(_should_run_kb(ctx))
        self.assertIn("前置复核", ctx["_cond_reasons"]["n4_kb"])

    def test_skip_only_when_kb_not_applicable(self) -> None:
        ctx = {
            "slots": [_slot("sales", ["db"])],
            "unresolved_required_slots": [],
        }
        self.assertFalse(_should_run_kb(ctx))
        self.assertIn("不适用", ctx["_cond_reasons"]["n4_kb"])

    def test_runs_when_slot_unresolved(self) -> None:
        ctx = {
            "slots": [_slot("market", ["kb", "web"])],
            "unresolved_required_slots": ["market"],
        }
        self.assertTrue(_should_run_kb(ctx))


class TestN4Kb(unittest.TestCase):
    """n4_kb 前置检索：对全部允许 kb 的槽位调用，不做「已覆盖即跳过」。"""

    def test_queries_all_kb_slots(self) -> None:
        called: list[str] = []

        async def fake_kb_slot(collector, ctx, slot):  # noqa: ANN001
            called.append(slot["id"])

        original = rp._kb_slot
        rp._kb_slot = fake_kb_slot
        try:
            collector = Collector()
            ctx = {
                "collector": collector,
                "slots": [_slot("sales", ["db", "kb", "web"])],
                "unresolved_required_slots": [],
                "tried_layers": {},
            }
            status, summary = asyncio.run(_n4_kb(ctx))
            self.assertEqual(status, "completed")
            self.assertEqual(called, ["sales"])
            self.assertIn("sales", ctx["tried_layers"])
            self.assertIn("kb", ctx["tried_layers"]["sales"])
        finally:
            rp._kb_slot = original


class TestN5WebThickness(unittest.TestCase):
    """厚度门触发但无未解析槽位时，n5_web 必须真实调用公网复核。"""

    def test_thickness_gate_triggers_web_calls(self) -> None:
        called: list[str] = []
        fetched: list[bool] = []

        async def fake_web_slot(collector, ctx, slot):  # noqa: ANN001
            called.append(slot["id"])

        async def fake_web_fetch(collector, ctx):  # noqa: ANN001
            fetched.append(True)

        collector = Collector()
        # 内部证据 2 条（db+kb）< WEB_MIN_INTERNAL_HITS(3)
        collector.evidence = [
            {"layer": "db", "accepted": True, "title": "t1", "slot_ids": ["sales"]},
            {"layer": "kb", "accepted": True, "title": "t2", "slot_ids": ["sales"]},
        ]
        original_slot = rp._web_slot
        original_fetch = rp._web_fetch
        rp._web_slot = fake_web_slot
        rp._web_fetch = fake_web_fetch
        try:
            ctx = {
                "collector": collector,
                "slots": [_slot("sales", ["db", "kb", "web"])],
                "unresolved_required_slots": [],
                "tried_layers": {"sales": ["kb"]},
            }
            self.assertTrue(_should_run_web(ctx))
            status, summary = asyncio.run(_n5_web(ctx))
            self.assertEqual(status, "completed")
            self.assertEqual(called, ["sales"], "厚度门触发必须真实调用公网槽位")
            self.assertTrue(fetched)
            self.assertIn("公网复核槽位", ctx["_cond_reasons"]["n5_web"])
            self.assertIn("web", ctx["tried_layers"]["sales"])
        finally:
            rp._web_slot = original_slot
            rp._web_fetch = original_fetch

    def test_thickness_gate_not_triggered_when_internal_sufficient(self) -> None:
        called: list[str] = []

        async def fake_web_slot(collector, ctx, slot):  # noqa: ANN001
            called.append(slot["id"])

        collector = Collector()
        collector.evidence = [
            {"layer": "db", "accepted": True, "title": "t1", "slot_ids": ["sales"]},
            {"layer": "kb", "accepted": True, "title": "t2", "slot_ids": ["sales"]},
            {"layer": "kb", "accepted": True, "title": "t3", "slot_ids": ["sales"]},
        ]
        original = rp._web_slot
        rp._web_slot = fake_web_slot
        try:
            ctx = {
                "collector": collector,
                "slots": [_slot("sales", ["db", "kb", "web"])],
                "unresolved_required_slots": [],
                "tried_layers": {},
            }
            self.assertFalse(_should_run_web(ctx))
            asyncio.run(_n5_web(ctx))
            self.assertEqual(called, [], "内部层充足时不应公网空转")
        finally:
            rp._web_slot = original


if __name__ == "__main__":
    unittest.main()
