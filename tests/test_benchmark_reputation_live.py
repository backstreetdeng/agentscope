"""S3 波2 口碑免费三段：取值、缺口与 diff 行为测试。"""
from __future__ import annotations

import unittest

from utils.benchmark_reputation_chain import bci_series_keys
from utils.benchmark_reputation_live import build_cell, build_wave2_diff, kb_probe


def rep_payload(autohome: int, dongchedi: int, latest: str = "2026-12-10") -> dict:
    receipts = {
        "autohome": {"id": "RCPT-W2-REP-x-AH", "source_name": "汽车之家认证车主口碑"},
        "dongchedi": {"id": "RCPT-W2-REP-x-DC", "source_name": "懂车帝认证车主口碑"},
    }
    return {
        "count": autohome + dongchedi,
        "sources": {"autohome": autohome, "dongchedi": dongchedi},
        "latest": {"autohome": latest, "dongchedi": latest},
        "data_version": "2da46db5",
        "receipts": receipts,
        "queries": 2,
    }


def bci_payload(total: int, platforms: dict | None = None) -> dict:
    return {"count": total, "platforms": platforms or {"dy": total}}


class KbProbeTests(unittest.TestCase):
    def test_gateway_error_falls_back_to_weknora_weak_only(self):
        def boom(_query):
            raise ConnectionError("拒绝连接")

        result = kb_probe(
            "Ray7",
            gateway_search=boom,
            weknora_search=lambda _q: {"status": "empty", "strong_count": 0, "weak_count": 1},
        )
        self.assertEqual(result["count"], 0)
        self.assertEqual(result["status"], "empty")
        self.assertEqual([item["backend"] for item in result["attempts"]],
                         ["portal_gateway", "weknora"])
        self.assertFalse(result["attempts"][0]["ok"])

    def test_weknora_strong_hit_counts(self):
        result = kb_probe(
            "银河TT", gateway_search=lambda _q: {"count": 0, "items": []},
            weknora_search=lambda _q: {"status": "ok", "strong_count": 2, "weak_count": 0},
        )
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["status"], "ok")

    def test_strong_hit_without_model_mention_is_rejected(self):
        payload = {"count": 10, "strong_count": 1, "weak_count": 9, "items": [
            {"title": "问界M8用户画像及购车旅程调研报告.pdf", "snippet": "车主口碑 38.3%",
             "relevance": "strong"},
        ]}
        result = kb_probe("Ray7", gateway_search=lambda _q: payload,
                          weknora_search=lambda _q: {"status": "empty", "strong_count": 0})
        self.assertEqual(result["count"], 0)
        self.assertEqual(result["status"], "strong_irrelevant")
        self.assertIn("问界M8", result["attempts"][0]["strong_rejected_titles"][0])

    def test_strong_hit_with_model_mention_counts(self):
        payload = {"count": 10, "strong_count": 1, "weak_count": 9, "items": [
            {"title": "埃安Ray7用户口碑报告.pdf", "snippet": "车主评价",
             "relevance": "strong"},
        ]}
        result = kb_probe("Ray7", gateway_search=lambda _q: payload,
                          weknora_search=lambda _q: {"status": "empty"})
        self.assertEqual(result["count"], 1)


class AliasTests(unittest.TestCase):
    def test_yinhe_tt_alias_covers_bci_series_name(self):
        keys = bci_series_keys("银河TT")
        self.assertIn("吉利银河ttultra", keys)
        self.assertIn("银河tt", keys)


class BuildCellTests(unittest.TestCase):
    def test_two_platforms_confirmed_with_two_receipts(self):
        cell = build_cell("银河TT", {"count": 0}, bci_payload(362), rep_payload(171, 165))
        self.assertEqual(cell["status"], "confirmed")
        self.assertEqual(cell["value"], "336")
        self.assertEqual(len(cell["receipt_id"]), 2)
        self.assertEqual(cell["source_tier"], "P2")
        self.assertTrue(cell["downgraded"])
        self.assertIn("非车主样本", cell["note"])
        self.assertIn("不并入", cell["note"])

    def test_one_platform_single_source(self):
        cell = build_cell("A06", {"count": 0}, bci_payload(0, {}), rep_payload(200, 0))
        self.assertEqual(cell["status"], "single_source")
        self.assertEqual(len(cell["receipt_id"]), 1)

    def test_zero_certified_is_na_with_free_only_reason(self):
        cell = build_cell("Ray7", {"count": 0, "attempts": []}, bci_payload(2313), rep_payload(0, 0))
        self.assertEqual(cell["status"], "na")
        self.assertTrue(cell["missing_reason"].startswith("tier_exhausted_free_only"))
        self.assertIn("不得判为", cell["missing_reason"])
        self.assertEqual(cell["missing_status"], "tier_exhausted_free_only")
        self.assertNotIn("无口碑；", cell["missing_reason"])


class DiffTests(unittest.TestCase):
    def test_diff_counts_na_to_value_and_still_missing(self):
        baseline = {"cells": [
            {"model": "Ray7", "dimension": "口碑", "value": "na", "status": "na"},
            {"model": "银河TT", "dimension": "口碑", "value": "", "status": "na"},
        ]}
        result = {"cells": [
            build_cell("Ray7", {"count": 0, "attempts": []}, bci_payload(2313), rep_payload(0, 0)),
            build_cell("银河TT", {"count": 0, "attempts": []}, bci_payload(362), rep_payload(171, 165)),
        ]}
        probes = {
            "Ray7": {"kb": {"count": 0, "attempts": []}, "bci": bci_payload(2313),
                     "rep": rep_payload(0, 0)},
            "银河TT": {"kb": {"count": 0, "attempts": []}, "bci": bci_payload(362),
                       "rep": rep_payload(171, 165)},
        }
        diff = build_wave2_diff(baseline, result, probes, {"ready": True})
        self.assertEqual(diff["summary"]["na_to_value"], 1)
        self.assertEqual(diff["summary"]["still_missing"], 1)
        self.assertEqual(diff["summary"]["value_to_na_value"], 0)
        self.assertEqual(diff["tiers"]["bci"]["cars_matched"], 2)
        self.assertEqual(diff["tiers"]["rep"]["comments"], 336)
        self.assertEqual(diff["missing_reasons"]["tier_exhausted_free_only"], 1)


if __name__ == "__main__":
    unittest.main()
