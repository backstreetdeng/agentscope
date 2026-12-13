"""局部重跑/定向补证（T3）：repair 计划、子运行创建与两道护栏；全程离线。"""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from skill_runtime.core import SkillRunContext
from utils.benchmark_repair import (
    MAX_REPAIR_DEPTH,
    REPAIR_PLAN_FILENAME,
    RepairDepthExceeded,
    build_repair_plan,
    create_repair_run,
    failed_stages,
    load_recovery_excerpt,
    resolve_resume,
)
from utils import benchmark_stage_cli as cli


def _write_state(run_dir: Path, *, run_id: str, relation: str = "", parent: str = "",
                 status: str = "partial") -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1, "run_id": run_id, "skill_id": "competitor-benchmarking",
        "skill_name": "竞品对标", "package_hash": "pkg-1", "parent_run_id": parent or None,
        "relation": relation, "status": status, "created_at": "2026-12-13T10:00:00+08:00",
        "updated_at": "2026-12-13T10:00:00+08:00",
    }
    (run_dir / "run-state.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _write_stage_state(run_dir: Path) -> None:
    (run_dir / "stage-state.json").write_text(json.dumps({"stages": {
        "parse": {"status": "completed"},
        "board:price": {"status": "failed", "failure_class": "timeout",
                        "recovery_action": "retry"},
        "report:02-结论先行": {"status": "failed", "failure_class": "gate_blocked",
                              "recovery_action": "degrade"},
    }}, ensure_ascii=False), encoding="utf-8")


class RepairPlanTests(unittest.TestCase):
    def test_failed_stages_from_stage_state(self) -> None:
        with TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-p"
            _write_state(run_dir, run_id="run-p")
            _write_stage_state(run_dir)
            stages = failed_stages(run_dir)
            self.assertEqual([item["stage"] for item in stages],
                             ["board:price", "report:02-结论先行"])
            self.assertEqual(stages[0]["failure_class"], "timeout")

    def test_repair_plan_scopes_requested_stage(self) -> None:
        with TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-p"
            _write_state(run_dir, run_id="run-p")
            _write_stage_state(run_dir)
            plan = build_repair_plan(run_dir, stage="board:price", reason="超时补证")
            self.assertEqual(plan["parent_run_id"], "run-p")
            self.assertEqual(plan["failed_stage"], "board:price")
            self.assertEqual(plan["scope"], ["board:price"])
            self.assertEqual(plan["frontend_run_id"], "run-p")
            self.assertEqual(plan["relation"], "repair")

    def test_repair_plan_without_request_covers_all_failed(self) -> None:
        with TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-p"
            _write_state(run_dir, run_id="run-p")
            _write_stage_state(run_dir)
            plan = build_repair_plan(run_dir)
            self.assertEqual(plan["scope"], ["board:price", "report:02-结论先行"])
            self.assertEqual(plan["failed_stage"], "board:price")

    def test_recovery_excerpt_reads_unresolved(self) -> None:
        with TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-p"
            _write_state(run_dir, run_id="run-p")
            (run_dir / "recovery.jsonl").write_text(json.dumps({
                "failure_class": "timeout", "stage": "board:price",
                "action": "retry", "recorded_at": "2026-12-13T10:01:00+08:00",
            }, ensure_ascii=False) + "\n", encoding="utf-8")
            excerpt = load_recovery_excerpt(run_dir)
            self.assertEqual(len(excerpt), 1)
            self.assertEqual(excerpt[0]["stage"], "board:price")


class CreateRepairRunTests(unittest.TestCase):
    def _parent(self, root: Path, *, relation: str = "", parent: str = "") -> Path:
        run_dir = root / "run-parent"
        _write_state(run_dir, run_id="run-parent", relation=relation, parent=parent)
        _write_stage_state(run_dir)
        (run_dir / "inputs").mkdir(exist_ok=True)
        (run_dir / "inputs" / "request.json").write_text('{"question": "q"}', encoding="utf-8")
        return run_dir

    def test_child_run_records_parent_and_scope(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            parent_dir = self._parent(root)
            child_dir, plan = create_repair_run(parent_dir, stage="board:price", reason="补 price")
            self.assertTrue(child_dir.name.startswith("run-parent-repair-"))
            state = json.loads((child_dir / "run-state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["parent_run_id"], "run-parent")
            self.assertEqual(state["relation"], "repair")
            self.assertEqual(state["status"], "running")
            saved = json.loads((child_dir / REPAIR_PLAN_FILENAME).read_text(encoding="utf-8"))
            self.assertEqual(saved["scope"], ["board:price"])
            self.assertEqual(plan["frontend_run_id"], "run-parent")

    def test_repair_child_is_blocked_from_resuming_again(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            parent_dir = self._parent(root)
            child_dir, _ = create_repair_run(parent_dir, stage="board:price")
            with self.assertRaises(RepairDepthExceeded):
                create_repair_run(child_dir, stage="board:price")
            interventions = [
                json.loads(line) for line in
                (child_dir / "intervention.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(len(interventions), 1)
            self.assertEqual(interventions[0]["kind"], "abort")
            self.assertEqual(interventions[0]["before"]["parent_run_id"], "run-parent")
            self.assertIn("board:price", interventions[0]["note"])
            self.assertIn("子运行", interventions[0]["note"])

    def test_resolve_resume_returns_child_and_keeps_frontend_id(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            parent_dir = self._parent(root)
            parent = SkillRunContext.__new__(SkillRunContext)
            parent.root = parent_dir
            parent.run_id = "run-parent"
            parent.package = type("Pkg", (), {
                "skill_id": "competitor-benchmarking", "name": "竞品对标",
                "package_hash": "pkg-1",
            })()
            parent.inputs_dir = parent_dir / "inputs"
            child, plan = resolve_resume(parent, stage="board:price", reason="续跑")
            self.assertNotEqual(child.run_id, "run-parent")
            self.assertEqual(plan["frontend_run_id"], "run-parent")
            self.assertEqual(MAX_REPAIR_DEPTH, 1)


class RepairCliTests(unittest.TestCase):
    def test_cli_repair_creates_child_and_prints_plan(self) -> None:
        with TemporaryDirectory() as tmp:
            runs = Path(tmp)
            parent_dir = runs / "run-cli"
            _write_state(parent_dir, run_id="run-cli")
            _write_stage_state(parent_dir)
            import io
            from contextlib import redirect_stdout
            from unittest import mock

            buffer = io.StringIO()
            with mock.patch.object(cli, "RUNS_DIR", runs):
                with redirect_stdout(buffer):
                    code = cli.main(["repair", "--run", "run-cli", "--stage", "board:price"])
            self.assertEqual(code, 0)
            payload = json.loads(buffer.getvalue())
            self.assertEqual(payload["plan"]["parent_run_id"], "run-cli")
            self.assertTrue(Path(payload["run_dir"]).is_dir())


if __name__ == "__main__":
    unittest.main()
