"""深度调研 trace 落盘与重放读取单测（2026-12-13，Harness P0）。

覆盖：逐节点事件字段、汇总计数、cite→event_id 反查、坏行容错、
重放脚本 discover/stage_trace 读取 trace 而不再依赖反解析报告。
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
for candidate in (ROOT, ROOT / "scripts"):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

import replay_research_run as replay  # noqa: E402
from utils.research_trace import ResearchTrace, load_trace  # noqa: E402


def _sample_trace(run_dir: Path, report: str = "结论见 [cite:1] 与 [cite:2]") -> ResearchTrace:
    trace = ResearchTrace(run_dir, run_id="skill-trace-test", question="元UP 最近销量怎么样",
                          intent="quick_fact", depth="L1", queries=["元UP 最新月销量"])
    trace.node_start("t1", "意图分类与检索计划")
    trace.log("t1", "call", tool="plan_model", status="ok", count=1)
    trace.node_end("t1", "completed", "intent=quick_fact")
    trace.node_start("t2", "确定性取证（搜索+精读）")
    trace.log("t2", "call", tool="layer:db", status="ok", count=1,
              arguments={"calls": 1, "misses": 0})
    trace.log("t2", "source_hit", tool="db", status="ok", count=1, source_n=1,
              receipts=["RCPT-DB-001"], details={"title": "元UP 月销", "tier": "DB",
                                                 "as_of": "2026-10", "locator": "pg://t"})
    trace.log("t2", "empty", tool="kb", arguments={"query": "元UP 口碑"},
              reason="KB 0 命中（网关可达但无结果）")
    trace.log("t2", "degraded", reason="KB 0 命中，按缺口披露")
    trace.log("t2", "boundary", reason="数据截至 2026-10")
    trace.node_end("t2", "completed", "sources=1")
    trace.write_summary(report=report)
    return trace


class TraceWriterTests(unittest.TestCase):
    def test_events_and_summary_persisted(self):
        with TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            trace = _sample_trace(run_dir)
            events = load_trace(trace.path)
            self.assertGreaterEqual(len(events), 8)
            self.assertTrue(all(item.get("event_id") for item in events))
            self.assertTrue(all(item.get("at") and item.get("node") for item in events))
            source_event = next(item for item in events if item.get("kind") == "source_hit")
            self.assertEqual(source_event["receipts"], ["RCPT-DB-001"])
            summary = json.loads(trace.summary_path.read_text(encoding="utf-8"))
            self.assertEqual(summary["intent"], "quick_fact")
            self.assertEqual(summary["totals"]["source_hits"], 1)
            self.assertEqual(summary["totals"]["empty"], 1)
            self.assertTrue(any(item["node"] == "t2" for item in summary["nodes"]))
            self.assertTrue(summary["degraded"])
            self.assertTrue(summary["misses"])

    def test_citation_index_links_cite_to_event(self):
        with TemporaryDirectory() as tmp:
            trace = _sample_trace(Path(tmp))
            summary = json.loads(trace.summary_path.read_text(encoding="utf-8"))
            citation = summary["citation_index"]
            self.assertEqual(citation["cite_total"], 2)
            self.assertEqual(citation["unresolved"], [2])
            self.assertEqual(citation["resolved"]["1"]["receipt"], "RCPT-DB-001")
            self.assertTrue(citation["resolved"]["1"]["event_id"].startswith("evt-"))

    def test_load_trace_skips_bad_lines(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "trace.jsonl"
            path.write_text('{"event_id": "evt-1", "node": "t1"}\nnot-json\n\n', encoding="utf-8")
            events = load_trace(path)
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["event_id"], "evt-1")


class ReplayReadsTraceTests(unittest.TestCase):
    def test_discover_finds_evidence_package(self):
        with TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            (run_dir / "outputs").mkdir()
            (run_dir / "deck").mkdir()
            (run_dir / "outputs" / "research-report.md").write_text("# 报告", encoding="utf-8")
            (run_dir / "outputs" / "research-sources.json").write_text(
                json.dumps({"sources": [{"n": 1, "title": "x"}]}), encoding="utf-8")
            (run_dir / "trace.jsonl").write_text("", encoding="utf-8")
            (run_dir / "trace_summary.json").write_text("{}", encoding="utf-8")
            (run_dir / "deck" / "index.html").write_text("<html></html>", encoding="utf-8")
            (run_dir / "deck" / "outline.json").write_text("{}", encoding="utf-8")
            found, missing = replay.discover(run_dir)
            for kind in ("sources", "trace", "trace_summary", "outline", "deck"):
                self.assertIn(kind, found)
            joined = "；".join(missing)
            self.assertNotIn("sources 未落盘", joined)
            self.assertNotIn("trace 未落盘", joined)
            self.assertNotIn("outline 未落盘", joined)

    def test_stage_trace_reports_missing_steps_and_citations(self):
        with TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            trace = _sample_trace(run_dir)
            events = load_trace(trace.path)
            summary = json.loads(trace.summary_path.read_text(encoding="utf-8"))
            stage = replay.stage_trace(events, summary, "结论见 [cite:1] 与 [cite:99]")
            self.assertEqual(stage["status"], "reconstructed")
            self.assertEqual(stage["node_count"], 2)
            self.assertEqual(stage["cite_total"], 2)
            self.assertEqual(stage["cite_resolved"], 1)
            self.assertEqual(stage["cite_unresolved"], [99])
            self.assertFalse(stage["consistent"])
            reasons = "；".join(item["reason"] for item in stage["missing_steps"])
            self.assertIn("KB", reasons)
            self.assertIn("缺口", reasons)

    def test_sources_fall_back_to_trace(self):
        with TemporaryDirectory() as tmp:
            trace = _sample_trace(Path(tmp))
            events = load_trace(trace.path)
            sources = replay.sources_from_trace(events)
            self.assertEqual(len(sources), 1)
            self.assertEqual(sources[0]["receipt"], "RCPT-DB-001")
            self.assertEqual(sources[0]["tier"], "DB")


if __name__ == "__main__":
    unittest.main()
