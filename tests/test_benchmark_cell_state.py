from __future__ import annotations

import unittest

from utils.benchmark_cell_state import (
    CellStateMachine,
    board_gap_ledger,
    delivery_prediction,
    delivery_verdict,
    tool_layer,
)


class CellStateMachineTests(unittest.TestCase):
    def test_stage_flow_and_terminal(self):
        machine = CellStateMachine()
        self.assertEqual(machine.stage("Ray7", "price"), "empty")
        allowed, _ = machine.allow("Ray7", "price", "kb")
        self.assertTrue(allowed)
        self.assertEqual(machine.stage("Ray7", "price"), "collecting")
        machine.record("Ray7", "price", "kb", "completed")
        self.assertEqual(machine.stage("Ray7", "price"), "collecting")
        machine.settle("Ray7", "price", "RCPT-1")
        self.assertEqual(machine.stage("Ray7", "price"), "settled")
        self.assertTrue(machine.terminal("Ray7", "price"))
        self.assertFalse(machine.allow("Ray7", "price", "db")[0])

    def test_layer_limit_one_and_skip_ledger(self):
        machine = CellStateMachine()
        self.assertTrue(machine.allow("Ray7", "size", "web")[0])
        machine.record("Ray7", "size", "web", "completed")
        allowed, reason = machine.allow("Ray7", "size", "web")
        self.assertFalse(allowed)
        self.assertEqual(reason, "budget_cell_web")
        self.assertEqual(len(machine.rejected), 1)
        self.assertIn("budget_cell_web", machine.cells["size::Ray7"]["note"])

    def test_total_cap_three_marks_over_budget(self):
        machine = CellStateMachine()
        for layer in ("kb", "db", "web"):
            self.assertTrue(machine.allow("N7", "adas", layer)[0])
            machine.record("N7", "adas", layer, "completed")
        self.assertEqual(machine.stage("N7", "adas"), "insufficient")
        self.assertEqual(machine.cells["adas::N7"]["gap_reason"], "over_budget")
        self.assertFalse(machine.terminal("N7", "adas"))
        allowed, reason = machine.allow("N7", "adas", "web")
        self.assertFalse(allowed)
        self.assertEqual(reason, "budget_exhausted_resumable")

    def test_hit_settles_and_blocks_following_layers(self):
        machine = CellStateMachine()
        machine.allow("Ray7", "chassis", "kb")
        machine.record("Ray7", "chassis", "kb", "hit", "RCPT-MIIT-1",
                       matched_metrics=["悬架形式"])
        self.assertEqual(machine.stage("Ray7", "chassis"), "settled")
        self.assertEqual(machine.cells["chassis::Ray7"]["receipts"], ["RCPT-MIIT-1"])
        self.assertFalse(machine.allow("Ray7", "chassis", "db")[0])

    def test_unrelated_hit_does_not_settle_and_next_layer_allowed(self):
        machine = CellStateMachine()
        self.assertTrue(machine.allow("Ray7", "cockpit", "db")[0])
        machine.record("Ray7", "cockpit", "db", "hit", "R-DB-POWERTRAIN")
        self.assertEqual(machine.stage("Ray7", "cockpit"), "collecting")
        self.assertEqual(machine.cells["cockpit::Ray7"]["attempted"][0]["receipt"],
                         "R-DB-POWERTRAIN")
        self.assertTrue(machine.allow("Ray7", "cockpit", "web")[0])

    def test_matched_metric_settles(self):
        machine = CellStateMachine()
        machine.allow("Ray7", "cockpit", "db")
        machine.record("Ray7", "cockpit", "db", "hit", "R-DB-CHIP",
                       matched_metrics=["座舱芯片"])
        self.assertEqual(machine.stage("Ray7", "cockpit"), "settled")
        self.assertEqual(machine.cells["cockpit::Ray7"]["matched_metrics"], ["座舱芯片"])

    def test_three_unmatched_hits_end_insufficient_with_reason(self):
        machine = CellStateMachine()
        for layer in ("kb", "db", "web"):
            self.assertTrue(machine.allow("Ray7", "cockpit", layer)[0])
            machine.record("Ray7", "cockpit", layer, "hit", f"R-{layer}")
        self.assertEqual(machine.stage("Ray7", "cockpit"), "insufficient")
        self.assertEqual(machine.cells["cockpit::Ray7"]["gap_reason"], "over_budget")
        self.assertIn("未覆盖目标指标", machine.cells["cockpit::Ray7"]["note"])

    def test_retry_cap_freezes(self):
        machine = CellStateMachine(max_retries=2)
        self.assertTrue(machine.retry("Ray7", "price"))
        self.assertTrue(machine.retry("Ray7", "price"))
        self.assertFalse(machine.retry("Ray7", "price"))
        self.assertEqual(machine.stage("Ray7", "price"), "insufficient")
        self.assertEqual(machine.cells["price::Ray7"]["gap_reason"], "over_budget")

    def test_gap_reason_validated(self):
        machine = CellStateMachine()
        with self.assertRaises(ValueError):
            machine.mark_insufficient("Ray7", "price", "unknown")

    def test_gate_board_covered_and_conflict(self):
        machine = CellStateMachine()
        gate = machine.gate_board("price", [
            {"object": "Ray7", "covered": True, "evidence_nodes": ["R1"]},
            {"object": "N7", "covered": False, "conflicts": [{"metric": "价格"}]},
        ])
        self.assertTrue(gate["passed"])
        self.assertEqual(gate["evidence_cells"], 1)
        self.assertEqual(machine.stage("Ray7", "price"), "settled")
        self.assertEqual(machine.stage("N7", "price"), "insufficient")
        self.assertEqual(machine.cells["price::N7"]["gap_reason"], "caliber_conflict")

    def test_gate_board_bound_without_evidence_fails(self):
        machine = CellStateMachine()
        gate = machine.gate_board("size", [
            {"object": "Ray7", "covered": True, "evidence_nodes": []},
        ])
        self.assertFalse(gate["passed"])
        self.assertIn("值未绑定到实体", gate["failures"][0])

    def test_snapshot_and_gap_ledger(self):
        machine = CellStateMachine()
        machine.allow("Ray7", "price", "kb")
        machine.record("Ray7", "price", "kb", "hit", "R1",
                       matched_metrics=["指导价"])
        machine.mark_insufficient("N7", "price", "no_source", "无源")
        snapshot = machine.snapshot()
        self.assertEqual(snapshot["stage_counts"]["settled"], 1)
        self.assertEqual(snapshot["stage_counts"]["insufficient"], 1)
        gaps = board_gap_ledger(snapshot)
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["reason"], "no_source")

    def test_tool_layer_mapping(self):
        self.assertEqual(tool_layer("miit_get_model_detail"), "db")
        self.assertEqual(tool_layer("knowledge_search"), "kb")
        self.assertEqual(tool_layer("mcp__web__web_fetch"), "web")
        self.assertEqual(tool_layer("unknown_tool"), "web")


class QuestionGranularityTests(unittest.TestCase):
    def test_key_contains_question_id(self):
        self.assertEqual(
            CellStateMachine.key("Ray7", "cockpit", "q-chip"),
            "cockpit::Ray7::q-chip",
        )

    def test_two_questions_same_model_do_not_seal_each_other(self):
        machine = CellStateMachine()
        machine.record("Ray7", "cockpit", "db", "hit", "R1",
                       matched_metrics=["座舱芯片"], question_id="q-chip")
        self.assertEqual(machine.stage("Ray7", "cockpit", "q-chip"), "settled")
        self.assertEqual(machine.stage("Ray7", "cockpit", "q-seat"), "empty")
        self.assertFalse(machine.allow("Ray7", "cockpit", "web", "q-chip")[0])
        self.assertTrue(machine.allow("Ray7", "cockpit", "web", "q-seat")[0])

    def test_unmatched_hit_in_one_question_leaves_it_collecting(self):
        machine = CellStateMachine()
        self.assertTrue(machine.allow("Ray7", "cockpit", "db", "q-seat")[0])
        machine.record("Ray7", "cockpit", "db", "hit", "R1",
                       matched_metrics=[], question_id="q-seat")
        self.assertEqual(machine.stage("Ray7", "cockpit", "q-seat"), "collecting")
        self.assertTrue(machine.allow("Ray7", "cockpit", "web", "q-seat")[0])

    def test_gate_board_settles_only_its_own_question(self):
        machine = CellStateMachine()
        gate = machine.gate_board("cockpit", [
            {"object": "Ray7", "question_id": "q-chip", "covered": True,
             "evidence_nodes": ["n1"]},
            {"object": "Ray7", "question_id": "q-seat", "covered": False},
        ])
        self.assertEqual(machine.stage("Ray7", "cockpit", "q-chip"), "settled")
        self.assertEqual(machine.stage("Ray7", "cockpit", "q-seat"), "insufficient")
        self.assertEqual(gate["evidence_cells"], 1)

    def test_legacy_aggregate_key_still_readable(self):
        machine = CellStateMachine({
            "cockpit::Ray7": {
                "board": "cockpit", "model": "Ray7", "stage": "settled",
                "calls": {}, "total_calls": 1, "retries": 0,
                "receipts": ["R-old"],
            },
        })
        self.assertEqual(machine.stage("Ray7", "cockpit"), "settled")
        view = machine.aggregate_view()
        self.assertEqual(view["cockpit::Ray7"]["stage"], "settled")
        self.assertEqual(view["cockpit::Ray7"]["cell_granularity"], "board")

    def test_snapshot_marks_question_granularity(self):
        machine = CellStateMachine({"cockpit::Ray7": {
            "board": "cockpit", "model": "Ray7", "stage": "settled",
            "calls": {}, "total_calls": 1, "retries": 0, "receipts": [],
        }})
        machine.settle("Ray7", "cockpit", question_id="q-chip")
        snapshot = machine.snapshot()
        self.assertEqual(snapshot["cell_granularity"], "question")
        self.assertEqual(snapshot["legacy_cells"], 1)

    def test_no_data_is_terminal(self):
        machine = CellStateMachine()
        machine.mark_insufficient("Ray7", "cockpit", "no_source",
                                  "三级检索均无数据", question_id="q1")
        self.assertEqual(machine.stage("Ray7", "cockpit", "q1"), "insufficient")
        self.assertTrue(machine.terminal("Ray7", "cockpit", "q1"))
        self.assertFalse(machine.allow("Ray7", "cockpit", "web", "q1")[0])

    def test_budget_exhausted_is_resumable_not_terminal(self):
        machine = CellStateMachine()
        machine.mark_insufficient("Ray7", "cockpit", "over_budget",
                                  "预算耗尽", question_id="q1")
        self.assertFalse(machine.terminal("Ray7", "cockpit", "q1"))
        self.assertTrue(machine.allow("Ray7", "cockpit", "web", "q1")[0])
        self.assertEqual(machine.stage("Ray7", "cockpit", "q1"), "collecting")

    def test_prepare_resume_only_restores_budget_exhausted(self):
        machine = CellStateMachine()
        machine.mark_insufficient("Ray7", "cockpit", "over_budget", question_id="q1")
        machine.mark_insufficient("银河TT", "cockpit", "no_source", question_id="q2")
        self.assertEqual(machine.prepare_resume(), 1)
        self.assertEqual(machine.stage("Ray7", "cockpit", "q1"), "collecting")
        self.assertEqual(machine.stage("银河TT", "cockpit", "q2"), "insufficient")
        self.assertTrue(machine.terminal("银河TT", "cockpit", "q2"))

    def test_gate_board_marks_failed_nodes_as_resumable(self):
        machine = CellStateMachine()
        machine.gate_board("cockpit", [{
            "object": "Ray7", "question_id": "q1", "covered": False,
            "failed_nodes": ["R019"],
        }])
        self.assertFalse(machine.terminal("Ray7", "cockpit", "q1"))
        self.assertTrue(machine.cells["cockpit::Ray7::q1"]["resumable"])

    def test_gate_board_marks_clean_miss_as_no_data(self):
        machine = CellStateMachine()
        machine.gate_board("cockpit", [{
            "object": "Ray7", "question_id": "q1", "covered": False,
        }])
        self.assertTrue(machine.terminal("Ray7", "cockpit", "q1"))
        self.assertEqual(machine.cells["cockpit::Ray7::q1"]["insufficient_kind"], "no_data")

    def test_gap_ledger_carries_kind_and_resumable(self):
        machine = CellStateMachine()
        machine.mark_insufficient("Ray7", "cockpit", "over_budget", question_id="q1")
        machine.mark_insufficient("银河TT", "cockpit", "no_source", question_id="q2")
        rows = {row["model"]: row for row in board_gap_ledger(machine.snapshot())}
        self.assertTrue(rows["Ray7"]["resumable"])
        self.assertEqual(rows["Ray7"]["insufficient_kind"], "budget_or_tier_exhausted")
        self.assertFalse(rows["银河TT"]["resumable"])
        self.assertEqual(rows["银河TT"]["insufficient_kind"], "no_data")


class MetricCellTests(unittest.TestCase):
    def test_one_metric_hit_does_not_seal_sibling(self):
        machine = CellStateMachine()
        machine.record(
            "日产N7", "cockpit", "web", "hit", "RCPT-1",
            matched_metrics=["语音"], question_id="q1",
            target_metrics=["车机系统", "语音"])
        self.assertTrue(machine.terminal("日产N7", "cockpit", "q1", "语音"))
        self.assertFalse(machine.terminal("日产N7", "cockpit", "q1", "车机系统"))

    def test_metric_key_is_four_parts_and_legacy_is_read_only(self):
        self.assertEqual(
            CellStateMachine.key("Ray7", "cockpit", "q1", "车机系统"),
            "cockpit::Ray7::q1::车机系统")
        legacy = {"cockpit::Ray7::q1": {
            "board": "cockpit", "model": "Ray7", "question_id": "q1",
            "stage": "settled", "receipts": [], "calls": {},
        }}
        machine = CellStateMachine(legacy)
        self.assertTrue(machine.terminal("Ray7", "cockpit", "q1"))
        self.assertFalse(machine.terminal("Ray7", "cockpit", "q1", "车机系统"))

    def test_gate_board_marks_metric_level_status(self):
        machine = CellStateMachine()
        machine.gate_board("cockpit", [{
            "object": "日产N7", "question_id": "q1",
            "slots": [{"slot": "os", "label": "车机系统"},
                      {"slot": "voice", "label": "语音"}],
            "slot_detail": {"voice": {"level": "effective"}},
            "covered": False,
        }])
        self.assertTrue(machine.terminal("日产N7", "cockpit", "q1", "语音"))
        self.assertTrue(machine.terminal("日产N7", "cockpit", "q1", "车机系统"))
        self.assertEqual(
            machine.cells["cockpit::日产N7::q1::车机系统"]["insufficient_kind"],
            "no_data")


class DeliveryTests(unittest.TestCase):
    def test_blocks_hard_board_without_evidence(self):
        verdict = delivery_verdict(
            {"price": {"failures": [], "evidence_cells": 0}}, [],
            hard_boards=["price"],
        )
        self.assertEqual(verdict["status"], "blocked")
        self.assertIn("硬板块整块无证据", verdict["blockers"][0])

    def test_blocks_evidence_misbinding(self):
        verdict = delivery_verdict(
            {"price": {"failures": ["price/Ray7: covered 但无证据节点"], "evidence_cells": 1}},
            [], hard_boards=[],
        )
        self.assertEqual(verdict["status"], "blocked")

    def test_partial_when_all_gaps_have_reason(self):
        verdict = delivery_verdict(
            {"price": {"failures": [], "evidence_cells": 1}},
            [{"reason": "no_source"}, {"reason": "over_budget"}],
            hard_boards=["price"],
        )
        self.assertEqual(verdict["status"], "partial")
        self.assertEqual(verdict["gap_count"], 2)

    def test_blocks_unexplained_gap(self):
        verdict = delivery_verdict(
            {"price": {"failures": [], "evidence_cells": 1}},
            [{"reason": ""}], hard_boards=["price"],
        )
        self.assertEqual(verdict["status"], "blocked")
        self.assertIn("缺口未写明原因", verdict["blockers"][0])

    def test_prediction_only_after_sixty_percent(self):
        blocked = {"status": "blocked"}
        self.assertFalse(delivery_prediction(blocked, 0.59)["should_close_early"])
        self.assertTrue(delivery_prediction(blocked, 0.60)["should_close_early"])
        self.assertFalse(delivery_prediction({"status": "partial"}, 0.9)["should_close_early"])


if __name__ == "__main__":
    unittest.main()
