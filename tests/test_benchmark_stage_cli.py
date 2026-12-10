"""阶段入口：断点、缺上游报错与单板块筛选。"""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from utils import benchmark_stage_cli as cli


def _run(root: Path) -> Path:
    (root / "outputs").mkdir(parents=True, exist_ok=True)
    (root / "working").mkdir(parents=True, exist_ok=True)
    return root


class StageCliTest(unittest.TestCase):
    def test_record_writes_stage_and_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _run(Path(tmp))
            (root / "state.json").write_text('{"status": "running"}', encoding="utf-8")
            (root / "outputs" / "artifact.json").write_text("{}", encoding="utf-8")
            run = cli.StageRun(root)
            entry = run.record(
                "board:price", status="completed", started=time.monotonic(),
                artifacts=[root / "outputs" / "artifact.json"], tokens_in=100,
                tokens_out=50, key="abc",
            )
            self.assertEqual(entry["total_tokens"], 150)
            self.assertGreater(entry["cost_cny"], 0)
            saved = json.loads((root / "stage-state.json").read_text(encoding="utf-8"))
            self.assertIn("board:price", saved["stages"])
            self.assertIn("board:price", json.loads(
                (root / "state.json").read_text(encoding="utf-8"))["stages"])

    def test_board_stage_filters_only_requested_board(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _run(Path(tmp))
            (root / "outputs" / "benchmark-dag.json").write_text(json.dumps({
                "nodes": [
                    {"id": "p1", "board": "price", "status": "ok", "elapsed_ms": 10},
                    {"id": "s1", "board": "size", "status": "ok", "elapsed_ms": 20},
                ],
            }, ensure_ascii=False), encoding="utf-8")
            artifacts = cli._board_stage(cli.StageRun(root), "price")
            payload = json.loads(artifacts[0].read_text(encoding="utf-8"))
            self.assertEqual(payload["nodes"], 1)
            self.assertEqual(payload["elapsed_ms"], 10)
            self.assertIn("size", payload["other_boards_touched"])

    def test_missing_upstream_raises_without_rerun(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _run(Path(tmp))
            with self.assertRaises(SystemExit) as ctx:
                cli._freeze_stage(cli.StageRun(root), {})
            self.assertIn("缺上游产物", str(ctx.exception))

    def test_unknown_stage_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit):
                cli.execute(cli.StageRun(_run(Path(tmp))), "board", {})


if __name__ == "__main__":
    unittest.main()
