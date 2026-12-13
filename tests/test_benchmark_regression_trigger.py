"""Harness P2-T3：改动路径 → 必跑回归用例映射。

判据（HARNESS-P2-PLAN.md）：
- 不认识的路径按全量执行（保守），文档/其它任务线路径跳过；
- 回归集自身 fixture 改动必须全量重跑（否则基线可能被改松）；
- 映射是纯函数，不读 Git；Git 差异由 ``git_changed_files`` 单独取。
"""
from __future__ import annotations

import unittest

from utils import benchmark_regression as reg

IDS = ["run-20261212-01", "run-20261213-wave1", "run-20261213-wave2", "run-20261213-wave3"]


def _set() -> dict:
    return {"schema_version": reg.SET_VERSION,
            "cases": [{"id": cid, "task": "t", "fixtures": "x"} for cid in IDS]}


class SelectCasesTests(unittest.TestCase):
    def test_no_changed_files_runs_everything(self):
        payload = reg.select_cases([], _set())
        self.assertEqual(payload["case_ids"], IDS)

    def test_docs_only_change_skips_regression(self):
        payload = reg.select_cases(["docs/directory-hygiene.md", "README.md"], _set())
        self.assertEqual(payload["case_ids"], [])

    def test_benchmark_code_change_runs_everything(self):
        payload = reg.select_cases(["utils/benchmark_validation.py"], _set())
        self.assertEqual(payload["case_ids"], IDS)

    def test_report_generator_change_runs_everything(self):
        payload = reg.select_cases(["scripts/build_delivery_report.py"], _set())
        self.assertEqual(payload["case_ids"], IDS)

    def test_regression_fixture_change_runs_everything(self):
        payload = reg.select_cases(["tests/fixtures/benchmark_regression/delivery-set.json"], _set())
        self.assertEqual(payload["case_ids"], IDS)

    def test_unit_test_change_skips_regression(self):
        payload = reg.select_cases(["tests/test_benchmark_regression_set.py"], _set())
        self.assertEqual(payload["case_ids"], [])

    def test_other_taskline_paths_skip_regression(self):
        payload = reg.select_cases(
            ["forecast-engine/outputs/forecast_base.csv", "utils/model_factory.py"], _set())
        self.assertEqual(payload["case_ids"], [])

    def test_unknown_path_falls_back_to_full_run(self):
        payload = reg.select_cases(["some/new/module.py"], _set())
        self.assertEqual(payload["case_ids"], IDS)
        self.assertTrue(any(rule.startswith("default") for rule in payload["matched_rules"]))

    def test_windows_paths_are_normalized(self):
        payload = reg.select_cases(["utils\\benchmark_regression.py"], _set())
        self.assertEqual(payload["case_ids"], IDS)


if __name__ == "__main__":
    unittest.main()
