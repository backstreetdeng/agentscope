"""动力板块研究计划：按目标车/竞品动态生成问题、来源、方法与验收条件。

与既有 `benchmark_questions` 的区别：这里不生成全站统一问题清单，
而是围绕「动力、续航及能耗对标」一个板块，按车型、年款、动力形式、版本裁剪。
"""
from __future__ import annotations

import json
import os
import re
from typing import Any

from utils.benchmark_evidence_pack import detect_powertrain, extract_years

BOARD_KEY = 'powertrain'
BOARD_LABEL = '动力、续航及能耗对标'
COVERAGE_LABEL = '动力与续航'

# 六个可裁剪板块（与 benchmark_research_dag._BOARD_PLAYBOOK 的 key 对齐）。
BOARD_KEYS = ('price', 'size', 'powertrain', 'adas', 'chassis', 'cockpit')

# 板块判定关键词：只用题面里明确出现的范围词，不拿年份/车型名等上下文凑数。
_BOARD_KEYWORDS = {
    'price': ('价格', '售价', '指导价', '起售价', '定价', '版本', '款型',
              '阶梯', '权益', '优惠', '降价', '价差'),
    'size': ('尺寸', '空间', '轴距', '长宽高', '后备厢', '行李厢', '乘坐', '车身'),
    'powertrain': ('动力', '续航', '能耗', '电池', '电耗', '电机',
                   '快充', '充电', '三电', '增程', '插混', '油耗'),
    'adas': ('智驾', '智能驾驶', '辅助驾驶', '激光雷达', '毫米波', '摄像头',
             '算力', 'NOA', '自动驾驶', '传感器'),
    'chassis': ('底盘', '悬架', '悬挂', '制动', '刹车', '转向', '驱动',
                '四驱', '后驱', '空气悬架'),
    'cockpit': ('座舱', '车机', '中控', '屏幕', '语音', '音响', 'HUD', '座椅'),
}
# 可选项标记：题面把某板块写成“可选/顺带/补充”时降级为可选，不排 kb/web。
_OPTIONAL_MARKERS = ('可选', '顺带', '附带', '补充', '次要', '简单看', '稍微')
# 价格意图表达：20万级别 / 20万级 / 20万内 / 20万左右 / 18-25万 / 预算20万。
_PRICE_INTENT_RE = re.compile(
    r'(?:\d+(?:\.\d+)?\s*万\s*(?:级别|级|以内|内|以下|左右|以上))'
    r'|(?:\d+(?:\.\d+)?\s*[-~～至到]\s*\d+(?:\.\d+)?\s*万)'
    r'|(?:预算\s*\d+(?:\.\d+)?\s*万)'
)


def _price_intent_hits(clause: str) -> list[str]:
    return [match.group(0) for match in _PRICE_INTENT_RE.finditer(clause)]


def infer_board_applicability(question: str) -> dict[str, Any]:
    """按题面关键词判定六板块的适用性（纯函数，不调用模型）。

    返回 ``board_applicability``（六键各取 required / optional / not_applicable）、
    ``board_applicability_basis``（每板块命中词与判定理由，供台账核对）与
    ``applicability_warning``。

    判定依据（可复核）：
    - 题面分句命中某板块关键词且未被“可选”类词修饰 → required；
    - 同一分句同时出现“可选/顺带/补充”等 → optional；
    - 未命中任何板块词 → not_applicable（明确裁剪）；
    - 题面完全没有出现任何板块词 → 六项全部 required（保持裁剪前的全量行为，
      同时写 warning 提示人工确认范围）。
    """
    text = str(question or '')
    clauses = [part for part in re.split(r'[，,。；;\n、]', text) if part.strip()]
    matched: dict[str, list[str]] = {key: [] for key in BOARD_KEYS}
    optional: set[str] = set()
    for clause in clauses:
        clause_optional = any(marker in clause for marker in _OPTIONAL_MARKERS)
        for key, words in _BOARD_KEYWORDS.items():
            hits = [word for word in words if word in clause]
            if not hits:
                continue
            for word in hits:
                if word not in matched[key]:
                    matched[key].append(word)
            if clause_optional:
                optional.add(key)
        # 「20万级别 / 20万级 / 20万内 / 20万左右 / 18-25万」等价格表达
        # 不在关键词表里，单独识别，避免价格板块被误判 not_applicable。
        price_hits = _price_intent_hits(clause)
        if price_hits:
            for word in price_hits:
                if word not in matched['price']:
                    matched['price'].append(word)
            if clause_optional:
                optional.add('price')
    any_hit = any(matched[key] for key in BOARD_KEYS)

    applicability: dict[str, str] = {}
    basis: dict[str, dict] = {}
    for key in BOARD_KEYS:
        if not any_hit:
            status = 'required'
            reason = '题面未出现任何板块词，回退为六板块全量研究'
        elif matched[key]:
            status = 'optional' if key in optional else 'required'
            reason = ('题面把该板块标为可选/补充' if status == 'optional'
                      else '题面明确命中该板块范围词')
        else:
            status = 'not_applicable'
            reason = '题面未提及该板块，按不适用跳过取证'
        applicability[key] = status
        basis[key] = {'status': status, 'matched': list(matched[key]), 'reason': reason}

    # 价格命中时同价位对比必然要看尺寸与配置：把未命中的尺寸、智驾、座舱
    # 一并带出为 required，避免只跑动力板块。
    if applicability.get('price') == 'required':
        for key in ('size', 'adas', 'cockpit'):
            if applicability.get(key) == 'not_applicable':
                applicability[key] = 'required'
                basis[key] = {
                    'status': 'required',
                    'matched': ['同价位对比'],
                    'reason': '价格命中带出：同价位对比必查尺寸与配置',
                }

    warning = ''
    if not any_hit and text.strip():
        warning = '题面未命中任何板块词，已回退为六板块全量研究，需人工确认范围'
    elif any_hit and all(status == 'not_applicable' for status in applicability.values()):
        warning = '板块判定异常：题面有板块词但全部判为不适用'
    return {
        'board_applicability': applicability,
        'board_applicability_basis': basis,
        'applicability_warning': warning,
    }

_QUESTION_BLUEPRINT = [
    {
        'id': 'range',
        'text': '{entity} {year}款 各版本 CLTC 续航与电池能量是多少？',
        'metrics': ['续航', '电池'],
        'source': 'miit',
        'method': '款型配置明细（car_id → keyword=纯电续航|电池能量）',
        'acceptance': '至少 2 个版本同时给出 CLTC 续航与电池能量，且年款一致',
    },
    {
        'id': 'consumption',
        'text': '{entity} {year}款 百公里电耗与整备质量是多少？',
        'metrics': ['电耗', '能耗'],
        'source': 'miit',
        'method': '款型配置明细（keyword=百公里耗电量|整备质量）',
        'acceptance': '电耗与整备质量同版本成对出现，允许用整备质量复算电耗',
    },
    {
        'id': 'charge',
        'text': '{entity} {year}款 快充功率多大、30-80% 充电多久、是否支持 800V？',
        'metrics': ['快充', '充电'],
        'source': 'kb',
        'method': '知识库解释 + 联网官方页确认，0 命中改量化问法',
        'acceptance': '给出快充功率或 30-80% 时间，至少一项可溯源',
    },
    {
        'id': 'motor',
        'text': '{entity} {year}款 电机功率、扭矩与驱动形式是什么？',
        'metrics': ['电机', '功率'],
        'source': 'miit',
        'method': '款型配置明细（keyword=电机功率|驱动方式）',
        'acceptance': '至少一款给出功率与驱动形式',
    },
    {
        'id': 'price_versions',
        'text': '{entity} {year}款 各版本指导价与每档差价是多少？有哪些限时权益？',
        'metrics': ['价格', '版本', '权益'],
        'source': 'web',
        'method': '联网检索官方/垂直媒体价格页 + 权益政策页，逐版本核对',
        'acceptance': '至少给出目标车全部在售版本指导价；竞品允许标注「未取得」但不许用快充等无关关键词填充',
    },
    {
        'id': 'adas_threshold',
        'text': '{entity} {year}款 智驾方案与激光雷达起配门槛是什么？芯片算力多少？',
        'metrics': ['智驾', '激光雷达', '算力'],
        'source': 'web',
        'method': '联网检索配置页，按版本列出激光雷达标配/选装与起配价',
        'acceptance': '给出激光雷达起配版本或「全系标配/未搭载」结论',
    },
    {
        'id': 'cockpit_spec',
        'text': '{entity} {year}款 座舱芯片、中控屏尺寸与车机系统是什么？',
        'metrics': ['座舱', '芯片', '屏幕'],
        'source': 'miit',
        'method': '款型配置明细（keyword=中控屏幕|芯片）+ 联网补充车机生态',
        'acceptance': '至少一款给出芯片型号与屏幕尺寸',
    },
]

_EXTRA_EREV = [
    {
        'id': 'erev',
        'text': '{entity} {year}款 纯电续航与馈电油耗分别是多少？',
        'metrics': ['续航', '油耗'],
        'source': 'miit',
        'method': '增程/插混专项：纯电续航 + 馈电油耗',
        'acceptance': '纯电续航与馈电油耗同时给出，且注明工况',
    },
]

_TOOL_CATALOG = [
    'miit_search_models', 'miit_get_model_detail', 'knowledge_search',
    # 联网取证腿：统一检索优先（内部跨引擎降级+熔断），保留旧单引擎作后续轮转。
    # searxng_search 仍在链内；web_reader 仅在配置后挂载。
    'unified_search', 'unified_fetch', 'social_search',
    'searxng_search', 'any_search', 'tavily_search', 'agent_reach_search',
    'web_fetch', 'playwright_scraper', 'firecrawl_scraper', 'web_reader',
]


# —— 其余五个板块的研究问题模板（与 _BOARD_PLAYBOOK 的 key/coverage 对齐）。
# 问题必须贴合本板块的真实覆盖槽位，不能拿动力板块的问题套用：
# 尺寸=长/宽/高/轴距/后备厢/乘坐空间，底盘=悬架/转向/制动，智驾=芯片算力/传感器/功能，
# 座舱=芯片/屏幕/系统/语音，价格=指导价/版本/权益。
_BOARD_PLAN_SPECS: dict[str, dict[str, Any]] = {
    'price': {
        'label': '价格与版本阶梯',
        'coverage': '价格与权益',
        'blueprint': [
            {'id': 'guide_price', 'text': '{entity} {year}款 各版本指导价与价差是多少？',
             'metrics': ['指导价', '版本'], 'source': 'miit',
             'method': '款型配置明细（keyword=指导价）+ 版本阶梯对照',
             'acceptance': '给出至少两个版本指导价，且年款一致'},
            {'id': 'benefit', 'text': '{entity} {year}款 上市权益、终端优惠与金融政策有哪些？',
             'metrics': ['权益', '优惠'], 'source': 'kb',
             'method': '知识库权益解释 + 官方/经销商页联网确认',
             'acceptance': '至少一项权益或优惠可溯源'},
        ],
        'outputs': ['车型级价格带', '款型级指导价阶梯', '权益与优惠清单'],
    },
    'size': {
        'label': '尺寸与空间',
        'coverage': '尺寸',
        'blueprint': [
            {'id': 'body_size', 'text': '{entity} {year}款 车身长度、宽度、高度与轴距是多少？',
             'metrics': ['长度', '宽度', '高度', '轴距'], 'source': 'miit',
             'method': '款型配置明细（keyword=长度|宽度|高度|轴距）',
             'acceptance': '长宽高与轴距同款型成对给出，统一 mm 口径'},
            {'id': 'cargo', 'text': '{entity} {year}款 后备厢容积与乘坐空间表现如何？',
             'metrics': ['后备厢', '乘坐空间'], 'source': 'kb',
             'method': '配置明细（行李厢容积）+ 实测/口碑补乘坐空间',
             'acceptance': '给出后备厢容积或后排乘坐空间的量化描述'},
        ],
        'outputs': ['车型级长宽高/轴距表', '后备厢容积', '乘坐空间实测'],
    },
    'adas': {
        'label': '智驾硬件',
        'coverage': '配置差异',
        'blueprint': [
            {'id': 'adas_chip', 'text': '{entity} {year}款 智驾芯片型号与算力是多少？',
             'metrics': ['智驾芯片', '算力'], 'source': 'kb',
             'method': '配置明细 + 知识库方案拆解 + 官方页确认',
             'acceptance': '给出芯片型号或算力数值，至少一项可溯源'},
            {'id': 'sensors', 'text': '{entity} {year}款 激光雷达、毫米波雷达与摄像头配置如何？',
             'metrics': ['激光雷达', '毫米波', '摄像头'], 'source': 'miit',
             'method': '款型配置明细（keyword=激光雷达|毫米波|摄像头）',
             'acceptance': '传感器数量或有无明确，且年款一致'},
            {'id': 'adas_func', 'text': '{entity} {year}款 支持哪些辅助驾驶功能（NOA/领航/自动泊车）？',
             'metrics': ['辅助驾驶', 'NOA'], 'source': 'kb',
             'method': '知识库功能清单 + 官方配置页确认',
             'acceptance': '至少列出两项可溯源功能'},
        ],
        'outputs': ['智驾芯片与算力', '传感器配置', '辅助驾驶功能清单'],
    },
    'chassis': {
        'label': '底盘与制动',
        'coverage': '底盘',
        'blueprint': [
            {'id': 'suspension', 'text': '{entity} {year}款 前后悬架形式与转向系统是什么？',
             'metrics': ['悬架', '转向'], 'source': 'miit',
             'method': '款型配置明细（keyword=悬架|转向）',
             'acceptance': '前后悬架形式与转向类型明确'},
            {'id': 'brake', 'text': '{entity} {year}款 制动系统类型与百公里刹车距离是多少？',
             'metrics': ['制动'], 'source': 'kb',
             'method': '配置明细（keyword=制动）+ 实测刹车距离',
             'acceptance': '给出制动器类型或刹车距离，至少一项可溯源'},
        ],
        'outputs': ['悬架形式', '制动与刹车距离', '转向系统'],
    },
    'cockpit': {
        'label': '智能座舱',
        'coverage': '配置差异',
        'blueprint': [
            {'id': 'cockpit_chip', 'text': '{entity} {year}款 座舱芯片型号与中控屏尺寸是多少？',
             'metrics': ['座舱芯片', '中控屏'], 'source': 'kb',
             'method': '配置明细（keyword=中控屏幕）+ 知识库芯片拆解',
             'acceptance': '给出芯片型号或中控屏尺寸，至少一项可溯源'},
            {'id': 'os_voice', 'text': '{entity} {year}款 车机系统与语音交互能力如何？',
             'metrics': ['车机系统', '语音'], 'source': 'kb',
             'method': '知识库系统体验 + 官方页确认',
             'acceptance': '车机系统名称与语音能力明确'},
            {'id': 'screens', 'text': '{entity} {year}款 仪表屏、HUD 等屏幕配置有哪些？',
             'metrics': ['仪表屏', 'HUD'], 'source': 'miit',
             'method': '款型配置明细（keyword=仪表|HUD）',
             'acceptance': '屏幕数量或 HUD 有无明确'},
        ],
        'outputs': ['座舱芯片与屏幕', '车机系统与语音', '仪表/HUD 配置'],
    },
}

# ReAct 板块模式开关：dynamic（默认，题面 required 且有计划器即纳入）/
# powertrain（一键退回只跑动力板块，复现裁剪前的旧行为）。
REACT_BOARDS_MODE_ENV = 'BENCHMARK_REACT_BOARDS_MODE'
_MAX_REACT_BOARDS_ENV = 'BENCHMARK_MAX_REACT_BOARDS'


def board_plan_supported(board_key: str) -> bool:
    """该板块是否已有 ReAct 研究计划器（六个板块均已有）。"""
    return str(board_key) in BOARD_KEYS


def plan_board_keys(applicability: dict[str, str] | None) -> list[str]:
    """计划文档覆盖的板块：required + optional；not_applicable 不生成计划。"""

    app = applicability or {}
    return [
        key for key in BOARD_KEYS
        if app.get(key, 'required') in ('required', 'optional')
    ]


def react_boards_for(applicability: dict[str, str] | None) -> set[str]:
    """题面 required 且有计划器的板块才走节点内 ReAct。

    环境变量 BENCHMARK_REACT_BOARDS_MODE=powertrain 可一键退回只跑动力板块。
    """
    app = applicability or {}
    mode = str(os.getenv(REACT_BOARDS_MODE_ENV, 'dynamic') or 'dynamic').strip().lower()
    if mode in ('powertrain', 'legacy', 'powertrain_only'):
        return {'powertrain'} if app.get('powertrain', 'required') == 'required' else set()
    return {
        key for key in BOARD_KEYS
        if app.get(key, 'required') == 'required' and board_plan_supported(key)
    }


def max_react_boards() -> int:
    """并发/纳入 ReAct 的板块数上限；0 表示不额外限制（由节点预算截断）。"""
    try:
        return max(0, int(os.getenv(_MAX_REACT_BOARDS_ENV, '0') or '0'))
    except (TypeError, ValueError):
        return 0


def _slug(text: str) -> str:
    value = re.sub(r'[^A-Za-z0-9\u4e00-\u9fa5]+', '-', str(text or '')).strip('-')
    return value.lower()[:40] or 'target'


def parse_scope(question: str, target: str = '', competitors: list[str] | None = None) -> dict[str, Any]:
    """从问题文本抽取年款、动力形式；缺项保持空，不臆造。"""
    text = str(question or '')
    years = extract_years(text)
    powertrain = detect_powertrain(text)
    return {
        'target': target or '',
        'competitors': [str(item).strip() for item in (competitors or []) if str(item).strip()],
        'year': years[0] if years else '',
        'powertrain': powertrain,
        'trims': [],
    }


def _questions_for(entity: str, year: str, powertrain: str, *, role: str,
                   include_consumption: bool) -> list[dict]:
    items = [item for item in _QUESTION_BLUEPRINT if include_consumption or item['id'] != 'consumption']
    if powertrain in ('增程', '插混'):
        items = items + _EXTRA_EREV
    questions = []
    for item in items:
        question = item['text'].format(entity=entity, year=year or '在售')
        questions.append({
            'id': f'{role}-{item["id"]}-{_slug(entity)}',
            'object': entity,
            'role': role,
            'question': question,
            'metrics': list(item['metrics']),
            'preferred_source': item['source'],
            'method': item['method'],
            'acceptance': item['acceptance'],
        })
    return questions


def build_powertrain_plan(question: str, target: str, competitors: list[str],
                          *, year: str = '', powertrain: str = '',
                          trims: list[str] | None = None) -> dict[str, Any]:
    """纯函数：同一输入稳定输出，不同车型/年款/动力形式生成不同计划。"""
    scope = parse_scope(question, target, competitors)
    applicability = infer_board_applicability(question)
    year = year or scope['year']
    powertrain = powertrain or scope['powertrain']
    trims = [str(item) for item in (trims or scope['trims']) if str(item).strip()]
    entities = [target] + [item for item in competitors if item and item != target]
    objects = [{
        'role': 'target', 'model': target, 'year': year,
        'powertrain': powertrain, 'trims': trims,
    }]
    objects += [{
        'role': 'competitor', 'model': item, 'year': '', 'powertrain': powertrain, 'trims': [],
    } for item in entities[1:]]
    questions: list[dict] = []
    for spec in objects:
        questions += _questions_for(
            spec['model'], spec['year'], spec['powertrain'],
            role=spec['role'], include_consumption=spec['role'] == 'target',
        )
    dependencies = []
    for spec in objects:
        for item in questions:
            if item['object'] != spec['model']:
                continue
            if item['id'].endswith(('-charge-' + _slug(spec['model']),
                                    '-motor-' + _slug(spec['model']),
                                    '-erev-' + _slug(spec['model']))):
                root = next((row['id'] for row in questions
                             if row['object'] == spec['model']
                             and row['id'].endswith('-range-' + _slug(spec['model']))), '')
                if root:
                    dependencies.append({'from': root, 'to': item['id'],
                                         'reason': '先钉款型续航/电池口径，再补充电与电机'})
    return {
        'task_id': f'powertrain-{_slug(target)}',
        'research_domain': BOARD_LABEL,
        'board_key': BOARD_KEY,
        'coverage_label': COVERAGE_LABEL,
        'board_applicability': applicability['board_applicability'],
        'board_applicability_basis': applicability['board_applicability_basis'],
        'applicability_warning': applicability['applicability_warning'],
        'research_objects': objects,
        'research_questions': questions,
        'dependencies': dependencies,
        'available_tools': list(_TOOL_CATALOG),
        'expected_outputs': ['款型级续航/电池表', '电耗与整备质量对位', '补能参数与快充时间', '缺口清单'],
        'acceptance_criteria': [
            '每个已确认竞品至少 1 条续航或电池事实',
            '事实必须带来源、发布日期与回执号',
            '车型/年款/动力形式不一致的信息不得入包',
            '未回答的问题必须进入待验证，不得算覆盖',
        ],
        'execution_limits': {
            'max_calls_per_node': 5,
            'max_seconds_per_node': 90,
            'max_nodes': max(6, min(14, len(questions))),
            'max_empty_streak': 2,
        },
        'scope': {'year': year, 'powertrain': powertrain, 'trims': trims},
    }


def build_board_plan(question: str, target: str, competitors: list[str],
                     *, board_key: str, year: str = '', powertrain: str = '',
                     trims: list[str] | None = None) -> dict[str, Any]:
    """按板块生成 ReAct 研究计划；动力板块保持原有实现，其余板块走本函数。

    纯函数：同一输入稳定输出。问题模板取自各板块真实覆盖槽位，
    工具集沿用板块现有配置（_TOOL_CATALOG）。没有计划器的板块直接报错，
    避免静默套用别的问题模板。
    """
    if board_key == 'powertrain':
        return build_powertrain_plan(
            question, target, competitors, year=year, powertrain=powertrain, trims=trims,
        )
    spec = _BOARD_PLAN_SPECS.get(str(board_key))
    if spec is None:
        raise ValueError(f'无 ReAct 计划器的板块：{board_key}')
    scope = parse_scope(question, target, competitors)
    applicability = infer_board_applicability(question)
    year = year or scope['year']
    powertrain = powertrain or scope['powertrain']
    trims = [str(item) for item in (trims or scope['trims']) if str(item).strip()]
    entities = [target] + [item for item in competitors if item and item != target]
    objects = [{
        'role': 'target', 'model': target, 'year': year,
        'powertrain': powertrain, 'trims': trims,
    }]
    objects += [{
        'role': 'competitor', 'model': item, 'year': '', 'powertrain': powertrain, 'trims': [],
    } for item in entities[1:]]
    questions: list[dict] = []
    for obj in objects:
        for item in spec['blueprint']:
            questions.append({
                'id': f"{obj['role']}-{item['id']}-{_slug(obj['model'])}",
                'object': obj['model'],
                'role': obj['role'],
                'question': item['text'].format(entity=obj['model'], year=obj['year'] or '在售'),
                'metrics': list(item['metrics']),
                'preferred_source': item['source'],
                'method': item['method'],
                'acceptance': item['acceptance'],
            })
    return {
        'task_id': f"{board_key}-{_slug(target)}",
        'research_domain': spec['label'],
        'board_key': board_key,
        'coverage_label': spec['coverage'],
        'board_applicability': applicability['board_applicability'],
        'board_applicability_basis': applicability['board_applicability_basis'],
        'applicability_warning': applicability['applicability_warning'],
        'research_objects': objects,
        'research_questions': questions,
        'dependencies': [],
        'available_tools': list(_TOOL_CATALOG),
        'expected_outputs': list(spec['outputs']),
        'acceptance_criteria': [
            '每个已确认竞品至少 1 条本板块事实',
            '事实必须带来源、发布日期与回执号',
            '车型/年款/动力形式不一致的信息不得入包',
            '未回答的问题必须进入待验证，不得算覆盖',
        ],
        'execution_limits': {
            'max_calls_per_node': 5,
            'max_seconds_per_node': 90,
            'max_nodes': max(4, min(14, len(questions))),
            'max_empty_streak': 2,
        },
        'scope': {'year': year, 'powertrain': powertrain, 'trims': trims},
    }


async def plan_board(config: dict, question: str, target: str,
                     competitors: list[str], board_key: str) -> dict[str, Any]:
    """按板块生成计划：动力板块先用模型识别年款/动力，其余板块纯规则生成。"""
    if board_key == 'powertrain':
        return await plan_powertrain_board(config, question, target, competitors)
    return build_board_plan(question, target, competitors, board_key=board_key)


_PLAN_PROMPT = (
    "你是竞品对标研究规划器。只输出 JSON，不要解释。任务：为「动力、续航及能耗对标」"
    "这一板块识别对象信息。字段："
    '{"target":{"model":"","year":"","powertrain":"纯电|增程|插混|混动|未声明","trims":[]},'
    '"competitors":[{"model":"","year":"","trims":[]}]}。'
    "只填问题中明确出现的车型、年款、动力形式；不确定的字段留空字符串或空数组，禁止臆造。"
)


async def plan_powertrain_board(config: dict, question: str, target: str,
                                competitors: list[str]) -> dict[str, Any]:
    """优先用模型识别年款/动力/版本；模型失败时回退正则解析，不阻断计划生成。"""
    year, powertrain, trims = '', '', []
    try:
        from agentscope.agent import Agent
        from agentscope.message import UserMsg
        from utils.model_factory import build_model
        from utils.model_routing import route_model
        from utils.text import strip_thinking

        agent = Agent(
            name="动力板块规划器",
            system_prompt=_PLAN_PROMPT,
            model=build_model(route_model(config, complex_task=False), max_tokens_override=500),
        )
        reply = await agent.reply(UserMsg(name="业务用户", content=question))
        from utils.harness import record_agent_usage

        record_agent_usage(reply, "板块裁剪")
        match = re.search(r'\{.*\}', strip_thinking(reply.get_text_content()), re.DOTALL)
        if match:
            data = json.loads(match.group(0))
            spec = data.get('target') or {}
            year = str(spec.get('year') or '')
            powertrain = str(spec.get('powertrain') or '')
            trims = [str(item) for item in spec.get('trims') or [] if str(item).strip()]
    except Exception:  # noqa: BLE001 - 规划模型不可用时用规则兜底
        pass
    return build_powertrain_plan(
        question, target, competitors,
        year=year, powertrain=powertrain, trims=trims,
    )
