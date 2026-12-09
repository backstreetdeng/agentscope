# -*- coding: utf-8 -*-
"""矩阵唯一写入口契约：字段齐全、冲突取舍、缺失标注、写入口唯一。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from utils.benchmark_matrix_writer import (
    CONTRACT_KEYS,
    canonicalize_matrix,
    contract_errors,
    write_matrix,
)
from utils.benchmark_validation import validate_cells, validate_schema

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _matrix() -> dict:
    return {
        "run_id": "r1",
        "target_model": "测试车",
        "generated_at": "2026-12-09T00:00:00",
        "dimensions": [
            {"name": "纯电续航", "category": "hard_spec", "anchor": "P0"},
            {"name": "整备质量", "category": "hard_spec", "anchor": "P0"},
            {"name": "指导价", "category": "market", "anchor": "P1"},
            {"name": "限时价", "category": "market", "anchor": "P1"},
        ],
        "models": [
            {"name": "测试车", "is_target": True, "pool_evidence": ["DAG-EV-1"]},
            {"name": "竞品车", "is_target": False, "pool_evidence": ["DAG-EV-1"]},
        ],
        "cells": [],
        "evidence": [
            {"id": "DAG-EV-1", "source_kind": "structured", "source": "miit.test",
             "summary": "测试车 纯电续航 605 km", "published_at": "2026-09-01",
             "verdict": "supported", "provenance_verified": True},
        ],
    }


class WriteEntryTests(unittest.TestCase):
    def test_fields_complete_and_idempotent(self):
        matrix = _matrix()
        matrix["cells"].append({
            "model": "测试车", "dimension": "纯电续航", "value": "605",
            "status": "ok", "source": "DAG-EV-1", "date": "2026-11-01",
        })
        matrix["gaps"] = [{"gap": "座舱缺证", "dimension": "座舱芯片", "impact": "high"}]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "benchmark-matrix.json"
            write_matrix(path, matrix, dag_evidence=matrix["evidence"])
            first = path.read_text(encoding="utf-8-sig")
            payload = json.loads(first)
            cell = payload["cells"][0]
            for key in CONTRACT_KEYS:
                self.assertIn(key, cell)
            self.assertEqual(cell["receipt_id"], "DAG-EV-1")
            self.assertEqual(cell["as_of"], "2026-09-01")
            self.assertEqual(cell["source_tier"], "P0")
            self.assertEqual(cell["source_type"], "structured")
            self.assertEqual(cell["unit"], "km")
            self.assertEqual(cell["status"], "confirmed")
            self.assertEqual(payload["gaps"], ["座舱缺证｜座舱芯片｜high"])
            self.assertEqual(contract_errors(payload), [])
            self.assertEqual(validate_schema(payload), [])
            self.assertEqual(validate_cells(payload), [])

            write_matrix(path, json.loads(first), dag_evidence=payload["evidence"])
            second = path.read_text(encoding="utf-8-sig")
            self.assertEqual(first, second)

    def test_missing_cell_is_explicit_and_value_is_preserved_in_note(self):
        matrix = _matrix()
        matrix["cells"].append({
            "model": "竞品车", "dimension": "纯电续航", "value": "610",
            "status": "insufficient", "source": "NOPE-1", "date": "2026-11-01",
        })
        canonicalize_matrix(matrix, dag_evidence=matrix["evidence"])
        cell = matrix["cells"][0]
        self.assertEqual(cell["status"], "missing")
        self.assertEqual(cell["value"], "")
        self.assertIn("未验证原值：610", cell["note"])
        self.assertIn("NOPE-1", cell["missing_reason"])
        self.assertEqual(cell["source_tier"], "missing")
        self.assertEqual(cell["source_type"], "missing")
        self.assertEqual(contract_errors(matrix), [])
        self.assertEqual(validate_cells(matrix), [])
        self.assertEqual(validate_schema(matrix), [])

    def test_conflict_keeps_both_sources_and_drops_wrong_slot(self):
        matrix = _matrix()
        matrix["cells"].append({
            "model": "测试车", "dimension": "纯电续航", "value": "605", "unit": "km",
            "status": "confirmed", "receipt_id": ["DAG-EV-1", "DAG-EV-2", "DAG-EV-3"],
            "as_of": "2026-09-01",
        })
        matrix["evidence"].extend([
            {"id": "DAG-EV-2", "source_kind": "structured", "source": "miit.test",
             "summary": "测试车 纯电续航 610 km", "published_at": "2026-09-02",
             "verdict": "supported", "provenance_verified": True},
            {"id": "DAG-EV-3", "source_kind": "structured", "source": "miit.test",
             "summary": "测试车 轴距 2915 mm", "published_at": "2026-09-03",
             "verdict": "supported", "provenance_verified": True},
        ])
        canonicalize_matrix(matrix, dag_evidence=matrix["evidence"])
        cell = matrix["cells"][0]
        self.assertEqual(cell["status"], "conflict")
        self.assertIn("610", cell["note"])
        self.assertIn("来源", cell["note"])
        self.assertEqual(sorted(cell["receipt_id"]), ["DAG-EV-1", "DAG-EV-2"])
        self.assertNotIn("DAG-EV-3", cell["receipt_id"])
        self.assertEqual(cell["source_tier"], "P0")
        self.assertEqual(validate_cells(matrix), [])

    def test_new_contract_requires_fixed_fields(self):
        matrix = _matrix()
        matrix["contract_version"] = "mkt001-v1"
        matrix["cells"].append({
            "model": "测试车", "dimension": "纯电续航", "value": "605",
            "status": "confirmed", "receipt_id": "DAG-EV-1", "as_of": "2026-09-01",
            "source_tier": "P0", "unit": "km", "missing_reason": "",
        })
        errors = validate_cells(matrix)
        self.assertTrue(any("source_type" in e for e in errors), errors)
        self.assertTrue(validate_schema(matrix))

    def test_hard_key_missing_is_blocking(self):
        matrix = _matrix()
        matrix["cells"].append({
            "model": "竞品车", "dimension": "CLTC纯电续航", "value": "999",
            "status": "insufficient", "source": "NOPE-1", "date": "2026-11-01",
        })
        canonicalize_matrix(matrix, dag_evidence=matrix["evidence"])
        cell = matrix["cells"][0]
        self.assertEqual(cell["status"], "missing")
        errors = validate_cells(matrix)
        self.assertTrue(any("关键槽位缺失" in e for e in errors), errors)

    def test_partial_value_is_marked_and_blocks(self):
        matrix = _matrix()
        matrix["evidence"].append({
            "id": "DAG-EV-2", "source_kind": "structured", "source": "miit.test",
            "summary": "测试车 悬架形式 前麦弗逊式独立悬架",
            "published_at": "2026-09-02", "verdict": "supported",
            "provenance_verified": True,
        })
        matrix["cells"].append({
            "model": "测试车", "dimension": "chassis",
            "value": "前麦弗逊式独立悬架。后悬架形式 P0 未取到",
            "status": "confirmed", "receipt_id": "DAG-EV-2", "as_of": "2026-09-02",
        })
        canonicalize_matrix(matrix, dag_evidence=matrix["evidence"])
        cell = matrix["cells"][0]
        self.assertEqual(cell["status"], "missing")
        self.assertTrue(cell["partial_missing"])
        self.assertNotIn("未取到", cell["value"])
        self.assertTrue(any("关键槽位缺失" in e for e in validate_cells(matrix)))

    def test_p2_without_downgrade_proof_is_missing(self):
        matrix = _matrix()
        matrix["evidence"].append({
            "id": "DAG-EV-2", "source_kind": "web", "source": "media.test",
            "summary": "测试车 指导价 10 万元", "published_at": "2026-09-02",
            "verdict": "supported", "provenance_verified": True,
        })
        matrix["cells"].append({
            "model": "测试车", "dimension": "指导价", "value": "10",
            "status": "single_source", "receipt_id": "DAG-EV-2", "as_of": "2026-09-02",
        })
        canonicalize_matrix(matrix, dag_evidence=matrix["evidence"])
        cell = matrix["cells"][0]
        self.assertEqual(cell["status"], "missing")
        self.assertIn("P2 单源缺", cell["missing_reason"])
        self.assertTrue(any("关键槽位缺失" in e for e in validate_cells(matrix)))

    def test_sales_aggregate_only_accepts_integer_rounding(self):
        from utils.benchmark_validation import _sales_supported

        row = {"payload": {"storage_table": "sales", "status": "ok",
                           "matched": True, "model": "测试车",
                           "recent_3m_avg": 1442.7,
                           "items": [{"month": "2026-05", "sales_volume": 0}]}}
        rounded = {"model": "测试车", "dimension": "sales",
                   "value": "近3月均销量 1443 辆"}
        drifted = {"model": "测试车", "dimension": "sales",
                   "value": "近3月均销量 1388 辆"}
        self.assertTrue(_sales_supported(rounded, [row])[0])
        self.assertFalse(_sales_supported(drifted, [row])[0])

    def test_production_writers_use_single_entry(self):
        for rel in ("app.py", "skill_runtime/tools.py", "utils/benchmark_history.py"):
            text = (PROJECT_ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("benchmark_matrix_writer", text, rel)
            self.assertNotIn('benchmark-matrix.json").write_text', text, rel)
            self.assertNotIn("matrix_path, json.dumps(matrix", text, rel)


if __name__ == "__main__":
    unittest.main()
