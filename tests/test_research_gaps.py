# -*- coding: utf-8 -*-
"""深度调研三项补口的回归测试（MKT-002，2026-12-06）。

覆盖：
- 数值复核：可追溯数字放行、派生数字/引用来源不符被标记；
- 知识库主路：网关按资料领域调用、失败降级写回执且不计命中。
"""
import asyncio
import unittest

from utils.research_numeric_audit import (
    annotate_numeric_gaps,
    audit_numeric_claims,
    extract_numeric_claims,
)


class NumericAuditTest(unittest.TestCase):
    def test_traceable_numbers_pass(self):
        body = "终端优惠10000元，较6000元高出约1.5万元量级，评分4.14。"
        notes = "终端优惠 10000 元；另有 6000 元；合计 14680 元；评分 4.14。"
        result = audit_numeric_claims(body, notes, [])
        self.assertEqual(result["count"], 0, result["inconsistent"])

    def test_derived_number_is_flagged(self):
        body = "10000元与6000元相差40%。"
        notes = "终端优惠 10000 元；另有 6000 元。"
        result = audit_numeric_claims(body, notes, [])
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["inconsistent"][0]["token"], "40%")

    def test_probability_and_threshold_are_out_of_scope(self):
        body = "情景A概率55%。触发阈值1.5倍。"
        notes = ""
        self.assertEqual(extract_numeric_claims(body), [])

    def test_cited_source_mismatch(self):
        body = "优惠10000元 [cite:1]。"
        sources = [{"n": 1, "title": "来源一", "snippet": "优惠 8000 元"}]
        result = audit_numeric_claims(body, "优惠 10000 元", sources)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["inconsistent"][0]["reason"], "cited_source_mismatch")

    def test_gap_annotation_is_idempotent(self):
        report = "# 报告\n\n正文 40%。\n\n## 参考来源\n\n1. 来源"
        audit = audit_numeric_claims("正文 40%。", "无关依据")
        once = annotate_numeric_gaps(report, audit)
        twice = annotate_numeric_gaps(once, audit)
        self.assertIn("数值复核缺口", once)
        self.assertEqual(once, twice)


class CitationCleanupTest(unittest.TestCase):
    def test_comma_separated_invalid_cites_are_pruned(self):
        from utils.deep_research_engine import strip_invalid_cites

        text = "有效[cite:2][cite:12,15]，全无效[cite:12、15]。"
        cleaned = strip_invalid_cites(text, {2, 5})
        self.assertEqual(cleaned, "有效[cite:2]，全无效。")


class KbGatewayTest(unittest.TestCase):
    def test_fallback_marks_receipt_and_admits_no_hit(self):
        from utils import research_pipeline

        def fake_gateway(*_args, **_kwargs):
            raise RuntimeError("gateway down")

        def fake_fallback(*_args, **_kwargs):
            return {"status": "ok", "items": [{"title": "备路结果"}]}

        original_gateway = research_pipeline._gateway_kb_search
        original_fallback = research_pipeline._fallback_kb_search
        research_pipeline._gateway_kb_search = fake_gateway
        research_pipeline._fallback_kb_search = fake_fallback
        try:
            collector = research_pipeline.Collector()
            ctx = {"question": "零跑B10 价格", "plan": {"queries": []}}
            slot = {"id": "price", "title": "价格权益", "must_include": []}
            asyncio.run(research_pipeline._kb_slot(collector, ctx, slot))
        finally:
            research_pipeline._gateway_kb_search = original_gateway
            research_pipeline._fallback_kb_search = original_fallback

        summary = collector.kb_summary()
        self.assertEqual(summary["fallback_calls"], 1)
        self.assertEqual(summary["gateway_hits"], 0)
        self.assertEqual(len(summary["receipts"]), 1)
        self.assertTrue(summary["receipts"][0].startswith("RCPT-KB-FALLBACK-"))
        self.assertEqual([item for item in collector.evidence if item["layer"] == "kb"], [])


if __name__ == "__main__":
    unittest.main()
