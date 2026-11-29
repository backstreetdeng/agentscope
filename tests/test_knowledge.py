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
    def test_tool_schema_and_async_call(self):
        tool = KnowledgeSearchTool()
        self.assertEqual(tool.name, "knowledge_search")
        self.assertIn("query", tool.input_schema["properties"])
        with mock.patch("knowledge.search.KnowledgeDB", _FakeDB):
            chunk = asyncio.run(tool.call(query="不可能存在的词", limit=1))
        payload = json.loads(chunk.content[0].text)
        self.assertEqual(payload["status"], "success")
        self.assertEqual(payload["store"], "postgres")
        self.assertEqual(payload["db_status"], "ok")
        self.assertIn("items", payload)


class SourceConfigTests(unittest.TestCase):
    def test_three_sources(self):
        ids = {item["id"] for item in load_sources()}
        self.assertEqual(ids, {"gasgoo", "42how", "eet-china"})


if __name__ == "__main__":
    unittest.main()
