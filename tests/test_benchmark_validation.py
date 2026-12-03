"""S5/MKT-003 单测：交叉校验规则库 + So What 强制证据回溯 + 三源接入。"""
import asyncio
import copy
import json
import unittest

from agents.benchmark_agent import _NotConnectedTool, build_benchmark_data_source_tools

from utils.benchmark_validation import (
    check_report_conclusions,
    check_report_depth,
    check_report_sales_labels,
    collect_so_what_defects,
    validate_comparison_levels,
    validate_pool_scope,
    check_report_sections,
    validate_cells,
    validate_matrix,
    validate_p0_anchor,
    validate_policy_evidence,
    validate_price_tiers,
    validate_sales_labels,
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

    def test_report_sales_without_batch_fails(self):
        result = check_report_sales_labels("- 2026-08 销量 1498 辆，较竞品下滑。")
        self.assertFalse(result["passed"])
        self.assertTrue(any("批次" in issue for issue in result["issues"]))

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
