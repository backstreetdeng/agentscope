"""竞品对标历史：落盘、列表、详情与非法 ID 防护。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import utils.benchmark_history as history


def _matrix() -> dict:
    return {
        "target_model": "魏牌 V8X",
        "dimensions": [{"name": "CLTC纯电续航", "category": "hard_spec", "anchor": "P0"}],
        "models": [
            {"name": "魏牌 V8X", "is_target": True},
            {"name": "理想 L8", "is_target": False},
            {"name": "问界 M7", "is_target": False},
        ],
        "cells": [
            {"model": "魏牌 V8X", "dimension": "CLTC纯电续航", "value": "258-402", "unit": "km"},
            {"model": "理想 L8", "dimension": "CLTC纯电续航", "value": "430", "unit": "km"},
        ],
    }


class BenchmarkHistoryTests(unittest.TestCase):
    def test_write_list_and_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            matrix_path = root / "benchmark-matrix.json"
            matrix_path.write_text(json.dumps(_matrix(), ensure_ascii=False), encoding="utf-8")
            with patch.object(history, "HISTORY_ROOT", root / "history"):
                entry = history.write_run(
                    run_id="skill-20261129-221557-test",
                    question="魏牌 V8X 竞品对标",
                    report="# 结论先行\n\n正文",
                    report_check={
                        "passed": True,
                        "sections": {"passed": True},
                        "conclusions": {"passed": 4, "checked": 4},
                    },
                    state={"validation": {"status": "passed"}},
                    workspace=str(root),
                    matrix_path=matrix_path,
                    trigger="manual",
                )
                self.assertEqual(entry["target"], "魏牌 V8X")
                self.assertEqual(entry["competitors"], ["理想 L8", "问界 M7"])
                self.assertEqual(
                    entry["report_url"],
                    "/outputs/mkt001-benchmark/skill-20261129-221557-test/report.md",
                )

                items = history.list_runs()
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["id"], "skill-20261129-221557-test")
                self.assertTrue(items[0]["report_check"]["passed"])
                self.assertEqual(items[0]["report_check"]["conclusions_checked"], 4)

                detail = history.load_run("skill-20261129-221557-test")
                self.assertIn("结论先行", detail["report"])
                self.assertEqual(len(detail["matrix"]["models"]), 3)
                self.assertTrue(detail["summary"]["has_report"])
                self.assertTrue(detail["summary"]["has_matrix"])

    def test_timing_splits_queue_and_execution(self):
        timing = history._timing_breakdown(
            {"created_at": "2026-12-04T00:54:24+08:00",
             "updated_at": "2026-12-04T01:23:07+08:00"},
            {"created_at": "2026-12-04T00:29:38+08:00",
             "updated_at": "2026-12-04T01:23:08+08:00"},
        )
        self.assertEqual(timing["queue_ms"], (24 * 60 + 46) * 1000)
        self.assertEqual(timing["execution_ms"], (28 * 60 + 43) * 1000)
        self.assertEqual(timing["duration_ms"], (53 * 60 + 29) * 1000)
        self.assertEqual(timing["queue_text"], "24 分 46 秒")
        self.assertEqual(timing["execution_text"], "28 分 43 秒")

    def test_summary_exposes_split_timing_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / "skill-20261204-005424-test"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({
                "run_id": run_dir.name,
                "status": "blocked",
                "duration_ms": (53 * 60 + 29) * 1000,
                "execution_ms": (28 * 60 + 43) * 1000,
                "queue_ms": (24 * 60 + 46) * 1000,
                "question": "q",
            }, ensure_ascii=False), encoding="utf-8")
            summary = history._summarize(run_dir)
        self.assertEqual(summary["execution_text"], "28 分 43 秒")
        self.assertEqual(summary["queue_text"], "24 分 46 秒")
        self.assertEqual(summary["duration_text"], "53 分 29 秒")

    def test_replayed_history_keeps_original_verdict(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "skill-20261204-005424-replay"
            run_dir.mkdir(parents=True)
            (run_dir / "run.json").write_text(json.dumps({
                "run_id": run_dir.name,
                "status": "blocked",
                "status_label": "部分交付 · 未通过校验",
                "question": "q",
                "gate_failures": [
                    {"category": "装配", "title": "装配缺陷 A"},
                    {"category": "覆盖", "title": "覆盖不足 B"},
                    {"category": "检索链路", "title": "记录 R1 缺查询词"},
                ],
                "report_check": {
                    "passed": False,
                    "matrix_failures": [],
                    "sections": {"passed": True},
                    "sales_labels": {"passed": True},
                    "depth": {"passed": True},
                    "conclusions": {"checked": 4, "passed": 4},
                    "chain_failures": ["记录 R1 缺查询词（benchmark_monthly_sales）"],
                    "coverage_failures": ["销量覆盖不足"],
                },
            }, ensure_ascii=False), encoding="utf-8")
            summary = history._summarize(run_dir)
        self.assertTrue(summary["replayed"])
        self.assertTrue(summary["report_check"]["passed"])
        self.assertEqual(summary["status_label"], "已通过 · 新口径复判")
        self.assertEqual(summary["original_status_label"], "部分交付 · 未通过校验")
        self.assertEqual(summary["original_failure_count"], 3)
        self.assertEqual(len(summary["original_gate_failures"]), 3)
        self.assertEqual(summary["chain_defect_count"], 1)

    def test_rejects_path_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(history, "HISTORY_ROOT", Path(tmp)):
                with self.assertRaises(ValueError):
                    history.load_run("../secret")
                with self.assertRaises(ValueError):
                    history.write_run(
                        run_id="../secret", question="q", report="r",
                        report_check={}, matrix_path=None,
                    )


if __name__ == "__main__":
    unittest.main()
