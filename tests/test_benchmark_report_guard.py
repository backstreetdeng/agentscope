"""报告守卫、矩阵兜底与独立校验的回归测试（unittest）。"""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from utils.benchmark_report_builder import (
    AUTO_PARTS_REL,
    build_split_report_parts,
)
from utils.benchmark_report_guard import ReportProgressGuard
from utils.benchmark_timeouts import record_benchmark_validation
from utils.benchmark_validation import check_report_sections
from utils.report_parts import assemble_parts


class FakeClock:
    def __init__(self, value: float = 1000.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


class ReportProgressGuardTests(unittest.TestCase):
    def test_switches_after_no_progress_rounds(self):
        with TemporaryDirectory() as tmp:
            clock = FakeClock()
            guard = ReportProgressGuard(
                budget_seconds=600, parts_dir=Path(tmp) / "report-parts",
                no_progress_rounds=7, parts_deadline_ratio=0.4, clock=clock,
            )
            decisions = [guard.observe(round_no) for round_no in range(1, 8)]
            self.assertTrue(all(item is None for item in decisions[:6]))
            decision = decisions[6]
            self.assertIsNotNone(decision)
            self.assertEqual(decision.reason, "no_progress_rounds")
            self.assertEqual(decision.round, 7)
            self.assertEqual(decision.parts_count, 0)

    def test_progress_resets_the_counter(self):
        with TemporaryDirectory() as tmp:
            parts = Path(tmp) / "report-parts"
            clock = FakeClock()
            guard = ReportProgressGuard(
                budget_seconds=600, parts_dir=parts,
                no_progress_rounds=7, parts_deadline_ratio=0.9, clock=clock,
            )
            for round_no in range(1, 4):
                self.assertIsNone(guard.observe(round_no))
            parts.mkdir(parents=True, exist_ok=True)
            (parts / "01-结论先行.md").write_text("## 结论先行\n\n正文", encoding="utf-8")
            self.assertIsNone(guard.observe(3))
            for round_no in range(4, 10):
                self.assertIsNone(guard.observe(round_no))
            decision = guard.observe(10)
            self.assertIsNotNone(decision)
            self.assertEqual(decision.reason, "no_progress_rounds")
            self.assertEqual(guard.last_progress_round, 3)

    def test_switches_when_deadline_ratio_reached_without_parts(self):
        with TemporaryDirectory() as tmp:
            clock = FakeClock()
            guard = ReportProgressGuard(
                budget_seconds=100, parts_dir=Path(tmp) / "report-parts",
                no_progress_rounds=99, parts_deadline_ratio=0.4, clock=clock,
            )
            self.assertIsNone(guard.observe(1))
            # 时间到点还不够：必须同时满足「安静时长」宽限，避免把单轮生成当成卡死。
            clock.advance(65)
            decision = guard.observe(2)
            self.assertIsNotNone(decision)
            self.assertEqual(decision.reason, "parts_deadline_ratio")
            self.assertEqual(decision.elapsed_ms, 65000)

    def test_write_in_flight_defers_switch_one_round(self):
        with TemporaryDirectory() as tmp:
            clock = FakeClock()
            guard = ReportProgressGuard(
                budget_seconds=100, parts_dir=Path(tmp) / "report-parts",
                no_progress_rounds=99, parts_deadline_ratio=0.4, clock=clock,
            )
            clock.advance(65)
            # 预算已到点，但模型刚发出写操作、结果未回：不得切断。
            self.assertIsNone(guard.observe(1, writes_in_flight=True))
            decision = guard.observe(2, writes_in_flight=False)
            self.assertIsNotNone(decision)
            self.assertEqual(decision.reason, "parts_deadline_ratio")
            self.assertFalse(decision.writes_in_flight)
            self.assertEqual(decision.deferred_from_round, 1)

    def test_same_draft_stall_requires_quiet_writes(self):
        """草稿停滞判定：写操作在途时不得触发；写活动安静下来才允许收口。

        2026-12-05 修订（复盘 G1）：历史事故是第 7 轮、写操作在途时按 draft_stall
        切断、丢掉 5 个已写好的分章。新规则：writes_in_flight 一律延后判定；
        写活动安静（超过 progress_idle_seconds）且连续 draft_stall_rounds 轮
        草稿无变化，才允许按 draft_stall 切换。
        """
        with TemporaryDirectory() as tmp:
            working = Path(tmp) / "working"
            working.mkdir(parents=True, exist_ok=True)
            clock = FakeClock()
            guard = ReportProgressGuard(
                budget_seconds=600, parts_dir=working / "report-parts",
                progress_dir=working, no_progress_rounds=99,
                draft_stall_rounds=2, clock=clock,
            )
            # 草稿连续不变，但写操作在途：不得 STALL（延后）。
            self.assertIsNone(guard.observe(1, writes_in_flight=True, draft_text="草稿A"))
            (working / "matrix-part1.json").write_text("{}", encoding="utf-8")
            self.assertIsNone(guard.observe(2, writes_in_flight=True, draft_text="草稿A"))
            (working / "matrix-part2.json").write_text("{}", encoding="utf-8")
            self.assertIsNone(guard.observe(3, writes_in_flight=True, draft_text="草稿A"))
            # 写活动安静下来（默认宽限 60s）且草稿仍不变：允许 STALL 收口。
            clock.advance(61)
            decision = guard.observe(4, writes_in_flight=False, draft_text="草稿A")
            self.assertIsNotNone(decision)
            self.assertEqual(decision.reason, "draft_stall")

    def test_recent_write_activity_blocks_draft_stall(self):
        """刚完成写调用（60s 内）不得按草稿停滞切断：两次长写之间的间隔是正常的。"""
        with TemporaryDirectory() as tmp:
            clock = FakeClock()
            guard = ReportProgressGuard(
                budget_seconds=600, parts_dir=Path(tmp) / "report-parts",
                no_progress_rounds=99, draft_stall_rounds=2, clock=clock,
            )
            self.assertIsNone(guard.observe(1, draft_text="草稿A"))
            clock.advance(5)
            self.assertIsNone(guard.observe(2, draft_text="草稿A"))
            clock.advance(5)
            # 草稿连续 3 轮不变，但距上次写入只有 10s：不得切换。
            self.assertIsNone(guard.observe(3, draft_text="草稿A"))
            clock.advance(80)
            decision = guard.observe(4, draft_text="草稿A")
            self.assertIsNotNone(decision)
            self.assertEqual(decision.reason, "draft_stall")

    def test_matrix_shard_writes_count_as_progress(self):
        """模型先写矩阵分片、再合并：分片写入必须重置「无进展」窗口。"""
        with TemporaryDirectory() as tmp:
            working = Path(tmp) / "working"
            working.mkdir(parents=True, exist_ok=True)
            clock = FakeClock()
            guard = ReportProgressGuard(
                budget_seconds=600, parts_dir=working / "report-parts",
                progress_dir=working,
                no_progress_rounds=99, parts_deadline_ratio=0.45, clock=clock,
            )
            clock.advance(100)
            (working / "matrix-part1.json").write_text("{}", encoding="utf-8")
            self.assertIsNone(guard.observe(10))
            clock.advance(150)
            (working / "matrix-part2.json").write_text("{}", encoding="utf-8")
            self.assertIsNone(guard.observe(20))
            clock.advance(20)
            (working / "merge_matrix.txt").write_text("print(1)", encoding="utf-8")
            self.assertIsNone(guard.observe(21))
            # 分片写完后又安静超过宽限，才允许按时间切换。
            clock.advance(20)
            self.assertIsNone(guard.observe(22))
            clock.advance(70)
            decision = guard.observe(23)
            self.assertIsNotNone(decision)
            self.assertEqual(decision.reason, "parts_deadline_ratio")

    def test_write_activity_defers_deadline_switch(self):
        with TemporaryDirectory() as tmp:
            clock = FakeClock()
            guard = ReportProgressGuard(
                budget_seconds=100, parts_dir=Path(tmp) / "report-parts",
                no_progress_rounds=99, parts_deadline_ratio=0.4, clock=clock,
            )
            clock.advance(70)
            # 预算到点，但本轮仍有写入型工具在跑：不得按「无进展」切断。
            self.assertIsNone(guard.observe(2, write_activity_at=clock.value - 3))
            clock.advance(70)
            decision = guard.observe(3)
            self.assertIsNotNone(decision)
            self.assertEqual(decision.reason, "parts_deadline_ratio")

    def test_read_only_calls_do_not_reset_progress(self):
        """只读调用不传 write_activity_at：只读空转必须能在阈值处触发切换。"""
        with TemporaryDirectory() as tmp:
            clock = FakeClock()
            guard = ReportProgressGuard(
                budget_seconds=600, parts_dir=Path(tmp) / "report-parts",
                no_progress_rounds=16, parts_deadline_ratio=0.9, clock=clock,
            )
            for round_no in range(1, 16):
                clock.advance(10)
                # 模拟 workspace_list / skill_package_inspect 等只读调用：
                # 调用方不会把它们的活跃时间当作写入进度传入。
                self.assertIsNone(guard.observe(round_no))
            clock.advance(10)
            decision = guard.observe(16)
            self.assertIsNotNone(decision)
            self.assertEqual(decision.reason, "no_progress_rounds")
            self.assertEqual(decision.round, 16)

    def test_default_threshold_within_expected_range(self):
        from utils.benchmark_report_guard import DEFAULT_NO_PROGRESS_ROUNDS

        self.assertGreaterEqual(DEFAULT_NO_PROGRESS_ROUNDS, 12)
        self.assertLessEqual(DEFAULT_NO_PROGRESS_ROUNDS, 16)

    def test_write_tool_classification(self):
        from utils.benchmark_report_guard import is_write_tool

        self.assertTrue(is_write_tool("workspace_write_text"))
        self.assertTrue(is_write_tool("skill_run_script"))
        self.assertTrue(is_write_tool("mcp__workspace_write_text"))
        # 只读调用不计入进度
        self.assertFalse(is_write_tool("workspace_list"))
        self.assertFalse(is_write_tool("skill_package_inspect"))
        self.assertFalse(is_write_tool("workspace_read_text"))

    def test_parts_written_after_defer_do_not_trigger_switch(self):
        with TemporaryDirectory() as tmp:
            parts = Path(tmp) / "report-parts"
            clock = FakeClock()
            guard = ReportProgressGuard(
                budget_seconds=100, parts_dir=parts,
                no_progress_rounds=99, parts_deadline_ratio=0.4, clock=clock,
            )
            clock.advance(50)
            self.assertIsNone(guard.observe(1, writes_in_flight=True))
            parts.mkdir(parents=True, exist_ok=True)
            (parts / "01-结论先行.md").write_text("## 结论先行\n\n正文", encoding="utf-8")
            self.assertIsNone(guard.observe(2, writes_in_flight=False))

    def test_deterministic_chapters_are_assemblable_after_switch(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            built = build_split_report_parts(
                root, {"target": "测试车型", "competitors": []}, fallback_events=[],
            )
            self.assertTrue(built.get("passed"))
            self.assertGreaterEqual(int(built.get("chapters") or 0), 5)
            assembled = assemble_parts(
                root, "outputs/benchmark-report.md", parts_rel=AUTO_PARTS_REL,
            )
            self.assertTrue(assembled.get("passed"))
            report = (root / "outputs" / "benchmark-report.md").read_text(encoding="utf-8")
            self.assertIn("参考来源", report)


class _FakeRunContext:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.run_id = "run-test"
        self.outputs_dir = root / "outputs"
        self.working_dir = root / "working"
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        self.working_dir.mkdir(parents=True, exist_ok=True)
        self.artifacts = []
        self._state = {"validation": {"status": "pending", "checks": []}}

    def workspace_path(self, relative: str, must_exist: bool = False) -> Path:
        path = self.root / relative
        if must_exist and not path.is_file():
            raise FileNotFoundError(str(path))
        return path

    def register_artifact(self, path, kind: str) -> None:
        self.artifacts.append((str(path), kind))

    def load_state(self) -> dict:
        return json.loads(json.dumps(self._state))

    def save_state(self, state: dict) -> None:
        self._state = state

    def checkpoint(self, *_args, **_kwargs) -> None:
        return None


def _cells_fixture() -> list[dict]:
    rows = []
    for model, range_value, battery, mass in (
        ("测试车型 2026款 长续航版", 600, 80, 2000),
        ("竞品A 2026款 尊享版", 550, 70, 2100),
    ):
        for dimension, value, unit in (
            ("CLTC纯电续航", range_value, "km"),
            ("电池能量", battery, "kWh"),
            ("整备质量", mass, "kg"),
        ):
            rows.append({
                "model": model,
                "trim": model,
                "dimension": dimension,
                "value": value,
                "unit": unit,
                "status": "confirmed",
                "receipt_id": "RCPT-001",
                "as_of": "2026-11",
                "source_tier": "P0",
                "evidence_origin": "miit",
                "note": "库内数据",
            })
    return rows


class MatrixFallbackTests(unittest.TestCase):
    def test_matrix_missing_rebuilt_from_cells_and_assembled(self):
        from app import assemble_benchmark_report

        with TemporaryDirectory() as tmp:
            context = _FakeRunContext(Path(tmp))
            (context.working_dir / "cells.json").write_text(
                json.dumps(_cells_fixture(), ensure_ascii=False), encoding="utf-8",
            )
            dag = {"target": "测试车型", "competitors": ["竞品A"], "evidence": []}
            text, result = assemble_benchmark_report(
                context, "", dag_result=dag, tool_events=[], force_deterministic=True,
            )
            matrix_path = context.outputs_dir / "benchmark-matrix.json"
            report_path = context.outputs_dir / "benchmark-report.md"
            self.assertTrue(matrix_path.is_file())
            matrix = json.loads(matrix_path.read_text(encoding="utf-8-sig"))
            # 6 个原始格 + 三章补齐：每车型月销量、口碑各 1 格（无库内数据时标 na）。
            self.assertEqual(len(matrix.get("cells") or []), 10)
            self.assertTrue(report_path.is_file())
            self.assertIn("测试车型", text)
            self.assertEqual(result.get("source"), "matrix-chapters")
            self.assertTrue(check_report_sections(text).get("passed"))

    def test_matrix_missing_rebuilt_from_working_shards(self):
        """模型把矩阵写成 part1（元数据）+ part2（cells）：兜底必须合并落盘。"""
        from app import assemble_benchmark_report

        with TemporaryDirectory() as tmp:
            context = _FakeRunContext(Path(tmp))
            target = "测试车型 2026款 长续航版"
            competitor = "竞品A 2026款 尊享版"
            part1 = {
                "run_id": "run-test",
                "target_model": target,
                "generated_at": "2026-12-04T03:00:00+08:00",
                "dimensions": [
                    {"name": "CLTC纯电续航", "category": "hard_spec", "anchor": "P0", "level": "trim"},
                    {"name": "电池能量", "category": "hard_spec", "anchor": "P0", "level": "trim"},
                    {"name": "整备质量", "category": "hard_spec", "anchor": "P0", "level": "trim"},
                    {"name": "指导价", "category": "market", "anchor": "P1", "level": "model"},
                ],
                "models": [
                    {"name": target, "is_target": True, "pool_evidence": ["RCPT-001"]},
                    {"name": competitor, "is_target": False, "pool_evidence": ["RCPT-001"]},
                ],
                "trim_selection": {"rule": "full_table", "note": "主表全列款型"},
            }
            cells = _cells_fixture()
            (context.working_dir / "matrix-main.json").write_text(
                json.dumps(part1, ensure_ascii=False), encoding="utf-8",
            )
            (context.working_dir / "matrix-cells1.json").write_text(
                json.dumps({"cells": cells[:3]}, ensure_ascii=False), encoding="utf-8",
            )
            # 生产轨迹里第二段用了非标键 cells2，兜底必须一并汇总。
            (context.working_dir / "matrix-cells2.json").write_text(
                json.dumps({"cells2": cells[3:]}, ensure_ascii=False), encoding="utf-8",
            )
            dag = {"target": "测试车型", "competitors": ["竞品A"], "evidence": []}
            text, result = assemble_benchmark_report(
                context, "", dag_result=dag, tool_events=[], force_deterministic=True,
            )
            matrix_path = context.outputs_dir / "benchmark-matrix.json"
            self.assertTrue(matrix_path.is_file())
            matrix = json.loads(matrix_path.read_text(encoding="utf-8-sig"))
            self.assertEqual(len(matrix.get("cells") or []), 10)
            # 原 4 维 + 三章补齐新增 轴距/悬架形式/月销量/口碑 4 维。
            self.assertEqual(len(matrix.get("dimensions") or []), 8)
            self.assertEqual(result.get("matrix_build", {}).get("source"), "matrix-parts")
            self.assertIn("参考来源", text)
            self.assertIn("检索链路缺陷", text)

    def test_matrix_rebuilt_from_text_fragments(self):
        """模型把同一个 JSON 切成 matrix-part1/2/3.txt：拼接后必须能落盘。"""
        from app import assemble_benchmark_report

        with TemporaryDirectory() as tmp:
            context = _FakeRunContext(Path(tmp))
            full = {
                "run_id": "run-test",
                "target_model": "测试车型 2026款 长续航版",
                "generated_at": "2026-12-04T03:00:00+08:00",
                "dimensions": [
                    {"name": "CLTC纯电续航", "category": "hard_spec", "anchor": "P0", "level": "trim"},
                    {"name": "电池能量", "category": "hard_spec", "anchor": "P0", "level": "trim"},
                    {"name": "整备质量", "category": "hard_spec", "anchor": "P0", "level": "trim"},
                    {"name": "指导价", "category": "market", "anchor": "P1", "level": "model"},
                ],
                "models": [
                    {"name": "测试车型 2026款 长续航版", "is_target": True, "pool_evidence": ["RCPT-001"]},
                    {"name": "竞品A 2026款 尊享版", "is_target": False, "pool_evidence": ["RCPT-001"]},
                ],
                "trim_selection": {"rule": "full_table", "note": "主表全列款型"},
                "cells": _cells_fixture(),
                "so_what": [],
                "gaps": [],
            }
            text = json.dumps(full, ensure_ascii=False, indent=2)
            third = len(text) // 3
            for index, chunk in enumerate((text[:third], text[third:2 * third], text[2 * third:]), 1):
                (context.working_dir / f"matrix-part{index}.txt").write_text(chunk, encoding="utf-8")
            dag = {"target": "测试车型", "competitors": ["竞品A"], "evidence": []}
            _, result = assemble_benchmark_report(
                context, "", dag_result=dag, tool_events=[], force_deterministic=True,
            )
            matrix = json.loads(
                (context.outputs_dir / "benchmark-matrix.json").read_text(encoding="utf-8-sig")
            )
            self.assertEqual(len(matrix.get("cells") or []), 10)
            self.assertEqual(result.get("matrix_build", {}).get("source"), "matrix-parts-joined")

    def test_minimal_report_written_when_matrix_and_cells_missing(self):
        from app import assemble_benchmark_report

        with TemporaryDirectory() as tmp:
            context = _FakeRunContext(Path(tmp))
            dag = {"target": "测试车型", "competitors": ["竞品A"], "evidence": []}
            text, result = assemble_benchmark_report(
                context, "", dag_result=dag, tool_events=[], force_deterministic=True,
            )
            report_path = context.outputs_dir / "benchmark-report.md"
            self.assertTrue(report_path.is_file())
            self.assertIn("数据缺口", text)
            # 无矩阵也要按目标车生成带章节的部分报告，不再只落最小占位。
            self.assertEqual(result.get("source"), "matrix-chapters")


class ValidationTerminalTests(unittest.TestCase):
    def test_failed_validation_is_terminal_with_check_details(self):
        with TemporaryDirectory() as tmp:
            context = _FakeRunContext(Path(tmp))
            report_check = {
                "passed": False,
                "matrix_failures": ["矩阵缺少非空 cells 数组"],
                "sections": {"passed": False, "missing": ["04 分维度判读"], "empty": []},
                "sales_labels": {"passed": True, "issues": []},
                "depth": {"passed": False, "failures": ["章节数不足 0<5"]},
                "chain_failures": [],
                "conclusions": {"checked": 0, "passed": 0, "items": []},
                "coverage_failures": [],
                "assembly_defects": [],
            }
            validation = record_benchmark_validation(context, report_check)
            self.assertEqual(validation["status"], "failed")
            self.assertNotEqual(validation["status"], "pending")
            self.assertGreaterEqual(len(validation["checks"]), 3)
            self.assertTrue(all(item.get("detail") for item in validation["checks"]))
            self.assertEqual(context._state["validation"]["status"], "failed")

    def test_passed_validation_is_terminal(self):
        with TemporaryDirectory() as tmp:
            context = _FakeRunContext(Path(tmp))
            validation = record_benchmark_validation(context, {
                "passed": True, "matrix_failures": [],
                "sections": {"passed": True, "missing": [], "empty": []},
                "sales_labels": {"passed": True, "issues": []},
                "depth": {"passed": True, "failures": []},
                "chain_failures": [],
                "conclusions": {"checked": 1, "passed": 1, "items": []},
                "coverage_failures": [], "assembly_defects": [],
            })
            self.assertEqual(validation["status"], "passed")


class ArtifactReadySuppressesStallTests(unittest.TestCase):
    """P0：报告正文已落盘 outputs 时，后续 task 更新/校验轮不得按无写入切断。"""

    def _guard(self, tmp: str, clock: FakeClock) -> ReportProgressGuard:
        return ReportProgressGuard(
            budget_seconds=600, parts_dir=Path(tmp) / "report-parts",
            no_progress_rounds=2, parts_deadline_ratio=0.9,
            draft_stall_rounds=99, progress_idle_seconds=0, clock=clock,
        )

    def test_stall_still_fires_without_artifact(self):
        with TemporaryDirectory() as tmp:
            clock = FakeClock()
            guard = self._guard(tmp, clock)
            draft = "短稿" * 120
            self.assertIsNone(guard.observe(1, draft_text=draft))
            clock.value += 1
            self.assertIsNone(guard.observe(2, draft_text=draft))
            clock.value += 1
            decision = guard.observe(3, draft_text=draft)
            self.assertIsNotNone(decision)
            self.assertEqual(decision.reason, "no_progress_rounds")

    def test_artifact_ready_keeps_running(self):
        with TemporaryDirectory() as tmp:
            clock = FakeClock()
            guard = self._guard(tmp, clock)
            draft = "短稿" * 120
            self.assertIsNone(guard.observe(1, draft_text=draft))
            clock.value += 1
            self.assertIsNone(guard.observe(2, draft_text=draft))
            clock.value += 1
            # outputs/benchmark-report.md 已写入 22KB 正文：不得误判无写入。
            self.assertIsNone(guard.observe(3, draft_text=draft, artifact_ready=True))
            clock.value += 1
            self.assertIsNone(guard.observe(4, draft_text=draft, artifact_ready=True))


class GateBeforeSanitizeTests(unittest.TestCase):
    """P0-1：结论门禁必须在回执号清洗前跑，否则带证据的结论会被误判。"""

    def _matrix(self) -> dict:
        return {
            "target": "测试车型",
            "models": [
                {"name": "测试车型", "is_target": True},
                {"name": "竞品A"},
            ],
            "cells": [{
                "model": "测试车型", "trim": "测试车型",
                "dimension": "CLTC纯电续航", "value": "600", "unit": "km",
                "status": "confirmed", "receipt_id": "DAG-EV-001",
            }],
            "evidence": [{
                "id": "DAG-EV-001", "verdict": "supported",
                "provenance_verified": True, "source_kind": "structured",
            }],
            "so_what": [],
        }

    def test_conclusion_passes_before_sanitize_and_fails_after(self):
        from utils.benchmark_report_builder import _sanitize_report_text
        from utils.benchmark_validation import check_report_conclusions

        report = (
            "## 结论先行\n\n"
            "- 测试车型 CLTC纯电续航 600km，领先竞品A，值得主推（DAG-EV-001）。\n"
        )
        raw = check_report_conclusions(report, self._matrix())
        self.assertGreaterEqual(raw["checked"], 1)
        self.assertEqual(raw["passed"], raw["checked"], raw["items"])

        # 复现历史事故：先清洗会把回执号换成「参考来源」，门禁随即判缺证据。
        cleaned = check_report_conclusions(_sanitize_report_text(report), self._matrix())
        self.assertEqual(cleaned["passed"], 0)
        self.assertIn("缺少证据引用", " ".join(cleaned["items"][0]["issues"]))


class ModelPartsMergeTests(unittest.TestCase):
    """P0-2：模型稿与确定性稿按章号+主题别名合并，不能整份重复拼接。"""

    def test_merge_by_topic_alias_model_wins_and_conflict_recorded(self):
        from app import _merge_model_parts_into_auto

        filler = "本段用于满足最小正文长度，说明该章节的核心判断、证据口径与适用边界。" * 4
        with TemporaryDirectory() as tmp:
            context = _FakeRunContext(Path(tmp))
            auto_dir = context.working_dir / "report-parts-auto"
            model_dir = context.working_dir / "report-parts"
            auto_dir.mkdir(parents=True)
            model_dir.mkdir(parents=True)
            (auto_dir / "01-结论先行.md").write_text(
                f"## 结论先行\n\nAUTO-CONCLUSION\n\n{filler}", encoding="utf-8",
            )
            (auto_dir / "04-价格与权益.md").write_text(
                f"## 价格与权益\n\nAUTO-PRICE\n\n{filler}", encoding="utf-8",
            )
            (auto_dir / "16-数据缺口.md").write_text(
                f"## 数据缺口\n\nAUTO-GAP\n\n{filler}", encoding="utf-8",
            )
            # 模型稿编号与确定性稿不同，但主题相同 → 必须覆盖而不是追加。
            (model_dir / "02-结论先行.md").write_text(
                f"## 02 结论先行\n\nMODEL-CONCLUSION\n\n{filler}", encoding="utf-8",
            )
            (model_dir / "02b-核心结论.md").write_text(
                f"## 02b 核心结论\n\nMODEL-CONCLUSION-DUPLICATE\n\n{filler}", encoding="utf-8",
            )
            (model_dir / "04-价格与版本阶梯.md").write_text(
                f"## 04 价格与版本阶梯\n\nMODEL-PRICE\n\n{filler}", encoding="utf-8",
            )
            (model_dir / "01-摘要.md").write_text(
                f"## 01 摘要\n\nMODEL-SUMMARY\n\n{filler}", encoding="utf-8",
            )
            # 回归：标题里的“影响结论强度”不能把数据缺口章误映射到结论先行。
            (model_dir / "12-数据缺口.md").write_text(
                "## 12.1 硬约束板块缺口（影响结论强度，不拦截交付）\n\n"
                f"MODEL-GAP\n\n{filler}", encoding="utf-8",
            )

            info = _merge_model_parts_into_auto(context, auto_dir)
            merged = context.working_dir / "report-parts-final"
            conclusion = (merged / "01-结论先行.md").read_text(encoding="utf-8")
            price = (merged / "04-价格与权益.md").read_text(encoding="utf-8")
            self.assertIn("MODEL-CONCLUSION", conclusion)
            self.assertNotIn("AUTO-CONCLUSION", conclusion)
            self.assertIn("MODEL-PRICE", price)
            self.assertNotIn("AUTO-PRICE", price)
            gap = (merged / "16-数据缺口.md").read_text(encoding="utf-8")
            self.assertIn("MODEL-GAP", gap)
            self.assertNotIn("AUTO-GAP", gap)
            # 两份报告不能整份拼在一起：章节数 = 确定性 3 章 + 1 个独立摘要补充。
            self.assertEqual(len(list(merged.glob("*.md"))), 4)
            extras = list(merged.glob("00-模型补充-*.md"))
            self.assertEqual(len(extras), 1)
            self.assertIn("摘要", extras[0].name)
            # 两个模型章映射到同一确定性章：保留章号靠前者，冲突留痕。
            self.assertEqual(len(info.get("conflicts") or []), 1)
            self.assertEqual(info["conflicts"][0]["kept"], "02 结论先行")


class MatrixDagBindingTests(unittest.TestCase):
    """P0-4：DAG 回执按 (车型, 维度) 绑定，实体不命中该车型的不得串绑。"""

    def test_cross_model_and_cross_dimension_receipts_are_rejected(self):
        from app import _augment_benchmark_matrix_from_dag

        quote = "百公里电耗 11.9 kWh/100km"
        matrix = {
            "target": "车型A",
            "models": [{"name": "车型A", "is_target": True}, {"name": "车型B"}],
            "cells": [],
            "evidence": [],
        }
        dag = {
            "target": "车型A",
            "evidence": [{
                "id": "DAG-EV-955", "entities": ["车型B"],
                "dimension": "百公里电耗", "quote": quote,
                "summary": quote, "verdict": "supported",
                "provenance_verified": True, "source_kind": "structured",
                "url_or_record_id": "miit:B",
            }],
            "evidence_packs": {
                "车型A": {
                    "research_object": "车型A",
                    "facts": [{
                        "metric": "百公里电耗", "value": "11.9", "quote": quote,
                        "claim": quote, "relevance": "有效证据",
                    }],
                },
                "车型B": {
                    "research_object": "车型B",
                    "facts": [{
                        "metric": "百公里电耗", "value": "11.9", "quote": quote,
                        "claim": quote, "relevance": "有效证据",
                    }],
                },
            },
        }
        self.assertTrue(_augment_benchmark_matrix_from_dag(matrix, dag))
        cells = {(cell["model"], cell["dimension"]): cell for cell in matrix["cells"]}
        self.assertIn(("车型B", "百公里电耗"), cells)
        # 关键回归：车型A 的事实引用同一句 quote，但回执实体是车型B，必须拒绝。
        self.assertNotIn(("车型A", "百公里电耗"), cells)
        self.assertIn("DAG-EV-955", cells[("车型B", "百公里电耗")]["receipt_id"])


class MatrixCellNormalizeTests(unittest.TestCase):
    """失败节点/无回执格必须 na；gaps 对象必须在写入前转成字符串。"""

    def test_failed_node_and_missing_receipt_cells_become_na(self):
        from app import _normalize_matrix_cells, _prewrite_matrix_errors

        matrix = {
            "run_id": "test-run",
            "target_model": "A",
            "generated_at": "2026-12-07T00:00:00+08:00",
            "models": [
                {"name": "A", "is_target": True, "pool_evidence": []},
                {"name": "B", "is_target": False, "pool_evidence": []},
                {"name": "C", "is_target": False, "pool_evidence": []},
            ],
            "dimensions": [
                {"name": name, "category": "config", "anchor": "P0"}
                for name in ["价格", "悬架形式", "policy", "尺寸", "三电", "智驾"]
            ],
            "gaps": [{
                "gap": "缺后悬架", "dimension": "chassis",
                "impact": "high", "next_step": "补 P0",
            }],
            "evidence": [
                {"id": "DAG-EV-1", "node_id": "R008"},
                {"id": "DAG-EV-2", "node_id": "R001",
                 "summary": "前麦弗逊式独立悬架"},
            ],
            "cells": [
                {
                    "model": "A", "dimension": "价格", "value": "10万",
                    "status": "confirmed", "source": "DAG-EV-1",
                    "receipt_id": "DAG-EV-1", "date": "2026-11",
                    "source_tier": "P0", "unit": "万元",
                    "source_type": "structured", "missing_reason": "",
                },
                {
                    "model": "B", "dimension": "悬架形式",
                    "value": "前麦弗逊式独立悬架。后悬架形式 P0 未取到",
                    "status": "confirmed", "receipt_id": "DAG-EV-2",
                    "date": "2026-11",
                    "source_tier": "P0", "unit": "",
                    "source_type": "structured", "missing_reason": "",
                },
                {
                    "model": "C", "dimension": "价格", "value": "20万",
                    "status": "confirmed",
                    "source_tier": "missing", "unit": "万元",
                    "source_type": "missing", "missing_reason": "无回执",
                },
                {"model": "D", "dimension": "policy", "value": "", "status": "na",
                 "source_tier": "missing", "unit": "",
                 "source_type": "missing", "missing_reason": "不适用"},
            ],
        }
        _normalize_matrix_cells(matrix, {"R008"})
        first, second, third, fourth = matrix["cells"]
        self.assertEqual(first["status"], "na")
        self.assertEqual(first["value"], "")
        self.assertIn("所属节点 failed", first["note"])
        self.assertEqual(third["status"], "na")
        self.assertEqual(third["value"], "")
        self.assertIn("按 na 处理", third["note"])
        self.assertEqual(second["status"], "single_source")
        self.assertEqual(second["value"], "前麦弗逊式独立悬架")
        self.assertEqual(second["as_of"], "2026-11")
        self.assertIn("receipt_id", fourth)
        self.assertIsInstance(matrix["gaps"][0], str)
        self.assertEqual(_prewrite_matrix_errors(matrix), [])

    def _skeleton(self):
        return {
            "contract_version": "mkt001-v1",
            "run_id": "test-run",
            "target_model": "A",
            "generated_at": "2026-12-10T00:00:00+08:00",
            "models": [
                {"name": "A", "is_target": True, "pool_evidence": []},
                {"name": "B", "is_target": False, "pool_evidence": []},
            ],
            "dimensions": [
                {"name": name, "category": "config", "anchor": "P0"}
                for name in ["CLTC纯电续航", "整备质量", "百公里电耗", "电池能量"]
            ],
            "gaps": [],
            "evidence": [],
            "cells": [],
        }

    def test_contract_fields_filled_from_ledger_receipt(self):
        from app import _normalize_matrix_cells, _prewrite_matrix_errors

        matrix = self._skeleton()
        matrix["evidence"].append({
            "id": "DAG-EV-700", "source_kind": "structured",
            "source_name": "miit_get_model_detail",
            "summary": "A CLTC纯电续航里程(km) 640",
            "verdict": "supported", "provenance_verified": True,
        })
        matrix["cells"].append({
            "model": "A", "dimension": "CLTC纯电续航", "value": "640",
            "unit": "km", "status": "single_source",
            "receipt_id": "DAG-EV-700", "as_of": "2026-11",
        })
        _normalize_matrix_cells(matrix)
        cell = matrix["cells"][0]
        self.assertEqual(cell["source_tier"], "P0")
        self.assertEqual(cell["source_type"], "structured")
        self.assertEqual(cell["missing_reason"], "")
        self.assertEqual(_prewrite_matrix_errors(matrix), [])

    def test_receipt_not_in_ledger_is_na_not_p0(self):
        from app import _normalize_matrix_cells, _prewrite_matrix_errors

        matrix = self._skeleton()
        matrix["cells"].append({
            "model": "A", "dimension": "电池能量", "value": "63.7",
            "unit": "kWh", "status": "single_source",
            "receipt_id": "PRICE-20261129", "as_of": "2026-11",
        })
        _normalize_matrix_cells(matrix)
        cell = matrix["cells"][0]
        self.assertEqual(cell["status"], "na")
        self.assertEqual(cell["value"], "")
        self.assertEqual(cell["source_tier"], "missing")
        self.assertEqual(cell["source_type"], "missing")
        self.assertIn("证据台账", cell["missing_reason"])
        self.assertEqual(_prewrite_matrix_errors(matrix), [])

    def test_mixed_structure_cells_all_filled(self):
        from app import _normalize_matrix_cells, _prewrite_matrix_errors

        matrix = self._skeleton()
        matrix["evidence"].append({
            "id": "DAG-EV-701", "source_kind": "structured",
            "source_name": "miit_get_model_detail", "summary": "A 整备质量 1895",
            "verdict": "supported", "provenance_verified": True,
        })
        matrix["cells"] = [
            {
                "model": "A", "dimension": "整备质量", "value": "1895", "unit": "kg",
                "status": "single_source", "receipt_id": "DAG-EV-701",
                "as_of": "2026-11", "source_tier": "P0",
                "source_type": "structured", "missing_reason": "",
            },
            {
                "model": "B", "dimension": "整备质量", "value": "1920", "unit": "kg",
                "status": "single_source", "receipt_id": "DAG-EV-701",
                "as_of": "2026-11",
            },
            {
                "model": "A", "dimension": "百公里电耗", "value": "", "unit": "",
                "status": "na", "receipt_id": "",
            },
        ]
        _normalize_matrix_cells(matrix)
        for cell in matrix["cells"]:
            self.assertIn("source_tier", cell)
            self.assertIn("source_type", cell)
            self.assertIn("missing_reason", cell)
            self.assertTrue(str(cell["source_tier"]).strip())
            self.assertTrue(str(cell["source_type"]).strip())
        self.assertEqual(matrix["cells"][2]["source_tier"], "missing")
        self.assertEqual(matrix["cells"][2]["source_type"], "missing")
        self.assertTrue(matrix["cells"][2]["missing_reason"])
        self.assertEqual(_prewrite_matrix_errors(matrix), [])

    def test_no_receipt_never_upgraded_to_p0(self):
        from app import _normalize_matrix_cells

        matrix = self._skeleton()
        matrix["cells"].append({
            "model": "A", "dimension": "CLTC纯电续航", "value": "640",
            "unit": "km", "status": "confirmed", "as_of": "2026-11",
        })
        _normalize_matrix_cells(matrix)
        cell = matrix["cells"][0]
        self.assertEqual(cell["status"], "na")
        self.assertEqual(cell["source_tier"], "missing")
        self.assertNotEqual(cell["source_tier"], "P0")

    def test_price_enrich_cells_carry_contract_fields(self):
        from unittest.mock import patch

        from utils.benchmark_chapter_enrich import enrich_price_from_price_service
        from utils.benchmark_validation import validate_cells

        matrix = {
            "models": [{"name": "A", "is_target": True}],
            "dimensions": [],
            "cells": [],
            "evidence": [],
        }
        record = {
            "model_name": "A", "monitor_date": "2026-11-29",
            "original_msrp": "10.99", "current_msrp": "10.49",
            "source_url": "https://example.com/price",
        }
        with patch("utils.benchmark_chapter_enrich._price_service_fetch", return_value=[record]):
            info = enrich_price_from_price_service(matrix)
        self.assertGreaterEqual(info["cells_added"], 1)
        for cell in matrix["cells"]:
            self.assertEqual(cell["source_tier"], "P2")
            self.assertEqual(cell["source_type"], "online")
            self.assertIn("missing_reason", cell)
        self.assertEqual(
            [item for item in validate_cells(matrix) if "缺少契约字段" in item], []
        )

    def test_backfill_fills_post_normalize_cells_from_ledger(self):
        from app import _backfill_missing_contract_fields

        matrix = {
            "evidence": [{"id": "PRICE-20261129", "tier": "P2", "source_kind": "web"}],
            "cells": [{
                "model": "A", "dimension": "价格权益", "value": "优惠1万",
                "unit": "万元", "status": "single_source",
                "receipt_id": "PRICE-20261129", "as_of": "2026-11-29",
            }],
        }
        changed = _backfill_missing_contract_fields(matrix)
        cell = matrix["cells"][0]
        self.assertEqual(changed, 2)
        self.assertEqual(cell["value"], "优惠1万")
        self.assertEqual(cell["source_tier"], "P2")
        self.assertEqual(cell["source_type"], "online")
        self.assertEqual(cell["missing_reason"], "")

    def test_price_fallback_cell_without_ledger_keeps_value_at_p2(self):
        from app import _normalize_matrix_cells

        matrix = self._skeleton()
        matrix["cells"].append({
            "model": "A", "dimension": "价格权益", "value": "优惠1万",
            "unit": "万元", "status": "single_source",
            "receipt_id": "PRICE-20261129", "as_of": "2026-11-29",
            "evidence_origin": "p2_fallback",
            "downgrade_reason": "时效价格/权益按云端价格权益监测台账 P2 降级记录",
            "source_url": "https://example.com/price",
        })
        _normalize_matrix_cells(matrix)
        cell = matrix["cells"][0]
        self.assertEqual(cell["value"], "优惠1万")
        self.assertEqual(cell["status"], "single_source")
        self.assertEqual(cell["source_tier"], "P2")
        self.assertEqual(cell["source_type"], "online")

    def test_backfill_unknown_receipt_downgrades_not_upgrades(self):
        from app import _backfill_missing_contract_fields

        matrix = {
            "evidence": [],
            "cells": [{
                "model": "A", "dimension": "价格权益", "value": "优惠1万",
                "unit": "万元", "status": "single_source",
                "receipt_id": "PRICE-UNKNOWN", "as_of": "2026-11-29",
            }],
        }
        _backfill_missing_contract_fields(matrix)
        cell = matrix["cells"][0]
        self.assertEqual(cell["status"], "na")
        self.assertEqual(cell["source_tier"], "missing")
        self.assertNotEqual(cell["source_tier"], "P0")


if __name__ == "__main__":
    unittest.main()
