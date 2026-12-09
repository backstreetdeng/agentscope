"""三轮失败矩阵回归快照：任何改动后失败项不得增加。

用整轮同一个 ``benchmark_report_check`` 重放，保证与实跑判定一致。
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import app
from utils.benchmark_validation import close_conclusion_chains

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "benchmark_regression"
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _run_gate(run_id: str) -> dict:
    base = FIXTURES / run_id
    matrix = json.loads((base / "benchmark-matrix.json").read_text(encoding="utf-8-sig"))
    report_path = base / "benchmark-report.md"
    report = report_path.read_text(encoding="utf-8-sig") if report_path.is_file() else ""
    # 模拟「装配 → 门禁」两段：先跑与整轮相同的装配修复，再进门禁。
    report, matrix, _info = close_conclusion_chains(report, matrix, outputs_dir=base)
    with tempfile.TemporaryDirectory() as tmp:
        outputs_dir = Path(tmp)
        (outputs_dir / "benchmark-matrix.json").write_text(
            json.dumps(matrix, ensure_ascii=False), encoding="utf-8",
        )
        (outputs_dir / "benchmark-report.md").write_text(report or "", encoding="utf-8")
        context = SimpleNamespace(
            outputs_dir=outputs_dir,
            working_dir=outputs_dir,
            root=PROJECT_ROOT,
            run_id=run_id,
        )
        return app.benchmark_report_check(
            context,
            report,
            dag_result={"evidence": matrix.get("evidence") or []},
            tool_events=[],
        )


class RegressionSnapshotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.baseline = json.loads(
            (FIXTURES / "baseline.json").read_text(encoding="utf-8")
        )["baseline"]
        cls.results = {run_id: _run_gate(run_id) for run_id in cls.baseline}

    def test_snapshots_do_not_regress(self):
        for run_id, limits in self.baseline.items():
            with self.subTest(run=run_id):
                result = self.results[run_id]
                matrix_failures = result.get("matrix_failures") or []
                conclusions = result.get("conclusions") or {}
                conclusion_failures = int(conclusions.get("checked") or 0) - int(conclusions.get("passed") or 0)
                self.assertLessEqual(
                    len(matrix_failures), limits["matrix_failures"],
                    f"{run_id} 矩阵失败项增加：{len(matrix_failures)} > {limits['matrix_failures']}",
                )
                self.assertLessEqual(
                    conclusion_failures, limits["conclusion_failures"],
                    f"{run_id} 结论失败项增加：{conclusion_failures} > {limits['conclusion_failures']}",
                )
                # 不得把结论范围缩到 0 来伪装通过。
                self.assertGreaterEqual(
                    int(conclusions.get("checked") or 0),
                    1 if limits["conclusions_checked"] else 0,
                    f"{run_id} 结论检查范围被清空，疑似绕过门禁",
                )

    def test_replay_matches_snapshot_failures(self):
        """分段重放与整轮同一门禁：同一产物重复重放，失败项一致。"""
        for run_id in self.baseline:
            with self.subTest(run=run_id):
                again = _run_gate(run_id)
                self.assertEqual(
                    sorted(again.get("matrix_failures") or []),
                    sorted(self.results[run_id].get("matrix_failures") or []),
                )
                self.assertEqual(
                    (again.get("conclusions") or {}).get("checked"),
                    (self.results[run_id].get("conclusions") or {}).get("checked"),
                )


if __name__ == "__main__":
    unittest.main()
