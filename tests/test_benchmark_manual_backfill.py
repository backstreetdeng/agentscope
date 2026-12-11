# -*- coding: utf-8 -*-
"""重建不丢补数：矩阵重建后经唯一写入口自动回填，N7 指导价等格恢复原值与原回执。

测试走的是生产重建路径 ``utils.benchmark_matrix_writer.write_matrix``（所有板块
写矩阵的唯一入口），而不是直接调用回填函数：先把矩阵构造成“重建后”的状态
（人工补过的格回到 ``na``、MIIT-PZ 证据缺席），再由 write_matrix 落盘，断言
值与回执恢复、重复重建结果逐字节一致。
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from utils.benchmark_matrix_writer import contract_errors, write_matrix
from utils.benchmark_validation import validate_cells, validate_schema

PROJECT_ROOT = Path(__file__).resolve().parents[1]

DIMENSIONS = ["指导价", "仪表屏", "语音", "车机系统", "HUD", "芯片总算力", "辅助驾驶芯片"]

# 与 miit.ods_pz_detail_info 同形的行：{car_id: {pz_name: (raw_value, as_of)}}
STUB_ROWS = {
    "79283": {
        "厂商指导价(元)": ("15.69万\n计算器", "2026-12-06"),
        "液晶仪表尺寸": ("●10.25英寸", "2026-12-06"),
        "语音识别控制系统": ("●多媒体系统\n●导航\n●电话\n●空调\n●车窗\n"
                             "●座椅加热\n●座椅通风\n●座椅按摩", "2026-12-06"),
        "语音分区域唤醒识别": ("●四区域", "2026-12-06"),
        "车外语音交互": ("●", "2026-12-06"),
        "车载智能系统": ("●NISSAN OS", "2026-12-06"),
        "AR-HUD增强现实抬头显示": ("-", "2026-12-06"),
        "HUD抬头尺寸": ("-", "2026-12-06"),
    },
    "79413": {
        # Ray7 车机系统既有值来自座舱回执，不属于 MIIT-PZ 家族，回填不得覆盖
        "车载智能系统": ("●ADiGO", "2026-12-06"),
    },
    "78854": {
        "芯片总算力": ("-", "2026-12-06"),
    },
}


def _na_cell(model: str, dimension: str) -> dict:
    return {
        "model": model, "dimension": dimension, "value": "na", "status": "na",
        "receipt_id": "", "as_of": "", "source_tier": "missing",
        "source_type": "missing", "unit": "", "missing_reason": "该维度不适用（na）",
    }


def _rebuilt_matrix() -> dict:
    """模拟一次矩阵重建的产物：人工补过的格全部回到 na，MIIT-PZ 证据缺席。"""
    cells = [_na_cell("日产N7", dim) for dim in
             ("指导价", "仪表屏", "语音", "车机系统", "HUD", "辅助驾驶芯片")]
    cells.append(_na_cell("银河TT", "芯片总算力"))  # DB 侧该字段为 “-”，应保持 na
    cells.append({
        "model": "Ray7", "dimension": "车机系统", "value": "ADiGO 7.0",
        "status": "single_source", "receipt_id": "RCPT-COCKPIT-180", "as_of": "2026-11-28",
    })
    return {
        "run_id": "rebuild-fixture",
        "target_model": "Ray7",
        "generated_at": "2026-12-12T00:00:00",
        "dimensions": [{"name": dim, "category": "hard_spec", "anchor": "P0"}
                       for dim in DIMENSIONS],
        "models": [
            {"name": "Ray7", "is_target": True, "pool_evidence": ["RCPT-COCKPIT-180"]},
            {"name": "银河TT", "is_target": False, "pool_evidence": ["RCPT-COCKPIT-180"]},
            {"name": "日产N7", "is_target": False, "pool_evidence": ["RCPT-COCKPIT-180"]},
        ],
        "cells": cells,
        "evidence": [
            {"id": "RCPT-COCKPIT-180", "source_kind": "structured", "source": "cockpit.spec",
             "summary": "Ray7 车机系统 ADiGO 7.0", "published_at": "2026-11-28",
             "verdict": "supported", "provenance_verified": True, "tier": "P1"},
        ],
    }


def _cell(matrix: dict, model: str, dimension: str) -> dict:
    return next(c for c in matrix["cells"]
                if c["model"] == model and c["dimension"] == dimension)


class RebuildBackfillTests(unittest.TestCase):
    def _write(self, tmp: str, matrix: dict, calls: list[list[str]] | None = None) -> dict:
        path = Path(tmp) / "benchmark-matrix.json"

        def provider(car_ids: list[str]) -> dict:
            if calls is not None:
                calls.append(list(car_ids))
            return {car_id: STUB_ROWS.get(car_id, {}) for car_id in car_ids}

        write_matrix(path, matrix, backfill_provider=provider)
        return json.loads(path.read_text(encoding="utf-8-sig"))

    def test_rebuilt_matrix_restores_n7_guide_price_and_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._write(tmp, _rebuilt_matrix())
            cell = _cell(payload, "日产N7", "指导价")
            self.assertEqual(cell["status"], "confirmed")
            self.assertEqual(cell["value"], "15.69")
            self.assertEqual(cell["receipt_id"], "MIIT-PZ-79283-厂商指导价")
            self.assertEqual(cell["source_tier"], "P0")
            self.assertEqual(cell["source_type"], "structured")
            self.assertEqual(cell["as_of"], "2026-12-06")
            self.assertEqual(cell["missing_reason"], "")
            ids = [item.get("id") for item in payload["evidence"]]
            self.assertEqual(ids.count("MIIT-PZ-79283-厂商指导价"), 1)
            self.assertEqual(contract_errors(payload), [])
            self.assertEqual(validate_schema(payload), [])
            self.assertEqual(validate_cells(payload), [])

    def test_all_manual_fields_restored_in_one_rebuild(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._write(tmp, _rebuilt_matrix())
            expected = {
                "仪表屏": "10.25英寸",
                "语音": ("语音识别控制系统：多媒体系统/导航/电话/空调/车窗/座椅加热/"
                         "座椅通风/座椅按摩（四区域唤醒，支持车外语音）"),
                "车机系统": "NISSAN OS",
                "HUD": "无",
            }
            for dimension, value in expected.items():
                cell = _cell(payload, "日产N7", dimension)
                self.assertEqual(cell["value"], value, dimension)
                self.assertEqual(cell["status"], "confirmed", dimension)
                self.assertEqual(cell["receipt_id"],
                                 f"MIIT-PZ-79283-{dimension}", dimension)
            # DB 里没有值的字段保持 na，不凭空补
            self.assertEqual(_cell(payload, "日产N7", "辅助驾驶芯片")["status"], "na")
            self.assertEqual(_cell(payload, "银河TT", "芯片总算力")["status"], "na")

    def test_other_source_cell_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._write(tmp, _rebuilt_matrix())
            cell = _cell(payload, "Ray7", "车机系统")
            self.assertEqual(cell["value"], "ADiGO 7.0")
            self.assertEqual(cell["receipt_id"], "RCPT-COCKPIT-180")
            self.assertEqual(cell["status"], "single_source")

    def test_second_rebuild_is_byte_identical(self):
        """重建两次（都先掉回 na）→ 两次落盘逐字节一致，回执不漂移。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "benchmark-matrix.json"
            first = self._write(tmp, _rebuilt_matrix())
            first_text = path.read_text(encoding="utf-8-sig")
            second = self._write(tmp, _rebuilt_matrix())
            second_text = path.read_text(encoding="utf-8-sig")
            self.assertEqual(first_text, second_text)
            ids = [item.get("id") for item in second["evidence"]]
            self.assertEqual(ids.count("MIIT-PZ-79283-厂商指导价"), 1)
            self.assertEqual(_cell(first, "日产N7", "指导价")["receipt_id"],
                             _cell(second, "日产N7", "指导价")["receipt_id"])

    def test_write_entry_passes_car_ids_to_backfill(self):
        """写入口真的把矩阵里的车型映射成 car_id 交给回填（不是旁路调用）。"""
        calls: list[list[str]] = []
        with tempfile.TemporaryDirectory() as tmp:
            self._write(tmp, _rebuilt_matrix(), calls)
        self.assertTrue(calls, "写入口未调用回填")
        self.assertIn("79283", calls[0])
        self.assertIn("79413", calls[0])

    def test_no_known_model_skips_provider(self):
        """矩阵里没有四车时不触发任何 DB 查询，重建不会被拖慢。"""
        calls: list[list[str]] = []
        matrix = _rebuilt_matrix()
        for cell in matrix["cells"]:
            cell["model"] = "测试车"
        with tempfile.TemporaryDirectory() as tmp:
            self._write(tmp, matrix, calls)
        self.assertEqual(calls, [])


class DegradedBackfillTests(unittest.TestCase):
    """数据库不可达：重建继续，但必须留痕，且门禁不得静默放行。"""

    @staticmethod
    def _boom(_car_ids: list[str]) -> dict:
        raise RuntimeError("could not connect to server: Connection refused")

    def test_degraded_run_keeps_building_and_records_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "benchmark-matrix.json"
            write_matrix(path, _rebuilt_matrix(), backfill_provider=self._boom)
            self.assertTrue(path.exists(), "数据库不可达不应中断重建落盘")
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
            self.assertEqual(len(payload["backfill_degraded"]), 1)
            record = payload["backfill_degraded"][0]
            self.assertEqual(record["type"], "backfill_degraded")
            self.assertIn("Connection refused", record["reason"])
            self.assertTrue(record["occurred_at"])
            self.assertIn("指导价", record["fields"])
            self.assertIn("日产N7", record["models"])
            self.assertGreaterEqual(record["cells_pending"], 6)
            # 重建不中断 ≠ 允许伪造：该补没补上的格仍是 na
            self.assertEqual(_cell(payload, "日产N7", "指导价")["status"], "na")
            self.assertEqual(validate_schema(payload), [])

    def test_recovery_clears_stale_degraded_record(self):
        matrix = _rebuilt_matrix()
        matrix["backfill_degraded"] = [{"type": "backfill_degraded", "reason": "旧记录"}]
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._write_ok(tmp, matrix)
        self.assertEqual(payload["backfill_degraded"], [])
        self.assertEqual(_cell(payload, "日产N7", "指导价")["status"], "confirmed")

    @staticmethod
    def _write_ok(tmp: str, matrix: dict) -> dict:
        path = Path(tmp) / "benchmark-matrix.json"

        def provider(car_ids: list[str]) -> dict:
            return {car_id: STUB_ROWS.get(car_id, {}) for car_id in car_ids}

        write_matrix(path, matrix, backfill_provider=provider)
        return json.loads(path.read_text(encoding="utf-8-sig"))

    def _gate(self, tmp: Path, matrix_payload: dict | None) -> subprocess.CompletedProcess:
        counts = {"judgments": {"qualified": 99}, "sources": {"qualified": 99},
                  "figures": {"html_figures": 9, "md_images": 0}}
        thresholds = {"targets": {"judgments": 19, "sources": 48, "figures": 5}}
        (tmp / "counts.json").write_text(json.dumps(counts), encoding="utf-8")
        (tmp / "thresholds.json").write_text(json.dumps(thresholds), encoding="utf-8")
        command = [sys.executable, "-B", "scripts/check_delivery_lines.py",
                   "--counts", str(tmp / "counts.json"),
                   "--thresholds", str(tmp / "thresholds.json")]
        if matrix_payload is not None:
            matrix_path = tmp / "matrix.json"
            matrix_path.write_text(json.dumps(matrix_payload, ensure_ascii=False), encoding="utf-8")
            command += ["--matrix", str(matrix_path)]
        return subprocess.run(command, cwd=PROJECT_ROOT, capture_output=True, text=True,
                              encoding="utf-8")

    def test_gate_fails_when_backfill_degraded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "benchmark-matrix.json"
            write_matrix(path, _rebuilt_matrix(), backfill_provider=self._boom)
            degraded = json.loads(path.read_text(encoding="utf-8-sig"))
            # 三条线都过（J/S/F=99/99/9），唯一问题是回填降级 → 必须 fail
            result = self._gate(Path(tmp), degraded)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("FAIL backfill_degraded", result.stdout)
        self.assertIn("Connection refused", result.stdout)
        self.assertIn("待补格数", result.stdout)

    def test_gate_passes_when_backfill_healthy(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = self._write_ok(tmp, _rebuilt_matrix())
            result = self._gate(Path(tmp), payload)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("backfill_degraded: 0 条", result.stdout)
        self.assertIn("PASS", result.stdout)

    def test_gate_fails_when_matrix_never_went_through_writer(self):
        with tempfile.TemporaryDirectory() as tmp:
            matrix = _rebuilt_matrix()  # 手工构造，没有 backfill_degraded 字段
            result = self._gate(Path(tmp), matrix)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("未经 utils.benchmark_matrix_writer.write_matrix", result.stdout)


if __name__ == "__main__":
    unittest.main()
