"""判断三件套门禁：比较带基准与差值 / 数字逐条可追溯 / 缺口显式成行。

来源：AUTOINSIGHT-TEARDOWN.md §13–§15（判断三件套），接入 validate 阶段。
"""
from __future__ import annotations

import unittest

from utils.benchmark_validation import (
    check_explicit_gaps,
    check_number_traceability,
    check_report_comparisons,
    check_report_judgment_gates,
)
from utils.evidence_contract import evidence_time_anchor


def _matrix(*, drop_retrieved_at: bool = False) -> dict:
    first = {
        "id": "DAG-EV-001",
        "summary": "Ray7 厂商指导价(元) 15.38万",
        "quote": '"pz_value": "15.38"',
        "entities": ["Ray7"],
        "receipt_ids": ["R001"],
        "retrieved_at": "2026-12-10T09:09:14",
    }
    second = {
        "id": "DAG-EV-002",
        "summary": "银河TT 厂商指导价(元) 14.99万",
        "quote": '"pz_value": "14.99"',
        "entities": ["银河TT"],
        "receipt_ids": ["R002"],
        "retrieved_at": "2026-12-10T09:10:50",
    }
    if drop_retrieved_at:
        first.pop("retrieved_at")
        second.pop("retrieved_at")
    first_cell = {
        "model": "Ray7", "dimension": "指导价", "value": "15.38", "unit": "万元",
        "receipt_id": ["DAG-EV-001"], "as_of": "2026-12-10", "source_tier": "P0",
    }
    second_cell = {
        "model": "银河TT", "dimension": "指导价", "value": "14.99", "unit": "万元",
        "receipt_id": ["DAG-EV-002"], "as_of": "2026-12-10", "source_tier": "P0",
    }
    if drop_retrieved_at:
        first_cell.pop("as_of")
        second_cell.pop("as_of")
    return {
        "target_model": "Ray7",
        "models": [
            {"name": "Ray7", "is_target": True},
            {"name": "银河TT"},
        ],
        "cells": [first_cell, second_cell],
        "evidence": [first, second],
    }


class YearTokenRuleTests(unittest.TestCase):
    """四位数是否年份必须看上下文：尺寸/质量/销量在 19xx/20xx 段但不是年份。"""

    def test_measurements_in_year_like_range_are_numbers(self):
        from utils.benchmark_validation import _numbers_in_text

        text = "2026款 车宽 1915mm，整备质量 1908kg，2015 kg，1999mm"
        self.assertEqual(sorted(_numbers_in_text(text)), [1908, 1915, 1999, 2015])

    def test_year_contexts_stay_years(self):
        from utils.benchmark_validation import _numbers_in_text

        for text in ("2026 款", "截至2026", "2026北京车展", "2025/2026/2027 三个年代款"):
            with self.subTest(text=text):
                self.assertEqual(_numbers_in_text(text), [], text)

    def test_year_like_sales_count_is_data(self):
        from utils.benchmark_validation import _numbers_in_text

        self.assertIn(2031, _numbers_in_text("铂智3X 月销量 2031 辆"))


class ComparisonBaselineTests(unittest.TestCase):
    """门禁 1：高于/低于/持平必须写参照对象与差值。"""

    def test_bare_direction_without_delta_fails(self):
        report = (
            "# 结论先行\n\n"
            "- **银河TT在指导价为 14.99**：相对目标车低于，证据：DAG-EV-002\n"
        )
        failures = check_report_comparisons(report, _matrix())
        self.assertTrue(failures)
        self.assertIn("差值", "".join(failures))

    def test_comparison_with_reference_and_delta_passes(self):
        report = (
            "# 结论先行\n\n"
            "- **银河TT 指导价 14.99 万元，低于 Ray7 15.38 万元 0.39 万元**"
            "（回执 DAG-EV-001、DAG-EV-002）。\n"
        )
        self.assertEqual(check_report_comparisons(report, _matrix()), [])

    def test_flat_with_zero_delta_passes(self):
        report = "# 结论先行\n\n- Ray7 与银河TT 指导价持平，差值 0 万元（DAG-EV-001、DAG-EV-002）。\n"
        self.assertEqual(check_report_comparisons(report, _matrix()), [])


class NumberTraceabilityTests(unittest.TestCase):
    """门禁 2：数字逐一落到回执，回执必须带 retrieved_at/as_of。"""

    def test_number_without_matching_receipt_fails(self):
        report = "# 结论先行\n\n- Ray7 指导价 99.9 万元（DAG-EV-001）。\n"
        failures = check_number_traceability(report, _matrix())
        self.assertTrue(failures)
        self.assertIn("99.9", "".join(failures))

    def test_receipt_without_time_anchor_fails(self):
        report = (
            "# 结论先行\n\n"
            "- 银河TT 指导价 14.99 万元，低于 Ray7 15.38 万元 0.39 万元"
            "（DAG-EV-001、DAG-EV-002）。\n"
        )
        failures = check_number_traceability(report, _matrix(drop_retrieved_at=True))
        self.assertTrue(failures)
        self.assertIn("retrieved_at", "".join(failures))

    def test_traceable_numbers_pass(self):
        report = (
            "# 结论先行\n\n"
            "- 银河TT 指导价 14.99 万元，低于 Ray7 15.38 万元 0.39 万元"
            "（DAG-EV-001、DAG-EV-002）。\n"
        )
        self.assertEqual(check_number_traceability(report, _matrix()), [])

    def test_year_like_mass_value_is_traceable(self):
        """整备质量 1908kg 是数据不是年份：差值必须能落回回执。"""
        matrix = _matrix()
        matrix["cells"].extend([
            {
                "model": "Ray7", "dimension": "整备质量", "value": "1855", "unit": "kg",
                "receipt_id": ["DAG-EV-011"], "as_of": "2026-12-10", "source_tier": "P0",
            },
            {
                "model": "长安启源A06", "dimension": "整备质量", "value": "1908", "unit": "kg",
                "receipt_id": ["DAG-EV-012"], "as_of": "2026-12-10", "source_tier": "P0",
            },
        ])
        matrix["models"].append({"name": "长安启源A06"})
        matrix["evidence"].extend([
            {
                "id": "DAG-EV-011", "summary": "Ray7 整备质量(kg) 1855",
                "entities": ["Ray7"], "receipt_ids": ["R011"],
                "retrieved_at": "2026-12-10T09:08:17",
            },
            {
                "id": "DAG-EV-012", "summary": "长安启源A06 整备质量(kg) 1908",
                "entities": ["长安启源A06"], "receipt_ids": ["R012"],
                "retrieved_at": "2026-12-10T09:10:01",
            },
        ])
        report = (
            "# 结论先行\n\n"
            "- 长安启源A06 整备质量 1908kg，高于 Ray7 1855kg 53kg"
            "（DAG-EV-011、DAG-EV-012）。\n"
        )
        self.assertEqual(check_number_traceability(report, matrix), [])


class ExplicitGapTests(unittest.TestCase):
    """门禁 3：缺口必须成行，写清字段、状态（替代/缺席）、影响的结论。"""

    def test_gap_table_passes(self):
        report = (
            "# 数据缺口\n\n"
            "| 字段 | 状态 | 影响结论 |\n|---|---|---|\n"
            "| 日产N7 指导价 | 缺席 | 价格档位比较无法成立 |\n"
            "| 终端权益 | 替代 | 价格结论改用指导价口径 |\n"
        )
        self.assertEqual(check_explicit_gaps(report), [])

    def test_prose_gap_section_fails(self):
        report = (
            "# 数据缺口\n\n"
            "- **缺什么**：日产N7 指导价。\n- **对结论强度的影响**：待验证。\n"
        )
        self.assertTrue(check_explicit_gaps(report))

    def test_pending_state_fails(self):
        report = (
            "# 数据缺口\n\n"
            "| 字段 | 状态 | 影响结论 |\n|---|---|---|\n"
            "| 日产N7 指导价 | 待验证 | 价格档位比较 |\n"
        )
        self.assertTrue(check_explicit_gaps(report))


class JudgmentGateAggregateTests(unittest.TestCase):
    """三项门禁聚合入口与时间锚点契约。"""

    def test_aggregate_collects_all_three(self):
        report = (
            "# 结论先行\n\n- **银河TT在指导价为 99.9**：相对目标车低于，证据：DAG-EV-002\n\n"
            "# 数据缺口\n\n- **缺什么**：日产N7 指导价。\n"
        )
        failures = check_report_judgment_gates(report, _matrix())
        self.assertEqual(len(failures), 3, failures)

    def test_evidence_time_anchor_prefers_retrieved_at(self):
        self.assertEqual(
            evidence_time_anchor({"retrieved_at": "2026-12-10T09:09:14"}),
            "2026-12-10T09:09:14",
        )
        self.assertEqual(evidence_time_anchor({"as_of": "2026-10"}), "2026-10")
        self.assertEqual(evidence_time_anchor({}), "")


class FallbackChapterTests(unittest.TestCase):
    """兜底生成器必须直接产出过门禁的结论行与缺口表。"""

    def test_fallback_chapters_meet_gates(self):
        from utils.benchmark_chapter_writer import _fallback_part

        conclusion = _fallback_part({"title": "结论先行"}, _matrix(), "超时")
        self.assertEqual(check_report_comparisons(conclusion, _matrix()), [])
        self.assertEqual(check_number_traceability(conclusion, _matrix()), [])
        gap = _fallback_part(
            {"title": "数据缺口"},
            {**_matrix(), "gaps": ["日产N7 单月销量未落盘：仅取得近3月均值"]},
            "超时",
        )
        self.assertEqual(check_explicit_gaps(gap), [])


if __name__ == "__main__":
    unittest.main()
