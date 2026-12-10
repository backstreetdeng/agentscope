"""计划审核与冻结（P0-3）：正常通过、四类拒绝与绕过拦截。"""
from __future__ import annotations

import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from utils.benchmark_plan_gate import (
    BOARD_KEYS,
    PLAN_FILENAME,
    PlanGateError,
    audit_plan,
    build_plan_document,
    build_plan_document_from_dag,
    freeze_plan,
    load_plan,
    plan_fingerprint,
    revise_plan,
    verify_frozen_plan,
)

PROJECT = Path(__file__).resolve().parents[1]
REPLAY_DAG = (
    PROJECT / "runtime" / "skill-runs"
    / "skill-20261207-082924-22e90ce0" / "outputs" / "benchmark-dag.json"
)
DIMENSIONS = (
    "价格与权益", "动力与续航", "配置差异", "月销量", "口碑",
    "底盘", "尺寸", "质保", "政策事件",
)


def _plan() -> dict:
    applicability = {key: "required" for key in BOARD_KEYS}
    basis = {
        key: {"status": "required", "matched": ["题面"], "reason": "题面明确命中该板块范围词"}
        for key in BOARD_KEYS
    }
    boards = {
        key: {
            "board_key": key,
            "research_questions": [{
                "id": f"target-{key}-ray7",
                "object": "Ray7",
                "question": f"Ray7 的 {key} 业务问题是什么？",
                "metrics": ["指标"],
                "preferred_source": "miit",
            }],
        }
        for key in BOARD_KEYS
    }
    questions = [
        {"dimension": name, "topic": name, "entities": ["Ray7"]}
        for name in DIMENSIONS
    ]
    return build_plan_document(
        run_id="skill-test-plan",
        question="埃安Ray7 与 日产N7 竞品对标",
        target={"name": "Ray7", "locked": True, "series": "Ray7", "unique": True, "reason": ""},
        competitors=["日产N7"],
        board_applicability=applicability,
        board_applicability_basis=basis,
        boards=boards,
        questions=questions,
    )


def _codes(result) -> list[str]:
    return [item.get("code") for item in result["failures"] or []]


class OptionalBoardPlanTests(unittest.TestCase):
    def test_optional_board_must_have_plan(self) -> None:
        """optional 板块仍要进计划文档；缺计划会被门禁挡下（运行时已按此生成）。"""
        plan = _plan()
        plan["board_applicability"]["chassis"] = "optional"
        plan["board_applicability_basis"]["chassis"] = {
            "status": "optional", "matched": ["底盘"], "reason": "题面标为可选/顺带",
        }
        self.assertTrue(audit_plan(plan)["passed"])
        without = deepcopy(plan)
        without["boards"].pop("chassis")
        self.assertIn("board_plan_missing", _codes(audit_plan(without)))

    def test_plan_board_keys_include_optional_exclude_not_applicable(self) -> None:
        from utils.benchmark_board_plan import plan_board_keys

        keys = plan_board_keys({
            "price": "required", "size": "optional", "chassis": "not_applicable",
            "powertrain": "required", "adas": "required", "cockpit": "optional",
        })
        self.assertEqual(keys, ["price", "size", "powertrain", "adas", "cockpit"])


class PlanAuditTests(unittest.TestCase):
    def test_normal_plan_passes_and_freezes_with_consistent_hash(self) -> None:
        plan = _plan()
        result = audit_plan(plan)
        self.assertTrue(result["passed"], result["failures"])
        self.assertEqual(result["failures"], [])

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / PLAN_FILENAME
            frozen = freeze_plan(plan, path)
            self.assertEqual(frozen["status"], "frozen")
            self.assertTrue(frozen["plan_hash"].startswith("sha256:"))
            self.assertEqual(
                [row["to"] for row in frozen["history"]],
                ["planned", "plan_validated", "frozen"],
            )
            loaded = load_plan(path)
            actual = verify_frozen_plan(
                loaded,
                target="Ray7",
                boards=frozen["boards"],
                applicability=frozen["board_applicability"],
                questions=frozen["questions"],
            )
            self.assertEqual(actual, frozen["plan_hash"])

    def test_missing_target_rejected(self) -> None:
        plan = _plan()
        plan["target"] = {
            "name": "不存在车型", "locked": False, "series": "",
            "unique": False, "reason": "车系未在库内命中",
        }
        result = audit_plan(plan)
        self.assertFalse(result["passed"])
        self.assertIn("target_unresolved", _codes(result))
        with TemporaryDirectory() as tmp:
            with self.assertRaises(PlanGateError) as ctx:
                freeze_plan(plan, Path(tmp) / PLAN_FILENAME)
            self.assertIn("target_unresolved", _codes(ctx.exception.result))

    def test_board_without_questions_rejected(self) -> None:
        plan = _plan()
        plan["boards"]["price"]["research_questions"] = []
        result = audit_plan(plan)
        self.assertFalse(result["passed"])
        failures = [item for item in result["failures"]
                    if item["code"] == "board_without_questions"]
        self.assertTrue(failures)
        self.assertEqual(failures[0]["board"], "price")

    def test_hard_board_missing_without_not_applicable_rejected(self) -> None:
        plan = _plan()
        del plan["board_applicability"]["price"]
        del plan["boards"]["price"]
        plan["board_applicability_basis"].pop("price", None)
        result = audit_plan(plan)
        self.assertFalse(result["passed"])
        failures = [item for item in result["failures"]
                    if item["code"] == "hard_category_missing"]
        self.assertTrue(failures)
        self.assertIn("价格与权益", failures[0]["message"])

    def test_not_applicable_without_reason_rejected(self) -> None:
        plan = _plan()
        plan["board_applicability"]["chassis"] = "not_applicable"
        plan["board_applicability_basis"]["chassis"] = {
            "status": "not_applicable", "matched": [], "reason": "",
        }
        plan["boards"].pop("chassis", None)
        result = audit_plan(plan)
        self.assertFalse(result["passed"])
        failures = [item for item in result["failures"]
                    if item["code"] == "not_applicable_without_reason"]
        self.assertTrue(failures)
        self.assertEqual(failures[0]["board"], "chassis")

    def test_direct_freeze_without_audit_rejected(self) -> None:
        plan = _plan()
        plan["status"] = "frozen"
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / PLAN_FILENAME
            with self.assertRaises(PlanGateError):
                verify_frozen_plan(
                    plan, target="Ray7", boards=plan["boards"],
                    applicability=plan["board_applicability"],
                    questions=plan["questions"],
                )
            with self.assertRaises(PlanGateError):
                freeze_plan(plan, path)
            plan["status"] = "plan_validated"
            plan["audit"] = {}
            with self.assertRaises(PlanGateError):
                freeze_plan(plan, path)

    def test_frozen_plan_modified_without_reaudit_rejected(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / PLAN_FILENAME
            frozen = freeze_plan(_plan(), path)
            tampered = deepcopy(frozen)
            tampered["boards"]["price"]["research_questions"][0]["question"] = "被改过的问题"
            with self.assertRaises(PlanGateError) as ctx:
                verify_frozen_plan(
                    tampered, target="Ray7", boards=tampered["boards"],
                    applicability=tampered["board_applicability"],
                    questions=tampered["questions"],
                )
            self.assertIn("哈希不一致", str(ctx.exception))
            with self.assertRaises(PlanGateError):
                freeze_plan(tampered, path)

    def test_revise_requires_reason_and_reaudits(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / PLAN_FILENAME
            frozen = freeze_plan(_plan(), path)
            with self.assertRaises(PlanGateError):
                revise_plan(frozen, path, reason="  ")
            revised_boards = deepcopy(frozen["boards"])
            revised_boards["price"]["research_questions"][0]["question"] = "修订后的价格问题？"
            revised = revise_plan(
                frozen, path, reason="补充价格权益问题",
                updates={"boards": revised_boards},
            )
            self.assertEqual(revised["status"], "frozen")
            self.assertEqual(revised["revision"], 2)
            self.assertNotEqual(revised["plan_hash"], frozen["plan_hash"])
            self.assertEqual(revised["history"][-3]["to"], "planned")
            self.assertIn("补充价格权益问题", revised["history"][-3]["why"])


class PlanReplayTests(unittest.TestCase):
    def test_replay_12_07_artifact_freezes_with_same_hash(self) -> None:
        if not REPLAY_DAG.is_file():
            self.skipTest("12-07 运行产物不存在，跳过回放")
        dag_state = json.loads(REPLAY_DAG.read_text(encoding="utf-8"))
        plan = build_plan_document_from_dag(dag_state)
        result = audit_plan(plan)
        self.assertTrue(result["passed"], result["failures"])
        # 12-07 的真实适配：chassis 显式 not_applicable 且有理由。
        self.assertEqual(plan["board_applicability"].get("chassis"), "not_applicable")
        with TemporaryDirectory() as tmp:
            frozen = freeze_plan(plan, Path(tmp) / PLAN_FILENAME)
            self.assertEqual(frozen["plan_hash"], plan_fingerprint(
                target="Ray7", boards=frozen["boards"],
                applicability=frozen["board_applicability"],
                questions=frozen["questions"],
            ))
            verify_frozen_plan(
                load_plan(Path(tmp) / PLAN_FILENAME),
                target="Ray7", boards=frozen["boards"],
                applicability=frozen["board_applicability"],
                questions=frozen["questions"],
            )


if __name__ == "__main__":
    unittest.main()
