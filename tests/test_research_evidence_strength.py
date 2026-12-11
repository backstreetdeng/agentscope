# -*- coding: utf-8 -*-
"""M3 取证强度回归：派生检索词 + 多引擎真合并去重。

覆盖 A3-1..A3-4：
1. 默认 DAG 补查（gapfill）检索词读上一步结果派生，而非槽位静态模板；
2. 无缺口/无冲突时不硬补派生轮次（落回静态模板作兜底）；
3. 两引擎均成功 → 结果合并、URL 去重、attempts 长度 ≥2、回执数=去重后结果数；
4. 首引擎成功、第二引擎超时 → 保留首引擎结果且 attempts 记录超时，不丢结果。
"""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import tools.search_layer as sl  # noqa: E402
import utils.research_pipeline as rp  # noqa: E402
from tools.search_layer import ProviderResult, SearchRouter, format_search_text  # noqa: E402
from utils.research_pipeline import Collector  # noqa: E402


def _evidence(layer: str, title: str, snippet: str, slot_id: str, receipt: str) -> dict:
    return {
        "layer": layer, "accepted": True, "title": title, "snippet": snippet,
        "page_text": snippet, "slot_ids": [slot_id], "receipt": receipt,
        "locator": f"http://example.com/{receipt}", "source_type": layer,
        "tier": "P2", "as_of": "", "query": "", "entity_id": "",
    }


class TestGapFillDerivedQueries(unittest.TestCase):
    """A3-1/A3-2：补查词由已取回证据派生，静态模板仅兜底。"""

    def _run(self, evidence, slot_queries, retrieval_queries):
        captured: dict[str, str] = {}

        async def fake_web_slot(collector, ctx, slot, query_override=""):  # noqa: ANN001
            captured["query"] = query_override
            collector.evidence.append(_evidence("web", "补证", "补证", slot["id"], "R-WEB-1"))

        async def fake_kb_slot(collector, ctx, slot, query_override=""):  # noqa: ANN001
            captured["query"] = query_override
            collector.evidence.append(_evidence("kb", "补证", "补证", slot["id"], "R-KB-1"))

        original = (rp._web_slot, rp._kb_slot, rp._coverage, rp._unresolved)
        rp._web_slot, rp._kb_slot = fake_web_slot, fake_kb_slot
        rp._coverage = lambda slots, ev: {}
        rp._unresolved = lambda slots, coverage: []
        try:
            collector = Collector()
            collector.evidence = list(evidence)
            ctx = {
                "collector": collector,
                "slots": [{"id": "price", "name": "价格", "required": True,
                           "min_evidence": 1, "must_include": [], "layers": ["web"]}],
                "slot_queries": slot_queries,
                "unresolved_required_slots": ["price"],
                "tried_layers": {"price": ["kb"]},
                "retrieval_queries": retrieval_queries,
                "coverage": {},
            }
            gap = {"gap_id": "g1", "slot": "price", "name": "价格",
                   "reason": "coverage_below_min", "tried_layers": ["kb"],
                   "candidate_layers": ["web"]}
            status, _ = asyncio.run(rp._run_gapfill(ctx, gap))
            return status, captured, ctx
        finally:
            rp._web_slot, rp._kb_slot, rp._coverage, rp._unresolved = original

    def test_gapfill_uses_derived_query(self) -> None:
        """A3-1：已有证据只覆盖价格，补查词必须是「实体+缺失维度」而非固定模板。"""
        evidence = [_evidence("kb", "理想L6 指导价", "指导价 21.98 万元", "price", "R-0")]
        slot_queries = [{"slot": "price", "query": "理想L6 价格 权益 优惠 2026", "channel": "both"}]
        status, captured, ctx = self._run(evidence, slot_queries, ["理想L6 价格 2026"])
        self.assertEqual(status, "completed")
        query = captured.get("query") or ""
        self.assertTrue(query, "缺口补查必须带派生检索词")
        self.assertIn("理想L6", query)
        self.assertIn("销量", query, "已取回证据只覆盖价格，派生应指向缺失维度")
        self.assertNotEqual(query, "理想L6 价格 权益 优惠 2026", "不得复用槽位静态模板")
        trace = (ctx.get("derive_trace") or {}).get("gapfill") or []
        self.assertTrue(trace, "派生过程必须留 trace")
        self.assertIn("销量", " ".join(trace[-1]["followups"]))
        self.assertEqual(trace[-1].get("query_used"), query)

    def test_gapfill_falls_back_when_no_gap(self) -> None:
        """A3-2：已取回证据覆盖全部维度时，不硬补轮次（派生为空，落回静态模板）。"""
        evidence = [_evidence("kb", "理想L6", "指导价 21.98 万元，月销 8000 台，竞品对比 份额 12%",
                              "price", "R-0")]
        slot_queries = [{"slot": "price", "query": "理想L6 价格 权益 优惠 2026", "channel": "both"}]
        status, captured, ctx = self._run(evidence, slot_queries, ["理想L6 价格 2026"])
        self.assertEqual(status, "completed")
        self.assertEqual(captured.get("query") or "", "", "无缺口时不得硬补派生词，落回静态模板")
        trace = (ctx.get("derive_trace") or {}).get("gapfill") or []
        self.assertTrue(trace)
        self.assertEqual(trace[-1]["followups"], [])
        self.assertEqual(trace[-1].get("query_used"), "")


class _FakeProvider:
    supports_search = True
    supports_fetch = False
    health_timeout = 1.0

    def __init__(self, name: str, result: ProviderResult) -> None:
        self.name = name
        self._result = result
        self.calls = 0

    def health(self, timeout: float = 3.0) -> tuple[bool, str]:
        return True, "ok"

    def search(self, query: str, count: int, timeout: float) -> ProviderResult:
        self.calls += 1
        return self._result


def _result(engine: str, ok: bool, status: str, rows: list[dict], error: str = "") -> ProviderResult:
    return ProviderResult(engine, ok, status, results=list(rows), elapsed_ms=5, error=error)


def _row(title: str, url: str) -> dict:
    return {"title": title, "url": url, "snippet": "", "engine": "fake"}


class TestMultiEngineMerge(unittest.TestCase):
    """A3-3/A3-4：多引擎真合并去重，attempts/回执如实保留。"""

    def setUp(self) -> None:
        self._orig_append = sl._append_record
        sl._append_record = lambda record: None  # 避免测试写检索日志

    def tearDown(self) -> None:
        sl._append_record = self._orig_append

    def _router(self, providers: dict, order: list[str]) -> SearchRouter:
        router = SearchRouter()
        router.providers = providers
        router.search_order = list(order)
        router.fetch_order = []
        router.social_order = []
        router.cache_ttl = 0
        router.health = {}
        router.breakers = {}
        return router

    def test_two_engines_merge_and_dedupe_by_url(self) -> None:
        """A3-3：两引擎均成功 → 合并、URL 去重、attempts≥2、回执数=去重结果数。"""
        a, b, c = _row("A", "http://x/a"), _row("B", "http://x/b"), _row("C", "http://x/c")
        pa = _FakeProvider("fake_a", _result("fake_a", True, "ok", [a, b]))
        pb = _FakeProvider("fake_b", _result("fake_b", True, "ok", [_row("A dup", "http://x/a"), c]))
        router = self._router({"fake_a": pa, "fake_b": pb}, ["fake_a", "fake_b"])
        response = router.search("测试查询", count=5)
        self.assertTrue(response.ok)
        urls = [item["url"] for item in response.results]
        self.assertEqual(urls, ["http://x/a", "http://x/b", "http://x/c"])
        self.assertEqual(len(response.results), len(set(urls)), "URL 必须去重")
        self.assertGreaterEqual(len(response.attempts), 2, "两引擎都必须真实尝试")
        self.assertEqual(pa.calls + pb.calls, 2)
        text = format_search_text(response, "测试查询")
        self.assertEqual(text.count("- RCPT-RET-"), len(response.results), "回执数=去重后结果数")

    def test_first_ok_second_timeout_keeps_results(self) -> None:
        """A3-4：首引擎成功、第二引擎超时 → 保留首引擎结果，attempts 记超时。"""
        a, b = _row("A", "http://x/a"), _row("B", "http://x/b")
        pa = _FakeProvider("fake_a", _result("fake_a", True, "ok", [a, b]))
        pb = _FakeProvider("fake_b", _result("fake_b", False, "timeout", [], error="timeout"))
        router = self._router({"fake_a": pa, "fake_b": pb}, ["fake_a", "fake_b"])
        response = router.search("测试查询", count=5)
        self.assertTrue(response.ok, "首引擎结果不得因第二引擎超时而丢失")
        urls = [item["url"] for item in response.results]
        self.assertEqual(urls, ["http://x/a", "http://x/b"])
        statuses = [item["status"] for item in response.attempts]
        self.assertGreaterEqual(len(response.attempts), 2)
        self.assertIn("timeout", statuses)


if __name__ == "__main__":
    unittest.main()
