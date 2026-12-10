"""阶段入口：断点、缺上游报错与单板块筛选。"""
from __future__ import annotations

import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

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

    def _board_run(self, tmp: str, tokens: int = 1200) -> Path:
        root = _run(Path(tmp))
        (root / "outputs" / "benchmark-dag.json").write_text(json.dumps({
            "nodes": [
                {"id": "p1", "board": "price", "status": "ok", "elapsed_ms": 10},
                {"id": "s1", "board": "size", "status": "ok", "elapsed_ms": 20},
            ],
        }, ensure_ascii=False), encoding="utf-8")
        (root / "outputs" / "benchmark-matrix.json").write_text(
            json.dumps({"cells": [], "evidence": []}), encoding="utf-8")
        (root / "request.json").write_text('{"question": "对比 Ray7 与 N7"}', encoding="utf-8")
        return root

    def test_board_stage_only_replaces_requested_board(self) -> None:
        async def fake_run(**kwargs):
            from utils.harness import get_active_harness
            get_active_harness().add_model_call(
                model="m", input_tokens=1000, output_tokens=200)
            path = Path(kwargs["path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"nodes": [
                {"id": "np1", "board": "price", "status": "ok", "elapsed_ms": 30},
            ]}, ensure_ascii=False), encoding="utf-8")
            return {
                "evidence": [{"id": "DAG-EV-1"}], "evidence_gaps": [],
                # 守卫实际看到的用量优先于外层 harness，防止跨 harness 漏记。
                "token_usage": {"input_tokens": 900, "output_tokens": 100,
                                "total_tokens": 1000, "model_calls": 3},
            }

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(cli, "_config", return_value={}), \
                mock.patch.dict("sys.modules", {"agents.benchmark_agent": mock.MagicMock(
                    build_benchmark_dag_tools=lambda **_: [])}), \
                mock.patch("utils.benchmark_evidence.run_benchmark_evidence", fake_run):
            root = self._board_run(tmp)
            run = cli.StageRun(root)
            artifacts = cli._board_stage(run, "price")
            payload = json.loads(artifacts[0].read_text(encoding="utf-8"))
            self.assertEqual(payload["mode"], "live")
            self.assertEqual(payload["nodes"], 1)
            self.assertEqual(payload["model_calls"], 3)
            self.assertEqual(payload["input_tokens"], 900)
            self.assertEqual(payload["output_tokens"], 100)
            self.assertEqual(payload["total_tokens"], 1000)
            dag = json.loads((root / "outputs" / "benchmark-dag.json").read_text(encoding="utf-8"))
            boards = sorted(node["board"] for node in dag["nodes"])
            self.assertEqual(boards, ["price", "size"])  # size 节点原样保留

    def test_board_stage_stops_when_token_budget_exceeded(self) -> None:
        async def fake_run(**kwargs):
            from utils.harness import get_active_harness
            get_active_harness().add_model_call(
                model="m", input_tokens=140_000, output_tokens=20_000)
            Path(kwargs["path"]).parent.mkdir(parents=True, exist_ok=True)
            Path(kwargs["path"]).write_text('{"nodes": []}', encoding="utf-8")
            return {"evidence": [], "evidence_gaps": []}

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(cli, "_config", return_value={}), \
                mock.patch.dict("sys.modules", {"agents.benchmark_agent": mock.MagicMock(
                    build_benchmark_dag_tools=lambda **_: [])}), \
                mock.patch("utils.benchmark_evidence.run_benchmark_evidence", fake_run):
            run = cli.StageRun(self._board_run(tmp))
            with self.assertRaises(SystemExit) as ctx:
                cli._board_stage(run, "price")
            self.assertIn("token 上限", str(ctx.exception))
            payload = json.loads((run.outputs / "stage-board-price.json").read_text(encoding="utf-8"))
            self.assertTrue(payload["budget_exceeded"])

    def test_board_stage_is_idempotent(self) -> None:
        from utils.harness import RunHarness, set_active_harness

        async def fake_run(**kwargs):
            set_active_harness(RunHarness("fake", "competitor_benchmark"))
            path = Path(kwargs["path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"nodes": [
                {"id": "np1", "board": "price", "status": "ok", "elapsed_ms": 30},
            ]}, ensure_ascii=False), encoding="utf-8")
            return {"evidence": [{"id": "DAG-EV-1"}], "evidence_gaps": []}

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(cli, "_config", return_value={}), \
                mock.patch.dict("sys.modules", {"agents.benchmark_agent": mock.MagicMock(
                    build_benchmark_dag_tools=lambda **_: [])}), \
                mock.patch("utils.benchmark_evidence.run_benchmark_evidence", fake_run):
            root = self._board_run(tmp)
            cli._board_stage(cli.StageRun(root), "price")
            first = json.loads((root / "outputs" / "benchmark-dag.json").read_text(encoding="utf-8"))
            cli._board_stage(cli.StageRun(root), "price")
            second = json.loads((root / "outputs" / "benchmark-dag.json").read_text(encoding="utf-8"))
            self.assertEqual(len(first["nodes"]), len(second["nodes"]))
            self.assertEqual(
                [node["id"] for node in first["nodes"]],
                [node["id"] for node in second["nodes"]],
            )

    def test_missing_upstream_raises_without_rerun(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _run(Path(tmp))
            with self.assertRaises(SystemExit) as ctx:
                cli._freeze_stage(cli.StageRun(root), {})
            self.assertIn("缺上游产物", str(ctx.exception))

    def test_report_chapter_stage_writes_part_without_upstream(self) -> None:
        fake = mock.AsyncMock(return_value={
            "ok": True, "text": "- 结论：阶段回放", "input_tokens": 10,
            "output_tokens": 5, "attempts": 1,
        })
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(cli, "_config", return_value={}), \
                mock.patch("utils.benchmark_chapter_writer._write_one", fake):
            root = self._board_run(tmp)
            part = asyncio.run(cli._write_chapter(cli.StageRun(root), "01-摘要", {}))
            self.assertTrue(part.is_file())
            self.assertIn("阶段回放", part.read_text(encoding="utf-8"))
            self.assertEqual(fake.await_count, 1)

    def test_report_chapter_requires_upstream(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _run(Path(tmp))
            with self.assertRaises(SystemExit) as ctx:
                cli.execute(cli.StageRun(root), "report:01-摘要", {})
            self.assertIn("缺上游产物", str(ctx.exception))

    def test_unknown_stage_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit):
                cli.execute(cli.StageRun(_run(Path(tmp))), "board", {})


if __name__ == "__main__":
    unittest.main()
