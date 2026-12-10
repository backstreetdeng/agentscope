# -*- coding: utf-8 -*-
"""知识门户检索 rerank 精排单测（utils/kb_portal.py，MKT-003 2026-12-10）。

覆盖：rerank 生效时按语义分重排并标注 ranked_by；rerank 不可达时显式回落
bigram 序并附 rerank_warning，不静默假装精排。网络全部 mock，不依赖 146。
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import utils.kb_portal as kb_portal  # noqa: E402
from utils.kb_portal import KbPortalClient, infer_business_domain  # noqa: E402

DOCS = [
    {"id": "a", "title": "零跑B10 销量报告", "folder_path": "/行业研究/销量", "created_at": "2026-12-01",
     "core_searchable": True, "tags": []},
    {"id": "b", "title": "银河E5 产品综述", "folder_path": "/行业研究/综述", "created_at": "2026-12-02",
     "core_searchable": True, "tags": []},
    {"id": "c", "title": "购置税政策汇编", "folder_path": "/政策标准/税收", "created_at": "2026-12-03",
     "core_searchable": True, "tags": []},
]


def _client() -> KbPortalClient:
    client = KbPortalClient.__new__(KbPortalClient)
    client.base_url = "http://portal.example"
    client.list_documents = lambda: list(DOCS)
    client.download_document = lambda doc_id: f"文档{doc_id} 正文内容 " * 20
    return client


SEMANTIC_ITEMS = [
    {"document_id": "s1", "chunk_id": "c1", "title": "语义命中一", "filename": "a.pdf",
     "score": 0.012, "rerank_score": 0.9, "relevance_basis": "正文与图文依据匹配 · 模型重排",
     "matched_terms": ["零跑"], "evidence_excerpt": "证据片段一", "document_year": None},
    {"document_id": "s2", "chunk_id": "c2", "title": "语义命中二", "filename": "b.pdf",
     "score": 0.008, "rerank_score": 0.1, "relevance_basis": "模型重排",
     "matched_terms": [], "content": "整段正文内容", "document_year": "2026"},
]


class SemanticSearchTest(unittest.TestCase):
    """门户 /api/search/knowledge 优先路径：命中映射、失败/零命中显式回落。"""

    def setUp(self):
        import os
        self._saved = os.environ.get("KB_SEMANTIC_SEARCH")
        os.environ["KB_SEMANTIC_SEARCH"] = "1"

    def tearDown(self):
        import os
        if self._saved is None:
            os.environ.pop("KB_SEMANTIC_SEARCH", None)
        else:
            os.environ["KB_SEMANTIC_SEARCH"] = self._saved

    def test_semantic_hits_mapped(self):
        client2 = KbPortalClient.__new__(KbPortalClient)
        client2.base_url = "http://portal.example"
        client2.timeout = 12.0
        client2._token = "t"
        client2._session = lambda: _FakeSession({"items": SEMANTIC_ITEMS})
        hits = client2._knowledge_search(["零跑 价格"], 4)
        self.assertEqual(len(hits), 2)
        h = hits[0]
        self.assertEqual(h["ranked_by"], "portal_semantic")
        self.assertEqual(h["rerank_score"], 0.9)
        self.assertIn("模型重排", h["relevance_basis"])
        self.assertTrue(h["doc_id"])
        self.assertTrue(h["receipt"].startswith("RCPT-KB-"))
        self.assertEqual(hits[1]["snippet"], "整段正文内容"[:420])

    def test_semantic_hits_have_domain_label(self):
        client2 = KbPortalClient.__new__(KbPortalClient)
        client2.base_url = "http://portal.example"
        client2.timeout = 12.0
        client2._token = "t"
        client2._session = lambda: _FakeSession({"items": [
            dict(SEMANTIC_ITEMS[0], title="某车型投诉与质量分析", evidence_excerpt="故障与召回情况"),
            dict(SEMANTIC_ITEMS[1], title="无关键词条目", content="普通内容"),
        ]})
        hits = client2._knowledge_search(["质量"], 2)
        self.assertEqual(hits[0]["business_domain"], "口碑")
        self.assertEqual(hits[1]["business_domain"], "综合")


class TestInferBusinessDomain(unittest.TestCase):
    """KB 域标签映射（用户 2026-12-10 定）：关键词规则，未命中归综合。"""

    def test_rules(self):
        self.assertEqual(infer_business_domain("2026 销量与份额"), "市场")
        self.assertEqual(infer_business_domain("电池平台技术参数"), "技术")
        self.assertEqual(infer_business_domain("用户投诉质量"), "口碑")
        self.assertEqual(infer_business_domain("购置税政策"), "政策")

    def test_fallback(self):
        self.assertEqual(infer_business_domain("无关键词文档"), "综合")
        self.assertEqual(infer_business_domain("", None, ""), "综合")

    def test_semantic_failure_falls_back_with_note(self):
        client = _client()

        def boom(queries, top_docs):
            raise kb_portal.KbPortalError("unavailable", "门户语义接口超时")

        client._knowledge_search = boom
        orig = kb_portal._rerank_scores
        kb_portal._rerank_scores = lambda q, docs, timeout=8: [3.0, 2.0, 1.0]
        try:
            hits = client.search(["车型 分析"], min_score=0, top_docs=2)
        finally:
            kb_portal._rerank_scores = orig
        self.assertEqual(hits[0]["ranked_by"], "rerank")
        self.assertIn("已回落", hits[0]["retrieval_note"])

    def test_semantic_zero_hits_falls_back_with_note(self):
        client = _client()
        client._knowledge_search = lambda queries, top_docs: []
        orig = kb_portal._rerank_scores
        kb_portal._rerank_scores = lambda q, docs, timeout=8: None
        try:
            hits = client.search(["车型 分析"], min_score=0, top_docs=2)
        finally:
            kb_portal._rerank_scores = orig
        self.assertEqual(hits[0]["ranked_by"], "bigram_fallback")
        self.assertIn("零命中", hits[0]["retrieval_note"])


class _FakeSession:
    def __init__(self, payload):
        self._payload = payload

    def post(self, url, json=None, timeout=None):
        import json as _json

        class R:
            status_code = 200

            def json(self):
                return self._p
        r = R()
        r._p = self._payload
        self.body = _json.dumps(self._payload)
        return r


class RerankSearchTest(unittest.TestCase):
    def setUp(self):
        import os
        self._saved = os.environ.get("KB_SEMANTIC_SEARCH")
        os.environ["KB_SEMANTIC_SEARCH"] = "0"  # 强制本地路径，语义路径由 SemanticSearchTest 覆盖

    def tearDown(self):
        import os
        if self._saved is None:
            os.environ.pop("KB_SEMANTIC_SEARCH", None)
        else:
            os.environ["KB_SEMANTIC_SEARCH"] = self._saved

    def test_rerank_reorders_and_annotates(self):
        client = _client()
        orig = kb_portal._rerank_scores
        kb_portal._rerank_scores = lambda q, docs, timeout=8: [1.0, 9.0, 5.0]
        try:
            hits = client.search(["车型 分析"], min_score=0, top_docs=2)
        finally:
            kb_portal._rerank_scores = orig
        self.assertEqual([h["doc_id"] for h in hits], ["b", "c"])  # 按 rerank 分 9 > 5 取前 2
        self.assertTrue(all(h["ranked_by"] == "rerank" for h in hits))
        self.assertEqual([h["rerank_score"] for h in hits], [9.0, 5.0])
        self.assertNotIn("rerank_warning", hits[0])

    def test_rerank_unreachable_falls_back_with_warning(self):
        client = _client()
        orig = kb_portal._rerank_scores
        kb_portal._rerank_scores = lambda q, docs, timeout=8: None
        try:
            hits = client.search(["车型 分析"], min_score=0, top_docs=3)
        finally:
            kb_portal._rerank_scores = orig
        self.assertEqual([h["doc_id"] for h in hits], ["a", "b", "c"])  # bigram 原序
        self.assertTrue(all(h["ranked_by"] == "bigram_fallback" for h in hits))
        self.assertIsNone(hits[0]["rerank_score"])
        self.assertIn("rerank", hits[0].get("rerank_warning", ""))
        self.assertNotIn("rerank_warning", hits[1])  # 告警只标在首条

    def test_rerank_scores_returns_none_on_bad_payload(self):
        import io
        import json as _json
        import urllib.request as _rq

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        saved = _rq.urlopen
        _rq.urlopen = lambda req, timeout=8: FakeResp(_json.dumps({"results": []}).encode())
        try:
            self.assertIsNone(kb_portal._rerank_scores("q", ["d1", "d2"]))
        finally:
            _rq.urlopen = saved


if __name__ == "__main__":
    unittest.main()
