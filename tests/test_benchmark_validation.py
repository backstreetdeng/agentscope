"""S5/MKT-003 单测：交叉校验规则库 + So What 强制证据回溯 + 三源接入。"""
import asyncio
import copy
import json
import tempfile
import unittest
from pathlib import Path

from agents.benchmark_agent import _NotConnectedTool, build_benchmark_data_source_tools

from utils.benchmark_validation import (
    close_conclusion_chains,
    check_report_conclusions,
    check_report_depth,
    check_report_sales_labels,
    annotate_consumption_basis,
    annotate_sales_months,
    collect_so_what_defects,
    fill_missing_config_origins,
    normalize_aligned_price_band,
    rebind_cell_receipts,
    validate_aligned_price_band,
    validate_cell_provenance,
    validate_consumption_basis,
    validate_comparison_levels,
    validate_competitor_recommendation,
    validate_pool_scope,
    validate_board_coverage,
    check_report_sections,
    validate_cells,
    validate_matrix,
    validate_p0_anchor,
    validate_policy_evidence,
    validate_price_tiers,
    validate_sales_labels,
    validate_schema,
    validate_so_what,
    _conclusion_lines,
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
             "status": "confirmed", "receipt_id": "R001", "as_of": "2026-09-01",
             "source_tier": "P0", "source_type": "structured", "missing_reason": "", "note": ""},
            {"model": "宋PLUS EV", "dimension": "整备质量", "value": "1885", "unit": "kg",
             "status": "single_source", "receipt_id": "R001", "as_of": "2026-09-01",
             "source_tier": "P0", "source_type": "structured", "missing_reason": "", "note": ""},
            {"model": "宋PLUS EV", "dimension": "指导价", "value": "16.98", "unit": "万元",
             "status": "confirmed", "receipt_id": "R002", "as_of": "2026-09-01",
             "source_tier": "P1", "source_type": "online", "missing_reason": "", "note": ""},
            {"model": "宋PLUS EV", "dimension": "限时价", "value": "15.98", "unit": "万元",
             "status": "single_source", "receipt_id": "R002", "as_of": "2026-09-01",
             "source_tier": "P1", "source_type": "online", "missing_reason": "", "note": ""},
        ],
        # 等级只由台账派生：R001=工信部结构化 P0，R002=官方配置页 P1。
        "evidence": [
            {"id": "R001", "source_kind": "structured", "source": "miit.test",
             "summary": "宋PLUS EV 纯电续航 605km 整备质量 1885kg", "published_at": "2026-09-01"},
            {"id": "R002", "source_name": "官方配置页", "source": "test",
             "summary": "宋PLUS EV 指导价 16.98 万 限时价 15.98 万", "published_at": "2026-09-01"},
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
        m["cells"][3]["source_tier"] = "missing"
        m["cells"][3]["source_type"] = "missing"
        m["cells"][3]["missing_reason"] = "该维度不适用"
        del m["cells"][3]["receipt_id"]
        self.assertFalse(any("限时价" in e for e in validate_cells(m)))


class P0AnchorTests(unittest.TestCase):
    def _p1_cell_matrix(self) -> dict:
        m = _valid_matrix()
        m["evidence"].append({
            "id": "R-P1", "source_name": "官方配置页",
            "summary": "宋PLUS EV CLTC纯电续航 605km", "published_at": "2026-09-02",
        })
        m["cells"][0]["receipt_id"] = "R-P1"
        return m

    def test_hard_param_p1_without_proof_fails(self):
        m = self._p1_cell_matrix()
        self.assertTrue(any("纯电续航" in e and "取源尝试" in e for e in validate_p0_anchor(m)))

    def test_hard_param_p1_with_exhaustion_proof_passes(self):
        m = self._p1_cell_matrix()
        cell = m["cells"][0]
        cell["source_attempts"] = [{
            "tier": "P0", "source": "miit.ods_pz_detail_info",
            "query": "car_id=77419 AND pz_name='CLTC纯电续航里程'",
            "result": "empty", "detail": "返回 0 行",
        }]
        cell["downgraded"] = True
        cell["downgrade_reason"] = "P0 无申报值，降级 P1 官方配置页"
        self.assertFalse(
            [e for e in validate_p0_anchor(m) if "纯电续航" in e],
            validate_p0_anchor(m))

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


class ConclusionBindingTests(unittest.TestCase):
    """结论数字必须与所引回执同格、实体一致；跨实体同值不算通过。"""

    def test_cross_entity_same_value_does_not_pass(self):
        m = {
            "run_id": "r1",
            "target_model": "零跑B10",
            "generated_at": "2026-12-02T00:00:00",
            "dimensions": [{"name": "指导价", "category": "market", "anchor": "P1"}],
            "models": [
                {"name": "零跑B10", "is_target": True, "pool_evidence": ["R-ZERO"]},
                {"name": "铂智3X", "is_target": False, "pool_evidence": ["R-BOZHI"]},
            ],
            "cells": [
                {"model": "零跑B10", "dimension": "指导价", "value": "14.98", "status": "confirmed",
                 "receipt_id": "R-ZERO", "as_of": "2026-12-02", "source_tier": "P1"},
                {"model": "铂智3X", "dimension": "指导价", "value": "14.98", "status": "confirmed",
                 "receipt_id": "R-BOZHI", "as_of": "2026-12-02", "source_tier": "P1"},
            ],
        }
        report = "## 结论先行\n\n- 零跑B10 指导价14.98万元，高于同级，价格压力加大（R-BOZHI）。\n"
        result = check_report_conclusions(report, m)
        self.assertEqual(result["passed"], 0)
        self.assertTrue(any("其他车型" in issue or "实体" in issue for issue in result["items"][0]["issues"]))

    def test_number_and_receipt_must_share_cell(self):
        m = {
            "run_id": "r1",
            "target_model": "零跑B10",
            "generated_at": "2026-12-02T00:00:00",
            "dimensions": [{"name": "车长", "category": "market", "anchor": "P1"}],
            "models": [
                {"name": "零跑B10", "is_target": True, "pool_evidence": ["R-CELL"]},
            ],
            "cells": [
                {"model": "零跑B10", "dimension": "车长", "value": "4515", "status": "confirmed",
                 "receipt_id": "R-CELL", "as_of": "2026-12-02", "source_tier": "P1"},
                {"model": "零跑B10", "dimension": "车长", "value": "4500", "status": "confirmed",
                 "receipt_id": "R-REPORT", "as_of": "2026-12-02", "source_tier": "P1"},
            ],
        }
        report = "## 结论先行\n\n- 零跑B10 车长4515mm，领先同级，空间占优（R-REPORT）。\n"
        result = check_report_conclusions(report, m)
        self.assertEqual(result["passed"], 0)
        self.assertTrue(any("4515" in issue and "不在同一单元格" in issue for issue in result["items"][0]["issues"]))


class NumberParsingTests(unittest.TestCase):
    """千分位数字必须整体识别，不能切成 5 和 325。"""

    def test_thousands_separator_is_single_number(self):
        from utils.benchmark_validation import _numbers_in_text
        self.assertEqual(_numbers_in_text("5,325"), [5325.0])
        self.assertEqual(_numbers_in_text("近3月均值 5,483.7 辆"), [3.0, 5483.7])

    def test_thousands_number_matches_matrix_cell(self):
        m = {
            "run_id": "r1",
            "target_model": "零跑B10",
            "generated_at": "2026-12-02T00:00:00",
            "dimensions": [{"name": "月销量", "category": "market", "anchor": "P1"}],
            "models": [{"name": "零跑B10", "is_target": True, "pool_evidence": ["R-SALES"]}],
            "cells": [
                {"model": "零跑B10", "dimension": "月销量", "value": "5,325", "unit": "辆",
                 "status": "confirmed", "receipt_id": "R-SALES", "as_of": "2026-05",
                 "source_tier": "P1", "note": "库内数据｜批次 20261130"},
            ],
        }
        report = "## 结论先行\n- 零跑B10 月销量 5,325 辆，高于竞品，销量优势明显（R-SALES）。\n"
        result = check_report_conclusions(report, m)
        self.assertEqual(result["passed"], 1, result["items"])


class GateUnificationRegressionTests(unittest.TestCase):
    """P0-4 回归锁定：So What 门禁必须挂在 validate_matrix 上，且可显式关闭。"""

    def _matrix(self):
        return {
            "contract_version": "mkt001-v1",
            "run_id": "r1",
            "target_model": "A",
            "generated_at": "2026-12-10T00:00:00",
            "dimensions": [],
            "models": [],
            "cells": [],
            "evidence": [],
        }

    def test_validate_matrix_includes_so_what_gate(self):
        from utils.benchmark_validation import validate_matrix

        failures = validate_matrix(self._matrix())
        self.assertTrue(any("缺少 So What" in item for item in failures))

    def test_require_so_what_false_skips_gate(self):
        from utils.benchmark_validation import validate_matrix

        failures = validate_matrix(self._matrix(), require_so_what=False)
        self.assertFalse(any("缺少 So What" in item for item in failures))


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

    def test_unknown_receipt_is_assembly_defect_not_failure(self):
        # 矩阵外编号是装配缺陷（不拦交付），不再作为 validate_so_what 的失败项。
        m = _valid_matrix()
        m["so_what"][0]["evidence_receipt_ids"] = ["R999"]
        self.assertEqual(validate_so_what(m), [])
        defects = collect_so_what_defects(m)
        self.assertEqual(len(defects), 1)
        self.assertEqual(defects[0]["code"], "so_what_receipt_out_of_matrix")
        self.assertFalse(defects[0]["blocking"])
        self.assertIn("R999", defects[0]["message"])
        self.assertIn("矩阵内回执", defects[0]["fix"])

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

    def test_empty_cells_fail_delivery(self):
        """矩阵没有任何格时不得通过：历史后门是 cells=0 仍判 passed。"""
        m = _valid_matrix()
        m["cells"] = []
        m["so_what"][0]["finding"] = "目标车型与竞品相比座舱体验领先，建议优先投放"
        failures = validate_matrix(m)
        self.assertTrue(any("cells=0" in item for item in failures), failures)

    def test_all_missing_cells_fail_delivery(self):
        """全部格 missing/na 时不得通过：无可用数据不能算交付。"""
        m = _valid_matrix()
        for cell in m["cells"]:
            cell.update({
                "status": "missing", "value": "", "receipt_id": "", "as_of": "",
                "source_tier": "missing", "source_type": "missing",
                "missing_reason": "无数据",
            })
        m["so_what"][0]["finding"] = "目标车型与竞品相比座舱体验领先，建议优先投放"
        failures = validate_matrix(m)
        self.assertTrue(any("全部单元格" in item for item in failures), failures)

    def test_required_board_without_usable_cells_fails(self):
        """板块 cells=0 或全 missing 时阻断，复现 cockpit 合并后 0 格仍放行。"""
        failures = validate_board_coverage(
            _valid_matrix(), {"cockpit": ("座舱芯片", "车机系统")},
        )
        self.assertTrue(any("板块 cockpit" in item for item in failures), failures)

    def test_conclusion_without_receipt_fails(self):
        """结论没有内联回执时不得通过证据校验。"""
        report = "## 结论先行\n- 目标车型智能座舱芯片为 8295P，领先竞品\n"
        result = check_report_conclusions(report, _valid_matrix())
        self.assertEqual(result["checked"], 1)
        self.assertEqual(result["passed"], 0)
        self.assertTrue(
            any("缺少证据引用" in issue for issue in result["items"][0]["issues"]),
            result["items"],
        )


class SalesLabelGateTests(unittest.TestCase):
    def _matrix(self) -> dict:
        return {
            "dimensions": [{"name": "月销量", "category": "market", "anchor": "P1"}],
            "models": [{"name": "问界M8"}],
            "cells": [
                {
                    "model": "问界M8",
                    "dimension": "月销量",
                    "value": "1498",
                    "unit": "辆",
                    "status": "confirmed",
                    "receipt_id": "R-DBSALES-20260928-06",
                    "as_of": "2026-08",
                    "source_tier": "P1",
                    "note": "库内数据｜public.new_car_monthly_sales｜批次 20260928｜截止 2026-08",
                },
            ],
        }

    def test_month_and_batch_present_passes(self):
        self.assertEqual(validate_sales_labels(self._matrix()), [])

    def test_missing_month_fails(self):
        m = self._matrix()
        m["cells"][0]["as_of"] = "2026"
        m["cells"][0]["note"] = "库内数据｜public.new_car_monthly_sales｜批次 20260928"
        self.assertTrue(any("截止月份" in e for e in validate_sales_labels(m)))

    def test_missing_batch_fails(self):
        m = self._matrix()
        m["cells"][0]["note"] = "库内数据｜public.new_car_monthly_sales｜截止 2026-08"
        self.assertTrue(any("批次" in e for e in validate_sales_labels(m)))

    def test_report_sales_without_month_fails(self):
        result = check_report_sales_labels("- 最新月销量 1498 辆，较竞品下滑。")
        self.assertFalse(result["passed"])
        result = check_report_sales_labels("- 2026-08 销量 1498 辆（批次 20260928），较竞品下滑。")
        self.assertTrue(result["passed"])

    def test_report_sales_without_batch_passes(self):
        # 导入批次属于内部标识，报告正文只写截止月份，不再要求批次。
        result = check_report_sales_labels("- 2026-08 销量 1498 辆，较竞品下滑。")
        self.assertTrue(result["passed"])
        self.assertFalse(any("批次" in issue for issue in result["issues"]))

    def test_annotate_sales_months_from_matrix(self):
        matrix = {
            "dimensions": [{"name": "月销量"}],
            "cells": [{
                "model": "A", "dimension": "月销量", "value": "5930",
                "status": "confirmed", "receipt_id": "R1", "as_of": "2026-05",
            }],
        }
        report = "销量优先级建议：银河TT（5930 辆/月均）为第一优先对标对象。"
        fixed, count = annotate_sales_months(report, matrix)
        self.assertEqual(count, 1)
        self.assertIn("销量截止 2026-05", fixed)
        self.assertTrue(check_report_sales_labels(fixed, matrix)["passed"])

    def test_report_sales_table_accepts_bare_batch_id(self):
        # 表体只写批次 ID（20261130-…）也是可追溯的导入批次，不应强制“批次”二字。
        report = (
            "| 凭证 | 车型 | 2026-05 销量 | 近3月均值 | 导入批次 |\n"
            "|---|---|---|---|---|\n"
            "| R1 | 零跑B10 | 5325辆 | 5483.7辆 | 20261130-58632245d8de |\n"
        )
        self.assertTrue(check_report_sales_labels(report)["passed"])

    def test_model_name_digit_not_treated_as_sales(self):
        result = check_report_sales_labels("- 问界M8 销量下行，产品力承压。")
        self.assertTrue(result["passed"])

    def test_section_heading_month_covers_rows(self):
        report = "### 4.3 2026-08 月销量（批次 20260928）\n- 问界M8 1498 辆\n"
        self.assertTrue(check_report_sales_labels(report)["passed"])

    def test_batch_number_not_treated_as_sales(self):
        report = "### 交付说明\n月销量数据已写入，批次 20260928，共 10 维。\n"
        self.assertTrue(check_report_sales_labels(report)["passed"])


class DerivedMetricTests(unittest.TestCase):
    def test_shared_formulas(self):
        from utils.benchmark_derived import (
            battery_mass_ratio, converted_consumption, eval_formula, highway_estimate,
            range_per_mass, total_overhang, wheelbase_ratio,
        )
        self.assertEqual(battery_mass_ratio(60.8, 1690), 35.98)
        self.assertEqual(converted_consumption(60.8, 540), 11.26)
        self.assertEqual(range_per_mass(540, 1690), 319.53)
        self.assertEqual(highway_estimate(630), 409.5)
        self.assertEqual(wheelbase_ratio(2735, 4515), 60.58)
        self.assertEqual(total_overhang(4515, 2735), 1780.0)
        self.assertAlmostEqual(eval_formula("60.8/1690*1000"), 35.9763, places=3)
        self.assertIsNone(eval_formula("60.8/0"))
        self.assertIsNone(eval_formula("abc"))
        self.assertAlmostEqual(eval_formula("(0.0792-0.0588)*10000"), 204.0, places=6)
        self.assertAlmostEqual(eval_formula("(13.2/9.8-1)*100"), 34.6939, places=3)
        self.assertEqual(eval_formula("2+3*4"), 14.0)

    def test_chained_formula_after_zai(self):
        from utils.benchmark_derived import eval_formula

        self.assertAlmostEqual(
            eval_formula("62.98 - 80.02；再 / 80.02 * 100"), -21.2946, places=3
        )
        self.assertAlmostEqual(eval_formula("702 - 640；再 / 640 * 100"), 9.6875, places=3)


class CitationReceiptRegexTests(unittest.TestCase):
    def test_r_dbsales_prefix_not_truncated(self):
        from utils.benchmark_validation import CITATION_RECEIPT_RE, _known_receipts

        rid = "R-DBSALES-XL-xl16888-20261207-9febaea7f5d2-e9ae5e-2026-10"
        text = f"A06 续航优势来自堆电池（依据 {rid}、DAG-EV-021）。"
        tokens = CITATION_RECEIPT_RE.findall(text)
        self.assertIn(rid, tokens)
        self.assertNotIn("SALES-XL-xl16888-20261207-9febaea7f5d2-e9ae5e-2026-10", tokens)
        known = _known_receipts({
            "cells": [{"receipt_id": rid}],
            "evidence": [{"id": rid}],
        })
        self.assertIn(rid, known)


class PoolScopeTests(unittest.TestCase):
    def test_haishi05_must_split_ev_and_dm_i(self):
        failures = validate_pool_scope({"models": [{"name": "海狮05"}]})
        self.assertTrue(any("两个动力池" in item for item in failures))
        merged = validate_pool_scope({"models": [{"name": "海狮05 EV/DM-i"}]})
        self.assertTrue(any("两个动力池" in item for item in merged))
        ok = validate_pool_scope({"models": [{"name": "海狮05 EV"}, {"name": "海狮05 DM-i"}]})
        self.assertEqual(ok, [])

    def test_icar_v27_must_not_merge_into_v23(self):
        failures = validate_pool_scope({"models": [
            {"name": "iCAR 超级V23", "trim_year_coverage": ["2026款"]},
            {"name": "iCAR V27"},
        ]})
        self.assertTrue(any("V27" in item for item in failures))

    def test_icar_v23_main_2026_with_2025_reference_only(self):
        # 2025 写进主对比表 → 打回；不再要求 2025 与 2026 全量并列。
        failures = validate_pool_scope({"models": [
            {"name": "iCAR 超级V23", "trim_year_coverage": ["2025款", "2026款"]},
        ]})
        self.assertTrue(any("上一代参考" in item for item in failures))
        ok = validate_pool_scope({"models": [
            {"name": "iCAR 超级V23", "trim_year_coverage": ["2026款"],
             "reference_years": ["2025款"]},
        ]})
        self.assertEqual(ok, [])

    def test_2025_in_main_table_rejected_for_any_model(self):
        failures = validate_pool_scope({"models": [
            {"name": "铂智3X", "trim_year_coverage": ["2025款", "2026款"]},
        ]})
        self.assertTrue(any("上一代参考" in item for item in failures))

    def test_2025_reference_cell_requires_label(self):
        base = {"models": [{"name": "海狮05 EV", "trim_year_coverage": ["2026款"]}]}
        cell = {
            "model": "海狮05 EV", "dimension": "动力与续航", "level": "trim",
            "trim": "海狮05 EV 2025款 530km", "value": "530", "status": "confirmed",
            "receipt_id": "R1", "as_of": "2026-12-02", "source_tier": "P0",
        }
        failures = validate_pool_scope({**base, "cells": [cell]})
        self.assertTrue(any("上一代参考" in item for item in failures))
        cell["note"] = "上一代参考，仅用于对比，不进入主结论"
        self.assertEqual(validate_pool_scope({**base, "cells": [cell]}), [])

    def test_lingpao_b10_is_2027_year_model(self):
        failures = validate_pool_scope({"models": [
            {"name": "零跑B10", "trim_year_coverage": ["2026款"]},
        ]})
        self.assertTrue(any("2027" in item for item in failures))


class ComparisonLevelTests(unittest.TestCase):
    def _matrix(self, with_trim: bool, selection: dict | None) -> dict:
        cell = {"model": "零跑B10", "dimension": "动力与续航", "value": "540", "status": "confirmed",
                "receipt_id": "R1", "as_of": "2026-11-02", "source_tier": "P0"}
        if with_trim:
            cell["trim"] = "零跑B10 2027款 540舒享版"
        matrix = {
            "dimensions": [{"name": "动力与续航", "category": "hard_spec", "anchor": "P0", "level": "trim"}],
            "cells": [cell],
        }
        if selection is not None:
            matrix["trim_selection"] = selection
        return matrix

    def test_trim_level_cell_requires_trim(self):
        failures = validate_comparison_levels(self._matrix(False, None))
        self.assertTrue(any("缺 trim" in item for item in failures))

    def test_trim_selection_rule_is_complete(self):
        failures = validate_comparison_levels(self._matrix(True, {
            "rule": "same_price_aligned", "note": "取 10-12 万对齐款"}))
        self.assertTrue(any("aligned_price_band" in item for item in failures))
        ok = validate_comparison_levels(self._matrix(True, {
            "rule": "same_price_aligned", "note": "取 10-12 万对齐款", "aligned_price_band": "10-12万"}))
        self.assertEqual(ok, [])


class SalesTableGateTests(unittest.TestCase):
    """正文表格是主渲染路径，销量月份/批次校验必须覆盖表体行。"""

    def _matrix(self) -> dict:
        return {
            "dimensions": [{"name": "月销量", "category": "market", "anchor": "P1"}],
            "cells": [
                {"model": "零跑B10", "dimension": "月销量", "value": "5325", "status": "confirmed",
                 "receipt_id": "R1", "as_of": "2026-05", "source_tier": "P1", "note": "库内数据｜批次 20261130"},
            ],
        }

    def test_table_header_carries_month_and_batch(self):
        report = (
            "### 4.5 月销量\n"
            "| 车型 | 2026-05 销量（辆，批次 20261130） | 近3月均值 |\n"
            "|---|---:|---:|\n"
            "| 零跑B10 | 5,325 | 5,483.7 |\n"
        )
        result = check_report_sales_labels(report, self._matrix())
        self.assertGreaterEqual(result["checked"], 1)
        self.assertTrue(result["passed"], result["issues"])

    def test_table_without_month_fails(self):
        report = (
            "| 车型 | 销量（辆） | 批次 20261130 |\n"
            "|---|---:|---|\n"
            "| 零跑B10 | 5,325 | 20261130 |\n"
        )
        result = check_report_sales_labels(report)
        self.assertFalse(result["passed"])
        self.assertTrue(any("截止月份" in issue for issue in result["issues"]))

    def test_zero_checked_with_matrix_sales_fails(self):
        report = "## 1. 结论先行\n- 零跑B10 表现优于竞品（R1）。\n"
        result = check_report_sales_labels(report, self._matrix())
        self.assertEqual(result["checked"], 0)
        self.assertFalse(result["passed"])
        self.assertTrue(any("未出现可校验的销量表述" in issue for issue in result["issues"]))


class DepthGateTests(unittest.TestCase):
    def _deep_report(self) -> str:
        chapters = []
        for index, name in enumerate(("价格与版本", "尺寸与空间", "三电与续航充电", "智驾硬件", "底盘与制动")):
            chapters.append(
                f"## {index + 1}. {name}\n\n"
                f"| 维度 | 目标 | 竞品 |\n|---|---|---|\n| {name} | 10 | 11 |\n\n"
                "**判读**：目标车型在该维度领先，幅度 1 个单位（R1）。\n\n"
                "场景：满载 5 人 + 行李跑 800km 需要补能两次，第二次补能决定到达时间。\n"
            )
        verdict = (
            "## 9. 核心判定矩阵\n\n"
            "| 维度 | 目标 | 竞品 | 判定 | 依据 |\n"
            "|---|---|---|---|---|\n"
            + "".join(
                f"| 维度{i} | 10 | 11 | {'领先' if i % 2 == 0 else '落后'} | R1 |\n"
                for i in range(6)
            )
            + "\n## 10. 派生指标\n\n"
            "| 指标 | 车型 | 值 | 算式 | 来源 |\n"
            "|---|---|---:|---|---|\n"
            "| 电池质量能量比 | 零跑B10 | 35.98 | 60.8/1690*1000 | R1 |\n"
            "| 折算电耗 | 零跑B10 | 12.6 | 60.8/540*112 | R1 |\n"
            "| 前后悬合计 | 零跑B10 | 2 | 1+1 | R1 |\n"
            "| 价格差 | 零跑B10 | 1 | 10.98-9.98 | R1 |\n"
        )
        return "\n".join(chapters) + "\n" + verdict

    def test_deep_report_passes(self):
        result = check_report_depth(self._deep_report())
        self.assertTrue(result["passed"], result["failures"])
        self.assertGreaterEqual(result["derived_rows"], 4)

    def test_thin_report_fails(self):
        result = check_report_depth("## 1. 结论先行\n\n- 一句话结论。\n")
        self.assertFalse(result["passed"])
        self.assertTrue(any("章节数" in item for item in result["failures"]))

    def test_wrong_derived_value_fails(self):
        report = self._deep_report().replace("| 电池质量能量比 | 零跑B10 | 35.98 |", "| 电池质量能量比 | 零跑B10 | 99 |")
        result = check_report_depth(report)
        self.assertFalse(result["passed"])
        self.assertTrue(any("不可复算" in item for item in result["failures"]))

    def test_mixed_value_and_chained_formula_pass(self):
        report = self._deep_report() + (
            "| 电池能量差 | Ray7 vs A06 | −17.04 kWh（−21.3%） | 62.98 - 80.02；再 / 80.02 * 100 | R1 |\n"
            "| 10 万公里电耗差 | Ray7 vs N7 | 3400 度 | 3.4 * 100000 / 100 | R1 |\n"
            "| 销量体量倍数 | 银河TT vs A06 | 1.32 倍 | 5930 / 4501 | R1 |\n"
        )
        result = check_report_depth(report)
        self.assertTrue(result["passed"], result["failures"])


class PolicyEvidenceGateTests(unittest.TestCase):
    def _matrix(self, status: str = "na", note: str = "", models=("问界M8", "理想L9", "蔚来ES8")) -> dict:
        return {
            "dimensions": [{"name": "政策事件", "category": "dynamics", "anchor": "P2"}],
            "models": [{"name": name} for name in models],
            "cells": [
                {
                    "model": name,
                    "dimension": "政策事件",
                    "value": "" if status == "na" else "某车型定向补贴",
                    "status": status,
                    "receipt_id": "" if status == "na" else "POL-TEST",
                    "as_of": "2026-08-01",
                    "source_tier": "P2",
                    "note": note,
                }
                for name in models
            ],
        }

    def test_all_na_with_explicit_gap_passes(self):
        m = self._matrix(note="该维度当前无有效车型级证据｜检索词：问界M8、理想L9")
        self.assertEqual(validate_policy_evidence(m), [])

    def test_all_na_without_reason_fails(self):
        self.assertTrue(validate_policy_evidence(self._matrix(note="无")))

    def test_same_generic_policy_across_models_fails(self):
        m = self._matrix(
            status="single_source",
            note="库内数据｜西安市汽车消费补贴｜通用政策（非车型专属）",
        )
        self.assertTrue(validate_policy_evidence(m))

    def test_distinct_generic_policies_without_target_basis_fail(self):
        m = self._matrix(status="single_source", note="库内数据｜2026年汽车消费券｜生效 2026-08-01")
        m["cells"][0]["receipt_id"] = "POL-A"
        m["cells"][1]["receipt_id"] = "POL-B"
        m["cells"][2]["receipt_id"] = "POL-C"
        errors = validate_policy_evidence(m)
        self.assertTrue(any("品牌定向" in e or "车型定向" in e for e in errors))

    def test_brand_targeted_policy_passes(self):
        m = self._matrix(
            status="confirmed",
            note="库内数据｜鸿蒙智行限时补贴｜品牌定向｜问界M8｜生效 2026-08-01",
        )
        self.assertEqual(validate_policy_evidence(m), [])

    def test_generic_policy_naming_model_without_marker_fails(self):
        m = self._matrix(
            status="single_source",
            note="库内数据｜西安市汽车消费补贴｜适用问界M8｜生效 2026-08-01",
        )
        self.assertTrue(validate_policy_evidence(m))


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
             "source_tier": "P1", "source_type": "online", "missing_reason": "",
             "evidence_origin": "oem_config",
             "source_url": "https://www.byd.com/config",
             "source_attempts": [{
                 "tier": "P0", "source": "miit.ods_pz_detail_info",
                 "query": "car_id=75222 AND pz_name='高压平台'",
                 "result": "no_field", "detail": "库内无该字段",
             }],
             "downgraded": True, "downgrade_reason": "P0 无该字段，降级 P1 官方配置页",
             "note": ""}
        )
        m["evidence"].append({
            "id": "https://www.byd.com/config", "source_name": "官方配置页",
            "summary": "宋PLUS EV 800V 高压平台", "published_at": "2026-11-01",
        })
        return m

    def test_config_cell_with_official_origin_passes(self):
        self.assertEqual(validate_matrix(self._with_config()), [])

    def test_config_cell_without_origin_fails(self):
        m = self._with_config()
        del m["cells"][-1]["evidence_origin"]
        failures = validate_matrix(m)
        self.assertTrue(any("evidence_origin" in item for item in failures), failures)

    def test_config_cell_with_p2_without_proof_fails(self):
        m = self._with_config()
        cell = m["cells"][-1]
        cell["source_tier"] = "P2"
        cell.pop("source_attempts", None)
        cell.pop("downgraded", None)
        cell.pop("downgrade_reason", None)
        failures = validate_matrix(m)
        self.assertTrue(any("取源尝试轨迹" in item for item in failures), failures)

    def test_p2_with_p0_hit_is_blocked(self):
        m = self._with_config()
        cell = m["cells"][-1]
        cell["source_tier"] = "P2"
        cell["evidence_origin"] = "p2_fallback"
        cell["source_attempts"] = [{
            "tier": "P0", "source": "miit.ods_pz_detail_info",
            "query": "car_id=75222 AND pz_name='高压平台'",
            "result": "hit", "detail": "返回 1 行",
        }, {
            "tier": "P1", "source": "https://www.byd.com/config",
            "query": "高压平台", "result": "no_field",
        }]
        cell["downgrade_reason"] = "P0 有值却降级 P2"
        failures = validate_matrix(m)
        self.assertTrue(any("已有值" in item for item in failures), failures)

    def test_p2_without_p1_attempt_is_blocked(self):
        m = self._with_config()
        cell = m["cells"][-1]
        cell["receipt_id"] = "https://web.example/config"
        cell["evidence_origin"] = "p2_fallback"
        m["evidence"].append({
            "id": "https://web.example/config", "source_kind": "web", "source": "test",
            "summary": "宋PLUS EV 高压平台 800V", "published_at": "2026-11-01",
        })
        cell["source_attempts"] = [{
            "tier": "P0", "source": "miit.ods_pz_detail_info",
            "query": "car_id=75222 AND pz_name='高压平台'",
            "result": "empty", "detail": "返回 0 行",
        }]
        cell["downgrade_reason"] = "仅 P0 无值"
        failures = validate_matrix(m)
        self.assertTrue(any("缺少 P1 取源尝试" in item for item in failures), failures)

    def test_p2_with_actual_p0_evidence_is_blocked(self):
        m = self._with_config()
        cell = m["cells"][-1]
        cell["source_tier"] = "P2"
        cell["evidence_origin"] = "p2_fallback"
        cell["source_attempts"] = [{
            "tier": "P0", "source": "miit.ods_pz_detail_info",
            "query": "car_id=75222 AND pz_name='高压平台'",
            "result": "no_field", "detail": "记录声称无字段",
        }, {
            "tier": "P1", "source": "https://www.byd.com/config",
            "query": "高压平台", "result": "no_field",
        }]
        cell["downgraded"] = True
        cell["downgrade_reason"] = "记录声称 P0/P1 无值"
        evidence = [{
            "id": "DAG-EV-P0", "verdict": "supported", "provenance_verified": True,
            "relevance": "有效证据", "source_kind": "structured",
            "entities": ["宋PLUS EV"], "summary": "宋PLUS EV 关键配置 800V",
            "quote": '"pz_name": "高压平台", "pz_value": "800V"',
        }]
        failures = validate_matrix(m, dag_evidence=evidence)
        self.assertTrue(any("不得降级" in item for item in failures), failures)

    def test_t11_p2_with_miit_adas_evidence_is_blocked(self):
        matrix = {
            "dimensions": [{"name": "智驾硬件", "category": "config"}],
            "cells": [{
                "model": "风云T11", "dimension": "智驾硬件",
                "value": "猎鹰500/700+激光雷达", "status": "confirmed",
                "receipt_id": "DAG-EV-052", "source_tier": "P2",
                "evidence_origin": "p2_fallback", "as_of": "2026-12-01",
                "source_attempts": [
                    {"tier": "P0", "source": "miit.ods_pz_detail_info",
                     "query": "car_id=75222 AND pz_name='辅助驾驶芯片'",
                     "result": "no_field", "detail": "记录声称无字段"},
                    {"tier": "P1", "source": "https://www.autohome.com.cn/config/series/7411.html",
                     "query": "辅助驾驶芯片", "result": "no_field"},
                ],
                "downgraded": True,
                "downgrade_reason": "记录声称 P0/P1 无值，降级 P2",
                "note": "",
            }],
            "pending_verification": [],
        }
        evidence = [{
            "id": "DAG-EV-MIIT-T11", "verdict": "supported", "provenance_verified": True,
            "relevance": "有效证据", "source_kind": "structured",
            "entities": ["风云T11"],
            "summary": "风云T11 2026款 辅助驾驶芯片 高通骁龙8620",
            "quote": '"pz_name": "辅助驾驶芯片", "pz_value": "●高通骁龙8620"',
        }]
        failures = validate_matrix(matrix, dag_evidence=evidence)
        self.assertTrue(any("不得降级" in item for item in failures), failures)

    def test_config_cell_with_p2_and_exhaustion_proof_passes(self):
        m = self._with_config()
        cell = m["cells"][-1]
        cell["source_tier"] = "P2"
        cell["evidence_origin"] = "p2_fallback"
        cell["source_attempts"].append({
            "tier": "P1", "source": "https://www.byd.com/config",
            "query": "配置页-高压平台", "result": "no_field",
            "detail": "官方配置页无该字段",
        })
        cell["downgrade_reason"] = "P0 库内无该字段，P1 官方配置页无该配置，降级 P2"
        failures = validate_matrix(m)
        self.assertFalse(
            [item for item in failures if "关键配置" in item], failures)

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

## 6. 参考来源
- 工信部款型配置信息 — 工业和信息化部 · 2026-11-02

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
        report = self._report().replace(
            "## 6. 参考来源\n- 工信部款型配置信息 — 工业和信息化部 · 2026-11-02\n",
            "## 6. 参考来源\n",
        )
        result = check_report_sections(report)
        self.assertFalse(result["passed"])
        self.assertIn("6 参考来源", result["empty"])


def _multi_model_matrix() -> dict:
    """三车矩阵：模型名带年款/品牌，结论用简称，专测实体别名归一。"""

    return {
        "run_id": "r-alias",
        "target_model": "零跑B10 2027款（2026年上市）",
        "generated_at": "2026-12-02T00:00:00",
        "dimensions": [
            {"name": "智驾硬件", "category": "hard_spec", "anchor": "P0"},
            {"name": "轴距", "category": "market", "anchor": "P1"},
        ],
        "models": [
            {"name": "零跑B10 2027款（2026年上市）", "is_target": True, "pool_evidence": ["E1"]},
            {"name": "比亚迪元PLUS", "is_target": False, "pool_evidence": ["E2"]},
            {"name": "银河E5", "is_target": False, "pool_evidence": ["E3"]},
        ],
        "cells": [
            {"model": "零跑B10 2027款（2026年上市）", "dimension": "智驾硬件",
             "value": "禾赛128线激光雷达，高通骁龙8650", "status": "confirmed",
             "receipt_id": "E1", "as_of": "2026-12-02", "source_tier": "P0", "note": ""},
            {"model": "比亚迪元PLUS", "dimension": "智驾硬件", "value": "DiPilot 100",
             "status": "confirmed", "receipt_id": "E2", "as_of": "2026-12-02",
             "source_tier": "P0", "note": ""},
            {"model": "银河E5", "dimension": "智驾硬件", "value": "激光雷达1个，地平线J6M",
             "status": "confirmed", "receipt_id": "E3", "as_of": "2026-12-02",
             "source_tier": "P0", "note": ""},
            {"model": "零跑B10 2027款（2026年上市）", "dimension": "轴距",
             "value": "2735", "unit": "mm", "status": "confirmed", "receipt_id": "E4",
             "as_of": "2026-12-02", "source_tier": "P1", "note": ""},
            {"model": "比亚迪元PLUS", "dimension": "轴距", "value": "2770", "unit": "mm",
             "status": "confirmed", "receipt_id": "E5", "as_of": "2026-12-02",
             "source_tier": "P1", "note": ""},
            {"model": "银河E5", "dimension": "轴距", "value": "2745", "unit": "mm",
             "status": "confirmed", "receipt_id": "E6", "as_of": "2026-12-02",
             "source_tier": "P1", "note": ""},
        ],
        "so_what": [{
            "finding": "零跑B10激光雷达版搭载禾赛128线激光雷达与高通骁龙8650；"
                       "银河E5轴距2745mm，零跑B10轴距2735mm、元PLUS轴距2770mm",
            "type": "opportunity", "confidence": "high", "horizon": "short_term",
            "evidence_receipt_ids": ["E1", "E3", "E4", "E5", "E6"],
        }],
    }


class EntityAliasRegressionTests(unittest.TestCase):
    """实体简称/年款后缀不能把同实体数字误判为跨实体。"""

    def test_short_model_names_bind_to_full_matrix_names(self):
        self.assertEqual(validate_so_what(_multi_model_matrix()), [])

    def test_trim_and_price_band_numbers_are_not_claims(self):
        m = _multi_model_matrix()
        m["so_what"][0]["finding"] = (
            "银河E5 635智充版落在12-14万价位段，零跑B10轴距2735mm更短，空间落后"
        )
        m["so_what"][0]["evidence_receipt_ids"] = ["E4", "E6"]
        self.assertEqual(validate_so_what(m), [])

    def test_receipt_ids_in_cell_note_do_not_back_numbers(self):
        # 备注里的 DAG-EV-014 不是数值 14；结论写 14 分钟必须判无据。
        m = _multi_model_matrix()
        m["cells"].append({
            "model": "零跑B10 2027款（2026年上市）", "dimension": "高压平台/快充",
            "value": "400V平台，快充21分钟", "status": "confirmed", "receipt_id": "E7",
            "as_of": "2026-12-02", "source_tier": "P1", "note": "库内数据（DAG-EV-014）",
        })
        m["so_what"][0]["finding"] = "零跑B10快充仅需14分钟，补能效率领先"
        m["so_what"][0]["evidence_receipt_ids"] = ["E7"]
        issues = validate_so_what(m)
        self.assertTrue(any("数字 14" in issue for issue in issues), issues)


class ConclusionChainCompletionTests(unittest.TestCase):
    def test_same_entity_cell_receipt_is_appended_and_report_synced(self):
        m = _multi_model_matrix()
        m["cells"].append({
            "model": "零跑B10 2027款（2026年上市）", "dimension": "CLTC纯电续航",
            "value": "610", "unit": "km", "status": "confirmed", "receipt_id": "E8",
            "as_of": "2026-12-02", "source_tier": "P0", "note": "",
        })
        m["so_what"][0]["finding"] = "零跑B10续航610km，销量反超竞品"
        m["so_what"][0]["evidence_receipt_ids"] = ["E1"]
        report = "## 结论先行\n\n- 零跑B10续航610km，销量反超竞品（依据 E1；置信度 高）\n"
        closed, repaired, info = close_conclusion_chains(report, m)
        self.assertEqual(info["so_what_receipts_added"], 1)
        self.assertIn("E8", repaired["so_what"][0]["evidence_receipt_ids"])
        self.assertIn("E8", closed)
        self.assertIn("置信度 高", closed)
        self.assertEqual(validate_so_what(repaired), [])


class DeterministicConclusionReceiptTests(unittest.TestCase):
    """结论回执由 harness 确定性绑定：模型不写回执也能通过，写错会被替换。"""

    @staticmethod
    def _matrix() -> dict:
        # 结论门禁按“R+两位以上数字”识别内联回执，这里把短编号换成 R101..R106。
        m = copy.deepcopy(_multi_model_matrix())
        mapping = {f"E{i}": f"R10{i}" for i in range(1, 7)}
        for model in m["models"]:
            model["pool_evidence"] = [mapping.get(x, x) for x in model.get("pool_evidence", [])]
        for cell in m["cells"]:
            cell["receipt_id"] = mapping.get(cell["receipt_id"], cell["receipt_id"])
        for entry in m.get("evidence", []):
            entry["id"] = mapping.get(entry["id"], entry["id"])
        for item in m.get("so_what", []):
            item["evidence_receipt_ids"] = [
                mapping.get(x, x) for x in item.get("evidence_receipt_ids", [])
            ]
        return m

    def test_model_free_conclusion_gets_bound_receipt(self):
        m = self._matrix()
        report = "## 结论先行\n\n- 零跑B10轴距2735mm，比银河E5更短，空间落后\n"
        closed, _matrix, info = close_conclusion_chains(report, m)
        self.assertIn("R104", closed)
        self.assertGreaterEqual(info["conclusion_receipts_bound"], 1)
        self.assertEqual(info["conclusion_receipts_gaps"], [])
        self.assertTrue(check_report_conclusions(closed, m)["items"][0]["passed"])

    def test_model_supplied_receipt_is_replaced_by_binding(self):
        m = self._matrix()
        # 模型把轴距结论挂到了智驾回执 R102 上；harness 应改绑到轴距格 R104。
        report = "## 结论先行\n\n- 零跑B10轴距2735mm，比银河E5更短，空间落后（依据 R102）\n"
        closed, _matrix, _info = close_conclusion_chains(report, m)
        self.assertNotIn("（依据 R102）", closed)
        self.assertIn("R104", closed)
        self.assertTrue(check_report_conclusions(closed, m)["items"][0]["passed"])

    def test_unbindable_conclusion_fails_and_records_gap(self):
        m = self._matrix()
        report = "## 结论先行\n\n- 零跑B10轴距9999mm，空间领先\n"
        closed, _matrix, info = close_conclusion_chains(report, m)
        self.assertTrue(info["conclusion_receipts_gaps"])
        self.assertEqual(info["conclusion_receipts_gaps"][0]["reason"], "no_receipt")
        # 无出处数字会被归档出结论段，或被判失败；两种都不得算通过。
        result = check_report_conclusions(closed, m)
        self.assertFalse(result["checked"] and all(i["passed"] for i in result["items"]))

    def test_meter_class_is_not_a_claim_number(self):
        from utils.benchmark_validation import _finding_numbers

        self.assertNotIn(5.0, _finding_numbers("用 11.47 万买 5 米级后驱纯电"))


class ReportBuilderDimensionTests(unittest.TestCase):
    def _matrix(self) -> dict:
        return {
            "run_id": "r-builder",
            "target_model": "零跑B10",
            "generated_at": "2026-12-02T00:00:00",
            "models": [
                {"name": "零跑B10", "is_target": True, "pool_evidence": ["B1"]},
                {"name": "元PLUS", "is_target": False, "pool_evidence": ["B2"]},
            ],
            "cells": [
                {"model": "零跑B10", "trim": "零跑B10 540行政版",
                 "dimension": "CLTC纯电续航", "value": "540",
                 "unit": "km", "status": "confirmed", "receipt_id": "B1",
                 "as_of": "2026-12-02", "source_tier": "P0", "note": "CLTC 540km"},
                {"model": "零跑B10", "trim": "零跑B10 540行政版",
                 "dimension": "电池能量", "value": "60.8",
                 "unit": "kWh", "status": "confirmed", "receipt_id": "B1",
                 "as_of": "2026-12-02", "source_tier": "P0", "note": ""},
                {"model": "零跑B10", "trim": "零跑B10 540行政版",
                 "dimension": "高压平台/快充",
                 "value": "400V平台，快充21分钟", "status": "confirmed", "receipt_id": "B1",
                 "as_of": "2026-12-02", "source_tier": "P0", "note": "快充21分钟"},
                {"model": "元PLUS", "trim": "元PLUS 510领先型",
                 "dimension": "CLTC纯电续航", "value": "510",
                 "unit": "km", "status": "confirmed", "receipt_id": "B2",
                 "as_of": "2026-12-02", "source_tier": "P0", "note": "CLTC 510km"},
                {"model": "元PLUS", "trim": "元PLUS 510领先型",
                 "dimension": "电池能量", "value": "60.5",
                 "unit": "kWh", "status": "confirmed", "receipt_id": "B2",
                 "as_of": "2026-12-02", "source_tier": "P0", "note": ""},
                {"model": "元PLUS", "trim": "元PLUS 510领先型",
                 "dimension": "高压平台/快充",
                 "value": "快充9分钟", "status": "confirmed", "receipt_id": "B2",
                 "as_of": "2026-12-02", "source_tier": "P0", "note": "快充9分钟"},
            ],
        }

    def test_dimension_chapters_carry_fenweidu_heading(self):
        from utils.benchmark_report_builder import render_report_parts
        text = "\n".join(render_report_parts(self._matrix()).values())
        self.assertIn("## 分维度判读：动力与续航充电", text)

    def test_powertrain_chapter_has_three_scenarios(self):
        from utils.benchmark_report_builder import render_report_parts
        text = "\n".join(render_report_parts(self._matrix()).values())
        self.assertGreaterEqual(text.count("场景"), 3)


class CompetitorRecommendationValidationTests(unittest.TestCase):
    """矩阵竞品必须来自库内打分入选名单，S07 这类跨级/停产替代必须被门禁挡住。"""

    def _matrix(self, names):
        return {
            "models": [
                {"name": "零跑D19", "is_target": True, "pool_evidence": ["R1"]},
                *[{"name": name, "is_target": False, "pool_evidence": ["R2"]} for name in names],
            ],
            "competitor_recommendation": {
                "status": "ok",
                "selected": [{"name": "风云T11"}, {"name": "深蓝S09"}, {"name": "小鹏GX"}],
                "evaluated": [
                    {"name": "深蓝S07", "included": False,
                     "failures": ["车身级别不符：中型SUV ≠ 大型SUV",
                                  "价格带不重叠：14.99-17.69 万 ∉ 18-30 万"]},
                    {"name": "深蓝 S7", "included": False,
                     "failures": ["库内无此车系款型（疑似停产/未收录）"]},
                ],
            },
        }

    def test_selected_models_pass(self):
        failures = validate_competitor_recommendation(self._matrix(["风云T11", "深蓝S09", "小鹏GX"]))
        self.assertEqual(failures, [])

    def test_s07_rejected_with_both_reasons(self):
        failures = validate_competitor_recommendation(self._matrix(["深蓝S07"]))
        self.assertTrue(failures)
        text = "；".join(failures)
        self.assertIn("车身级别不符", text)
        self.assertIn("价格带不重叠", text)

    def test_discontinued_s7_rejected(self):
        failures = validate_competitor_recommendation(self._matrix(["深蓝 S7"]))
        self.assertTrue(failures)
        self.assertIn("疑似停产", "；".join(failures))

    def test_report_renders_competitor_recommendation(self):
        from utils.benchmark_report_builder import _target_pool
        matrix = self._matrix(["风云T11", "深蓝S09", "小鹏GX"])
        matrix["competitor_recommendation"]["target"] = {
            "locked": True, "series": "零跑D19", "car_id": "77357",
            "type_name": "零跑D19 2026款 增程400尊享版 六座",
        }
        matrix["competitor_recommendation"]["price_band"] = {
            "low": 18, "high": 30, "raw": "20万级别",
        }
        matrix["competitor_recommendation"]["selected"] = [
            {"name": "风云T11", "trim": "风云T11 2026款", "score": 0.98,
             "reasons": ["车身级别一致：大型SUV"], "sources": ["miit#75222"]},
            {"name": "深蓝S09", "trim": "深蓝S09 2026款", "score": 0.95,
             "reasons": ["座位数一致：6 座"], "sources": ["miit#76918"]},
            {"name": "小鹏GX", "trim": "小鹏GX 2026款", "score": 0.88,
             "reasons": ["动力形式一致：增程式"], "sources": ["miit#77910"]},
        ]
        text = _target_pool(matrix)
        self.assertIn("竞品建议（库内打分）", text)
        self.assertIn("（库内款型）", text)
        self.assertNotIn("car_id=", text)
        self.assertIn("深蓝S07", text)
        self.assertIn("车身级别不符", text)
        self.assertIn("价格带不重叠", text)


class CellProvenanceTests(unittest.TestCase):
    """D03/D04/D09：矩阵写入前的回执存在性 + 状态校验。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.receipts = Path(self.tmp.name)
        self.matrix = {"cells": [], "models": [], "dimensions": []}

    def _cell(self, **kw):
        cell = {
            "model": "零跑D19", "trim": "零跑D19 2026款 增程400尊享版 六座",
            "dimension": "电池能量", "value": "63.7", "unit": "kWh",
            "status": "confirmed", "receipt_id": "MIIT-77357",
            "as_of": "2026-11-02", "evidence_origin": "miit",
        }
        cell.update(kw)
        return cell

    def _evidence(self, **kw):
        item = {
            "id": "DAG-EV-001", "verdict": "supported", "provenance_verified": True,
            "relevance": "有效证据", "entities": ["零跑D19"],
            "summary": "零跑D19 电池能量 63.7kWh", "quote": "\"pz_name\": \"电池能量(kWh)\", \"pz_value\": \"63.7\"",
        }
        item.update(kw)
        return item

    def _write_receipt(self, name, payload):
        (self.receipts / f"{name}.txt").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8",
        )

    def test_d03_sales_no_data_receipt_rejected(self):
        self._write_receipt("R022", {
            "status": "no_data", "matched": False, "model": "零跑 D19 增程 400 尊享版",
            "storage_table": "public.new_car_monthly_sales_detail", "candidate_matches": [],
        })
        cell = self._cell(dimension="月销量", value="5943", unit="辆",
                          receipt_id="R022", source_tier="P1")
        failures = validate_cell_provenance({"cells": [cell]}, [], self.receipts)
        self.assertTrue(failures)
        self.assertIn("无 status=ok", "；".join(failures))

    def test_d03_unqueried_model_rejected(self):
        cell = self._cell(model="深蓝S07", dimension="月销量", value="4135", unit="辆",
                          receipt_id="R999", source_tier="P1")
        failures = validate_cell_provenance({"cells": [cell]}, [], self.receipts)
        self.assertTrue(failures)
        self.assertIn("无 status=ok", "；".join(failures))

    def test_d03_ok_sales_receipt_passes(self):
        self._write_receipt("R027", {
            "status": "ok", "matched": True, "model": "零跑B10",
            "storage_table": "public.new_car_monthly_sales_detail",
            "items": [{"month": "2026-05", "sales_volume": 5325}],
        })
        cell = self._cell(model="零跑B10", trim="零跑B10", dimension="月销量",
                          value="5325", unit="辆", receipt_id="R-DBSALES-1",
                          as_of="2026-05", source_tier="P1")
        failures = validate_cell_provenance({"cells": [cell]}, [], self.receipts)
        self.assertEqual(failures, [])

    def test_d04_p0_without_dag_evidence_rejected(self):
        # 装配层从 miit 写入的 structured 证据也要纳入查找，但缺
        # verdict/provenance_verified 仍不能当 P0 用。
        matrix = {
            "cells": [self._cell(receipt_id="DAG-EV-001")],
            "evidence": [{
                "id": "DAG-EV-001", "source_kind": "structured",
                "source": "miit.test", "entities": ["零跑D19"],
                "summary": "零跑D19 电池能量 63.7kWh",
                "quote": '"pz_name": "电池能量(kWh)", "pz_value": "63.7"',
            }],
        }
        failures = validate_cell_provenance(matrix, [], None)
        self.assertTrue(failures)
        self.assertTrue(any("未通过验收" in item or "verdict" in item
                            for item in failures), failures)

    def test_d04_p0_with_supported_evidence_passes(self):
        failures = validate_cell_provenance(
            {"cells": [self._cell(receipt_id="DAG-EV-001")]}, [self._evidence()])
        self.assertEqual(failures, [])

    def test_d04_conflict_values_cannot_be_confirmed(self):
        evidence = self._evidence(
            summary="零跑D19 电池能量 63.7kWh 与 80.3kWh 版本冲突",
            quote='"pz_name": "电池能量(kWh)", "pz_value": "63.7"',
        )
        failures = validate_cell_provenance({"cells": [self._cell()]}, [evidence])
        self.assertTrue(failures)
        self.assertIn("冲突", "；".join(failures))

    def test_d09_motor_slot_rejects_charging_power_receipt(self):
        evidence = {
            "id": "DAG-EV-006", "verdict": "supported", "provenance_verified": True,
            "relevance": "有效证据", "entities": ["理想L6"],
            "summary": "理想 L6 电机 260kW",
            "quote": "最大充电功率 260kW，而且在理想的超充站功率优先",
        }
        cell = self._cell(model="理想L6", dimension="电机功率", value="300",
                          unit="kW", receipt_id="DAG-EV-006", source_tier="P1")
        failures = validate_cell_provenance({"cells": [cell]}, [evidence])
        text = "；".join(failures)
        self.assertIn("未在回执", text)
        self.assertIn("槽位错配", text)

    def test_d09_motor_unit_whitelist(self):
        cell = self._cell(dimension="电机功率", value="300", unit="V")
        failures = validate_cell_provenance({"cells": [cell]}, [self._evidence(
            summary="零跑D19 电机功率 300kW",
            quote='"pz_name": "驱动电机峰值功率(kW)", "pz_value": "300"',
        )])
        self.assertTrue(any("单位" in item for item in failures))

    def test_prewrite_hook_rejects_matrix(self):
        from skill_runtime.tools import _prewrite_matrix_failures
        outputs = Path(self.tmp.name) / "outputs"
        receipts = outputs / "benchmark-receipts"
        receipts.mkdir(parents=True)
        (receipts / "R022.txt").write_text(json.dumps({
            "status": "no_data", "matched": False, "model": "零跑 D19 增程 400 尊享版",
            "storage_table": "public.new_car_monthly_sales_detail",
        }, ensure_ascii=False), encoding="utf-8")
        (outputs / "benchmark-dag.json").write_text(json.dumps({
            "evidence": [],
        }, ensure_ascii=False), encoding="utf-8")
        content = json.dumps({"cells": [self._cell(
            dimension="月销量", value="5943", unit="辆", receipt_id="R022", source_tier="P1",
        )]}, ensure_ascii=False)
        failures = _prewrite_matrix_failures(content, outputs)
        self.assertTrue(failures)
        self.assertIn("无 status=ok", "；".join(failures))

    def test_prewrite_hook_rejects_missing_contract_fields(self):
        from skill_runtime.tools import _prewrite_matrix_failures

        outputs = Path(self.tmp.name) / "outputs"
        (outputs / "benchmark-receipts").mkdir(parents=True)
        (outputs / "benchmark-dag.json").write_text(
            json.dumps({"evidence": []}, ensure_ascii=False), encoding="utf-8",
        )
        cell = self._cell()
        for key in ("source_tier", "source_type", "missing_reason"):
            cell.pop(key, None)
        content = json.dumps({"cells": [cell]}, ensure_ascii=False)
        failures = _prewrite_matrix_failures(content, outputs)
        text = "；".join(failures)
        self.assertIn("source_tier", text)
        self.assertIn("source_type", text)
        self.assertIn("missing_reason", text)


class EvidenceIndexCompletionTests(unittest.TestCase):
    """被单元格/结论引用的 DAG-EV 必须真正补进 evidence 索引，不能留暗账。"""

    def test_referenced_dag_evidence_is_added_even_if_cell_references_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            outputs = Path(tmp)
            (outputs / "benchmark-dag.json").write_text(json.dumps({
                "evidence": [{
                    "id": "DAG-EV-001", "quote": "原文摘录", "source_name": "来源 A",
                    "receipt_ids": ["R001"], "published_at": "2026-12-01",
                }],
            }, ensure_ascii=False), encoding="utf-8")
            matrix = {
                "cells": [{
                    "model": "零跑D19", "dimension": "CLTC纯电续航",
                    "value": "400", "unit": "km", "receipt_id": "DAG-EV-001",
                }],
                "evidence": [],
                "so_what": [{
                    "finding": "零跑D19纯电续航400km", "evidence_receipt_ids": ["DAG-EV-001"],
                }],
            }
            _, updated, info = close_conclusion_chains(
                "## 结论先行\n\n- 零跑D19纯电续航400km（DAG-EV-001）", matrix,
                outputs_dir=outputs,
            )
            ids = {item.get("id") for item in updated.get("evidence") or []}
            self.assertIn("DAG-EV-001", ids)
            self.assertEqual(info["dag_evidence_added"], 1)
            entry = next(item for item in updated["evidence"] if item.get("id") == "DAG-EV-001")
            self.assertEqual(entry.get("quote"), "原文摘录")

    def test_report_index_flags_unindexed_references(self):
        from utils.benchmark_report_builder import _evidence_index

        matrix = {
            "models": [{"name": "零跑D19", "is_target": True}],
            "cells": [{
                "model": "零跑D19", "dimension": "CLTC纯电续航",
                "value": "400", "receipt_id": "DAG-EV-009",
            }],
            "evidence": [{"id": "DAG-EV-001"}],
        }
        # 报告正文不再渲染回执号；证据索引作为内部审计函数单独验证。
        chapter = _evidence_index(matrix)
        self.assertIn("引用未入索引", chapter)
        self.assertIn("1 个 DAG-EV 回执", chapter)

    def test_report_marks_consumption_basis_and_downgrade(self):
        from utils.benchmark_report_builder import _evidence_index

        matrix = {
            "models": [{"name": "零跑D19", "is_target": True}],
            "dimensions": [{"name": "智驾硬件", "category": "config"}],
            "cells": [{
                "model": "零跑D19", "dimension": "百公里耗电量", "value": "21.8",
                "unit": "kWh/100km", "status": "confirmed",
                "receipt_id": "DAG-EV-001", "source_tier": "P0",
                "measure_basis": "申报值", "as_of": "2026-12-01",
            }, {
                "model": "风云T11", "dimension": "智驾硬件", "value": "高通骁龙8620",
                "status": "confirmed", "receipt_id": "DAG-EV-002",
                "source_tier": "P2", "downgraded": True,
                "downgrade_reason": "P0/P1 均无该字段",
                "as_of": "2026-12-01",
            }],
            "evidence": [{"id": "DAG-EV-001"}, {"id": "DAG-EV-002"}],
        }
        chapter = _evidence_index(matrix)
        self.assertIn("（申报值）", chapter)
        self.assertIn("P2 降级", chapter)
        self.assertIn("P0/P1 均无该字段", chapter)


class ReportChapterPlaceholderTests(unittest.TestCase):
    """空章节必须保留并标注「本章无数据」，不能静默过滤。"""

    def test_empty_chapters_are_kept_and_warned(self):
        from utils.benchmark_report_builder import render_report_parts

        warnings: list[str] = []
        parts = render_report_parts({}, warnings=warnings)
        self.assertIn("18-参考来源.md", parts)
        self.assertIn("### 工信部官方公告", parts["18-参考来源.md"])
        self.assertTrue(any("月销量" in item for item in warnings))

    def test_reference_sources_have_three_blocks_and_no_internal_ids(self):
        from utils.benchmark_report_builder import render_report_parts

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "outputs").mkdir()
            (root / "outputs" / "retrieval-chain.json").write_text(json.dumps({
                "records": [
                    {"tool": "knowledge_search", "query": "零跑D19 续航",
                     "domain": "knowledge", "result_count": 3, "status": "hit",
                     "board": "price", "time": "2026-12-04 15:20:57"},
                ],
            }, ensure_ascii=False), encoding="utf-8")
            matrix = {
                "target_model": "零跑D19",
                "models": [{"name": "零跑D19", "is_target": True}],
                "cells": [{
                    "model": "零跑D19", "dimension": "轴距", "value": "3110",
                    "status": "confirmed", "source_tier": "P0",
                    "evidence_origin": "miit", "as_of": "2026-11-02",
                    "receipt_id": "MIIT-77357",
                }],
            }
            events = [{
                "evidence": [{
                    "title": "零跑D19 正式上市", "url": "https://example.com/d19",
                    "observed_at": "2026-12-04T15:21:00+08:00",
                }],
            }]
            chapter = render_report_parts(matrix, fallback_events=events, root=root)["18-参考来源.md"]
        self.assertIn("### 工信部官方公告", chapter)
        self.assertIn("### 知识库情报", chapter)
        self.assertIn("### 联网页面", chapter)
        self.assertIn("https://example.com/d19", chapter)
        self.assertNotIn("MIIT-", chapter)
        self.assertNotIn("miit.ods", chapter)
        self.assertNotIn("public.", chapter)

    def test_chain_defects_chapter_uses_new_caliber(self):
        from utils.benchmark_report_builder import render_report_parts

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "outputs").mkdir()
            (root / "outputs" / "retrieval-chain.json").write_text(json.dumps({
                "records": [],
                "failures": [
                    "记录 RCPT-RET-0690 缺查询词（benchmark_monthly_sales），无法反查原始查询",
                ],
            }, ensure_ascii=False), encoding="utf-8")
            parts = render_report_parts({}, root=root)
        self.assertIn("17-检索链路缺陷.md", parts)
        self.assertIn("检索链路缺陷（1 条，不拦交付）", parts["17-检索链路缺陷.md"])


class AlignedPriceBandTests(unittest.TestCase):
    def _matrix(self) -> dict:
        return {
            "target_model": "零跑D19",
            "models": [
                {"name": "零跑D19", "is_target": True},
                {"name": "小鹏GX", "is_target": False},
            ],
            "cells": [
                {"model": "零跑D19", "dimension": "指导价", "value": "21.98-26.98",
                 "unit": "万元", "status": "confirmed", "receipt_id": "R1",
                 "source_tier": "P1", "as_of": "2026-12-01", "note": ""},
                {"model": "小鹏GX", "dimension": "指导价", "value": "28.98-35.98",
                 "unit": "万元", "status": "confirmed", "receipt_id": "R2",
                 "source_tier": "P1", "as_of": "2026-12-01", "note": ""},
            ],
            "trim_selection": {
                "rule": "same_price_aligned", "aligned_price_band": "22-28万",
                "note": "取同价位款",
            },
            "so_what": [
                {"finding": "风云T11 与深蓝S09 在 23-31 万同价位（22-28万）形成夹击",
                 "type": "threat", "confidence": "medium",
                 "evidence_receipt_ids": ["R3"], "horizon": "short_term"},
            ],
        }

    def test_hallucinated_band_fails_before_normalization(self):
        failures = validate_aligned_price_band(self._matrix())
        self.assertTrue(any("28" in item for item in failures), failures)

    def test_rounded_band_of_same_cell_is_allowed(self):
        matrix = self._matrix()
        matrix["cells"] = [{
            "model": "零跑D19", "dimension": "指导价", "value": "10.98-12.98",
            "unit": "万元", "status": "confirmed", "receipt_id": "R1",
            "source_tier": "P1", "as_of": "2026-12-01", "note": "",
        }]
        matrix["trim_selection"]["aligned_price_band"] = "11-13万"
        self.assertEqual(validate_aligned_price_band(matrix), [])

    def test_band_is_derived_and_so_what_rewritten(self):
        matrix = self._matrix()
        changes = normalize_aligned_price_band(matrix)
        self.assertEqual(matrix["trim_selection"]["aligned_price_band"], "21.98-26.98万")
        self.assertTrue(changes)
        self.assertIn("21.98-26.98万", matrix["so_what"][0]["finding"])
        self.assertNotIn("22-28万", matrix["so_what"][0]["finding"])
        self.assertEqual(validate_aligned_price_band(matrix), [])


class RebindReceiptTests(unittest.TestCase):
    def _matrix(self, extra_evidence: list[dict] | None = None) -> dict:
        return {
            "cells": [
                {"model": "小鹏GX", "dimension": "百公里耗电量", "value": "21.8",
                 "unit": "kWh/100km", "status": "confirmed", "receipt_id": "DAG-EV-212",
                 "source_tier": "P0", "as_of": "2026-12-01", "note": ""},
            ],
            "evidence": [
                {"id": "DAG-EV-212", "verdict": "supported", "provenance_verified": True,
                 "relevance": "有效证据", "entities": ["小鹏GX"],
                 "summary": "小鹏GX 官方配置页 CLTC 百公里耗电量 16.8"},
                *(extra_evidence or []),
            ],
        }

    def test_rebind_to_evidence_that_contains_value(self):
        matrix = self._matrix([{
            "id": "DAG-EV-777", "verdict": "supported", "provenance_verified": True,
            "relevance": "有效证据", "source_kind": "structured",
            "entities": ["小鹏GX"],
            "summary": "小鹏GX 2026款 百公里耗电量(kWh/100km) 21.8",
        }])
        changes = rebind_cell_receipts(matrix)
        self.assertEqual(matrix["cells"][0]["receipt_id"], "DAG-EV-777")
        self.assertEqual(matrix["cells"][0]["evidence_origin"], "miit")
        self.assertEqual(changes, [("小鹏GX", "DAG-EV-212", "DAG-EV-777")])

    def test_missing_config_origin_filled_from_structured_evidence(self):
        matrix = {
            "dimensions": [{"name": "智驾硬件", "category": "config"}],
            "cells": [{"model": "零跑D19", "dimension": "智驾硬件",
                       "value": "高通骁龙8797", "status": "confirmed",
                       "receipt_id": "DAG-EV-900", "source_tier": "P0",
                       "as_of": "2026-12-01", "note": ""}],
            "evidence": [{"id": "DAG-EV-900", "source_kind": "structured",
                          "source": "miit_get_model_detail",
                          "quote": '"pz_name": "辅助驾驶芯片", "pz_value": "●高通骁龙8797"'}],
        }
        self.assertEqual(fill_missing_config_origins(matrix), 1)
        self.assertEqual(matrix["cells"][0]["evidence_origin"], "miit")

    def test_ambiguous_candidates_do_not_rebind(self):
        matrix = self._matrix([
            {"id": "DAG-EV-777", "verdict": "supported", "provenance_verified": True,
             "relevance": "有效证据", "entities": ["小鹏GX"],
             "summary": "小鹏GX 百公里耗电量 21.8"},
            {"id": "DAG-EV-778", "verdict": "supported", "provenance_verified": True,
             "relevance": "有效证据", "entities": ["小鹏GX"],
             "summary": "小鹏GX 百公里耗电量 21.8 kWh/100km"},
        ])
        self.assertEqual(rebind_cell_receipts(matrix), [])
        self.assertEqual(matrix["cells"][0]["receipt_id"], "DAG-EV-212")

    def test_rebind_runs_before_consumption_basis_annotation(self):
        """回执改绑必须先于口径标注：否则 21.8 会被旧回执标成 CLTC+P0 而误拦。"""

        matrix = self._matrix([{
            "id": "DAG-EV-777", "verdict": "supported", "provenance_verified": True,
            "relevance": "有效证据", "source_kind": "structured",
            "source": "miit.ods_pz_detail_info",
            "entities": ["小鹏GX"],
            "summary": "小鹏GX 2026款 百公里耗电量(kWh/100km) 21.8",
        }])
        matrix["dimensions"] = [{"name": "百公里耗电量", "category": "hard_spec"}]
        matrix["cells"][0]["measure_basis"] = "CLTC标称"
        matrix["cells"][0]["note"] = "口径：CLTC标称"
        _, matrix, _ = close_conclusion_chains("", matrix)
        cell = matrix["cells"][0]
        self.assertEqual(cell["receipt_id"], "DAG-EV-777")
        self.assertEqual(cell.get("measure_basis"), "申报值")
        self.assertNotIn("口径：CLTC标称", cell.get("note", ""))
        self.assertEqual(validate_consumption_basis(matrix), [])


class ConsumptionBasisTests(unittest.TestCase):
    def test_cltc_value_is_allowed_with_basis_label(self):
        matrix = {"cells": [{
            "model": "小鹏GX", "dimension": "百公里耗电量", "value": "16.8",
            "unit": "kWh/100km", "status": "confirmed", "source_tier": "P1",
            "measure_basis": "CLTC标称", "receipt_id": "https://www.xiaopeng.com/gx/configuration.html",
            "as_of": "2026-12-01", "note": "口径：CLTC标称",
        }]}
        self.assertEqual(validate_consumption_basis(matrix), [])

    def test_missing_basis_is_rejected(self):
        matrix = {"cells": [{
            "model": "小鹏GX", "dimension": "百公里耗电量", "value": "16.8",
            "unit": "kWh/100km", "status": "confirmed", "source_tier": "P1",
            "receipt_id": "R1", "as_of": "2026-12-01", "note": "",
        }]}
        failures = validate_consumption_basis(matrix)
        self.assertTrue(any("口径" in item for item in failures), failures)

    def test_cltc_basis_cannot_be_p0(self):
        matrix = {
            "cells": [{
                "model": "小鹏GX", "dimension": "百公里耗电量", "value": "16.8",
                "unit": "kWh/100km", "status": "confirmed",
                "measure_basis": "CLTC标称", "receipt_id": "R1",
                "as_of": "2026-12-01", "note": "",
            }],
            "evidence": [{"id": "R1", "source_kind": "structured", "source": "miit.test"}],
        }
        failures = validate_consumption_basis(matrix)
        self.assertTrue(any("P0" in item for item in failures), failures)

    def test_mixed_bases_only_annotate_difference(self):
        matrix = {
            "cells": [
                {"model": "零跑D19", "dimension": "百公里耗电量", "value": "21.8",
                 "status": "confirmed", "source_tier": "P0", "measure_basis": "申报值",
                 "receipt_id": "DAG-EV-1", "as_of": "2026-12-01", "note": ""},
                {"model": "小鹏GX", "dimension": "百公里耗电量", "value": "16.8",
                 "status": "confirmed", "source_tier": "P1", "measure_basis": "CLTC标称",
                 "receipt_id": "R2", "as_of": "2026-12-01", "note": ""},
            ],
        }
        annotate_consumption_basis(matrix)
        self.assertEqual(validate_consumption_basis(matrix), [])
        self.assertTrue(all(
            "口径差异" in cell["note"] for cell in matrix["cells"]), matrix["cells"])
        from utils.benchmark_report_builder import _evidence_index
        chapter = _evidence_index(matrix)
        self.assertIn("口径说明", chapter)
        self.assertIn("CLTC", chapter)


class ConclusionScopeTests(unittest.TestCase):
    """P0：结论只取结论先行章节，参考来源/证据索引/数据缺口不得混入。"""

    def test_reference_and_gap_rows_are_not_conclusions(self):
        report = (
            "# 02 结论先行\n\n"
            "## 2.1 一句话结论\n\n"
            "Ray7 以 12.38 万切入中大型纯电轿车。\n\n"
            "## 2.3 三条 So What\n\n"
            "**So What 1｜机会：价格**\n\n"
            "Ray7 比竞品低 25.8%（DAG-EV-001）。\n\n"
            "## 2.5 数据边界声明（结论强度限定）\n\n"
            "- 硬约束缺口：销量未披露。\n\n"
            "## 01b 竞品建议\n\n"
            "- 建议关注 N7。\n\n"
            "## 证据索引\n\n"
            "- DAG-EV-001 工信部官网。\n\n"
            "## 参考来源\n\n"
            "- [网页正文 www.autohome.com.cn](https://www.autohome.com.cn)\n"
        )
        lines = _conclusion_lines(report)
        joined = "\n".join(lines)
        self.assertIn("Ray7 以 12.38 万", joined)
        self.assertIn("低 25.8%", joined)
        # 小标题不是结论正文。
        self.assertNotIn("So What 1", joined)
        # 数据边界/证据索引/参考来源整段不得混入。
        self.assertNotIn("硬约束缺口", joined)
        self.assertNotIn("工信部官网", joined)
        self.assertNotIn("autohome", joined)


class TrimScopedDowngradeTests(unittest.TestCase):
    """P0：同车型不同款型的 P0 证据不得逼本格升级。"""

    def _matrix(self) -> dict:
        return {
            "run_id": "test-run",
            "target": "Ray7",
            "dimensions": [{"name": "CLTC纯电续航", "category": "spec"}],
            "models": [{"name": "Ray7", "is_target": True}],
            "cells": [
                {"model": "Ray7", "trim": "2027款 702 后驱EMB激光宁德版",
                 "dimension": "CLTC纯电续航", "value": "702", "status": "confirmed",
                 "receipt_id": "DAG-EV-1", "source_tier": "P0", "as_of": "2026-12"},
                {"model": "Ray7", "trim": "2027款 530 后驱驾趣版",
                 "dimension": "CLTC纯电续航", "value": "530", "status": "single_source",
                 "receipt_id": "DAG-EV-2", "source_tier": "P2", "as_of": "2026-12"},
            ],
            "so_what": [{"finding": "Ray7 续航 702km", "evidence_receipt_ids": ["DAG-EV-1"]}],
        }

    def test_p0_of_other_trim_does_not_block(self):
        from utils.benchmark_validation import validate_downgrade_against_evidence

        evidence = [{
            "id": "DAG-EV-P0", "verdict": "supported", "provenance_verified": True,
            "relevance": "有效证据", "source_kind": "structured",
            "entities": ["Ray7"],
            "summary": "Ray7 2027款 702 后驱EMB激光宁德版 CLTC纯电续航 702km",
        }]
        failures = validate_downgrade_against_evidence(self._matrix(), evidence)
        self.assertFalse(any("不得降级" in item for item in failures), failures)

    def test_p0_without_trim_still_blocks(self):
        from utils.benchmark_validation import validate_downgrade_against_evidence

        matrix = self._matrix()
        for cell in matrix["cells"]:
            cell.pop("trim", None)
        evidence = [{
            "id": "DAG-EV-P0", "verdict": "supported", "provenance_verified": True,
            "relevance": "有效证据", "source_kind": "structured",
            "entities": ["Ray7"], "summary": "Ray7 CLTC纯电续航 702km",
        }]
        failures = validate_downgrade_against_evidence(matrix, evidence)
        self.assertTrue(any("不得降级" in item for item in failures), failures)


class ReportNormalizationTests(unittest.TestCase):
    def test_competitor_advice_counts_as_section_two(self):
        report = (
            "# 01 结论先行\n\n结论\n\n## 竞品建议\n\n六维打分\n\n"
            "## 数据与口径\n\n口径\n\n## 分维度判读：价格\n\n价格\n\n"
            "## 档位判断\n\n档位\n\n## 核心判定矩阵\n\n矩阵\n\n## 参考来源\n\n来源\n"
        )
        result = check_report_sections(report)
        self.assertNotIn("目标与竞品池", result["missing"])

    def test_sales_gap_line_gets_cutoff_month(self):
        from utils.benchmark_validation import normalize_report_sales_gap_months

        matrix = {"dimensions": [{"name": "月销量"}], "cells": [
            {"model": "Ray7", "dimension": "月销量", "value": "1443", "as_of": "2026-05"},
        ]}
        report = "## 数据缺口\n\n- 近3月均销量（N7 1443、eπ007 1046 辆）仅为库内打分输入，未附截止月份。\n"
        fixed, count = normalize_report_sales_gap_months(report, matrix)
        self.assertEqual(count, 1)
        self.assertIn("2026-05", fixed)

    def test_reference_years_forced_to_2025(self):
        from utils.benchmark_validation import normalize_reference_years

        matrix = {"models": [{
            "name": "海豹07",
            "reference_years": ["2026款（EV 705旗舰型 / DM-i 230km 领航版，参考）"],
        }]}
        self.assertEqual(normalize_reference_years(matrix), 1)
        self.assertTrue(matrix["models"][0]["reference_years"][0].startswith("2025款"))


class PlaceholderAndPolicyNormalizationTests(unittest.TestCase):
    """P0：占位符不绑回执；政策格必须有车型/品牌定向依据。"""

    def test_placeholder_value_downgraded_to_na_without_receipt(self):
        from utils.benchmark_validation import normalize_placeholder_cells

        matrix = {
            "dimensions": [{"name": "座舱芯片", "category": "config"}],
            "evidence": [{"id": "DAG-EV-356", "entities": ["日产N7"]}],
            "cells": [
                {"model": "日产N7", "dimension": "座舱芯片", "value": "-（未标注）",
                 "status": "single_source", "receipt_id": ["DAG-EV-356"],
                 "as_of": "2026-12", "source_tier": "P2",
                 "unit": "", "source_type": "structured", "missing_reason": ""},
                {"model": "eπ007", "dimension": "座舱芯片", "value": "8155",
                 "status": "single_source", "receipt_id": ["DAG-EV-506"],
                 "as_of": "2026-12", "source_tier": "P0",
                 "unit": "", "source_type": "structured", "missing_reason": ""},
            ],
        }
        self.assertEqual(normalize_placeholder_cells(matrix), 1)
        placeholder = matrix["cells"][0]
        self.assertEqual(placeholder["status"], "na")
        self.assertEqual(placeholder["value"], "na")
        self.assertEqual(placeholder["receipt_id"], [])
        self.assertIn("占位符", placeholder["note"])
        self.assertEqual(validate_cells(matrix), [])
        # 真实值格不受影响。
        self.assertEqual(matrix["cells"][1]["value"], "8155")
        self.assertEqual(matrix["cells"][1]["receipt_id"], ["DAG-EV-506"])

    def test_model_specific_policy_gets_directed_basis(self):
        from utils.benchmark_validation import normalize_policy_cells

        matrix = {
            "dimensions": [{"name": "政策事件", "category": "policy"}],
            "evidence": [{
                "id": "DAG-EV-038", "entities": ["埃安Ray7"],
                "summary": "权益含置换补贴5000元、金融贴息6000元",
                "quote": "埃安Ray7 上市权益：置换补贴、金融贴息",
            }],
            "cells": [{
                "model": "埃安Ray7", "dimension": "政策事件",
                "value": "置换至高5000元；贴息至高6000元",
                "status": "single_source", "receipt_id": ["DAG-EV-038"],
                "as_of": "2026-12", "source_tier": "P2", "note": "搜狐权益页",
            }],
        }
        self.assertEqual(normalize_policy_cells(matrix), 1)
        note = matrix["cells"][0]["note"]
        self.assertIn("车型定向", note)
        self.assertIn("DAG-EV-038", note)

    def test_generic_or_regional_policy_demoted_to_na(self):
        from utils.benchmark_validation import normalize_policy_cells

        matrix = {
            "dimensions": [{"name": "政策事件", "category": "policy"}],
            "evidence": [{
                "id": "DAG-EV-777", "entities": [],
                "summary": "地方政府发放新能源消费券补贴",
            }],
            "cells": [{
                "model": "日产N7", "dimension": "政策事件",
                "value": "地方政府消费券补贴5000元",
                "status": "single_source", "receipt_id": ["DAG-EV-777"],
                "as_of": "2026-12", "source_tier": "P2", "note": "区域补贴公告",
            }],
        }
        self.assertEqual(normalize_policy_cells(matrix), 1)
        cell = matrix["cells"][0]
        self.assertEqual(cell["status"], "na")
        self.assertEqual(cell["value"], "na")
        self.assertEqual(cell["receipt_id"], [])
        self.assertIn("区域性", cell["note"])


class AlignedPriceBandSingleCellTests(unittest.TestCase):
    """P0：价格带两个端点必须来自同一个指导价格，不得跨款型拼低/高。"""

    def _matrix(self) -> dict:
        return {
            "dimensions": [{"name": "指导价", "category": "price"}],
            "models": [
                {"name": "埃安Ray7", "is_target": True},
                {"name": "日产N7"},
            ],
            "cells": [
                {"model": "埃安Ray7", "trim": "530", "dimension": "指导价",
                 "value": "12.38（限时11.47）", "status": "confirmed",
                 "receipt_id": ["R1"], "as_of": "2026-12", "source_tier": "P1"},
                {"model": "埃安Ray7", "trim": "702", "dimension": "指导价",
                 "value": "13.38（限时12.47）", "status": "confirmed",
                 "receipt_id": ["R2"], "as_of": "2026-12", "source_tier": "P1"},
                {"model": "日产N7", "trim": "510", "dimension": "指导价",
                 "value": "13.99-14.99", "status": "confirmed",
                 "receipt_id": ["R3"], "as_of": "2026-12", "source_tier": "P1"},
            ],
            "trim_selection": {
                "rule": "same_price_aligned",
                "aligned_price_band": "11.47-13.38万",
                "note": "",
            },
        }

    def test_band_uses_one_real_price_cell(self):
        matrix = self._matrix()
        normalize_aligned_price_band(matrix)
        band = matrix["trim_selection"]["aligned_price_band"]
        # 只能取 530 款自身 11.47-12.38，不能拼 702 的 13.38。
        self.assertEqual(band, "11.47-12.38万")
        self.assertEqual(validate_aligned_price_band(matrix), [])


class ConsumptionBasisListReceiptTests(unittest.TestCase):
    def test_list_receipt_id_still_gets_measure_basis(self):
        matrix = {
            "cells": [{
                "dimension": "百公里电耗", "value": "9.8",
                "receipt_id": ["DAG-EV-001"], "status": "confirmed",
            }],
            "evidence": [{
                "id": "DAG-EV-001", "source": "miit_pz_name",
                "source_kind": "structured", "summary": "pz_name 百公里电耗 9.8",
            }],
        }
        changed = annotate_consumption_basis(matrix)
        cell = matrix["cells"][0]
        self.assertEqual(cell.get("measure_basis"), "申报值")
        self.assertIn("口径：申报值", str(cell.get("note") or ""))
        self.assertGreaterEqual(changed, 1)


if __name__ == "__main__":
    unittest.main()
