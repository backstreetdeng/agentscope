"""Phase 2 知识库：抽取、去重、检索、相关性、工具契约。"""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from knowledge.collect import _is_relevant, load_sources
from knowledge.extract import extract_article
from knowledge.store import KnowledgeStore
from tools.knowledge_tools import KnowledgeSearchTool

HTML = """
<html><head>
<title>理想 L7 智驾实测 - 42 号车库</title>
<meta name="description" content="我们在城市道路实测理想 L7 的智驾与座舱表现，并对比小鹏 G6。" />
<meta property="article:published_time" content="2026-11-20T10:30:00+08:00" />
</head><body>
<nav>首页 车型库 销量排行</nav>
<article><h1>理想 L7 智驾实测</h1>
<p>理想 L7 的城市 NOA 在复杂路口表现稳定，座舱语音响应更快。</p>
<p>对比小鹏 G6，理想 L7 的激光雷达方案成本更高，但雨雾天气更稳。</p>
</article><footer>版权所有</footer></body></html>
"""


class ExtractTests(unittest.TestCase):
    def test_extract_core_fields(self):
        doc = extract_article(HTML, "https://www.42how.com/article/demo", {"id": "42how", "name": "42号车库"})
        self.assertEqual(doc["title"], "理想 L7 智驾实测")
        self.assertTrue(doc["published_at"].startswith("2026-11-20T10:30"))
        self.assertIn("智驾", doc["tags"])
        self.assertIn("理想", doc["brands"])
        self.assertIn("小鹏", doc["brands"])
        self.assertGreater(doc["word_count"], 20)
        # 正文必须全文入库：不截断（截断等于断源）。
        self.assertEqual(len(doc["body_text"]), doc["word_count"])
        self.assertEqual(len(doc["content_hash"]), 64)

    def test_relevance_filter(self):
        auto = {"title": "某车企发布新车型", "body_text": "新车搭载激光雷达"}
        semi = {"title": "存储芯片涨价", "body_text": "NAND 与 DRAM 市场"}
        self.assertTrue(_is_relevant(auto, {}))
        self.assertFalse(_is_relevant(semi, {}))
        self.assertTrue(_is_relevant(auto, {"require_title_auto": True}))
        body_only = {"title": "芯片发布", "body_text": "该芯片用于汽车座舱"}
        self.assertFalse(_is_relevant(body_only, {"require_title_auto": True}))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "documents.jsonl"
        self.store = KnowledgeStore(self.path)
        self.doc = extract_article(HTML, "https://www.42how.com/article/demo", {"id": "42how", "name": "42号车库"})

    def tearDown(self):
        self.tmp.cleanup()

    def test_add_and_dedup(self):
        self.assertEqual(self.store.add(self.doc), "added")
        self.assertEqual(self.store.add(self.doc), "duplicate_url")
        same_hash = dict(self.doc)
        same_hash["url"] = "https://www.42how.com/article/other"
        same_hash["canonical_url"] = "https://www.42how.com/article/other"
        self.assertEqual(self.store.add(same_hash), "duplicate_hash")
        self.assertEqual(self.store.stats()["total"], 1)

    def test_search_filters_and_snippet(self):
        self.store.add(self.doc)
        results = self.store.search("理想 智驾", limit=5)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["source_name"], "42号车库")
        self.assertTrue(results[0]["url"].startswith("https://"))
        self.assertEqual(self.store.search("理想", brand="蔚来"), [])
        self.assertEqual(len(self.store.search("", brand="理想", limit=5)), 1)
        self.assertEqual(self.store.search("", tag="供应链"), [])


class _FakeDB:
    """最小 knowledge DB 桩：单测不依赖真实库。"""

    available = True
    error = ""

    def __init__(self, *args, **kwargs):
        pass

    def search(self, *args, **kwargs):
        return []

    def stats(self):
        return {"total": 0, "by_source": {}, "by_tag": {}, "file": "postgres:knowledge.documents", "file_exists": True}

    def close(self):
        pass


class ToolTests(unittest.TestCase):
    def _hit(self):
        return {
            "status": "hit", "result_status": "hit", "store": "weknora", "query": "理想 L7",
            "count": 1, "strong_count": 1, "weak_count": 0,
            "items": [{"title": "理想 L7 评测", "knowledge_id": "k1", "relevance": "strong",
                       "base_score": 0.012, "coverage_eligible": True}],
            "knowledge_bases": [{"id": "kb1", "name": "市场与用户专题库"}],
            "limit_notice": "单次最多返回 10 条", "limitations": "chunk 级",
            "elapsed_ms": 12, "error_type": "",
        }

    def test_tool_hit_returns_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "knowledge-trace.json"
            tool = KnowledgeSearchTool(trace_path=str(trace))
            with mock.patch("tools.knowledge_tools.search_weknora", return_value=self._hit()):
                payload = json.loads(asyncio.run(tool.call(query="理想 L7", limit=1)).content[0].text)
            self.assertEqual(payload["status"], "hit")
            self.assertEqual(payload["store"], "weknora")
            self.assertEqual(payload["count"], 1)
            self.assertEqual(payload["receipt_ids"], ["RCPT-KB-0001"])
            receipts = trace.with_name(f"{trace.stem}-weknora-receipts.jsonl").read_text(encoding="utf-8")
            self.assertIn("RCPT-KB-0001", receipts)

    def test_tool_error_not_disguised_as_empty(self):
        error = {
            "status": "error", "result_status": "error", "store": "weknora", "query": "x",
            "count": 0, "items": [], "knowledge_bases": [], "error_type": "auth",
            "error": "HTTP 401", "elapsed_ms": 5,
        }
        with tempfile.TemporaryDirectory() as tmp:
            tool = KnowledgeSearchTool(trace_path=str(Path(tmp) / "t.json"))
            with mock.patch("tools.knowledge_tools.search_weknora", return_value=error):
                payload = json.loads(asyncio.run(tool.call(query="x")).content[0].text)
            self.assertEqual(payload["status"], "error")
            self.assertEqual(payload["result_status"], "error")
            self.assertEqual(payload["count"], 0)
            self.assertNotIn("gap", payload)
            self.assertIn("没有查成", payload["message"])

    def test_tool_timeout_is_distinct(self):
        timeout = {
            "status": "timeout", "result_status": "timeout", "store": "weknora", "query": "x",
            "count": 0, "items": [], "knowledge_bases": [], "error_type": "timeout",
            "error": "timeout", "elapsed_ms": 20000,
        }
        with tempfile.TemporaryDirectory() as tmp:
            tool = KnowledgeSearchTool(trace_path=str(Path(tmp) / "t.json"))
            with mock.patch("tools.knowledge_tools.search_weknora", return_value=timeout):
                payload = json.loads(asyncio.run(tool.call(query="x")).content[0].text)
            self.assertEqual(payload["status"], "timeout")
            self.assertNotIn("gap", payload)

    def test_empty_query_retries_once_and_keeps_two_receipts(self):
        first = {
            "status": "empty", "result_status": "empty", "store": "weknora",
            "query": "零跑B10 价格 权益", "intent_query": "零跑B10 价格 权益",
            "count": 0, "strong_count": 0, "weak_count": 0, "items": [],
            "knowledge_bases": [{"id": "kb1", "name": "市场与用户专题库"}], "elapsed_ms": 8,
        }
        weak_items = [
            {"title": "18-零跑 Q3 的尴尬", "relevance": "weak", "base_score": 0.0101,
             "coverage_eligible": False, "relevance_reason": "no_query_match"},
        ]
        second = {
            "status": "empty", "result_status": "empty", "store": "weknora",
            "query": "零跑B10", "intent_query": "零跑B10 价格 权益", "retry": True,
            "count": 1, "strong_count": 0, "weak_count": 1, "weak_only": True,
            "items": weak_items,
            "knowledge_bases": [{"id": "kb1", "name": "市场与用户专题库"}], "elapsed_ms": 7,
        }
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "retry.json"
            tool = KnowledgeSearchTool(trace_path=str(trace))
            with mock.patch("tools.knowledge_tools.search_weknora", side_effect=[first, second]) as mocked:
                payload = json.loads(asyncio.run(tool.call(query="零跑B10 价格 权益")).content[0].text)
            self.assertEqual(mocked.call_count, 2)
            self.assertEqual(payload["receipt_ids"], ["RCPT-KB-0001", "RCPT-KB-0002"])
            self.assertEqual(payload["retry_attempt"]["split_query"], "零跑B10")
            self.assertEqual(payload["retry_attempt"]["receipt_ids"], ["RCPT-KB-0002"])
            self.assertEqual(payload["status"], "empty")
            self.assertEqual(payload["coverage"], "weak_only")
            self.assertEqual(payload["strong_count"], 0)
            self.assertEqual(payload["weak_count"], 1)
            self.assertEqual(payload["items"][0]["relevance"], "weak")
            self.assertEqual(payload["gap"]["dimension"], "knowledge_base")
            lines = trace.with_name("retry-weknora-receipts.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual(json.loads(lines[1])["attempt"], 2)
            self.assertEqual(json.loads(lines[1])["retry_of"], "RCPT-KB-0001")

    def test_portal_enriches_ids_only_after_direct_hit(self):
        portal = {
            "status": "hit", "result_status": "hit", "backend": "portal", "query": "理想 L7",
            "count": 1, "strong_count": 1, "weak_count": 0,
            "items": [{"title": "理想 L7 评测", "document_id": "d1", "version_id": "v1",
                       "chunk_id": "c1", "external_document_id": "e1",
                       "page_number": None, "page_notice": "未请求页码"}],
            "knowledge_bases": [], "elapsed_ms": 5, "error_type": "",
        }
        def fake_enrich(items, limit=3):
            items[0]["page_number"] = 3
            items[0]["page_notice"] = ""
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "p.json"
            tool = KnowledgeSearchTool(trace_path=str(trace))
            with mock.patch("tools.knowledge_tools.backend_mode", return_value="portal"), \
                    mock.patch("tools.knowledge_tools.search_weknora", return_value=self._hit()), \
                    mock.patch("tools.knowledge_tools.search_portal", return_value=portal), \
                    mock.patch("tools.knowledge_tools.enrich_pages", side_effect=fake_enrich):
                payload = json.loads(asyncio.run(
                    tool.call(query="理想 L7", with_page=True)).content[0].text)
            self.assertEqual(payload["backend"], "weknora")
            self.assertEqual(payload["portal_enrichment"]["matched_count"], 1)
            self.assertEqual(payload["items"][0]["portal_document_id"], "d1")
            self.assertEqual(payload["items"][0]["portal_chunk_id"], "c1")
            self.assertEqual(payload["items"][0]["portal_page_number"], 3)
            lines = [json.loads(x) for x in trace.with_name("p-weknora-receipts.jsonl")
                     .read_text(encoding="utf-8").splitlines()]
            self.assertEqual([x["backend"] for x in lines], ["weknora", "portal"])
            self.assertEqual(lines[1]["purpose"], "enrichment")

    def test_portal_failure_does_not_change_direct_decision(self):
        portal_error = {
            "status": "error", "result_status": "error", "backend": "portal", "query": "理想 L7",
            "count": 0, "strong_count": 0, "weak_count": 0, "items": [],
            "error_type": "missing_key", "error": "PORTAL_API_KEY 未配置", "elapsed_ms": 1,
        }
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "fb.json"
            tool = KnowledgeSearchTool(trace_path=str(trace))
            with mock.patch("tools.knowledge_tools.backend_mode", return_value="portal"), \
                    mock.patch("tools.knowledge_tools.search_weknora", return_value=self._hit()), \
                    mock.patch("tools.knowledge_tools.search_portal", return_value=portal_error):
                payload = json.loads(asyncio.run(tool.call(query="理想 L7")).content[0].text)
            self.assertEqual(payload["status"], "hit")
            self.assertEqual(payload["backend"], "weknora")
            self.assertEqual(payload["portal_enrichment"]["status"], "error")
            self.assertEqual(payload["count"], 1)
            self.assertEqual(len(payload["receipt_ids"]), 2)

    def test_direct_empty_does_not_call_portal(self):
        empty = {
            "status": "empty", "result_status": "empty", "backend": "weknora", "query": "特斯拉 Model 3",
            "count": 0, "strong_count": 0, "weak_count": 0, "items": [],
            "knowledge_bases": [], "elapsed_ms": 3, "error_type": "",
        }
        with tempfile.TemporaryDirectory() as tmp:
            tool = KnowledgeSearchTool(trace_path=str(Path(tmp) / "e.json"))
            with mock.patch("tools.knowledge_tools.backend_mode", return_value="portal"), \
                    mock.patch("tools.knowledge_tools.search_weknora", return_value=empty), \
                    mock.patch("tools.knowledge_tools.search_portal") as portal_mock:
                payload = json.loads(asyncio.run(tool.call(query="特斯拉 Model 3")).content[0].text)
            portal_mock.assert_not_called()
            self.assertEqual(payload["status"], "empty")
            self.assertIsNone(payload["portal_enrichment"])
            self.assertEqual(len(payload["receipt_ids"]), 1)

    def test_empty_knowledge_returns_gap_not_web_results(self):
        empty = {
            "status": "empty", "result_status": "empty", "store": "weknora", "query": "特斯拉 Model 3",
            "count": 0, "strong_count": 0, "weak_count": 0, "items": [],
            "knowledge_bases": [{"id": "kb1", "name": "市场与用户专题库"}],
            "limit_notice": "单次最多返回 10 条", "limitations": "chunk 级", "elapsed_ms": 9,
            "error_type": "",
        }
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "knowledge-web-fallback.json"
            tool = KnowledgeSearchTool(trace_path=str(trace))
            with mock.patch("tools.knowledge_tools.search_weknora", return_value=empty):
                payload = json.loads(asyncio.run(tool.call(query="特斯拉 Model 3", limit=1)).content[0].text)
            self.assertEqual(payload["status"], "empty")
            self.assertEqual(payload["result_status"], "empty")
            self.assertEqual(payload["gap"]["dimension"], "knowledge_base")
            self.assertIn("any_search", payload["available_tools"])
            self.assertIn("不得标 na", payload["instruction"])
            saved = json.loads(trace.read_text(encoding="utf-8"))
            self.assertEqual(saved["events"][0]["status"], "knowledge_empty")
            self.assertEqual(saved["events"][0]["knowledge"]["store"], "weknora")


class SearchStatusTests(unittest.TestCase):
    def test_knowledge_search_returns_explicit_deprecation(self):
        # 2026-12-01：knowledge schema 停用，读路径必须显式返回弃用，而不是 0 命中。
        from knowledge.search import DEPRECATION_MESSAGE, search_knowledge

        payload = search_knowledge("不可能存在的词", limit=1, db=_FakeDB())
        self.assertEqual(payload["status"], "deprecated")
        self.assertTrue(payload["deprecated"])
        self.assertEqual(payload["count"], 0)
        self.assertEqual(payload["items"], [])
        self.assertEqual(payload["message"], DEPRECATION_MESSAGE)
        self.assertEqual(payload["replacement"], "WeKnora")


class SourceConfigTests(unittest.TestCase):
    def test_three_sources(self):
        ids = {item["id"] for item in load_sources()}
        self.assertEqual(ids, {"gasgoo", "42how", "eet-china"})


if __name__ == "__main__":
    unittest.main()
