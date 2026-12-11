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
        with mock.patch("utils.research_pipeline.invoke", side_effect=_stub_invoke):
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


class TestModelIssueTree(unittest.TestCase):
    """A2：模型生成子问题 + 确定性校验；缺字段回落规则模板并标 degraded。"""

    ENUM_QUESTION = "20-25万方盒子在售车系与份额"
    CAUSAL_QUESTION = "以旧换新政策对15万以下纯电的销量影响"
    NEW_QUESTION = "某城市充电桩密度对增程车选择的影响"

    def _plan(self, issues, queries=None):
        return {
            "intent": "report", "depth": "L2",
            "queries": queries or ["测试检索词"],
            "sub_questions": ["测试子问题"], "counter_queries": [],
            "issues": issues,
        }

    def _tree(self, question, plan=None):
        understood = sem.understand(question, plan)
        self.assertTrue(understood["plan_issues"], "模型 issues 必须透传到语义层")
        resolved = sem.resolve(question, understood)
        return arg.build_issue_tree_with_meta(question, understood, resolved)

    def test_enum_and_causal_model_trees_are_different(self):
        enum_issues = [
            {"question": "20-25万方盒子在售车型全集是什么", "dimension": "全集",
             "slot": "universe", "falsifiable_as": "该价格带在售车型数为 0",
             "observable": "在售车型数", "refuted_if": "可逐个列名 ≥1 款在售车型"},
            {"question": "各在售车型份额是多少", "dimension": "份额", "slot": "market",
             "falsifiable_as": "所有车型份额均为 0", "observable": "份额%",
             "refuted_if": "存在 ≥1 条带月份与份额的回执"},
        ]
        causal_issues = [
            {"question": "以旧换新补贴通过哪些路径影响15万以下纯电销量", "dimension": "机制",
             "slot": "policy", "falsifiable_as": "补贴与销量之间无可识别路径",
             "observable": "补贴金额与销量弹性", "refuted_if": "存在政策生效前后的销量断点"},
            {"question": "哪些共同因素同时影响补贴强度与纯电销量", "dimension": "混淆因素",
             "slot": "sales", "falsifiable_as": "控制混淆因素后影响消失",
             "observable": "控制变量后的系数", "refuted_if": "控制后系数仍显著为正"},
        ]
        enum_tree, enum_meta = self._tree(self.ENUM_QUESTION, self._plan(enum_issues))
        causal_tree, causal_meta = self._tree(self.CAUSAL_QUESTION, self._plan(causal_issues))
        self.assertEqual(enum_meta["tree_source"], "model")
        self.assertEqual(causal_meta["tree_source"], "model")
        enum_questions = [issue["question"] for issue in enum_tree]
        causal_questions = [issue["question"] for issue in causal_tree]
        self.assertNotEqual(enum_questions, causal_questions, "两题子问题不得是同一套模板")
        self.assertTrue(any(issue["slot"] == "universe" for issue in enum_tree))
        self.assertTrue(any("机制" in issue["dimension"] for issue in causal_tree))
        self.assertTrue(any("混淆" in issue["dimension"] for issue in causal_tree))

    def test_missing_field_falls_back_to_rules_degraded(self):
        bad_issues = [{
            "question": "该车销量是否存在", "dimension": "销量", "slot": "sales",
            "falsifiable_as": "",  # 缺可证伪否命题 → 整体回落
            "observable": "近12月销量", "refuted_if": "存在销量回执",
        }]
        tree, meta = self._tree(self.CAUSAL_QUESTION, self._plan(bad_issues))
        self.assertEqual(meta["tree_source"], "rules")
        self.assertTrue(meta["degraded"])
        self.assertTrue(meta["invalid_issues"])
        self.assertIn("falsifiable_as", meta["invalid_issues"][0]["reasons"])
        self.assertTrue(all(issue["id"].startswith("I.") for issue in tree))

    def test_new_question_type_not_mismapped(self):
        """规则模板对新题型只命中 tech；模型树必须给出机制/混淆/口径。"""
        rule_understood = sem.understand(self.NEW_QUESTION)
        rule_resolved = sem.resolve(self.NEW_QUESTION, rule_understood)
        rule_tree = arg.build_issue_tree(self.NEW_QUESTION, rule_understood, rule_resolved)
        self.assertEqual([issue["slot"] for issue in rule_tree], ["tech"],
                         "规则模板对新题型只会套 tech，这是待修复的错配证据")
        model_issues = [
            {"question": "充电桩密度通过何种路径影响增程车选择", "dimension": "机制",
             "slot": "tech", "falsifiable_as": "桩密度与增程选择之间无可识别路径",
             "observable": "桩密度与增程份额的相关系数", "refuted_if": "控制混杂后相关消失"},
            {"question": "人口、限牌等混杂因素是否同时影响桩密度与增程选择", "dimension": "混淆因素",
             "slot": "market", "falsifiable_as": "控制混杂后影响消失",
             "observable": "控制后的偏效应", "refuted_if": "控制后偏效应仍显著"},
            {"question": "桩密度与增程份额的统计口径与时间窗是否一致", "dimension": "口径",
             "slot": "sales", "falsifiable_as": "口径不一致导致不可比",
             "observable": "口径声明与时间窗", "refuted_if": "存在同口径同时间窗回执"},
        ]
        tree, meta = self._tree(self.NEW_QUESTION, self._plan(model_issues))
        self.assertEqual(meta["tree_source"], "model")
        dimensions = {issue["dimension"] for issue in tree}
        self.assertTrue({"机制", "混淆因素", "口径"} <= dimensions,
                        "因果新题型必须包含机制、混淆因素与口径子问题")
        self.assertFalse(any(issue["id"] == "I.tech" for issue in tree),
                         "不得回落到规则模板的单条 tech 子问题")


class TestAchFalsification(unittest.TestCase):
    """B：注入反证必须出现「削弱/否证」显式结论，不得沉默。"""

    def _issues(self):
        understood, resolved, issues, _ = _issues_and_reqs()
        return issues

    def _hit(self, source_type, as_of="2026-10-01"):
        return {"layer": "db", "source_type": source_type, "tier": "DB",
                "title": f"{source_type} 证据", "snippet": "销量 1.2 万辆",
                "locator": f"db://{source_type}", "as_of": as_of,
                "accepted": True, "slot_ids": ["sales"], "receipt": f"R-{source_type}"}

    def test_injected_counter_evidence_flags_weakened_or_refuted(self):
        hypotheses = arg.build_hypotheses(self._issues())
        ach = arg.evaluate_ach(
            hypotheses,
            [self._hit("sales_a"), self._hit("sales_b")],
            injected=[{"title": "公开报道：方盒子市场已饱和，份额下滑",
                       "locator": "https://news.example.com/1"}],
        )
        states = {row["hid"]: row["state"] for row in ach["matrix"]}
        sales_hid = next(hyp["hid"] for hyp in hypotheses if hyp["slot"] == "sales")
        self.assertIn(states[sales_hid], {"weakened", "refuted"})
        section = arg.render_falsification_section(ach)
        self.assertIn("## 否证结论", section)
        self.assertTrue("该判断被削弱" in section or "否证" in section,
                        "注入反证后必须出现显式否证/削弱结论")

    def test_no_counter_evidence_with_two_sources_supported(self):
        hypotheses = arg.build_hypotheses(self._issues())
        ach = arg.evaluate_ach(hypotheses, [self._hit("sales_a"), self._hit("sales_b")])
        sales = next(row for row in ach["matrix"] if row["slot"] == "sales")
        self.assertEqual(sales["state"], "supported")
        self.assertEqual(ach["judgement"], "未发现反证，判断暂立")

    def test_empty_hypotheses_renders_nothing(self):
        ach = arg.evaluate_ach([], [])
        self.assertEqual(arg.render_falsification_section(ach), "",
                         "没有假设时不得虚构否证结论")

    def test_pipeline_runs_ach_and_injects_counter_evidence(self):
        with mock.patch("utils.research_pipeline.invoke", side_effect=_stub_invoke):
            result = asyncio.run(rp.run_research(
                "零跑B10 最新月上险销量是多少", use_model=False,
                counter_queries=["零跑B10 销量 下滑 风险"]))
        self.assertIn("ach", result)
        self.assertGreaterEqual(result["ach"]["counter_evidence"], 1)
        section = result["falsification_section"]
        self.assertIn("## 否证结论", section)
        self.assertTrue("该判断被削弱" in section or "否证" in section)
        nodes = [row["node_id"] for row in result["dag"]["trace"]]
        self.assertIn("n6b_ach", nodes)


class TestJudgments(unittest.TestCase):
    """C：判断形成节点——结构化字段、置信度依据、修正痕迹与反事实校验。"""

    def _hit(self, source_type):
        return {"layer": "db", "source_type": source_type, "tier": "DB",
                "title": f"{source_type} 证据", "snippet": "销量 1.2 万辆",
                "locator": f"db://{source_type}", "as_of": "2026-10-01",
                "accepted": True, "slot_ids": ["sales"], "receipt": f"R-{source_type}"}

    def test_injected_denial_lowers_confidence_and_shows_revision(self):
        _, _, issues, reqs = _issues_and_reqs()
        hypotheses = arg.build_hypotheses(issues)
        evidence = [self._hit("sales_a"), self._hit("sales_b")]
        base_ach = arg.evaluate_ach(hypotheses, evidence)
        injected_ach = arg.evaluate_ach(
            hypotheses, evidence,
            injected=[{"title": "公开报道：方盒子市场已饱和，份额下滑",
                       "locator": "https://news.example.com/1"}])
        base = arg.build_judgments(issues, base_ach, evidence, reqs, {})
        injected = arg.build_judgments(issues, injected_ach, evidence, reqs, {})
        sales_id = next(issue["id"] for issue in issues if issue["slot"] == "sales")
        before = next(item for item in base if item["issue_id"] == sales_id)
        after = next(item for item in injected if item["issue_id"] == sales_id)
        self.assertEqual(before["confidence"], "高")
        self.assertLess(after["confidence_score"], before["confidence_score"])
        self.assertNotEqual(after["confidence"], "高")
        self.assertIsNotNone(after["revision"])
        section = arg.render_judgment_section(injected, arg.validate_judgments(injected))
        self.assertIn("原判断", section)
        self.assertIn("→ 修正为", section)

    def test_no_evidence_judgment_flagged_and_degraded(self):
        _, _, issues, reqs = _issues_and_reqs()
        ach = arg.evaluate_ach(arg.build_hypotheses(issues), [])
        judgments = arg.build_judgments(issues, ach, [], reqs, {})
        no_evidence = [item for item in judgments if item["no_evidence"]]
        self.assertTrue(no_evidence)
        for item in no_evidence:
            self.assertEqual(item["confidence"], "低")
            self.assertEqual(item["status"], "无证据判断")
        validation = arg.validate_judgments(judgments)
        self.assertTrue(validation["passed"], "无证据不是字段校验失败，而是降级项")
        self.assertEqual({item["judgment_id"] for item in validation["degraded"]},
                         {item["judgment_id"] for item in no_evidence})

    def test_empty_counterfactual_fails_validation(self):
        _, _, issues, reqs = _issues_and_reqs()
        judgments = arg.build_judgments(
            issues, arg.evaluate_ach(arg.build_hypotheses(issues), []), [], reqs, {})
        broken = dict(judgments[0])
        broken["counterfactual"] = ""
        validation = arg.validate_judgments([broken])
        self.assertFalse(validation["passed"])
        self.assertIn("counterfactual",
                      {failure["field"] for failure in validation["failures"]})

    def test_refuted_or_weakened_cannot_be_high_confidence(self):
        _, _, issues, reqs = _issues_and_reqs()
        hypotheses = arg.build_hypotheses(issues)
        ach = arg.evaluate_ach(
            hypotheses, [],
            injected=[{"title": "反证：需求下滑", "locator": "https://news.example.com/2"}])
        judgments = arg.build_judgments(issues, ach, [], reqs, {})
        weakened = next(item for item in judgments
                        if item["ach_state"] in {"weakened", "refuted"})
        tampered = dict(weakened)
        tampered["confidence"] = "高"
        validation = arg.validate_judgments([tampered])
        self.assertFalse(validation["passed"])
        self.assertTrue(any("不得给高置信" in failure["reason"]
                            for failure in validation["failures"]))

    def test_pipeline_runs_judgments_after_ach(self):
        with mock.patch("utils.research_pipeline.invoke", side_effect=_stub_invoke):
            result = asyncio.run(rp.run_research(
                "零跑B10 最新月上险销量是多少", use_model=False,
                counter_queries=["零跑B10 销量 下滑 风险"]))
        self.assertTrue(result["judgments"])
        self.assertIn("## 核心判断", result["judgment_section"])
        nodes = [row["node_id"] for row in result["dag"]["trace"]]
        self.assertLess(nodes.index("n6b_ach"), nodes.index("n7b_judgments"))
        self.assertLess(nodes.index("n7b_judgments"), nodes.index("n7_notes"))
        for item in result["judgments"]:
            if item["ach_state"] in {"weakened", "refuted"}:
                self.assertNotEqual(item["confidence"], "高")


def _empty_invoke(capability, tool=None, **payload):
    return {"success": True, "items": [], "raw": "", "status": "empty"}


def _gf_only_invoke(capability, tool=None, **payload):
    if (capability, tool) == ("web_search", "unified_search"):
        query = str(payload.get("query") or "")
        if "GF-ONLY" in query:
            return {"success": True, "raw": (
                "1. 方盒子SUV GF-ONLY 销量证据\nURL: https://gf.example.com/1\n"
                "摘要: 方盒子SUV 20-25万 销量 3000 辆\n发布时间: 2026-10-01\n")}
        return {"success": True, "raw": ""}
    return {"success": True, "items": [], "raw": "", "status": "empty"}


class TestBindingOrder(unittest.TestCase):
    """顺序与回执绑定：gf 补证必须先于 ACH/判断，绑不到才补查、仍失败才降级。"""

    def _ctx(self, issues, reqs, understood, resolved):
        return {
            "question": QUESTION, "understood": understood, "resolved": resolved,
            "slots": resolved["slots"], "collector": rp.Collector(),
            "entities": resolved.get("entities") or [],
            "retrieval_queries": [], "_argument_enabled": True,
            "issues": issues, "evidence_requirements": reqs,
        }

    def test_bind_and_gap_nodes_precede_ach(self):
        dag = rp.build_dag()

        async def dummy(_ctx):
            return "completed", ""

        dag.insert_before("n6c_bind", "gf_test", "补证", dummy, deps=["n6_gap"])
        self.assertIn("gf_test", dag._nodes["n6c_bind"]["deps"])
        self.assertEqual(dag._nodes["n6b_ach"]["deps"], ["n6c_bind"])
        self.assertEqual(dag._nodes["n7b_judgments"]["deps"], ["n6b_ach"])

    def test_gapfill_evidence_reaches_judgment(self):
        understood, resolved, issues, reqs = _issues_and_reqs()
        ctx = self._ctx(issues, reqs, understood, resolved)
        ctx["ach"] = arg.evaluate_ach(arg.build_hypotheses(issues), [])
        asyncio.run(rp._n7b_judgments(ctx))
        before = next(item for item in ctx["judgments"] if item["slot"] == "market")
        self.assertTrue(before["no_evidence"])
        gap = {"gap_id": "g1", "slot": "market", "name": "市场格局",
               "candidate_layers": ["web"],
               "requery": ["GF-ONLY 方盒子SUV 市场 销量"]}
        with mock.patch("utils.research_pipeline.invoke", side_effect=_gf_only_invoke):
            asyncio.run(rp._run_gapfill(ctx, gap))
            ctx["ach"] = arg.evaluate_ach(
                arg.build_hypotheses(issues), ctx["collector"].evidence)
            asyncio.run(rp._n7b_judgments(ctx))
        after = next(item for item in ctx["judgments"] if item["slot"] == "market")
        self.assertFalse(after["no_evidence"])
        self.assertTrue(after["bound_receipts"])
        self.assertGreater(after["confidence_score"], before["confidence_score"])

    def test_binding_attempts_recorded_and_degrade_note(self):
        understood, resolved, issues, reqs = _issues_and_reqs()
        ctx = self._ctx(issues, reqs, understood, resolved)
        with mock.patch("utils.research_pipeline.invoke", side_effect=_empty_invoke):
            asyncio.run(rp._n6c_bind(ctx))
        self.assertTrue(ctx["bind_log"])
        entry = ctx["bind_log"][0]
        self.assertGreater(entry["attempts"], 0)
        self.assertFalse(entry["bound"])
        ctx["ach"] = arg.evaluate_ach(
            arg.build_hypotheses(issues), ctx["collector"].evidence)
        asyncio.run(rp._n7b_judgments(ctx))
        judgment = next(item for item in ctx["judgments"]
                        if item["issue_id"] == entry["issue_id"])
        self.assertTrue(judgment["no_evidence"])
        self.assertEqual(judgment["confidence"], "低")
        self.assertIn("已补查", judgment["bind_note"])
        self.assertIn("已补查", ctx["judgment_section"])


if __name__ == "__main__":
    unittest.main()
