"""联网补证：证据回执、工具留痕与交付门禁。"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from knowledge.evidence import GAP_STATEMENT, record_search_event
from knowledge.fallback_trace import TRACE_FILENAME, fallback_citation_failures
from tools.custom_tools import AnySearchTool, WebFetchTool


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


class TraceAtomicityTests(unittest.TestCase):
    """回归：trace 路径传目录时不得生成 outputs.tmp -> outputs 的目录替换。"""

    def test_directory_trace_path_falls_back_to_trace_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            outputs = Path(tmp) / "outputs"
            outputs.mkdir()
            event = record_search_event(str(outputs), "web_fetch", "https://example.com", [])
            self.assertEqual(event["status"], "tool_empty")
            target = outputs / TRACE_FILENAME
            self.assertTrue(target.is_file())
            self.assertFalse((Path(tmp) / "outputs.tmp").exists())
            saved = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(len(saved["events"]), 1)
            self.assertEqual(saved["events"][0]["trace_path"], str(target))

    def test_concurrent_appends_keep_all_events_without_temp_leftovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / TRACE_FILENAME
            errors: list[Exception] = []

            def worker(index: int) -> None:
                try:
                    record_search_event(
                        str(trace), "web_fetch", f"https://example.com/{index}",
                        [{"title": f"t{index}", "url": f"https://example.com/{index}"}],
                    )
                except Exception as exc:  # noqa: BLE001 - 线程内异常带回主线程断言
                    errors.append(exc)

            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(worker, range(12)))
            self.assertEqual(errors, [])
            saved = json.loads(trace.read_text(encoding="utf-8"))
            self.assertEqual(len(saved["events"]), 12)
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])
            self.assertEqual(list(Path(tmp).glob(".*.tmp")), [])

    def test_replace_retries_when_target_is_locked(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / TRACE_FILENAME
            real_replace = os.replace
            calls = {"count": 0}

            def flaky_replace(src, dst):
                calls["count"] += 1
                if calls["count"] < 3:
                    raise PermissionError(13, "拒绝访问", str(dst))
                return real_replace(src, dst)

            with mock.patch("knowledge.fallback_trace.os.replace", side_effect=flaky_replace):
                record_search_event(str(trace), "web_fetch", "https://example.com", [])
            self.assertEqual(calls["count"], 3)
            saved = json.loads(trace.read_text(encoding="utf-8"))
            self.assertEqual(len(saved["events"]), 1)
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])


class WebFetchInstrumentationTests(unittest.TestCase):
    def test_timeout_records_failed_event_and_reraises(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / TRACE_FILENAME
            tool = WebFetchTool(evidence_trace_path=str(trace))
            with mock.patch(
                "tools.custom_tools.fetch_url_text", side_effect=TimeoutError("timed out")
            ):
                with self.assertRaises(TimeoutError):
                    asyncio.run(tool.call(url="https://example.com"))
            saved = json.loads(trace.read_text(encoding="utf-8"))
            self.assertEqual(saved["events"][0]["status"], "tool_failed")
            self.assertEqual(saved["events"][0]["attempts"][0]["status"], "failed")
            self.assertIn("TimeoutError", saved["events"][0]["attempts"][0]["error"])

    def test_concurrent_fetch_same_url_keeps_both_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / TRACE_FILENAME
            tool = WebFetchTool(evidence_trace_path=str(trace))
            with mock.patch("tools.custom_tools.fetch_url_text", return_value="正文内容"):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    list(pool.map(
                        lambda _: asyncio.run(tool.call(url="https://example.com")), range(2)
                    ))
            saved = json.loads(trace.read_text(encoding="utf-8"))
            self.assertEqual(len(saved["events"]), 2)
            self.assertEqual(saved["events"][0]["evidence"][0]["url"], "https://example.com")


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
