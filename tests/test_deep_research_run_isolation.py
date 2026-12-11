"""MKT-002：深度调研 run 隔离与内部数据库分层/回执的回归测试。"""
from __future__ import annotations

import asyncio
import re
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import build_deep_research_run_id  # noqa: E402
from tools.custom_tools import (  # noqa: E402
    begin_run_scope,
    end_run_scope,
    get_tool_call_events,
    record_tool_call,
)
from utils.deep_research_engine import (  # noqa: E402
    append_source_section,
    build_evidence_block,
    build_evidence_overview,
    ensure_receipts,
)
from utils.harness import get_active_trace_id, set_active_trace  # noqa: E402
from utils.research_db_layer import classify_query, split_queries  # noqa: E402
from utils.research_report_validation import _URL_PATTERN  # noqa: E402


class RunIdTest(unittest.TestCase):
    def test_run_id_binds_user_and_is_unique(self):
        first = build_deep_research_run_id("u-alice")
        second = build_deep_research_run_id("u-alice")
        self.assertIn("-u-alice-", first)
        self.assertNotEqual(first, second)
        self.assertTrue(re.match(r"^skill-\d{8}-\d{6}-[0-9A-Za-z_-]{1,32}-[0-9a-f]{8}$", first))

    def test_empty_user_falls_back_to_anon(self):
        self.assertIn("-anon-", build_deep_research_run_id(""))


class ToolLedgerIsolationTest(unittest.TestCase):
    def test_concurrent_threads_keep_own_events_and_trace(self):
        barrier = threading.Barrier(2)

        def worker(name: str):
            token = begin_run_scope()
            set_active_trace(f"trace-{name}")
            try:
                barrier.wait(timeout=5)
                record_tool_call(f"tool_{name}", "success", f"detail-{name}")
                time.sleep(0.05)
                return get_tool_call_events(), get_active_trace_id()
            finally:
                end_run_scope(token)

        with ThreadPoolExecutor(max_workers=2) as pool:
            result_a, result_b = list(pool.map(worker, ["a", "b"]))

        events_a, trace_a = result_a
        events_b, trace_b = result_b
        self.assertEqual(trace_a, "trace-a")
        self.assertEqual(trace_b, "trace-b")
        self.assertEqual([e["name"] for e in events_a], ["tool_a"])
        self.assertEqual([e["name"] for e in events_b], ["tool_b"])

    def test_scope_propagates_into_to_thread(self):
        async def run_scope() -> list[dict]:
            token = begin_run_scope()
            try:
                await asyncio.to_thread(record_tool_call, "db_search", "success", "worker-thread")
                return get_tool_call_events()
            finally:
                end_run_scope(token)

        events = asyncio.run(run_scope())
        self.assertEqual([e["name"] for e in events], ["db_search"])

    def test_scope_does_not_leak_to_caller(self):
        token = begin_run_scope()
        record_tool_call("scoped", "success", "")
        end_run_scope(token)
        self.assertEqual(get_tool_call_events(), [])


class LayeringTest(unittest.TestCase):
    def test_split_queries_by_shape(self):
        structured, unstructured = split_queries(
            ["理想L9 2025年销量", "乐道L90 参数配置", "新能源汽车行业趋势 2026", "某政策解读 影响分析"]
        )
        self.assertIn("理想L9 2025年销量", structured)
        self.assertIn("乐道L90 参数配置", structured)
        self.assertIn("新能源汽车行业趋势 2026", unstructured)
        self.assertIn("某政策解读 影响分析", unstructured)

    def test_classify_price_as_structured(self):
        self.assertEqual(classify_query("零跑B10 价格与优惠"), "structured")


class ReportLayerMarkingTest(unittest.TestCase):
    def _sources(self):
        return [
            {
                "n": 1, "origin": "db", "tier": "DB", "title": "工信部公告款型配置：理想L9",
                "url": "pg://vectordb/miit.ods_pz_base_info?model_name=%E7%90%86%E6%83%B3L9",
                "as_of": "2026-12-05", "page_text": "CLTC纯电续航里程(km)=215",
                "receipt": "RCPT-DB-AAAAAAAAAA", "table": "miit.ods_pz_base_info",
            },
            {
                "n": 2, "origin": "web", "tier": "P1", "title": "某媒体",
                "url": "https://example.com/a", "as_of": "2026-11-01", "page_text": "text",
            },
        ]

    def test_evidence_block_marks_db_and_web_receipts(self):
        sources = self._sources()
        ensure_receipts(sources)
        block = build_evidence_block(sources)
        self.assertIn("（DB·miit.ods_pz_base_info｜回执 RCPT-DB-", block)
        self.assertIn("RCPT-WEB-", block)

    def test_reference_section_uses_pg_locator(self):
        text = append_source_section("# 报告", self._sources())
        self.assertIn("[DB·miit.ods_pz_base_info]", text)
        self.assertIn("pg://vectordb/", text)

    def test_overview_reports_db_layer_not_unconnected(self):
        sources = self._sources()
        ensure_receipts(sources)
        overview = build_evidence_overview(
            sources,
            queries=["理想L9 销量"],
            kb_info={"hits": 0, "sufficient": False, "queries": ["理想L9 销量"]},
            db_info={"hits": 1, "tables": ["miit.ods_pz_base_info"], "gap": [], "queries": ["理想L9 销量"]},
        )
        # 文案在 2026-12-11 改为「结构化事实再落内部数据库取权威口径（命中 N 条，表：…）」，
        # 断言跟随真实期望：DB 层必须显示命中数与具体表名，且不得被标成未接入。
        self.assertIn("内部数据库取权威口径（命中 1 条", overview)
        self.assertIn("表：miit.ods_pz_base_info", overview)
        self.assertIn("来源分层：DB 1", overview)
        self.assertNotIn("未接入", overview)

    def test_validator_accepts_pg_locator_but_not_plain_text(self):
        self.assertTrue(_URL_PATTERN.search("pg://vectordb/miit.ods_pz_base_info?model_name=x"))
        self.assertFalse(_URL_PATTERN.search("miit.ods_pz_base_info 无定位"))


class WrapperScopeTest(unittest.TestCase):
    def test_app_imports_sources_threshold(self):
        import app

        # t2 在无派生查询时会走 len(sources) < MIN_USABLE_SOURCES，缺 import 会整节点失败。
        self.assertIsInstance(app.MIN_USABLE_SOURCES, int)

    def test_entry_wrapper_creates_isolated_scoped_run(self):
        import app

        async def fake_dag(question, config, run_id):
            record_tool_call("web_search", "success", question)
            return {
                "run_id": run_id,
                "trace": get_active_trace_id(),
                "events": get_tool_call_events(),
            }

        original = app._run_deep_research_dag
        app._run_deep_research_dag = fake_dag
        try:
            result = asyncio.run(app.run_deep_research_skill("测试题", {}, user_id="u-test"))
        finally:
            app._run_deep_research_dag = original

        self.assertIn("-u-test-", result["run_id"])
        self.assertEqual(result["trace"], result["run_id"])
        self.assertEqual([event["name"] for event in result["events"]], ["web_search"])
        # run 结束后不得把台账泄漏给调用方上下文
        self.assertEqual(get_tool_call_events(), [])


if __name__ == "__main__":
    unittest.main()
