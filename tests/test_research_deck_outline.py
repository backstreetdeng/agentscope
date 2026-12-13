# -*- coding: utf-8 -*-
"""deck 大纲解析兜底与缺口报告数值预检的单测（2026-12-13）。

背景：方盒子实跑（skill-20261212-012052-boxy-fix-a110ceb8）提纲模型返回的 JSON
解析失败且无重试，25,881 字报告没有 deck。本文件锁定解析兜底行为与缺口报告
（只核对带引用数字）的数值预检行为。
"""
from __future__ import annotations

import unittest

from utils.research_deck import parse_outline_text
from utils.research_numeric_audit import audit_numeric_claims


class DeckOutlineParseTest(unittest.TestCase):
    def test_plain_json(self):
        self.assertEqual(parse_outline_text('{"title": "t"}'), {"title": "t"})

    def test_fenced_json_with_explanation(self):
        text = '说明文字\n```json\n{"title": "t", "conclusion": {"headline": "h"}}\n```\n以上。'
        data = parse_outline_text(text)
        self.assertEqual(data["title"], "t")
        self.assertEqual(data["conclusion"]["headline"], "h")

    def test_trailing_comma_and_extra_braces_in_text(self):
        text = '前言 {这里不是JSON} 正文：{"title": "t", "data_notes": ["a"],} 结尾 {x}'
        data = parse_outline_text(text)
        self.assertEqual(data["title"], "t")
        self.assertEqual(data["data_notes"], ["a"])

    def test_braces_inside_string_do_not_break_extraction(self):
        data = parse_outline_text('{"title": "包含 {花括号} 的标题", "subtitle": "s"}')
        self.assertEqual(data["title"], "包含 {花括号} 的标题")

    def test_unescaped_newline_in_string_is_tolerated(self):
        text = '{"title": "第一行\n第二行", "subtitle": "s"}'
        self.assertEqual(parse_outline_text(text)["title"], "第一行\n第二行")

    def test_non_json_raises(self):
        with self.assertRaises(ValueError):
            parse_outline_text("模型只写了说明，没有 JSON")


class GapReportNumericAuditTest(unittest.TestCase):
    SOURCES = [{
        "n": 1, "tier": "P1", "title": "元UP 月销量", "as_of": "2026-10",
        "snippet": "元UP 2026-10 上险零售 28,514 辆", "page_text": "",
    }]

    def test_cited_only_checks_numbers_with_citation(self):
        body = (
            "系统派生的缺失率为 100%，覆盖率 53%。\n"
            "元UP 2026-10 销量 28,514 辆 [cite:1]。\n"
            "另一句写 99999 辆 [cite:1]。\n"
        )
        audit = audit_numeric_claims(body, "", self.SOURCES, cited_only=True)
        # 只核对带 [cite:1] 的三条数字（日期 + 两个数量）；系统派生的 100%/53% 不计入。
        self.assertEqual(audit["checked"], 3)
        self.assertEqual(audit["count"], 1)
        self.assertEqual(audit["inconsistent"][0]["token"], "99999 辆")

    def test_default_still_checks_uncited_numbers(self):
        body = "系统派生的缺失率为 100%。\n"
        self.assertEqual(audit_numeric_claims(body, "", self.SOURCES)["checked"], 1)


if __name__ == "__main__":
    unittest.main()
