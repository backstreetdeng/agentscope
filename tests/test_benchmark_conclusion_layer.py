"""③ 结论层与量纲门禁用例。"""
from __future__ import annotations

import unittest

from utils.benchmark_validation import check_report_conclusions, check_report_depth


class JudgmentMatrixDepthTests(unittest.TestCase):
    def test_single_row_single_label_fails(self):
        report = "\n".join([
            "## 核心判定矩阵",
            "",
            "| 维度 | 目标车 | 竞品 | 判定条件 | 判定 | 依据回执 |",
            "|---|---|---|---|---|---|",
            "| 车长 | 4960 | 5080 | 同维度可比 | 落后 | MIIT-1 |",
        ])
        result = check_report_depth(report)
        self.assertFalse(result["passed"])
        self.assertTrue(any("判定矩阵不足" in item for item in result["failures"]))

    def test_six_rows_two_labels_pass(self):
        rows = [
            f"| 维度{i} | 1 | 2 | 同维度可比 | {label} | MIIT-{i} |"
            for i, label in enumerate(["领先", "落后", "领先", "落后", "持平", "待验证"], 1)
        ]
        report = "\n".join([
            "## 核心判定矩阵",
            "",
            "| 维度 | 目标车 | 竞品 | 判定条件 | 判定 | 依据回执 |",
            "|---|---|---|---|---|---|",
            *rows,
        ])
        result = check_report_depth(report)
        self.assertGreaterEqual(result["verdict_rows"], 6)
        self.assertGreaterEqual(len(result["verdict_labels"]), 2)
        self.assertFalse(any("判定矩阵不足" in item for item in result["failures"]))


class ConclusionCheckTests(unittest.TestCase):
    def test_missing_elements_fails(self):
        report = "## 结论先行\n\n- 该车型表现不错。\n"
        result = check_report_conclusions(report)
        self.assertEqual(result["checked"], 1)
        self.assertEqual(result["passed"], 0)
        issues = result["items"][0]["issues"]
        self.assertTrue(any("未回答" in item for item in issues))
        self.assertTrue(any("该车型" in item for item in issues))


class DerivedWhitelistTests(unittest.TestCase):
    def _report(self, metric: str, value: str, formula: str) -> str:
        return "\n".join([
            "## 派生指标",
            "",
            "| 指标 | 车型/款型 | 值 | 算式 | 来源 |",
            "|---|---|---|---|---|",
            f"| {metric} | Ray7 | {value} | {formula} | MIIT-1 |",
        ])

    def test_unknown_metric_rejected(self):
        result = check_report_depth(self._report("每毫米车长价格（万元/mm）", "0.003", "1/300"))
        self.assertFalse(result["passed"])
        self.assertTrue(any("不在白名单" in item for item in result["failures"]))

    def test_dimension_out_of_range_rejected(self):
        result = check_report_depth(self._report("中控屏尺寸差（英寸）", "-8279.4", "1-1"))
        self.assertFalse(result["passed"])
        self.assertTrue(any("量纲越界" in item for item in result["failures"]))


if __name__ == "__main__":
    unittest.main()
