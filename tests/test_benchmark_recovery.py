"""异常分类与恢复记录（T2）：分类、恢复决策、jsonl 落盘与 stage 收口接入。"""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from utils import benchmark_stage_cli as cli
from utils.benchmark_recovery import (
    RECOVERY_SCHEMA_VERSION,
    classify_failure,
    load_recovery,
    plan_recovery,
    record_recovery,
    summarize,
)
from utils.benchmark_stage_contract import contract_for


class ClassifyFailureTests(unittest.TestCase):
    def test_budget_text_is_budget_exceeded(self) -> None:
        self.assertEqual(
            classify_failure(error="板块 price 触发 token 上限（actual=160000, budget=150000）"),
            "budget_exceeded",
        )
        self.assertEqual(classify_failure(stopped_reason="BUDGET_TIME"), "budget_exceeded")

    def test_missing_upstream_is_not_found(self) -> None:
        self.assertEqual(
            classify_failure(error="缺上游产物：outputs/benchmark-report.md。请先跑对应阶段"),
            "not_found",
        )

    def test_contract_violation_is_gate_blocked(self) -> None:
        self.assertEqual(
            classify_failure(error="契约产物缺失：outputs/boards.json"), "gate_blocked"
        )
        self.assertEqual(
            classify_failure(error="验收未通过，详见 outputs/stage-validation.json"),
            "gate_blocked",
        )

    def test_harness_classifications_are_reused(self) -> None:
        self.assertEqual(classify_failure(classification="timeout"), "timeout")
        self.assertEqual(classify_failure(classification="upstream_error"), "upstream_error")
        self.assertEqual(classify_failure(classification="invalid_input"), "invalid_input")
        self.assertEqual(classify_failure(classification="empty"), "empty")

    def test_unknown_text_is_unknown_not_guessed(self) -> None:
        self.assertEqual(classify_failure(error="模型返回了看不懂的段落"), "unknown")
        self.assertEqual(classify_failure(), "unknown")


class PlanRecoveryTests(unittest.TestCase):
    def test_budget_never_retries(self) -> None:
        plan = plan_recovery("budget_exceeded", contract=contract_for("board:price"), attempt=0)
        self.assertEqual(plan["action"], "abort")
        self.assertEqual(plan["remaining_retries"], 0)
        self.assertFalse(plan["will_retry"])

    def test_timeout_retries_while_contract_allows(self) -> None:
        plan = plan_recovery("timeout", contract=contract_for("board:price"), attempt=0)
        self.assertEqual(plan["action"], "retry")
        self.assertEqual(plan["remaining_retries"], 2)

    def test_retry_exhausted_falls_back_to_contract_policy(self) -> None:
        plan = plan_recovery("timeout", contract=contract_for("board:price"), attempt=2)
        self.assertEqual(plan["action"], "isolate")
        self.assertEqual(plan["remaining_retries"], 0)

    def test_permission_requires_human(self) -> None:
        plan = plan_recovery("permission_denied", contract=contract_for("parse"), attempt=0)
        self.assertEqual(plan["action"], "human_intervention")

    def test_degrade_policy_is_partial(self) -> None:
        plan = plan_recovery("gate_blocked", contract=contract_for("report:02-结论先行"), attempt=0)
        self.assertEqual(plan["action"], "degrade")

    def test_abort_policy_stops(self) -> None:
        plan = plan_recovery("gate_blocked", contract=contract_for("validate"), attempt=0)
        self.assertEqual(plan["action"], "abort")


class RecoveryLogTests(unittest.TestCase):
    def test_record_appends_jsonl_with_required_fields(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "recovery.jsonl"
            first = record_recovery(
                path, run_id="run-1", stage="board:price", failure_class="timeout",
                reason="tool timeout", contract=contract_for("board:price"), attempt=0,
                outcome="retrying", checks=["将重跑 price 板块"],
            )
            record_recovery(
                path, run_id="run-1", stage="board:price", failure_class="budget_exceeded",
                reason="token 上限", contract=contract_for("board:price"), attempt=1,
                outcome="aborted", checks=[],
            )
            lines = path.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual(first["schema_version"], RECOVERY_SCHEMA_VERSION)
            self.assertEqual(first["failure_class"], "timeout")
            self.assertEqual(first["action"], "retry")
            self.assertEqual(first["attempt"], 0)
            self.assertEqual(first["remaining_retries"], 2)  # board 契约 retry_limit=2，attempt=0
            self.assertTrue(first["recorded_at"])
            records = load_recovery(path)
            self.assertEqual([item["failure_class"] for item in records],
                             ["timeout", "budget_exceeded"])

    def test_summarize_counts_classes_and_unresolved(self) -> None:
        records = [
            {"failure_class": "timeout", "action": "retry", "outcome": "retrying"},
            {"failure_class": "timeout", "action": "isolate", "outcome": "failed"},
            {"failure_class": "budget_exceeded", "action": "abort", "outcome": "aborted"},
        ]
        summary = summarize(records)
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["by_class"]["timeout"], 2)
        self.assertEqual(summary["by_class"]["budget_exceeded"], 1)
        self.assertEqual(summary["unresolved"], 2)

    def test_load_missing_file_returns_empty(self) -> None:
        with TemporaryDirectory() as tmp:
            self.assertEqual(load_recovery(Path(tmp) / "nope.jsonl"), [])


class StageCliFailureRecordingTests(unittest.TestCase):
    def test_failed_stage_writes_recovery_and_failure_class(self) -> None:
        with TemporaryDirectory() as tmp:
            runs = Path(tmp)
            run_dir = runs / "run-t2"
            (run_dir / "outputs").mkdir(parents=True)
            with mock.patch.object(cli, "RUNS_DIR", runs), \
                    mock.patch.object(cli, "_config", return_value={}):
                with self.assertRaises(SystemExit):
                    cli.main(["run", "--run", "run-t2", "--stage", "validate"])
            recovery_path = run_dir / "recovery.jsonl"
            self.assertTrue(recovery_path.is_file())
            records = load_recovery(recovery_path)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["stage"], "validate")
            self.assertEqual(records[0]["failure_class"], "not_found")
            self.assertEqual(records[0]["action"], "abort")
            state = json.loads((run_dir / "stage-state.json").read_text(encoding="utf-8"))
            entry = state["stages"]["validate"]
            self.assertEqual(entry["status"], "failed")
            self.assertEqual(entry["failure_class"], "not_found")
            self.assertEqual(entry["recovery_action"], "abort")


if __name__ == "__main__":
    unittest.main()
