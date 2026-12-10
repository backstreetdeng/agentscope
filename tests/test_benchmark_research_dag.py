"""S3 单测：benchmark_research_dag 适配清单硬门槛 + 机制链路。"""
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from utils.benchmark_research_dag import (
    BenchmarkResearchDAG, _BOARD_PLAYBOOK, benchmark_questions, count_hits, domain,
    eligible, is_empty_query_args, public_args, tool_basename, matched_metric_slots,
    validate_research_ledger, usable_reader_text, generic_db_keywords,
    RECEIPT_DIR, VERSION, BOARD_KEYS,
)
from utils.benchmark_evidence_pack import (
    fact_covers_metrics, fact_is_invalid, question_coverage, question_slots,
    slot_gap_record,
)
from utils.benchmark_evidence import evidence_digest
from utils.benchmark_board_plan import (
    build_powertrain_plan, infer_board_applicability,
)
from tools.benchmark_web_tools import (
    format_searxng_text, has_relevant_hit, ret_receipt_ids, searxng_items,
)


def _tool(name, text='{"items": []}', fail=False):
    async def call(**args):
        if fail:
            raise ConnectionError('temporary')
        return text
    return SimpleNamespace(name=name, description='read', input_schema={
        'type': 'object', 'properties': {'query': {'type': 'string'}, 'url': {'type': 'string'},
                                          'model': {'type': 'string'}, 'keyword': {'type': 'string'},
                                          'limit': {'type': 'integer'}},
        'additionalProperties': False}, call=call)


def _decision(actions=None, evidence=None, gaps=None):
    return {'actions': actions or [], 'evidence': evidence or [], 'gaps': gaps or []}


class DomainTests(unittest.TestCase):
    def test_domain_mapping_and_whitelist(self):
        # 内部结构化域：miit_* / reputation_*；联网工具落入 internet
        self.assertEqual(domain('miit_search_models'), 'miit')
        self.assertEqual(domain('miit_get_model_detail'), 'miit')
        self.assertEqual(domain('reputation_search_source_reviews'), 'reputation')
        self.assertEqual(domain('any_search'), 'internet')
        self.assertEqual(domain('web_fetch'), 'internet')
        self.assertEqual(domain('searxng_search'), 'internet')
        self.assertEqual(domain('web_reader'), 'internet')
        # MCP 全名（mcp__server__tool）先剥前缀再判定
        self.assertEqual(domain('mcp__reputation_data_mcp__reputation_search_source_reviews'), 'reputation')
        self.assertEqual(domain('mcp__policy_data_mcp__policy_search_policies'), 'policy')
        # 白名单
        for n in ('miit_search_models', 'miit_get_model_detail', 'reputation_search_source_reviews',
                  'any_search', 'tavily_search', 'agent_reach_search', 'web_fetch',
                  'playwright_scraper', 'firecrawl_scraper', 'benchmark_monthly_sales',
                  'benchmark_policy_documents', 'searxng_search', 'web_reader'):
            self.assertTrue(eligible(_tool(n)), n)
        # 2026-12-01：knowledge_search 已切到 WeKnora，重新进入 DAG 取证白名单。
        self.assertTrue(eligible(_tool('knowledge_search')))
        self.assertTrue(eligible(_tool('mcp__reputation_data_mcp__reputation_search_source_reviews')))
        # 排除写操作类
        self.assertFalse(eligible(_tool('miit_export_xls')))
        self.assertFalse(eligible(_tool('miit_get_status')))
        # 未注册的旧工具名不接纳
        self.assertFalse(eligible(_tool('legacy_search_tool')))
        self.assertFalse(eligible(_tool('legacy_reader_tool')))

    def test_no_monthly_module_import(self):
        src = Path(__file__).resolve().parents[1] / 'utils' / 'benchmark_research_dag.py'
        text = src.read_text(encoding='utf-8')
        self.assertNotRegex(text, r'^\s*(from\s+utils\.monthly_research_dag|import\s+monthly_research_dag)',
                            'benchmark 引擎不得 import 月报模块')
        self.assertEqual(VERSION, 'benchmark-research-dag-v1')

    def test_usable_reader_text(self):
        self.assertFalse(usable_reader_text('please enable javascript'))
        self.assertFalse(usable_reader_text('短'))
        self.assertFalse(usable_reader_text('打开知乎App 登录后查看 ' + 'x' * 600))
        self.assertTrue(usable_reader_text('正文内容' * 80))

    def test_questions_have_no_month_semantics(self):
        qs = benchmark_questions('比亚迪宋PLUS EV')
        self.assertTrue(qs)
        self.assertIn('entities', qs[0])
        self.assertNotIn('month', json.dumps(qs))


class DAGTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'benchmark-dag.json'

    def dag(self, tools, planner, **kwargs):
        return BenchmarkResearchDAG(path=self.path, run_id='test', target='比亚迪宋PLUS EV',
                                    questions=benchmark_questions('比亚迪宋PLUS EV'),
                                    tools=tools, planner=planner, **kwargs)

    async def test_receipt_dir_isolated_from_monthly(self):
        t = _tool('miit_search_models', json.dumps({'items': [
            {'car_id': 'C1', 'create_time': '2026-09-01', 'pz_name': '纯电续航', 'pz_value': '605km 官方数据',
             'model': '比亚迪宋PLUS EV'}]}, ensure_ascii=False))
        async def planner(p):
            return _decision(actions=[{'tool': t.name, 'args': {'query': 'x'}}])
        await self.dag([t], planner).run()
        node = json.loads(self.path.read_text(encoding='utf-8'))['nodes'][0]
        self.assertEqual(node['status'], 'completed')
        self.assertIn(RECEIPT_DIR, node['receipt'])
        self.assertNotIn('research-receipts', node['receipt'])
        self.assertEqual(RECEIPT_DIR, 'benchmark-receipts')

    async def test_prefetch_settled_cells_do_not_enter_react(self):
        dag = self.dag([], planner=lambda p: {})
        dag.cell_state.settle('Ray7', 'cockpit', question_id='q1')
        # 已尝试过一次的节点才按格子终态跳过；首次待执行节点必须进 ReAct。
        node = {'id': 'R1', 'object': 'Ray7', 'question_spec': {'id': 'q1'},
                'status': 'failed', 'attempts': 1, 'depends_on': []}
        dag.state['nodes'] = [node]
        called = []

        async def spy(item, spec, plan):
            called.append(item['id'])

        dag.execute_react_node = spy
        await dag.execute_react_nodes({'key': 'cockpit'}, {}, ['R1'])
        self.assertEqual(called, [])
        self.assertEqual(node['status'], 'failed')
        self.assertFalse(dag.state['react_traces'])

    async def test_budget_exhausted_cell_can_enter_react(self):
        dag = self.dag([], planner=lambda p: {})
        dag.cell_state.mark_insufficient(
            'N7', 'cockpit', 'over_budget', '预算耗尽', question_id='q1')
        node = {'id': 'R2', 'object': 'N7', 'question_spec': {'id': 'q1'},
                'status': 'pending', 'attempts': 0, 'depends_on': []}
        dag.state['nodes'] = [node]
        called = []

        async def spy(item, spec, plan):
            called.append(item['id'])

        dag.execute_react_node = spy
        await dag.execute_react_nodes({'key': 'cockpit'}, {}, ['R2'])
        self.assertEqual(called, ['R2'])
        self.assertFalse(dag.cell_state.terminal('N7', 'cockpit', 'q1'))

    async def test_failure_pattern_not_recorded_as_completed(self):
        t = _tool('any_search', 'any_search 未找到结果')
        async def planner(p):
            return _decision(actions=[{'tool': t.name, 'args': {'query': 'x'}}])
        r = await self.dag([t], planner, max_waves=2).run()
        nodes = json.loads(self.path.read_text(encoding='utf-8'))['nodes']
        self.assertEqual(nodes[0]['status'], 'failed')
        self.assertEqual(r['research']['domains']['internet']['succeeded'], 0)

    async def test_full_run_accepts_miit_p0_and_passes_ledger(self):
        t = _tool('miit_search_models', json.dumps({'items': [
            {'car_id': 'C1', 'create_time': '2026-09-01', 'pz_name': '纯电续航',
             'pz_value': '605km 官方数据', 'model': '比亚迪宋PLUS EV'}]}, ensure_ascii=False))
        stage = 0
        async def planner(p):
            nonlocal stage
            stage += 1
            if stage == 1:
                return _decision(actions=[{'tool': t.name, 'args': {'query': 'x'}}])
            return _decision(evidence=[{'receipt_ids': ['R001'], 'quote': '605km 官方数据',
                'url_or_record_id': 'C1', 'published_at': '2026-09-01',
                'entities': ['比亚迪宋PLUS EV'], 'summary': 'P0 续航锚定', 'verdict': 'supported'}])
        r = await self.dag([t], planner).run()
        self.assertEqual(len(r['evidence']), 1)
        self.assertEqual(r['evidence'][0]['source_name'], 'miit_search_models')
        self.assertEqual(validate_research_ledger(self.path), [])
        self.assertTrue(r['ledger'])
        self.assertEqual(r['ledger'][0]['receipt_id'], 'R001')
        self.assertFalse(r['degraded'])

    async def test_reputation_receipt_parsed_by_review_key_and_date(self):
        receipt = json.dumps({'success': True, 'total_count': 1, 'items': [{
            'model': '比亚迪宋PLUS EV', 'review_key': 'rk-0001',
            'detail_url': 'https://k.autohome.com.cn/detail/view_0001.html',
            'published_date': '2026-09-15 10:20:00',
            'review_text': '空间宽敞，续航扎实，日常通勤很省心，值得推荐给家庭用户。'}]}, ensure_ascii=False)
        t = _tool('mcp__reputation_data_mcp__reputation_search_source_reviews', receipt)
        stage = 0
        async def planner(p):
            nonlocal stage
            stage += 1
            if stage == 1:
                return _decision(actions=[{'tool': 'reputation_search_source_reviews',
                                           'args': {'model': '比亚迪宋PLUS EV'}}])
            return _decision()
        r = await self.dag([t], planner, max_waves=2).run()
        self.assertEqual(r['evidence'][0]['url_or_record_id'], 'rk-0001')
        self.assertEqual(r['evidence'][0]['published_at'], '2026-09-15')
        self.assertEqual(r['evidence'][0]['source_type'], 'reputation_plugin')
        self.assertFalse(r['ledger'][0]['zero_hits'])
        self.assertFalse(r['degraded'])

    async def test_zero_hits_visible_in_ledger(self):
        t = _tool('miit_search_models', json.dumps({'success': True, 'total': 0, 'items': []}))
        async def planner(p):
            return _decision(actions=[{'tool': t.name, 'args': {'query': 'x'}}])
        r = await self.dag([t], planner, max_waves=2).run()
        self.assertTrue(r['ledger'][0]['zero_hits'])
        self.assertEqual(r['research']['zero_hit_nodes'], 1)
        self.assertFalse(r['degraded'])

    async def test_planner_parse_failure_marks_degraded(self):
        t = _tool('miit_search_models', '{"items": []}')
        async def planner(p):
            raise ValueError('Expecting \',\' delimiter: line 1 column 4584')
        r = await self.dag([t], planner, max_waves=2).run()
        self.assertTrue(r['degraded'])
        self.assertTrue(r['research']['degraded'])
        self.assertIn('规划失败，已降级为确定性查询', r['degradation_reason'])
        self.assertTrue(r['planner_failures'])

    async def test_planner_missing_fields_marks_degraded(self):
        t = _tool('miit_search_models', '{"items": []}')
        async def planner(p):
            return {'actions': []}  # 缺 evidence / gaps 字段
        r = await self.dag([t], planner, max_waves=1).run()
        self.assertTrue(r['degraded'])
        self.assertIn('缺少字段', r['degradation_reason'])

    async def test_firecrawl_rejected_as_primary(self):
        t = _tool('firecrawl_scraper', '{"success": true}')
        async def planner(p):
            return _decision()
        d = self.dag([t], planner)
        with self.assertRaises(ValueError):
            d.add({'tool': 'firecrawl_scraper', 'args': {'url': 'https://example.com'}})

    async def test_reader_fallback_chain_marks_levels(self):
        fetch = _tool('web_fetch', 'blocked')
        render = _tool('playwright_scraper', 'blocked')
        long_text = 'URL: https://example.com\nTitle: x\nSource: firecrawl\n\n' + ('正文内容' * 80)
        fire = _tool('firecrawl_scraper', long_text)
        stage = 0
        async def planner(p):
            nonlocal stage
            stage += 1
            if stage == 1:
                return _decision(actions=[{'tool': 'web_fetch', 'args': {'url': 'https://example.com'}}])
            return _decision()
        r = await self.dag([fetch, render, fire], planner, max_waves=2).run()
        rows = r['ledger']
        self.assertEqual([row['tool'] for row in rows],
                         ['web_fetch', 'playwright_scraper', 'firecrawl_scraper'])
        self.assertEqual([row['fetch_level'] for row in rows], [1, 2, 3])
        self.assertEqual(rows[1]['fallback_of'], rows[0]['receipt_id'])
        self.assertEqual(rows[2]['fallback_of'], rows[1]['receipt_id'])
        self.assertEqual(rows[2]['status'], 'completed')
        self.assertIn('Firecrawl', rows[2]['reader_label'])

    async def test_recovery_reruns_damaged_receipt(self):
        t = _tool('miit_search_models', '{"items": []}')
        async def planner(p):
            return {}
        d = self.dag([t], planner)
        d.add({'tool': t.name, 'args': {'query': '零跑B10'}})
        await d.execute(d.state['nodes'][0])
        self.assertEqual(validate_research_ledger(self.path), [])
        Path(d.state['nodes'][0]['receipt']).write_text('tampered', encoding='utf-8')
        self.assertTrue(validate_research_ledger(self.path))
        d.state['status'] = 'completed'
        d.persist()
        recovered = self.dag([t], planner)
        self.assertEqual(recovered.state['nodes'][0]['status'], 'pending')
        self.assertEqual(recovered.state['status'], 'running')

    async def test_board_coverage_gate_blocks_completed(self):
        receipt = json.dumps({'success': True, 'total': 1, 'items': [
            {'car_id': 'C1', 'create_time': '2026-09-01', 'pz_name': '电池能量(kWh)',
             'pz_value': '60.8'}]}, ensure_ascii=False)
        t = _tool('miit_search_models', receipt)
        async def planner(p):
            return _decision(actions=[{'tool': t.name, 'args': {'query': 'x'}}])
        d = self.dag([t], planner, require_board_coverage=True, max_waves=2)
        r = await d.run()
        self.assertFalse(r['coverage_passed'])
        self.assertIn('销量', r['coverage_missing'])
        self.assertIn('口碑', r['coverage_missing'])
        # 软约束板块缺失不拦交付
        self.assertIn('底盘', r['coverage_soft_gaps'])
        # 覆盖不足不再拦交付：DAG 仍 completed，缺口进数据边界声明。
        self.assertEqual(r['research']['status'], 'completed')
        self.assertFalse(r.get('coverage_blocking', True))
        self.assertTrue(any('硬约束板块覆盖不足' in gap for gap in r['evidence_gaps']))

    async def test_board_coverage_gate_passes_with_hard_boards(self):
        miit = _tool('miit_search_models', json.dumps({'success': True, 'total': 1, 'items': [
            {'car_id': 'C1', 'create_time': '2026-09-01',
             'pz_name': '指导价/电池能量/激光雷达/中控屏幕',
             'pz_value': '全覆盖'}]}, ensure_ascii=False))
        sales = _tool('benchmark_monthly_sales', json.dumps(
            {'status': 'ok', 'matched': True, 'latest_month_sales': 5325,
             'latest_available_month': '2026-05',
             'items': [{'month': '2026-05', 'sales_volume': 5325}]}, ensure_ascii=False))
        rep = _tool('reputation_search_source_reviews', json.dumps(
            {'summary': '口碑：舒适性差评'}, ensure_ascii=False))
        async def planner(p):
            return _decision(actions=[
                {'tool': miit.name, 'args': {'query': 'x'}},
                {'tool': sales.name, 'args': {'model': 'x'}},
                {'tool': rep.name, 'args': {'query': 'x'}},
            ])
        d = self.dag([miit, sales, rep], planner, require_board_coverage=True, max_waves=2)
        r = await d.run()
        self.assertTrue(r['coverage_passed'], r['coverage_missing'])
        self.assertEqual(r['research']['status'], 'completed')

    async def test_powertrain_coverage_ignores_cross_board_questions(self):
        """动力板块旧计划会挂价格/智驾/座舱问题，不得拖累本板块覆盖判定。"""
        async def planner(p):
            return _decision()
        d = self.dag([], planner, react_boards={'powertrain'})
        d.state['react_acceptance'] = {'powertrain': [
            {'question_id': 'target-range-ray7', 'covered': True, 'question': '续航', 'slot_gaps': []},
            {'question_id': 'target-consumption-ray7', 'covered': True, 'question': '电耗', 'slot_gaps': []},
            {'question_id': 'target-charge-ray7', 'covered': True, 'question': '快充', 'slot_gaps': []},
            {'question_id': 'target-motor-ray7', 'covered': True, 'question': '电机', 'slot_gaps': []},
            {'question_id': 'target-price_versions-ray7', 'covered': False, 'question': '价格', 'slot_gaps': []},
            {'question_id': 'target-adas_threshold-ray7', 'covered': False, 'question': '智驾', 'slot_gaps': []},
            {'question_id': 'target-cockpit_spec-ray7', 'covered': False, 'question': '座舱', 'slot_gaps': []},
        ]}
        row = d.board_coverage()['动力与续航']
        self.assertTrue(row['covered'])
        ids = {item.get('question_id') for item in row.get('questions') or []}
        self.assertEqual(ids, {
            'target-range-ray7', 'target-consumption-ray7',
            'target-charge-ray7', 'target-motor-ray7',
        })

    async def test_coverage_missing_detail_lists_missing_slots(self):
        async def planner(p):
            return _decision()
        d = self.dag([], planner, react_boards={'powertrain'})
        d.state['react_acceptance'] = {'powertrain': [
            {'question_id': 'target-charge-ray7', 'covered': False,
             'question': 'Ray7 在售款 快充功率多大？',
             'slot_gaps': [{'empty': [
                 {'label': '快充功率(kW)'}, {'label': '800V 平台'},
             ]}]},
        ]}
        out = d.output()
        detail = '；'.join(out['coverage_missing_detail']['动力与续航'])
        self.assertIn('快充功率(kW)', detail)
        self.assertIn('800V 平台', detail)

    async def test_governance_reputation_passes_params(self):
        async def _call(**args):
            return '{"success": true}'

        rep = SimpleNamespace(
            name='reputation_search_source_reviews', description='read',
            input_schema={'type': 'object', 'properties': {'params': {'type': 'object'}},
                          'additionalProperties': False},
            call=_call,
        )
        async def planner(p):
            return _decision()
        d = self.dag([rep], planner)
        await d._queue_governance()
        node = next(n for n in d.state['nodes'] if n['tool'] == rep.name)
        self.assertEqual(node['args']['params']['model'], '比亚迪宋PLUS EV')

    async def test_mcp_error_text_marks_node_failed(self):
        t = _tool(
            'mcp__reputation_data_mcp__reputation_search_source_reviews',
            'Error executing tool reputation_search_source_reviews: 1 validation error for params',
        )
        async def planner(p):
            return _decision(actions=[{'tool': t.name,
                                       'args': {'params': {'model': 'x'}}}])
        await self.dag([t], planner, max_waves=2).run()
        nodes = json.loads(self.path.read_text(encoding='utf-8'))['nodes']
        self.assertEqual(nodes[0]['status'], 'failed')

    async def test_not_applicable_hard_board_never_enters_hard_missing(self):
        """N/A 的硬板块不得进 hard_missing。

        回归：补证后的二次判定曾丢掉适用性过滤，board_coverage 把 N/A 板块
        强制写成 covered=False，于是「价格与权益」这类 N/A 硬板块被误报成
        覆盖缺失，虚增失败板块。
        """
        async def planner(p):
            return _decision()
        d = self.dag(
            [], planner, require_board_coverage=True, board_plan=True,
            board_applicability={
                'price': 'not_applicable', 'size': 'required', 'powertrain': 'required',
                'adas': 'required', 'chassis': 'required', 'cockpit': 'required',
            },
        )
        r = await d.run()
        self.assertEqual(r['board_coverage']['价格与权益']['applicability'], 'not_applicable')
        self.assertFalse(r['board_coverage']['价格与权益']['covered'])
        self.assertNotIn('价格与权益', r['coverage_missing'])
        # 二次判定确实执行过（仍以 required 板块的缺口收口），但不得带上 N/A 板块。
        self.assertTrue(any('硬约束板块覆盖不足' in gap for gap in r['evidence_gaps']))
        self.assertNotIn('价格与权益', '；'.join(r['evidence_gaps']))

    def test_public_args_blocks_internal_metrics(self):
        with self.assertRaises(Exception):
            public_args({'query': '比亚迪宋PLUS EV 成交价 12万'}, {'type': 'object', 'properties': {'query': {'type': 'string'}}})


class MiitCandidateTests(unittest.TestCase):
    """款型检索候选：带空格车名必须同时给出原词与压空格词。"""

    def _dag(self, tmp: str) -> BenchmarkResearchDAG:
        return BenchmarkResearchDAG(
            path=Path(tmp) / 'dag.json', run_id='cand', target='海狮 05 EV',
            questions=[], tools=[], planner=None,
        )

    def test_spaced_name_gets_compact_and_core_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            names = self._dag(tmp)._miit_model_candidates('海狮 05 EV 2026款')
            self.assertIn('海狮 05 EV', names)
            self.assertIn('海狮05EV', names)
            # 品牌词表补入海狮后，应退到品牌后的裸车型名。
            self.assertIn('05 EV', names)

    def test_compact_name_keeps_original_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            names = self._dag(tmp)._miit_model_candidates('零跑B10')
            self.assertEqual(names[0], '零跑B10')
            self.assertIn('B10', names)

    def test_learn_car_ids_matches_compact_labels(self):
        """回归：题面「零跑 B10」必须能匹配库内「零跑B10」，与 tier_scan 同一套归一。"""
        with tempfile.TemporaryDirectory() as tmp:
            dag = BenchmarkResearchDAG(
                path=Path(tmp) / 'dag.json', run_id='car-id', target='零跑 B10',
                questions=benchmark_questions(
                    '零跑 B10', extra_entities=['铂智 3X', '海狮 05 EV']),
                tools=[], planner=None,
            )
            cases = {
                'R003': ('零跑 B10', '零跑B10', '79024'),
                'R004': ('铂智 3X', '铂智3X', '79371'),
                'R005': ('海狮 05 EV', '海狮05 EV', '79106'),
            }
            for node_id, (entity, label, car_id) in cases.items():
                receipt = Path(tmp) / f'{node_id}.txt'
                receipt.write_text(json.dumps({'items': [{
                    'car_id': car_id, 'model_name': label,
                    'type_name': f'{label} 2027款 540行政版',
                }]}, ensure_ascii=False), encoding='utf-8')
                dag.state['nodes'].append({
                    'id': node_id, 'tool': 'miit_search_models', 'status': 'completed',
                    'receipt': str(receipt), 'args': {'model': entity},
                })
            ids = dag.learn_car_ids()
            for entity, _label, car_id in cases.values():
                self.assertEqual(ids.get(entity), car_id)


class PoolLockTests(unittest.IsolatedAsyncioTestCase):
    """竞品池锁定条件：每个成员都要有款型配置回执学出的 car_id。"""

    async def test_identify_pool_locks_with_compact_receipt_names(self):
        def search(args):
            # 题面带空格，库内回执不带空格；匹配必须走同一套归一规则。
            model = str(args.get('model') or '')
            compact = re.sub(r'\s+', '', model)
            return json.dumps({'items': [{
                'car_id': 'C-' + compact, 'model_name': compact,
                'type_name': compact + ' 2027款',
            }]}, ensure_ascii=False)

        tool = SimpleNamespace(
            name='miit_search_models', description='read',
            input_schema={'type': 'object', 'properties': {
                'model': {'type': 'string'}, 'limit': {'type': 'integer'}},
                'additionalProperties': False},
            call=lambda **args: search(args),
        )
        with tempfile.TemporaryDirectory() as tmp:
            dag = BenchmarkResearchDAG(
                path=Path(tmp) / 'dag.json', run_id='pool', target='零跑 B10',
                questions=benchmark_questions(
                    '零跑 B10', extra_entities=['铂智 3X', '海狮 05 EV']),
                tools=[tool], planner=None,
            )
            await dag.identify_pool()
            self.assertEqual(dag.state['car_ids'].get('零跑 B10'), 'C-零跑B10')
            self.assertTrue(dag.state['pool']['locked'])
            self.assertTrue(all(item['verified'] for item in dag.state['pool']['members']))


class CountHitsTextTest(unittest.TestCase):
    def test_web_text_receipt_counts_numbered_results(self):
        text = (
            "1. 深蓝S05 智驾版本\nURL: https://example.com/a\n摘要: ...\n\n"
            "2. 深蓝S05 改款\nURL: https://example.com/b\n\n"
            "【可引用回执】\n"
            "- RCPT-WEB-00AB12-01 | a | https://example.com/a\n"
            "- RCPT-WEB-00AB12-02 | b | https://example.com/b\n"
        )
        self.assertEqual(count_hits(text), 2)
        self.assertEqual(count_hits('{"items": [1, 2, 3]}'), 3)


class BoardPlanTests(unittest.IsolatedAsyncioTestCase):
    """板块剧本：图冻结、拓扑依赖、池回执、预算/重复跳过记账。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'benchmark-dag.json'
        self.target = '比亚迪宋PLUS EV'
        self.competitors = ['零跑C10', '小鹏G6']

    def _tools(self):
        def tool(name, handler, props):
            async def call(**args):
                return handler(args)
            return SimpleNamespace(name=name, description='read', input_schema={
                'type': 'object', 'properties': props, 'additionalProperties': True},
                call=call)

        def search(args):
            model = str(args.get('model') or '')
            return json.dumps({'items': [{
                'car_id': 'C-' + model, 'model_name': model,
                'type_name': model + ' 2026款', 'create_time': '2026-09-01',
            }]}, ensure_ascii=False)

        def detail(args):
            return json.dumps({'items': [
                {'car_id': args.get('car_id'), 'pz_name': name, 'pz_value': '测试值',
                 'create_time': '2026-09-01'}
                for name in ('指导价', '长度(mm)', '轴距(mm)', '纯电续航', '电池能量',
                             '激光雷达', '悬架', '中控屏幕')
            ]}, ensure_ascii=False)

        def web(args):
            return json.dumps({'items': [{'title': '网页'}, {'title': '网页2'}]},
                              ensure_ascii=False)

        def kb(args):
            return json.dumps({'items': [{'text': '技术拆解'}, {'text': '实测'}]},
                              ensure_ascii=False)

        def sales(args):
            return json.dumps({
                'status': 'ok', 'matched': True,
                'items': [{'指标': '销量', 'month': '2026-10', 'sales_volume': 1000}],
            }, ensure_ascii=False)

        def rep(args):
            return json.dumps({'items': [{'text': '口碑评价', 'date': '2026-10-01'}]},
                              ensure_ascii=False)

        return [
            tool('miit_search_models', search, {'model': {'type': 'string'},
                                                'limit': {'type': 'integer'}}),
            tool('miit_get_model_detail', detail, {'car_id': {'type': 'string'},
                                                   'keyword': {'type': 'string'}}),
            tool('any_search', web, {'query': {'type': 'string'},
                                     'limit': {'type': 'integer'}}),
            tool('knowledge_search', kb, {'query': {'type': 'string'}}),
            tool('benchmark_monthly_sales', sales, {'model': {'type': 'string'}}),
            tool('reputation_search_source_reviews', rep, {'model': {'type': 'string'}}),
        ]

    def _dag(self, tools, planner):
        return BenchmarkResearchDAG(
            path=self.path, run_id='board', target=self.target,
            questions=benchmark_questions(self.target, extra_entities=self.competitors),
            tools=tools, planner=planner, board_plan=True,
        )

    async def test_graph_frozen_before_run_and_pool_has_receipts(self):
        calls = []

        async def planner(prompt):
            calls.append(prompt)
            return _decision(evidence=[], gaps=[])

        result = await self._dag(self._tools(), planner).run()
        state = json.loads(self.path.read_text(encoding='utf-8'))
        nodes = state['nodes']
        by_id = {node['id']: node for node in nodes}

        # 6 个板块都有预声明节点，顺序 config → web → kb 由依赖固定；知识库已接回 WeKnora。
        for board in ('price', 'size', 'powertrain', 'adas', 'chassis', 'cockpit'):
            board_nodes = [node for node in nodes if node.get('board') == board]
            self.assertTrue(board_nodes, board)
            config = [node for node in board_nodes if node.get('phase') == 'config']
            web = [node for node in board_nodes if node.get('phase') == 'web']
            kb = [node for node in board_nodes if node.get('phase') == 'kb']
            self.assertTrue(config and web, board)
            self.assertTrue(all(dep in by_id for node in web for dep in node['depends_on']))
            self.assertTrue(any(dep in {n['id'] for n in config}
                                for node in web for dep in node['depends_on']))
            # kb 步受总节点预算限制，不保证每个板块都排到；排到的必须依赖同板块 web。
            self.assertLessEqual(len(kb), 3, board)
            self.assertTrue(all(dep in by_id for node in kb for dep in node['depends_on']))
            self.assertTrue(all(any(dep in {n['id'] for n in web} for dep in node['depends_on'])
                                for node in kb), board)
        self.assertTrue(any(node.get('phase') == 'kb' for node in nodes))

        # 竞品池每个成员都有回执，且池已锁定。
        pool = result['pool']
        self.assertTrue(pool['locked'])
        self.assertEqual([m['name'] for m in pool['members']][0], self.target)
        self.assertTrue(all(m['receipts'] for m in pool['members']))

        # 取证阶段不再让模型选工具：planner 只用于来源核验（最多 2 次）。
        self.assertLessEqual(len(calls), 2)
        self.assertTrue(result['coverage_passed'], result['coverage_missing'])

    async def test_budget_and_duplicate_skips_are_recorded(self):
        async def planner(prompt):
            return _decision()

        dag = self._dag(self._tools(), planner)  # 不 run，只验证建图记账
        for car_id in ('C1', 'C2', 'C3', 'C4'):
            dag.add({'tool': 'miit_get_model_detail',
                     'args': {'car_id': car_id, 'keyword': '指导价'},
                     'board': 'price', 'phase': 'config'})
        reasons = [item['reason'] for item in dag.state['skips']]
        self.assertIn('budget_board_config', reasons)

        dag.add({'tool': 'miit_get_model_detail',
                 'args': {'car_id': 'D1', 'keyword': '悬架'},
                 'board': 'chassis', 'phase': 'config'})
        dag.add({'tool': 'miit_get_model_detail',
                 'args': {'car_id': 'D1', 'keyword': '悬架'},
                 'board': 'chassis', 'phase': 'config'})
        self.assertIn('duplicate_skip', [item['reason'] for item in dag.state['skips']])


class BoardApplicabilityTests(unittest.TestCase):
    """板块裁剪判定：关键词规则可复核，缺省/无命中回退不影响全量行为。"""

    def test_powertrain_only_question_trims_other_boards(self):
        question = ('零跑B10 2027款（2026年上市）与比亚迪元PLUS、银河E5 的'
                    '动力、续航及能耗竞品对标')
        info = infer_board_applicability(question)
        app = info['board_applicability']
        self.assertEqual(app['powertrain'], 'required')
        for key in ('price', 'size', 'adas', 'chassis', 'cockpit'):
            self.assertEqual(app[key], 'not_applicable', key)
        self.assertEqual(info['applicability_warning'], '')

    def test_full_question_marks_all_required(self):
        question = ('零跑B10 2027款（2026年上市）与比亚迪元PLUS、银河E5 价格与版本阶梯、'
                    '尺寸与空间、动力续航及能耗、智驾硬件、底盘与制动、智能座舱 全面竞品对标')
        app = infer_board_applicability(question)['board_applicability']
        self.assertTrue(all(value == 'required' for value in app.values()), app)

    def test_no_board_keyword_falls_back_to_all_required(self):
        info = infer_board_applicability('零跑B10 与 比亚迪元PLUS 竞品对标')
        self.assertTrue(all(value == 'required'
                            for value in info['board_applicability'].values()))
        self.assertIn('回退', info['applicability_warning'])

    def test_optional_marker_downgrades_board(self):
        info = infer_board_applicability('动力续航对标，顺带看看座舱')
        app = info['board_applicability']
        self.assertEqual(app['powertrain'], 'required')
        self.assertEqual(app['cockpit'], 'optional')

    def test_price_intent_cascades_size_and_config(self):
        question = ('新能源市场20万级别的增程汽车 零跑 D19 增程 400 尊享版 的竞品分析，'
                    '请找到三款跟它最相近的竞品分析')
        info = infer_board_applicability(question)
        app = info['board_applicability']
        self.assertEqual(app['price'], 'required')
        self.assertEqual(app['powertrain'], 'required')
        # 价格命中时同价位对比必然带出尺寸与配置，不能只跑动力板块。
        for key in ('size', 'adas', 'cockpit'):
            self.assertEqual(app[key], 'required', key)
            self.assertIn('价格命中带出', info['board_applicability_basis'][key]['reason'])
        self.assertIn('20万级别', info['board_applicability_basis']['price']['matched'])

    def test_plan_embeds_applicability_and_basis(self):
        plan = build_powertrain_plan('零跑B10 动力续航对标', '零跑B10', [])
        self.assertIn('board_applicability', plan)
        self.assertEqual(plan['board_applicability']['powertrain'], 'required')
        self.assertEqual(plan['board_applicability']['price'], 'not_applicable')
        self.assertIn('matched', plan['board_applicability_basis']['powertrain'])


class PoolResolutionGateTests(unittest.IsolatedAsyncioTestCase):
    """反例回归：库内分段匹配未锁定时不得继续空转板块取证。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'benchmark-dag.json'

    async def test_unlocked_pool_resolution_skips_board_nodes(self):
        async def planner(prompt):
            return _decision()

        resolution = {
            'target': {'input': '深蓝 S7', 'locked': False, 'reason': '车系未在库内命中'},
            'status': 'target_unresolved',
            'message': '目标车未在库内锁定：车系未在库内命中',
            'selected': [],
        }
        dag = BenchmarkResearchDAG(
            path=self.path, run_id='pool-blocked', target='深蓝 S7',
            questions=benchmark_questions('深蓝 S7'),
            tools=BoardPlanTests._tools(self), planner=planner, board_plan=True,
            require_board_coverage=True,
            board_applicability={key: 'required' for key in BOARD_KEYS},
            pool_resolution=resolution,
        )
        result = await dag.run()
        nodes = json.loads(self.path.read_text(encoding='utf-8'))['nodes']
        self.assertFalse([n for n in nodes if n.get('board') not in ('identify', '')])
        self.assertFalse(result['pool']['locked'])
        self.assertTrue(any('未锁定' in gap for gap in result['evidence_gaps']))


class SalesCoverageReceiptTests(unittest.TestCase):
    """D03：销量板块 covered 必须基于 status=ok/matched=true 的回执。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _dag(self, payload):
        receipt = Path(self.tmp.name) / 'R022.json'
        receipt.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        dag = BenchmarkResearchDAG(
            path=Path(self.tmp.name) / 'benchmark-dag.json', run_id='sales-cover',
            target='零跑D19', questions=[], tools={}, planner=None,
        )
        dag.state['nodes'] = [{
            'id': 'R022', 'status': 'completed', 'domain': 'sales',
            'receipt': str(receipt), 'tool': 'benchmark_monthly_sales',
            'args': {'model': '零跑D19'}, 'question': 'D19 月销量',
        }]
        return dag

    def test_no_data_receipt_does_not_cover_sales(self):
        dag = self._dag({'status': 'no_data', 'matched': False, 'items': [],
                         'storage_table': 'public.new_car_monthly_sales_detail'})
        self.assertFalse(dag.board_coverage()['销量']['covered'])

    def test_ok_matched_receipt_covers_sales(self):
        dag = self._dag({'status': 'ok', 'matched': True,
                         'items': [{'month': '2026-05', 'sales_volume': 5325}],
                         'storage_table': 'public.new_car_monthly_sales_detail'})
        self.assertTrue(dag.board_coverage()['销量']['covered'])


class BoardBudgetTests(unittest.TestCase):
    """预算按板块实际节点数动态分配，总预算受 dag_seconds 约束。"""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _dag(self, questions=10, max_seconds=900):
        plan = {'research_questions': [{'id': f'q{i}', 'question': f'q{i}'}
                                       for i in range(questions)]}
        return BenchmarkResearchDAG(
            path=Path(self.tmp.name) / 'benchmark-dag.json', run_id='budget',
            target='零跑D19', questions=[], tools={}, planner=None,
            max_seconds=max_seconds, react_plans={'powertrain': plan},
        )

    def test_budget_scales_with_actual_nodes(self):
        dag = self._dag(questions=10)
        budget = dag.board_budget({'key': 'powertrain', 'label': '动力与续航'})
        # clamp(60 + (10+2)×25, 300, 600) = 360
        self.assertEqual(budget['node_count'], 12)
        self.assertEqual(budget['allocated_seconds'], 360)

        dag20 = self._dag(questions=20)
        budget20 = dag20.board_budget({'key': 'powertrain', 'label': '动力与续航'})
        # clamp(60 + (20+2)×25, 300, 600) = 600（触顶）
        self.assertEqual(budget20['allocated_seconds'], 600)
        self.assertIn('22×25', budget20['formula'])

    def test_budget_min_and_max_clamped(self):
        small = self._dag(questions=1).board_budget({'key': 'powertrain', 'label': '动力'})
        self.assertEqual(small['allocated_seconds'], 300)
        large = self._dag(questions=40).board_budget({'key': 'powertrain', 'label': '动力'})
        self.assertEqual(large['allocated_seconds'], 600)

    def test_budget_never_exceeds_global_dag_seconds(self):
        dag = self._dag(questions=40, max_seconds=120)
        budget = dag.board_budget({'key': 'powertrain', 'label': '动力'})
        self.assertLessEqual(budget['effective_seconds'], 120)
        self.assertLessEqual(budget['effective_seconds'], budget['allocated_seconds'])

    def test_timeout_note_has_run_over_total_nodes(self):
        dag = self._dag(questions=10)
        dag.state['nodes'] = [
            {'id': 'R1', 'board': 'powertrain', 'status': 'completed', 'domain': 'miit', 'attempts': 1, 'tool': 'miit_search_models'},
            {'id': 'R2', 'board': 'powertrain', 'status': 'completed', 'domain': 'miit', 'attempts': 1, 'tool': 'miit_search_models'},
            {'id': 'R3', 'board': 'powertrain', 'status': 'failed', 'domain': 'web', 'attempts': 1, 'tool': 'any_search'},
            {'id': 'R4', 'board': 'powertrain', 'status': 'pending', 'domain': 'web', 'attempts': 0, 'tool': 'any_search'},
        ]
        spec = {'key': 'powertrain', 'label': '动力与续航'}
        dag.note_board_timeout(spec)
        row = next(item for item in dag.state['board_log'] if item['board'] == 'powertrain')
        self.assertTrue(row['budget_exhausted'])
        self.assertEqual(row['nodes_run'], 3)
        self.assertEqual(row['nodes_total'], 10)
        self.assertEqual(row['budget_note'], '取证未完成·预算耗尽（已跑 3/10 节点）')
        self.assertTrue(any('取证未完成·预算耗尽（已跑 3/10 节点）' in gap
                            for gap in dag.output()['evidence_gaps']))
        self.assertTrue(dag.output()['budget_gaps'])

    def test_report_context_states_budget_exhausted(self):
        from utils.benchmark_evidence import evidence_context
        text = evidence_context({
            'target': '零跑D19', 'competitors': ['风云T11'], 'evidence': [],
            'evidence_gaps': [], 'ledger': [], 'coverage_missing': [],
            'coverage_partial': [], 'coverage_soft_gaps': [],
            'budget_gaps': [{
                'board': 'powertrain', 'label': '动力与续航',
                'nodes_run': 7, 'nodes_total': 19,
                'text': '取证未完成·预算耗尽（已跑 7/19 节点）',
                'budget': {'allocated_seconds': 535, 'formula': 'clamp(60+19×25, 300, 600)=535'},
            }],
        })
        self.assertIn('取证未完成·预算耗尽（已跑 7/19 节点）', text)
        self.assertIn('不得写成库内无数据', text)


class BoardTrimDagTests(unittest.IsolatedAsyncioTestCase):
    """裁剪落到 DAG：N/A 板块不排节点、台账标 not_applicable、覆盖不把它算缺失。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'benchmark-dag.json'
        self.target = '零跑B10'
        self.competitors = ['比亚迪元PLUS', '银河E5']

    def _tools(self):
        # 复用 BoardPlanTests 的合成工具，保证节点构建链路一致。
        return BoardPlanTests._tools(self)

    async def test_not_applicable_boards_are_skipped_and_logged(self):
        async def planner(prompt):
            return _decision()

        applicability = infer_board_applicability(
            f'{self.target} 与 比亚迪元PLUS、银河E5 的动力、续航及能耗竞品对标'
        )['board_applicability']
        dag = BenchmarkResearchDAG(
            path=self.path, run_id='trim', target=self.target,
            questions=benchmark_questions(self.target, extra_entities=self.competitors),
            tools=self._tools(), planner=planner, board_plan=True,
            board_applicability=applicability,
            board_applicability_basis=infer_board_applicability(
                f'{self.target} 动力续航对标')['board_applicability_basis'],
            require_board_coverage=True,
        )
        result = await dag.run()
        nodes = json.loads(self.path.read_text(encoding='utf-8'))['nodes']

        # 1) 被裁板块一个节点都不排；动力板块仍有节点。
        for board in ('price', 'size', 'adas', 'chassis', 'cockpit'):
            self.assertFalse([n for n in nodes if n.get('board') == board], board)
        self.assertTrue([n for n in nodes if n.get('board') == 'powertrain'])

        # 2) 台账明确标 not_applicable，且不伪装 covered。
        log = {row['board']: row for row in result['board_log']}
        for board in ('price', 'size', 'adas', 'chassis', 'cockpit'):
            self.assertEqual(log[board]['mode'], 'not_applicable', board)
            self.assertFalse(log[board]['covered'], board)
            self.assertEqual(log[board]['nodes'], 0, board)
        self.assertIn(log['powertrain']['mode'], ('batch', 'react'))

        # 3) 覆盖台账把 N/A 记成 not_applicable 且排除出缺失项。
        coverage = result['board_coverage']
        self.assertEqual(coverage['价格与权益']['applicability'], 'not_applicable')
        self.assertFalse(coverage['价格与权益']['covered'])
        self.assertNotIn('价格与权益', result['coverage_missing'])
        self.assertNotIn('配置差异', result['coverage_missing'])
        self.assertIn('价格与权益', result['coverage_not_applicable'])
        self.assertTrue(result['coverage_passed'], result['coverage_missing'])


class MandatoryKbGateTests(unittest.IsolatedAsyncioTestCase):
    """知识库必查是 DAG 标准环节：适用板块入口必须有且仅有一次，不交给 ReAct。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'benchmark-dag.json'
        self.target = '零跑B10'
        self.competitors = ['比亚迪元PLUS', '银河E5']

    def _tools(self):
        tools = [tool for tool in BoardPlanTests._tools(self)
                 if tool_basename(tool.name) != 'knowledge_search']
        tools.append(_tool('knowledge_search', json.dumps({
            'status': 'hit', 'coverage': 'covered', 'count': 7,
            'strong_count': 7, 'weak_count': 0,
        }, ensure_ascii=False)))
        return tools

    def _applicability(self, **overrides):
        values = {key: 'required' for key in (
            'price', 'size', 'powertrain', 'adas', 'chassis', 'cockpit')}
        values.update(overrides)
        return values

    async def _graph(self, *, boards=None, applicability=None):
        async def planner(_prompt):
            return _decision()
        dag = BenchmarkResearchDAG(
            path=self.path, run_id='kb-gate', target=self.target,
            questions=benchmark_questions(self.target, extra_entities=self.competitors),
            tools=self._tools(), planner=planner, board_plan=True, max_nodes=96,
            react_boards=boards or set(), board_applicability=applicability,
        )
        await dag.identify_pool()
        dag.build_board_graph()
        return dag

    async def test_structured_param_board_skips_kb_gate(self):
        # 2026-12-06 数据形态分流：参数/配置板块只查库内 PG，入口不再强制知识库。
        dag = await self._graph(boards={'powertrain'})
        nodes = dag.state['nodes']
        gates = [node for node in nodes
                 if node.get('board') == 'powertrain' and node.get('phase') == 'kb_gate']
        self.assertEqual(len(gates), 0)
        self.assertTrue(any(
            skip.get('board') == 'powertrain' and skip.get('layer') == 'knowledge'
            for skip in dag.state.get('route_skips') or []))
        spec = next(item for item in _BOARD_PLAYBOOK if item['key'] == 'powertrain')
        node = dag.add_react_node(spec, {
            'id': 'PQ1', 'question': '快充功率与 30-80% 充电时间',
            'metrics': ['快充'], 'object': self.target,
        })
        self.assertIsNotNone(node)
        self.assertFalse([n for n in nodes if n.get('board') == 'powertrain'
                          and n.get('phase') in ('config', 'web')])

    async def test_non_param_board_still_gets_one_kb_gate(self):
        # 价格/权益属非结构化资料（报告、政策、权益页），保留板块入口知识库必查。
        dag = await self._graph(applicability=self._applicability(price='optional'))
        nodes = dag.state['nodes']
        gates = [node for node in nodes
                 if node.get('board') == 'price' and node.get('phase') == 'kb_gate']
        self.assertEqual(len(gates), 1)
        self.assertTrue([node for node in nodes
                         if node.get('board') == 'price' and node.get('phase') == 'config'])
        self.assertFalse([node for node in nodes if node.get('board') == 'price'
                          and node.get('phase') in ('web', 'kb')])

    async def test_not_applicable_board_has_no_kb_gate(self):
        dag = await self._graph(applicability=self._applicability(chassis='not_applicable'))
        nodes = dag.state['nodes']
        self.assertFalse([node for node in nodes if node.get('board') == 'chassis'])
        # 跳过只能发生在 board_applicability=not_applicable，不能新增“预计查不到”分支。
        self.assertEqual(dag.board_applicability['chassis'], 'not_applicable')
        self.assertFalse([gap for gap in dag.state['gaps'] if '底盘与制动' in gap])


class KnowledgeLedgerTests(unittest.IsolatedAsyncioTestCase):
    """知识库台账：strong / weak_only / empty / error 四类可区分，处理结果固定。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'benchmark-dag.json'

    def _dag(self, with_web=True):
        async def planner(_prompt):
            return _decision()
        tools = [_tool('knowledge_search', '{"items": []}')]
        if with_web:
            tools.append(_tool('any_search', '{"items": []}'))
        return BenchmarkResearchDAG(
            path=self.path, run_id='kb-ledger', target='零跑B10',
            questions=benchmark_questions('零跑B10'), tools=tools,
            planner=planner, board_plan=True,
        )

    def _result(self, dag, payload, *, status='completed', text=None):
        node = {'tool': 'knowledge_search', 'args': {'query': '零跑B10 快充'},
                'status': status, 'elapsed_ms': 123, 'receipt': ''}
        raw = json.dumps(payload, ensure_ascii=False) if text is None else text
        return dag._knowledge_result(node, raw)

    def test_four_verdicts_are_distinguishable(self):
        dag = self._dag()
        strong = self._result(dag, {'status': 'hit', 'coverage': 'covered',
                                    'count': 7, 'strong_count': 7, 'weak_count': 0,
                                    'receipt_ids': ['RCPT-KB-0004']})
        weak = self._result(dag, {'status': 'empty', 'coverage': 'weak_only',
                                  'count': 6, 'strong_count': 0, 'weak_count': 6})
        empty = self._result(dag, {'status': 'empty', 'coverage': 'none',
                                   'count': 0, 'strong_count': 0, 'weak_count': 0})
        error = self._result(dag, {'status': 'error', 'coverage': 'none',
                                   'count': 0, 'strong_count': 0, 'weak_count': 0})
        self.assertEqual((strong['verdict'], strong['handling']), ('strong', '进有效证据候选'))
        self.assertEqual(strong['receipt_ids'], ['RCPT-KB-0004'])
        self.assertEqual((weak['verdict'], weak['handling']), ('weak_only', '进四级评定候选（按内容评定）'))
        self.assertEqual((empty['verdict'], empty['handling']), ('empty', '转联网'))
        # error/timeout 不能因 count=0 被合并成 empty。
        self.assertEqual((error['verdict'], error['handling']), ('error', '转联网'))
        timeout = self._result(dag, {'status': 'timeout', 'coverage': 'none', 'count': 0})
        self.assertEqual(timeout['verdict'], 'error')
        failed = self._result(dag, {}, status='failed', text='connection reset')
        self.assertEqual(failed['verdict'], 'error')
        for row in (strong, weak, empty, error):
            for key in ('query', 'conditions', 'count', 'strong_count',
                        'weak_count', 'verdict', 'elapsed_ms', 'handling', 'receipt',
                        'receipt_ids'):
                self.assertIn(key, row)

    def test_knowledge_result_carries_truncated_item_preview(self):
        dag = self._dag()
        payload = {
            'status': 'hit', 'coverage': 'covered', 'count': 1,
            'strong_count': 1, 'weak_count': 0, 'receipt_ids': ['RCPT-KB-0001'],
            'items': [{
                'title': '标' * 200,
                'knowledge_base_name': '市场与用户专题库',
                'relevance': 'strong',
                'snippet': '摘' * 300,
            }],
        }
        row = self._result(dag, payload)
        self.assertEqual(len(row['items']), 1)
        self.assertEqual(row['items'][0]['knowledge_base_name'], '市场与用户专题库')
        self.assertEqual(row['items'][0]['relevance'], 'strong')
        self.assertEqual(len(row['items'][0]['title']), 120)
        self.assertEqual(len(row['items'][0]['snippet']), 120)

    def test_emit_node_payload_carries_kb_result(self):
        dag = self._dag()
        events = []
        dag.event_sink = events.append
        node = {
            'id': 'R001', 'tool': 'knowledge_search', 'domain': 'knowledge',
            'question': '识别目标车定位与竞品候选（知识库）', 'args': {'query': '零跑B10'},
            'status': 'completed', 'hits': 2, 'board': 'identify', 'phase': 'identify_kb',
            'kb_result': {'count': 2, 'items': [{'title': 't1'}, {'title': 't2'}]},
        }
        dag.emit_node(node)
        self.assertEqual(len(events), 1)
        self.assertEqual([item['title'] for item in events[0]['kb_result']['items']], ['t1', 't2'])

    def test_ledger_carries_kb_result_for_history(self):
        dag = self._dag()
        dag.state['nodes'] = [{
            'id': 'R001', 'tool': 'knowledge_search', 'domain': 'knowledge',
            'question': '识别目标车定位与竞品候选（知识库）', 'args': {'query': '零跑B10'},
            'status': 'completed', 'hits': 2, 'board': 'identify', 'phase': 'identify_kb',
            'kb_result': {'count': 2, 'items': [{'title': 't1'}]},
        }]
        row = dag.ledger()[0]
        self.assertEqual(row['kb_result']['items'][0]['title'], 't1')

    def test_error_without_web_falls_back_to_gap(self):
        dag = self._dag(with_web=False)
        error = self._result(dag, {'status': 'error', 'coverage': 'none', 'count': 0})
        empty = self._result(dag, {'status': 'empty', 'coverage': 'none', 'count': 0})
        self.assertEqual(error['handling'], '记缺口')
        self.assertEqual(empty['handling'], '记缺口')

    async def test_seed_observation_maps_verdict_and_carries_receipt(self):
        dag = self._dag()
        receipt = Path(self.tmp.name) / 'gate.txt'
        receipt.write_text(json.dumps({'status': 'empty', 'coverage': 'weak_only',
                                       'count': 6}, ensure_ascii=False), encoding='utf-8')
        dag.state['nodes'] = [{
            'id': 'R001', 'tool': 'knowledge_search', 'args': {'query': '零跑B10 快充'},
            'status': 'completed', 'elapsed_ms': 2696, 'receipt': str(receipt),
            'kb_result': {'verdict': 'weak_only', 'count': 6},
        }]
        seeds = dag._kb_seed_observations({'id': 'R002', 'depends_on': ['R001']})
        self.assertEqual(len(seeds), 1)
        self.assertEqual(seeds[0]['status'], 'hits_weak')
        self.assertEqual(seeds[0]['count'], 6)
        self.assertIn('weak_only', seeds[0]['text'])
        self.assertEqual(seeds[0]['receipt'], str(receipt))
        mapping = {'strong': 'hit', 'weak_only': 'hits_weak', 'empty': 'empty', 'error': 'error'}
        for verdict, status in mapping.items():
            dag.state['nodes'][0]['kb_result'] = {'verdict': verdict, 'count': 1}
            seed = dag._kb_seed_observations({'id': 'R002', 'depends_on': ['R001']})[0]
            self.assertEqual(seed['status'], status, verdict)


class WebSwitchTests(unittest.IsolatedAsyncioTestCase):
    """本地空 → 联网强制切换、同源轮转、空参数拦截。"""

    def _schemas(self):
        def schema(required=None, **props):
            return {'description': '', 'input_schema': {
                'type': 'object', 'properties': props, 'required': required or []}}
        return {
            'miit_search_models': schema(model={'type': 'string'}, limit={'type': 'integer'}),
            'miit_get_model_detail': schema(car_id={'type': 'string'}, keyword={'type': 'string'}),
            'knowledge_search': schema(query={'type': 'string'}, limit={'type': 'integer'}),
            'any_search': schema(query={'type': 'string'}, content_types={'type': 'string'}),
            'tavily_search': schema(query={'type': 'string'}),
            'agent_reach_search': schema(query={'type': 'string'}),
            'web_fetch': schema(url={'type': 'string'}),
        }

    def _runtime(self, responses, decisions, *, max_calls=5):
        from utils.benchmark_board_react import BoardReActRuntime

        calls = []

        async def call_tool(tool, args):
            calls.append((tool, dict(args)))
            return responses.get(tool, {'status': 'empty', 'count': 0, 'text': '',
                                        'receipt': f'{tool}.txt'})

        async def decide(payload):
            if not decisions:
                return {'action': 'finish', 'reason': 'done'}
            return decisions.pop(0)

        runtime = BoardReActRuntime(
            board='powertrain', research_object='零跑B10',
            questions=[{'question': '零跑B10 2027款 快充功率', 'metrics': ['快充']}],
            call_tool=call_tool, decide=decide,
            allowed_tools=list(self._schemas()),
            tool_schemas=self._schemas(),
            max_calls=max_calls, max_seconds=30, max_empty_streak=2,
            year='2027', powertrain='纯电', trims=[],
        )
        return runtime, calls

    async def test_local_empty_forces_web_before_finish(self):
        runtime, calls = self._runtime(
            {'any_search': {'status': 'completed', 'count': 8, 'text': '1. 官方参数', 'receipt': 'w.txt'}},
            [
                {'action': 'call_tool', 'tool': 'miit_search_models', 'args': {'model': '零跑B10'}},
                {'action': 'call_tool', 'tool': 'knowledge_search', 'args': {'query': '零跑B10 快充'}},
                {'action': 'finish', 'reason': '本地没有'},
            ],
        )
        result = await runtime.run()
        tools = [tool for tool, _ in calls]
        self.assertIn('any_search', tools)
        self.assertTrue(runtime.switches)
        self.assertEqual(runtime.switches[0]['to_tool'], 'any_search')
        self.assertIn('联网', runtime.switches[0]['reason'])

    async def test_any_search_error_rotates_to_tavily_then_agent_reach(self):
        runtime, calls = self._runtime(
            {
                'any_search': {'status': 'error', 'count': 0, 'text': '', 'receipt': 'a.txt'},
                'tavily_search': {'status': 'error', 'count': 0, 'text': '', 'receipt': 't.txt'},
                'agent_reach_search': {'status': 'completed', 'count': 3, 'text': '1. 结果',
                                       'receipt': 'r.txt'},
            },
            [
                {'action': 'call_tool', 'tool': 'miit_search_models', 'args': {'model': '零跑B10'}},
                {'action': 'call_tool', 'tool': 'any_search', 'args': {'query': '零跑B10 快充'}},
            ],
            max_calls=6,
        )
        await runtime.run()
        tools = [tool for tool, _ in calls]
        self.assertIn('tavily_search', tools)
        self.assertIn('agent_reach_search', tools)
        rotated = [item['to_tool'] for item in runtime.switches]
        self.assertEqual(rotated[:2], ['any_search', 'tavily_search'])

    async def test_invalid_args_blocked_without_budget_or_failure(self):
        runtime, calls = self._runtime(
            {'miit_search_models': {'status': 'completed', 'count': 2, 'text': 'ok', 'receipt': 'm.txt'}},
            [
                {'action': 'call_tool', 'tool': 'knowledge_search', 'args': {}},
                {'action': 'call_tool', 'tool': 'miit_search_models', 'args': {'model': '零跑B10'}},
            ],
        )
        result = await runtime.run()
        self.assertEqual([tool for tool, _ in calls], ['miit_search_models'])
        self.assertEqual(len(result['invalid_args']), 1)
        self.assertEqual(result['calls'], 1)

    async def test_web_tried_and_empty_records_tried_sources(self):
        runtime, _calls = self._runtime(
            {},
            [
                {'action': 'call_tool', 'tool': 'miit_search_models', 'args': {'model': '零跑B10'}},
                {'action': 'finish', 'reason': '无结果'},
            ],
        )
        result = await runtime.run()
        pending = ' '.join(str(row.get('reason') or '') for row in result['pack']['pending'])
        self.assertIn('联网仍无结果', pending)
        self.assertIn('any_search', pending)

    async def test_tool_schemas_expose_types(self):
        runtime, _calls = self._runtime({}, [{'action': 'finish', 'reason': 'x'}])
        captured = {}

        async def decide(payload):
            captured.update(payload)
            return {'action': 'finish', 'reason': 'x'}

        runtime.decide = decide
        await runtime.run()
        prop = captured['tool_schemas']['any_search']['properties']['content_types']
        self.assertEqual(prop['type'], 'string')
        self.assertTrue(captured['must_switch_source'] is False)


class CoerceArgsTests(unittest.TestCase):
    def test_content_types_list_coerced_to_string(self):
        from utils.benchmark_research_dag import coerce_args
        args = coerce_args({'content_types': ['web', 'news'], 'limit': '5'},
                           {'content_types': {'type': 'string'}, 'limit': {'type': 'integer'}})
        self.assertEqual(args['content_types'], 'web,news')
        self.assertEqual(args['limit'], 5)

    def test_node_tool_catalog_has_web_legs(self):
        from utils.benchmark_board_plan import _TOOL_CATALOG, build_powertrain_plan
        for name in ('tavily_search', 'agent_reach_search', 'web_fetch',
                     'playwright_scraper', 'firecrawl_scraper'):
            self.assertIn(name, _TOOL_CATALOG)
        plan = build_powertrain_plan('零跑B10 2027款 与 元PLUS 动力续航对标', '零跑B10', ['比亚迪元PLUS'])
        self.assertGreaterEqual(plan['execution_limits']['max_calls_per_node'], 3)


class WebEvidenceTests(unittest.IsolatedAsyncioTestCase):
    SUMMARY = (
        "1. 零跑B10 2027款快充解析\n"
        "URL: https://example.com/b10\n"
        "摘要: 零跑B10 2027款峰值充电功率210kW，30%-80%最快16分钟。\n"
    )

    async def test_search_summary_extracted_as_web_evidence(self):
        from utils.benchmark_board_react import BoardReActRuntime

        async def call_tool(_tool, _args):
            return {'status': 'completed', 'count': 1, 'text': self.SUMMARY,
                    'receipt': 'w1.txt'}

        decisions = [
            {'action': 'call_tool', 'tool': 'any_search', 'args': {'query': '零跑B10 快充'}},
            {'action': 'finish', 'reason': 'ok'},
        ]

        async def decide(_payload):
            return decisions.pop(0) if decisions else {'action': 'finish', 'reason': 'x'}

        runtime = BoardReActRuntime(
            board='powertrain', research_object='零跑B10',
            questions=[{'question': '零跑B10 2027款 快充功率', 'metrics': ['快充']}],
            call_tool=call_tool, decide=decide, allowed_tools=['any_search'],
            tool_schemas={'any_search': {'input_schema': {
                'type': 'object', 'properties': {'query': {'type': 'string'}}}}},
            max_calls=3, max_seconds=30, max_empty_streak=2,
            year='2027', powertrain='纯电', trims=[],
        )
        result = await runtime.run()
        web = [item for item in result['pack']['facts'] if item.get('source_kind') == 'web']
        self.assertTrue(web, '联网摘要应被抽成事实')
        values = {item['value'] for item in web}
        self.assertIn('210kW', values)
        self.assertTrue(all(item.get('url') for item in web))
        self.assertTrue(result['web_facts'])

    def test_add_fact_web_without_date_kept_as_aux(self):
        from utils.benchmark_evidence_pack import EvidencePack
        pack = EvidencePack(board='powertrain', research_object='零跑B10', questions=[])
        ok, why = pack.add_fact({
            'claim': '零跑B10 2027款 快充功率 210kW',
            'quote': '零跑B10 2027款峰值充电功率210kW',
            'source': 'https://example.com/b10', 'url': 'https://example.com/b10',
            'source_type': 'search_summary', 'source_kind': 'web',
            'metric': '快充', 'value': '210kW',
        }, year='', powertrain='', trims=[], scope_text='零跑B10 2027款 峰值充电功率210kW')
        self.assertTrue(ok, why)
        self.assertEqual(pack.facts[0]['relevance'], '辅助证据')
        self.assertEqual(pack.facts[0]['source_kind'], 'web')
        self.assertEqual(pack.facts[0]['published_at'], '')


class SearxngToolTests(unittest.TestCase):
    def test_searxng_items_filter_and_limit(self):
        payload = {'results': [
            {'title': 'A', 'url': 'https://a.com/1', 'content': 's1', 'publishedDate': '2026-08-13'},
            {'title': 'B', 'url': 'javascript:void(0)', 'content': 'x'},
            {'title': 'C', 'url': 'https://c.com/2', 'content': 's2'},
        ]}
        items = searxng_items(payload, limit=5)
        self.assertEqual([item['url'] for item in items], ['https://a.com/1', 'https://c.com/2'])
        self.assertEqual(items[0]['published_at'], '2026-08-13')

    def test_format_uses_rcpt_ret_and_counts(self):
        items = [
            {'title': 'A', 'url': 'https://a.com/1', 'snippet': '摘要一', 'published_at': ''},
            {'title': 'B', 'url': 'https://b.com/2', 'snippet': '摘要二', 'published_at': ''},
        ]
        text = format_searxng_text(items, '零跑B10 快充')
        self.assertIn('1. A\nURL: https://a.com/1\n摘要: 摘要一', text)
        self.assertIn('RCPT-RET-', text)
        self.assertEqual(ret_receipt_ids(items, 'q')[0][:9], 'RCPT-RET-')
        self.assertEqual(count_hits(text), 2)

    def test_count_hits_reader(self):
        self.assertEqual(count_hits('URL: https://x.com\n\n' + '正文内容' * 80,
                                    tool='web_reader'), 1)
        self.assertEqual(count_hits('短', tool='web_reader'), 0)

    def test_relevance_gate_blocks_upstream_junk(self):
        # 上游引擎降级时，查元PLUS 会返回纽约旅游/棒棒糖这类无关页面。
        junk = [{'title': 'Plan Your Trip to New York City', 'snippet': 'tourism'}]
        self.assertFalse(has_relevant_hit(junk, '比亚迪元PLUS 快充功率 800V'))
        good = [{'title': '零跑B10 2027款快充', 'snippet': '30%-80% 16分钟'}]
        self.assertTrue(has_relevant_hit(good, '零跑B10 2027款 快充功率 800V'))
        self.assertTrue(has_relevant_hit(junk, '快充 功率'))

    def test_search_chain_prefers_unified(self):
        from utils.benchmark_board_react import WEB_SEARCH_CHAIN
        self.assertEqual(WEB_SEARCH_CHAIN[0], 'unified_search')
        self.assertIn('searxng_search', WEB_SEARCH_CHAIN)
        self.assertIn('any_search', WEB_SEARCH_CHAIN)

    def test_plan_tool_catalog_includes_new_web_tools(self):
        plan = build_powertrain_plan('零跑B10 动力续航竞品对标', '零跑B10', ['元PLUS'])
        self.assertIn('searxng_search', plan['available_tools'])
        self.assertIn('web_reader', plan['available_tools'])


class CoverageSlotTests(unittest.TestCase):
    """覆盖判据：维度槽 + 相关性门 + 空值/词边界。"""

    def fact(self, metric, value, claim, relevance='有效证据'):
        return {'metric': metric, 'value': value, 'claim': claim,
                'relevance': relevance, 'source': 'miit', 'quote': claim}

    def test_functional_fact_does_not_cover_numeric_question(self):
        fact = self.fact('快充功能', '支持', '零跑B10 2027款 610版支持快充功能')
        self.assertFalse(fact_covers_metrics(fact, ['快充', '充电']))
        result = question_coverage([fact], ['快充', '充电'])
        self.assertEqual(result['status'], 'uncovered')
        self.assertTrue(result['functional_facts'])

    def test_interface_and_empty_value_are_not_coverage(self):
        interface = self.fact('快充接口位置', '车右后侧', '元PLUS 支持快充，快充接口位于车右后侧')
        empty = self.fact('电池快充时间', '-', '银河E5 电池快充时间参数未记录（-）')
        self.assertFalse(fact_covers_metrics(interface, ['快充', '充电']))
        self.assertFalse(fact_covers_metrics(empty, ['快充', '充电']))
        self.assertTrue(fact_is_invalid(empty))

    def test_auxiliary_only_is_partial_not_covered(self):
        facts = [
            self.fact('快充功率', '210kW', '峰值充电功率可达210kW', '辅助证据'),
            self.fact('最终EV', '800V', '30%-80%快充仅16分钟，全域800V', '辅助证据'),
        ]
        result = question_coverage(facts, ['快充', '充电'])
        self.assertEqual(result['status'], 'partial')
        self.assertFalse(result['covered'])
        self.assertIn('快充功率(kW)', '、'.join(result['missing']))

    def test_all_slots_effective_is_covered(self):
        facts = [
            self.fact('快充功率', '210kW', '快充功率 210kW'),
            self.fact('快充电量范围', '30%-80%', '30%-80% 充电仅需 16 分钟'),
            self.fact('高压平台', '800V', '全域 800V 高压平台'),
        ]
        self.assertEqual(question_coverage(facts, ['快充'] )['status'], 'covered')

    def test_kw_does_not_match_kwh(self):
        battery = self.fact('电池能量', '60.8kWh', '电池能量 60.8kWh')
        self.assertFalse(fact_covers_metrics(battery, ['电机', '功率']))
        motor = self.fact('后电动机最大功率', '185kW', '后电动机最大功率 185kW')
        self.assertTrue(fact_covers_metrics(motor, ['电机', '功率']))

    def test_battery_time_does_not_cover_battery_energy(self):
        charge_time = self.fact('电池快充时间', '21分钟', '电池快充时间 21 分钟')
        self.assertFalse(fact_covers_metrics(charge_time, ['续航', '电池']))
        energy = self.fact('电池能量', '60.8kWh', 'CLTC续航 540km，电池能量 60.8kWh')
        self.assertTrue(fact_covers_metrics(energy, ['续航', '电池']))

    def test_slot_gap_record_classifies_empty_slots(self):
        facts = [self.fact('快充', '800V', '零跑B10 快充 800V', '辅助证据')]
        result = question_coverage(facts, ['快充', '充电'])
        gap = slot_gap_record(result, 'B10 快充', '零跑B10')
        self.assertEqual(gap['status'], 'partial')
        self.assertEqual({item['slot'] for item in gap['filled']}, {'charge_800v'})
        empty = {item['slot']: item for item in gap['empty']}
        self.assertEqual(empty['charge_power']['source'], 'structured')
        self.assertEqual(empty['charge_time_30_80']['source'], 'reader')
        self.assertIn('miit_get_model_detail', empty['charge_power']['tools'][0])
        self.assertIn('searxng_search', empty['charge_power']['fallback_tools'])

    def test_slot_gap_record_includes_uncovered(self):
        gap = slot_gap_record(question_coverage([], ['快充']), 'q', 'o')
        self.assertEqual(gap['status'], 'uncovered')
        self.assertEqual(len(gap['empty']), 3)
        self.assertTrue(all(item['need'] for item in gap['empty']))


class GeneralBoardPlanTests(unittest.TestCase):
    """泛化计划器：六板块各有问题模板，候选集按 required 动态生成且能一键回退。"""

    ALL_BOARDS = ('price', 'size', 'powertrain', 'adas', 'chassis', 'cockpit')

    def test_react_boards_for_dynamic_and_powertrain_mode(self):
        from utils.benchmark_board_plan import react_boards_for

        app = {key: 'required' for key in self.ALL_BOARDS}
        app['chassis'] = 'not_applicable'
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('BENCHMARK_REACT_BOARDS_MODE', None)
            self.assertEqual(react_boards_for(app),
                             {'price', 'size', 'powertrain', 'adas', 'cockpit'})
        with mock.patch.dict(os.environ,
                             {'BENCHMARK_REACT_BOARDS_MODE': 'powertrain'}):
            self.assertEqual(react_boards_for(app), {'powertrain'})

    def test_non_powertrain_plan_uses_board_specific_metrics(self):
        from utils.benchmark_board_plan import build_board_plan

        size = build_board_plan('零跑B10 尺寸空间对标', '零跑B10', [], board_key='size')
        self.assertEqual(size['board_key'], 'size')
        self.assertEqual(size['coverage_label'], '尺寸')
        size_metrics = {m for q in size['research_questions'] for m in q['metrics']}
        self.assertTrue({'长度', '宽度', '高度', '轴距'} <= size_metrics)
        self.assertFalse({'续航', '电池'} & size_metrics)

        adas = build_board_plan('零跑B10 智驾对标', '零跑B10', [], board_key='adas')
        adas_metrics = {m for q in adas['research_questions'] for m in q['metrics']}
        self.assertTrue({'激光雷达', '算力'} <= adas_metrics)

        cockpit = build_board_plan('零跑B10 座舱对标', '零跑B10', [], board_key='cockpit')
        cockpit_metrics = {m for q in cockpit['research_questions'] for m in q['metrics']}
        self.assertTrue({'中控屏', '车机系统'} <= cockpit_metrics)

    def test_unknown_board_plan_raises(self):
        from utils.benchmark_board_plan import build_board_plan
        with self.assertRaises(ValueError):
            build_board_plan('x', 'x', [], board_key='unknown')


class PerBoardReactPlanTests(unittest.TestCase):
    """_react_plan_for 必须按板块取计划，不能所有板块共用动力板块计划。"""

    def test_react_plan_for_does_not_share_powertrain_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            dag = BenchmarkResearchDAG(
                path=Path(tmp) / 'dag.json', run_id='per-board', target='零跑B10',
                questions=[], tools=[], planner=None,
                react_boards={'powertrain', 'size'},
            )
            pt = dag._react_plan_for({'key': 'powertrain', 'label': '三电与续航充电'})
            size = dag._react_plan_for({'key': 'size', 'label': '尺寸与空间'})
            self.assertEqual(pt['board_key'], 'powertrain')
            self.assertEqual(size['board_key'], 'size')
            pt_metrics = {m for q in pt['research_questions'] for m in q['metrics']}
            size_metrics = {m for q in size['research_questions'] for m in q['metrics']}
            self.assertNotEqual(pt_metrics, size_metrics)
            self.assertIn('轴距', size_metrics)

    def test_selection_trims_by_concurrency_cap_and_logs(self):
        env = {'BENCHMARK_MAX_REACT_BOARDS': '2'}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, env):
            dag = BenchmarkResearchDAG(
                path=Path(tmp) / 'dag.json', run_id='trim', target='零跑B10',
                questions=[], tools=[], planner=None,
                react_boards={'size', 'powertrain', 'adas'},
                board_applicability={key: 'required' for key in GeneralBoardPlanTests.ALL_BOARDS},
            )
            dag.max_nodes = 132
            specs = dag.select_react_board_specs()
            # required 全为真时按 _BOARD_REACT_PRIORITY：动力 → 价格 → 尺寸 → 智驾。
            self.assertEqual([s['key'] for s in specs], ['powertrain', 'size'])
            trimmed = {entry['board'] for entry in dag.state['board_log']
                       if entry.get('mode') == 'budget_trim'}
            self.assertIn('adas', trimmed)
            self.assertTrue(any(item.get('reason') == 'budget_board_trim'
                                for item in dag.state['skips']))


class EmptyQueryGuardTests(unittest.TestCase):
    """空查询必须在发起检索前被拦截，不能带空串打到下游。"""

    def test_empty_query_variants(self):
        for args in (
            {"query": ""}, {"query": "   "}, {"query": "！！？"}, {"query": "的"},
            {"model": ""}, {"params": {"keyword": "  "}}, {},
        ):
            self.assertTrue(is_empty_query_args(args), args)
        for args in (
            {"query": "零跑B10 续航"}, {"model": "零跑B10"}, {"car_id": "M123"},
            {"url": "https://example.com/a"}, {"params": {"keyword": "铂智3X"}},
        ):
            self.assertFalse(is_empty_query_args(args), args)

    def test_dag_blocks_before_calling_downstream(self):
        from tools.custom_tools import clear_tool_call_events, get_tool_call_events

        class Dummy:
            def __init__(self):
                self.persisted = False
                self.emitted = []

            def persist(self):
                self.persisted = True

            def emit_node(self, node):
                self.emitted.append(dict(node))

        clear_tool_call_events()
        dummy = Dummy()
        node = {
            "id": "R001", "tool": "benchmark_monthly_sales", "args": {"model": ""},
            "status": "running", "attempts": 0, "board": "governance",
        }
        blocked = BenchmarkResearchDAG._block_empty_query(dummy, node)
        self.assertTrue(blocked)
        self.assertTrue(dummy.persisted)
        self.assertEqual(node["status"], "skipped")
        self.assertEqual(node["guard"], "empty_query_blocked")
        self.assertEqual(node["hits"], 0)
        events = get_tool_call_events()
        self.assertTrue(any(
            event.get("status") == "skipped_empty_query"
            and "查询词为空·已拦截" in str(event.get("detail") or "")
            for event in events
        ))


class TierScanKeywordTests(unittest.TestCase):
    """智驾板块的取源关键词必须打到 miit 的辅助驾驶字段，不能回退到动力参数。"""

    def _dag(self) -> BenchmarkResearchDAG:
        tmp = tempfile.mkdtemp()
        return BenchmarkResearchDAG(
            path=Path(tmp) / 'dag.json', run_id='tier', target='零跑D19',
            questions=[], tools=[], planner=None,
        )

    def test_adas_slots_map_to_miit_adas_keywords(self):
        slots = question_slots(['智驾芯片', '算力'])
        self.assertEqual([slot[0] for slot in slots], ['adas_chip', 'adas_compute'])
        keywords = self._dag()._tier_db_keywords(slots)
        joined = ' '.join(keywords)
        self.assertIn('辅助驾驶芯片', joined)
        self.assertIn('芯片总算力', joined)
        self.assertNotIn('电动机最大功率', joined)

    def test_adas_queries_are_adas_specific(self):
        slots = question_slots(['智驾芯片', '算力', '激光雷达', '辅助驾驶'])
        queries = self._dag()._tier_queries('零跑D19', '2026', slots)
        joined = ' '.join(queries)
        self.assertTrue(any(token in joined for token in ('智驾芯片', '辅助驾驶芯片')))
        self.assertNotIn('参数配置 官方', joined)

    def test_adas_playbook_detail_includes_chip(self):
        adas = next(item for item in _BOARD_PLAYBOOK if item['key'] == 'adas')
        self.assertIn('辅助驾驶芯片', adas['detail'])


class GenericSlotMetricHitTests(unittest.TestCase):
    """非动力板块走 generic 槽时，必须按指标词+非空值判定命中。"""

    def test_cockpit_chip_requires_value_and_excludes_adas_chip(self):
        slots = question_slots(['座舱芯片、中控屏'])
        self.assertEqual([slot[0] for slot in slots], ['generic'])
        matcher = slots[0][2]
        self.assertTrue(matcher('座舱芯片 高通骁龙8295P'))
        self.assertTrue(matcher('"pz_name": "座舱芯片", "pz_value": "高通骁龙8295P"'))
        self.assertFalse(matcher('辅助驾驶芯片 地平线J6M'))
        self.assertFalse(matcher('车长 4960'))

    def test_os_voice_does_not_match_question_phrase(self):
        slots = question_slots(['车机系统、语音'])
        matcher = slots[0][2]
        self.assertFalse(matcher('车机系统与语音交互能力如何'))
        self.assertTrue(matcher('车机智能芯片 高通骁龙8295P'))
        self.assertTrue(matcher('语音助手 支持连续对话'))

    def test_screen_metric_hits_value(self):
        slots = question_slots(['中控屏、仪表屏'])
        matcher = slots[0][2]
        self.assertTrue(matcher('中控屏幕尺寸 15.6 英寸'))
        self.assertFalse(matcher('无仪表屏'))

    def test_matched_metric_slots_returns_only_hit_slots(self):
        slots = question_slots(['座舱芯片、中控屏'])
        self.assertEqual(
            matched_metric_slots(slots, '座舱芯片 高通骁龙8295P'), ['generic'])
        self.assertEqual(matched_metric_slots(slots, '车长 4960'), [])


class GenericSlotKeywordTests(unittest.TestCase):
    """generic 槽的库内关键词必须按指标给，不得回退到动力/续航词。"""

    def _dag(self) -> BenchmarkResearchDAG:
        tmp = tempfile.mkdtemp()
        return BenchmarkResearchDAG(
            path=Path(tmp) / 'dag.json', run_id='tier', target='Ray7',
            questions=[], tools=[], planner=None,
        )

    def test_cockpit_chip_screen_keywords(self):
        keywords = self._dag()._tier_db_keywords(question_slots(['座舱芯片、中控屏']))
        joined = ' '.join(keywords)
        self.assertIn('车机智能芯片', joined)
        self.assertIn('中控屏幕', joined)
        self.assertNotIn('电动机最大功率', joined)
        self.assertNotIn('CLTC纯电续航里程', joined)

    def test_cockpit_keywords_cover_actual_db_fields(self):
        terms = generic_db_keywords('座舱芯片、中控屏').split('|')
        for field in ('液晶仪表尺寸', '全液晶仪表盘', '仪表盘', '仪表屏',
                      'AR-HUD', 'HUD抬头尺寸', '抬头显示',
                      '语音识别控制系统', '车机系统内存', '车机系统存储',
                      '车机智能芯片', '中控屏幕尺寸'):
            self.assertTrue(any(term in field for term in terms), field)
        for word in ('仪表', '液晶仪表', '全液晶仪表盘', '仪表盘', 'HUD',
                     '抬头显示', '语音', '语音识别控制系统', '车机系统', '车机', 'OS'):
            self.assertTrue(any(term in word or word in term for term in terms), word)

    def test_os_voice_keywords(self):
        keywords = self._dag()._tier_db_keywords(question_slots(['车机系统、语音']))
        joined = ' '.join(keywords)
        self.assertIn('车机系统', joined)
        self.assertIn('语音', joined)
        self.assertNotIn('整备质量', joined)

    def test_screen_keywords(self):
        keywords = self._dag()._tier_db_keywords(question_slots(['中控屏、仪表屏']))
        joined = ' '.join(keywords)
        self.assertIn('中控屏幕', joined)
        self.assertTrue(any(term in '仪表屏' for term in keywords[0].split('|')))
        self.assertNotIn('驱动方式', joined)

    def test_unknown_generic_falls_back_to_metric_name(self):
        keywords = self._dag()._tier_db_keywords(question_slots(['车载冰箱容积']))
        self.assertEqual(keywords, ['车载冰箱容积'])

    def test_ledger_does_not_inject_queries_outside_wordlist(self):
        dag = self._dag()

        class FakeLedger:
            def lookup(self, board, entity):
                return [{"tool": "miit_get_model_detail",
                         "query_norm": "电动机最大功率|驱动方式",
                         "rate": 1.0, "calls": 1, "hits": 17}]

        dag.hit_ledger = FakeLedger()
        queries = ["座舱芯片|车机芯片|中控屏"]
        self.assertEqual(
            dag._ledger_reordered('cockpit', 'Ray7', 'miit_get_model_detail', queries),
            queries)


class PendingNodeClosureTests(unittest.IsolatedAsyncioTestCase):
    async def test_attempts_exhausted_nodes_fail_and_release_dependents(self):
        with tempfile.TemporaryDirectory() as tmp:
            dag = BenchmarkResearchDAG(
                path=Path(tmp) / 'dag.json', run_id='pending-test',
                target='目标车', questions=[], tools=[], planner=None, max_seconds=60,
            )
            dag.state['nodes'] = [
                {'id': 'R008', 'kind': 'react', 'status': 'pending', 'attempts': 2,
                 'board': 'powertrain', 'signature': 'a', 'question': 'q',
                 'depends_on': []},
                {'id': 'R010', 'kind': 'react', 'status': 'pending', 'attempts': 0,
                 'board': 'powertrain', 'signature': 'b', 'question': 'q',
                 'depends_on': ['R008']},
            ]
            dag.state['board_plans'] = {'powertrain': {}}
            await dag.drain_pending_react_nodes()
            self.assertEqual(dag.state['nodes'][0]['status'], 'failed')
            self.assertIn('重试次数已达上限', dag.state['nodes'][0]['error'])
            self.assertEqual(dag.state['nodes'][1]['status'], 'failed')
            self.assertIn('上游依赖未通过', dag.state['nodes'][1]['error'])
            self.assertTrue(any('R008' in gap for gap in dag.state['gaps']))

    def test_close_unfinished_nodes_never_leaves_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            dag = BenchmarkResearchDAG(
                path=Path(tmp) / 'dag.json', run_id='pending-test-2',
                target='目标车', questions=[], tools=[], planner=None, max_seconds=60,
            )
            dag.state['nodes'] = [
                {'id': 'R001', 'kind': 'react', 'status': 'pending', 'attempts': 0},
                {'id': 'R002', 'kind': 'react', 'status': 'pending', 'attempts': 2},
                {'id': 'R003', 'kind': 'react', 'status': 'completed', 'attempts': 1},
            ]
            closed = dag.close_unfinished_nodes()
            self.assertEqual(closed, ['R001', 'R002'])
            self.assertTrue(all(node['status'] != 'pending' for node in dag.state['nodes']))
            self.assertEqual(dag.state['nodes'][2]['status'], 'completed')


class EvidenceDigestTests(unittest.TestCase):
    def test_digest_caps_size_and_keeps_totals(self):
        evidence = [
            {
                'id': f'E{i}', 'source_kind': 'structured' if i % 2 else 'web',
                'source_name': 'miit' if i % 2 else 'web_search',
                'entities': ['目标车'], 'dimension': f'd{i % 8}',
                'summary': 'x' * 300, 'quote': 'q',
                'url_or_record_id': f'r{i}', 'published_at': '2026-01-01',
            }
            for i in range(300)
        ]
        text = evidence_digest(
            {'target': '目标车', 'competitors': ['竞品A'],
             'evidence': evidence, 'gaps': ['g1']},
            max_items=60, max_chars=8000,
        )
        self.assertLessEqual(len(text), 8200)
        self.assertIn('已验收证据 300 条', text)
        self.assertIn('其余', text)
        self.assertIn('未闭环缺口', text)


if __name__ == '__main__':
    unittest.main()