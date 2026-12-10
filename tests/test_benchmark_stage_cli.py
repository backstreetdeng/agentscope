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


class SemanticCellValueTests(unittest.TestCase):
    def test_os_dimension_rejects_chip_and_accepts_os(self) -> None:
        self.assertFalse(cli._dimension_value_ok("车机系统", "高通骁龙8295P"))
        self.assertTrue(cli._dimension_value_ok("车机系统", "银河N OS"))
        self.assertTrue(cli._dimension_value_ok("车机系统", "Flyme Auto"))

    def test_chip_dimension_rejects_os(self) -> None:
        self.assertTrue(cli._dimension_value_ok("座舱芯片", "高通骁龙8295P"))
        self.assertTrue(cli._dimension_value_ok("辅助驾驶芯片", "地平线J6M"))
        self.assertFalse(cli._dimension_value_ok("座舱芯片", "银河N OS"))

    def test_screen_dimensions_reject_chip(self) -> None:
        self.assertTrue(cli._dimension_value_ok("中控屏分辨率", "2.5K"))
        self.assertTrue(cli._dimension_value_ok("中控屏幕尺寸", "15.6英寸"))
        self.assertFalse(cli._dimension_value_ok("中控屏分辨率", "高通骁龙8295P"))

    def test_semantic_reject_note_names_candidate(self) -> None:
        evidence = [{
            "board": "cockpit", "entities": ["日产N7"],
            "summary": "日产N7 车机系统 高通骁龙8295P",
        }]
        note = cli._semantic_reject_note(evidence, "cockpit", "日产N7", "车机系统")
        self.assertIn("高通骁龙8295P", note)
        self.assertIn("语义不符", note)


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
                tokens_out=50, key="abc", token_source="guard",
            )
            self.assertEqual(entry["total_tokens"], 150)
            self.assertEqual(entry["token_source"], "guard")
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

    def test_board_stage_rewrites_board_cells_as_group(self) -> None:
        async def fake_run(**kwargs):
            from utils.harness import get_active_harness
            get_active_harness().add_model_call(model="m", input_tokens=10, output_tokens=5)
            path = Path(kwargs["path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({
                "nodes": [{"id": "n1", "board": "cockpit", "status": "completed",
                           "question": "Ray7 座舱芯片", "tool": "miit_get_model_detail",
                           "hits": 2}],
                "evidence": [
                    {"id": "DAG-EV-001", "board": "cockpit", "node_id": "n1",
                     "entities": ["Ray7"], "source_type": "structured",
                     "source_name": "miit_get_model_detail", "published_at": "2026-12-10",
                     "summary": "Ray7 座舱芯片 ●高通骁龙8155"},
                    {"id": "DAG-EV-002", "board": "cockpit", "node_id": "n1",
                     "entities": ["Ray7"], "source_type": "structured",
                     "source_name": "miit_get_model_detail", "published_at": "2026-12-10",
                     "summary": "Ray7 辅助驾驶芯片 ●地平线J6M"},
                ],
            }, ensure_ascii=False), encoding="utf-8")
            return {"evidence": [], "evidence_gaps": [],
                    "token_usage": {"input_tokens": 10, "output_tokens": 5,
                                    "total_tokens": 15, "model_calls": 1}}

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(cli, "_config", return_value={}), \
                mock.patch.dict("sys.modules", {"agents.benchmark_agent": mock.MagicMock(
                    build_benchmark_dag_tools=lambda **_: [])}), \
                mock.patch("utils.benchmark_evidence.run_benchmark_evidence", fake_run):
            root = _run(Path(tmp))
            (root / "request.json").write_text('{"question": "对比 Ray7"}', encoding="utf-8")
            (root / "outputs" / "benchmark-dag.json").write_text(json.dumps({"nodes": [
                {"id": "n1", "board": "cockpit", "status": "completed"},
                {"id": "s1", "board": "size", "status": "completed"},
            ]}, ensure_ascii=False), encoding="utf-8")
            matrix = {
                "cells": [
                    {"model": "Ray7", "dimension": "座舱芯片", "value": "龍鹰6P",
                     "status": "confirmed", "receipt_id": "MIIT-1", "source_tier": "P0",
                     "source_type": "structured", "as_of": "2026-12-06"},
                    {"model": "Ray7", "dimension": "车机系统", "value": "旧系统",
                     "status": "confirmed", "receipt_id": "MIIT-2", "source_tier": "P0",
                     "source_type": "structured", "as_of": "2026-12-06"},
                    {"model": "Ray7", "dimension": "车长", "value": "4960",
                     "status": "confirmed", "receipt_id": "MIIT-3", "source_tier": "P0",
                     "source_type": "structured", "as_of": "2026-12-06"},
                ],
                "evidence": [
                    {"id": "DAG-EV-001", "board": "size", "node_id": "s1",
                     "summary": "Ray7 长度(mm) 4960"},
                    {"id": "DAG-EV-900", "board": "cockpit", "node_id": "old-node",
                     "summary": "旧座舱证据"},
                ],
            }
            (root / "outputs" / "benchmark-matrix.json").write_text(
                json.dumps(matrix, ensure_ascii=False), encoding="utf-8")
            artifacts = cli._board_stage(cli.StageRun(root), "cockpit")
            payload = json.loads(artifacts[0].read_text(encoding="utf-8"))
            self.assertEqual(payload["matrix"]["cells_changed"], 2)
            self.assertEqual(payload["token_source"], "guard")
            saved = json.loads(
                (root / "outputs" / "benchmark-matrix.json").read_text(encoding="utf-8"))
            by_dim = {cell["dimension"]: cell for cell in saved["cells"]}
            chip = by_dim["座舱芯片"]
            self.assertEqual(chip["value"], "高通骁龙8155")
            self.assertEqual(chip["source_tier"], "P0")
            self.assertNotEqual(chip["receipt_id"], ["DAG-EV-001"])  # 顺延改号防撞车
            self.assertIn(chip["receipt_id"][0], {ev["id"] for ev in saved["evidence"]})
            self.assertEqual(chip["superseded"][-1]["value"], "龍鹰6P")
            self.assertEqual(chip["superseded"][-1]["receipt_id"], ["MIIT-1"])
            # 本轮没覆盖到的格：原值、原回执、原状态保留，只补取源轨迹。
            self.assertEqual(by_dim["车机系统"]["status"], "confirmed")
            self.assertEqual(by_dim["车机系统"]["value"], "旧系统")
            self.assertEqual(by_dim["车机系统"]["receipt_id"], "MIIT-2")
            self.assertTrue(by_dim["车机系统"]["source_attempts"])
            self.assertEqual(by_dim["车长"]["value"], "4960")  # 其它板块原样
            self.assertEqual(by_dim["车长"]["receipt_id"], "MIIT-3")
            evidence_ids = {ev["id"] for ev in saved["evidence"]}
            self.assertNotIn("DAG-EV-900", evidence_ids)  # 旧板块证据被替换
            self.assertIn("DAG-EV-001", evidence_ids)  # 其它板块证据保留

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

    def test_validate_stage_rejects_empty_cells_even_if_report_passes(self) -> None:
        """报告自检通过也不能掩盖矩阵无格：validate 必须失败并落盘问题。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = _run(Path(tmp))
            (root / "outputs" / "benchmark-report.md").write_text(
                "# 报告\n", encoding="utf-8")
            (root / "outputs" / "benchmark-matrix.json").write_text(
                json.dumps({
                    "cells": [], "dimensions": [], "models": [], "so_what": [],
                    "evidence": [],
                }, ensure_ascii=False), encoding="utf-8")
            (root / "outputs" / "boards.json").write_text(
                json.dumps({"board_applicability": {"cockpit": "required"}},
                           ensure_ascii=False), encoding="utf-8")
            run = cli.StageRun(root)
            with mock.patch(
                "utils.benchmark_report_harness.evaluate_report_draft",
                return_value={"passed": True, "problems": [],
                              "conclusions": {"checked": 1}},
            ):
                with self.assertRaises(SystemExit):
                    cli._validate_stage(run, {})
            payload = json.loads(
                (root / "outputs" / "stage-validation.json").read_text(encoding="utf-8"))
            self.assertTrue(payload["matrix_issues"])
            self.assertTrue(
                any("cells=0" in item or "板块 cockpit" in item
                    for item in payload["matrix_issues"]),
                payload["matrix_issues"],
            )

    def test_unknown_stage_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit):
                cli.execute(cli.StageRun(_run(Path(tmp))), "board", {})


if __name__ == "__main__":
    unittest.main()
