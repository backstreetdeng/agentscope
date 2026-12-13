# -*- coding: utf-8 -*-
"""波3 价格真源的纯函数测试（不连库、不联网）。"""
from __future__ import annotations

import unittest

from utils.benchmark_price_live import (
    MISSING_MODEL, MISSING_SAMPLES, _column_block, _pick_month, _stats,
)


class PickMonthTests(unittest.TestCase):
    def test_prefers_target_month(self):
        rows = [{"month": "2026-09"}, {"month": "2026-10"}, {"month": "2026-12"}]
        month, fallback, months = _pick_month(rows, "2026-10")
        self.assertEqual(month, "2026-10")
        self.assertFalse(fallback)
        self.assertEqual(months, ["2026-09", "2026-10", "2026-12"])

    def test_falls_back_to_latest_month(self):
        rows = [{"month": "2026-06"}, {"month": "2026-07"}]
        month, fallback, _ = _pick_month(rows, "2026-10")
        self.assertEqual(month, "2026-07")
        self.assertTrue(fallback)

    def test_empty_rows(self):
        self.assertEqual(_pick_month([], "2026-10"), ("", False, []))


class StatsTests(unittest.TestCase):
    def test_percentiles(self):
        stats = _stats([1.0, 2.0, 3.0, 4.0])
        self.assertEqual(stats["n"], 4)
        self.assertEqual(stats["median"], 2.5)
        self.assertEqual(stats["p25"], 1.75)
        self.assertEqual(stats["p75"], 3.25)

    def test_empty(self):
        self.assertEqual(_stats([]), {"n": 0, "median": None, "p25": None, "p75": None})


class ColumnBlockTests(unittest.TestCase):
    def test_uses_month_slice_and_denominator(self):
        rows = [
            {"month": "2026-10", "price_wan": 12.0, "as_of": "2026-11-01"},
            {"month": "2026-10", "price_wan": 14.0, "as_of": "2026-11-02"},
            {"month": "2026-10", "price_wan": None, "as_of": "2026-11-03"},
            {"month": "2026-09", "price_wan": 9.0, "as_of": "2026-10-01"},
        ]
        block = _column_block("user_submitted_price", "银河TT", rows, "price_wan", "2026-10",
                              absent=False)
        self.assertEqual(block["n"], 2)
        self.assertEqual(block["denominator"], 3)  # 该月总行数含不可解析行
        self.assertEqual(block["median"], 13.0)
        self.assertEqual(block["month_used"], "2026-10")
        self.assertFalse(block["fallback"])
        self.assertTrue(block["receipt_id"].startswith("R-PRICE3-AH-银河TT-202610-2-"))

    def test_missing_series_is_not_zero_sample(self):
        block = _column_block("editor_market_price", "银河TT", [], "deal_wan", "2026-10",
                              absent=True)
        self.assertEqual(block["n"], 0)
        self.assertEqual(block["missing_reason"], MISSING_MODEL)

    def test_rows_but_no_parseable_values_is_zero_sample(self):
        rows = [{"month": "2026-10", "price_wan": None, "as_of": "2026-11-01"}]
        block = _column_block("dongchedi_owner_price", "日产N7", rows, "price_wan", "2026-10",
                              absent=False)
        self.assertEqual(block["n"], 0)
        self.assertEqual(block["denominator"], 1)
        self.assertEqual(block["missing_reason"], MISSING_SAMPLES)


if __name__ == "__main__":
    unittest.main()
