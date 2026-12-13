"""取证层修复单测（MKT-002，2026-12-07）。

覆盖：查询改写、索引过滤、相关性门槛、联网收敛、未核实数字、置信度封顶、
能力路由、计划 schema、章节骨架验收。全部离线，不调模型/不联网。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.research_numeric_audit import (  # noqa: E402
    check_unverified_in_conclusions,
    sanitize_unverified_numbers,
)
from utils.research_pipeline import (  # noqa: E402
    Collector,
    _is_index_entry,
    _relevance,
    _should_run_web,
    confidence_cap,
)
from utils.research_report_validation import enforce_confidence_cap  # noqa: E402
from utils.research_router import build_route  # noqa: E402
from utils.research_sections import (  # noqa: E402
    build_plan_spec,
    pick_sections,
    plan_completeness,
    run_skeleton,
    section_applicability,
)
from utils.research_semantic import derive_slot_queries, extract_constraints, infer_slots  # noqa: E402
from utils.research_task_spec import parse_task_spec, plan_from_task_spec  # noqa: E402

QUESTION = "在 20–25 万价格带给方盒子找空位"


def _item(title, receipt, as_of="2026-10", tier="DB", **extra):
    row = {"title": title, "snippet": "方盒子SUV 20-25万", "receipt": receipt,
           "as_of": as_of, "tier": tier}
    row.update(extra)
    return row


def fake_runner(tool: str, query: str) -> dict:
    if "是什么车" in query:
        return {"ambiguous": True, "candidates": [{"id": "8757", "name": "候选池"}]}
    if "series_id" in query:
        return {"items": [_item("坦克300", "P-1", guide_price="21.99万", metric="指导价", value="21.99万")]}
    if tool == "params":
        return {"items": [
            _item("坦克300", "P-2", guide_price="21.99万", metric="指导价", value="21.99万"),
            _item("豹5", "P-3", guide_price="23.98万", metric="指导价", value="19.99万"),
        ]}
    if tool == "sales":
        return {"items": [_item("坦克300 销量", "S-1", sales_12m="9.8万", metric="销量", value="9.8万")]}
    if tool == "kb":
        return {"items": [_item("方盒子SUV梳理", "K-1", tier="KB")]}
    return {"items": [_item("方盒子新车", "W-1", tier="P1")]}


class EvidenceGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.constraints = extract_constraints(QUESTION)
        self.ctx = {"understood": {"constraints": self.constraints},
                    "resolved": {"entities": []},
                    "slots": [{"id": "price", "layers": ["db", "kb", "web"]}],
                    "collector": Collector()}

    def test_query_rewrite_splits_constraints(self) -> None:
        slots = infer_slots(QUESTION, {"models": [], "brands": [], "regions": [], "years": []})
        queries = derive_slot_queries({"models": [], "brands": [], "regions": [], "years": []},
                                      slots, QUESTION, {"label": "2026"}, self.constraints)
        texts = [item["query"] for item in queries]
        self.assertTrue(any("20-25万" in text for text in texts))
        self.assertTrue(any(item.get("channel") in {"kb", "web"} for item in queries))
        self.assertNotEqual(texts, [QUESTION])

    def test_index_entry_filtered(self) -> None:
        self.assertTrue(_is_index_entry("KB INDEX.md"))
        self.assertTrue(_is_index_entry("目录"))
        self.assertFalse(_is_index_entry("20万级方盒子SUV车型梳理"))

    def test_relevance_off_topic(self) -> None:
        ok, _ = _relevance(self.ctx, "阿维塔06T ETC权益方案")
        self.assertFalse(ok)
        ok2, _ = _relevance(self.ctx, "20-25万 方盒子SUV 坦克300")
        self.assertTrue(ok2)

    def test_web_runs_when_evidence_thin(self) -> None:
        self.ctx["collector"].evidence = [{"layer": "kb", "accepted": True, "slot_ids": ["price"]}]
        self.ctx["unresolved_required_slots"] = []
        self.assertTrue(_should_run_web(self.ctx))
        self.ctx["collector"].evidence += [
            {"layer": "db", "accepted": True, "slot_ids": ["price"]} for _ in range(3)]
        self.assertFalse(_should_run_web(self.ctx))

    def test_unverified_numbers_removed_from_conclusions(self) -> None:
        body = "# 结论摘要\n- 仍有 21万 的空位。\n## 数值复核缺口与待核实\n- 21万：待核实\n"
        audit = {"inconsistent": [{"token": "21万"}]}
        cleaned, moved = sanitize_unverified_numbers(body, audit)
        self.assertNotIn("21万 的空位", cleaned)
        self.assertIn("21万：待核实", cleaned)
        self.assertTrue(moved)
        self.assertTrue(check_unverified_in_conclusions(body, audit))

    def test_confidence_cap(self) -> None:
        self.assertEqual(confidence_cap([{"tier": "KB"}]), "low")
        self.assertEqual(confidence_cap([{"tier": "DB"}]), "high")
        self.assertEqual(confidence_cap([{"tier": "P1"}]), "medium")
        capped, downgraded = enforce_confidence_cap("置信度：高", "low")
        self.assertEqual(capped, "置信度：低")
        self.assertEqual(downgraded, 1)

    def test_router_hits_multiple_bases(self) -> None:
        route = build_route([{"id": "price", "layers": ["db", "kb", "web"]}],
                            self.constraints, {"entities": []})
        roles = {candidate["role"] for candidate in route}
        self.assertTrue({"params", "price", "sales"} <= roles)

    def test_plan_schema(self) -> None:
        task_spec = parse_task_spec(QUESTION, self.constraints, {"entities": []})
        plan = plan_from_task_spec(task_spec, self.constraints)
        self.assertGreaterEqual(len(plan["sub_questions"]), 4)
        steps = build_plan_spec(QUESTION, self.constraints)["steps"]
        self.assertGreaterEqual(len(steps), 6)
        self.assertTrue(all(step.get("bases") for step in steps))

    def test_skeleton_passes(self) -> None:
        result = run_skeleton(QUESTION, self.constraints, fake_runner,
                              claims=[{"metric": "指导价", "value": "18.00万"}])
        self.assertTrue(result["validation"]["passed"], result["validation"]["checks"])
        self.assertTrue(result["resolved_entity"]["resolved_id"])
        self.assertTrue(result["conflict_cards"])
        self.assertTrue(result["corrections"])

    def test_narrow_question_keeps_single_section(self) -> None:
        """单指标快问只跑命中的章节，其余 N/A 进台账，不再无条件跑满 6 板块。"""
        question = "元UP 最新月销量 数据"
        sections = pick_sections(question, {"intent": "quick_fact"})
        self.assertEqual([item["id"] for item in sections], ["reputation"])
        result = run_skeleton(question, {"intent": "quick_fact"}, fake_runner)
        na = {sid for sid, row in result["section_applicability"].items()
              if row["status"] == "not_applicable"}
        self.assertEqual(len(na), 5)
        self.assertIn("不适用板块台账标注", [c["name"] for c in result["validation"]["checks"]])
        na_rows = [row for row in result["ledger"] if row["status"] == "not_applicable"]
        self.assertEqual({row["section"] for row in na_rows}, na)

    def test_multi_board_question_skips_unmentioned_board(self) -> None:
        """多板块题仍按竞品侧适用性裁剪：未提及底盘 → chassis 不适用。"""
        question = "方盒子SUV 动力和智驾哪个更强"
        result = section_applicability(question, {})["sections"]
        ids = [sid for sid, row in result.items() if row["status"] != "not_applicable"]
        self.assertIn("powertrain", ids)
        self.assertIn("adas", ids)
        self.assertEqual(result["chassis"]["status"], "not_applicable")

    def test_no_keyword_question_falls_back_to_all_sections(self) -> None:
        """题面完全无章节词时保持六板块全量，不静默清空。"""
        sections = pick_sections("2026 年市场怎么样", {})
        self.assertEqual(len(sections), 6)
        quick = pick_sections("元UP 是什么车", {"intent": "quick_fact"})
        self.assertEqual(len(quick), 6)


def _frozen_plan(question: str, constraints: dict) -> dict:
    """按 app.py 的实际合并方式构造冻结计划（spec 步骤/交付项写回计划）。"""
    spec = build_plan_spec(question, constraints)
    plan = plan_from_task_spec(
        parse_task_spec(question, constraints, {"entities": []}), constraints)
    plan["steps"] = spec["steps"]
    plan["deliverables"] = spec["deliverables"]
    plan["evidence_target"] = spec["evidence_target"]
    plan["min_evidence"] = plan.get("min_evidence") or spec["min_evidence"]
    return plan


class PlanCompletenessTests(unittest.TestCase):
    """计划冻结门禁：板块/关键问题/ER/交付项完整；N/A 板块不算缺失。"""

    def test_complete_plan_passes(self) -> None:
        constraints = extract_constraints(QUESTION)
        plan = _frozen_plan(QUESTION, constraints)
        gate = plan_completeness(QUESTION, constraints, plan)
        self.assertTrue(gate["complete"], gate["missing"])
        self.assertGreaterEqual(len(gate["sections"]["applicable"]), 1)
        self.assertTrue(all(check["ok"] for check in gate["checks"]))

    def test_empty_plan_is_blocked(self) -> None:
        constraints = extract_constraints(QUESTION)
        gate = plan_completeness(QUESTION, constraints, {})
        self.assertFalse(gate["complete"])
        joined = "；".join(gate["missing"])
        self.assertIn("关键问题", joined)
        self.assertIn("证据需求", joined)
        self.assertIn("交付项", joined)

    def test_not_applicable_sections_are_not_missing(self) -> None:
        """窄题 5 个 N/A 板块：适用板块完整时门禁通过，N/A 不列入缺失。"""
        question = "元UP 最新月销量 数据"
        constraints = {"intent": "quick_fact"}
        plan = _frozen_plan(question, constraints)
        gate = plan_completeness(question, constraints, plan)
        self.assertTrue(gate["complete"], gate["missing"])
        self.assertEqual(gate["sections"]["applicable"], ["reputation"])
        self.assertEqual(len(gate["sections"]["not_applicable"]), 5)
        self.assertFalse(any("板块" in item for item in gate["missing"]))

    def test_missing_deliverables_blocks(self) -> None:
        constraints = extract_constraints(QUESTION)
        plan = _frozen_plan(QUESTION, constraints)
        plan.pop("deliverables")
        gate = plan_completeness(QUESTION, constraints, plan)
        self.assertFalse(gate["complete"])
        self.assertTrue(any("交付项" in item for item in gate["missing"]))

    def test_missing_evidence_requirements_blocks(self) -> None:
        constraints = extract_constraints(QUESTION)
        plan = _frozen_plan(QUESTION, constraints)
        plan["steps"] = [dict(step) for step in plan["steps"]]
        plan["steps"][0]["required_fields"] = []
        gate = plan_completeness(QUESTION, constraints, plan)
        self.assertFalse(gate["complete"])
        self.assertTrue(any("证据需求" in item for item in gate["missing"]))

    def test_app_wires_gate_after_plan_spec(self) -> None:
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("plan_completeness(question, constraints, plan)", source)
        self.assertLess(source.index("plan_spec = build_plan_spec(question, constraints)"),
                        source.index("plan_completeness(question, constraints, plan)"))


if __name__ == "__main__":
    unittest.main()
