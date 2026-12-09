"""检索链路台账单测：0 命中留痕、跳步/漏记判定、编号与渲染。"""
import json
import tempfile
import unittest
from pathlib import Path

from utils.benchmark_chain import (
    build_retrieval_chain,
    link_dag_records,
    normalize_chain_issues,
    render_chain_records,
    split_chain_issues,
)


def _event(name, status, detail, time="2026-12-01 09:00:00"):
    return {
        "name": name, "status": status, "detail": detail,
        "time": time, "trace_id": "t1", "duration_ms": 10,
    }


def _dag(nodes=None, **extra):
    payload = {"research": {}, "coverage_missing": [], "coverage_soft_gaps": [],
               "evidence_gaps": []}
    if nodes is not None:
        payload["nodes"] = nodes
    payload.update(extra)
    return payload


class RetrievalChainTest(unittest.TestCase):
    def test_no_knowledge_is_not_a_failure_after_retirement(self):
        # 2026-12-01：knowledge schema 停用，知识库不再作为必查环节。
        chain = build_retrieval_chain(
            [_event("any_search", "success", "query=零跑B10 价格; count=3")],
            _dag(nodes=[]),
        )
        self.assertTrue(chain["passed"], chain["failures"])
        self.assertFalse(any("完全没有调用知识库" in item for item in chain["failures"]))

    def test_knowledge_empty_without_web_is_failure(self):
        chain = build_retrieval_chain(
            [_event("knowledge_search", "knowledge_empty",
                    "query=零跑B10 价格; db_status=ok; total=117; gap=knowledge_base")],
            _dag(nodes=[]),
        )
        self.assertFalse(chain["passed"])
        self.assertTrue(any("未执行联网后手" in item for item in chain["failures"]))
        self.assertEqual(chain["records"][0]["result_count"], 0)
        self.assertEqual(chain["records"][0]["status"], "empty")

    def test_empty_then_web_hit_passes_and_keeps_zero_hit_row(self):
        chain = build_retrieval_chain(
            [
                _event("knowledge_search", "knowledge_empty",
                       "query=零跑B10 价格; db_status=ok; total=117"),
                _event("any_search", "success", "query=零跑B10 指导价; count=4",
                       "2026-12-01 09:00:05"),
            ],
            _dag(nodes=[]),
        )
        self.assertTrue(chain["passed"], chain["failures"])
        self.assertEqual(len(chain["records"]), 2)
        ids = [row["id"] for row in chain["records"]]
        self.assertEqual(ids, ["RCPT-RET-0001", "RCPT-RET-0002"])
        self.assertEqual(chain["summary"]["empty"], 1)
        self.assertEqual(chain["summary"]["empty_ids"], ["RCPT-RET-0001"])
        self.assertEqual(chain["empty_records"][0]["query"], "零跑B10 价格")

    def test_empty_then_web_empty_without_gap_is_failure(self):
        chain = build_retrieval_chain(
            [
                _event("knowledge_search", "knowledge_empty",
                       "query=零跑B10 价格; db_status=ok; total=117"),
                _event("tavily_search", "success", "query=零跑B10 价格; count=0"),
            ],
            _dag(nodes=[]),
        )
        self.assertFalse(chain["passed"])
        self.assertTrue(any("未登记数据缺口" in item for item in chain["failures"]))

    def test_dag_node_completed_without_record_is_failure(self):
        dag = _dag(nodes=[{"id": "R001", "tool": "miit_model_search",
                           "domain": "miit", "args": {"keyword": "零跑B10"},
                           "status": "completed", "hits": 2, "receipt": ""}])
        chain = build_retrieval_chain([], dag)
        self.assertFalse(chain["passed"])
        self.assertTrue(any("缺回执" in item for item in chain["failures"]))

    def test_dag_node_without_any_event_still_gets_numbered_record(self):
        dag = _dag(nodes=[{"id": "R002", "tool": "web_fetch", "domain": "internet",
                           "args": {"url": "https://example.com/a"},
                           "status": "failed", "error": "timeout", "hits": None,
                           "receipt": ""}])
        chain = build_retrieval_chain(
            [_event("knowledge_search", "success", "count=2; total=117; store=pg"),
             _event("any_search", "success", "query=零跑B10 价格; count=3")],
            dag,
        )
        dag_records = [row for row in chain["records"] if row["origin"] == "dag_node"]
        self.assertEqual(len(dag_records), 1)
        self.assertTrue(dag_records[0]["id"].startswith("RCPT-RET-"))
        self.assertEqual(dag_records[0]["query"], "https://example.com/a")
        self.assertEqual(dag_records[0]["status"], "error")
        self.assertEqual(dag_records[0]["result_count"], 0)

    def test_event_without_count_is_failure(self):
        chain = build_retrieval_chain(
            [
                _event("knowledge_search", "success", "query=零跑B10; count=2; total=117"),
                _event("miit_model_search", "success", "model=零跑B10"),
            ],
            _dag(nodes=[]),
        )
        self.assertFalse(chain["passed"])
        self.assertTrue(any("未落返回条数" in item for item in chain["failures"]))

    def test_dag_node_event_is_not_double_counted(self):
        dag = _dag(nodes=[{"id": "R001", "tool": "miit_model_search", "domain": "miit",
                           "args": {"keyword": "零跑B10"}, "status": "completed",
                           "hits": 2, "receipt": ""}])
        chain = build_retrieval_chain(
            [
                _event("knowledge_search", "success", "query=零跑B10; count=1; total=117"),
                _event("miit_model_search", "success",
                       "research_node=R001; domain=miit; status=completed"),
            ],
            dag,
        )
        miit = [row for row in chain["records"] if row["tool"] == "miit_model_search"]
        self.assertEqual(len(miit), 1)
        self.assertEqual(miit[0]["origin"], "dag_node")

    def test_budget_skip_is_a_record_not_silence(self):
        chain = build_retrieval_chain(
            [
                _event("knowledge_search", "success", "query=零跑B10; count=2; total=117"),
                _event("any_search", "skipped_budget_board_web",
                       "query=零跑B10 权益; board=price; reason=budget_board_web; 5/5",
                       "2026-12-01 09:00:02"),
            ],
            _dag(nodes=[]),
        )
        skipped = [row for row in chain["records"] if row["status"] == "skipped"]
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0]["result_count"], 0)
        self.assertEqual(skipped[0]["board"], "price")
        self.assertIn(skipped[0]["id"], chain["summary"]["skipped_ids"])
        self.assertIn("跳过 1 次", render_chain_records(chain))

    def test_render_lists_every_zero_hit_individually(self):
        chain = build_retrieval_chain(
            [
                _event("knowledge_search", "knowledge_empty",
                       "query=零跑B10 价格; db_status=ok; total=117", "2026-12-01 09:00:01"),
                _event("tavily_search", "success",
                       "query=零跑B10 权益; count=0", "2026-12-01 09:00:02"),
                _event("any_search", "success",
                       "query=零跑B10 价格; count=2", "2026-12-01 09:00:03"),
            ],
            _dag(nodes=[]),
        )
        text = render_chain_records(chain)
        self.assertIn("RCPT-RET-0001", text)
        self.assertIn("RCPT-RET-0002", text)
        self.assertIn("0 命中明细", text)
        self.assertIn("零跑B10 权益", text)
        self.assertIn("| RCPT-RET-0002 |", text)

    def test_link_dag_records_backfills_state_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "benchmark-dag.json"
            state_path.write_text(json.dumps({
                "nodes": [{"id": "R001", "tool": "miit_model_search", "domain": "miit",
                           "args": {"keyword": "零跑B10"}, "status": "completed", "hits": 2}],
            }, ensure_ascii=False), encoding="utf-8")
            dag = {"research": {"path": str(state_path)}}
            chain = build_retrieval_chain([], dag)
            link_dag_records(dag, chain)
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["nodes"][0]["record_id"], chain["records"][0]["id"])


class ScopeCleaningTest(unittest.TestCase):
    """题面解析防误切：诉求短语/指标词不得成为竞品对象（2026-12-03 实测教训）。"""

    def test_real_question_garbage_objects_are_rejected(self):
        # 端到端 run skill-20261203-112012 实测暴露的 5 个垃圾对象：
        # 4 个纯诉求短语被剔除留痕；「海狮05的价格权益」还原为海狮05并去重。
        from utils.benchmark_evidence import _clean_scope
        garbage = ["海狮05的价格权益", "动力续航", "重点看快充功率",
                   "充电时间", "800V高压平台"]
        target, competitors, notes = _clean_scope("零跑B10", ["铂智3X", "海狮05"] + garbage)
        self.assertEqual(competitors, ["铂智3X", "海狮05"])
        self.assertEqual(target, "零跑B10")
        self.assertEqual(notes, ["动力续航", "重点看快充功率", "充电时间", "800V高压平台"])

    def test_descriptor_suffix_is_stripped_not_dropped(self):
        # 「海狮05的价格权益」应还原为海狮05，而不是整条丢弃。
        from utils.benchmark_evidence import clean_vehicle_candidate
        self.assertEqual(clean_vehicle_candidate("海狮05的价格权益"), "海狮05")
        self.assertEqual(clean_vehicle_candidate("铂智3X的动力续航表现"), "铂智3X")

    def test_topic_words_and_lead_words_are_removed(self):
        from utils.benchmark_evidence import clean_vehicle_candidate
        self.assertIsNone(clean_vehicle_candidate("重点看快充功率"))
        self.assertIsNone(clean_vehicle_candidate("动力续航"))
        self.assertIsNone(clean_vehicle_candidate("充电时间"))
        self.assertIsNone(clean_vehicle_candidate("800V高压平台"))
        self.assertIsNone(clean_vehicle_candidate("价格与权益"))
        self.assertIsNone(clean_vehicle_candidate(""))
        self.assertIsNone(clean_vehicle_candidate(None))

    def test_real_car_names_survive(self):
        from utils.benchmark_evidence import clean_vehicle_candidate
        for name in ["零跑B10", "铂智3X", "海狮05", "iCAR 超级V23", "海鸥", "元PLUS"]:
            self.assertEqual(clean_vehicle_candidate(name), name)

    def test_fallback_entities_with_real_question(self):
        from utils.benchmark_evidence import _fallback_entities
        question = ("对比零跑B10、铂智3X、海狮05的价格权益和动力续航，"
                    "重点看快充功率、充电时间和800V高压平台")
        target, competitors = _fallback_entities(question)
        self.assertEqual(target, "零跑B10")
        self.assertEqual(competitors, ["铂智3X", "海狮05"])

    def test_clean_scope_dedupes_and_keeps_notes_order(self):
        from utils.benchmark_evidence import _clean_scope
        target, competitors, notes = _clean_scope(
            "零跑B10的价格", ["海狮05", "海狮05", "快充功率", "铂智3X"])
        self.assertEqual(target, "零跑B10")
        self.assertEqual(competitors, ["海狮05", "铂智3X"])
        self.assertEqual(notes, ["快充功率"])


class EmptyQueryDefectTest(unittest.TestCase):
    """空查询不拦交付：进 defects，不进 failures，也不影响 passed。"""

    def test_preblocked_empty_query_is_defect_not_failure(self):
        chain = build_retrieval_chain(
            [_event(
                "mcp__benchmark__benchmark_monthly_sales", "skipped_empty_query",
                "run_id=x; query=; guard=empty_query_blocked; 查询词为空·已拦截",
            )],
            _dag(nodes=[]),
        )
        self.assertTrue(chain["passed"], chain["failures"])
        self.assertEqual(len(chain["defects"]), 1)
        self.assertIn("查询词为空·已拦截", chain["defects"][0])
        self.assertFalse(any("缺查询词" in item for item in chain["failures"]))

    def test_guarded_dag_node_counts_as_defect(self):
        dag = {"nodes": [{
            "id": "R001", "tool": "benchmark_monthly_sales", "board": "policy",
            "status": "skipped", "guard": "empty_query_blocked",
            "args": {"model": ""}, "question": "零跑B10 月销量", "hits": 0,
            "attempts": 1, "started_at": "t", "finished_at": "t",
        }]}
        events = [_event(
            "mcp__benchmark__benchmark_monthly_sales", "skipped_empty_query",
            "research_node=R001; query=; guard=empty_query_blocked; 查询词为空·已拦截",
        )]
        chain = build_retrieval_chain(events, dag)
        self.assertTrue(chain["passed"], chain["failures"])
        self.assertEqual(len(chain["defects"]), 1)
        self.assertEqual(chain["records"][0]["query"], "")
        self.assertEqual(chain["records"][0]["status"], "skipped")

    def test_legacy_empty_query_is_reclassified(self):
        chain = {
            "failures": [
                "记录 RCPT-RET-0690 缺查询词（benchmark_monthly_sales），无法反查原始查询",
                "知识库 0 命中后未执行联网后手",
            ],
            "defects": [],
            "summary": {},
        }
        blocking, defects = split_chain_issues(chain)
        self.assertEqual(len(blocking), 1)
        self.assertEqual(len(defects), 1)
        normalized = normalize_chain_issues(dict(chain))
        self.assertFalse(normalized["passed"])
        only_defect = normalize_chain_issues({
            "failures": ["记录 RCPT-RET-0690 缺查询词（benchmark_monthly_sales）"],
            "defects": [],
            "summary": {},
        })
        self.assertTrue(only_defect["passed"])
        self.assertEqual(only_defect["summary"]["defects"], 1)

    def test_rendered_chain_lists_defects_separately(self):
        chain = normalize_chain_issues({
            "records": [{
                "id": "RCPT-RET-0001", "board": "sales", "query": "",
                "tool": "benchmark_monthly_sales", "result_count": 0,
                "time": "t", "status": "skipped",
            }],
            "summary": {"queries": 1},
            "failures": ["记录 RCPT-RET-0001 缺查询词（benchmark_monthly_sales）"],
        })
        markdown = render_chain_records(chain)
        self.assertIn("检索链路缺陷（1 条，不拦交付）", markdown)


if __name__ == "__main__":
    unittest.main()
