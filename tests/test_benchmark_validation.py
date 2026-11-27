"""S5/MKT-003 单测：交叉校验规则库 + So What 强制证据回溯 + 三源接入。"""
import asyncio
import copy
import json
import unittest

from agents.benchmark_agent import _NotConnectedTool, build_benchmark_data_source_tools

from utils.benchmark_validation import (
    check_report_conclusions,
    check_report_sections,
    validate_cells,
    validate_matrix,
    validate_p0_anchor,
    validate_price_tiers,
    validate_schema,
    validate_so_what,
)


def _valid_matrix() -> dict:
    return {
        "run_id": "r1",
        "target_model": "宋PLUS EV",
        "generated_at": "2026-11-02T00:00:00",
        "dimensions": [
            {"name": "纯电续航", "category": "hard_spec", "anchor": "P0"},
            {"name": "整备质量", "category": "hard_spec", "anchor": "P0"},
            {"name": "指导价", "category": "market", "anchor": "P1"},
            {"name": "限时价", "category": "market", "anchor": "P1"},
        ],
        "models": [
            {"name": "宋PLUS EV", "is_target": True, "pool_evidence": ["R001"]},
            {"name": "元PLUS", "is_target": False, "pool_evidence": ["R001"]},
        ],
        "cells": [
            {"model": "宋PLUS EV", "dimension": "纯电续航", "value": "605", "unit": "km",
             "status": "confirmed", "receipt_id": "R001", "as_of": "2026-09-01", "source_tier": "P0", "note": ""},
            {"model": "宋PLUS EV", "dimension": "整备质量", "value": "1885", "unit": "kg",
             "status": "single_source", "receipt_id": "R001", "as_of": "2026-09-01", "source_tier": "P0", "note": ""},
            {"model": "宋PLUS EV", "dimension": "指导价", "value": "16.98", "unit": "万元",
             "status": "confirmed", "receipt_id": "R002", "as_of": "2026-09-01", "source_tier": "P1", "note": ""},
            {"model": "宋PLUS EV", "dimension": "限时价", "value": "15.98", "unit": "万元",
             "status": "single_source", "receipt_id": "R002", "as_of": "2026-09-01", "source_tier": "P1", "note": ""},
        ],
        "so_what": [
            {
                "finding": "目标车型限时价 15.98 万元，较指导价 16.98 万元低 1.0 万，对同价格带竞品形成直接价格压力",
                "type": "threat",
                "confidence": "medium",
                "evidence_receipt_ids": ["R002"],
                "horizon": "short_term",
            },
        ],
    }


class SchemaTests(unittest.TestCase):
    def test_valid_matrix_passes(self):
        self.assertEqual(validate_schema(_valid_matrix()), [])

    def test_missing_required_field_fails(self):
        m = _valid_matrix()
        del m["generated_at"]
        self.assertTrue(any("generated_at" in e for e in validate_schema(m)))


class CellTests(unittest.TestCase):
    def test_non_na_cell_missing_receipt_fails(self):
        m = _valid_matrix()
        del m["cells"][3]["receipt_id"]
        self.assertTrue(validate_cells(m))

    def test_disputed_cell_needs_conflict_type(self):
        m = _valid_matrix()
        m["cells"][3]["status"] = "disputed"
        m["cells"][3]["note"] = ""
        self.assertTrue(any("disputed" in e for e in validate_cells(m)))

    def test_na_cell_needs_no_receipt(self):
        m = _valid_matrix()
        m["cells"][3]["status"] = "na"
        m["cells"][3]["value"] = None
        del m["cells"][3]["receipt_id"]
        self.assertFalse(any("限时价" in e for e in validate_cells(m)))


class P0AnchorTests(unittest.TestCase):
    def test_hard_param_must_be_p0(self):
        m = _valid_matrix()
        m["cells"][0]["source_tier"] = "P1"
        self.assertTrue(any("纯电续航" in e and "P0" in e for e in validate_p0_anchor(m)))

    def test_insufficient_needs_note(self):
        m = _valid_matrix()
        m["cells"][1]["status"] = "insufficient"
        m["cells"][1]["note"] = ""
        self.assertTrue(any("无申报" in e for e in validate_p0_anchor(m)))

    def test_valid_hard_params_pass(self):
        self.assertEqual(validate_p0_anchor(_valid_matrix()), [])


class PriceTierTests(unittest.TestCase):
    def test_single_price_dimension_fails(self):
        m = _valid_matrix()
        m["dimensions"].append({"name": "价格", "category": "market", "anchor": "P1"})
        self.assertTrue(validate_price_tiers(m))

    def test_tiered_price_passes(self):
        self.assertEqual(validate_price_tiers(_valid_matrix()), [])


class SoWhatTests(unittest.TestCase):
    def test_valid_so_what_passes(self):
        self.assertEqual(validate_so_what(_valid_matrix()), [])

    def test_missing_so_what_fails(self):
        m = _valid_matrix()
        del m["so_what"]
        self.assertTrue(any("So What" in e for e in validate_so_what(m)))

    def test_so_what_without_evidence_fails(self):
        m = _valid_matrix()
        m["so_what"][0]["evidence_receipt_ids"] = []
        self.assertTrue(any("evidence_receipt_ids" in e for e in validate_so_what(m)))

    def test_unknown_receipt_fails(self):
        m = _valid_matrix()
        m["so_what"][0]["evidence_receipt_ids"] = ["R999"]
        self.assertTrue(any("R999" in e for e in validate_so_what(m)))

    def test_vague_conclusion_fails(self):
        m = _valid_matrix()
        m["so_what"][0]["finding"] = "市场竞争日趋激烈，需加强产品力"
        self.assertTrue(any("所以呢" in e or "空泛" in e for e in validate_so_what(m)))

    def test_untraceable_number_fails(self):
        m = _valid_matrix()
        m["so_what"][0]["finding"] = "目标车型限时价 15.98 万元，较指导价 16.98 万元低 3.0 万，形成价格压力"
        self.assertTrue(any("查无出处" in e for e in validate_so_what(m)))

    def test_optional_so_what_when_not_required(self):
        m = _valid_matrix()
        del m["so_what"]
        self.assertEqual(validate_so_what(m, require=False), [])

    def test_dag_evidence_id_not_treated_as_number(self):
        m = _valid_matrix()
        m["evidence"] = [{"id": "DAG-EV-077", "receipt_ids": ["R002"]}]
        m["so_what"][0]["evidence_receipt_ids"] = ["DAG-EV-077"]
        m["so_what"][0]["finding"] += "（DAG-EV-077）"
        self.assertEqual(validate_so_what(m), [])

    def test_rcpt_evidence_ids_recognized(self):
        m = _valid_matrix()
        m["evidence"] = [{"id": "RCPT-P0-001", "receipt_ids": ["R002"]}]
        m["so_what"][0]["evidence_receipt_ids"] = ["RCPT-P0-001"]
        m["so_what"][0]["finding"] += " `[RCPT-P0-001]`"
        self.assertEqual(validate_so_what(m), [])
        report = "## 结论\n- 目标车型限时价 15.98 万元，较指导价 16.98 万元低 1.0 万，形成压力 `[RCPT-P0-001]`\n"
        result = check_report_conclusions(report, m)
        self.assertEqual(result["passed"], 1)


class ReportCheckTests(unittest.TestCase):
    def test_conclusions_are_checked_and_failures_marked(self):
        report = (
            "## 结论先行\n"
            "- 目标车型限时价 15.98 万元，较指导价 16.98 万元低 1.0 万，对竞品形成价格压力（R002）\n"
            "- 市场竞争日趋激烈，需加强产品力\n"
            "\n## 数据缺口\n"
            "- 问卷源未接入\n"
        )
        result = check_report_conclusions(report, _valid_matrix())
        self.assertEqual(result["checked"], 2)
        self.assertEqual(result["passed"], 1)
        failed = [item for item in result["items"] if not item["passed"]]
        self.assertEqual(len(failed), 1)
        self.assertTrue(failed[0]["issues"])

    def test_unknown_evidence_in_conclusion_fails(self):
        report = "## 结论\n- 目标车型限时价 15.98 万元，较指导价 16.98 万元低 1.0 万，形成压力（R999）\n"
        result = check_report_conclusions(report, _valid_matrix())
        self.assertEqual(result["passed"], 0)
        self.assertTrue(any("R999" in issue for issue in result["items"][0]["issues"]))

    def test_no_conclusion_section_returns_empty(self):
        result = check_report_conclusions("## 数据缺口\n- 口碑源未接入\n", _valid_matrix())
        self.assertEqual(result["checked"], 0)
        self.assertEqual(result["items"], [])

    def test_slug_and_shorthand_receipts_are_recognized(self):
        # 实际矩阵回执为 R-P0-B10-540/610、miit:78452 这类写法，校验器须按整体识别。
        m = _valid_matrix()
        m["cells"][0]["receipt_id"] = ["R-P0-B10-540/610", "miit:78452"]
        report = (
            "## 结论先行\n"
            "- 目标车型纯电续航 605km，领先同价格带竞品（R-P0-B10-540/610）。\n"
            "- 目标车型纯电续航 605km，显著高于竞品均值（miit:78452）。\n"
        )
        result = check_report_conclusions(report, m)
        self.assertEqual(result["checked"], 2)
        self.assertEqual(result["passed"], 2, result["items"])

    def test_known_receipt_literal_variants_are_accepted(self):
        # 矩阵回执可能是 P0-B10-RANGE 这类自定义前缀，结论逐字引用且能命中矩阵即视为有效证据。
        m = _valid_matrix()
        m["cells"][0]["receipt_id"] = ["P0-B10-RANGE"]
        report = "## 结论先行\n- 目标车型纯电续航 605km，领先同价格带竞品（P0-B10-RANGE）。\n"
        result = check_report_conclusions(report, m)
        self.assertEqual(result["passed"], 1, result["items"])

    def test_numbers_inside_receipt_ids_are_not_claims(self):
        # MIIT-77820/77819 这类回执里的数字是编号，不应被当成正文数字核对。
        m = _valid_matrix()
        m["cells"][0]["receipt_id"] = ["MIIT-77820/77819"]
        report = "## 结论先行\n- 目标车型纯电续航 605km，领先同价格带竞品（MIIT-77820/77819）。\n"
        result = check_report_conclusions(report, m)
        self.assertEqual(result["passed"], 1, result["items"])

    def test_unit_denominator_100km_not_treated_as_claim(self):
        # 真实报告里的 “kWh/100km” 中 100 是单位分母，不是需回溯的数据。
        m = _valid_matrix()
        m["cells"] = [
            {"model": "海狮05 EV", "dimension": "百公里耗电量", "value": "11.8–12.1", "unit": "kWh/100km",
             "status": "confirmed", "receipt_id": ["MIIT-HS05-540/630"], "as_of": "2026-11-02",
             "source_tier": "P0", "note": ""},
            {"model": "零跑B10", "dimension": "百公里耗电量", "value": "12.6", "unit": "kWh/100km",
             "status": "confirmed", "receipt_id": ["MIIT-B10-540/610"], "as_of": "2026-11-02",
             "source_tier": "P0", "note": ""},
        ]
        report = (
            "## 结论先行\n"
            "- 海狮05 EV 百公里耗电量 11.8–12.1 kWh/100km 为三款最低，对注重能耗的用户构成压力"
            "（证据：MIIT-HS05-540/630、MIIT-B10-540/610）。\n"
        )
        result = check_report_conclusions(report, m)
        self.assertEqual(result["passed"], 1, result["items"])

    def test_dimension_reading_is_not_conclusion_section(self):
        # “分维度判读”是分维度章节，其条目不应被当作结论校验。
        report = (
            "## 四、分维度判读\n"
            "- 零跑B10：实测续航 540km\n"
            "- 竞品：实测续航 430km\n"
            "\n## 一、结论先行\n"
            "- 目标车型限时价 15.98 万元，较指导价 16.98 万元低 1.0 万，对竞品形成价格压力（R002）\n"
        )
        result = check_report_conclusions(report, _valid_matrix())
        self.assertEqual(result["checked"], 1)
        self.assertEqual(result["passed"], 1)


class AggregateTests(unittest.TestCase):
    def test_valid_matrix_fully_passes(self):
        self.assertEqual(validate_matrix(_valid_matrix()), [])

    def test_bad_matrix_accumulates_failures(self):
        m = _valid_matrix()
        del m["cells"][0]["receipt_id"]
        m["cells"][0]["source_tier"] = "P1"
        failures = validate_matrix(m)
        self.assertTrue(failures)

    def test_matrix_without_so_what_fails_by_default(self):
        m = _valid_matrix()
        del m["so_what"]
        self.assertTrue(validate_matrix(m))


class DataSourceTests(unittest.TestCase):
    def test_interview_and_survey_tools_are_wired(self):
        tools, status = build_benchmark_data_source_tools()
        names = {tool.name for tool in tools}
        self.assertIn("interview_evidence_search", names)
        self.assertIn("battle_search", names)
        self.assertIn("competitor_compare", names)
        self.assertIn("choose_reason_matrix", names)
        self.assertEqual(set(status), {"interview", "survey"})

    def test_not_connected_tool_returns_explicit_status(self):
        tool = _NotConnectedTool("probe", "探针", "访谈", "库连接失败")
        chunk = asyncio.run(tool.call())
        payload = json.loads(chunk.content[0].text)
        self.assertEqual(payload["status"], "not_connected")
        self.assertEqual(payload["source"], "访谈")
        self.assertIn("库连接失败", payload["reason"])


class ConfigEvidenceTests(unittest.TestCase):
    def _with_config(self) -> dict:
        m = _valid_matrix()
        m["dimensions"].append({"name": "关键配置", "category": "config", "anchor": "P1"})
        m["cells"].append(
            {"model": "宋PLUS EV", "dimension": "关键配置", "value": "800V", "unit": "",
             "status": "confirmed", "receipt_id": "https://www.byd.com/config", "as_of": "2026-11-01",
             "source_tier": "P1", "evidence_origin": "oem_config",
             "source_url": "https://www.byd.com/config", "note": ""}
        )
        return m

    def test_config_cell_with_official_origin_passes(self):
        self.assertEqual(validate_matrix(self._with_config()), [])

    def test_config_cell_without_origin_fails(self):
        m = self._with_config()
        del m["cells"][-1]["evidence_origin"]
        failures = validate_matrix(m)
        self.assertTrue(any("evidence_origin" in item for item in failures), failures)

    def test_config_cell_with_media_tier_fails(self):
        m = self._with_config()
        m["cells"][-1]["source_tier"] = "P2"
        failures = validate_matrix(m)
        self.assertTrue(any("官方配置页" in item for item in failures), failures)

    def test_pending_claim_in_conclusion_fails(self):
        m = self._with_config()
        m["pending_verification"] = [
            {"claim": "5C 超充", "model": "宋PLUS EV", "reason": "仅媒体转述，无官方配置页", "as_of": "2026-11-01"}
        ]
        report = "## 结论先行\n- 目标车型纯电续航 605km，且支持 5C 超充，形成补能优势（R001）\n"
        result = check_report_conclusions(report, m)
        self.assertEqual(result["passed"], 0)
        self.assertTrue(any("待核" in issue for issue in result["items"][0]["issues"]))


class ReportSectionGateTests(unittest.TestCase):
    def _report(self) -> str:
        return """# 报告

## 1. 结论先行
- 目标车型纯电续航 605km，领先竞品（R001）

## 2. 目标与竞品池
- 目标车型 / 元PLUS，价格带重叠（R001）

## 3. 数据与口径
- 全域数据截至 2026-11-01

## 4. 分维度判读
- 续航维度：目标车型领先

## 5. 档位判断
- 位于 15–20 万级

## 6. 证据索引
- R001 ↔ 工信部公告

## 7. 数据缺口
- 无
"""

    def test_complete_report_passes(self):
        result = check_report_sections(self._report())
        self.assertTrue(result["passed"], result)
        self.assertEqual(len(result["sections"]), 7)

    def test_missing_section_is_listed(self):
        report = self._report().replace("## 5. 档位判断\n- 位于 15–20 万级\n", "")
        result = check_report_sections(report)
        self.assertFalse(result["passed"])
        self.assertIn("5 档位判断", result["missing"])

    def test_empty_section_is_listed(self):
        report = self._report().replace("## 6. 证据索引\n- R001 ↔ 工信部公告\n", "## 6. 证据索引\n")
        result = check_report_sections(report)
        self.assertFalse(result["passed"])
        self.assertIn("6 证据索引", result["empty"])


if __name__ == "__main__":
    unittest.main()
