"""Harness 运行状态机：唯一入口、非法转移留痕、父运行关联与兼容性。"""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from skill_runtime import SkillRegistry, SkillRunContext
from skill_runtime.harness_state import IllegalStateTransition, transition_state

PROJECT = Path(__file__).resolve().parents[1]


class TransitionTableTests(unittest.TestCase):
    def test_executing_to_delivered_is_rejected_and_traced(self):
        state = {"run_id": "skill-test", "status": "executing", "final": {"can_deliver": True}}
        with self.assertRaises(IllegalStateTransition):
            transition_state(
                state, "delivered", scope="run", who="test",
                why="直接跳过 completed", can_deliver=True,
            )
        rejected = state["state_machine"]["rejected"]
        self.assertEqual(rejected[-1]["result"], "rejected")
        self.assertEqual(rejected[-1]["from"], "executing")
        self.assertEqual(rejected[-1]["to"], "delivered")
        self.assertEqual(state["status"], "executing")

    def test_delivered_requires_can_deliver(self):
        state = {"run_id": "skill-test", "status": "completed"}
        with self.assertRaises(IllegalStateTransition):
            transition_state(state, "delivered", scope="run", who="test", can_deliver=False)
        self.assertEqual(state["state_machine"]["rejected"][-1]["result"], "rejected")

        transition_state(state, "delivered", scope="run", who="test", can_deliver=True)
        self.assertEqual(state["status"], "completed")  # 兼容投影
        self.assertEqual(state["state_machine"]["state"], "delivered")
        self.assertEqual(state["delivery"], "delivered")
        self.assertEqual(state["state_machine"]["history"][-1]["result"], "accepted")

    def test_legacy_alias_is_readable(self):
        state = {"run_id": "skill-test", "status": "executing"}
        transition_state(state, "completed", scope="run", who="test", why="收口")
        self.assertEqual(state["status"], "completed")
        self.assertEqual(state["state_machine"]["history"][-1]["from_state"], "running")


class SingleWriterTests(unittest.TestCase):
    def setUp(self):
        self.registry = SkillRegistry([PROJECT / "skills"])
        self.package = self.registry.get("competitor-benchmarking")

    def test_direct_status_write_is_rejected(self):
        with TemporaryDirectory() as tmp:
            context = SkillRunContext(self.package, Path(tmp))
            context.transition("running", who="test", why="启动")
            state = context.load_state()
            state["status"] = "completed"
            with self.assertRaises(Exception):
                context.save_state(state)

    def test_transition_writes_history_and_manifest(self):
        with TemporaryDirectory() as tmp:
            context = SkillRunContext(self.package, Path(tmp))
            context.transition("running", who="test", why="启动")
            context.transition("completed", who="test", why="执行结束")
            state = context.load_state()
            self.assertEqual(state["status"], "completed")
            self.assertEqual(state["state_machine"]["state"], "completed")
            history = state["state_machine"]["history"]
            self.assertEqual([item["to"] for item in history], ["running", "completed"])
            manifest = json.loads((context.root / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["run_id"], context.run_id)
            self.assertEqual(manifest["status"], "completed")
            self.assertIn("state_machine_version", manifest["versions"])


class ParentLinkTests(unittest.TestCase):
    def setUp(self):
        self.registry = SkillRegistry([PROJECT / "skills"])
        self.package = self.registry.get("competitor-benchmarking")

    def test_child_run_links_parent(self):
        with TemporaryDirectory() as tmp:
            parent = SkillRunContext(self.package, Path(tmp), run_id="skill-parent")
            parent.transition("running", who="test", why="父运行启动")
            child = SkillRunContext.create_child_run(
                parent, relation="repair", reason="补充证据", run_id="skill-child",
            )
            manifest = json.loads((child.root / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["parent_run_id"], "skill-parent")
            self.assertEqual(manifest["relation"], "repair")
            self.assertEqual(child.load_state()["parent_run_id"], "skill-parent")

    def test_no_parent_is_not_fabricated(self):
        with TemporaryDirectory() as tmp:
            context = SkillRunContext(self.package, Path(tmp), run_id="skill-root")
            manifest = json.loads((context.root / "manifest.json").read_text(encoding="utf-8"))
            self.assertIsNone(manifest["parent_run_id"])
            self.assertIsNone(context.load_state()["parent_run_id"])


class DeliveryWriteBackTests(unittest.TestCase):
    """交付档位回写：三档合法、delivered 只允许 validation=passed。"""

    def setUp(self):
        self.registry = SkillRegistry([PROJECT / "skills"])
        self.package = self.registry.get("competitor-benchmarking")

    def test_failed_validation_cannot_be_delivered(self):
        with TemporaryDirectory() as tmp:
            context = SkillRunContext(self.package, Path(tmp))
            state = context.load_state()
            state["validation"] = {"status": "failed", "checks": []}
            context.save_state(state)
            with self.assertRaises(Exception):
                context.record_delivery("delivered")
            self.assertEqual(context.load_state()["delivery"], "")

    def test_three_levels_written_to_state_and_manifest(self):
        with TemporaryDirectory() as tmp:
            context = SkillRunContext(self.package, Path(tmp))
            state = context.load_state()
            state["validation"] = {"status": "passed", "checks": []}
            context.save_state(state)
            context.record_delivery(
                "delivered", reason="验收通过且无缺口", delivery_class="pass")
            state = context.load_state()
            self.assertEqual(state["delivery"], "delivered")
            self.assertEqual(state["delivery_detail"]["class"], "pass")
            manifest = json.loads((context.root / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["delivery"], "delivered")

            context.record_delivery(
                "partial", reason="带缺口交付", delivery_class="gap_deliverable")
            self.assertEqual(context.load_state()["delivery"], "partial")
            context.record_delivery("blocked", reason="验收未通过")
            self.assertEqual(context.load_state()["delivery"], "blocked")

    def test_unknown_level_rejected(self):
        with TemporaryDirectory() as tmp:
            context = SkillRunContext(self.package, Path(tmp))
            with self.assertRaises(Exception):
                context.record_delivery("passed")


if __name__ == "__main__":
    unittest.main()
