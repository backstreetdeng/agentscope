"""竞品对标 DAG 取证层：DAG 只负责取证，报告仍由 ReAct 链路撰写。

职责边界：
- DAG 规划查什么、调度器执行工具、逐字校验 evidence 并写回执；
- 本模块把 DAG 产出的 evidence / gaps / 台账整理成可注入提示词的上下文；
- 不生成报告正文，避免让不擅长写作的调度器直接产出结论。
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any, Callable

from utils.benchmark_research_dag import (
    BOARD_PLAN_MAX_NODES, BenchmarkResearchDAG, benchmark_questions,
)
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


def _compact_entity(text: str) -> str:
    return re.sub(r"[\s\-_/·（）()【】\[\]，,。.;；:：]+", "", str(text or "")).upper()


_BRAND_TOKENS = (
    "广汽埃安", "埃安", "AION", "广汽", "传祺", "零跑", "LEAPMOTOR", "深蓝", "DEEPAL",
    "小鹏", "XPENG", "理想", "LIAUTO", "问界", "AITO", "蔚来", "NIO", "乐道", "ONVO",
    "极氪", "ZEEKR", "岚图", "VOYAH", "阿维塔", "AVATR", "智己", "IM", "奇瑞", "CHERY",
    "风云", "吉利", "GEELY", "银河", "GALAXY", "长城", "哈弗", "HAVAL", "坦克", "TANK",
    "魏牌", "WEY", "比亚迪", "BYD", "腾势", "DENZA", "方程豹", "FANGCHENGBAO",
    "昊铂", "HYPTEC", "东风", "奕派", "星途", "EXEED", "捷途", "JETOUR", "领克", "LYNK",
    "小米", "XIAOMI", "特斯拉", "TESLA", "大众", "VOLKSWAGEN", "丰田", "TOYOTA",
    "本田", "HONDA", "日产", "NISSAN", "别克", "BUICK", "奥迪", "AUDI", "宝马", "BMW",
    "奔驰", "BENZ", "荣威", "ROEWE", "名爵", "MG", "五菱", "WULING", "宝骏", "BAOJUN",
)


def _entity_core(text: str) -> str:
    compact = _compact_entity(text)
    for brand in sorted(_BRAND_TOKENS, key=len, reverse=True):
        compact = compact.replace(_compact_entity(brand), "")
    return compact


def _target_supported_by_question(target: str, question: str) -> bool:
    """防止模型把「埃安 Ray7」识别成同品牌在库车型（如 AION RT）。

    目标车全名或去掉品牌后的车型核心词必须出现在原问题里；否则视为模型
    臆测的替代车型，退回确定性文本切分，绝不拿别的车顶替。
    """

    target_compact = _compact_entity(target)
    question_compact = _compact_entity(question)
    if not target_compact:
        return False
    if target_compact in question_compact:
        return True
    core = _entity_core(target)
    return bool(core and len(core) >= 2 and core in question_compact)


def _fallback_entities(question: str) -> tuple[str, list[str]]:
    """模型不可用时的确定性兜底：从问题文本切出候选车型名（含诉求词清洗）。"""
    head = re.split(r"[：:]", question, maxsplit=1)[0]
    parts = re.split(r"(?:\s*(?:对标|对比|vs|VS|与|和)\s*)|[，,、;；/|]+", head)
    names = []
    for part in parts:
        name = re.sub(r"^(?:分析|对标|比较|研究|请|帮我)", "", part.strip()).strip()
        name = re.sub(r"(?:的|之)?(?:替代逻辑|性价比|产品力).*$", "", name).strip()
        name = re.sub(r"(?:竞品|对标|对比|分析|研究)+$", "", name).strip()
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
        from utils.harness import record_agent_usage

        record_agent_usage(reply, "题面解析")
        data = _parse_json_object(strip_thinking(reply.get_text_content()))
        target = str(data.get("target") or "").strip()
        competitors = [str(item).strip() for item in data.get("competitors", []) if str(item).strip()]
        if target and _target_supported_by_question(target, question):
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
            # 规划器是 DAG 第一环，输出结构化 JSON；默认 Flash（8192 输出额度防截断），
            # 仅当 model_routing.allow_complex_upgrade=true 时升级 Pro。
            model=build_model(route_model(config, complex_task=True), max_tokens_override=8192),
        )
        reply = await agent.reply(UserMsg(name="调度器", content=prompt))
        from utils.harness import record_agent_usage

        record_agent_usage(reply, "DAG建图冻结")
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
    ]
    recommendation = result.get("competitor_recommendation") or {}
    if recommendation:
        try:
            from utils.benchmark_pool import format_recommendation_text
            lines.append(format_recommendation_text(recommendation))
        except Exception:  # noqa: BLE001 - 竞品建议是增量信息，格式化失败不阻断
            pass
    lines.extend([
        f"已验收证据 {len(evidence)} 条（结构化 {len(structured)} / 联网 {len(web_items)}）；"
        "报告引用时必须原样使用证据 ID 与回执号，并区分来源类型：",
    ])
    budget_gaps = result.get("budget_gaps") or []
    if budget_gaps:
        lines.append("【取证完成度｜预算耗尽，不得写成库内无数据】")
        for item in budget_gaps:
            budget = item.get("budget") or {}
            lines.append(
                f"- {item.get('label') or item.get('board')}：{item.get('text')}；"
                f"预算={budget.get('allocated_seconds')}s（{budget.get('formula') or '动态分配'}）"
            )
        lines.append("报告必须把这些板块写成「取证未完成·预算耗尽（已跑 X/Y 节点）」，不得只写 coverage=false。")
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


# 指标名→矩阵维度。必须按关键词长度倒序匹配，否则「芯片总算力」会先命中
# 「芯片」被误判成座舱芯片；「百公里耗电量」也不含连续的「电耗」。
_DIMENSION_RULES = tuple(sorted((
    ("轴距", "轴距"),
    ("长度", "车长"), ("车长", "车长"),
    ("宽度", "车宽"), ("车宽", "车宽"),
    ("高度", "车高"), ("车高", "车高"),
    ("悬架", "悬架形式"),
    ("续航", "CLTC纯电续航"),
    ("电池能量", "电池能量"), ("电池容量", "电池能量"),
    ("电机功率", "电机功率"), ("最大功率", "电机功率"),
    ("百公里电耗", "百公里电耗"), ("电耗", "百公里电耗"), ("耗电", "百公里电耗"),
    ("指导价", "指导价"), ("价格", "指导价"),
    ("销量", "月销量"), ("口碑", "口碑"),
    ("座舱芯片", "座舱芯片"),
    ("芯片总算力", "芯片总算力"), ("芯片", "座舱芯片"),
    ("中控屏", "中控屏"), ("屏幕", "中控屏"),
    ("车机系统", "车机系统"), ("智能座舱", "车机系统"), ("操作系统", "车机系统"),
    ("辅助驾驶系统", "辅助驾驶系统"), ("辅助驾驶等级", "辅助驾驶系统"),
    ("智驾系统", "辅助驾驶系统"), ("NOA", "辅助驾驶系统"),
    ("算力", "芯片总算力"),
    ("毫米波", "毫米波雷达"),
    ("摄像头", "摄像头数量"),
    ("激光雷达", "激光雷达"),
    ("质保", "整车质保"),
    ("政策", "政策事件"),
    ("整备质量", "整备质量"),
    ("加速", "零百加速"),
    ("制动", "制动距离"), ("刹车", "制动距离"),
), key=lambda item: len(item[0]), reverse=True))


def _metric_dimension(text: Any) -> str:
    """从指标名/摘要/摘录中推导单个矩阵维度；组合指标返回空串。"""
    value = str(text or "").strip()
    if not value or "、" in value:
        return ""
    for keyword, dimension in _DIMENSION_RULES:
        if keyword in value:
            return dimension
    return ""


def _evidence_fact_index(result: dict) -> tuple[dict, dict]:
    """从 evidence_packs 建 (车型, 摘录)/(车型, claim) → fact 的索引。

    DAG evidence 自身常常没有 dimension 字段；回执节点里的 fact 带 metric、
    claim 和 quote，是比 source_name 更可靠的维度来源。
    """
    by_quote: dict[tuple[str, str], dict] = {}
    by_claim: dict[tuple[str, str], dict] = {}
    for pack in (result.get("evidence_packs") or {}).values():
        if not isinstance(pack, dict):
            continue
        model = str(pack.get("research_object") or "").strip()
        if not model:
            continue
        for fact in pack.get("facts") or []:
            if not isinstance(fact, dict):
                continue
            quote = str(fact.get("quote") or "").strip()
            claim = str(fact.get("claim") or "").strip()
            if quote:
                by_quote.setdefault((model, quote), fact)
            if claim:
                by_claim.setdefault((model, claim), fact)
    return by_quote, by_claim


def _evidence_model(item: dict) -> str:
    entities = [str(x).strip() for x in (item.get("entities") or []) if str(x).strip()]
    return entities[0] if entities else ""


def _evidence_dimension(item: dict, by_quote: dict, by_claim: dict) -> str:
    """推导证据所属维度：显式 dimension → 回执 fact.metric → claim/quote。"""
    explicit = _metric_dimension(item.get("dimension"))
    if explicit:
        return explicit
    model = _evidence_model(item)
    quote = str(item.get("quote") or "").strip()
    claim = str(item.get("summary") or "").strip()
    fact = by_quote.get((model, quote)) or by_claim.get((model, claim)) or {}
    for value in (fact.get("metric"), fact.get("claim"), fact.get("quote"),
                  item.get("metric"), item.get("summary"), item.get("quote")):
        dimension = _metric_dimension(value)
        if dimension:
            return dimension
    return ""


def _has_number(item: dict) -> bool:
    text = " ".join(str(item.get(key) or "") for key in ("value", "summary", "quote", "note"))
    return bool(re.search(r"\d", text))


def _has_basis(item: dict) -> bool:
    text = " ".join(str(item.get(key) or "") for key in ("measure_basis", "note", "summary"))
    return bool(item.get("measure_basis")) or "口径" in text


def _digest_rank(item: dict, target: str) -> tuple:
    grade = str(item.get("grade") or "").upper()
    return (
        1 if _has_number(item) else 0,
        1 if item.get("source_kind") == "structured" else 0,
        1 if _has_basis(item) else 0,
        1 if target and target in [str(x) for x in (item.get("entities") or [])] else 0,
        {"A": 3, "B": 2, "C": 1}.get(grade, 0),
    )


def _digest_line(item: dict) -> str:
    kind = "联网" if item.get("source_kind") == "web" else "结构化"
    return (
        f"- {item.get('id')} | {kind} | {item.get('source_name')} | "
        f"{item.get('url_or_record_id')} | {item.get('published_at')} | "
        f"实体={'、'.join(str(x) for x in (item.get('entities') or []))} | "
        f"要点={str(item.get('summary') or '')[:180]}"
    )


def digest_plan(
    result: dict,
    *,
    max_items: int = 120,
    max_chars: int = 24000,
    reserve_chars: int = 0,
) -> dict:
    """按「格保底→维保底→格轮转」选证据，并返回预算与覆盖统计。

    关键点：分桶键必须是 (车型, 维度)，维度从 evidence_packs 的 fact.metric
    推导；不能退化成按 source_name 分桶，否则 878 条 MIIT 证据会全落一桶。
    """
    target = str(result.get("target") or "")
    competitors = [str(x) for x in (result.get("competitors") or [])]
    evidence = [item for item in (result.get("evidence") or []) if isinstance(item, dict)]
    structured = [item for item in evidence if item.get("source_kind") == "structured"]
    web_items = [item for item in evidence if item.get("source_kind") == "web"]
    lines = [
        "【DAG 取证摘要｜单次调用预算受限，完整证据见落盘台账】",
        f"目标车型：{target}；竞品：{'、'.join(competitors) or '未识别'}。",
        f"已验收证据 {len(evidence)} 条（结构化 {len(structured)} / 联网 {len(web_items)}）；"
        "下列按「每格至少 1 条、每维至少 2 条」保底后再按格轮转，引用时必须原样使用证据 ID，"
        "未列出的数字不得编造；完整矩阵由确定性装配引用全量证据。",
    ]
    recommendation = result.get("competitor_recommendation") or {}
    if recommendation:
        try:
            from utils.benchmark_pool import format_recommendation_text
            lines.append(format_recommendation_text(recommendation))
        except Exception:  # noqa: BLE001 - 摘要格式化失败不阻断
            pass

    by_quote, by_claim = _evidence_fact_index(result)
    cell_buckets: dict[tuple[str, str], list[dict]] = {}
    unclassified: list[dict] = []
    for item in evidence:
        model = _evidence_model(item)
        dimension = _evidence_dimension(item, by_quote, by_claim)
        if model and dimension:
            cell_buckets.setdefault((model, dimension), []).append(item)
        else:
            unclassified.append(item)
    cell_keys = sorted(cell_buckets)
    for key in cell_keys:
        cell_buckets[key].sort(key=lambda item: _digest_rank(item, target), reverse=True)
    unclassified.sort(key=lambda item: _digest_rank(item, target), reverse=True)

    line_budget = max(500, int(max_chars) - max(0, int(reserve_chars)))
    selected: list[dict] = []
    selected_ids: set[int] = set()
    used_chars = len("\n".join(lines))
    budget_stop = ""
    char_blocked = False
    cell_floor_unmet: list[str] = []

    def add(item: dict) -> str:
        nonlocal used_chars, char_blocked
        if len(selected) >= max_items:
            return "items"
        line = _digest_line(item)
        if used_chars + 1 + len(line) > line_budget:
            char_blocked = True
            return "chars"
        lines.append(line)
        selected.append(item)
        selected_ids.add(id(item))
        used_chars += 1 + len(line)
        return ""

    # 1) 每格保底 1 条；某条太长放不下时继续试同格下一条。
    for key in cell_keys:
        placed = False
        for item in cell_buckets[key]:
            if id(item) in selected_ids:
                continue
            outcome = add(item)
            if not outcome:
                placed = True
                break
            if outcome == "items":
                budget_stop = "items"
                break
        if not placed:
            cell_floor_unmet.append(f"{key[1]}@{key[0]}")
        if budget_stop:
            break

    # 2) 每维保底 2 条（单格维靠同格第 2 条补齐）；证据本身不足的记为数据缺口。
    selected_by_dim: dict[str, int] = {}
    for item in selected:
        dim = _evidence_dimension(item, by_quote, by_claim)
        selected_by_dim[dim] = selected_by_dim.get(dim, 0) + 1
    dim_floor_short: list[dict] = []
    if not budget_stop:
        for dimension in sorted({key[1] for key in cell_keys}):
            while selected_by_dim.get(dimension, 0) < 2:
                candidate = next(
                    (item for key in cell_keys if key[1] == dimension
                     for item in cell_buckets[key] if id(item) not in selected_ids),
                    None,
                )
                if candidate is None:
                    available = sum(len(cell_buckets[key]) for key in cell_keys
                                    if key[1] == dimension)
                    dim_floor_short.append({
                        "dimension": dimension,
                        "selected": selected_by_dim.get(dimension, 0),
                        "available": available,
                        "reason": "证据不足" if available < 2 else "字符预算不足",
                    })
                    break
                outcome = add(candidate)
                if outcome == "items":
                    budget_stop = "items"
                    break
                if outcome == "chars":
                    break
                selected_by_dim[dimension] = selected_by_dim.get(dimension, 0) + 1
            if budget_stop:
                break

    # 3) 剩余预算按格轮转，避免证据多的格独占总预算。
    if not budget_stop:
        cursors = {key: 0 for key in cell_keys}
        while True:
            progressed = False
            for key in cell_keys:
                bucket = cell_buckets[key]
                index = cursors[key]
                while index < len(bucket):
                    item = bucket[index]
                    index += 1
                    if id(item) in selected_ids:
                        continue
                    outcome = add(item)
                    if outcome == "items":
                        budget_stop = "items"
                        break
                    if not outcome:
                        progressed = True
                        break
                cursors[key] = index
                if budget_stop:
                    break
            if budget_stop or not progressed:
                break

    # 4) 未分类证据只在格预算还有余量时补充，不参与格覆盖统计。
    if not budget_stop:
        for item in unclassified:
            if id(item) in selected_ids:
                continue
            outcome = add(item)
            if outcome == "items":
                budget_stop = "items"
                break
            if outcome == "chars":
                break

    covered_keys = {key for key in cell_keys
                    if any(id(item) in selected_ids for item in cell_buckets[key])}
    uncovered_keys = [key for key in cell_keys if key not in covered_keys]
    uncovered_cells = [f"{key[1]}@{key[0]}" for key in uncovered_keys]
    uncovered_dimensions = sorted({key[1] for key in uncovered_keys})
    if not budget_stop:
        budget_stop = "chars" if char_blocked else "exhausted"
    stats = {
        "max_items": int(max_items),
        "max_chars": int(max_chars),
        "reserve_chars": int(reserve_chars),
        "line_budget": line_budget,
        "selected_items": len(selected),
        "used_chars": used_chars,
        "unused_items": max(0, int(max_items) - len(selected)),
        "unused_chars": max(0, line_budget - used_chars),
        "budget_stop": budget_stop,
        "budget_stop_reason": {
            "items": "条数上限先用满",
            "chars": "字符上限先用满",
            "exhausted": "候选证据已全部选中或剩余单条超预算",
        }.get(budget_stop, budget_stop),
        "eligible_cells": [f"{key[1]}@{key[0]}" for key in cell_keys],
        "covered_cells": [f"{key[1]}@{key[0]}" for key in cell_keys if key in covered_keys],
        "uncovered_cells": uncovered_cells,
        "uncovered_dimensions": uncovered_dimensions,
        "cell_floor_unmet": cell_floor_unmet,
        "dim_floor_short": dim_floor_short,
        "unclassified_evidence": len(unclassified),
        "classified_evidence": len(evidence) - len(unclassified),
    }
    return {"selected": selected, "lines": lines, "stats": stats}


def digest_evidence(
    result: dict,
    *,
    max_items: int = 120,
    max_chars: int = 24000,
    reserve_chars: int = 0,
) -> tuple[list[dict], list[str]]:
    """按摘要预算挑选证据，返回 (被选证据, 提示行)。"""
    plan = digest_plan(
        result, max_items=max_items, max_chars=max_chars, reserve_chars=reserve_chars)
    return plan["selected"], plan["lines"]


def evidence_digest(
    result: dict,
    *,
    max_items: int = 120,
    max_chars: int = 24000,
) -> str:
    """报告阶段单次调用用的证据摘要（控制上下文，不替代全量装配）。

    全量证据仍写入 benchmark-dag.json / 矩阵，由确定性装配消费；这里按
    「每格至少 1 条、每维至少 2 条」保底后轮转，避免 900+ 条证据整包进模型。
    2026-12-07 实测：906 条证据的完整上下文 159,448 字符（约 10.6 万 token），
    报告第 16 轮 input 124,033 + max_tokens 8,192 超过 128k 上限触发 400。
    """
    # 预留尾部预算/覆盖声明的空间，避免提示词在截断时丢掉边界说明。
    plan = digest_plan(
        result, max_items=max_items, max_chars=max_chars, reserve_chars=600)
    selected, lines, stats = plan["selected"], plan["lines"], plan["stats"]
    evidence = [item for item in (result.get("evidence") or []) if isinstance(item, dict)]
    remaining = len(evidence) - len(selected)
    if remaining > 0:
        lines.append(f"……其余 {remaining} 条证据未在摘要中展开，仅由确定性装配引用。")
    lines.append(
        f"摘要预算：选中 {len(selected)}/{max_items} 条，使用 {stats['used_chars']}/{stats['line_budget']} 字符；"
        f"未用满原因={stats['budget_stop_reason']}；"
        f"有证据格 {len(stats['covered_cells'])}/{len(stats['eligible_cells'])} 已覆盖。"
    )
    if stats["uncovered_dimensions"]:
        lines.append(
            "【摘要覆盖边界】本章摘要未覆盖以下维度："
            + "、".join(stats["uncovered_dimensions"])
            + "；报告正文必须在对应章节标注「本章摘要未覆盖 X 维度，依据见矩阵」，不得静默省略。"
        )
    if stats["dim_floor_short"]:
        data_gaps = [row["dimension"] for row in stats["dim_floor_short"]
                     if row.get("reason") == "证据不足"]
        if data_gaps:
            lines.append(
                "【数据缺口】以下维度证据本身不足 2 条，按数据缺口处理，不计抽样缺口："
                + "、".join(data_gaps)
            )
    gaps = result.get("evidence_gaps") or result.get("gaps") or []
    if gaps:
        lines.append("未闭环缺口：" + "；".join(str(gap)[:160] for gap in gaps[:12]))
    missing = [str(x) for x in (result.get("coverage_missing") or [])]
    partial = [str(x) for x in (result.get("coverage_partial") or [])]
    if missing or partial:
        lines.append(
            "覆盖边界：硬缺口=" + ("、".join(missing) or "无")
            + "；部分覆盖=" + ("、".join(partial) or "无")
        )
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[:max_chars] + "\n……摘要已按单次调用上限截断。"
    return text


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
        from utils.harness import record_agent_usage

        record_agent_usage(reply, "板块复盘reflection")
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
        from utils.harness import record_agent_usage

        record_agent_usage(reply, "节点内ReAct")
        return _parse_json_object(strip_thinking(reply.get_text_content()))

    return decide


def bind_search_task(run_id: str) -> bool:
    """把本 run 的付费检索额度归到 run_id。

    search_layer 对 DeepSeek Search / EveryInfra 按任务 30 次硬上限计数；
    不绑定就会落到 ``adhoc-YYYYMMDD`` 共享桶，多个 run 互相吃额度。
    """

    try:
        from tools.search_layer import set_search_task_id

        set_search_task_id(run_id)
        return True
    except Exception:  # noqa: BLE001 - 额度归账失败不阻断取证
        return False


def _plan_target_document(pool_resolution: dict[str, Any] | None,
                          plan_target: str) -> dict[str, Any]:
    """把竞品池解析结果转成计划审核用的目标车型快照。"""
    info = dict((pool_resolution or {}).get('target') or {})
    locked = bool(info.get('locked'))
    series = str(info.get('series') or '')
    return {
        'name': str(plan_target or info.get('input') or ''),
        'locked': locked,
        'series': series,
        'car_id': str(info.get('car_id') or ''),
        'unique': bool(locked and series),
        'reason': str(info.get('reason') or info.get('input') or ''),
    }


def _remember_usage(usage: dict[str, int] | None, snapshot: dict) -> None:
    if usage is None or not snapshot:
        return
    total = int(snapshot.get("total_tokens") or 0)
    if total >= int(usage.get("total_tokens") or 0):
        usage["input_tokens"] = int(snapshot.get("input_tokens") or 0)
        usage["output_tokens"] = int(snapshot.get("output_tokens") or 0)
        usage["total_tokens"] = total
        usage["model_calls"] = int(snapshot.get("model_calls") or 0)


def _call_reserve(args: tuple, max_output_tokens: int) -> int:
    """单次调用的最大可能消耗：提示词按 1 字符/token 保守上界 + 输出硬上限。

    不用分词器，1:1 是最保守的字符- token 映射（中英混合也不会低估），
    宁可少放行几次调用，也保证任何一轮都不越预算。
    """

    head = args[0] if args else None
    if isinstance(head, str):
        chars = len(head)
    else:
        try:
            chars = len(json.dumps(head, ensure_ascii=False))
        except (TypeError, ValueError):
            chars = 0
    return chars + max(0, int(max_output_tokens or 0))


def _token_guard(callable_factory: Callable[[], Any], token_budget: int | None,
                 usage: dict[str, int] | None = None,
                 max_output_tokens: int = 0) -> Callable[[], Any]:
    """给规划/决策/复盘包一层 token 上限：调用前先预留本次最大可能消耗。

    记账分两口径：``guard_reserved_tokens`` 是按字符 1:1 估算并加 2% 安全边际的
    预留量，只用于“下一次调用是否放行”；``actual_tokens`` 是接口 usage 的实际
    消耗，严格验收只看它。两者不能互相代替。
    """
    if not token_budget:
        return callable_factory
    tracker = usage if usage is not None else {}

    def guarded_factory() -> Any:
        inner = callable_factory()
        if not callable(inner):
            return inner

        async def guarded(*args: Any, **kwargs: Any) -> Any:
            from utils.harness import get_active_harness

            harness = get_active_harness()
            snapshot = (harness.summary([]) or {}) if harness is not None else {}
            _remember_usage(usage, snapshot)
            actual = int(snapshot.get("total_tokens") or 0)
            # 预留从“已发生实际消耗”和“历史预留”中取较大者起算，避免外部
            # 已有花费被绕过；严格验收仍只看 actual_tokens。
            reserved = max(int(tracker.get("guard_reserved_tokens") or 0), actual)
            reserve = int(_call_reserve(args, max_output_tokens) * 1.02)
            if reserved + reserve > int(token_budget):
                tracker["guard_reserved_tokens"] = reserved
                tracker["actual_tokens"] = actual
                raise RuntimeError(
                    f"benchmark token budget would be exceeded "
                    f"(guard_reserved={reserved}+{reserve}>{token_budget}, "
                    f"actual={actual})")
            tracker["guard_reserved_tokens"] = reserved + reserve
            tracker["actual_tokens"] = actual
            out = await inner(*args, **kwargs)
            harness = get_active_harness()
            if harness is not None:
                snapshot = harness.summary([]) or {}
                _remember_usage(usage, snapshot)
                tracker["actual_tokens"] = int(snapshot.get("total_tokens") or actual)
            return out

        return guarded

    return guarded_factory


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
    budget_gate: Any | None = None,
    closing_reserve_seconds: int = 0,
    board_filter: set[str] | None = None,
    token_budget: int | None = None,
) -> dict:
    """运行 DAG 取证并返回 evidence、gaps、台账与可直接注入提示词的上下文。"""
    bind_search_task(run_id)
    if not tools:
        return {"evidence": [], "evidence_gaps": ["本次未启用任何 DAG 取证数据源"],
                "ledger": [], "target": "", "competitors": [], "context": "",
                "degraded": False, "degradation_reason": ""}
    target, competitors, scope_notes = await extract_scope(config, question)
    # 先把目标车和竞品池放到库内解析/打分：后续问题清单、板块计划、DAG 都只
    # 使用锁定后的车系名，避免整串「零跑 D19 增程 400 尊享版」0 命中。
    pool_resolution: dict[str, Any] = {}
    plan_target, plan_competitors = target, competitors
    try:
        from utils.benchmark_pool import build_pool_from_library
        pool_resolution = await asyncio.to_thread(
            build_pool_from_library, question, target, competitors,
        )
        target_info = dict(pool_resolution.get('target') or {})
        selected = [str(item.get('name')) for item in (pool_resolution.get('selected') or []) if item.get('name')]
        if target_info.get('locked'):
            plan_target = str(target_info.get('series') or target)
            if selected:
                plan_competitors = selected
    except Exception as exc:  # noqa: BLE001 - 库不可达时保留原抽取结果，不阻断既有链路
        pool_resolution = {
            'schema_version': 1,
            'question': question,
            'target': {'input': target, 'locked': False, 'reason': f'竞品池解析失败：{type(exc).__name__}'},
            'status': 'pool_error',
            'message': f'竞品池解析失败：{type(exc).__name__}',
            'selected': [], 'qualified': [], 'evaluated': [], 'price_band': None,
        }
    questions = benchmark_questions(plan_target, extra_entities=plan_competitors)
    # 板块适用性由题面关键词判定；ReAct 深挖只对 required 且有计划器的板块生效。
    from utils.benchmark_board_plan import (
        infer_board_applicability, plan_board, plan_board_keys, react_boards_for,
    )
    applicability_info = infer_board_applicability(question)
    applicability = dict(board_applicability or applicability_info['board_applicability'])
    if board_filter:
        # 单板块模式：只有目标板块保留 required，其余板块不排计划、不建节点。
        applicability = {
            key: ('required' if key in board_filter else 'not_applicable')
            for key in applicability
        }
        react_boards = {item for item in (react_boards or set()) if item in board_filter}
    from utils.harness import touch_stage

    touch_stage("板块裁剪")
    if react_boards is None:
        # 默认动态：required 且已有计划器的板块都纳入；环境变量可退回只跑动力板块。
        react_boards = react_boards_for(applicability)
    react_boards = {str(item) for item in react_boards}
    # 超时预算统一走配置：DAG 总时限、单工具、规划器、节点与决策调用。
    timeouts = benchmark_timeouts(config)
    limits = {
        'max_seconds_per_node': timeouts['react_node_seconds'],
        'decision_timeout_seconds': timeouts['react_decision_seconds'],
        'decision_retries': timeouts['react_decision_retries'],
    }
    # 每板块一份计划：不同板块问题模板不同，不能共用动力板块计划。
    # 计划文档要覆盖 required + optional 全部适用板块；optional 板块不跑 ReAct，
    # 但缺计划会被计划门禁判 board_plan_missing，把整轮挡在门外。
    plan_boards = plan_board_keys(applicability)
    react_plans: dict[str, dict] = {}
    for board_key in plan_boards:
        plan = await plan_board(config, question, plan_target, plan_competitors, board_key)
        plan_limits = {**dict(plan.get('execution_limits') or {}), **limits}
        plan['execution_limits'] = plan_limits
        react_plans[board_key] = plan
    # 计划审核与冻结：确定性检查，未通过不出图、不进入 DAG 执行。
    from utils.benchmark_plan_gate import (
        PlanGateError, PLAN_FILENAME, build_plan_document, freeze_plan,
    )
    plan_document = build_plan_document(
        run_id=run_id,
        question=question,
        target=_plan_target_document(pool_resolution, plan_target),
        competitors=plan_competitors,
        board_applicability=applicability,
        board_applicability_basis=applicability_info['board_applicability_basis'],
        boards=react_plans,
        questions=questions,
    )
    try:
        frozen_plan = freeze_plan(
            plan_document, Path(path).parent / PLAN_FILENAME,
            who='run_benchmark_evidence',
        )
    except PlanGateError as exc:
        gate = dict(exc.result or {})
        failures = list(gate.get("failures") or [])
        detail = '；'.join(
            str(item.get('message') or '') for item in failures[:5]
        ) or str(exc)
        return {
            'evidence': [], 'evidence_gaps': [f'计划审核未通过：{detail}'[:500]],
            'ledger': [], 'target': plan_target, 'competitors': plan_competitors,
            'context': '', 'degraded': True, 'degradation_reason': '计划审核未通过',
            'plan_gate_failed': True, 'plan_gate': gate, 'plan_failures': failures,
        }
    from utils.benchmark_ledger import HitLedger, entries_from_tier_scan
    touch_stage("DAG建图冻结")
    from utils.benchmark_cache import BenchmarkResultCache
    ledger = HitLedger(backend='postgres', run_id=run_id)
    result_cache = BenchmarkResultCache(config)
    token_usage: dict[str, int] = {}
    planner_call = _token_guard(
        lambda: make_planner(config), token_budget, token_usage, max_output_tokens=8192)()
    replan_factory = (
        _token_guard(lambda: make_react_decider(config), token_budget, token_usage,
                     max_output_tokens=1600)
        if react_boards else None
    )
    reflect_factory = (
        _token_guard(lambda: make_board_reflector(config), token_budget, token_usage,
                     max_output_tokens=1200)
        if react_boards else None
    )
    dag = BenchmarkResearchDAG(
        path=path, run_id=run_id, target=plan_target, questions=questions,
        tools=tools, planner=planner_call, progress=progress, event_sink=event_sink,
        max_nodes=max(max_nodes, BOARD_PLAN_MAX_NODES), max_waves=max_waves,
        tool_timeout=timeouts['dag_tool_seconds'],
        model_timeout=timeouts['dag_planner_seconds'],
        max_seconds=int(max_seconds) if max_seconds else timeouts['dag_seconds'], require_board_coverage=True,
        board_plan=True,
        react_boards=react_boards, react_question_text=question,
        react_decider_factory=replan_factory,
        board_reflector_factory=reflect_factory,
        hit_ledger=ledger,
        react_plans=react_plans,
        board_seconds=timeouts.get('react_board_seconds'),
        board_node_seconds=timeouts.get('react_board_node_seconds'),
        board_overhead_seconds=timeouts.get('react_board_overhead_seconds'),
        board_min_seconds=timeouts.get('react_board_min_seconds'),
        board_max_seconds=timeouts.get('react_board_max_seconds'),
        board_applicability=applicability,
        board_applicability_basis=applicability_info['board_applicability_basis'],
        applicability_warning=applicability_info['applicability_warning'],
        frozen_plan=frozen_plan,
        tiered_scan=True,
        pool_resolution=pool_resolution,
        result_cache=result_cache,
        budget_gate=budget_gate,
        closing_reserve_seconds=closing_reserve_seconds,
        node_watchdog_seconds=timeouts.get('react_node_watchdog_seconds'),
        board_filter=board_filter,
    )
    result = await dag.run()
    result["cache"] = result_cache.summary()
    # 收口快照：以 DAG 结束后守卫实际绑定的 harness 为准，避免跨 harness 漏记。
    try:
        from utils.harness import get_active_harness

        active = get_active_harness()
        if active is not None:
            _remember_usage(token_usage, active.summary([]) or {})
    except Exception:  # noqa: BLE001 - 记账只增益不阻断
        pass
    result["token_usage"] = dict(token_usage)
    result["plan_freeze"] = {
        "status": str(frozen_plan.get("status") or ""),
        "plan_hash": str(frozen_plan.get("plan_hash") or ""),
        "revision": int(frozen_plan.get("revision") or 1),
        "path": str(Path(path).parent / PLAN_FILENAME),
    }
    # 预算耗尽导致的未覆盖必须显式写进结果与报告上下文，不能只留 coverage=false。
    budget_gaps = list(result.get("budget_gaps") or [])
    if budget_gaps:
        budget_lines = [
            f"{item.get('label') or item.get('board')}：{item.get('text')}"
            for item in budget_gaps
        ]
        existing = list(result.get("evidence_gaps") or [])
        result["evidence_gaps"] = list(dict.fromkeys(budget_lines + existing))
    # DAG 阶段完成回写：清 resume、记录 completed_stages、状态转 running。
    # 独立脚本没有 run-state 时该调用自动跳过。
    from utils.benchmark_timeouts import mark_stage_completed_file
    mark_stage_completed_file(
        Path(path).parent.parent / "run-state.json", stage="dag", status="running",
    )
    result["target"] = plan_target
    result["competitors"] = plan_competitors
    result["extracted_target"] = target
    result["extracted_competitors"] = competitors
    if pool_resolution:
        result["competitor_recommendation"] = pool_resolution
        try:
            rec_path = Path(path).parent / "benchmark-competitor-recommendation.json"
            rec_path.write_text(
                json.dumps(pool_resolution, ensure_ascii=False, indent=2), encoding="utf-8",
            )
        except OSError:
            pass
        status = str(pool_resolution.get("status") or "")
        if status in ("target_unresolved", "no_peer", "insufficient", "library_unavailable", "pool_error"):
            result["evidence_gaps"] = [
                f"竞品建议：{pool_resolution.get('message') or status}"
            ] + list(result.get("evidence_gaps") or [])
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
