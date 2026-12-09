"""门禁阻断分支「部分交付」报告与未通过项明细的单元测试（unittest）。"""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from utils.benchmark_partial_report import (
    PARTIAL_REPORT_NAME,
    build_blocked_delivery,
    build_partial_report,
    collect_gate_failures,
    failure_summary,
    split_gate_failures,
)


def _blocked_check():
    """复刻本轮 18 分钟被拦运行的真实 report_check 结构。"""

    return {
        "passed": False,
        "matrix_failures": [
            "矩阵读取失败：JSONDecodeError: Expecting value: line 68 column 186 (char 13469)",
            "知识库 0 命中后已执行联网补证，但矩阵/报告未引用任何补证回执或来源 URL",
        ],
        "sections": {
            "passed": False,
            "missing": ["1 结论先行", "2 目标与竞品池"],
            "empty": [],
        },
        "conclusions": {"checked": 0, "passed": 0, "items": []},
        "sales_labels": {"checked": 0, "passed": True, "issues": []},
        "depth": {
            "passed": False,
            "failures": ["章节数不足：0 章，要求 ≥5 章", "表格数不足：0 张，要求 ≥5 张"],
            "chapters": 0,
            "tables": 0,
        },
        "coverage_failures": ["板块覆盖不足（不拦交付，报告须写数据边界声明）：动力与续航、口碑"],
        "chain_failures": [],
        "assembly_defects": [],
    }


def _dag():
    return {
        "evidence": [
            {"board": "powertrain", "relevance": "有效证据", "summary": "理想 L6 快充功率 260kW",
             "quote": "快充功率(kW) 260", "source_name": "miit_get_model_detail",
             "receipt_ids": ["R014"]},
            {"board": "powertrain", "relevance": "辅助证据", "summary": "理想 L6 快充 12 分钟",
             "quote": "20%充至80%仅需12分钟", "source_name": "https://example.com/a",
             "receipt_ids": ["R014"]},
        ],
        "gaps": ["竞品池未完全锁定（缺款型配置回执）", "节点 R009 验收未覆盖"],
    }


def _chain():
    return {
        "stages": [
            {"key": "knowledge", "label": "知识库检索", "attempted": 23,
             "hit": True, "empty": True, "failed": False},
            {"key": "business", "label": "正式业务库", "attempted": 100,
             "hit": True, "empty": True, "failed": False},
        ]
    }


class GateFailureTests(unittest.TestCase):
    def test_every_failure_is_categorised_with_what_is_missing(self):
        failures = collect_gate_failures(_blocked_check())
        categories = failure_summary(failures)
        self.assertEqual(categories["矩阵"], 2)
        self.assertEqual(categories["结构"], 2)
        self.assertEqual(categories["结论"], 1)
        self.assertEqual(categories["深度"], 2)
        self.assertEqual(categories["覆盖"], 1)
        matrix = [item for item in failures if item["category"] == "矩阵"]
        self.assertIn("benchmark-matrix.json", matrix[0]["missing"])
        self.assertTrue(all(item["title"] for item in failures))

    def test_unknown_shapes_do_not_raise(self):
        self.assertEqual(collect_gate_failures({}), [])

    def test_failures_split_into_blocking_and_advisory(self):
        check = _blocked_check()
        check["chain_failures"] = ["知识库 0 命中后未执行联网后手"]
        check["assembly_defects"] = [{
            "message": "39 个 DAG-EV 回执被引用但不在 evidence 数组",
            "fix": "补齐索引",
        }]
        failures = collect_gate_failures(check)
        blocking, advisory = split_gate_failures(failures)
        blocking_categories = {item["category"] for item in blocking}
        advisory_categories = {item["category"] for item in advisory}
        self.assertIn("矩阵", blocking_categories)
        self.assertIn("检索链路", blocking_categories)
        self.assertEqual(advisory_categories, {"覆盖", "装配"})
        self.assertTrue(all(item["blocking"] for item in blocking))
        self.assertTrue(all(not item["blocking"] for item in advisory))

    def test_empty_query_is_a_defect_not_a_blocker(self):
        from utils.benchmark_partial_report import collect_chain_defects, build_partial_report

        check = {
            "matrix_failures": [],
            "sections": {"passed": True, "missing": [], "empty": []},
            "conclusions": {"checked": 1, "passed": 1, "items": []},
            "depth": {"passed": True, "failures": []},
            "sales_labels": {"passed": True, "issues": []},
            "assembly_defects": [],
            "coverage_failures": [],
            "chain_failures": [
                "记录 RCPT-RET-0690 缺查询词（benchmark_monthly_sales），无法反查原始查询",
            ],
        }
        self.assertEqual(collect_gate_failures(check), [])
        defects = collect_chain_defects(check)
        self.assertEqual(len(defects), 1)
        self.assertFalse(defects[0]["blocking"])
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "working").mkdir()
            markdown = build_partial_report(
                run_id="skill-test", question="q", root=root,
                report_check=check, dag_result={"evidence": [], "gaps": ["缺销量"]},
                retrieval_chain={"stages": []},
            )
        self.assertIn("检索链路缺陷：1 条", markdown)
        self.assertIn("## 六、检索链路缺陷（1 条", markdown)


class PartialReportTests(unittest.TestCase):
    def test_report_lists_completed_boards_confirmed_facts_and_gaps(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "working").mkdir()
            (root / "working" / "cells.json").write_text(json.dumps([
                {"model": "零跑D19 2026款 增程400尊享版 六座", "dimension": "CLTC纯电续航",
                 "value": "400", "unit": "km", "status": "confirmed",
                 "receipt_id": "MIIT-77357", "source_tier": "P0"},
                {"model": "理想L6 2026款 Ultra", "dimension": "CLTC纯电续航",
                 "value": "na", "unit": "km", "status": "confirmed",
                 "receipt_id": "MIIT-77775", "source_tier": "P0"},
            ], ensure_ascii=False), encoding="utf-8")
            markdown = build_partial_report(
                run_id="skill-x", question="零跑 D19 对比", root=root,
                report_check=_blocked_check(), dag_result=_dag(),
                retrieval_chain=_chain(), elapsed_ms=1104000,
            )
        self.assertIn("部分交付 · 未通过校验 · 仅供内部参考", markdown)
        self.assertIn("18 分 24 秒", markdown)
        self.assertIn("未通过项明细", markdown)
        self.assertIn("### 阻断项", markdown)
        self.assertIn("### 不拦交付项", markdown)
        self.assertIn("动力与续航", markdown)
        self.assertIn("已确认事实（1 条", markdown)  # na 值不计入已确认事实
        self.assertIn("数据缺口（2 条）", markdown)
        self.assertIn("R014", markdown)

    def test_blocked_delivery_writes_report_file(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            delivery = build_blocked_delivery(
                run_id="skill-x", question="零跑 D19 对比", root=root,
                report_check=_blocked_check(), dag_result=_dag(),
                retrieval_chain=_chain(), elapsed_ms=1000,
            )
            path = root / "outputs" / PARTIAL_REPORT_NAME
            self.assertTrue(path.is_file())
            self.assertEqual(delivery["partial_report"]["markdown"], path.read_text(encoding="utf-8"))
            self.assertEqual(delivery["partial_summary"]["evidence_count"], 2)
            self.assertEqual(delivery["partial_summary"]["valid_evidence_count"], 1)
            self.assertEqual(delivery["partial_summary"]["gap_count"], 2)
            self.assertTrue(delivery["gate_failures"])


if __name__ == "__main__":
    unittest.main()
