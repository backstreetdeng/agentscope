"""Harness P2-T1：固定回归集定义 + 离线执行器。

判据（见 outputs/competitor-capability-upgrade/20261214-harness-p2/HARNESS-P2-PLAN.md）：
- 回归集是冻结文件，结构非法直接报错，不返回兜底集合；
- case 的 fixtures 必须在项目内且真实存在；
- 记分板只读 run 目录产物，不重算判定、不改门禁阈值。
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from utils import benchmark_regression as reg

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class RegressionSetValidationTests(unittest.TestCase):
    def _write(self, payload: dict) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "delivery-set.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def test_load_set_rejects_empty_cases(self):
        path = self._write({"schema_version": reg.SET_VERSION, "cases": []})
        with self.assertRaises(reg.RegressionSetError):
            reg.load_set(path)

    def test_load_set_rejects_duplicate_ids(self):
        case = {"id": "a", "fixtures": "x", "task": "t"}
        path = self._write({"schema_version": reg.SET_VERSION, "cases": [case, dict(case)]})
        with self.assertRaises(reg.RegressionSetError):
            reg.load_set(path)

    def test_load_set_rejects_unknown_schema(self):
        path = self._write({"schema_version": "benchmark-regression-set@0", "cases": [
            {"id": "a", "fixtures": "x", "task": "t"}]})
        with self.assertRaises(reg.RegressionSetError):
            reg.load_set(path)

    def test_load_set_rejects_case_without_fixtures(self):
        path = self._write({"schema_version": reg.SET_VERSION, "cases": [{"id": "a", "task": "t"}]})
        with self.assertRaises(reg.RegressionSetError):
            reg.load_set(path)

    def test_frozen_set_cases_exist_in_project(self):
        data = reg.load_set()
        self.assertGreaterEqual(len(data["cases"]), 4)
        for case in data["cases"]:
            with self.subTest(case=case["id"]):
                self.assertTrue((PROJECT_ROOT / case["fixtures"]).is_dir(),
                                f"fixtures 不存在：{case['fixtures']}")
                expected = case.get("expected") or {}
                for key in ("exit_code", "milestone_passed", "coverage", "blocked", "quality"):
                    self.assertIn(key, expected, f"{case['id']} 缺冻结期望字段 {key}")
                for key in ("judgments", "sources", "figures", "nonspace", "verdict_rows"):
                    self.assertIn(key, expected["coverage"], f"{case['id']} 覆盖度缺 {key}")


class ScorecardTests(unittest.TestCase):
    def _run_dir(self, **overrides) -> Path:
        lines = {
            "judgments": {"verdict_rows": 85, "qualified": 56},
            "sources": {"index_rows": 95, "qualified": 95},
            "figures": {"html_figures": 9, "md_images": 0},
            "chars": {"cjk": 1, "nonspace": 33815},
        }
        stage = {
            "report_passed": True,
            "report_problems": [],
            "matrix_issues": [],
            "judgment_gates": [],
            "missing_sections": [],
        }
        diff = {"passed": True, "md_only": [], "html_only": []}
        milestone = {"milestone_passed": True, "checks": [{"id": "C1", "passed": True}],
                     "delivery_gate": {"exit_code": 0, "passed": True}}
        lead = {"count": 85, "traceable_lead_or_lag": 15}
        dimension = {"dimension_count": 32, "canonical_count": 28}
        payload = {"REPORT-LINES.json": lines, "stage-validation.json": stage,
                   "md-html-number-diff.json": diff, "milestone-m1.json": milestone,
                   "lead-matrix.json": lead, "dimension-map.json": dimension}
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name, data in payload.items():
            (root / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self._root = root
        return root

    def test_scorecard_reads_coverage_blocked_quality(self):
        card = reg.collect_scorecard(self._run_dir())
        self.assertEqual(card["coverage"]["judgments"], 56)
        self.assertEqual(card["coverage"]["nonspace"], 33815)
        self.assertEqual(card["coverage"]["traceable_judgments"], 15)
        self.assertEqual(card["blocked"]["matrix_issues"], 0)
        self.assertTrue(card["quality"]["report_passed"])
        self.assertTrue(card["quality"]["md_html_identical"])
        self.assertEqual(card["cost"], {"tokens": 0, "cny": 0.0, "source": "offline"})

    def test_scorecard_counts_blocked_items(self):
        root = self._run_dir()
        stage = {
            "report_passed": False,
            "report_problems": ["a", "b"],
            "matrix_issues": ["x"],
            "judgment_gates": ["g1", "g2", "g3"],
            "missing_sections": ["七段"],
        }
        (root / "stage-validation.json").write_text(
            json.dumps(stage, ensure_ascii=False), encoding="utf-8")
        card = reg.collect_scorecard(root)
        self.assertEqual(card["blocked"], {
            "matrix_issues": 1, "judgment_gates": 3, "report_problems": 2, "missing_sections": 1})
        self.assertFalse(card["quality"]["report_passed"])

    def test_scorecard_marks_missing_artifacts(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        card = reg.collect_scorecard(Path(tmp.name))
        self.assertEqual(card["coverage"]["judgments"], 0)
        self.assertIn("REPORT-LINES.json", card["missing_artifacts"])
        self.assertFalse(card["quality"]["report_passed"])


class RunSetTests(unittest.TestCase):
    def _set_file(self, count: int = 2) -> Path:
        cases = [{"id": f"case-{index}", "task": "t",
                  "fixtures": "outputs/competitor-capability-upgrade", "expected": {}}
                 for index in range(count)]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "delivery-set.json"
        path.write_text(json.dumps({"schema_version": reg.SET_VERSION, "cases": cases},
                                   ensure_ascii=False), encoding="utf-8")
        return path

    def test_run_set_fails_when_any_case_exits_nonzero(self):
        def runner(case: dict, out_dir: Path) -> int:
            out_dir.mkdir(parents=True, exist_ok=True)
            return 0 if case["id"] == "case-0" else 1

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        payload = reg.run_set(reg.load_set(self._set_file()), Path(tmp.name), runner=runner)
        self.assertFalse(payload["passed"])
        self.assertEqual([item["exit_code"] for item in payload["cases"]], [0, 1])
        self.assertTrue((Path(tmp.name) / reg.RESULT_FILENAME).is_file())

    def test_run_set_passes_when_all_cases_exit_zero(self):
        def runner(case: dict, out_dir: Path) -> int:
            out_dir.mkdir(parents=True, exist_ok=True)
            return 0

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        payload = reg.run_set(reg.load_set(self._set_file()), Path(tmp.name), runner=runner)
        self.assertTrue(payload["passed"])
        self.assertEqual(payload["case_count"], 2)


if __name__ == "__main__":
    unittest.main()
