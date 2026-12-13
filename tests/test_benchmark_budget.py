"""预算/超时/重试/人工介入记录（T4）：聚合与落盘，全部离线。"""
from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from utils import benchmark_stage_cli as cli
from utils.benchmark_budget import (
    BUDGET_SCHEMA_VERSION,
    aggregate_budget,
    load_interventions,
    record_intervention,
    summarize_budget,
    write_budget,
)


def _state(stages: dict) -> dict:
    return {"stages": stages}


class AggregateTests(unittest.TestCase):
    def test_tokens_and_budget_per_stage(self) -> None:
        state = _state({
            "parse": {"status": "completed", "tokens_in": 100, "tokens_out": 50},
            "board:price": {"status": "failed", "actual_tokens": 160000,
                            "failure_class": "timeout", "recovery_action": "retry"},
        })
        budget = aggregate_budget(state, run_id="run-1")
        self.assertEqual(budget["schema_version"], BUDGET_SCHEMA_VERSION)
        self.assertEqual(budget["total_tokens"], 160150)
        price = next(item for item in budget["stages"] if item["stage"] == "board:price")
        self.assertEqual(price["token_budget"], 150000)
        self.assertTrue(price["over_budget"])
        self.assertEqual(price["failure_class"], "timeout")
        self.assertTrue(price["retried"])
        parse = next(item for item in budget["stages"] if item["stage"] == "parse")
        self.assertFalse(parse["over_budget"])

    def test_unknown_stage_is_kept_without_budget(self) -> None:
        state = _state({"custom-step": {"status": "completed", "tokens_in": 10, "tokens_out": 0}})
        budget = aggregate_budget(state, run_id="run-2")
        item = budget["stages"][0]
        self.assertEqual(item["token_budget"], 0)
        self.assertFalse(item["over_budget"])

    def test_summary_counts_timeouts_retries_and_overruns(self) -> None:
        state = _state({
            "parse": {"status": "completed", "tokens_in": 10, "tokens_out": 0},
            "board:price": {"status": "failed", "actual_tokens": 160000,
                            "failure_class": "timeout", "recovery_action": "retry"},
            "board:size": {"status": "failed", "actual_tokens": 1000,
                           "failure_class": "budget_exceeded", "recovery_action": "abort"},
        })
        summary = summarize_budget(aggregate_budget(state, run_id="run-3"))
        self.assertEqual(summary["timeouts"], 1)
        self.assertEqual(summary["retries"], 1)
        self.assertEqual(summary["budget_failures"], 1)
        self.assertEqual(summary["over_budget_stages"], ["board:price"])


class InterventionTests(unittest.TestCase):
    def test_record_and_load_intervention(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "intervention.jsonl"
            record_intervention(path, run_id="run-1", stage="board:price", kind="approve_budget",
                                actor="user", note="同意追加 30k", before={"budget": 150000},
                                after={"budget": 180000})
            record_intervention(path, run_id="run-1", stage="validate", kind="abort",
                                actor="user", note="终止")
            items = load_interventions(path)
            self.assertEqual(len(items), 2)
            self.assertEqual(items[0]["kind"], "approve_budget")
            self.assertEqual(items[0]["after"]["budget"], 180000)
            self.assertTrue(items[0]["recorded_at"])

    def test_invalid_kind_is_rejected(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "intervention.jsonl"
            with self.assertRaises(ValueError):
                record_intervention(path, run_id="r", stage="s", kind="随便", actor="user")
            self.assertEqual(load_interventions(path), [])

    def test_missing_file_is_empty(self) -> None:
        with TemporaryDirectory() as tmp:
            self.assertEqual(load_interventions(Path(tmp) / "nope.jsonl"), [])


class PersistenceAndCliTests(unittest.TestCase):
    def test_write_budget_roundtrip(self) -> None:
        with TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run-w"
            run_dir.mkdir()
            budget = aggregate_budget(_state({
                "parse": {"status": "completed", "tokens_in": 5, "tokens_out": 5}}), run_id="run-w")
            path = write_budget(run_dir, budget)
            self.assertTrue(path.is_file())
            loaded = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(loaded["total_tokens"], 10)

    def test_cli_budget_prints_and_writes(self) -> None:
        with TemporaryDirectory() as tmp:
            runs = Path(tmp)
            run_dir = runs / "run-cli"
            run_dir.mkdir(parents=True)
            (run_dir / "stage-state.json").write_text(json.dumps(_state({
                "parse": {"status": "completed", "tokens_in": 7, "tokens_out": 3}})),
                encoding="utf-8")
            buffer = io.StringIO()
            with mock.patch.object(cli, "RUNS_DIR", runs):
                with redirect_stdout(buffer):
                    code = cli.main(["budget", "--run", "run-cli"])
            self.assertEqual(code, 0)
            payload = json.loads(buffer.getvalue())
            self.assertEqual(payload["budget"]["total_tokens"], 10)
            self.assertEqual(payload["summary"]["over_budget_stages"], [])
            self.assertTrue((run_dir / "run-budget.json").is_file())


if __name__ == "__main__":
    unittest.main()
