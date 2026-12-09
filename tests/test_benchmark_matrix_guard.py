"""D01/D02 回归测试：阶段完成必须以可用产物为准，矩阵写入必须原子且完整。"""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from skill_runtime.core import reconcile_plan_dict
from utils.benchmark_matrix_guard import (
    atomic_write_text,
    matrix_completeness_errors,
    matrix_write_errors,
)
from utils.benchmark_timeouts import (
    mark_benchmark_delivery_incomplete,
    mark_benchmark_stage_completed,
)


class FakeContext:
    """只实现 run-state 与 outputs 目录的最小上下文。"""

    def __init__(self, root: Path):
        self.root = root
        self.run_id = "skill-test-20261203-000000-abcdef12"
        self.outputs_dir = root / "outputs"
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        (root / "working").mkdir(parents=True, exist_ok=True)
        self.state_path = root / "run-state.json"
        self.state = {
            "schema_version": 1,
            "run_id": self.run_id,
            "status": "running",
            "completed_stages": ["dag"],
            "plan": [
                {"id": "identify", "title": "识别竞品池", "status": "completed"},
                {"id": "matrix", "title": "对标矩阵", "status": "completed"},
                {"id": "report", "title": "撰写报告", "status": "completed"},
                {"id": "validate", "title": "独立验收", "status": "pending"},
            ],
        }
        self.checkpoints = []
        self.save_state(self.state)

    def load_state(self):
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def save_state(self, state):
        self.state = state
        self.state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

    def checkpoint(self, message, data=None):
        self.checkpoints.append((message, data or {}))

    def reconcile_plan_stage(self, stage, *, status="completed", summary="", reason="",
                             evidence=None, demote=False):
        state = self.load_state()
        changed = reconcile_plan_dict(
            state, stage=stage, status=status, summary=summary, reason=reason,
            evidence=evidence, demote=demote,
        )
        if changed:
            self.save_state(state)
        return changed

    def finalize_plan(self, *, completed_stages=None, failed_stage="", reason=""):
        return []


class StageArtifactGateTests(unittest.TestCase):
    def test_truncated_matrix_does_not_mark_report_completed(self):
        with TemporaryDirectory() as tmp:
            ctx = FakeContext(Path(tmp))
            (ctx.outputs_dir / "benchmark-matrix.json").write_text(
                '{"cells": [{"model": "零跑D19"', encoding="utf-8",
            )
            state = mark_benchmark_stage_completed(ctx, stage="report", status="running")
        self.assertNotIn("report", state["completed_stages"])
        self.assertEqual(state["status"], "needs_repair")
        self.assertEqual(state["resume"]["failed_stage"], "report")

    def test_complete_matrix_marks_report_completed(self):
        with TemporaryDirectory() as tmp:
            ctx = FakeContext(Path(tmp))
            matrix = {"cells": [{"model": "零跑D19", "dimension": "CLTC纯电续航"}]}
            (ctx.outputs_dir / "benchmark-matrix.json").write_text(
                json.dumps(matrix, ensure_ascii=False), encoding="utf-8",
            )
            state = mark_benchmark_stage_completed(ctx, stage="report", status="running")
        self.assertIn("report", state["completed_stages"])

    def test_delivery_incomplete_demotes_completed_report_tasks(self):
        with TemporaryDirectory() as tmp:
            ctx = FakeContext(Path(tmp))
            state = mark_benchmark_delivery_incomplete(
                ctx, stage="report", reason="报告未生成（装配失败）",
            )
            self.assertNotIn("report", state["completed_stages"])
            statuses = {task["id"]: task["status"] for task in state["plan"]}
            self.assertEqual(statuses["matrix"], "failed")
            self.assertEqual(statuses["report"], "failed")


class MatrixWriteGuardTests(unittest.TestCase):
    def test_truncated_json_is_rejected(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "outputs" / "benchmark-matrix.json"
            errors = matrix_write_errors(path, '{"cells": [', Path(tmp))
        self.assertTrue(errors)
        self.assertIn("无法解析", errors[0])

    def test_cell_count_must_match_cells_json(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "working").mkdir()
            (root / "working" / "cells.json").write_text(
                json.dumps([{"model": "A"}, {"model": "B"}]), encoding="utf-8",
            )
            path = root / "outputs" / "benchmark-matrix.json"
            errors = matrix_write_errors(path, json.dumps({"cells": [{"model": "A"}]}), root)
        self.assertTrue(errors)
        self.assertIn("格数", errors[0])

    def test_atomic_write_keeps_previous_file_on_failure(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "benchmark-matrix.json"
            path.write_text('{"cells": [1]}', encoding="utf-8")
            with self.assertRaises(TypeError):
                atomic_write_text(path, None)  # 模拟写入过程中失败
            self.assertEqual(path.read_text(encoding="utf-8"), '{"cells": [1]}')

    def test_completeness_errors_reused_by_gate(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "working").mkdir()
            (root / "working" / "cells.json").write_text(
                json.dumps([1, 2, 3]), encoding="utf-8",
            )
            errors = matrix_completeness_errors({"cells": [1]}, root)
        self.assertTrue(errors)


if __name__ == "__main__":
    unittest.main()
