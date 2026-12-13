# -*- coding: utf-8 -*-
"""M1.5 交付可信度单测：

- D4 复核异常必须显式「未核」披露，不得静默通过；
- D6 交付四档字段化（pass/pass_with_disclosure/gap_deliverable/needs_repair），
  并按契约五场景校验分类与实际一致；
- D5 工作流图与 build_dag() 节点集合一致，改图不改代码/改代码不改图都必须被检出；
- D7 契约夹具 reference_runner 的五个场景结构自检与断言引擎接入 pytest。
"""
import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from utils.deep_research_engine import (  # noqa: E402
    build_verify_error_disclosure,
    classify_delivery,
    delivery_tier,
)

CONTRACT_DIR = PROJECT_ROOT / "tests" / "fixtures" / "deep_research_contract"
GRAPH_PATH = PROJECT_ROOT / "docs" / "research-pipeline-graph.json"


def _load_reference_runner():
    path = CONTRACT_DIR / "reference_runner.py"
    spec = importlib.util.spec_from_file_location("reference_runner", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestVerifyDisclosure(unittest.TestCase):
    def test_disclosure_marks_unverified(self):
        text = build_verify_error_disclosure("APITimeoutError: 300s")
        self.assertIn("未核", text)
        self.assertIn("APITimeoutError", text)
        self.assertIn("数值复核未完成", text)

    def test_app_wires_disclosure(self):
        source = (PROJECT_ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("build_verify_error_disclosure", source)
        # 复核异常分支必须把 unverified 置真，供交付分类读取。
        self.assertIn('verify_info["unverified"] = True', source)


class TestClassifyDelivery(unittest.TestCase):
    def test_four_classes(self):
        self.assertEqual(classify_delivery(validation_status="failed"), "needs_repair")
        self.assertEqual(
            classify_delivery(validation_status="passed", gaps=[{"slot": "x"}]),
            "gap_deliverable")
        self.assertEqual(
            classify_delivery(validation_status="passed", verify_info={"status": "error"}),
            "pass_with_disclosure")
        self.assertEqual(classify_delivery(validation_status="passed"), "pass")

    def test_five_contract_scenarios_match_expected(self):
        """按场景语义构造输入（不直接抄 delivery_class），核对分类与实际一致。"""
        runner = _load_reference_runner()
        self.assertEqual(runner.self_check(CONTRACT_DIR), [], "五场景夹具结构必须自检通过")
        for path in sorted(CONTRACT_DIR.glob("scenario_*.json")):
            fixture = json.loads(path.read_text(encoding="utf-8-sig"))
            expected = fixture["expected"]["delivery_class"]
            scenario = fixture["scenario"]
            inputs = {
                "validation_status": "passed",
                "gaps": [{"slot": "coverage"}] if scenario == "all_layers_empty_web" else [],
                "answerability": {
                    "applicable": True,
                    "answerable": fixture["expected"].get("answer_status") != "entity_unresolved",
                },
                "disclosures": list(fixture["expected"].get("miss_reasons") or []),
            }
            self.assertEqual(classify_delivery(**inputs), expected,
                             f"{scenario} 交付分类与契约不一致")


class TestDeliveryTier(unittest.TestCase):
    """四档分类 → run-state 三档 delivery 的映射；unknown 必须降为 blocked。"""

    def test_mapping(self):
        self.assertEqual(delivery_tier("pass"), "delivered")
        self.assertEqual(delivery_tier("pass_with_disclosure"), "partial")
        self.assertEqual(delivery_tier("gap_deliverable"), "partial")
        self.assertEqual(delivery_tier("needs_repair"), "blocked")
        self.assertEqual(delivery_tier(""), "blocked")

    def test_app_writes_delivery_at_t4(self):
        source = (PROJECT_ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("context.record_delivery(", source)
        # 回写必须在 validate 之后、使用同一份 validation 结果。
        self.assertLess(source.index("validation = context.validate("),
                        source.index("context.record_delivery("))


class TestGraphConsistency(unittest.TestCase):
    def test_graph_spec_matches_code(self):
        import check_research_workflow_graph as ckg
        actual = ckg.actual_graph()
        spec = ckg.load_spec().get("nodes") or {}
        self.assertEqual(ckg.compare(actual, spec), [])

    def test_drift_detected_when_graph_changes(self):
        import check_research_workflow_graph as ckg
        actual = ckg.actual_graph()
        spec = json.loads(GRAPH_PATH.read_text(encoding="utf-8"))["nodes"]
        # 改图不改码：删一个节点必须被 compare 检出。
        removed = next(iter(spec))
        spec.pop(removed)
        self.assertTrue(ckg.compare(actual, spec), "图被改动而代码未改时必须检出差异")

    def test_cli_exit_zero(self):
        proc = subprocess.run(
            [sys.executable, "-B", str(PROJECT_ROOT / "scripts" / "check_research_workflow_graph.py")],
            capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


class TestContractFixtures(unittest.TestCase):
    def test_self_check_passes(self):
        runner = _load_reference_runner()
        self.assertEqual(runner.self_check(CONTRACT_DIR), [])

    def test_runner_evaluates_and_can_fail(self):
        runner = _load_reference_runner()
        fixture = json.loads(
            (CONTRACT_DIR / "scenario_02_db_entity_missing.json").read_text(encoding="utf-8-sig"))
        # 空上下文：所有断言应判失败，证明确实逐条评估而非空转。
        results = runner.evaluate(fixture, {})
        self.assertTrue(results)
        self.assertTrue(all(not item["passed"] for item in results))


if __name__ == "__main__":
    unittest.main()
