"""竞品对标 DAG 取证层：DAG 只负责取证，报告仍由 ReAct 链路撰写。

职责边界：
- DAG 规划查什么、调度器执行工具、逐字校验 evidence 并写回执；
- 本模块把 DAG 产出的 evidence / gaps / 台账整理成可注入提示词的上下文；
- 不生成报告正文，避免让不擅长写作的调度器直接产出结论。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from utils.benchmark_research_dag import BenchmarkResearchDAG, benchmark_questions
from utils.benchmark_timeouts import benchmark_timeouts
from utils.model_factory import build_model
from utils.model_routing import route_model
from utils.text import strip_thinking

_TARGET_PROMPT = (
    "从用户问题中提取竞品对标的研究对象。只输出 JSON："
    '{"target":"目标车型（页面当前在库车型之一）","competitors":["竞品车型", "..."]}。'
    "规则：target 只填一个车型名；无法确定时 target 填空字符串；不要臆造车型，不要输出解释。"
)

_JSON_SPLIT = re.compile(r"\{.*\}", re.DOTALL)

# 题面解析防误切：诉求/指标词不是车型。候选名命中任一即剔除；
# 「海狮05的价格权益」这类先剥「的+诉求词」后缀，还原真实车名。
_TOPIC_WORDS = re.compile(
    r"价格|权益|动力|续航|快充|充电|电池|油耗|能耗|配置|空间|销量|口碑|对比|对标|"
    r"平台|驱动|电机|扭矩|功率|底盘|智驾|座舱|版本|区别|差异|优缺点|怎么样|如何|"
    r"哪款|推荐|落地|优惠|保值|行情|重点|分析|总结|诊断")
_LEAD_WORDS = re.compile(
    r"^(?:请|帮我|帮忙|分析|对比|对标|比较|研究|看看|重点看|重点关注|重点|关注|"
    r"包括|以及|还有|顺便|另外|和|与|同|跟)+")
_SCOPE_DESCRIPTOR = re.compile(
    r"(?:的|之)(?:价格|权益|动力|续航|快充|充电|电池|油耗|能耗|配置|空间|销量|口碑|"
    r"版本|区别|差异|优缺点|产品力|替代逻辑|性价比|表现|情况).*$")


def clean_vehicle_candidate(name: str) -> str | None:
    """清洗单个候选车型名；不是车型（诉求短语/指标词）返回 None。"""
    cur = str(name or "").strip()
    cur = _LEAD_WORDS.sub("", cur).strip()
    cur = _SCOPE_DESCRIPTOR.sub("", cur).strip()
    cur = _LEAD_WORDS.sub("", cur).strip()
    if not cur or _TOPIC_WORDS.search(cur):
        return None
    if not (2 <= len(cur) <= 24) or not re.search(r"[\u4e00-\u9fa5A-Za-z0-9]", cur):
        return None
    return cur


def _clean_scope(target: str, competitors: list[str]) -> tuple[str, list[str], list[str]]:
    """清洗 target 与竞品候选，返回 (target, competitors, 剔除记录)。"""
    notes: list[str] = []
    clean_target = _SCOPE_DESCRIPTOR.sub("", str(target or "").strip()).strip()
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in competitors:
        name = clean_vehicle_candidate(item)
        if not name:
            notes.append(str(item).strip())
            continue
        if name in seen:
            continue
        seen.add(name)
        cleaned.append(name)
    return clean_target, cleaned, notes


def _parse_json_object(text: str) -> dict:
    match = _JSON_SPLIT.search(str(text or ""))
    if not match:
        raise ValueError("模型未返回 JSON")
    return json.loads(match.group(0))


def _fallback_entities(question: str) -> tuple[str, list[str]]:
    """模型不可用时的确定性兜底：从问题文本切出候选车型名（含诉求词清洗）。"""
    head = re.split(r"[：:]", question, maxsplit=1)[0]
    parts = re.split(r"(?:\s*(?:对标|对比|vs|VS|与|和)\s*)|[，,、;；/|]+", head)
    names = []
    for part in parts:
        name = re.sub(r"^(?:分析|对标|比较|研究|请|帮我)", "", part.strip()).strip()
        name = re.sub(r"(?:的|之)?(?:替代逻辑|性价比|产品力).*$", "", name).strip()
        name = clean_vehicle_candidate(name) or ""
        if name:
            names.append(name)
    target = names[0] if names else question[:40]
    return target, names[1:]


async def extract_scope(config: dict, question: str) -> tuple[str, list[str], list[str]]:
    """用一次轻量模型调用识别目标车型与竞品；失败时回退到文本切分。

    返回 (target, competitors, scope_notes)：scope_notes 是被防误切清洗
    剔除的候选原文（诉求短语/指标词），供数据边界声明留痕。
    """
    try:
        from agentscope.agent import Agent
        from agentscope.message import UserMsg

        agent = Agent(
            name="竞品对标对象识别",
            system_prompt=_TARGET_PROMPT,
            model=build_model(route_model(config, complex_task=False), max_tokens_override=300),
        )
        reply = await agent.reply(UserMsg(name="业务用户", content=question))
        data = _parse_json_object(strip_thinking(reply.get_text_content()))
        target = str(data.get("target") or "").strip()
        competitors = [str(item).strip() for item in data.get("competitors", []) if str(item).strip()]
        if target:
            return _clean_scope(target, competitors)
    except Exception:  # noqa: BLE001 - 识别失败回退确定性切分，不阻断取证
        pass
    target, competitors = _fallback_entities(question)
    clean_target, cleaned, notes = _clean_scope(target, competitors)
    return (clean_target or target), cleaned, notes


def make_planner(config: dict) -> Callable[[str], Any]:
    """构造 DAG 规划器：每次调用独立 Agent，只回 JSON。"""

    async def planner(prompt: str) -> dict:
        from agentscope.agent import Agent
        from agentscope.message import UserMsg

        agent = Agent(
            name="竞品对标取证调度器",
            system_prompt="你是竞品对标取证 DAG 调度器，只输出 JSON，不输出解释。",
            # 规划器是 DAG 第一环，输出结构化 JSON 且需要多动作/证据；
            # Flash 4096 上限会截断，故规划步骤固定走复杂模型（Pro，8192）。
            model=build_model(route_model(config, complex_task=True), max_tokens_override=8192),
        )
        reply = await agent.reply(UserMsg(name="调度器", content=prompt))
        return _parse_json_object(strip_thinking(reply.get_text_content()))

    return planner


def evidence_context(result: dict) -> str:
    """把 DAG 结果整理为报告阶段可直接消费的上下文（不替代报告撰写）。"""
    target = result.get("target", "")
    competitors = result.get("competitors", [])
    evidence = result.get("evidence", [])
    gaps = result.get("evidence_gaps", [])
    ledger = result.get("ledger", [])
    structured = [item for item in evidence if item.get('source_kind') == 'structured']
    web_items = [item for item in evidence if item.get('source_kind') == 'web']
    lines = [
        "【DAG 取证结果】调度器执行工具并逐字校验回执；本文本不是证据，只有下列证据可用。",
        f"目标车型：{target}；竞品：{'、'.join(competitors) or '未识别'}。",
        f"已验收证据 {len(evidence)} 条（结构化 {len(structured)} / 联网 {len(web_items)}）；"
        "报告引用时必须原样使用证据 ID 与回执号，并区分来源类型：",
    ]
    for item in evidence:
        kind = '联网' if item.get('source_kind') == 'web' else '结构化'
        lines.append(
            f"- {item.get('id')} | 来源类型={kind} | 来源={item.get('source_name')} | "
            f"记录={item.get('url_or_record_id')} | 日期={item.get('published_at')} | "
            f"实体={'、'.join(item.get('entities', []))} | 要点={item.get('summary', '')} | "
            f"摘录={item.get('quote')}"
        )
    zero_hits = [row for row in ledger if row.get("zero_hits")]
    failed = [row for row in ledger if row.get("status") == "failed"]
    if zero_hits:
        lines.append("0 命中查询：" + "；".join(
            f"{row['receipt_id']}({row['tool']})" for row in zero_hits))
    if failed:
        lines.append("失败查询：" + "；".join(
            f"{row['receipt_id']}({row['tool']}): {row.get('error', '')[:80]}" for row in failed))
    if gaps:
        lines.append("未闭环缺口：" + "；".join(str(gap)[:160] for gap in gaps[:12]))
    missing = [str(item) for item in (result.get('coverage_missing') or [])]
    partial = [str(item) for item in (result.get('coverage_partial') or [])]
    soft = [str(item) for item in (result.get('coverage_soft_gaps') or [])]
    if missing or partial or soft:
        lines.append(
            "【数据边界声明｜必须写入报告，且不得据此拦截交付】"
            f"硬约束板块缺口：{'、'.join(missing) or '无'}；"
            f"部分覆盖（有值但证据等级不足）：{'、'.join(partial) or '无'}；"
            f"软约束缺口：{'、'.join(soft) or '无'}。"
            "报告必须逐条写明：缺哪条数据、已试哪些源（知识库/146业务库/联网及各自轮次）、"
            "用了哪些关键词、为什么没拿到，并说明该缺口使结论只能支撑到什么程度；"
            "覆盖不足只影响结论强度与边界声明，不是拦截交付的理由。"
        )
    lines.append(
        "撰写要求：硬参数/价格/口碑结论优先引用上述 DAG-EV-* 证据；DAG 已完成的取证不要重复调用；"
        "引用不到证据的结论只能写入「待核」或「数据缺口」，不得编造。"
    )
    return "\n".join(lines)


_REACT_PROMPT = (
    "你是竞品对标「动力、续航及能耗对标」板块的节点内研究 Agent。"
    "每一轮根据观察决定下一步：只输出 JSON，不要解释。字段："
    '{"thought":"","action":"call_tool|finish|supplement","tool":"","args":{},'
    '"reason":"","facts":[{"claim":"","quote":"","source":"","source_type":"",'
    '"relevance":"有效证据|辅助证据","published_at":"YYYY-MM-DD","data_time":"","metric":"","value":""}],'
    '"inferences":[""],"gaps":[""],"question":""}。'
    "规则：1) 只能调用 allowed_tools；2) facts 的 quote 必须逐字出现在本节点任一 observation 原文中，"
    "不得改写、不得跨来源拼接（来源优先用本次 observation 的回执）；"
    "3) published_at 必须来自原文，缺失就不要输出该 fact；"
    "4) 信息足够或预算将尽就 finish；5) 发现当前节点回答不了、需要专项补证时用 supplement 并写 question；"
    "6) 搜索摘要里若同时含具体数值、单位、主体（车型/款型）与 URL，可作为 source_type=search_summary 的事实，"
    "quote 用摘要原句、source 填该条 URL；抓取正文用原文片段、source_type=web_page；缺 URL 只能记 gaps，不许硬造；"
    "7) 工具参数只能使用 tool_schemas 中列出的字段名，不得臆造 limit/keyword 等未声明字段；"
    "8) published_at 是来源发布日期，data_time 是数据口径时间（如 2027款），两者不得混用；"
    "9) 当 mode=extract 时不要再调用工具，要从本节点全部 observations 中抽取 facts/inferences/gaps"
    "（不要只抽最后一次），action 固定 finish。"
    "10) 当 supplement=true 时，说明该节点是验收打回后的补证：不得重复原查询，"
    "优先换信息源（知识库/官网/公开评测）；仍无证据就把缺口写进 gaps，不要硬凑事实。"
    "11) 当 must_switch_source=true 时，最近一次工具是空结果或本地库连续空：下一轮必须换信息源"
    "（知识库 empty 必须转 any_search / web_fetch 等联网工具；any_search 失败按 switch_targets 轮转到 "
    "tavily_search / agent_reach_search），不得把空回执当作已覆盖或成功；知识库 error/timeout 不得当作 0 命中。"
    "12) 工具参数严格按 tool_schemas 的 type：content_types 是字符串（如 \"web,news\"），不是数组；"
    "缺必填参数或查询词为空的调用会被程序拦下，且不消耗调用预算。"
    "13) 知识库（WeKnora）检索命中的原文 chunk 与其它来源一样参与四级证据评定：能逐字回答问题的可写 relevance=有效证据，"
    "背景/间接的写 relevance=辅助证据，缺日期或口径不明的写进 gaps 作待验证线索；"
    "门户「问资料」「智能体助手」的生成式回答只能作线索导航，不得写成 facts。"
    "14) 联网优先站点与汽车之家、盖世汽车同级：cnevpost.com（英文源）。中文查询词召不回时，"
    "必须补一条英文变体查询，如 \"Leapmotor B10 cnevpost\"（也可写 site:cnevpost.com）。"
    "车型英文名：零跑B10=Leapmotor B10，铂智3X=Toyota bZ3X，海狮05=BYD Sealion 05，"
    "iCAR V23=Chery iCAR V23，钛3=BYD Fang Cheng Bao Tai 3。cnevpost 只补背景、事件与海外口径；"
    "配置参数仍只认工信部与汽车之家。"
)

# 板块级复盘器：只诊断检索过程、产出一次有界补证计划；不得改写任何已有
# 覆盖判定（反思过程不反思结论）。补证走同一验收器重验，不放宽任何阈值。
_REFLECT_PROMPT = (
    "你是竞品对标的板块级复盘器。输入是板块验收结果里未覆盖/部分覆盖的问题、"
    "空槽、已尝试过的检索（工具+查询词+命中数）。任务：诊断每个缺口成因并给出补证计划。"
    "只输出 JSON，不要解释。字段："
    '{"diagnoses":[{"question_id":"","object":"","unfilled_slots":[""],'
    '"cause":"query_mismatch|source_gap|entity_mismatch|conflict_unresolved",'
    '"evidence":"从 attempts 证据推断的成因，≤80字"}],'
    '"repairs":[{"question_id":"","object":"","tool":"","args":{},"reason":"≤60字"}]}。'
    "规则：1) cause 只能四选一：词不对=query_mismatch；该源本就不发布=source_gap；"
    "车型/年款/动力错配=entity_mismatch；多源冲突未裁定=conflict_unresolved；"
    "2) 只有 cause=query_mismatch 的缺口允许进 repairs，其余缺口如实留给数据边界声明；"
    "3) repairs ≤2 条，每条是一次工具调用：tool 必须来自 allowed_tools，"
    "args 严格按 tool_schemas 的字段名与类型，查询词必须与 attempted 里同工具的"
    "已有查询明显不同（换词/换语言/换站点限定，不得原词重试）；"
    "4) 不确定成因时如实写 source_gap 并留空 repairs，不得硬凑补证；"
    "5) 不得改写任何 covered 判定，不得声称缺口已解决。"
)


def make_board_reflector(config: dict) -> Callable[[dict], Any]:
    """板块级复盘器：验收后一次模型诊断调用，只回 JSON。"""

    async def reflect(payload: dict) -> dict:
        from agentscope.agent import Agent
        from agentscope.message import UserMsg

        agent = Agent(
            name="板块级复盘Agent",
            system_prompt=_REFLECT_PROMPT,
            model=build_model(route_model(config, complex_task=False), max_tokens_override=1200),
        )
        reply = await agent.reply(UserMsg(
            name="板块验收缺口", content=json.dumps(payload, ensure_ascii=False)[:24000],
        ))
        return _parse_json_object(strip_thinking(reply.get_text_content()))

    return reflect


def make_react_decider(config: dict) -> Callable[[dict], Any]:
    """节点内 ReAct 决策器：每次决策独立模型调用，只回 JSON。"""

    async def decide(payload: dict) -> dict:
        from agentscope.agent import Agent
        from agentscope.message import UserMsg

        agent = Agent(
            name="动力板块节点研究Agent",
            system_prompt=_REACT_PROMPT,
            model=build_model(route_model(config, complex_task=False), max_tokens_override=1600),
        )
        reply = await agent.reply(UserMsg(
            name="节点观察", content=json.dumps(payload, ensure_ascii=False)[:40000],
        ))
        return _parse_json_object(strip_thinking(reply.get_text_content()))

    return decide


async def run_benchmark_evidence(
    *,
    config: dict,
    question: str,
    tools: list[Any],
    run_id: str,
    path: Path,
    event_sink: Callable[[dict], None] | None = None,
    progress: Callable[[str, int], None] | None = None,
    max_seconds: int | None = None,
    max_nodes: int = 24,
    max_waves: int = 4,
    react_boards: set[str] | None = None,
    board_applicability: dict | None = None,
) -> dict:
    """运行 DAG 取证并返回 evidence、gaps、台账与可直接注入提示词的上下文。"""
    if not tools:
        return {"evidence": [], "evidence_gaps": ["本次未启用任何 DAG 取证数据源"],
                "ledger": [], "target": "", "competitors": [], "context": "",
                "degraded": False, "degradation_reason": ""}
    target, competitors, scope_notes = await extract_scope(config, question)
    questions = benchmark_questions(target, extra_entities=competitors)
    # 板块适用性由题面关键词判定；ReAct 深挖只对 required 板块生效。
    from utils.benchmark_board_plan import infer_board_applicability
    applicability_info = infer_board_applicability(question)
    applicability = dict(board_applicability or applicability_info['board_applicability'])
    if react_boards is None:
        react_boards = ({'powertrain'} if applicability.get('powertrain', 'required') == 'required'
                        else set())
    react_boards = {str(item) for item in react_boards}
    react_plan = {}
    if 'powertrain' in react_boards:
        from utils.benchmark_board_plan import plan_powertrain_board
        react_plan = await plan_powertrain_board(config, question, target, competitors)
    # 超时预算统一走配置：DAG 总时限、单工具、规划器、节点与决策调用。
    timeouts = benchmark_timeouts(config)
    limits = dict(react_plan.get('execution_limits') or {})
    limits['max_seconds_per_node'] = timeouts['react_node_seconds']
    limits['decision_timeout_seconds'] = timeouts['react_decision_seconds']
    limits['decision_retries'] = timeouts['react_decision_retries']
    if react_plan:
        react_plan['execution_limits'] = limits
    from utils.benchmark_ledger import HitLedger, entries_from_tier_scan
    ledger = HitLedger(backend='postgres', run_id=run_id)
    dag = BenchmarkResearchDAG(
        path=path, run_id=run_id, target=target, questions=questions,
        tools=tools, planner=make_planner(config), progress=progress, event_sink=event_sink,
        max_nodes=max(max_nodes, 96), max_waves=max_waves,
        tool_timeout=timeouts['dag_tool_seconds'],
        model_timeout=timeouts['dag_planner_seconds'],
        max_seconds=int(max_seconds) if max_seconds else timeouts['dag_seconds'], require_board_coverage=True,
        board_plan=True,
        react_boards=react_boards, react_question_text=question,
        react_decider_factory=(lambda: make_react_decider(config)) if react_boards else None,
        board_reflector_factory=(lambda: make_board_reflector(config)) if react_boards else None,
        hit_ledger=ledger,
        react_plan=react_plan,
        board_applicability=applicability,
        board_applicability_basis=applicability_info['board_applicability_basis'],
        applicability_warning=applicability_info['applicability_warning'],
        tiered_scan=True,
    )
    result = await dag.run()
    # DAG 阶段完成回写：清 resume、记录 completed_stages、状态转 running。
    # 独立脚本没有 run-state 时该调用自动跳过。
    from utils.benchmark_timeouts import mark_stage_completed_file
    mark_stage_completed_file(
        Path(path).parent.parent / "run-state.json", stage="dag", status="running",
    )
    result["target"] = target
    result["competitors"] = competitors
    if scope_notes:
        result["scope_notes"] = scope_notes
        result["evidence_gaps"] = [
            "题面解析剔除疑似非车型短语（防误切清洗，未参与取证）：" + "、".join(scope_notes)
        ] + list(result.get("evidence_gaps") or [])
    result["context"] = evidence_context(result)
    # 跨 run 学习：本次 run 的「实体×工具×查询」命中情况落台账；失败不拦取证。
    try:
        entries = entries_from_tier_scan(dag.state)
        if entries and ledger.backend == "postgres":
            ledger.ensure_schema()
        if entries:
            result["ledger_recorded"] = ledger.record(entries, run_id=run_id)
        else:
            result["ledger_recorded"] = 0
    except Exception as exc:  # noqa: BLE001 - 台账只增益不阻断
        result["ledger_recorded"] = 0
        result["evidence_gaps"] = list(result.get("evidence_gaps") or []) + [
            f"命中台账写入失败（不影响取证）：{type(exc).__name__}: {str(exc)[:120]}"]
    finally:
        ledger.close()
    result["reflections"] = dict(dag.state.get("reflections") or {})
    result["planner_model"] = route_model(config, complex_task=True)["active_provider"]
    result["planner_max_tokens"] = 8192
    return result
