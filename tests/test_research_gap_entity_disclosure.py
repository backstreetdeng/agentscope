# -*- coding: utf-8 -*-
"""元UP 用例两条缺陷的回归测试（2026-12-12）。

1. 缺口报告必须点名所问实体、写清无数据维度与已试源，并通过实体一致性硬拦；
2. 五步稿回执并入产品路径来源表，[RCPT-*] 改写为可回溯的 [cite:N]。
另覆盖实体抽取（元UP 这类无数字车型名）与快问档去重来源下限。
"""
from __future__ import annotations

import unittest

from utils.deep_research_engine import question_entities
from utils.research_pipeline import merge_skeleton_citations
from utils.research_report_validation import min_unique_sources, validate_research_report_full
from utils.research_semantic import extract_entities, resolve, strip_brand_prefix
from utils.research_task_spec import build_gap_report_body, parse_task_spec

QUESTION = "比亚迪元UP 最新月销量"


class EntityExtractionTest(unittest.TestCase):
    def test_model_without_digits_is_extracted(self):
        entities = extract_entities(QUESTION)
        self.assertEqual(entities["models"], ["比亚迪元UP"])
        self.assertIn("比亚迪", entities["brands"])

    def test_bare_model_without_brand_is_extracted(self):
        # 2026-12-13 线上实测：题面无品牌前缀时实体为空，派生检索词退化成「上险 销量 2026」，
        # 库里有的车型被误报「库内无该车型」。
        self.assertEqual(extract_entities("元UP 最近销量怎么样")["models"], ["元UP"])
        self.assertEqual(extract_entities("元UP 最新月销量 数据")["models"], ["元UP"])
        self.assertEqual(extract_entities("钛3 口碑")["models"], ["钛3"])

    def test_bare_model_does_not_match_generic_tokens(self):
        self.assertEqual(extract_entities("20-25万方盒子SUV还有几个位置？")["models"], [])
        self.assertEqual(extract_entities("纯电SUV推荐")["models"], [])
        self.assertEqual(extract_entities("在售3款方盒子SUV")["models"], [])

    def test_resolve_returns_model_entity_and_sales_slot(self):
        understood = {
            "intent": "quick_fact",
            "retrieval_queries": [QUESTION],
            "constraints": {},
            "slots": [{"id": "sales", "name": "销量", "required": True,
                       "min_evidence": 1, "layers": ["db", "kb", "web"]}],
            "time_window": {"label": "2026"},
        }
        resolved = resolve(QUESTION, understood)
        models = [item["canonical"] for item in resolved["entities"] if item["type"] == "model"]
        self.assertEqual(models, ["比亚迪元UP"])
        self.assertEqual([slot["id"] for slot in resolved["slots"]], ["sales"])

    def test_strip_brand_prefix(self):
        self.assertEqual(strip_brand_prefix("比亚迪元UP"), "元UP")
        self.assertEqual(strip_brand_prefix("元UP"), "元UP")

    def test_required_entities_skip_metric_phrase(self):
        self.assertEqual(question_entities(QUESTION, [QUESTION]), ["比亚迪元UP"])

    def test_required_entities_skip_price_band(self):
        question = "20-25万 方盒子SUV 在售车型清单"
        self.assertEqual(question_entities(question, [question]), ["方盒子SUV"])

    def test_quick_fact_source_floor_is_two(self):
        self.assertEqual(min_unique_sources("quick_fact", default=8), 2)
        self.assertEqual(min_unique_sources("report", default=8), 8)


class GapReportEntityDisclosureTest(unittest.TestCase):
    def _body(self) -> str:
        understood = {
            "intent": "quick_fact", "retrieval_queries": [QUESTION], "constraints": {},
            "slots": [{"id": "sales", "name": "销量", "required": True,
                       "min_evidence": 1, "layers": ["db", "kb", "web"]}],
            "time_window": {"label": "2026"},
        }
        resolved = resolve(QUESTION, understood)
        spec = parse_task_spec(QUESTION, {"intent": "quick_fact"}, resolved)
        return build_gap_report_body(
            spec, [], {"reasons": ["去重来源 1 < 既有下限 2"]},
            [{"tier": "KB", "title": "某行业报告", "locator": "http://kb/item",
              "receipt": "RCPT-KB-1", "source_type": "kb"}],
            required_entities=["比亚迪元UP"],
            diagnosis={
                "queries": [QUESTION],
                "layer_stats": {"db": {"calls": 1, "hits": 0, "misses": 1}},
                "misses": [{"layer": "db", "source_type": "sales",
                            "query": QUESTION, "reason": "empty"}],
                "gaps": [{"slot": "sales", "name": "销量", "tried_layers": ["db"],
                          "candidate_layers": ["kb", "web"]}],
                "skip_reasons": {},
                "not_open": [],
            },
        )

    def test_body_names_entity_and_dimensions(self):
        body = self._body()
        self.assertIn("## 结论摘要", body)
        self.assertIn("比亚迪元UP", body)
        self.assertIn("该实体 4 项维度无数据", body)
        self.assertIn("未用近似实体顶替", body)
        self.assertIn("已尝试的源与查询", body)
        self.assertIn("db/sales", body)

    def test_body_passes_entity_hard_gate(self):
        body = self._body()
        failures, _disclosures = validate_research_report_full(
            body, quality=None, required_entities=["比亚迪元UP"])
        self.assertFalse(
            [item for item in failures if "实体不符" in item or "结论摘要" in item], failures)


class SkeletonCitationMergeTest(unittest.TestCase):
    def test_receipts_become_traceable_cites(self):
        sources = [{"n": 1, "title": "DAG来源", "url": "http://dag/item",
                    "receipt": "RCPT-KB-1", "tier": "KB", "as_of": "", "origin": "kb"}]
        step5 = "| 车系 | 回执 |\n| 钛7 | [RCPT-SALES12-ABCD] |\n价格 [RCPT-PRICE-EF01]"
        evidence = [
            {"series": "钛7", "receipt": "RCPT-SALES12-ABCD",
             "tier": "P0-上险零售", "as_of": "2025-12~2026-10"},
            {"series": "钛7", "receipt": "RCPT-PRICE-EF01", "tier": "P1", "as_of": "2026-10"},
        ]
        merged, merged_sources = merge_skeleton_citations(step5, sources, evidence)
        self.assertEqual(merged.count("[cite:"), 2)
        self.assertEqual(len(merged_sources), 3)
        locators = {item["receipt"]: item["url"] for item in merged_sources}
        self.assertTrue(locators["RCPT-SALES12-ABCD"].startswith("pg://"))
        self.assertTrue(locators["RCPT-PRICE-EF01"].startswith("http://"))

    def test_unlocatable_receipt_not_invented(self):
        sources: list[dict] = []
        merged, merged_sources = merge_skeleton_citations("未知 [RCPT-NOPE-1]", sources, [])
        self.assertIn("[RCPT-NOPE-1]", merged)
        self.assertEqual(merged_sources, [])


if __name__ == "__main__":
    unittest.main()
