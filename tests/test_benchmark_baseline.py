"""运行基线（T5）：版本采集、落盘与两 run 差异比较；全部离线。"""
from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from utils import benchmark_stage_cli as cli
from utils.benchmark_baseline import (
    BASELINE_VERSION,
    baseline_versions,
    collect_baseline,
    data_snapshot,
    diff_baseline,
    read_baseline,
    write_baseline,
)


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


class SnapshotTests(unittest.TestCase):
    def test_data_snapshot_hashes_data_status(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "DATA-STATUS.md").write_text("数据源状态\n", encoding="utf-8")
            snapshot = data_snapshot(root)
            self.assertEqual(snapshot["source"], "DATA-STATUS.md")
            self.assertEqual(len(snapshot["sha256"]), 16)
            self.assertTrue(snapshot["updated_at"])

    def test_missing_data_status_is_explicit(self) -> None:
        with TemporaryDirectory() as tmp:
            snapshot = data_snapshot(Path(tmp))
            self.assertEqual(snapshot["source"], "unavailable")
            self.assertEqual(snapshot["sha256"], "")

    def test_baseline_versions_carry_commit_and_rule_version(self) -> None:
        with TemporaryDirectory() as tmp:
            versions = baseline_versions(Path(tmp), commit="abc123")
            self.assertEqual(versions["repo_commit"], "abc123")
            self.assertEqual(versions["baseline_version"], BASELINE_VERSION)
            self.assertTrue(versions["rule_version"])
            self.assertIn("data_snapshot", versions)


class CollectTests(unittest.TestCase):
    def test_collect_uses_manifest_and_frozen_plan(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / "runtime" / "skill-runs" / "run-a"
            (run_dir / "outputs").mkdir(parents=True)
            _write(run_dir / "manifest.json", {
                "versions": {"package_hash": "p1", "dag_version": "dag-9"},
                "model": {"provider": "deepseek", "model": "deepseek-v4-flash"},
                "tools": ["unified_search"],
                "input": {"input_digest": "digest-1"},
            })
            _write(run_dir / "outputs" / "benchmark-plan-frozen.json",
                   {"plan_hash": "ph-42"})
            baseline = collect_baseline(root, run_dir, commit="deadbeef")
            self.assertEqual(baseline["versions"]["package_hash"], "p1")
            self.assertEqual(baseline["versions"]["dag_version"], "dag-9")
            self.assertEqual(baseline["versions"]["plan_hash"], "ph-42")
            self.assertEqual(baseline["versions"]["repo_commit"], "deadbeef")
            self.assertEqual(baseline["model"]["model"], "deepseek-v4-flash")
            self.assertEqual(baseline["tools"], ["unified_search"])
            self.assertEqual(baseline["input_digest"], "digest-1")

    def test_collect_without_manifest_marks_source(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / "run-empty"
            run_dir.mkdir()
            baseline = collect_baseline(root, run_dir, commit="c0ffee")
            self.assertEqual(baseline["manifest_source"], "unavailable")
            self.assertEqual(baseline["versions"]["repo_commit"], "c0ffee")


class PersistenceTests(unittest.TestCase):
    def test_write_and_read_roundtrip(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / "run-b"
            run_dir.mkdir()
            baseline = collect_baseline(root, run_dir, commit="c1")
            path = write_baseline(run_dir, baseline)
            self.assertTrue(path.is_file())
            loaded = read_baseline(run_dir)
            self.assertEqual(loaded["versions"]["repo_commit"], "c1")
            self.assertEqual(loaded["schema_version"], BASELINE_VERSION)

    def test_diff_reports_changed_and_same(self) -> None:
        left = {"versions": {"dag_version": "d1", "package_hash": "p1"}, "model": {"model": "m1"}}
        right = {"versions": {"dag_version": "d2", "package_hash": "p1"}, "model": {"model": "m1"}}
        diff = diff_baseline(left, right)
        self.assertIn("versions.dag_version", diff["changed"])
        self.assertEqual(diff["changed"]["versions.dag_version"]["left"], "d1")
        self.assertEqual(diff["changed"]["versions.dag_version"]["right"], "d2")
        self.assertIn("versions.package_hash", diff["same"])
        self.assertFalse(diff["identical"])


class BaselineCliTests(unittest.TestCase):
    def test_cli_baseline_prints_and_writes(self) -> None:
        with TemporaryDirectory() as tmp:
            runs = Path(tmp)
            root = runs.parent / "proj"
            run_dir = runs / "run-cli"
            run_dir.mkdir(parents=True)
            _write(run_dir / "manifest.json", {"versions": {"dag_version": "d1"}})
            buffer = io.StringIO()
            with mock.patch.object(cli, "RUNS_DIR", runs), \
                    mock.patch.object(cli, "ROOT", root):
                with redirect_stdout(buffer):
                    code = cli.main(["baseline", "--run", "run-cli"])
            self.assertEqual(code, 0)
            payload = json.loads(buffer.getvalue())
            self.assertEqual(payload["schema_version"], BASELINE_VERSION)
            self.assertTrue((run_dir / "baseline.json").is_file())


if __name__ == "__main__":
    unittest.main()
