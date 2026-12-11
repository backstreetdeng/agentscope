# -*- coding: utf-8 -*-
"""M2 实体消歧单测（utils/research_pipeline.py）。

断言：
- 多候选/同名多版本 → ambiguous + candidates 非空 + requires_requery，绝不静默取首行；
- 无 selected_id 不命中；带 selected_id 重查后 entity_id/命中按该候选；
- 近似候选（新车型/同名不同动力）不得静默替换，报告按无数据/待重查处理。
"""
import asyncio
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils import research_pipeline as rp  # noqa: E402

MODEL = "零跑B10"


def _ctx(selected_id=""):
    return {
        "resolved": {"entities": [{"type": "model", "canonical": MODEL}]},
        "understood": {},
        "node_meta": {},
        "selected_entity_id": selected_id,
        "entity_candidates": [],
        "entity_requery": {},
    }


def _stub(items, detail=None):
    def _invoke(capability, tool=None, **payload):
        if tool == "miit_search_models":
            return {"success": True, "items": items}
        if tool == "miit_get_model_detail":
            return detail or {"success": True, "model_name": MODEL, "type_name": "",
                              "hard_params": {"车长": 4515}, "items": [{}]}
        return {"success": True, "items": [], "raw": "", "status": "empty"}
    return _invoke


TWO_VARIANTS = [
    {"car_id": "car_a", "model_name": MODEL, "type_name": "增程 2026款"},
    {"car_id": "car_b", "model_name": MODEL, "type_name": "纯电 2026款"},
]


class TestSelectModelCandidate(unittest.TestCase):
    def test_multiple_exact_is_ambiguous(self):
        decision = rp.select_model_candidate(TWO_VARIANTS, MODEL)
        self.assertEqual(decision["match"], "ambiguous")
        self.assertIsNone(decision["pick"])
        self.assertTrue(decision["requires_requery"])
        self.assertEqual(len(decision["candidates"]), 2)
        self.assertTrue(all(c["id"] for c in decision["candidates"]))

    def test_selected_id_requery(self):
        decision = rp.select_model_candidate(TWO_VARIANTS, MODEL, selected_id="car_b")
        self.assertEqual(decision["match"], "selected")
        self.assertEqual(decision["pick"]["car_id"], "car_b")
        self.assertFalse(decision["requires_requery"])
        chosen = [c for c in decision["candidates"] if c["match"] == "selected"]
        self.assertEqual(chosen[0]["id"], "car_b")

    def test_partial_only_not_replaced(self):
        items = [{"car_id": "x1", "model_name": "哪吒L 增程", "type_name": "2026款"}]
        decision = rp.select_model_candidate(items, "哪吒L")
        self.assertEqual(decision["match"], "ambiguous")
        self.assertIsNone(decision["pick"])
        self.assertEqual(decision["candidates"][0]["match"], "partial")

    def test_single_exact_picks(self):
        items = [{"car_id": "car_a", "model_name": MODEL, "type_name": "2026款"}]
        decision = rp.select_model_candidate(items, MODEL)
        self.assertEqual(decision["match"], "exact")
        self.assertEqual(decision["pick"]["car_id"], "car_a")

    def test_no_items(self):
        decision = rp.select_model_candidate([], MODEL)
        self.assertEqual(decision["match"], "none")
        self.assertIsNone(decision["pick"])


class TestPathParamsDisambiguation(unittest.TestCase):
    def test_ambiguous_records_candidates_and_no_hit(self):
        ctx = _ctx()
        collector = rp.Collector()
        with mock.patch("utils.research_pipeline.invoke", side_effect=_stub(TWO_VARIANTS)):
            asyncio.run(rp._path_params(collector, ctx, "params"))
        self.assertEqual(collector.layer_stats()["db"]["hits"], 0)
        requery = ctx["entity_requery"]["models"][MODEL]
        self.assertTrue(requery["requires_requery"])
        self.assertEqual(len(requery["candidates"]), 2)
        self.assertEqual(len(ctx["entity_candidates"]), 2)
        reasons = [m["reason"] for m in collector.misses]
        self.assertIn("entity_ambiguous", reasons)

    def test_selected_id_requery_hits(self):
        ctx = _ctx(selected_id="car_b")
        collector = rp.Collector()
        with mock.patch("utils.research_pipeline.invoke", side_effect=_stub(TWO_VARIANTS)):
            asyncio.run(rp._path_params(collector, ctx, "params"))
        self.assertEqual(collector.layer_stats()["db"]["hits"], 1)
        self.assertFalse(ctx["entity_requery"])  # 已消歧，无待重查
        self.assertIn("car_b", collector.evidence[0]["locator"])

    def test_partial_entity_writes_no_data_gap(self):
        ctx = _ctx()
        collector = rp.Collector()
        items = [{"car_id": "x1", "model_name": MODEL + " 增程", "type_name": "2026款"}]
        with mock.patch("utils.research_pipeline.invoke", side_effect=_stub(items)):
            asyncio.run(rp._path_params(collector, ctx, "params"))
        self.assertEqual(collector.layer_stats()["db"]["hits"], 0)
        self.assertEqual(ctx["entity_requery"]["models"][MODEL]["match"], "ambiguous")


if __name__ == "__main__":
    unittest.main()
