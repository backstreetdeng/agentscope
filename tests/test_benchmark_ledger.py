# -*- coding: utf-8 -*-
"""跨 run 命中台账（③跨 run 学习）单测：记账、读账、建图排序、复盘 payload 注入。"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "tests"))

from test_benchmark_board_react import (  # noqa: E402
    FakeTool, PAYLOAD, SPEC, ScriptedDecider, make_plan,
)
from utils.benchmark_ledger import (  # noqa: E402
    HitLedger, denormalize_query, entries_from_tier_scan,
    normalize_query, reorder_by_ledger,
)
from utils.benchmark_research_dag import BenchmarkResearchDAG  # noqa: E402


class LedgerBasicsTest(unittest.TestCase):
    def test_normalize_denormalize_roundtrip(self):
        tpl = normalize_query("海狮05", "海狮05 电机功率 参数")
        self.assertEqual(tpl, "{entity} 电机功率 参数")
        self.assertEqual(denormalize_query(tpl, "海狮05"), "海狮05 电机功率 参数")
        # 空值安全
        self.assertEqual(normalize_query("", "  A  B "), "a b")
        self.assertEqual(denormalize_query("", "海狮05"), "")

    def test_entries_from_tier_scan(self):
        state = {"tier_scan": {"powertrain": {"海狮05": {"attempts": [
            {"tool": "knowledge_search", "query": "海狮05 续航", "status": "hit", "hits": 3},
            {"tool": "any_search", "query": "SeaLion05 EV", "status": "empty", "hits": 0},
            {"tool": "miit_get_model_detail", "query": "", "args": {"car_id": "77381", "keyword": "电机"},
             "status": "hit", "hits": 5},
            {"tool": "", "query": "", "status": "failed", "hits": None},  # 无工具说明行
            {"tool": "web_fetch", "query": "x", "status": "failed", "hits": 9},  # failed 记 0
        ]}}}}
        entries = entries_from_tier_scan(state)
        self.assertEqual(len(entries), 4)
        self.assertEqual(entries[0], {"board": "powertrain", "entity": "海狮05",
                                      "tool": "knowledge_search", "query": "海狮05 续航", "hits": 3})
        db_row = entries[2]
        self.assertIn("car_id", db_row["query"])
        self.assertEqual(db_row["hits"], 5)
        self.assertEqual(entries[3]["hits"], 0)

    def test_jsonl_backend_record_and_lookup(self):
        with TemporaryDirectory() as tmp:
            ledger = HitLedger(backend="jsonl",
                               jsonl_path=Path(tmp) / "hit-ledger.jsonl")
            self.assertEqual(ledger.backend, "jsonl")
            ledger.record([
                {"board": "powertrain", "entity": "海狮05", "tool": "any_search",
                 "query": "海狮05 电机", "hits": 0},
                {"board": "powertrain", "entity": "海狮05", "tool": "miit_get_model_detail",
                 "query": "海狮05 电机", "hits": 5},
                {"board": "powertrain", "entity": "海狮05", "tool": "miit_get_model_detail",
                 "query": "海狮05 电机", "hits": 4},
                {"board": "powertrain", "entity": "零跑B10", "tool": "any_search",
                 "query": "零跑B10 续航", "hits": 1},
            ], run_id="run-1")
            rows = ledger.lookup("powertrain", "海狮05")
            self.assertEqual(rows[0]["tool"], "miit_get_model_detail")
            self.assertEqual(rows[0]["query_norm"], "{entity} 电机")
            self.assertEqual(rows[0]["calls"], 2)
            self.assertEqual(rows[0]["hits"], 9)
            self.assertAlmostEqual(rows[0]["rate"], 4.5)
            # 0 命中也在账上（留底，用于判 source_gap）
            self.assertTrue(any(r["tool"] == "any_search" for r in rows))
            # 其他实体隔离
            other = ledger.lookup("powertrain", "零跑B10")
            self.assertEqual(len(other), 1)
            self.assertEqual(other[0]["hits"], 1)

    def test_reorder_puts_proven_query_first_and_keeps_rest(self):
        queries = ["甲", "乙", "丙"]
        seeds = [{"query_norm": normalize_query("", "丙"), "rate": 0.9},
                 {"query_norm": normalize_query("", "甲"), "rate": 0.4}]
        out = reorder_by_ledger(queries, seeds)
        self.assertEqual(out, ["丙", "甲", "乙"])
        self.assertEqual(reorder_by_ledger(queries, []), queries)
        self.assertEqual(reorder_by_ledger([], seeds), [])

    def test_missing_proven_query_is_inserted_at_front(self):
        # 台账命中过、但不在本轮词表里的查询要补插队首，否则跨 run 学习等于没生效。
        seeds = [{"query_norm": "{entity} 电机功率 台账种子", "rate": 3.0}]
        out = reorder_by_ledger(["甲", "乙"], seeds, entity="海狮05", insert=True)
        self.assertEqual(out, ["海狮05 电机功率 台账种子", "甲", "乙"])
        # 结构化库关键词组不补插，避免串板块检索。
        self.assertEqual(reorder_by_ledger(["甲", "乙"], seeds, entity="海狮05"), ["甲", "乙"])


class FakeLedger:
    """DAG 集成测试桩：固定返回一条高命中 kb 种子。"""

    def __init__(self):
        self.lookups = []

    def lookup(self, board, entity, limit=12):
        self.lookups.append((board, entity))
        return [{"tool": "knowledge_search", "query_norm": "{entity} 电机功率 台账种子",
                 "calls": 2, "hits": 6, "rate": 3.0}]


class LedgerDagIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_ledger_seed_is_scanned_first_and_reflector_sees_it(self):
        with TemporaryDirectory() as tmp:
            tools = [
                FakeTool("knowledge_search", PAYLOAD),
                FakeTool("miit_search_models", PAYLOAD),
                FakeTool("miit_get_model_detail", PAYLOAD),
                FakeTool("any_search", PAYLOAD),
            ]
            fake = FakeLedger()
            dag = BenchmarkResearchDAG(
                path=Path(tmp) / "benchmark-dag.json", run_id="ledger-test",
                target="零跑B10", questions=[], tools=tools,
                planner=lambda _prompt: {}, board_plan=True,
                react_boards={"powertrain"},
                react_plan=make_plan(),
                react_decider_factory=lambda: ScriptedDecider([
                    {"action": "finish", "reason": "拿到", "facts": []}]),
                hit_ledger=fake,
                tiered_scan=True,
            )
            dag.max_nodes = 20
            # 参数板块已按数据形态分流到 PG；台账种子改在价格板块验证。
            scan_spec = dict(SPEC)
            scan_spec.update({"key": "price", "label": "价格与权益",
                              "kb": "价格 权益 优惠"})
            await dag.run_board_tier_scan(scan_spec)
            await dag.run_react_board(SPEC)
            # 台账被查询过（每个研究对象一次）
            self.assertTrue(any(entity == "零跑B10" for _b, entity in fake.lookups))
            # 种子被插入队首：tier_scan 第一条 kb 尝试应打台账种子词
            scan = dag.state["tier_scan"]["price"]["零跑B10"]
            kb_rows = [row for row in scan["attempts"]
                       if row.get("tool") == "knowledge_search"]
            self.assertTrue(kb_rows)
            self.assertIn("台账种子", str(kb_rows[0].get("query") or ""))
            # 复盘 payload 已注入台账行
            gap_rows = [{"object": "零跑B10", "question_id": "x", "question": "q",
                         "status": "uncovered", "missing": ["电机功率"],
                         "partial_slots": [], "slot_gaps": [], "conflicts": [],
                         "evidence_nodes": []}]
            payload = dag._reflection_payload(SPEC, gap_rows, ["knowledge_search"])
            self.assertIn("ledger", payload)
            self.assertIn("零跑B10", payload["ledger"])
            self.assertEqual(payload["ledger"]["零跑B10"][0]["tool"], "knowledge_search")

    async def test_structured_param_board_tier_scan_skips_knowledge(self):
        # 数据形态分流：参数板块只查库内 PG，tier 扫描不得再发知识库请求。
        with TemporaryDirectory() as tmp:
            tools = [
                FakeTool("knowledge_search", PAYLOAD),
                FakeTool("miit_search_models", PAYLOAD),
                FakeTool("miit_get_model_detail", PAYLOAD),
            ]
            dag = BenchmarkResearchDAG(
                path=Path(tmp) / "benchmark-dag.json", run_id="route-test",
                target="零跑B10", questions=[], tools=tools,
                planner=lambda _prompt: {}, board_plan=True,
                tiered_scan=True,
            )
            await dag.run_board_tier_scan(SPEC)
            scan = dag.state["tier_scan"]["powertrain"]["零跑B10"]
            kb_rows = [row for row in scan["attempts"]
                       if row.get("tool") == "knowledge_search"]
            self.assertEqual(kb_rows, [])
            self.assertTrue(any(
                "结构化参数板块" in str(row.get("error") or row.get("note") or "")
                for row in scan["attempts"]))

    async def test_no_ledger_keeps_original_order(self):
        with TemporaryDirectory() as tmp:
            tools = [FakeTool("knowledge_search", PAYLOAD)]
            dag = BenchmarkResearchDAG(
                path=Path(tmp) / "benchmark-dag.json", run_id="no-ledger",
                target="零跑B10", questions=[], tools=tools,
                planner=lambda _prompt: {}, board_plan=True,
                react_boards={"powertrain"},
                react_plan=make_plan(),
                react_decider_factory=lambda: ScriptedDecider([
                    {"action": "finish", "reason": "拿到", "facts": []}]),
                hit_ledger=None,
            )
            dag.max_nodes = 20
            await dag.run_react_board(SPEC)
            self.assertNotIn("ledger_seeds", dag.state)


class FakePgCursor:
    def __init__(self, parent):
        self.parent = parent

    def execute(self, sql, params=None):
        self.parent.executed.append((sql.strip(), params))

    def fetchall(self):
        return [("miit_get_model_detail", "{entity} 电机", 2, 5, None, "r1")]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakePgConn:
    def __init__(self):
        self.executed = []
        self.committed = 0

    def cursor(self):
        return FakePgCursor(self)

    def commit(self):
        self.committed += 1

    def close(self):
        pass


class LedgerPostgresMockTest(unittest.TestCase):
    def _ledger_with_conn(self):
        ledger = HitLedger.__new__(HitLedger)
        HitLedger.__init__ = HitLedger.__init__  # noqa: PLW0127 - 不重新触发连接
        ledger.backend = "postgres"
        ledger.run_id = "r1"
        ledger.jsonl_path = Path("unused.jsonl")
        ledger._conn = FakePgConn()
        return ledger

    def test_record_uses_upsert_with_normalized_template(self):
        ledger = self._ledger_with_conn()
        n = ledger.record([{"board": "powertrain", "entity": "海狮05",
                            "tool": "miit_get_model_detail",
                            "query": "海狮05 电机", "hits": 5}], run_id="r2")
        self.assertEqual(n, 1)
        sql, params = ledger._conn.executed[-1]
        self.assertIn("ON CONFLICT", sql)
        self.assertIn("external_data.benchmark_hit_ledger", sql)
        self.assertEqual(params[0], "powertrain")
        self.assertEqual(params[2], "tier")
        self.assertEqual(params[4], "{entity} 电机")
        self.assertEqual(params[5], 5)
        self.assertGreaterEqual(ledger._conn.committed, 1)

    def test_lookup_maps_rows_to_rate(self):
        ledger = self._ledger_with_conn()
        rows = ledger.lookup("powertrain", "海狮05")
        self.assertEqual(rows[0]["rate"], 2.5)
        self.assertEqual(rows[0]["calls"], 2)

    def test_ensure_schema_executes_ddl(self):
        ledger = self._ledger_with_conn()
        self.assertTrue(ledger.ensure_schema())
        sql = ledger._conn.executed[0][0]
        self.assertIn("CREATE TABLE IF NOT EXISTS external_data.benchmark_hit_ledger", sql)


if __name__ == "__main__":
    unittest.main()
