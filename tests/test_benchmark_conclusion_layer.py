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

    def test_real_metrics_recompute(self):
        report = "\n".join([
            "## 派生指标",
            "",
            "| 指标 | 车型/款型 | 值 | 算式 | 来源 |",
            "|---|---|---|---|---|",
            "| 每公里电费（元/km，电价 0.6 元/kWh） | Ray7 | 0.0588 | 9.8*0.6/100 | R1 |",
            "| 单位质量电耗（kWh/100km·t） | Ray7 | 5.28 | 9.8/1.855 | R1 |",
            "| 整备质量/轴距（kg/m） | Ray7 | 635.3 | 1855/2.920 | R1 |",
            "| 长轴比（车长/轴距） | Ray7 | 1.699 | 4960/2920 | R1 |",
            "| N7/A06 算力比 | — | 1.56 | 200/128 | R1 |",
            "| 万公里电费差（元，Ray7基准） | 日产N7 | 204 | (0.0792-0.0588)*10000 | R1 |",
            "| 电耗相对差（%） | 日产N7 vs Ray7 | 34.7 | (13.2/9.8-1)*100 | R1 |",
        ])
        result = check_report_depth(report)
        blocked = [item for item in result["failures"] if "派生" in item]
        self.assertEqual(blocked, [])

    def test_retired_metric_rejected(self):
        result = check_report_depth(self._report("续航/电池比（km/kWh）", "11.15", "702/62.98"))
        self.assertTrue(any("已退役" in item for item in result["failures"]))

    def test_strip_retired_rows(self):
        from utils.benchmark_derived import strip_retired_metric_rows

        report = "\n".join([
            "| 指标 | 车型 | 值 | 算式 | 来源 |",
            "|---|---|---|---|---|",
            "| 续航/电池比（km/kWh） | Ray7 | 11.15 | 702/62.98 | R1 |",
            "| 智驾硬件总件数（激光+毫米波+摄像头） | 四车 | 15 | 1+3+11 | R1 |",
            "| 每公里电费（元/km） | Ray7 | 0.0588 | 9.8*0.6/100 | R1 |",
        ])
        cleaned, removed = strip_retired_metric_rows(report)
        self.assertEqual(len(removed), 2)
        self.assertNotIn("续航/电池比", cleaned)
        self.assertNotIn("智驾硬件总件数", cleaned)
        self.assertIn("每公里电费", cleaned)


if __name__ == "__main__":
    unittest.main()
