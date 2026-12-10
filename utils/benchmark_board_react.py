"""节点内受约束 ReAct：LLM 决定下一步查什么，程序卡住预算、权限与停止条件。

设计边界：
- DAG 负责「有哪些研究节点、依赖是什么」；
- 本模块只负责单个节点内部：观察 → 判断缺口 → 选工具 → 组织关键词 → 判有效性 → 继续/换源/结束；
- 工具白名单、调用次数、时间、空结果连击、重复查询由程序判定，模型不能绕过；
- 每次决策与工具调用都进 trace，可还原，不靠日志文字冒充执行。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from typing import Any, Awaitable, Callable

from utils.benchmark_evidence_pack import (
    EvidencePack,
    entity_present,
    looks_like_kb_noise,
    question_slots,
    recover_from_receipts,
    validate_entity_scope,
)

ToolCaller = Callable[[str, dict], Awaitable[dict]]
Decider = Callable[[dict], Awaitable[dict]]

# miit_get_model_detail 的 hard_params 是每款车必返的 P0 硬参数。
# 它们与当前板块问题无关，但矩阵会引用，必须无条件落成 DAG 证据，
# 不能因为“这一板块没问电耗”就丢掉。
_HARD_PARAM_FIELDS = (
    ('cltc_range_km', 'CLTC 续航', 'CLTC 续航'),
    ('curb_weight_kg', '整备质量', '整备质量'),
    ('energy_consumption_kwh_100km', '百公里电耗', '百公里电耗'),
    ('battery_energy_kwh', '电池能量', '电池能量'),
    # 尺寸/悬架：底盘板块判 not_applicable、尺寸节点转联网时，矩阵仍会引用这几列；
    # 只要本车任一次 miit 查询命中，就把 P0 值落成证据。
    ('dimensions_lwh', '长*宽*高(mm)', '尺寸'),
    ('length_mm', '长度(mm)', '长度'),
    ('width_mm', '宽度(mm)', '宽度'),
    ('height_mm', '高度(mm)', '高度'),
    ('wheelbase_mm', '轴距(mm)', '轴距'),
    ('front_suspension', '前悬架类型', '悬架'),
    ('rear_suspension', '后悬架类型', '悬架'),
    # 智驾：确认格只取 P0「辅助驾驶系统」；版本/SKU 差异（如 SE/MAX）由装配阶段
    # 移到 note，不占确认格。芯片/算力/雷达等传感器参数一并落证据备查。
    ('adas_system', '辅助驾驶系统', '智驾'),
    ('adas_chip', '辅助驾驶芯片', '智驾'),
    ('adas_compute_tops', '芯片总算力', '智驾'),
    ('lidar_count', '激光雷达数量', '激光雷达'),
    ('lidar_brand', '激光雷达品牌', '激光雷达'),
    ('mmwave_count', '毫米波雷达数量', '毫米波'),
    ('camera_count', '摄像头数量', '摄像头'),
)


def _signature(tool: str, args: dict) -> str:
    return hashlib.sha256(
        json.dumps([tool, args], sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()[:16]


def normalize_quote(value: str) -> str:
    """模型常把 JSON 里的转义原样抄回来，这里还原成原文再比对。"""
    text = str(value or '')
    for escaped, raw in (('\\"', '"'), ('\\n', '\n'), ('\\t', '\t'), ('\\\\', '\\')):
        text = text.replace(escaped, raw)
    return text.strip()


def quote_in_text(quote: str, text: str) -> bool:
    quote, text = normalize_quote(quote), str(text or '')
    if quote and quote in text:
        return True
    compact_quote = ' '.join(quote.split())
    compact_text = ' '.join(text.split())
    return bool(compact_quote) and compact_quote in compact_text


# 联网检索的同源轮转链：统一检索入口优先（内部按 agent_reach → tavily → searxng
# → firecrawl → deepseek 降级并熔断），失败后再依次换旧单引擎，避免「腿断了就收摊」。
WEB_SEARCH_CHAIN = ('unified_search', 'searxng_search', 'any_search',
                    'tavily_search', 'agent_reach_search')
_WEB_TOOL_NAMES = frozenset(WEB_SEARCH_CHAIN) | {
    'unified_fetch', 'social_search', 'web_fetch', 'playwright_scraper',
    'firecrawl_scraper', 'web_reader'}

# 指标词 → 允许的单位：用于从联网摘要/正文里做确定性抽取，避免只靠模型自报。
_METRIC_UNITS = {
    '续航': {'km'}, '电池': {'kWh'}, '电耗': {'kWh/100km'}, '能耗': {'kWh/100km'},
    '快充': {'kW', '分钟', '小时', 'V'}, '充电': {'kW', '分钟', '小时', 'V'},
    '电机': {'kW', 'N·m'}, '功率': {'kW'}, '扭矩': {'N·m'},
}
_BLOCK = re.compile(
    r'(?ms)^\s*\d+[.、]\s*(?P<title>.+?)\n\s*URL:\s*(?P<url>\S+)\s*\n\s*摘要:\s*(?P<snippet>.+?)'
    r'(?=\n\s*\n\s*\d+[.、]|\Z)')
_MEASURE = re.compile(r'(\d+(?:\.\d+)?)\s*(kWh/100km|kWh|km(?!\s*/\s*h)|kW|N·m|V|分钟|小时)')
# 指标词的同义写法：研究问题用「快充」，摘要里常写「充电功率」。
_METRIC_ALIASES = {
    '快充': ('快充', '充电', '闪充'), '充电': ('充电', '快充', '闪充'),
    '电耗': ('电耗', '耗电', '耗电量', '能耗'),
    '能耗': ('能耗', '耗电', '耗电量', '电耗'),
    '电机': ('电机', '功率'), '功率': ('功率',),
    '续航': ('续航',), '电池': ('电池',), '扭矩': ('扭矩',),
}
# 数值合理区间：挡住「1500kW 快充」这类明显不可能的量级（按单位判定）。
_UNIT_RANGES = {
    'kW': (20, 1000), 'kWh': (10, 300), 'kWh/100km': (5, 40),
    'km': (50, 2000), 'N·m': (50, 1500), 'V': (200, 1000),
    '分钟': (1, 180), '小时': (0.05, 24),
}
_EXPLICIT_DATE = re.compile(r'(20\d{2})-(\d{2})-(\d{2})')


def web_fact_candidates(observations: list[dict], questions: list[dict],
                        object_name: str, known_years: set[str] | None = None) -> list[dict]:
    """从联网摘要/正文里按研究问题抽取候选事实；抽不出数值的不硬造。"""
    metrics: list[str] = []
    expected_years: dict[str, set[str]] = {}
    for question in questions:
        text = str(question.get('question') or '')
        years = set(re.findall(r'(20\d{2})\s*款', text))
        for metric in question.get('metrics') or []:
            name = str(metric)
            if name and name not in metrics:
                metrics.append(name)
            if name:
                expected_years.setdefault(name, set()).update(years)
    if not metrics:
        return []
    found: list[dict] = []
    seen: set[tuple] = set()
    for observation in observations:
        tool = str(observation.get('tool') or '')
        if tool not in _WEB_TOOL_NAMES:
            continue
        text = str(observation.get('text') or '')
        blocks: list[tuple[str, str, str]] = []
        if 'URL:' in text and '摘要:' in text:
            for match in _BLOCK.finditer(text):
                # 最后一条摘要会被贪婪吞到回执区，这里截掉，避免回执行混进 quote。
                snippet = match.group('snippet').split('【可引用回执】')[0]
                blocks.append((match.group('title'), match.group('url'), snippet))
        else:
            url = str((observation.get('args') or {}).get('url') or '')
            if url:
                blocks.append((text.split('\n')[0][:80], url, text[:6000]))
        for title, url, snippet in blocks:
            scope = f'{title} {snippet}'
            # 摘要常写「元PLUS」而题面是「比亚迪元PLUS」，用实体匹配而不是全串相等。
            if object_name and not entity_present(object_name, scope):
                continue
            # 年款口径：摘要同时出现多个年款视为口径混杂；与问题年款冲突则跳过。
            scope_years = set(re.findall(r'(20\d{2})\s*款', scope))
            if len(scope_years) > 1:
                continue
            # 结构化库已锚定的年款优先：联网摘要写了别的年款就不混入当前对象。
            if known_years and scope_years and not (scope_years & known_years):
                continue
            date_match = _EXPLICIT_DATE.search(scope)
            published = '-'.join(date_match.groups()) if date_match else ''
            for metric in metrics:
                wanted = expected_years.get(metric) or set()
                if wanted and scope_years and not (scope_years & wanted):
                    continue
                units = _METRIC_UNITS.get(metric)
                picked = None
                for measure in _MEASURE.finditer(snippet):
                    value, unit = measure.group(1), measure.group(2)
                    if units and unit not in units:
                        continue
                    low, high = _UNIT_RANGES.get(unit, (0, 10 ** 9))
                    if not (low <= float(value) <= high):
                        continue
                    window = snippet[max(0, measure.start() - 40):measure.end() + 40]
                    aliases = _METRIC_ALIASES.get(metric, (metric,))
                    if not any(alias in window for alias in aliases):
                        continue
                    # 慢充的 kW 不能冒充快充。
                    if metric in ('快充', '充电') and '慢充' in window and '快充' not in window:
                        continue
                    # 充电桩功率不是车辆快充功率：如“普通120kW快充桩”“适配充电桩 120kW-480kW”。
                    if (metric in ('快充', '充电') and unit == 'kW'
                            and re.search(r'充电桩|快充桩|适配充电桩|\b桩\b', window)):
                        continue
                    picked = (value, unit, measure.start())
                    break
                if not picked:
                    continue
                value, unit, _pos = picked
                condition = ''
                measure_basis = ''
                if metric in ('电耗', '能耗'):
                    # 用户 2026-12-04 口径：有 MIIT 申报值优先用申报值；
                    # 没有时允许用厂商 CLTC 标称值，但必须标明口径。
                    measure_basis = 'CLTC标称'
                    condition = 'CLTC 标称口径，与工信部申报值口径不同'
                key = (url, metric, value, unit)
                if key in seen:
                    continue
                seen.add(key)
                found.append({
                    'claim': f'{object_name} {metric} {value}{unit}',
                    'metric': metric, 'value': f'{value}{unit}', 'unit': unit,
                    'quote': snippet.strip()[:250], 'source': url, 'url': url,
                    'source_type': 'search_summary', 'source_kind': 'web',
                    'published_at': published, 'receipt': str(observation.get('receipt') or ''),
                    'measure_basis': measure_basis, 'condition': condition,
                    '_scope': scope, '_year': '',
                })
                break
    return found[:8]


def structured_fact_candidates(observations: list[dict], questions: list[dict],
                               object_name: str) -> list[dict]:
    """从 146 业务库回执里按槽位确定性抽取事实，避免只靠模型自报抽取。

    只认 miit_* 回执中的 pz_name/pz_value 键值对；没有数值或对象不匹配的条目不生成事实。
    """
    metrics: list[str] = []
    for question in questions:
        for metric in question.get('metrics') or []:
            name = str(metric)
            if name and name not in metrics:
                metrics.append(name)
    slots = question_slots(metrics)
    found: list[dict] = []
    seen: set[tuple] = set()
    found_pairs: set[tuple[str, str]] = set()
    for observation in observations:
        tool = str(observation.get('tool') or '')
        if not tool.startswith('miit_'):
            continue
        text = str(observation.get('text') or '')
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            continue
        items = data.get('items') if isinstance(data, dict) else data
        if not isinstance(items, list):
            items = []
        root_date = ''
        if isinstance(data, dict):
            root_date = str(data.get('create_time') or data.get('updated_at') or '')[:10]
        for item in items:
            if not isinstance(item, dict):
                continue
            pz_name = str(item.get('pz_name') or '').strip()
            pz_value = str(item.get('pz_value') or '').strip()
            if not pz_name or not pz_value:
                continue
            type_name = str(item.get('type_name') or item.get('model_name') or '')
            stamp = f'{type_name} {pz_name} {pz_value}'
            if object_name and not entity_present(object_name, stamp):
                continue
            # 槽位只按“参数名+参数值”判定；款型名里的“四驱/激光雷达版”等词不是参数，
            # 否则 GX「四驱Ultra」会把车长/电耗等每一行都误判成驱动形式。
            slot_stamp = f'{pz_name} {pz_value}'
            published = str(item.get('create_time') or item.get('update_time')
                            or root_date or '')[:10]
            quote = f'"pz_name": {json.dumps(pz_name, ensure_ascii=False)}, ' \
                    f'"pz_value": {json.dumps(pz_value, ensure_ascii=False)}'
            if quote not in text:
                quote = f'{pz_name}={pz_value}'
            for slot_id, label, matcher in slots:
                try:
                    matched = bool(matcher(slot_stamp))
                except Exception:  # noqa: BLE001 - 槽位判定失败按未命中处理
                    matched = False
                if not matched:
                    continue
                key = (tool, slot_id, pz_value)
                if key in seen:
                    continue
                seen.add(key)
                metric_name = label.split('(')[0].strip() or slot_id
                found_pairs.add((metric_name, pz_value))
                measure_basis = (
                    '申报值' if slot_id == 'consumption'
                    or '电耗' in metric_name or '耗电量' in pz_name else '')
                found.append({
                    # 事实原文只写 pz_name/pz_value；不能用槽位标签（如“30-80%”）反向证明自己。
                    'claim': f'{object_name} {pz_name} {pz_value}'[:300],
                    'metric': metric_name,
                    'value': pz_value, 'unit': '',
                    'quote': quote[:250], 'source': tool, 'url': '',
                    'source_type': 'structured', 'source_kind': 'structured',
                    'published_at': published,
                    'measure_basis': measure_basis,
                    'receipt': str(observation.get('receipt') or ''),
                    '_scope': stamp, '_year': '',
                })
        # 硬参数兜底：任何一次 miit 回执都带 hard_params，按车型落成 P0 事实。
        hard = data.get('hard_params') if isinstance(data, dict) else None
        if not isinstance(hard, dict):
            continue
        type_name = str(data.get('type_name') or data.get('model_name') or '')
        if object_name and not entity_present(object_name, type_name):
            continue
        for group_key, metric_name, _label in _HARD_PARAM_FIELDS:
            rows = hard.get(group_key) or {}
            if not isinstance(rows, dict):
                continue
            for pz_name, pz_value in rows.items():
                pz_name = str(pz_name or '').strip()
                pz_value = str(pz_value or '').strip()
                if not pz_name or not pz_value or (metric_name, pz_value) in found_pairs:
                    continue
                quote = f'"pz_name": {json.dumps(pz_name, ensure_ascii=False)}, ' \
                        f'"pz_value": {json.dumps(pz_value, ensure_ascii=False)}'
                if quote not in text:
                    quote = f'{pz_name}={pz_value}'
                found_pairs.add((metric_name, pz_value))
                measure_basis = '申报值' if group_key == 'energy_consumption_kwh_100km' else ''
                found.append({
                    'claim': f'{object_name} {pz_name} {pz_value}'[:300],
                    'metric': metric_name,
                    'value': pz_value, 'unit': '',
                    'quote': quote[:250], 'source': tool, 'url': '',
                    'source_type': 'structured', 'source_kind': 'structured',
                    'published_at': str(data.get('create_time') or root_date or '')[:10],
                    'measure_basis': measure_basis,
                    'receipt': str(observation.get('receipt') or ''),
                    '_scope': f'{type_name} {pz_name} {pz_value}', '_year': '',
                })
        # 前/后悬架在库里是两行，矩阵却按「前…+后…」写成一格；
        # 合成一条同时含前后行的证据，否则 P0 悬架格永远匹配不上。
        front = hard.get('front_suspension') or {}
        rear = hard.get('rear_suspension') or {}
        if isinstance(front, dict) and isinstance(rear, dict) and front and rear:
            f_name, f_value = next(iter(front.items()))
            r_name, r_value = next(iter(rear.items()))
            f_value, r_value = str(f_value).strip(), str(r_value).strip()
            combined = f'前{f_value}；后{r_value}'
            if f_value and r_value and ('悬架形式', combined) not in found_pairs:
                quote = (
                    f'"pz_name": {json.dumps(f_name, ensure_ascii=False)}, '
                    f'"pz_value": {json.dumps(f_value, ensure_ascii=False)} ; '
                    f'"pz_name": {json.dumps(r_name, ensure_ascii=False)}, '
                    f'"pz_value": {json.dumps(r_value, ensure_ascii=False)}'
                )
                found_pairs.add(('悬架形式', combined))
                found.append({
                    'claim': f'{object_name} 悬架形式 {combined}'[:300],
                    'metric': '悬架形式', 'value': combined, 'unit': '',
                    'quote': quote[:250], 'source': tool, 'url': '',
                    'source_type': 'structured', 'source_kind': 'structured',
                    'published_at': str(data.get('create_time') or root_date or '')[:10],
                    'measure_basis': '',
                    'receipt': str(observation.get('receipt') or ''),
                    '_scope': f'{type_name} 前悬架类型 后悬架类型', '_year': '',
                })
    return found[:40]


class ReactDecisionTimeout(RuntimeError):
    """单次决策模型调用在重试后仍超时；调用方必须按 error 记账。"""


class BoardReActRuntime:
    """单节点 ReAct 执行器：预算与停止条件全部由程序强制。"""

    def __init__(
        self,
        *,
        board: str,
        research_object: str,
        questions: list[dict],
        call_tool: ToolCaller,
        decide: Decider,
        allowed_tools: list[str],
        tool_schemas: dict[str, dict] | None = None,
        max_calls: int = 6,
        max_seconds: int = 120,
        max_empty_streak: int = 2,
        decision_timeout_seconds: int = 90,
        decision_retries: int = 2,
        year: str = '',
        powertrain: str = '',
        trims: list[str] | None = None,
        trace_sink: Callable[[dict], None] | None = None,
        initial_observations: list[dict] | None = None,
    ) -> None:
        self.board = board
        self.object = research_object
        self.questions = questions
        self.seed_observations = [dict(item) for item in (initial_observations or [])]
        self.call_tool = call_tool
        self.decide = decide
        self.allowed_tools = [str(item) for item in allowed_tools]
        self.tool_schemas = dict(tool_schemas or {})
        self.max_calls = max(1, int(max_calls))
        self.max_seconds = max(10, int(max_seconds))
        self.max_empty_streak = max(1, int(max_empty_streak))
        self.decision_timeout_seconds = max(1, int(decision_timeout_seconds))
        self.decision_retries = max(0, int(decision_retries))
        self.decision_errors: list[dict] = []
        self._started = time.monotonic()
        self.year = str(year or '')
        self.powertrain = str(powertrain or '')
        self.trims = [str(item) for item in (trims or [])]
        self.trace_sink = trace_sink
        self.pack = EvidencePack(board=board, research_object=research_object, questions=questions)
        # 同一结论最多回原文重取一次，避免打回后反复刷。
        self._recovery_done: set[tuple] = set()
        self._recovered_claims: set[tuple] = set()
        # 换源台账：哪次空、切到哪个源、换了什么问法；空参数调用单独记账。
        self.switches: list[dict] = []
        self.invalid_args: list[dict] = []
        self.web_facts: list[dict] = []
        self._local_empty = 0

    def _emit(self, entry: dict) -> None:
        if self.trace_sink:
            try:
                self.trace_sink(entry)
            except Exception:  # noqa: BLE001 - trace 推送失败不影响取证
                pass

    async def _ask(self, observations: list[dict], steps: list[dict], remaining: int,
                   mode: str = 'decide') -> dict:
        payload = {
            'mode': mode,
            'board': self.board,
            'research_object': self.object,
            'year': self.year,
            'powertrain': self.powertrain,
            'questions': [item.get('question') for item in self.questions],
            'allowed_tools': self.allowed_tools,
            # 必须把字段类型一并交给决策器：只给字段名会让模型把 content_types
            # 猜成数组，触发 schema 校验失败（10/16 次 any_search error 的根因）。
            'tool_schemas': {
                name: {
                    'description': (self.tool_schemas.get(name) or {}).get('description', ''),
                    'properties': {
                        key: {
                            'type': (value or {}).get('type', ''),
                            'description': (value or {}).get('description', ''),
                        }
                        for key, value in (((self.tool_schemas.get(name) or {})
                                            .get('input_schema') or {}).get('properties', {}) or {}).items()
                    },
                    'required': list(((self.tool_schemas.get(name) or {})
                                      .get('input_schema') or {}).get('required', []) or []),
                }
                for name in self.allowed_tools
            },
            'remaining_calls': remaining,
            'supplement': bool(self.questions and self.questions[0].get('supplement')),
            # 本地结构化库连续空也算必须换源；程序随后会强制落到 switch_targets。
            'must_switch_source': bool(
                self._local_empty >= 1
                or (observations and observations[-1].get('status') in ('empty', 'error', 'timeout'))),
            'local_empty_streak': self._local_empty,
            'switch_targets': self._web_alternatives(observations),
            'observations': [
                {
                    'tool': item['tool'], 'args': item['args'], 'count': item.get('count'),
                    'status': item.get('status'), 'preview': str(item.get('text') or '')[:3000],
                }
                for item in observations
            ],
            'accepted_facts': self.pack.facts[-8:],
            'missing': [row['question'] for row in self.pack.unanswered],
            'steps': [{k: s.get(k) for k in ('tool', 'args', 'status', 'count', 'reason')} for s in steps],
        }
        # 每次决策模型调用都必须有超时与重试上限；超时按 error 进 trace，
        # 不允许无限等待。节点剩余时间也会压低单次上限，避免一次调用吃掉整个节点预算。
        budget = max(1, self.max_seconds - int(time.monotonic() - self._started))
        timeout = max(1, min(self.decision_timeout_seconds, budget))
        last_error = ''
        for attempt in range(1, self.decision_retries + 2):
            try:
                return await asyncio.wait_for(self.decide(payload), timeout=timeout)
            except TimeoutError as exc:
                last_error = f'决策模型调用超时 {timeout}s（第 {attempt} 次）'
                entry = {
                    'kind': 'decision',
                    'mode': mode,
                    'status': 'error',
                    'attempt': attempt,
                    'timeout_seconds': timeout,
                    'reason': last_error,
                }
                self.decision_errors.append(entry)
                self._emit(entry)
                _ = exc
        raise ReactDecisionTimeout(
            f'{last_error}；已重试 {self.decision_retries} 次'
        )

    def _heuristic(self, observations: list[dict], remaining: int) -> dict:
        """模型不可用时的降级决策，只保证不空转；正常路径不依赖它。"""
        used = {(item['tool'], _signature(item['tool'], item['args'])) for item in observations}
        search_tool = next((name for name in WEB_SEARCH_CHAIN
                            if name in self.allowed_tools), '')
        # 降级查询必须用本节点自己的指标槽位，不能所有板块都套动力口径
        # （曾出现座舱节点拿「续航 电池 快充 能耗」去查，结果零命中）。
        metrics: list[str] = []
        for item in self.questions:
            for metric in item.get('metrics') or []:
                name = str(metric or '').strip()
                if name and name not in metrics:
                    metrics.append(name)
        keywords = ' '.join(metrics[:4]) or str(
            (self.questions[0] or {}).get('question') or '').strip()
        candidates = [('miit_search_models', {'model': self.object, 'limit': 10})]
        if search_tool:
            candidates.append((search_tool, {
                'query': ' '.join(
                    part for part in (self.object, self.year, keywords) if part).strip(),
                'max_results': 4}))
        for tool, args in candidates:
            if tool not in self.allowed_tools:
                continue
            if (tool, _signature(tool, args)) in used:
                continue
            return {'action': 'call_tool', 'tool': tool, 'args': args,
                    'reason': '模型不可用，按降级策略补证', 'thought': 'fallback'}
        return {'action': 'finish', 'reason': '模型不可用且无可补证工具', 'thought': 'fallback'}

    @staticmethod
    def _valid_tool_args(value: Any) -> bool:
        return isinstance(value, dict)

    def _is_web_tool(self, tool: str) -> bool:
        return str(tool or '') in _WEB_TOOL_NAMES

    def _invalid_reason(self, tool: str, args: dict) -> str:
        """缺必填参数或查询词为空：直接拦下，不计预算、不计失败。"""
        schema = (self.tool_schemas.get(tool) or {}).get('input_schema') or {}
        props = schema.get('properties', {}) or {}
        missing = [key for key in (schema.get('required') or []) if not args.get(key)]
        if missing:
            return '缺少必填参数：' + '、'.join(missing)
        if 'query' in props and not str(args.get('query') or '').strip():
            return '查询词为空'
        return ''

    def _switch_query(self) -> str:
        """换源时改写问法：带上研究对象、年款与指标词，避免原句反复撞空。"""
        # 有英文车型名时，换源直接改用 CnEVPost 英文问法：中文词召不回英文源。
        from utils.benchmark_research_dag import en_model_alias
        en_name = en_model_alias(self.object)
        if en_name:
            return f'{en_name} cnevpost'
        metrics: list[str] = []
        for question in self.questions:
            for metric in question.get('metrics') or []:
                text = str(metric)
                if text and text not in metrics:
                    metrics.append(text)
        head = f"{self.object} {self.year}款".strip()
        return f"{head} {' '.join(metrics[:4]) or '参数'} 官方 参数 实测 评测"

    def _web_alternatives(self, observations: list[dict]) -> list[str]:
        tried = {str(item.get('tool') or '') for item in observations}
        return [name for name in WEB_SEARCH_CHAIN
                if name in self.allowed_tools and name not in tried]

    def _forced_switch(self, observations: list[dict]) -> dict | None:
        """本地连续空、或联网检索失败且还有备用源时，强制换一次源。"""
        if not observations:
            return None
        last = observations[-1]
        last_tool = str(last.get('tool') or '')
        last_empty = (last.get('status') in ('empty', 'error', 'timeout', 'unavailable')
                      or not last.get('count'))
        web_attempted = any(self._is_web_tool(item.get('tool') or '') for item in observations)
        web_failed = last_tool in WEB_SEARCH_CHAIN and last_empty
        # 预算只剩最后一格且一次联网都没打：把最后一格强制留给联网，避免本地空着收摊。
        last_slot = len(observations) >= self.max_calls - 1
        if not (web_failed or (not web_attempted and (self._local_empty >= 1 or last_slot))):
            return None
        alternatives = self._web_alternatives(observations)
        if not alternatives:
            return None
        return {
            'tool': alternatives[0], 'query': self._switch_query(),
            'reason': ('本地结构化库连续空，先强制切联网再判止损'
                       if not web_attempted else f'{last_tool} 失败，轮转到 {alternatives[0]}'),
        }

    def _extract(self, decision: dict, observations: list[dict], step: dict) -> None:
        """事实先在本节点所有回执里找逐字句；找不到再打回，且只重取一次。"""
        latest = observations[-1] if observations else None
        texts = {str(item.get('receipt') or ''): str(item.get('text') or '')
                 for item in observations if item.get('receipt')}
        for fact in decision.get('facts') or []:
            if not isinstance(fact, dict):
                continue
            fingerprint = (str(fact.get('claim') or ''),
                           str(fact.get('metric') or ''), str(fact.get('value') or ''))
            if fingerprint in self._recovered_claims:
                continue
            if fingerprint in self._recovery_done:
                reason = '已重取一次，原文中无逐字支撑'
                self.pack.rejected.append({**fact, 'reason': reason})
                self.pack.pending.append({
                    'claim': str(fact.get('claim') or '')[:300], 'reason': reason,
                })
                step.setdefault('rejections', []).append({
                    'claim': str(fact.get('claim') or '')[:300], 'reason': reason,
                })
                continue
            quote = normalize_quote(fact.get('quote') or '')
            matched = None
            if quote:
                for item in reversed(observations):
                    if quote_in_text(quote, item.get('text') or ''):
                        matched = item
                        break
            if quote and matched is None:
                recovery = recover_from_receipts(
                    claim=str(fact.get('claim') or ''), quote=quote,
                    metric=str(fact.get('metric') or ''),
                    value=str(fact.get('value') or ''),
                    object_name=self.object, source=str(fact.get('source') or ''),
                    texts=texts,
                )
                fingerprint = (str(fact.get('claim') or ''),
                               str(fact.get('metric') or ''), str(fact.get('value') or ''))
                if recovery.get('found'):
                    self._recovered_claims.add(fingerprint)
                    quote = str(recovery['quote'])
                    receipt_name = str(recovery.get('receipt') or '')
                    matched = next((item for item in observations
                                    if str(item.get('receipt') or '') == receipt_name), None)
                    if matched is None and receipt_name in texts:
                        matched = {'receipt': receipt_name, 'text': texts[receipt_name]}
                    event = {
                        'trigger': 'rejection', 'claim': str(fact.get('claim') or '')[:300],
                        'mode': recovery.get('mode'), 'receipt': receipt_name,
                        'record': recovery.get('record'), 'quote': quote[:300],
                        'reason': '打回后回原文重取成功',
                    }
                    self.pack.recoveries.append(event)
                    step.setdefault('recoveries', []).append(event)
                else:
                    self._recovery_done.add(fingerprint)
                    reason = '原文中无逐字支撑'
                    best = recovery.get('best') or {}
                    rejected = {
                        **fact, 'reason': reason,
                        'receipt': str(best.get('receipt') or (latest or {}).get('receipt') or ''),
                        'chunk': best.get('record') if best else recovery.get('record'),
                        'snippet': str(best.get('snippet') or '')[:200],
                        'latest_receipt': str((latest or {}).get('receipt') or ''),
                        'searched_receipts': sorted(texts)[:20],
                    }
                    self.pack.rejected.append(rejected)
                    self.pack.pending.append({
                        'claim': str(fact.get('claim') or '')[:300], 'reason': reason,
                        'receipt': rejected['receipt'], 'chunk': rejected['chunk'],
                    })
                    step.setdefault('rejections', []).append({
                        key: rejected.get(key)
                        for key in ('claim', 'reason', 'receipt', 'chunk', 'snippet')
                    })
                    continue
            source = matched or latest or {}
            if quote and not source:
                self.pack.pending.append({
                    'claim': str(fact.get('claim') or '')[:300],
                    'reason': '原文中无逐字支撑（本节点没有可用回执）',
                })
                continue
            ok, _why = self.pack.add_fact(
                {**fact, 'quote': quote, 'receipt': str(source.get('receipt') or '')},
                year=self.year, powertrain=self.powertrain, trims=self.trims,
                scope_text=str(source.get('text') or ''),
            )
            if ok:
                step['facts'].append({k: fact.get(k) for k in ('claim', 'metric', 'value', 'source')})
        for inference in decision.get('inferences') or []:
            self.pack.add_inference(str(inference))
            step['inferences'].append(str(inference)[:200])
        for gap in decision.get('gaps') or []:
            self.pack.add_pending(str(gap), '节点内判定信息不足')
            step['gaps'].append(str(gap)[:200])

    def _extract_web_facts(self, observations: list[dict]) -> None:
        """把联网摘要/正文里数值明确的事实补进证据包（与结构化库同源去重）。"""
        existing = {(str(item.get('metric') or ''), str(item.get('value') or ''))
                    for item in self.pack.facts if item.get('source_kind') == 'structured'}
        known_years: set[str] = set()
        for item in self.pack.facts:
            if item.get('source_kind') == 'structured':
                known_years.update(re.findall(
                    r'(20\d{2})\s*款', f"{item.get('claim', '')} {item.get('quote', '')}"))
        for fact in web_fact_candidates(observations, self.questions, self.object, known_years):
            if (fact['metric'], fact['value']) in existing:
                continue
            scope = fact.pop('_scope', '')
            fact.pop('_year', None)
            ok, _why = self.pack.add_fact(
                fact, year='', powertrain='', trims=[], scope_text=scope)
            if ok:
                existing.add((fact['metric'], fact['value']))
                self.web_facts.append({
                    'claim': fact['claim'], 'metric': fact['metric'],
                    'value': fact['value'], 'url': fact.get('url'),
                    'published_at': fact.get('published_at'),
                })

    def _extract_config_facts(self, observations: list[dict]) -> None:
        """从已抓到的官方参数页 HTML 里确定性取配置表字段（固定路径，不靠搜索碰）。

        只认 spec/series 参数页且页面含 `var config` 的observation；解析失败不报错，
        由数据边界声明记录“反爬/结构/找不到款型列”。
        """
        try:
            from utils.benchmark_config_pages import (
                CONFIG_PAGE_PATTERN, config_page_facts, parse_autohome_api,
                parse_autohome_config,
            )
        except Exception:  # noqa: BLE001 - 解析器不可用不拖垮取证
            return
        existing = {(str(item.get('metric') or ''), str(item.get('value') or ''))
                    for item in self.pack.facts}
        for observation in observations:
            url = str((observation.get('args') or {}).get('url') or '')
            text = str(observation.get('text') or '')
            if not CONFIG_PAGE_PATTERN.search(url):
                continue
            api_spec = re.search(r'getParamConf\?[^\s]*specid=(\d+)', url)
            if api_spec:
                parsed = parse_autohome_api(text, self.object, target_spec_id=api_spec.group(1))
            elif 'var config = ' in text:
                spec = re.search(r'/config/spec/(\d+)\.html', url)
                parsed = parse_autohome_config(
                    text, self.object, target_spec_id=spec.group(1) if spec else None)
            else:
                continue
            for fact in config_page_facts(parsed, self.object, url):
                key = (fact['metric'], fact['value'])
                if key in existing:
                    continue
                ok, _why = self.pack.add_fact(
                    dict(fact), year='', scope_text=fact['claim'])
                if ok:
                    existing.add(key)
                    self.web_facts.append({
                        'claim': fact['claim'], 'metric': fact['metric'],
                        'value': fact['value'], 'url': fact.get('url'),
                        'config_verified': fact.get('config_verified'),
                    })

    def _extract_structured_facts(self, observations: list[dict]) -> None:
        """把 miit 回执里的参数行按槽位补进证据包，不依赖模型二次抄写。"""
        existing = {(str(item.get('metric') or ''), str(item.get('value') or ''))
                    for item in self.pack.facts}
        for fact in structured_fact_candidates(observations, self.questions, self.object):
            if (fact['metric'], fact['value']) in existing:
                continue
            scope = fact.pop('_scope', '')
            fact.pop('_year', None)
            ok, _why = self.pack.add_fact(
                fact, year='', powertrain='', trims=[], scope_text=scope)
            if ok:
                existing.add((fact['metric'], fact['value']))

    async def run(self) -> dict:
        started = time.monotonic()
        self._started = started
        # 板块入口的知识库必查结果作为初始观察：ReAct 只决定「之后做什么」，
        # 不能决定「要不要查」；空/弱/强都由种子观察进入同一套判断。
        observations: list[dict] = [dict(item) for item in self.seed_observations]
        # 三级检索的确定性结果先入证据包，模型只负责补充判断，不能因为没抄回来就丢事实。
        self._extract_structured_facts(observations)
        self._extract_web_facts(observations)
        self._extract_config_facts(observations)
        steps: list[dict] = []
        calls = 0
        empty_streak = 0
        if observations:
            last_status = str(observations[-1].get('status') or '')
            empty_streak = 1 if last_status in ('empty', 'error') else 0
        supplement: dict | None = None
        stop_reason = ''
        while True:
            elapsed = time.monotonic() - started
            if calls >= self.max_calls:
                stop_reason = f'达到调用上限 {self.max_calls} 次'
                break
            if elapsed >= self.max_seconds:
                stop_reason = f'达到节点时限 {self.max_seconds}s'
                break
            try:
                decision = await self._ask(observations, steps, self.max_calls - calls)
                if not isinstance(decision, dict):
                    raise ValueError('决策不是 JSON 对象')
            except ReactDecisionTimeout as exc:
                # 决策模型连续超时：按 error 收口，不再用启发式硬跑。
                stop_reason = str(exc)
                self._emit({'kind': 'decision', 'status': 'error', 'reason': stop_reason})
                break
            except Exception as exc:  # noqa: BLE001 - 模型异常走降级决策
                decision = self._heuristic(observations, self.max_calls - calls)
                decision['decision_error'] = f'{type(exc).__name__}: {str(exc)[:160]}'
            step = {
                'step': len(steps) + 1,
                'thought': str(decision.get('thought') or '')[:400],
                'reason': str(decision.get('reason') or '')[:300],
                'action': str(decision.get('action') or ''),
                'facts': [],
                'inferences': [],
                'gaps': [],
                'recoveries': [],
                'rejections': [],
            }
            latest = observations[-1] if observations else None
            self._extract(decision, observations, step)
            action = step['action']
            # 程序强制换源：本地连续空 / 联网检索失败 / 最后一格预算，都不允许先收摊。
            forced = self._forced_switch(observations) if action != 'supplement' else None
            if forced and (action == 'finish'
                           or not self._is_web_tool(str(decision.get('tool') or ''))):
                previous = observations[-1] if observations else {}
                switch = {
                    'step': step['step'],
                    'from_tool': str(previous.get('tool') or ''),
                    'from_status': str(previous.get('status') or ''),
                    'from_query': str(((previous.get('args') or {}).get('query') or ''))[:120],
                    'to_tool': forced['tool'], 'to_query': forced['query'][:120],
                    'reason': forced['reason'], 'forced': True,
                }
                self.switches.append(switch)
                step['switch'] = switch
                decision = {'action': 'call_tool', 'tool': forced['tool'],
                            'args': {'query': forced['query']}, 'reason': forced['reason'],
                            'thought': 'forced_switch', 'facts': []}
                step.update({'action': 'call_tool', 'tool': forced['tool'],
                             'args': {'query': forced['query']}, 'reason': forced['reason']})
                action = 'call_tool'
            if action == 'supplement':
                supplement = {
                    'question': str(decision.get('question') or '')[:300],
                    'reason': step['reason'],
                    'tool_hint': str(decision.get('tool') or ''),
                }
                stop_reason = '节点内申请补证'
                steps.append(step)
                self._emit(step)
                break
            if action == 'finish':
                stop_reason = step['reason'] or '模型判定证据已充分'
                steps.append(step)
                self._emit(step)
                break
            tool = str(decision.get('tool') or '')
            args = decision.get('args')
            if action != 'call_tool' or tool not in self.allowed_tools or not self._valid_tool_args(args):
                step['status'] = 'rejected'
                step['error'] = '动作或工具不在白名单内'
                steps.append(step)
                self._emit(step)
                continue
            invalid = self._invalid_reason(tool, args)
            if invalid:
                # 缺必填参数/空查询：拦下且不计预算、不计失败。
                step['status'] = 'invalid_args'
                step['error'] = invalid
                self.invalid_args.append({
                    'step': step['step'], 'tool': tool, 'args': args, 'error': invalid,
                })
                steps.append(step)
                self._emit(step)
                continue
            if any(item['tool'] == tool and item['args'] == args for item in observations):
                step['status'] = 'rejected'
                step['error'] = '重复查询，程序拒绝执行'
                steps.append(step)
                self._emit(step)
                empty_streak += 1
                if empty_streak >= self.max_empty_streak and not self._forced_switch(observations):
                    stop_reason = '连续重复/空结果达到上限'
                    break
                continue
            call_started = time.monotonic()
            try:
                result = await asyncio.wait_for(
                    self.call_tool(tool, args),
                    timeout=max(5, self.max_seconds - (time.monotonic() - started)),
                )
            except Exception as exc:  # noqa: BLE001 - 单次工具失败记入轨迹，节点可继续换源
                result = {'status': 'error', 'count': 0, 'text': '',
                          'error': f'{type(exc).__name__}: {str(exc)[:200]}'}
            calls += 1
            text = str(result.get('text') or '')
            entry = {
                'tool': tool, 'args': args,
                'status': str(result.get('status') or 'completed'),
                'count': result.get('count'),
                'receipt': result.get('receipt', ''),
                'text': text,
                'elapsed_ms': int((time.monotonic() - call_started) * 1000),
            }
            observations.append(entry)
            step.update({
                'tool': tool, 'args': args, 'status': entry['status'],
                'count': entry['count'], 'receipt': entry['receipt'],
                'elapsed_ms': entry['elapsed_ms'],
            })
            if entry['status'] == 'error':
                step['error'] = result.get('error', '')
            # 模型主动换源也要记账：本地→联网、以及失败源→另一个联网源。
            previous = observations[-2] if len(observations) > 1 else None
            if 'switch' not in step and previous and previous.get('tool') != tool:
                crossed = (self._is_web_tool(tool)
                           and not self._is_web_tool(previous.get('tool') or ''))
                failed = (previous.get('status') in ('empty', 'error', 'timeout')
                          or not previous.get('count'))
                if crossed or (failed and self._is_web_tool(tool)):
                    event = {
                        'step': step['step'],
                        'from_tool': str(previous.get('tool') or ''),
                        'from_status': str(previous.get('status') or ''),
                        'from_query': str((previous.get('args') or {}).get('query') or '')[:120],
                        'to_tool': tool,
                        'to_query': str((args or {}).get('query') or '')[:120],
                        'reason': '本地转联网' if crossed else '前一个源失败后换源',
                        'forced': False,
                    }
                    self.switches.append(event)
                    step['switch'] = event
            if not self._is_web_tool(tool):
                # 本地结构化库连续空计数：用于触发强制切联网。
                if entry['status'] in ('empty', 'error', 'timeout') or not entry['count']:
                    self._local_empty += 1
                else:
                    self._local_empty = 0
            if not entry['count']:
                empty_streak += 1
            else:
                empty_streak = 0
            steps.append(step)
            self._emit(step)
            # 止损前先看还有没有可切换的联网源；有就继续，没有才停。
            if empty_streak >= self.max_empty_streak and not self._forced_switch(observations):
                stop_reason = '连续空结果达到上限，且无可用备用源'
                break
        # 收口补一次「证据整理」：不调用工具，只从已有观察里抽取事实，
        # 防止模型把事实留到最后却先耗尽调用预算。
        if observations:
            try:
                final = await self._ask(observations, steps, 0, mode='extract')
                if isinstance(final, dict):
                    step = {
                        'step': len(steps) + 1, 'action': 'extract',
                        'thought': str(final.get('thought') or '')[:400],
                        'reason': '预算结束/模型收口后统一整理证据',
                        'facts': [], 'inferences': [], 'gaps': [],
                        'recoveries': [], 'rejections': [],
                    }
                    self._extract(final, observations, step)
                    steps.append(step)
                    self._emit(step)
            except Exception:  # noqa: BLE001 - 整理失败不改变既有证据
                pass
        self.pack.trace = steps
        self.pack.switches = list(self.switches)
        self._extract_structured_facts(observations)
        self._extract_web_facts(observations)
        self._extract_config_facts(observations)
        web_tried = [
            {'tool': item['tool'], 'query': str((item.get('args') or {}).get('query') or '')[:120],
             'count': item.get('count'), 'status': item.get('status')}
            for item in observations if self._is_web_tool(item.get('tool') or '')
        ]
        if web_tried and not self.pack.facts:
            # 联网试过仍无结果，才允许记未覆盖，并把试过的源与问法写进缺口。
            tried = '；'.join(
                f"{item['tool']}({item['query']})={item.get('count')}" for item in web_tried)
            for row in self.pack.unanswered:
                self.pack.add_pending(row.get('question') or self.object,
                                      f'本地库空后已联网仍无结果：{tried}')
        elif not web_tried and self._local_empty:
            for row in self.pack.unanswered:
                self.pack.add_pending(row.get('question') or self.object,
                                      '本地库连续空且本节点无可用联网工具')
        status = 'completed'
        if not any(item['status'] in ('completed', 'hit') for item in observations) and not self.pack.facts:
            # 全是空结果/错误且没有事实：不能算成功，交给 DAG 重试或补证。
            status = 'failed'
        return {
            'status': status,
            'calls': calls,
            'elapsed_ms': int((time.monotonic() - started) * 1000),
            'stop_reason': stop_reason,
            'trace': steps,
            'observations': [{k: o.get(k) for k in ('tool', 'args', 'status', 'count', 'receipt', 'elapsed_ms')}
                             for o in observations],
            'pack': self.pack.to_dict(),
            'supplement': supplement,
            'switches': list(self.switches),
            'invalid_args': list(self.invalid_args),
            'web_facts': list(self.web_facts),
            'web_attempts': web_tried,
            'decision_errors': (
                [s.get('decision_error') for s in steps if s.get('decision_error')]
                + [item.get('reason') for item in self.decision_errors]
            ),
        }


def validate_kb_noise(text: str, entities: list[str]) -> bool:
    """供验收器复用的噪声判定。"""
    return looks_like_kb_noise(text, entities)


def check_scope(*, target: str, year: str, powertrain: str, trims: list[str], text: str) -> list[str]:
    return validate_entity_scope(target=target, year=year, powertrain=powertrain, trims=trims, text=text)
