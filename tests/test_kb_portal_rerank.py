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
from utils.kb_portal import KbPortalClient  # noqa: E402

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


class RerankSearchTest(unittest.TestCase):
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
