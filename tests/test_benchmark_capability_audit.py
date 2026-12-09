"""竞品对标能力家底落模块的回归测试（2026-12-05）。

覆盖三处本次改动：
1. 公开参数第二层：汽车之家参数表（P1），公告 P0 不覆盖；
2. 证据门槛：confirmed 需 ≥2 独立回执，权威源单源豁免；
3. 付费检索按 run 归账：search_layer 的 30 次/任务额度绑定 run_id。
"""
from __future__ import annotations

import unittest
from unittest import mock

from utils.benchmark_chapter_enrich import (
    _autohome_index,
    _resolve_autohome_columns,
    enrich_from_autohome_params,
)
from utils.benchmark_validation import validate_evidence_threshold


class AutohomeParamLayerTests(unittest.TestCase):
    def test_column_alias_resolution(self):
        mapping = _resolve_autohome_columns(
            ["车型", "车长", "车宽", "车高", "轴距", "前悬架", "后悬架", "更新时间"]
        )
        self.assertEqual(mapping["model_name"], "车型")
        self.assertEqual(mapping["length"], "车长")
        self.assertEqual(mapping["wheelbase"], "轴距")
        self.assertEqual(mapping["front_suspension"], "前悬架")
        self.assertEqual(mapping["as_of"], "更新时间")

    def test_index_combines_suspension_and_keeps_numbers(self):
        columns = _resolve_autohome_columns(
            ["model_name", "length", "wheelbase", "front_suspension",
             "rear_suspension", "updated_at"]
        )
        rows = [{
            "model_name": "零跑B10", "length": 4515, "wheelbase": 2735,
            "front_suspension": "麦弗逊", "rear_suspension": "多连杆",
            "updated_at": "2026-12-01",
        }]
        index = _autohome_index(rows, columns)
        params = index["零跑B10"]
        self.assertEqual(params["车长"], "4515")
        self.assertEqual(params["轴距"], "2735")
        self.assertIn("麦弗逊", params["悬架形式"])
        self.assertIn("多连杆", params["悬架形式"])
        self.assertEqual(params["_as_of"], "2026-12-01")

    def test_skips_when_table_missing(self):
        with mock.patch(
            "utils.benchmark_chapter_enrich.autohome_param_table_ready",
            return_value=False,
        ):
            info = enrich_from_autohome_params({"dimensions": [], "models": []})
        self.assertTrue(info["skipped"])
        self.assertIn("尚未入库", info["reason"])

    def test_fills_p1_without_overwriting_p0(self):
        class _Cursor:
            def __init__(self):
                self._calls = 0
                self._rows = []
                self.description = []

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def execute(self, sql, params=None):
                self._calls += 1
                if "miit.ods_pz_base_info" in sql:
                    self.description = [("car_id",), ("model_name",), ("type_name",), ("create_time",)]
                    self._rows = [("1", "零跑B10", "2026款", "2026-12-01")]
                else:
                    self.description = [("car_id",), ("pz_name",), ("pz_value",)]
                    self._rows = [
                        ("1", "轴距(mm)", "2735"),
                        ("1", "前悬架类型", "麦弗逊"),
                        ("1", "后悬架类型", "多连杆"),
                    ]

            def fetchall(self):
                return self._rows

        class _Conn:
            def cursor(self):
                return _Cursor()

            def close(self):
                pass

        matrix = {
            "target_model": "零跑B10",
            "dimensions": [
                {"name": "车长"}, {"name": "轴距"}, {"name": "悬架形式"},
            ],
            "models": [{"name": "零跑B10", "is_target": True}],
            "cells": [
                {"model": "零跑B10", "dimension": "车长", "value": "4515",
                 "status": "confirmed",
                 "receipt_id": "MIIT-1", "as_of": "2026-11-02"},
                {"model": "零跑B10", "dimension": "轴距", "value": "",
                 "status": "na"},
            ],
            "evidence": [
                {"id": "MIIT-1", "source_kind": "structured", "source": "miit.test"},
            ],
        }
        with mock.patch(
            "utils.benchmark_chapter_enrich.autohome_param_table_ready",
            return_value=True,
        ), mock.patch(
            "utils.benchmark_chapter_enrich._connect", return_value=_Conn(),
        ):
            info = enrich_from_autohome_params(matrix)
        self.assertEqual(info["cells_filled"], 2)  # 轴距 + 悬架形式
        self.assertIn("零跑B10", info["models_matched"])
        chang = next(c for c in matrix["cells"] if c["dimension"] == "车长")
        self.assertEqual(chang["value"], "4515")
        self.assertNotIn("autohome_param", str(chang.get("evidence_origin") or ""))
        wheelbase = [c for c in matrix["cells"]
                     if c["dimension"] == "轴距" and c.get("receipt_id") == "MIIT-1"]
        self.assertTrue(wheelbase)
        self.assertEqual(wheelbase[0]["value"], "2735")
        self.assertEqual(wheelbase[0]["evidence_origin"], "miit")
        self.assertNotIn("source_tier", wheelbase[0])


class EvidenceThresholdTests(unittest.TestCase):
    def _cell(self, **overrides):
        cell = {
            "model": "零跑B10", "dimension": "智驾硬件", "value": "Orin-X",
            "status": "confirmed", "source_tier": "P1", "receipt_id": "R1",
            "as_of": "2026-12-01",
        }
        cell.update(overrides)
        return cell

    def test_single_non_authoritative_receipt_fails(self):
        failures = validate_evidence_threshold({"cells": [self._cell()]})
        self.assertTrue(any("≥2 条独立回执" in item for item in failures), failures)

    def test_two_independent_receipts_pass(self):
        cell = self._cell(receipt_id=["R1", "R2"])
        self.assertEqual(validate_evidence_threshold({"cells": [cell]}), [])

    def test_same_source_two_ids_count_once(self):
        evidence = [
            {"id": "R1", "url": "https://www.autohome.com.cn/a"},
            {"id": "R2", "url": "https://www.autohome.com.cn/a"},
        ]
        failures = validate_evidence_threshold(
            {"cells": [self._cell(receipt_id=["R1", "R2"])]}, evidence)
        self.assertTrue(failures)

    def test_p0_single_source_passes(self):
        cell = self._cell()
        matrix = {
            "cells": [cell],
            "evidence": [{"id": "R1", "source_kind": "structured", "source": "miit.test"}],
        }
        self.assertEqual(validate_evidence_threshold(matrix), [])

    def test_authoritative_origin_single_source_passes(self):
        cell = self._cell(evidence_origin="autohome_param")
        self.assertEqual(validate_evidence_threshold({"cells": [cell]}), [])

    def test_sales_dimension_is_exempt(self):
        cell = self._cell(dimension="月销量", source_tier="P1",
                          note="库内数据｜批次 20261130")
        self.assertEqual(validate_evidence_threshold({"cells": [cell]}), [])

    def test_p2_exhaustion_proof_single_source_passes(self):
        cell = self._cell(
            source_tier="P2", evidence_origin="p2_fallback", downgraded=True,
            source_attempts=[
                {"tier": "P0", "source": "miit", "query": "x", "result": "empty"},
                {"tier": "P1", "source": "https://www.byd.com/config",
                 "query": "x", "result": "no_field"},
            ],
        )
        self.assertEqual(validate_evidence_threshold({"cells": [cell]}), [])


class SearchBudgetWiringTests(unittest.TestCase):
    def test_bind_search_task_sets_context(self):
        from tools.search_layer import get_search_task_id, set_search_task_id
        from utils.benchmark_evidence import bind_search_task

        set_search_task_id("")
        self.assertTrue(bind_search_task("run-audit-001"))
        try:
            self.assertEqual(get_search_task_id(), "run-audit-001")
        finally:
            set_search_task_id("")


if __name__ == "__main__":
    unittest.main()
