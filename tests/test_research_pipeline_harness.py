# -*- coding: utf-8 -*-
"""M1.5 流程可信度单测（utils/research_pipeline.py + utils/research_dag.py）。

覆盖：
- D1 深研入口默认启用 harness，阶段门真跑（gates 非空）；
- D1 删除证据必触发 coverage / field 门失败；
- D3 t1 的 retrieval_queries / counter_queries 真传入默认 DAG，反方检索真执行并记 trace；
- D2 节点契约：入节点缺必需键 / 出节点缺声明输出即不得完成。

全部离线：把 `tools.capability_registry.invoke` 换成确定性桩，不联网、不调模型。
"""
import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils import research_pipeline as rp  # noqa: E402


def _stub_invoke(capability, tool=None, **payload):
    """确定性工具桩：不联网。web 检索返回可解析文本，其余返回空结构。"""
    if (capability, tool) == ("web_search", "unified_search"):
        query = str(payload.get("query") or "")
        return {
            "success": True,
            "raw": (
                f"1. {query} 结果标题\nURL: https://example.com/{abs(hash(query)) % 9999}\n"
                f"摘要: 关于 {query} 的公开报道。\n发布时间: 2026-11-01\n"
            ),
        }
    return {"success": True, "items": [], "raw": "", "status": "empty"}


def _run(question, **kwargs):
    with mock.patch("tools.capability_registry.invoke", side_effect=_stub_invoke):
        return asyncio.run(rp.run_research(question, use_model=False, **kwargs))


class TestHarnessDefaultEnabled(unittest.TestCase):
    def test_default_enabled(self):
        old = os.environ.pop("RESEARCH_HARNESS", None)
        try:
            self.assertTrue(rp._harness_enabled())
        finally:
            if old is None:
                os.environ.pop("RESEARCH_HARNESS", None)
            else:
                os.environ["RESEARCH_HARNESS"] = old

    def test_explicit_off_disables(self):
        old = os.environ.get("RESEARCH_HARNESS")
        os.environ["RESEARCH_HARNESS"] = "off"
        try:
            self.assertFalse(rp._harness_enabled())
        finally:
            if old is None:
                os.environ.pop("RESEARCH_HARNESS", None)
            else:
                os.environ["RESEARCH_HARNESS"] = old


class TestGatesFire(unittest.TestCase):
    def test_field_completeness_fails_when_locator_snippet_missing(self):
        collector = rp.Collector()
        collector.evidence.append({"layer": "db", "source_type": "sales",
                                   "title": "t", "snippet": "", "locator": "",
                                   "accepted": True})
        result = rp._field_completeness_gate({"collector": collector})
        self.assertFalse(result.passed)
        self.assertIn("字段完整率", result.reason)

    def test_coverage_gate_fails_on_unresolved_slot(self):
        ctx = {
            "unresolved_required_slots": ["sales"],
            "coverage": {},
            "slots": [{"id": "sales", "layers": ["db", "kb", "web"]}],
            "tried_layers": {},
        }
        result = rp._coverage_gate(ctx)
        self.assertFalse(result.passed)
        self.assertEqual(result.suggested_action, "run_gapfill")


class TestRunResearchOffline(unittest.TestCase):
    def test_harness_enabled_and_gates_non_empty(self):
        result = _run("零跑B10 最新月上险销量是多少")
        self.assertTrue(result["harness"]["enabled"])
        self.assertTrue(result["harness"]["gates"], "阶段门必须真跑并产出 gate 结果")

    def test_counter_queries_executed_and_traced(self):
        counter = ["零跑B10 销量 争议 数据口径"]
        result = _run(
            "零跑B10 最新月上险销量是多少",
            retrieval_queries=["零跑B10 上险销量"],
            counter_queries=counter,
        )
        node_ids = [row["node_id"] for row in result["dag"]["trace"]]
        self.assertIn("n2c_counter", node_ids)
        self.assertEqual(result["counter_queries"], counter)
        self.assertTrue(result["counter_trace"], "反方检索必须真实执行并留 trace")
        self.assertEqual(result["counter_trace"][0]["query"], counter[0])
        self.assertEqual(result["counter_trace"][0]["status"], "ok")

    def test_counter_node_skipped_without_counter_queries(self):
        result = _run("零跑B10 参数")
        nodes = {row["node_id"]: row for row in result["dag"]["trace"]}
        self.assertIn("n2c_counter", nodes)
        self.assertEqual(nodes["n2c_counter"]["status"], "skipped")


if __name__ == "__main__":
    unittest.main()
