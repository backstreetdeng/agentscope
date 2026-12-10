"""动力板块 DAG + ReAct 原型测试：规划、预算、补证、恢复与证据包校验。"""
import asyncio
import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from utils.benchmark_board_plan import build_powertrain_plan
from utils.benchmark_board_react import (
    BoardReActRuntime, quote_in_text, structured_fact_candidates,
    web_fact_candidates,
)
from utils.benchmark_evidence_pack import (
    EvidencePack,
    entity_present,
    looks_like_kb_noise,
    recover_from_receipts,
    validate_entity_scope,
)
from utils.benchmark_research_dag import BenchmarkResearchDAG, _BOARD_DEADLINE

SPEC = {'key': 'powertrain', 'label': '三电与续航充电', 'coverage': '动力与续航'}
PAYLOAD = ('零跑B10 2027款 CLTC续航 510km 电池能量 56.2kWh '
           '快充功率 120kW 发布日期 2026-11-20')


class FakeTool:
    def __init__(self, name: str, text: str = PAYLOAD, *, fail_times: int = 0):
        self.name = name
        self.description = name
        self.text = text
        self.fail_times = fail_times
        self.calls = []
        # 每个工具只声明自己真实需要的字段：共用一份带 query 的 schema 会让
        # miit_search_models（只需 model）被误判成"查询词为空"。
        schemas = {
            'miit_search_models': {
                'type': 'object', 'required': ['model'],
                'properties': {'model': {'type': 'string'},
                               'limit': {'type': 'integer'}},
            },
            'miit_get_model_detail': {
                'type': 'object', 'required': ['car_id'],
                'properties': {'car_id': {'type': 'string'},
                               'keyword': {'type': 'string'},
                               'max_items': {'type': 'integer'}},
            },
            'knowledge_search': {
                'type': 'object', 'required': ['query'],
                'properties': {'query': {'type': 'string'}},
            },
            'any_search': {
                'type': 'object', 'required': ['query'],
                'properties': {'query': {'type': 'string'},
                               'limit': {'type': 'integer'}},
            },
        }
        self.input_schema = schemas.get(name, {
            'type': 'object', 'properties': {
                'model': {'type': 'string'}, 'query': {'type': 'string'},
                'limit': {'type': 'integer'}, 'car_id': {'type': 'string'},
                'keyword': {'type': 'string'}, 'max_items': {'type': 'integer'},
            }})

    async def call(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail_times > 0:
            self.fail_times -= 1
            raise TimeoutError('模拟工具超时')
        return self.text


async def _fake_call(tool: FakeTool, args: dict) -> dict:
    text = await tool.call(**args)
    return {'status': 'hit' if text else 'empty', 'count': 1 if text else 0,
            'text': text, 'receipt': f'{tool.name}-receipt'}


class HeuristicQueryTest(unittest.TestCase):
    def test_fallback_uses_board_metrics(self) -> None:
        runtime = BoardReActRuntime(
            board='cockpit', research_object='银河TT',
            questions=[{'question': '银河TT 在售款 座舱芯片型号与中控屏尺寸是多少？',
                        'metrics': ['座舱芯片', '中控屏']}],
            call_tool=_fake_call, decide=None,
            allowed_tools=['miit_search_models', 'any_search'],
        )
        decision = runtime._heuristic(
            [{'tool': 'miit_search_models', 'args': {'model': '银河TT', 'limit': 10}}], 5)
        self.assertEqual(decision['tool'], 'any_search')
        self.assertIn('座舱芯片', decision['args']['query'])
        self.assertNotIn('续航', decision['args']['query'])


class ScriptedDecider:
    def __init__(self, script):
        self.script = script
        self.index = 0

    async def __call__(self, _payload):
        item = self.script[min(self.index, len(self.script) - 1)]
        self.index += 1
        return dict(item)


def make_plan():
    plan = build_powertrain_plan(
        '零跑B10 2027款 与比亚迪元PLUS 动力续航对比',
        '零跑B10', ['比亚迪元PLUS'], year='2027', powertrain='纯电',
    )
    plan['research_questions'] = [item for item in plan['research_questions']
                                  if item['object'] == '零跑B10'][:1]
    plan['execution_limits']['max_nodes'] = 2
    return plan


class PlanTests(unittest.TestCase):
    def test_plan_changes_with_year_and_entities(self):
        one = build_powertrain_plan('零跑B10 2027款 对比 比亚迪元PLUS', '零跑B10', ['比亚迪元PLUS'])
        two = build_powertrain_plan('零跑B10 2025款 对比 银河E5', '零跑B10', ['银河E5'])
        self.assertIn('2027', one['research_questions'][0]['question'])
        self.assertIn('2025', two['research_questions'][0]['question'])
        self.assertNotEqual([q['question'] for q in one['research_questions']],
                            [q['question'] for q in two['research_questions']])
        self.assertTrue(one['dependencies'])

    def test_erev_adds_special_question(self):
        plan = build_powertrain_plan('某车 2026款 增程 对标', '某车', [], powertrain='增程')
        self.assertTrue(any('馈电油耗' in item['question'] for item in plan['research_questions']))


class EvidencePackTests(unittest.TestCase):
    def test_entity_scope_blocks_year_and_powertrain_conflict(self):
        problems = validate_entity_scope(
            target='零跑B10', year='2027', powertrain='纯电',
            text='零跑B10 2025款 增程版 续航 200km',
        )
        self.assertTrue(any('年款冲突' in item for item in problems))
        self.assertTrue(any('动力形式冲突' in item for item in problems))

    def test_pack_rejects_missing_date_and_keeps_pending(self):
        pack = EvidencePack('powertrain', '零跑B10')
        ok, reason = pack.add_fact({
            'claim': 'CLTC 510km', 'quote': '零跑B10 2027款 CLTC续航 510km',
            'source': 'miit', 'published_at': '',
        }, year='2027', powertrain='纯电')
        self.assertFalse(ok)
        self.assertIn('来源日期', reason)
        self.assertEqual(len(pack.pending), 1)

    def test_escaped_quote_and_receipt_scope(self):
        raw = ('{"model_name": "零跑B10", "type_name": "零跑B10 2027款 540行政版", '
               '"pz_name": "CLTC纯电续航里程(km)", "pz_value": "540"}')
        self.assertTrue(quote_in_text('\\"pz_name\\": \\"CLTC纯电续航里程(km)\\"', raw))
        pack = EvidencePack('powertrain', '零跑B10')
        ok, _ = pack.add_fact({
            'claim': 'CLTC 540km', 'quote': '"pz_name": "CLTC纯电续航里程(km)", "pz_value": "540"',
            'source': 'miit', 'published_at': '2026-11-02', 'metric': '续航',
        }, year='2027', powertrain='纯电', scope_text=raw)
        self.assertTrue(ok)
        self.assertEqual(len(pack.facts), 1)

    def test_brand_prefixed_entity_matches_model_name(self):
        self.assertTrue(entity_present('比亚迪元PLUS', '元PLUS 2026款 540KM 超越型'))
        self.assertTrue(entity_present('广汽埃安AION Y', 'AION Y 2026款'))
        self.assertFalse(entity_present('比亚迪元PLUS', '银河E5 2026款 530KM'))

    def test_spaced_entity_matches_compact_model_name(self):
        # 计划名带空格、库内 model_name 不带空格：压空白后再比。
        self.assertTrue(entity_present('海狮 05 EV', '海狮05 EV 2026款 540KM 智航版'))
        self.assertTrue(entity_present('铂智 3X', '广汽丰田铂智3X 2026款'))
        self.assertTrue(entity_present('零跑 B10', '零跑B10 2027款 540行政版'))
        # 原有不带空格的写法不受影响。
        self.assertTrue(entity_present('海狮05 EV', '海狮05 EV 2026款'))
        self.assertFalse(entity_present('海狮 05 EV', '海狮05 DM-i 2026款'))

    def test_mixed_powertrain_rejected(self):
        pack = EvidencePack('powertrain', '比亚迪元PLUS')
        ok, _ = pack.add_fact({
            'claim': '纯电 540km', 'quote': '比亚迪元PLUS 2026款 540KM 纯电版 CLTC续航540km',
            'source': 'miit', 'published_at': '2026-11-02', 'metric': '续航',
        }, year='2026')
        self.assertTrue(ok)
        ok, reason = pack.add_fact({
            'claim': '插混 110km', 'quote': '比亚迪元PLUS 2026款 插混版 纯电续航110km',
            'source': 'miit', 'published_at': '2026-11-02', 'metric': '续航',
        }, year='2026')
        self.assertFalse(ok)
        self.assertIn('动力形式', reason)

    def test_kb_noise(self):
        self.assertTrue(looks_like_kb_noise('某游戏公司发布新作，预约量破百万', ['零跑B10']))
        self.assertFalse(looks_like_kb_noise(PAYLOAD, ['零跑B10']))

    def test_unanswered_question_not_covered(self):
        pack = EvidencePack('powertrain', '零跑B10', questions=[
            {'question': '快充功率多大？', 'metrics': ['快充']},
        ])
        pack.add_fact({
            'claim': 'CLTC 510km', 'quote': '零跑B10 2027款 CLTC续航 510km',
            'source': 'miit', 'published_at': '2026-11-20', 'metric': '续航',
        }, year='2027', powertrain='纯电')
        self.assertEqual(len(pack.unanswered), 1)
        self.assertFalse(pack.unanswered[0]['covered'])

    def test_recover_from_receipts_extracts_verbatim_segment(self):
        receipt = json.dumps({
            'car_id': 1,
            'items': [{
                'type_name': '元PLUS 2026款 630KM 超越型',
                'pz_name': 'CLTC纯电续航里程(km)', 'pz_value': '630',
            }],
        }, ensure_ascii=False)
        result = recover_from_receipts(
            claim='元PLUS 2026款 630KM 超越型 CLTC纯电续航里程为630km',
            quote='"pz_name": "CLTC纯电续航里程(km)", "pz_value": "630"',
            object_name='比亚迪元PLUS', texts={'react-001.txt': receipt},
        )
        self.assertTrue(result['found'])
        self.assertIn(result['mode'], ('quote', 'claim'))
        self.assertEqual(result['receipt'], 'react-001.txt')
        self.assertIn(result['quote'], receipt)

    def test_recover_from_receipts_marks_unsupported(self):
        receipt = json.dumps({
            'car_id': 1,
            'items': [{
                'type_name': '元PLUS 2026款 630KM 超越型',
                'pz_name': 'CLTC纯电续航里程(km)', 'pz_value': '630',
            }],
        }, ensure_ascii=False)
        result = recover_from_receipts(
            claim='元PLUS 2026款 630KM 超越型 CLTC纯电续航里程为1000km',
            quote='"pz_value": "1000"', object_name='比亚迪元PLUS',
            texts={'react-001.txt': receipt},
        )
        self.assertFalse(result['found'])
        self.assertEqual(result['receipt'], 'react-001.txt')
        self.assertEqual(result['record'], 0)
        self.assertIn('无逐字支撑', result['reason'])

    def test_recover_from_receipts_rejects_usb_charging_as_fast_charge(self):
        receipt = json.dumps({
            'car_id': 1,
            'items': [{
                'type_name': '零跑B10 2027款 540行政版',
                'pz_name': 'USB/Type-C最大充电功率', 'pz_value': '60W',
            }],
        }, ensure_ascii=False)
        result = recover_from_receipts(
            claim='零跑B10 2027款 540行政版车载USB/Type-C最大充电功率为60W（非动力电池快充功率）',
            object_name='零跑B10', texts={'react-004.txt': receipt},
        )
        self.assertFalse(result['found'])
        self.assertEqual(result['receipt'], 'react-004.txt')
        self.assertIn('USB', (result.get('best') or {}).get('why', ''))

    def test_knowledge_chunk_joins_four_level_grading(self):
        pack = EvidencePack('powertrain', '零跑B10', questions=[
            {'question': '快充功率多大？', 'metrics': ['快充']},
        ])
        ok, why = pack.add_fact({
            'claim': '零跑B10 2027款 快充功率 120kW',
            'quote': '零跑B10 2027款 快充功率 120kW，原文片段',
            'source': 'knowledge_search RCPT-KB-0001', 'source_type': 'weknora_chunk',
            'metric': '快充', 'value': '120kW',
        }, year='2027')
        self.assertTrue(ok, why)
        self.assertEqual(pack.facts[0]['relevance'], '有效证据')
        self.assertEqual(pack.facts[0]['source_kind'], 'knowledge')
        self.assertEqual(pack.facts[0]['published_at'], '')

    def test_knowledge_chunk_respects_explicit_level(self):
        pack = EvidencePack('powertrain', '零跑B10', questions=[])
        ok, why = pack.add_fact({
            'claim': '零跑B10 2027款 快充功率 120kW',
            'quote': '零跑B10 2027款 快充功率 120kW，原文片段',
            'source': 'knowledge_search RCPT-KB-0002', 'source_type': 'weknora_chunk',
            'relevance': '辅助证据', 'metric': '快充', 'value': '120kW',
        }, year='2027')
        self.assertTrue(ok, why)
        self.assertEqual(pack.facts[0]['relevance'], '辅助证据')
        ok, _why = pack.add_fact({
            'claim': '零跑B10 2027款 快充功率 130kW',
            'quote': '零跑B10 2027款 快充功率 130kW，原文片段',
            'source': 'knowledge_search RCPT-KB-0003', 'source_type': 'weknora_chunk',
            'relevance': '待验证线索', 'metric': '快充', 'value': '130kW',
        }, year='2027')
        self.assertFalse(ok)
        self.assertTrue(any('待验证线索' in str(row.get('reason') or '')
                            for row in pack.pending))

    def test_generative_portal_answer_is_clue_only(self):
        pack = EvidencePack('powertrain', '零跑B10', questions=[])
        ok, reason = pack.add_fact({
            'claim': '零跑B10 2027款 快充功率 120kW',
            'quote': '零跑B10 2027款 快充功率 120kW，生成式回答',
            'source': '门户「智能体助手」', 'source_type': 'generative_answer',
            'metric': '快充', 'value': '120kW',
        }, year='2027')
        self.assertFalse(ok)
        self.assertIn('线索', reason)
        self.assertEqual(pack.facts, [])


class StructuredFactTests(unittest.TestCase):
    def test_hard_params_extracted_even_without_consumption_question(self):
        """GX 的能耗问题没进板块计划时，hard_params 仍必须落成 P0 事实。"""

        payload = json.dumps({
            'success': True, 'car_id': '77912', 'model_name': '小鹏GX',
            'type_name': '小鹏GX 2026款 增程 1585四驱Ultra',
            'create_time': '2026-11-02',
            'items': [
                {'type_name': '小鹏GX 2026款 增程 1585四驱Ultra',
                 'pz_name': '车长(mm)', 'pz_value': '5050'},
            ],
            'hard_params': {
                'cltc_range_km': {'CLTC纯电续航里程(km)': '430'},
                'curb_weight_kg': {'整备质量(kg)': '2840'},
                'energy_consumption_kwh_100km': {'百公里耗电量(kWh/100km)': '21.8'},
                'battery_energy_kwh': {'电池能量(kWh)': '63.3'},
            },
        }, ensure_ascii=False)
        facts = structured_fact_candidates(
            [{'tool': 'miit_get_model_detail', 'text': payload, 'receipt': 'react-284'}],
            [{'metrics': ['长度']}], '小鹏GX',
        )
        pairs = {(item['metric'], item['value']) for item in facts}
        self.assertIn(('百公里电耗', '21.8'), pairs)
        self.assertIn(('整备质量', '2840'), pairs)
        self.assertIn(('CLTC 续航', '430'), pairs)
        consumption = next(item for item in facts if item['value'] == '21.8')
        self.assertEqual(consumption['measure_basis'], '申报值')

    def test_web_consumption_keeps_metric_and_marks_cltc_basis(self):
        facts = web_fact_candidates(
            [{
                'tool': 'web_fetch',
                'text': '小鹏GX 2026款 百公里耗电量 16.8kWh/100km 发布日期 2026-11-20',
                'args': {'url': 'https://www.xiaopeng.com/gx/configuration.html'},
                'receipt': 'R065',
            }],
            [{'question': '小鹏GX 百公里耗电量是多少？', 'metrics': ['电耗']}],
            '小鹏GX', {'2026'},
        )
        self.assertTrue(facts)
        self.assertEqual(facts[0]['metric'], '电耗')
        self.assertEqual(facts[0]['measure_basis'], 'CLTC标称')

    def test_evidence_pack_preserves_consumption_basis(self):
        pack = EvidencePack('powertrain', '小鹏GX', questions=[
            {'question': '小鹏GX 百公里耗电量', 'metrics': ['电耗']},
        ])
        ok, _ = pack.add_fact({
            'claim': '小鹏GX 百公里耗电量 16.8kWh/100km',
            'metric': '电耗', 'value': '16.8', 'unit': 'kWh/100km',
            'quote': '小鹏GX 2026款 百公里耗电量 16.8kWh/100km',
            'source': 'https://www.xiaopeng.com/gx/configuration.html',
            'url': 'https://www.xiaopeng.com/gx/configuration.html',
            'source_type': 'web_page', 'source_kind': 'web',
            'published_at': '2026-11-20', 'measure_basis': 'CLTC标称',
            'condition': 'CLTC 标称口径',
        }, year='2026', powertrain='', trims=[], scope_text='小鹏GX 2026款')
        self.assertTrue(ok)
        self.assertEqual(pack.facts[0]['measure_basis'], 'CLTC标称')

    def test_adas_chip_and_compute_extracted_from_miit(self):
        payload = json.dumps({
            'success': True, 'car_id': '77357', 'model_name': '零跑D19',
            'type_name': '零跑D19 2026款 增程400尊享版 六座',
            'create_time': '2026-11-02',
            'items': [
                {'type_name': '零跑D19 2026款 增程400尊享版 六座',
                 'pz_name': '辅助驾驶芯片', 'pz_value': '●高通骁龙8797'},
                {'type_name': '零跑D19 2026款 增程400尊享版 六座',
                 'pz_name': '芯片总算力', 'pz_value': '●640 TOPS\n○1280 TOPS'},
                {'type_name': '零跑D19 2026款 增程400尊享版 六座',
                 'pz_name': '辅助驾驶系统', 'pz_value': '●Leapmotor Pilot'},
            ],
        }, ensure_ascii=False)
        facts = structured_fact_candidates(
            [{'tool': 'miit_get_model_detail', 'text': payload, 'receipt': 'react-040'}],
            [{'metrics': ['智驾芯片', '算力', '辅助驾驶']}], '零跑D19',
        )
        by_metric = {item['metric']: item['value'] for item in facts}
        self.assertIn('高通骁龙8797', by_metric.get('智驾芯片', ''))
        self.assertIn('640 TOPS', by_metric.get('智驾算力', ''))
        self.assertIn('Leapmotor Pilot', by_metric.get('辅助驾驶系统', ''))


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_budget_and_empty_stop(self):
        tool = FakeTool('miit_search_models', text='')
        calls = {'n': 0}

        async def decide(_payload):
            calls['n'] += 1
            return {'action': 'call_tool', 'tool': 'miit_search_models',
                    'args': {'model': f'车型{calls["n"]}'}, 'reason': '继续查'}

        runtime = BoardReActRuntime(
            board='powertrain', research_object='零跑B10',
            questions=[{'question': '续航多少？', 'metrics': ['续航']}],
            call_tool=lambda name, args: _fake_call(tool, args),
            decide=decide, allowed_tools=['miit_search_models'],
            max_calls=5, max_seconds=30, max_empty_streak=2,
        )
        result = await runtime.run()
        self.assertEqual(result['calls'], 2)
        self.assertIn('空结果', result['stop_reason'])
        # 全是空回执且没有事实：不得记为成功。
        self.assertEqual(result['status'], 'failed')

    async def test_supplement_request(self):
        async def decide(_payload):
            return {'action': 'supplement', 'question': '电池供应商是谁？', 'reason': '需要专项补证'}

        async def call_tool(_name, _args):
            return {'status': 'hit', 'count': 1, 'text': PAYLOAD, 'receipt': 'r1'}

        runtime = BoardReActRuntime(
            board='powertrain', research_object='零跑B10',
            questions=[{'question': '续航多少？', 'metrics': ['续航']}],
            call_tool=call_tool, decide=decide, allowed_tools=['knowledge_search'],
        )
        result = await runtime.run()
        self.assertEqual(result['supplement']['question'], '电池供应商是谁？')

    async def test_extract_recovers_from_earlier_receipt(self):
        receipt_json = json.dumps({
            'car_id': 1,
            'items': [{
                'type_name': '零跑B10 2027款 540行政版',
                'pz_name': 'CLTC纯电续航里程(km)', 'pz_value': '510',
            }],
        }, ensure_ascii=False)
        scripted = [
            {'action': 'call_tool', 'tool': 'miit_search_models',
             'args': {'model': '零跑B10'}, 'reason': '先取配置'},
            {'action': 'call_tool', 'tool': 'any_search',
             'args': {'query': '零跑B10'}, 'reason': '再看口碑'},
            {'action': 'finish', 'reason': '整理事实', 'facts': [{
                'claim': '零跑B10 2027款 540行政版 CLTC续航 510km',
                'quote': 'CLTC续航为510公里', 'source': 'miit car_id=1',
                'published_at': '2026-11-20', 'metric': '续航', 'value': '510',
            }]},
        ]

        async def decide(_payload):
            return scripted.pop(0) if len(scripted) > 1 else scripted[0]

        async def call_tool(name, _args):
            if name == 'miit_search_models':
                return {'status': 'hit', 'count': 1, 'text': receipt_json,
                        'receipt': 'react-001.txt'}
            return {'status': 'hit', 'count': 1, 'text': '口碑一般，无参数',
                    'receipt': 'react-002.txt'}

        runtime = BoardReActRuntime(
            board='powertrain', research_object='零跑B10',
            questions=[{'question': '零跑B10 2027款 续航多少？', 'metrics': ['续航']}],
            call_tool=call_tool, decide=decide,
            allowed_tools=['miit_search_models', 'any_search'],
            max_calls=4, max_seconds=30, max_empty_streak=2, year='2027',
        )
        result = await runtime.run()
        self.assertEqual(len(result['pack']['facts']), 1)
        self.assertEqual(len(result['pack']['recoveries']), 1)
        event = result['pack']['recoveries'][0]
        self.assertEqual(event['trigger'], 'rejection')
        self.assertEqual(event['receipt'], 'react-001.txt')
        self.assertIn('510', event['quote'])


    async def test_kb_seed_observation_enters_first_decision(self):
        payloads = []

        async def decide(payload):
            payloads.append(payload)
            return {'action': 'finish', 'reason': '知识库必查已由 DAG 完成'}

        async def call_tool(_name, _args):
            raise AssertionError('种子观察已足够，ReAct 不应自行决定是否查知识库')

        runtime = BoardReActRuntime(
            board='powertrain', research_object='零跑B10',
            questions=[{'question': '快充功率是多少？', 'metrics': ['快充']}],
            call_tool=call_tool, decide=decide, allowed_tools=['knowledge_search'],
            initial_observations=[{
                'tool': 'knowledge_search', 'args': {'query': '零跑B10 快充'},
                'status': 'hits_weak', 'count': 6,
                'text': '零跑B10 快充 6 条弱相关', 'receipt': 'kb-gate.txt',
                'elapsed_ms': 2696,
            }],
        )
        result = await runtime.run()
        self.assertEqual(result['calls'], 0)
        first = payloads[0]['observations'][0]
        self.assertEqual(first['args']['query'], '零跑B10 快充')
        self.assertEqual(first['status'], 'hits_weak')
        self.assertEqual(first['count'], 6)
        self.assertIn('弱相关', first['preview'])


class DagReactTests(unittest.IsolatedAsyncioTestCase):
    async def _dag(self, tmp, text=PAYLOAD, fail_times=0):
        tools = [
            FakeTool('miit_search_models', text, fail_times=fail_times),
            FakeTool('miit_get_model_detail', text),
            FakeTool('knowledge_search', text),
            FakeTool('any_search', text),
        ]
        plan = make_plan()
        call_step = {'action': 'call_tool', 'tool': 'miit_search_models',
                     'args': {'model': '零跑B10'}, 'reason': '先取款型续航'}
        finish = {'action': 'finish', 'reason': '已拿到续航与电池',
                  'facts': [{'claim': 'CLTC续航 510km 电池能量 56.2kWh',
                             'quote': '零跑B10 2027款 CLTC续航 510km 电池能量 56.2kWh',
                             'source': 'miit', 'published_at': '2026-11-20',
                             'metric': '续航', 'value': '510km'}]}
        script = [call_step, finish] if not fail_times else [
            call_step, {'action': 'finish', 'reason': '本次工具超时，先结束'},
            {'action': 'finish', 'reason': '收口整理，无新事实'},
            call_step, finish,
        ]
        decider = ScriptedDecider(script)
        dag = BenchmarkResearchDAG(
            path=tmp / 'benchmark-dag.json', run_id='react-test',
            target='零跑B10', questions=[], tools=tools,
            planner=lambda _prompt: {}, board_plan=True,
            react_boards={'powertrain'}, react_plan=plan,
            react_decider_factory=lambda: decider,
        )
        dag.max_nodes = 20
        return dag, tools

    async def test_execute_pending_does_not_run_react_nodes(self):
        with TemporaryDirectory() as tmp:
            dag, _tools = await self._dag(Path(tmp))
            node = dag.add_react_node(SPEC, {
                'id': 'pending-check', 'object': '零跑B10',
                'question': '零跑B10 2027款 续航多少？', 'acceptance': '给出续航',
            })
            await dag.execute_pending()
            self.assertEqual(node['status'], 'pending')
            self.assertFalse(node.get('error'))

    async def test_react_node_and_incremental_rerun(self):
        with TemporaryDirectory() as tmp:
            dag, tools = await self._dag(Path(tmp))
            await dag.run_react_board(SPEC)
            first = len(tools[0].calls)
            self.assertGreaterEqual(first, 1)
            pack = next(iter(dag.state['evidence_packs'].values()))
            self.assertEqual(len(pack['facts']), 1)
            self.assertTrue(dag.board_coverage()['动力与续航']['covered'])
            await dag.run_react_board(SPEC)
            self.assertEqual(len(tools[0].calls), first)

    async def test_failed_node_retries_without_rerunning_completed(self):
        with TemporaryDirectory() as tmp:
            dag, tools = await self._dag(Path(tmp), fail_times=1)
            await dag.run_react_board(SPEC)
            node = next(node for node in dag.state['nodes'] if node.get('kind') == 'react')
            self.assertEqual(node['status'], 'completed')
            self.assertEqual(node['attempts'], 2)
            self.assertEqual(len(tools[0].calls), 2)

    async def test_supplement_becomes_new_node(self):
        with TemporaryDirectory() as tmp:
            tools = [FakeTool('miit_search_models'), FakeTool('knowledge_search')]
            plan = make_plan()
            decider = ScriptedDecider([
                {'action': 'supplement', 'question': '零跑B10 电池供应商是谁？', 'reason': '主问题外补充'},
                {'action': 'finish', 'reason': '补证无更多公开证据'},
            ])
            dag = BenchmarkResearchDAG(
                path=Path(tmp) / 'benchmark-dag.json', run_id='react-supplement',
                target='零跑B10', questions=[], tools=tools,
                planner=lambda _prompt: {}, board_plan=True,
                react_boards={'powertrain'}, react_plan=plan,
                react_decider_factory=lambda: decider,
            )
            await dag.run_react_board(SPEC)
            supplements = dag.state['supplements']
            self.assertEqual(len(supplements), 1)
            self.assertEqual(supplements[0]['status'], 'materialized')
            self.assertEqual(len([n for n in dag.state['nodes'] if n.get('kind') == 'react']), 2)
            self.assertEqual(json.loads((Path(tmp) / 'benchmark-dag.json').read_text(encoding='utf-8'))['status'],
                             'running')


    async def test_knowledge_empty_switches_to_web_and_is_not_hit(self):
        empty_kb = json.dumps({'status': 'empty', 'items': [], 'count': 0}, ensure_ascii=False)
        web_text = json.dumps(
            {'items': [{'title': '零跑B10 2027款 CLTC续航 510km 电池能量 56.2kWh 公告'}]},
            ensure_ascii=False)
        with TemporaryDirectory() as tmp:
            tools = [FakeTool('knowledge_search', empty_kb), FakeTool('any_search', web_text)]
            plan = make_plan()
            decider = ScriptedDecider([
                {'action': 'call_tool', 'tool': 'knowledge_search',
                 'args': {'query': '零跑B10 2027款 续航'}, 'reason': '先查知识库'},
                {'action': 'call_tool', 'tool': 'any_search',
                 'args': {'query': '零跑B10 2027款 续航 公告'}, 'reason': '知识库 0 条，转联网'},
                {'action': 'finish', 'reason': '联网拿到续航', 'facts': [{
                    'claim': '零跑B10 2027款 CLTC续航 510km 电池能量 56.2kWh',
                    'quote': '零跑B10 2027款 CLTC续航 510km 电池能量 56.2kWh',
                    'source': 'any_search', 'published_at': '2026-11-20',
                    'metric': '续航', 'value': '510km'}]},
            ])
            dag = BenchmarkResearchDAG(
                path=Path(tmp) / 'benchmark-dag.json', run_id='react-kb-empty',
                target='零跑B10', questions=[], tools=tools,
                planner=lambda _prompt: {}, board_plan=True,
                react_boards={'powertrain'}, react_plan=plan,
                react_decider_factory=lambda: decider,
            )
            await dag.run_react_board(SPEC)
            node = next(n for n in dag.state['nodes'] if n.get('kind') == 'react')
            step = next(s for s in dag.state['react_traces'][node['id']]
                        if s.get('tool') == 'knowledge_search')
            self.assertEqual(step['status'], 'empty')
            pack = dag.state['evidence_packs'][node['id']]
            self.assertEqual(len(pack['facts']), 1)
            self.assertEqual(pack['facts'][0]['source'], 'any_search')
            self.assertEqual(node['status'], 'completed')

    async def test_acceptance_failure_retries_and_creates_supplement(self):
        with TemporaryDirectory() as tmp:
            tools = [FakeTool('miit_search_models'), FakeTool('knowledge_search')]
            plan = make_plan()
            plan['research_questions'] = [{
                'id': 'target-charge-零跑b10', 'object': '零跑B10', 'role': 'target',
                'question': '零跑B10 2027款 快充功率多大？', 'metrics': ['快充'],
                'preferred_source': 'kb', 'method': '', 'acceptance': '给出快充功率',
            }]
            plan['dependencies'] = []
            plan['execution_limits']['max_nodes'] = 3
            decider = ScriptedDecider([
                {'action': 'call_tool', 'tool': 'miit_search_models',
                 'args': {'model': '零跑B10'}, 'reason': '先取配置'},
                {'action': 'finish', 'reason': '整理已知事实', 'facts': [{
                    'claim': 'CLTC续航 510km', 'quote': '零跑B10 2027款 CLTC续航 510km',
                    'source': 'miit', 'published_at': '2026-11-20',
                    'metric': '续航', 'value': '510km'}]},
            ])
            dag = BenchmarkResearchDAG(
                path=Path(tmp) / 'benchmark-dag.json', run_id='react-accept',
                target='零跑B10', questions=[], tools=tools,
                planner=lambda _prompt: {}, board_plan=True,
                react_boards={'powertrain'}, react_plan=plan,
                react_decider_factory=lambda: decider,
            )
            dag.max_nodes = 20
            await dag.run_react_board(SPEC)
            node = next(n for n in dag.state['nodes'] if n.get('kind') == 'react')
            # 覆盖不足不再重试/拦交付：节点 completed，缺口交给数据边界声明。
            self.assertEqual(node['attempts'], 1)
            self.assertEqual(node['status'], 'completed')
            self.assertEqual([row['status'] for row in node['attempt_history']],
                             ['completed'])
            self.assertEqual(node['attempt_history'][0]['runtime_status'], 'completed')
            self.assertEqual(len(dag.state['supplements']), 0)
            self.assertFalse(node['acceptance']['covered'])
            self.assertFalse(dag.state['board_log'][-1]['covered'])
            self.assertEqual(dag.state['board_log'][-1]['answered'], 0)
            gaps = dag.state['board_log'][-1]['slot_gaps']
            self.assertEqual(len(gaps), 1)
            self.assertEqual(gaps[0]['status'], 'uncovered')
            self.assertEqual(len(gaps[0]['empty']), 3)
            self.assertTrue(all(item['need'] for item in gaps[0]['empty']))
            self.assertFalse(dag.board_coverage()['动力与续航']['covered'])


class ScriptedReflector:
    """复盘器桩：respond(payload) 返回 dict，或 error 直接抛出。"""

    def __init__(self, respond=None, error=None):
        self.respond = respond or (lambda payload: {})
        self.error = error
        self.payloads = []

    async def __call__(self, payload):
        self.payloads.append(payload)
        if self.error is not None:
            raise self.error
        return self.respond(payload)


def _echo_diagnose(cause, evidence='换词可命中', unfilled=None, obey_prompt=True):
    def respond(payload):
        gaps = payload.get('gaps') or []
        qid = str((gaps[0] or {}).get('question_id') or '')
        obj = (gaps[0] or {}).get('object') or '零跑B10'
        repairs = []
        if cause == 'query_mismatch' or not obey_prompt:
            # obey_prompt=False 模拟模型违反提示词给非 query_mismatch 补证，
            # 用于验证程序侧硬拦截。
            repairs = [{
                'question_id': qid, 'object': obj,
                'tool': 'any_search', 'args': {'query': 'Leapmotor B10 2027 CLTC range'},
                'reason': '换英文关键词',
            }]
        return {
            'diagnoses': [{
                'question_id': qid, 'object': obj,
                'unfilled_slots': unfilled or ['range'],
                'cause': cause, 'evidence': evidence,
            }],
            'repairs': repairs,
        }
    return respond


RANGE_FACT = {
    'claim': '零跑B10 2027款 CLTC续航 510km 电池能量 56.2kWh',
    'quote': '零跑B10 2027款 CLTC续航 510km 电池能量 56.2kWh',
    'source': 'any_search', 'published_at': '2026-11-20',
    'metric': '续航', 'value': '510km',
}


class BoardReflectionTests(unittest.IsolatedAsyncioTestCase):
    """板块级复盘器：诊断→有界补证→同一验收器重验；不改写结论、失败不拦交付。"""

    async def _run(self, tmp, reflector, decider_script, fail_times=0):
        tools = [
            FakeTool('miit_search_models', PAYLOAD, fail_times=fail_times),
            FakeTool('miit_get_model_detail', PAYLOAD),
            FakeTool('knowledge_search', PAYLOAD),
            FakeTool('any_search', PAYLOAD),
        ]
        plan = make_plan()
        decider = ScriptedDecider(decider_script)
        dag = BenchmarkResearchDAG(
            path=Path(tmp) / 'benchmark-dag.json', run_id='reflect-test',
            target='零跑B10', questions=[], tools=tools,
            planner=lambda _prompt: {}, board_plan=True,
            react_boards={'powertrain'}, react_plan=plan,
            react_decider_factory=lambda: decider,
            board_reflector_factory=lambda: reflector,
        )
        dag.max_nodes = 20
        await dag.run_react_board(SPEC)
        return dag, tools

    async def test_query_mismatch_gap_gets_bounded_repair_and_recheck(self):
        # 首节点不产出事实 → 有缺口；复盘诊断 query_mismatch → 1 个补证节点，
        # 建议首查先执行，节点 finish 补出续航事实 → 缺口收敛。
        with TemporaryDirectory() as tmp:
            reflector = ScriptedReflector(respond=_echo_diagnose(
                'query_mismatch', '已尝试均为中文站内词，换英文站点限定可命中',
                unfilled=['range', 'battery']))
            dag, tools = await self._run(tmp, reflector, [
                {'action': 'finish', 'reason': '首轮没查到', 'facts': []},
                {'action': 'finish', 'reason': '补证拿到续航', 'facts': [RANGE_FACT]},
            ])
            reflection = dag.state['reflections']['powertrain']
            self.assertEqual(reflection['status'], 'repaired')
            self.assertEqual(len(reflection['repairs']), 1)
            self.assertEqual(len(reflection['skipped_repairs']), 0)
            self.assertEqual(reflection['recheck'],
                             {'gap_rows_before': 1, 'gap_rows_after': 0})
            # 建议首查被真实执行，且作为节点种子记入 evidence/trace
            self.assertIn({'query': 'Leapmotor B10 2027 CLTC range'},
                          [dict(c) for c in tools[3].calls])
            self.assertTrue(any(node.get('reflection_seeded')
                                for node in dag.state['nodes']))
            # 同一验收器重验后缺口收敛
            self.assertTrue(dag.board_coverage()['动力与续航']['covered'])
            entry = dag.state['board_log'][-1]
            self.assertEqual(entry['reflection']['status'], 'repaired')
            self.assertEqual(entry['reflection']['recheck']['gap_rows_after'], 0)

    async def test_non_mismatch_cause_is_not_repaired(self):
        # 模拟模型违反提示词：source_gap 仍给补证 → 程序侧硬拦截，不执行硬凑调用。
        with TemporaryDirectory() as tmp:
            reflector = ScriptedReflector(respond=_echo_diagnose(
                'source_gap', '公开渠道不发布该指标', obey_prompt=False))
            dag, tools = await self._run(tmp, reflector, [
                {'action': 'finish', 'reason': '没查到', 'facts': []},
            ])
            reflection = dag.state['reflections']['powertrain']
            self.assertEqual(reflection['status'], 'no_repair')
            self.assertEqual(reflection['repairs'], [])
            self.assertEqual(len(reflection['skipped_repairs']), 1)
            self.assertEqual(reflection['skipped_repairs'][0]['cause'], 'source_gap')
            # 硬凑的补证调用没有被执行
            self.assertEqual(tools[3].calls, [])

    async def test_prompt_obedient_source_gap_leaves_no_repair(self):
        # 模型守规：source_gap 不给 repairs → findings 留档，缺口进数据边界。
        with TemporaryDirectory() as tmp:
            reflector = ScriptedReflector(respond=_echo_diagnose(
                'source_gap', '公开渠道不发布该指标'))
            dag, _tools = await self._run(tmp, reflector, [
                {'action': 'finish', 'reason': '没查到', 'facts': []},
            ])
            reflection = dag.state['reflections']['powertrain']
            self.assertEqual(reflection['status'], 'no_repair')
            self.assertEqual(len(reflection['findings']), 1)
            self.assertEqual(reflection['findings'][0]['cause'], 'source_gap')
            self.assertEqual(reflection['repairs'], [])

    async def test_duplicate_signature_and_missing_question_are_rejected(self):
        # 同一 diagnosis 内重复 (tool,args) 第二条被拒；question_id 不在缺口清单被拒。
        def respond(payload):
            base = _echo_diagnose('query_mismatch')(payload)
            qid = str((payload.get('gaps') or [{}])[0].get('question_id') or '')
            obj = (payload.get('gaps') or [{}])[0].get('object') or '零跑B10'
            base['repairs'] = [
                {'question_id': qid, 'object': obj, 'tool': 'any_search',
                 'args': {'query': 'Leapmotor B10 2027 CLTC range'}, 'reason': '换词'},
                dict(base['repairs'][0]),
                {'question_id': 'ghost', 'object': obj, 'tool': 'any_search',
                 'args': {'query': '别的词'}, 'reason': '不存在的问题'},
            ]
            return base

        with TemporaryDirectory() as tmp:
            dag, _tools = await self._run(tmp, ScriptedReflector(respond=respond), [
                {'action': 'finish', 'reason': '没查到', 'facts': []},
                {'action': 'finish', 'reason': '补证拿到', 'facts': [RANGE_FACT]},
            ])
            reflection = dag.state['reflections']['powertrain']
            self.assertEqual(len(reflection['repairs']), 1)
            reasons = [item['reason'] for item in reflection['skipped_repairs']]
            # 同一问题第二条补证被拒（每问题每轮只建一个补证节点）；
            # ghost question_id 被拒。
            self.assertTrue(any('已有补证在途' in item for item in reasons))
            self.assertTrue(any('不在缺口清单' in item for item in reasons))

    async def test_reflector_error_records_gap_and_does_not_block(self):
        with TemporaryDirectory() as tmp:
            reflector = ScriptedReflector(error=TimeoutError('复盘模型超时'))
            dag, _tools = await self._run(tmp, reflector, [
                {'action': 'finish', 'reason': '没查到', 'facts': []},
            ])
            reflection = dag.state['reflections']['powertrain']
            self.assertEqual(reflection['status'], 'model_error')
            self.assertIn('复盘模型调用失败', ' '.join(dag.state['gaps']))
            # board_log 正常落盘，板块验收不受影响
            entry = dag.state['board_log'][-1]
            self.assertEqual(entry['reflection']['status'], 'model_error')
            self.assertIsNone(entry['reflection']['recheck'])
            self.assertEqual(entry['covered'], False)

    async def test_reflection_runs_once_per_board(self):
        with TemporaryDirectory() as tmp:
            reflector = ScriptedReflector()
            finish = {'action': 'finish', 'reason': '拿到续航',
                      'facts': [RANGE_FACT]}
            dag, _tools = await self._run(tmp, reflector, [finish])
            reflection = dag.state['reflections']['powertrain']
            # 有缺口（单条事实未填满槽位）→ 复盘执行但无补证可提
            self.assertEqual(reflection['status'], 'no_repair')
            self.assertEqual(len(reflector.payloads), 1)
            # 二次运行不重复复盘、不新增补证
            before = len(dag.state['supplements'])
            await dag.run_react_board(SPEC)
            self.assertIs(dag.state['reflections']['powertrain'], reflection)
            self.assertEqual(len(dag.state['supplements']), before)


class BoardReflectionDeadlineTests(unittest.IsolatedAsyncioTestCase):
    """复盘到期行为：板块 deadline 到期不等于跳过；全局无预算时逐板块留原因。"""

    async def _dag(self, tmp, reflector):
        tools = [FakeTool('any_search', PAYLOAD)]
        plan = make_plan()
        dag = BenchmarkResearchDAG(
            path=Path(tmp) / 'benchmark-dag.json', run_id='reflect-deadline',
            target='零跑B10', questions=[], tools=tools,
            planner=lambda _prompt: {}, board_plan=True,
            react_boards={'powertrain'}, react_plan=plan,
            board_reflector_factory=lambda: reflector,
        )
        return dag, plan

    @staticmethod
    def _rows():
        return [{
            'question_id': 'q1', 'question': '续航多少', 'object': '零跑B10',
            'covered': False, 'status': 'missing', 'missing': ['range'],
            'slots': [], 'partial_slots': [], 'slot_gaps': [],
        }]

    async def test_board_deadline_expired_but_global_budget_still_reflects(self):
        # 板块级取证预算到期，但全局 DAG 仍有余量：照常复盘，不整块跳过。
        with TemporaryDirectory() as tmp:
            reflector = ScriptedReflector(respond=_echo_diagnose(
                'source_gap', '公开渠道不发布该指标'))
            dag, plan = await self._dag(tmp, reflector)
            dag.deadline = time.monotonic() + 60
            token = _BOARD_DEADLINE.set(time.monotonic() - 1)
            try:
                reflection = await dag.run_board_reflection(SPEC, plan, [], self._rows())
            finally:
                _BOARD_DEADLINE.reset(token)
            self.assertEqual(reflection['status'], 'no_repair')
            self.assertEqual(len(reflector.payloads), 1)

    async def test_global_deadline_skip_records_reason_per_board(self):
        # 全局预算确实不足：逐板块写 skipped 原因到 run-state 与结果，不静默消失。
        with TemporaryDirectory() as tmp:
            reflector = ScriptedReflector(respond=_echo_diagnose('source_gap'))
            dag, plan = await self._dag(tmp, reflector)
            dag.deadline = time.monotonic() - 1
            reflection = await dag.run_board_reflection(SPEC, plan, [], self._rows())
            self.assertEqual(reflection['status'], 'deadline_skip')
            self.assertIn('预算', reflection['reason'])
            self.assertEqual(reflector.payloads, [])
            persisted = json.loads(dag.path.read_text(encoding='utf-8'))
            saved = persisted['reflections']['powertrain']
            self.assertEqual(saved['status'], 'deadline_skip')
            self.assertIn('预算', saved['reason'])

    async def test_board_not_run_records_reflection_skip(self):
        # 板块入口即到期、根本没跑到复盘：也要留下逐板块 skipped 记录。
        with TemporaryDirectory() as tmp:
            dag, _plan = await self._dag(tmp, ScriptedReflector())
            dag.deadline = time.monotonic() - 1
            await dag._run_one_board(SPEC)
            reflection = dag.state['reflections']['powertrain']
            self.assertEqual(reflection['status'], 'skipped')
            self.assertIn('复盘', reflection['reason'])


if __name__ == '__main__':
    unittest.main()
