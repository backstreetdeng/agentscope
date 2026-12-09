"""Run manifest：旧运行回放补齐、字段完整性、输入快照与旁路写入扫描。"""
from __future__ import annotations

import ast
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from skill_runtime import SkillRegistry, SkillRunContext
from skill_runtime.run_manifest import (
    backfill_from_artifacts,
    build_manifest_from_artifacts,
    load_manifest,
    update_benchmark_manifest_from_dag,
    validate_manifest,
    write_benchmark_manifest,
)

PROJECT = Path(__file__).resolve().parents[1]


def _seed_legacy_run(root: Path, run_id: str, *, parent: str | None = None) -> Path:
    run_dir = root / "runtime" / "skill-runs" / run_id
    (run_dir / "outputs").mkdir(parents=True)
    (run_dir / "inputs").mkdir()
    state = {
        "schema_version": 1,
        "run_id": run_id,
        "skill_id": "competitor-benchmarking",
        "skill_name": "competitor-benchmarking",
        "package_hash": "pkg-hash-123",
        "status": "needs_repair",
        "created_at": "2026-12-07T08:29:24+08:00",
        "updated_at": "2026-12-07T08:41:00+08:00",
        "validation": {"status": "failed", "checks": []},
    }
    if parent:
        state["parent_run_id"] = parent
        state["relation"] = "repair"
    (run_dir / "run-state.json").write_text(
        json.dumps(state, ensure_ascii=False), encoding="utf-8",
    )
    dag = {
        "target": "MKT-001",
        "competitors": ["竞品A", "竞品B"],
        "board_applicability": ["strategy", "brand"],
        "input_digest": "digest-abc",
        "version": "dag-v1",
    }
    (run_dir / "outputs" / "benchmark-dag.json").write_text(
        json.dumps(dag, ensure_ascii=False), encoding="utf-8",
    )
    history_dir = root / "outputs" / "mkt001-benchmark" / run_id
    history_dir.mkdir(parents=True)
    history = {
        "question": "MKT-001 竞品对标",
        "sources": ["weibo", "xiaohongshu"],
        "trigger": "manual",
        "created_at": "2026-12-07T08:29:24+08:00",
        "completed_at": "2026-12-07T08:41:00+08:00",
        "report_check": {"gate_id": "benchmark-report-gate", "gate_version": 1},
        "validation": {"status": "failed"},
    }
    (history_dir / "run.json").write_text(
        json.dumps(history, ensure_ascii=False), encoding="utf-8",
    )
    return run_dir


class LegacyBackfillTests(unittest.TestCase):
    def test_backfill_builds_complete_manifest_without_rewriting_state(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = "skill-20261207-082924-22e90ce0"
            run_dir = _seed_legacy_run(root, run_id)
            before = (run_dir / "run-state.json").read_text(encoding="utf-8")
            manifest = backfill_from_artifacts(run_dir, project_root=root, write=True)
            after = (run_dir / "run-state.json").read_text(encoding="utf-8")
            self.assertEqual(before, after)
            self.assertEqual(validate_manifest(manifest), [])
            self.assertIsNone(manifest["parent_run_id"])
            self.assertEqual(manifest["input"]["target"], "MKT-001")
            self.assertEqual(manifest["input"]["competitors"], ["竞品A", "竞品B"])
            self.assertEqual(manifest["input"]["boards"], ["strategy", "brand"])
            self.assertTrue((run_dir / "inputs" / "request.json").is_file())
            saved = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["run_id"], run_id)
            self.assertTrue(saved["legacy_backfill"])

    def test_explicit_parent_is_preserved(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_id = "skill-20261207-082924-22e90ce1"
            run_dir = _seed_legacy_run(root, run_id, parent="skill-parent-1")
            manifest = build_manifest_from_artifacts(run_dir, project_root=root)
            self.assertEqual(manifest["parent_run_id"], "skill-parent-1")
            self.assertEqual(manifest["relation"], "repair")
            self.assertEqual(validate_manifest(manifest), [])

    def test_load_without_backfill_does_not_write(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = _seed_legacy_run(root, "skill-legacy")
            manifest = load_manifest(run_dir, project_root=root, backfill=True)
            self.assertEqual(validate_manifest(manifest), [])
            self.assertFalse((run_dir / "manifest.json").exists())


class NewRunManifestTests(unittest.TestCase):
    def setUp(self):
        self.registry = SkillRegistry([PROJECT / "skills"])
        self.package = self.registry.get("competitor-benchmarking")

    def test_new_run_writes_inputs_model_versions_and_dag_fields(self):
        with TemporaryDirectory() as tmp:
            context = SkillRunContext(self.package, Path(tmp), run_id="skill-new-run")
            manifest = write_benchmark_manifest(
                context,
                question="MKT-001 竞品对标",
                sources=["weibo"],
                trigger="job",
                config={
                    "active_provider": "deepseek",
                    "providers": {
                        "deepseek": {
                            "model": "deepseek-chat",
                            "base_url": "https://api.example.com",
                            "api_key": "sk-secret",
                            "temperature": 0.2,
                        },
                    },
                },
                timeouts={"report_seconds": 600},
                instruction="完整 Skill 包已只读挂载",
                tools=["skill_package_inspect"],
                job_id="bm-1",
                params={"enabled_sources": ["weibo"]},
                board_applicability={"price": "required"},
            )
            self.assertEqual(validate_manifest(manifest), [])
            self.assertEqual(manifest["job_id"], "bm-1")
            self.assertEqual(manifest["input"]["question"], "MKT-001 竞品对标")
            self.assertEqual(manifest["input"]["boards"], {"price": "required"})
            self.assertEqual(manifest["model"]["model"], "deepseek-chat")
            self.assertNotIn("api_key", manifest["model"]["gateway"])
            self.assertTrue(manifest["versions"]["prompt_version"].startswith("sha256:"))
            self.assertEqual(manifest["versions"]["gate_version"], "benchmark-report-gate@1")
            self.assertTrue((context.inputs_dir / "request.json").is_file())

            updated = update_benchmark_manifest_from_dag(
                context,
                dag_result={
                    "target": "MKT-001",
                    "competitors": ["竞品A"],
                    "input_digest": "digest-1",
                },
                board_applicability={"price": "required"},
            )
            self.assertEqual(updated["input"]["target"], "MKT-001")
            self.assertEqual(updated["input"]["competitors"], ["竞品A"])
            self.assertEqual(updated["input"]["input_digest"], "digest-1")
            self.assertEqual(validate_manifest(updated), [])


class NoBypassScanTests(unittest.TestCase):
    TERMINAL = {"completed", "delivered", "partial", "blocked"}
    TARGETS = [
        PROJECT / "app.py",
        PROJECT / "skill_runtime" / "core.py",
        PROJECT / "utils" / "benchmark_timeouts.py",
        PROJECT / "utils" / "benchmark_jobs.py",
    ]

    def _violations(self, path: Path) -> list[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        found: list[str] = []

        def run_state_name(node: ast.AST) -> bool:
            return isinstance(node, ast.Name) and node.id in {"state", "run_state"}

        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if (
                        isinstance(target, ast.Subscript)
                        and run_state_name(target.value)
                        and isinstance(target.slice, ast.Constant)
                        and target.slice.value == "status"
                        and isinstance(node.value, ast.Constant)
                        and node.value.value in self.TERMINAL
                    ):
                        found.append(f"{path.name}:{node.lineno} status<-{node.value.value}")
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "update"
                and run_state_name(node.func.value)
            ):
                for keyword in node.keywords:
                    if (
                        keyword.arg == "status"
                        and isinstance(keyword.value, ast.Constant)
                        and keyword.value.value in self.TERMINAL
                    ):
                        found.append(f"{path.name}:{node.lineno} update(status={keyword.value.value})")
                for arg in node.args:
                    if isinstance(arg, ast.Dict):
                        for key, value in zip(arg.keys, arg.values):
                            if (
                                isinstance(key, ast.Constant) and key.value == "status"
                                and isinstance(value, ast.Constant)
                                and value.value in self.TERMINAL
                            ):
                                found.append(f"{path.name}:{node.lineno} update(status={value.value})")
        return found

    def test_no_direct_terminal_status_writes(self):
        violations = []
        for path in self.TARGETS:
            violations.extend(self._violations(path))
        self.assertEqual(violations, [], "发现旁路写入终态：\n" + "\n".join(violations))


if __name__ == "__main__":
    unittest.main()
