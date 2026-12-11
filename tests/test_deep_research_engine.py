"""深度调研确定性引擎单测（utils/deep_research_engine.py）。

覆盖：计划 JSON 解析（正常/坏输出/兜底）、虚构引用清理、来源清单组装、
结果驱动派生检索词、跨来源指标冲突检测、补证工具选择解析、复核回复解析。
纯函数测试，不依赖网络。
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils.deep_research_engine import (  # noqa: E402
    build_inventory_section,
    build_report_markdown,
    derive_followup_queries,
    detect_metric_conflicts,
    parse_plan,
    parse_tool_choice,
    parse_verify_reply,
    sanitize_visual_blocks,
    strip_invalid_cites,
)

SOURCES = [
    {"n": 1, "title": "工信部公告", "url": "https://www.miit.gov.cn/a", "tier": "P0", "as_of": "2026-11-06"},
    {"n": 2, "title": "行业白皮书", "url": "https://media.example.com/b", "tier": "P1", "as_of": "2026-11-06"},
]


class TestParsePlan(unittest.TestCase):
    def test_valid_plan(self):
        plan = parse_plan('{"intent":"comparison","depth":"L2","queries":["唐L 智驾芯片","理想L9 智驾芯片"]}')
        self.assertEqual(plan["intent"], "comparison")
        self.assertEqual(len(plan["queries"]), 2)

    def test_garbage_returns_empty(self):
        self.assertEqual(parse_plan("我觉得应该搜一下"), {})

    def test_empty_queries_returns_empty(self):
        self.assertEqual(parse_plan('{"intent":"report","depth":"L2","queries":[]}'), {})


class TestCitesAndAssembly(unittest.TestCase):
    def test_strip_invalid_cites(self):
        text = "结论A[cite:1]，结论B[cite:9]。"
        self.assertEqual(strip_invalid_cites(text, {1}), "结论A[cite:1]，结论B。")

    def test_build_report_appends_sources(self):
        report = build_report_markdown("## 一、结论摘要\n\n要点[cite:1][cite:2]。", SOURCES)
        self.assertIn("## 参考来源", report)
        self.assertIn("1. 工信部公告 — https://www.miit.gov.cn/a（P0，时点 2026-11-06", report)
        self.assertIn("回执 RCPT-WEB-", report)
        self.assertIn("[cite:2]", report)

    def test_build_report_removes_fabricated_and_dup_source_section(self):
        body = "要点[cite:1][cite:7]。\n\n## 参考来源\n\n1. 假来源 — https://x.example"
        report = build_report_markdown(body, SOURCES)
        self.assertNotIn("[cite:7]", report)
        self.assertEqual(report.count("## 参考来源"), 1)
        self.assertNotIn("假来源", report)


class TestDeriveFollowupQueries(unittest.TestCase):
    """结果驱动派生：维度空缺/指标冲突才派生，覆盖齐全返回空。"""

    def test_missing_dims_produce_queries(self):
        derived, meta = derive_followup_queries(
            ["埃安Ray7 续航"],
            [{"n": 1, "title": "Ray7 续航测试", "snippet": "纯电续航 610km", "page_text": ""}],
        )
        self.assertIn("价格", meta["missing_dims"])
        self.assertIn("销量", meta["missing_dims"])
        self.assertTrue(any("价格" in q for q in derived))
        self.assertTrue(any("销量" in q for q in derived))

    def test_conflict_produces_disambiguation_query(self):
        derived, meta = derive_followup_queries(
            ["埃安Ray7 售价"],
            [
                {"n": 1, "title": "官方价", "snippet": "指导价 11.98万元", "page_text": "", "tier": "P0"},
                {"n": 2, "title": "媒体报价", "snippet": "售价 13.5万元", "page_text": "", "tier": "P1"},
            ],
        )
        self.assertEqual(meta["conflict_metrics"], ["价格"])
        self.assertTrue(any("口径" in q for q in derived))

    def test_all_covered_returns_empty(self):
        derived, meta = derive_followup_queries(
            ["埃安Ray7"],
            [{"n": 1, "title": "Ray7 全维度", "snippet": "价格 销量 竞争 份额 对比", "page_text": ""}],
        )
        self.assertEqual(derived, [])
        self.assertEqual(meta["missing_dims"], [])

    def test_no_entity_skips_derivation(self):
        derived, meta = derive_followup_queries(["市场分析 2026"], [{"n": 1, "title": "t", "snippet": "s"}])
        self.assertEqual(derived, [])
        self.assertEqual(meta["entity"], "")

    def test_dedup_against_existing_queries(self):
        derived, _ = derive_followup_queries(
            ["埃安Ray7 价格"],
            [{"n": 1, "title": "续航", "snippet": "续航 610km", "page_text": ""}],
        )
        self.assertNotIn("埃安Ray7 价格", derived)


class TestDetectMetricConflicts(unittest.TestCase):
    """确定性指标冲突检测：跨来源差值、同源多配置、容差过滤。"""

    def test_cross_source_conflict_detected(self):
        conflicts = detect_metric_conflicts([
            {"n": 1, "title": "公告", "url": "https://miit.gov.cn/a", "tier": "P0",
             "snippet": "指导价 11.98万元"},
            {"n": 2, "title": "媒体", "url": "https://media.example.com/b", "tier": "P1",
             "snippet": "售价 13.5万元"},
        ])
        self.assertEqual(len(conflicts), 1)
        c = conflicts[0]
        self.assertEqual(c["metric"], "价格")
        self.assertGreater(c["spread_pct"], 5.0)
        hosts = {e["host"] for e in c["entries"]}
        self.assertEqual(len(hosts), 2)

    def test_same_source_multi_trim_not_conflict(self):
        conflicts = detect_metric_conflicts([
            {"n": 1, "title": "配置表", "url": "https://a.example.com/x", "tier": "P1",
             "snippet": "指导价 11.98万元；顶配售价 15.98万元"},
        ])
        self.assertEqual(conflicts, [])

    def test_within_tolerance_not_conflict(self):
        conflicts = detect_metric_conflicts([
            {"n": 1, "title": "A", "url": "https://a.example.com/x", "tier": "P1", "snippet": "月销 1.02万辆"},
            {"n": 2, "title": "B", "url": "https://b.example.com/y", "tier": "P2", "snippet": "销量 1.05万辆"},
        ])
        self.assertEqual(conflicts, [])

    def test_metric_canon_merges_synonyms(self):
        conflicts = detect_metric_conflicts([
            {"n": 1, "title": "A", "url": "https://a.example.com/x", "tier": "P1", "snippet": "起售价 9.98万元"},
            {"n": 2, "title": "B", "url": "https://b.example.com/y", "tier": "P2", "snippet": "官方价 12.8万元"},
        ])
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["metric"], "价格")

    def test_empty_sources_return_empty(self):
        self.assertEqual(detect_metric_conflicts([]), [])


class TestParseToolChoice(unittest.TestCase):
    """补证工具选择解析：合法放行、非法一律降级 none，web_fetch 受白名单约束。"""

    def test_valid_web_search(self):
        choice = parse_tool_choice('{"tool": "web_search", "args": {"query": "Ray7 销量"}, "reason": "缺销量"}')
        self.assertEqual(choice["tool"], "web_search")
        self.assertEqual(choice["args"]["query"], "Ray7 销量")

    def test_db_search_preferred_discipline_passes_through(self):
        choice = parse_tool_choice('{"tool": "db_search", "args": {"query": "Ray7 参数"}, "reason": "结构化"}')
        self.assertEqual(choice["tool"], "db_search")

    def test_unknown_tool_downgrades_to_none(self):
        choice = parse_tool_choice('{"tool": "shell", "args": {}, "reason": "越权"}')
        self.assertEqual(choice["tool"], "none")
        self.assertIn("未知工具", choice["reason"])

    def test_missing_query_downgrades_to_none(self):
        choice = parse_tool_choice('{"tool": "kb_search", "args": {}, "reason": ""}')
        self.assertEqual(choice["tool"], "none")
        self.assertEqual(choice["reason"], "缺少检索词")

    def test_web_fetch_outside_allowlist_rejected(self):
        choice = parse_tool_choice(
            '{"tool": "web_fetch", "args": {"url": "https://evil.example.com/x"}, "reason": "r"}',
            allowed_urls={"https://known.example.com/a"},
        )
        self.assertEqual(choice["tool"], "none")
        self.assertIn("不在已取证来源清单", choice["reason"])

    def test_web_fetch_inside_allowlist_allowed(self):
        choice = parse_tool_choice(
            '{"tool": "web_fetch", "args": {"url": "https://known.example.com/a/"}, "reason": "精读"}',
            allowed_urls={"https://known.example.com/a"},
        )
        self.assertEqual(choice["tool"], "web_fetch")

    def test_garbage_text_downgrades_to_none(self):
        self.assertEqual(parse_tool_choice("我觉得该再搜一圈")["tool"], "none")


class TestParseVerifyReply(unittest.TestCase):
    """复核回复解析：有意见必须有修订稿，截断稿整体拒绝。"""

    BODY = "原文正文一百字。" * 8

    def test_valid_revision_accepted(self):
        revised = "修订正文一百字。" * 8
        out = parse_verify_reply(
            '{"issues": [{"quote": "原文正文", "problem": "数值冲突", "evidence": "依据"}], "revised_body": "%s"}' % revised,
            original_body=self.BODY,
        )
        self.assertEqual(len(out["issues"]), 1)
        self.assertEqual(out["revised_body"], revised)

    def test_issues_without_revision_discarded(self):
        out = parse_verify_reply(
            '{"issues": [{"quote": "x", "problem": "数值冲突", "evidence": "y"}], "revised_body": ""}'
        )
        self.assertEqual(out, {"issues": [], "revised_body": ""})

    def test_truncated_revision_rejected(self):
        out = parse_verify_reply(
            '{"issues": [{"quote": "x", "problem": "数值冲突", "evidence": "y"}], "revised_body": "太短"}',
            original_body=self.BODY,
        )
        self.assertEqual(out, {"issues": [], "revised_body": ""})

    def test_garbage_returns_empty(self):
        self.assertEqual(parse_verify_reply("复核没问题"), {"issues": [], "revised_body": ""})


class TestSanitizeVisualBlocks(unittest.TestCase):
    """图表块纪律：只保留有真实数据且可回溯引用编号的图（用户 2026-12-10 定）。"""

    def test_keeps_valid_block(self):
        body = (
            "正文 [cite:1]\n\n```visual\n"
            '{"kind":"chart","chart":"bar","title":"销量","series":[{"name":"甲","data":[1,2,3]}],"sources":[1]}\n'
            "```\n"
        )
        out, dropped = sanitize_visual_blocks(body, {1})
        self.assertEqual(dropped, 0)
        self.assertIn("```visual", out)

    def test_drops_block_without_sources(self):
        body = (
            "```visual\n"
            '{"kind":"chart","title":"装饰图","series":[{"name":"甲","data":[1,2]}]}\n'
            "```\n"
        )
        out, dropped = sanitize_visual_blocks(body, {1})
        self.assertEqual(dropped, 1)
        self.assertNotIn("```visual", out)

    def test_drops_block_with_invalid_cite(self):
        body = (
            "```visual\n"
            '{"kind":"chart","title":"x","series":[{"name":"甲","data":[1,2]}],"sources":[9]}\n'
            "```\n"
        )
        out, dropped = sanitize_visual_blocks(body, {1})
        self.assertEqual(dropped, 1)
        self.assertNotIn("```visual", out)

    def test_drops_non_numeric_series(self):
        body = (
            "```visual\n"
            '{"kind":"chart","title":"x","series":[{"name":"甲","data":["高","低"]}],"sources":[1]}\n'
            "```\n"
        )
        out, dropped = sanitize_visual_blocks(body, {1})
        self.assertEqual(dropped, 1)


class TestInventoryAndEntities(unittest.TestCase):
    """取证盘点落账 + 实体派生（用户 2026-12-11 定）。"""

    def test_inventory_records_zero_hits_with_reason(self):
        md = build_inventory_section(
            db_info={"queries": ["比亚迪元UP 月销"], "hits": 0, "status": "ok"},
            kb_info={"queries": ["元UP 销量"], "hits": 0},
            layer_stats={"kb": {"calls": 1, "hits": 0}, "db": {"calls": 1, "hits": 0},
                         "web": {"calls": 5, "hits": 8}},
        )
        self.assertIn("## 取证盘点", md)
        self.assertIn("零命中（库内无该实体/指标覆盖）", md)
        self.assertIn("知识库层", md)
        self.assertIn("调用 5 次", md)

    def test_inventory_records_auth_warning(self):
        md = build_inventory_section(
            kb_info={"queries": ["q"], "hits": 0,
                     "warning": "网关连接失败(10061)，未静默降级"},
        )
        self.assertIn("异常：网关连接失败", md)

    def test_question_entities_extraction(self):
        from utils.deep_research_engine import question_entities
        ents = question_entities(
            "比亚迪元UP 最新月销多少",
            ["比亚迪元UP 2026-10 月销", "元UP 最新销量"],
        )
        self.assertIn("比亚迪元UP", ents)
        ents2 = question_entities(
            "零跑B10 与吉利银河E5 价格和配置对比",
            ["零跑B10 价格", "银河E5 配置"],
        )
        self.assertIn("零跑B10", ents2)
        self.assertTrue(any("E5" in e for e in ents2))


if __name__ == "__main__":
    unittest.main()
