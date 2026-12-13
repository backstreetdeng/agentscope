# -*- coding: utf-8 -*-
"""S3 波1 真源模块的纯函数测试（不连库）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils import benchmark_live_source as live  # noqa: E402


def _cell(model: str, dimension: str, value: str, status: str = "confirmed",
          missing_reason: str = "") -> dict:
    return {
        "model": model, "dimension": dimension, "value": value, "status": status,
        "receipt_id": "" if status == "na" else f"R-{dimension}",
        "as_of": "2026-10", "source_tier": "missing" if status == "na" else "P0",
        "missing_reason": missing_reason, "measure_basis": "", "note": "",
    }


class NormalizeTest(unittest.TestCase):
    def test_numeric_ignores_symbols_and_units(self):
        self.assertEqual(live.normalize_for_compare("指导价", "15.38万\n计算器"), "15.38")
        self.assertEqual(live.normalize_for_compare("激光雷达", "●1个"), "1")
        self.assertEqual(live.normalize_for_compare("芯片总算力", "●128 TOPS"), "128")

    def test_wu_is_a_real_value_not_empty(self):
        self.assertEqual(live.normalize_for_compare("HUD", "无"), "无")
        self.assertEqual(live.normalize_for_compare("HUD", "-"), "")


class DiffTest(unittest.TestCase):
    def _payload(self, overrides: dict[str, dict]) -> dict:
        models = {"M": {}}
        for dimension in live.WAVE1_DIMENSIONS:
            models["M"][dimension] = overrides.get(
                dimension,
                _cell("M", dimension, "na", "na",
                      f"{live.MISSING_FIELD_ABSENT}：测试占位"),
            )
        return {"models": models, "meta": {"period": "2026-10"}}

    def _baseline(self, cells: list[dict]) -> dict:
        return {"cells": cells}

    def test_classifies_write_normalize_and_gap(self):
        baseline = self._baseline([
            _cell("M", "指导价", "15.38万\n计算器"),
            _cell("M", "HUD", "无"),
            _cell("M", "驱动形式", "na", "na", f"{live.MISSING_VALUE_INVALID}：原快照为空"),
        ])
        payload = self._payload({
            "指导价": _cell("M", "指导价", "15.38"),
            "HUD": _cell("M", "HUD", "na", "na", f"{live.MISSING_FIELD_ABSENT}：库内无字段"),
            "驱动形式": _cell("M", "驱动形式", "后置后驱"),
        })
        diff = live.build_wave1_diff(baseline, payload)
        self.assertEqual(diff["changes"]["same_after_normalize"], 1)
        self.assertEqual(diff["changes"]["value_to_na"], 1)
        self.assertEqual(diff["changes"]["na_to_value"], 1)
        self.assertEqual(diff["value_to_na"][0]["dimension"], "HUD")
        self.assertEqual(diff["value_to_na"][0]["missing_category"], live.MISSING_FIELD_ABSENT)

    def test_added_cell_and_coverage_denominator(self):
        baseline = self._baseline([])
        payload = self._payload({"指导价": _cell("M", "指导价", "15.38")})
        diff = live.build_wave1_diff(baseline, payload)
        self.assertEqual(diff["changes"]["added"], len(live.WAVE1_DIMENSIONS))
        self.assertEqual(diff["coverage"]["cells_denominator"], len(live.WAVE1_DIMENSIONS))
        self.assertEqual(diff["coverage"]["cells_with_value"], 1)


if __name__ == "__main__":
    unittest.main()
