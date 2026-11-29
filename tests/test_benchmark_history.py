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
