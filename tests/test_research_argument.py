# -*- coding: utf-8 -*-
"""M3.5-A 论证层单测：可证伪子问题 → 证据要求 → 按证据要求取证。

覆盖（缺一不可）：
- A3.5-3a 证据要求缺失 → 该子问题标 gap；
- A3.5-3b 证据不满足要求 → 触发反向补查（换源不换题）；
- A3.5-3c 检索词由证据要求派生、带 er_id/issue_id，且不等于槽位模板；
- 全集类证据要求：成员数 >= min_size 才算满足，否则给清单类补查；
- 管线接线：默认路径产出 issues / evidence_requirements / er_status / retrieval_trace。
"""
import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils import research_argument as arg  # noqa: E402
from utils import research_pipeline as rp  # noqa: E402
from utils import research_semantic as sem  # noqa: E402

QUESTION = "20-25万方盒子SUV市场还有哪些空位"


def _issues_and_reqs(question: str = QUESTION):
    understood = sem.understand(question)
    resolved = sem.resolve(question, understood)
    issues = arg.build_issue_tree(question, understood, resolved)
    reqs = arg.build_evidence_requirements(
        issues, understood.get("constraints") or {}, resolved.get("time_window") or {})
    return understood, resolved, issues, reqs


class TestIssueTree(unittest.TestCase):
    def test_leaf_is_falsifiable(self):
        _, _, issues, _ = _issues_and_reqs()
        self.assertTrue(issues)
        for issue in issues:
            self.assertTrue(issue["falsifiable_as"], issue["id"])
            self.assertTrue(issue["refuted_if"], issue["id"])
            self.assertTrue(issue["observable"], issue["id"])

    def test_market_question_has_universe_issue(self):
        _, _, issues, _ = _issues_and_reqs()
        universe = [issue for issue in issues if issue["slot"] == "universe"]
        self.assertEqual(len(universe), 1, "价格带×品类题必须有对手全集子问题")
        self.assertIn("在售", universe[0]["falsifiable_as"])


class TestEvidenceRequirements(unittest.TestCase):
    def test_required_fields_present(self):
        _, _, _, reqs = _issues_and_reqs()
        self.assertTrue(reqs)
        for req in reqs:
            for field in arg.REQUIRED_ER_FIELDS:
                self.assertIn(field, req, f"{req.get('er_id')} 缺字段 {field}")
            self.assertTrue(req["metric"]["name"])
            self.assertTrue(req["metric"]["unit"])
            self.assertTrue(req["window"]["start"] and req["window"]["end"])
            self.assertTrue(req["universe"]["enumeration_rule"])
            self.assertTrue(req["source_types"])
            self.assertTrue(req["accept_if"] and req["reject_if"] and req["degrade_to"])

    def test_missing_requirement_marks_issue_gap(self):
        """证据要求缺字段 → 该子问题标 gap，而不是静默当满足。"""
        issues = [{
            "id": "I.x", "slot": "sales", "question": "销量是否存在",
            "falsifiable_as": "库内无该车销量记录", "refuted_if": "存在 >=1 条销量回执",
            "observable": "",  # 缺可观测指标 → 证据要求不完整
        }]
        reqs = arg.build_evidence_requirements(issues, {}, {})
        self.assertEqual(len(reqs), 1)
        self.assertEqual(issues[0]["status"], "gap")
        self.assertIn("metric.name", issues[0]["gap_reason"])


class TestEvaluate(unittest.TestCase):
    def _req(self, **overrides):
        base = {
            "er_id": "ER-01", "issue_id": "I.sales", "issue_slot": "sales",
            "metric": {"name": "近12月销量", "unit": "辆", "definition": "上险零售"},
            "window": {"start": "2026-01-01", "end": "2026-12-31", "as_of_required": True},
            "universe": {"type": "主题实体全集", "enumeration_rule": "题面实体", "min_size": 1},
            "source_types": ["db", "kb", "web"], "source_priority": ["db", "kb", "web"],
            "tier_required": ["DB", "KB", "WEB"], "min_independent_sources": 2,
            "accept_if": ">=2 独立来源", "reject_if": "无回执", "degrade_to": "降级为线索",
        }
        base.update(overrides)
        return base

    def _hit(self, layer, source_type, as_of="2026-10-01"):
        return {"layer": layer, "source_type": source_type, "tier":
                {"db": "DB", "kb": "KB", "web": "WEB"}[layer],
                "title": f"{source_type} 证据", "snippet": "数据", "locator":
                f"https://{source_type}.example.com/a", "as_of": as_of,
                "accepted": True, "slot_ids": ["sales"], "receipt": f"R-{source_type}"}

    def test_satisfied_with_two_independent_sources(self):
        statuses = arg.evaluate_requirements(
            [self._req()], [self._hit("db", "sales"), self._hit("kb", "kb_search")])
        self.assertEqual(statuses[0]["state"], "satisfied")
        self.assertEqual(statuses[0]["independent"], 2)

    def test_insufficient_triggers_reverse_requery(self):
        statuses = arg.evaluate_requirements(
            [self._req()], [self._hit("db", "sales")],
            tried_layers={"sales": ["db"]})
        status = statuses[0]
        self.assertEqual(status["state"], "insufficient")
        self.assertTrue(status["requery"], "不满足要求必须给出反向补查检索词")
        self.assertNotIn("db", " ".join(status["requery"]))
        self.assertTrue(any("kb" in item or "知识库" in item for item in status["requery"]))

    def test_universe_requirement_needs_enumerated_members(self):
        req = self._req(
            er_id="ER-U", issue_id="I.universe", issue_slot="universe",
            universe={"type": "对手全集", "enumeration_rule": "价格带在售全集", "min_size": 3},
            min_independent_sources=1,
        )
        ok = arg.evaluate_requirements([req], [], universe={"count": 4, "members": ["a", "b", "c", "d"]})
        self.assertEqual(ok[0]["state"], "satisfied")
        self.assertEqual(ok[0]["universe_count"], 4)
        short = arg.evaluate_requirements([req], [], universe={"count": 1, "members": ["a"]})
        self.assertEqual(short[0]["state"], "insufficient")
        self.assertTrue(short[0]["requery"], "全集不足必须触发清单类补查")


class TestDerivedQueries(unittest.TestCase):
    def test_queries_from_requirements_not_slot_templates(self):
        understood, resolved, _, reqs = _issues_and_reqs()
        queries = arg.derive_queries(reqs, understood.get("constraints") or {}, resolved.get("entities") or [])
        self.assertTrue(queries)
        templates = {item["query"] for item in understood["slot_queries"]}
        for item in queries:
            self.assertTrue(item["er_id"])
            self.assertTrue(item["issue_id"])
            self.assertNotIn(item["query"], templates, "检索词不得复用槽位模板")
            requirement = next(r for r in reqs if r["er_id"] == item["er_id"])
            self.assertIn(requirement["metric"]["name"], item["query"],
                          "检索词必须能追溯到证据要求指标")


def _stub_invoke(capability, tool=None, **payload):
    if (capability, tool) == ("web_search", "unified_search"):
        query = str(payload.get("query") or "")
        return {"success": True, "raw": (
            f"1. {query} 清单\nURL: https://example.com/{abs(hash(query)) % 9999}\n"
            f"摘要: {query} 在售车型 公开清单。\n发布时间: 2026-11-01\n")}
    return {"success": True, "items": [], "raw": "", "status": "empty"}


class TestPipelineWiring(unittest.TestCase):
    # 管线接线用实体题：避免触发市场类骨架的真实联网/库取证（单测必须离线）。
    def _run(self, question="零跑B10 最新月上险销量是多少", **kwargs):
        with mock.patch("tools.capability_registry.invoke", side_effect=_stub_invoke):
            return asyncio.run(rp.run_research(question, use_model=False, **kwargs))

    def test_argument_layer_in_result(self):
        result = self._run()
        argument = result["argument"]
        self.assertTrue(argument["enabled"])
        self.assertTrue(argument["issues"])
        self.assertTrue(argument["evidence_requirements"])
        self.assertTrue(argument["er_status"])
        self.assertTrue(argument["retrieval_trace"])
        for item in argument["retrieval_trace"]:
            self.assertTrue(item["er_id"])
            self.assertTrue(item["issue_id"])
        nodes = [row["node_id"] for row in result["dag"]["trace"]]
        self.assertIn("n1b_issues", nodes)

    def test_layer_can_be_disabled_for_contrast(self):
        old = os.environ.get("RESEARCH_ARGUMENT_LAYER")
        os.environ["RESEARCH_ARGUMENT_LAYER"] = "off"
        try:
            result = self._run()
            self.assertFalse(result["argument"]["enabled"])
            self.assertEqual(result["argument"]["issues"], [])
        finally:
            if old is None:
                os.environ.pop("RESEARCH_ARGUMENT_LAYER", None)
            else:
                os.environ["RESEARCH_ARGUMENT_LAYER"] = old


if __name__ == "__main__":
    unittest.main()
