"""MKT-001 ②a：xl16888 销量接入、口径断点与车型别名精确匹配。"""
from __future__ import annotations

import unittest

from tools.benchmark_sales_tools import (
    CALIBER_BREAK_MONTH,
    XL_TABLE,
    combine_sales_series,
)
from utils.benchmark_matrix_writer import canonicalize_matrix
from utils.benchmark_model_aliases import (
    canonical_model,
    is_known_alias,
    model_aliases,
    pick_exact_candidate,
)

DETAIL_BATCH = "20261130-58632245d8de"
XL_BATCH = "xl16888-20261207-9febaea7f5d2"


def _detail_rows() -> list[dict]:
    return [
        {"month": "2026-03", "sales_volume": 900, "import_batch": DETAIL_BATCH},
        {"month": "2026-04", "sales_volume": 1200, "import_batch": DETAIL_BATCH},
        {"month": "2026-05", "sales_volume": 1388, "import_batch": DETAIL_BATCH},
    ]


def _xl_rows() -> list[dict]:
    return [
        {"month": "2026-05", "sales_volume": 1447, "import_batch": XL_BATCH},
        {"month": "2026-06", "sales_volume": 1417, "import_batch": XL_BATCH},
        {"month": "2026-07", "sales_volume": 1260, "import_batch": XL_BATCH},
        {"month": "2026-08", "sales_volume": 928, "import_batch": XL_BATCH},
        {"month": "2026-09", "sales_volume": 1386, "import_batch": XL_BATCH},
        {"month": "2026-10", "sales_volume": 1322, "import_batch": XL_BATCH},
    ]


class ModelAliasTests(unittest.TestCase):
    def test_known_aliases_resolve_to_canonical(self):
        self.assertEqual(canonical_model("埃安Ray7"), "Ray7")
        self.assertEqual(canonical_model("东风eπ007"), "eπ007")

    def test_bare_n7_is_not_a_known_alias(self):
        self.assertFalse(is_known_alias("N7"))
        self.assertEqual(canonical_model("N7"), "N7")

    def test_bare_n7_never_auto_matches_similar_models(self):
        matched, match_type, candidates = pick_exact_candidate(
            "N7", ["日产N7", "腾势N7", "小米澎程N70"],
        )
        self.assertIsNone(matched)
        self.assertEqual(match_type, "none")
        self.assertEqual(sorted(candidates), sorted(["日产N7", "腾势N7", "小米澎程N70"]))

    def test_exact_alias_still_matches(self):
        matched, match_type, _ = pick_exact_candidate("日产N7", ["日产N7", "腾势N7"])
        self.assertEqual((matched, match_type), ("日产N7", "exact_normalized"))

    def test_source_specific_names(self):
        self.assertIn("东风eπ007", model_aliases("eπ007", "detail"))
        self.assertEqual(model_aliases("eπ007", "xl"), ("eπ007",))
        # 海豹07 EV 是独立动力/车系，不得并入海豹07。
        self.assertFalse(is_known_alias("海豹07 EV"))


class SalesBreakpointTests(unittest.TestCase):
    def test_n7_overlap_and_breakpoint(self):
        combined = combine_sales_series(
            _detail_rows(), _xl_rows(), months=12, model="日产N7",
        )
        self.assertEqual(combined["source_switch_month"], CALIBER_BREAK_MONTH)
        self.assertTrue(combined["caliber_break"])
        overlap = combined["overlap_conflicts"]
        self.assertEqual(len(overlap), 1)
        self.assertEqual(overlap[0]["month"], "2026-05")
        self.assertEqual(overlap[0]["detail_value"], 1388)
        self.assertEqual(overlap[0]["xl_value"], 1447)
        self.assertIn("1,388", overlap[0]["note"])
        self.assertIn("1,447", overlap[0]["note"])

        may = next(item for item in combined["items"] if item["month"] == "2026-05")
        self.assertEqual(may["sales_volume"], 1388)
        self.assertEqual(may["overlap_xl_value"], 1447)
        self.assertEqual(may["status"], "disputed")

        latest = combined["latest"]
        self.assertEqual(latest["month"], "2026-10")
        self.assertEqual(latest["source_table"], XL_TABLE)
        self.assertTrue(latest["caliber_break"])
        self.assertRegex(
            latest["receipt_id"],
            r"^R-DBSALES-XL-.+-[0-9a-f]{6}-2026-10$",
        )
        self.assertEqual(combined["recent_3m_avg"], 1212.0)
        self.assertEqual(combined["recent_3m_months"], ["2026-08", "2026-09", "2026-10"])
        self.assertEqual(combined["mom_change"], -64)

    def test_cross_breakpoint_mom_is_not_computed(self):
        combined = combine_sales_series(
            [{"month": "2026-05", "sales_volume": 1388, "import_batch": DETAIL_BATCH}],
            [{"month": "2026-06", "sales_volume": 1417, "import_batch": XL_BATCH}],
            months=12,
            model="日产N7",
        )
        self.assertIsNone(combined["mom_change"])
        self.assertIn("跨口径断点", combined["mom_skipped_reason"])
        self.assertIsNone(combined["recent_3m_avg"])

    def test_ray7_first_month_is_sample_only(self):
        combined = combine_sales_series(
            [], [{"month": "2026-10", "sales_volume": 2, "import_batch": XL_BATCH}],
            months=12, model="Ray7",
        )
        self.assertEqual(len(combined["items"]), 1)
        self.assertTrue(combined["first_month"])
        self.assertTrue(combined["sample_small"])
        self.assertFalse(combined["trend_allowed"])
        self.assertIsNone(combined["recent_3m_avg"])
        self.assertIsNone(combined["mom_change"])
        self.assertEqual(combined["latest"]["sales_volume"], 2)


class SalesMatrixTierTests(unittest.TestCase):
    def _matrix(self, combined: dict, model: str) -> dict:
        latest = combined["latest"]
        return {
            "run_id": "mkt001-002a",
            "target_model": model,
            "generated_at": "2026-12-09T00:00:00",
            "dimensions": [{"name": "月销量", "category": "market", "anchor": "P1"}],
            "models": [{"name": model, "is_target": True, "pool_evidence": []}],
            "cells": [{
                "model": model,
                "dimension": "月销量",
                "value": latest["sales_volume"],
                "unit": "辆",
                "status": "confirmed",
                "receipt_id": latest["receipt_id"],
                "as_of": latest["month"],
                "note": (
                    f"库内数据｜批次 {latest['import_batch']}｜最新月 {latest['month']}"
                ),
            }],
            "evidence": [{
                "id": latest["receipt_id"],
                "source_kind": "third_party_aggregator",
                "source": latest["source_table"],
                "entities": [model],
                "summary": f"{model} {latest['month']} 月销量 {latest['sales_volume']} 辆",
                "published_at": f"{latest['month']}-01",
                "verdict": "supported",
                "provenance_verified": True,
                "relevance": "有效证据",
            }],
        }

    def test_xl_sales_is_p1_not_p0(self):
        combined = combine_sales_series(
            _detail_rows(), _xl_rows(), months=12, model="日产N7",
        )
        matrix = self._matrix(combined, "日产N7")
        canonicalize_matrix(matrix)
        cell = matrix["cells"][0]
        self.assertEqual(cell["source_tier"], "P1")
        self.assertEqual(cell["source_type"], "structured")
        self.assertEqual(cell["status"], "confirmed")
        self.assertNotEqual(cell["source_tier"], "P0")

    def test_ray7_small_sample_cell_is_p1(self):
        combined = combine_sales_series(
            [], [{"month": "2026-10", "sales_volume": 2, "import_batch": XL_BATCH}],
            months=12, model="Ray7",
        )
        matrix = self._matrix(combined, "Ray7")
        matrix["cells"][0]["status"] = "single_source"
        canonicalize_matrix(matrix)
        cell = matrix["cells"][0]
        self.assertEqual(cell["source_tier"], "P1")
        self.assertEqual(cell["value"], 2)


if __name__ == "__main__":
    unittest.main()
