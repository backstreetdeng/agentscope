"""联网补证：证据回执、工具留痕与交付门禁。"""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from knowledge.evidence import GAP_STATEMENT, record_search_event
from knowledge.fallback_trace import fallback_citation_failures
from tools.custom_tools import AnySearchTool


class EvidenceRecorderTests(unittest.TestCase):
    def test_search_event_assigns_receipt_and_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "knowledge-web-fallback.json"
            event = record_search_event(
                str(trace), "any_search", "小米YU7 售价",
                [{"title": "售价", "url": "https://example.com/price", "snippet": "23.35 万"}],
            )
            self.assertEqual(event["status"], "web_evidence_found")
            receipt = event["evidence"][0]["receipt_id"]
            self.assertTrue(receipt.startswith("RCPT-WEB-"))
            self.assertEqual(event["evidence"][0]["tool"], "any_search")
            self.assertEqual(event["evidence"][0]["query"], "小米YU7 售价")
            saved = json.loads(trace.read_text(encoding="utf-8"))
            self.assertEqual(saved["events"][0]["evidence"][0]["receipt_id"], receipt)

    def test_empty_tool_call_is_recorded_without_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "knowledge-web-fallback.json"
            event = record_search_event(str(trace), "any_search", "不存在的车", [], status="empty")
            self.assertEqual(event["status"], "tool_empty")
            self.assertEqual(event["evidence"], [])
            self.assertEqual(event["attempts"][0]["hits"], 0)


class ToolInstrumentationTests(unittest.TestCase):
    def test_any_search_output_contains_citable_receipt(self):
        formatted = "1. YU7 售价\nURL: https://example.com/yu7\n摘要: 23.35 万起"
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "knowledge-web-fallback.json"
            tool = AnySearchTool(evidence_trace_path=str(trace))
            with mock.patch(
                "tools.custom_tools.anysearch_search",
                return_value=(0, formatted, "", Path("http-rest")),
            ):
                chunk = asyncio.run(tool.call(query="小米YU7 售价", max_results=3))
            text = chunk.content[0].text
            self.assertIn("RCPT-WEB-", text)
            self.assertIn("https://example.com/yu7", text)
            saved = json.loads(trace.read_text(encoding="utf-8"))
            self.assertEqual(saved["events"][0]["tool"], "any_search")
            self.assertEqual(saved["events"][0]["evidence"][0]["url"], "https://example.com/yu7")


class FallbackGateTests(unittest.TestCase):
    def test_found_but_not_cited_fails(self):
        events = [{
            "status": "web_evidence_found",
            "evidence": [{"receipt_id": "RCPT-WEB-ABC-01", "url": "https://example.com/a"}],
        }]
        self.assertTrue(fallback_citation_failures(events, {"cells": []}, "报告正文"))
        self.assertFalse(
            fallback_citation_failures(events, {"cells": [{"receipt_id": "RCPT-WEB-ABC-01"}]}, "报告正文")
        )

    def test_knowledge_empty_requires_gap_statement(self):
        events = [{"status": "knowledge_empty", "gap_statement": GAP_STATEMENT}]
        self.assertTrue(fallback_citation_failures(events, {}, "报告正文"))
        self.assertFalse(fallback_citation_failures(events, {}, "报告正文\n" + GAP_STATEMENT))

    def test_mixed_events_only_require_one_cited_evidence(self):
        events = [
            {"status": "web_evidence_found", "evidence": [{"receipt_id": "RCPT-WEB-ABC-01", "url": "https://example.com/a"}]},
            {"status": "knowledge_empty", "gap_statement": GAP_STATEMENT},
        ]
        self.assertTrue(fallback_citation_failures(events, {}, "报告正文"))
        self.assertFalse(
            fallback_citation_failures(events, {"cells": [{"receipt_id": "RCPT-WEB-ABC-01"}]}, "报告正文")
        )


if __name__ == "__main__":
    unittest.main()
