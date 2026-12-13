"""Harness P2-T2：结果记分板与冻结基线的跨版本判定。

判据（HARNESS-P2-PLAN.md）：
- 覆盖率（J/S/F/非空白/判定行/可追溯判断/维度）与阻断项逐项严格相等；
- 报告质量三项只许不降（false→true 允许，true→false 判回归）；
- 耗时只记录不判定；成本离线恒 0；
- 基线有、结果无的 case 判回归，不静默跳过。
"""
from __future__ import annotations

import copy
import unittest

from utils import benchmark_regression as reg

EXPECTED = {
    "exit_code": 0,
    "milestone_passed": True,
    "coverage": {"judgments": 64, "sources": 95, "figures": 9, "nonspace": 35689,
                 "verdict_rows": 85, "traceable_judgments": 15, "dimensions": 32},
    "blocked": {"matrix_issues": 0, "judgment_gates": 2,
                "report_problems": 0, "missing_sections": 0},
    "quality": {"report_passed": True, "md_html_identical": True,
                "delivery_gate_passed": True},
}


def _case(case_id: str = "case-0") -> dict:
    return {"id": case_id, "task": "t", "fixtures": "x", "expected": copy.deepcopy(EXPECTED)}


def _result(case_id: str = "case-0") -> dict:
    item = {"id": case_id, "task": "t", "fixtures": "x", "out_dir": "x",
            "exit_code": 0, "elapsed_seconds": 10.0,
            "milestone_passed": True,
            "coverage": dict(EXPECTED["coverage"]),
            "blocked": dict(EXPECTED["blocked"]),
            "quality": dict(EXPECTED["quality"]),
            "cost": {"tokens": 0, "cny": 0.0, "source": "offline"}}
    return {"cases": [item], "case_count": 1}


def _set(cases: list[dict]) -> dict:
    return {"schema_version": reg.SET_VERSION, "cases": cases}


class CompareTests(unittest.TestCase):
    def test_identical_metrics_pass(self):
        payload = reg.compare_result_to_baseline(_result(), _set([_case()]))
        self.assertTrue(payload["passed"])
        self.assertEqual(payload["regressions"], [])

    def test_coverage_drop_is_regression(self):
        result = _result()
        result["cases"][0]["coverage"]["judgments"] = 60
        payload = reg.compare_result_to_baseline(result, _set([_case()]))
        self.assertFalse(payload["passed"])
        fields = [item["field"] for item in payload["regressions"]]
        self.assertIn("coverage.judgments", fields)

    def test_coverage_increase_also_requires_refreeze(self):
        result = _result()
        result["cases"][0]["coverage"]["nonspace"] = 36000
        payload = reg.compare_result_to_baseline(result, _set([_case()]))
        self.assertFalse(payload["passed"])

    def test_blocked_change_is_regression(self):
        result = _result()
        result["cases"][0]["blocked"]["matrix_issues"] = 1
        payload = reg.compare_result_to_baseline(result, _set([_case()]))
        self.assertFalse(payload["passed"])
        self.assertIn("blocked.matrix_issues",
                      [item["field"] for item in payload["regressions"]])

    def test_blocked_decrease_is_also_flagged(self):
        """阻断项减少可能是门禁没跑，必须人工确认后重冻结。"""
        result = _result()
        result["cases"][0]["blocked"]["judgment_gates"] = 0
        payload = reg.compare_result_to_baseline(result, _set([_case()]))
        self.assertFalse(payload["passed"])

    def test_quality_drop_is_regression(self):
        result = _result()
        result["cases"][0]["quality"]["report_passed"] = False
        payload = reg.compare_result_to_baseline(result, _set([_case()]))
        self.assertFalse(payload["passed"])
        self.assertIn("quality.report_passed",
                      [item["field"] for item in payload["regressions"]])

    def test_quality_improvement_is_not_regression(self):
        baseline = _case()
        baseline["expected"]["quality"]["report_passed"] = False
        result = _result()
        payload = reg.compare_result_to_baseline(result, _set([baseline]))
        self.assertTrue(payload["passed"])
        self.assertIn("quality.report_passed", [item["field"] for item in payload["improvements"]])

    def test_nonzero_exit_is_regression(self):
        result = _result()
        result["cases"][0]["exit_code"] = 1
        payload = reg.compare_result_to_baseline(result, _set([_case()]))
        self.assertFalse(payload["passed"])
        self.assertIn("exit_code", [item["field"] for item in payload["regressions"]])

    def test_missing_case_is_regression(self):
        payload = reg.compare_result_to_baseline({"cases": []}, _set([_case()]))
        self.assertFalse(payload["passed"])
        self.assertEqual(payload["regressions"][0]["field"], "case.missing")

    def test_elapsed_is_recorded_but_not_gated(self):
        result = _result()
        result["cases"][0]["elapsed_seconds"] = 100.0
        payload = reg.compare_result_to_baseline(result, _set([_case()]))
        self.assertTrue(payload["passed"])
        self.assertEqual(payload["cases"][0]["elapsed_seconds"], 100.0)
        self.assertTrue(payload["cases"][0]["elapsed_warning"])


if __name__ == "__main__":
    unittest.main()
