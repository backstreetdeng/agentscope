"""分章独立上下文写作：提示词预算、证据切片与失败隔离。"""
from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from utils import benchmark_chapter_writer as writer


def _matrix(cells: int = 30) -> dict:
    rows = []
    for index in range(cells):
        rows.append({
            "dimension": f"维度{index // 3}", "model": f"车型{index % 3}",
            "value": f"{index}.0", "verdict": "领先" if index % 2 else "",
            "receipt_id": f"R-P0-{index:04d}", "source_tier": "P0",
        })
    return {
        "target_model": "车型0",
        "generated_at": "2026-12-10T09:00:00+08:00",
        "models": [{"name": "N7"}, {"name": "A06"}],
        "cells": rows,
        "evidence": [
            {"receipt_id": f"R-P0-{index:04d}", "source_name": "MIIT",
             "url_or_record_id": f"MIIT-{index}", "published_at": "2026-11-01"}
            for index in range(5)
        ],
        "coverage_missing": ["快充功率缺证据"],
    }


class ChapterWriterTest(unittest.TestCase):
    def test_shared_digest_is_bounded_and_keeps_scope(self) -> None:
        digest = writer.build_shared_digest(
            _matrix(), {"target": "N7", "competitors": ["A06"]}, "对比 N7 与 A06" * 300)
        self.assertLessEqual(len(digest), writer.SHARED_DIGEST_LIMIT)
        self.assertIn("N7", digest)
        self.assertIn("2026-12-10", digest)

    def test_chapter_digest_only_exposes_chapter_slice(self) -> None:
        matrix = _matrix()
        conclusion = writer.build_chapter_digest({"title": "结论先行"}, matrix)
        self.assertLessEqual(len(conclusion), writer.CHAPTER_DIGEST_LIMIT)
        self.assertLessEqual(conclusion.count("回执="), 14)
        index = writer.build_chapter_digest({"title": "证据索引"}, matrix)
        self.assertIn("R-P0-0000", index)
        self.assertIn("MIIT", index)

    def test_chapter_prompt_stays_within_input_budget(self) -> None:
        matrix = _matrix(60)
        shared = writer.build_shared_digest(matrix, {"target": "N7"}, "问题")
        prompt = writer._chapter_prompt(
            {"title": "分维度判读", "instruction": "写判读"}, shared,
            writer.build_chapter_digest({"title": "分维度判读"}, matrix))
        self.assertLessEqual(
            len(prompt), writer.SHARED_DIGEST_LIMIT + writer.CHAPTER_DIGEST_LIMIT + 600)
        self.assertIn("禁止编造", prompt)

    def test_fallback_part_keeps_receipts_and_marks_reason(self) -> None:
        part = writer._fallback_part(
            {"title": "核心判定矩阵"}, _matrix(), "TimeoutError: 150s")
        self.assertIn("本章未完成", part)
        self.assertIn("TimeoutError", part)
        self.assertIn("R-P0-0001", part)
        self.assertIn("| 维度 | 车型/款型 | 判定 | 依据回执 |", part)

    def test_conclusion_fallback_is_traceable(self) -> None:
        from utils.benchmark_validation import check_report_comparisons, check_report_conclusions

        matrix = _matrix()
        part = writer._fallback_part({"title": "结论先行"}, matrix, "TimeoutError: 150s")
        checked = check_report_conclusions("# 结论先行\n\n" + part, matrix)
        self.assertGreater(checked["checked"], 0)
        self.assertIn("R-P0-0001", part)
        # 兜底结论必须自带参照对象与差值，不再出现「相对目标车高于」这类无幅度判断。
        self.assertEqual(check_report_comparisons("# 结论先行\n\n" + part, matrix), [])
        self.assertNotIn("相对目标车", part)

    def test_write_chaptered_report_isolates_failed_chapter(self) -> None:
        async def fake_write_one(spec, **kwargs):
            if spec["title"] == "档位判断":
                return {"part": spec["part"], "ok": False, "reason": "TimeoutError: 150s"}
            return {"part": spec["part"], "ok": True, "chars": 100,
                    "text": f"# {spec['title']}\n\n正文", "elapsed_ms": 10}

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(writer, "_write_one", fake_write_one):
            root = Path(tmp)
            result = asyncio.run(writer.write_chaptered_report(
                {}, question="对比 N7 与 A06", matrix=_matrix(), dag_result={"target": "N7"},
                parts_dir=root / "parts", output_path=root / "benchmark-report.md",
                deadline=time.monotonic() + 60,
            ))
            self.assertTrue(result["passed"])
            self.assertEqual([item["part"] for item in result["failed"]], ["06-档位判断"])
            failed_part = (root / "parts" / "06-档位判断.md").read_text(encoding="utf-8")
            self.assertIn("本章未完成", failed_part)
            self.assertIn("TimeoutError", failed_part)
            merged = (root / "benchmark-report.md").read_text(encoding="utf-8")
            self.assertIn("结论先行", merged)
            self.assertIn("证据索引", merged)
            self.assertEqual(merged.count("本章未完成"), 1)

    def test_write_chaptered_report_marks_insufficient_when_most_fail(self) -> None:
        async def fake_write_one(spec, **kwargs):
            return {"part": spec["part"], "ok": False, "reason": "ValueError: 过短"}

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(writer, "_write_one", fake_write_one):
            root = Path(tmp)
            result = asyncio.run(writer.write_chaptered_report(
                {}, question="对比", matrix=_matrix(), dag_result={},
                parts_dir=root / "parts", output_path=root / "report.md",
                deadline=time.monotonic() + 60,
            ))
            self.assertFalse(result["passed"])
            self.assertEqual(result["ok_count"], 0)


if __name__ == "__main__":
    unittest.main()
