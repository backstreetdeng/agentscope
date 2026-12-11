"""深度调研任务单、样本池与可答性门禁（MKT-002 取证层修复，2026-12-07）。

定位：t1 只输出 intent/原句检索不够。本模块把问题解析成**结构化任务单**，
并把「在售车型清单」做成**一等公民样本池**，用确定性规则判定是否足以回答决策
问题；样本池为空或关键字段缺失率过高时，门禁禁止输出结论型建议，只能交付
「缺口报告 + 已获取证据」。

只做确定性解析，不调模型；解析不到就留缺口，不编造。
"""
from __future__ import annotations

import re
from typing import Any

from utils import research_semantic as sem

POOL_FIELDS = (
    "brand", "model", "powertrain", "guide_price", "terminal_price",
    "body_structure", "dimensions", "wheelbase", "launch_time",
    "sales_12m", "monthly_avg", "rank",
)
KEY_FIELDS = ("brand", "model", "guide_price", "sales_12m")
PRICE_RE = re.compile(r"(\d{1,3}(?:\.\d)?)\s*万")
DATE_RE = re.compile(r"(20\d{2})(?:[-/年.](\d{1,2}))?")
POWERTRAIN_WORDS = ("增程", "插混", "插电", "纯电", "油电", "混动", "燃油")


def _category_definition(category: str) -> str:
    if "方盒子" in category:
        return "硬派/越野风格的非承载或高离地间隙 SUV，车身方正、外挂备胎/侧开门等特征"
    if category:
        return f"{category}（按车身结构口径）"
    return "未锁定"


def parse_task_spec(
    question: str,
    constraints: dict[str, Any] | None = None,
    resolved: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """把问题解析成结构化任务单（口径/实体/子问题树/所需字段/最低证据条件）。"""
    constraints = constraints or {}
    resolved = resolved or {}
    category = str(constraints.get("category") or "")
    band = str(constraints.get("price_band_label") or "")
    entities = resolved.get("entities") or []
    has_model = any(str(entity.get("type")) == "model" for entity in entities)
    # 市场枚举门禁只在「枚举/找空位」意图下适用：因果或事实题即使出现品类+价格带，
    # 也不该用 59 款样本池的字段完整度去卡可答性（否则会被 sales_12m 缺失率 100% 误判降级）。
    intent = str(constraints.get("intent") or "")
    market_like = (bool(category or band) and not has_model
                   and intent in {"", "market_gap", "model_list"})
    return {
        "question": question,
        "market_like": market_like,
        "caliber": {
            "category": {"name": "品类口径", "value": category or "未锁定",
                         "definition": _category_definition(category)},
            "price": {"name": "价格口径",
                      "value": ("指导价为主、终端成交价另列" if band else "未锁定"),
                      "band": band},
            "powertrain": {"name": "动力口径",
                           "value": "ICE/HEV/PHEV/EREV/EV 分列；增程按发动机排量计入"},
            "time": {"name": "时间口径", "value": "最近 12 个月销量 + 当前在售"},
        },
        "entities": entities,
        "constraints": constraints,
        "sub_questions": [
            {"id": "q1_pool", "name": "建样本池",
             "required_fields": ["brand", "model", "powertrain", "guide_price",
                                 "body_structure", "dimensions", "launch_time"],
             "sources": ["miit_db", "price_http", "newcar_rhythm_db"]},
            {"id": "q2_price_map", "name": "价格带地图",
             "required_fields": ["guide_price", "terminal_price"],
             "sources": ["price_http"]},
            {"id": "q3_benchmark", "name": "竞品对标",
             "required_fields": ["sales_12m", "monthly_avg"],
             "sources": ["sales_db"]},
            {"id": "q4_demand", "name": "需求侧验证",
             "required_fields": ["reputation", "sales_trend"],
             "sources": ["reputation_db", "knowledge_gateway", "social_8020"]},
            {"id": "q5_gap", "name": "空位结论",
             "required_fields": ["pool", "price_map", "benchmark"],
             "sources": ["derived"]},
        ],
        "min_evidence": {
            "pool_min_models": 3,
            "key_field_missing_rate_max": 0.5,
        },
    }


def _model_from_text(text: str) -> tuple[str, str]:
    entities = sem.extract_entities(text or "")
    models = entities.get("models") or []
    if not models:
        return "", ""
    model = models[0]
    brand = next((b for b in (entities.get("brands") or []) if model.startswith(b)), "")
    return brand, model


def _price_from_text(text: str) -> str:
    match = PRICE_RE.search(text or "")
    return f"{match.group(1)}万" if match else ""


def _powertrain_from_text(text: str) -> str:
    for word in POWERTRAIN_WORDS:
        if word in (text or ""):
            return word
    return ""


def _date_from_text(text: str) -> str:
    match = DATE_RE.search(text or "")
    if not match:
        return ""
    return match.group(1) + (f"-{int(match.group(2)):02d}" if match.group(2) else "")


def build_sample_pool(evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """从检索证据中抽取候选车型，填充样本池；字段缺失留空，不补造。"""
    rows: dict[str, dict[str, Any]] = {}
    for item in evidence or []:
        if not item.get("accepted", True):
            continue
        text = f"{item.get('title') or ''} {item.get('snippet') or ''}"
        brand, model = _model_from_text(text)
        if not model:
            continue
        row = rows.setdefault(model, {
            "brand": brand, "model": model, "powertrain": "", "guide_price": "",
            "terminal_price": "", "body_structure": "", "dimensions": "",
            "wheelbase": "", "launch_time": "", "sales_12m": "", "monthly_avg": "",
            "rank": "", "sources": [], "receipts": [],
        })
        row["powertrain"] = row["powertrain"] or _powertrain_from_text(text)
        row["guide_price"] = row["guide_price"] or _price_from_text(text)
        row["launch_time"] = row["launch_time"] or _date_from_text(text)
        for word in ("方盒子", "SUV", "MPV", "轿车"):
            if word in text and not row["body_structure"]:
                row["body_structure"] = word
        if item.get("source_type") and item["source_type"] not in row["sources"]:
            row["sources"].append(str(item["source_type"]))
        if item.get("receipt") and item["receipt"] not in row["receipts"]:
            row["receipts"].append(str(item["receipt"]))
    return list(rows.values())


def pool_completeness(pool: list[dict[str, Any]]) -> dict[str, Any]:
    """样本池完整度：各关键字段缺失率。"""
    total = len(pool) or 0
    rates: dict[str, float] = {}
    for field in POOL_FIELDS:
        if not total:
            rates[field] = 1.0
            continue
        missing = sum(1 for row in pool if not str(row.get(field) or "").strip())
        rates[field] = round(missing / total, 4)
    return {"total": total, "missing_rate": rates}


def evaluate_answerability(
    task_spec: dict[str, Any],
    pool: list[dict[str, Any]],
    coverage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """可答性门禁：样本池为空/不足或关键字段缺失率超阈值时禁止结论型建议。"""
    if not task_spec.get("market_like"):
        return {"answerable": True, "applicable": False, "reasons": [], "completeness": {}}
    completeness = pool_completeness(pool)
    min_models = int((task_spec.get("min_evidence") or {}).get("pool_min_models") or 3)
    max_rate = float((task_spec.get("min_evidence") or {}).get("key_field_missing_rate_max") or 0.5)
    reasons: list[str] = []
    if len(pool) < min_models:
        reasons.append(f"样本池车型数 {len(pool)} < 最低 {min_models}")
    for field in ("guide_price", "sales_12m"):
        rate = completeness["missing_rate"].get(field, 1.0)
        if rate > max_rate:
            reasons.append(f"关键字段 {field} 缺失率 {rate:.0%} > {max_rate:.0%}")
    for slot, info in (coverage or {}).items():
        if info.get("required") and not info.get("covered"):
            reasons.append(f"必需槽位 {slot} 未覆盖")
    return {
        "answerable": not reasons,
        "applicable": True,
        "reasons": reasons,
        "completeness": completeness,
    }


def plan_from_task_spec(
    task_spec: dict[str, Any],
    constraints: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """把结构化任务单转成检索计划；sub_questions 覆盖样本池/价格/对标/需求/结论。"""
    constraints = constraints or task_spec.get("constraints") or {}
    sub_specs = task_spec.get("sub_questions") or []
    names = [spec["name"] for spec in sub_specs]
    category = str(constraints.get("category") or "")
    band = str(constraints.get("price_band_label") or "")
    base = " ".join(part for part in (band, category) if part).strip()
    if base:
        queries = [
            f"{base} 在售车型 清单",
            f"{base} 指导价 终端价",
            f"{base} 上险销量",
            f"{base} 车主口碑",
            f"{base} 竞争格局 空位",
        ]
    else:
        queries = names or [str(task_spec.get("question") or "")[:40]]
    return {
        "intent": "report",
        "depth": "L2",
        "queries": queries[:6],
        "sub_questions": names,
        "sub_question_specs": sub_specs,
        "counter_queries": [f"{base} 不达预期 风险"] if base else [],
        "caliber": task_spec.get("caliber") or {},
        "entities": task_spec.get("entities") or [],
        "constraints": constraints,
        "min_evidence": task_spec.get("min_evidence") or {},
    }


_DIMENSIONS = (
    ("销量", ("sales", "sales_db", "skeleton"), ("销量", "上险", "月销", "交付")),
    ("价格", ("price", "price_http"), ("价格", "指导价", "终端价", "优惠")),
    ("配置", ("miit_search", "miit_detail", "params"), ("参数", "配置", "款型", "工信部")),
    ("口碑", ("reputation", "reputation_db"), ("口碑", "评价", "投诉")),
)


def _entity_dimension_hits(entity: str, evidence: list[dict[str, Any]]) -> list[tuple[str, int]]:
    """统计每个维度里「提到该实体」的证据条数；0 条即该实体该维度无数据。"""
    rows: list[tuple[str, int]] = []
    for name, source_types, words in _DIMENSIONS:
        hits = 0
        for item in evidence or []:
            text = " ".join(str(item.get(key) or "") for key in
                            ("title", "snippet", "page_text", "matched_query"))
            # 只统计确实提到该实体的证据：来源类型对得上、但讲的是别的车，不算该实体有数据。
            if entity not in text:
                continue
            source_type = str(item.get("source_type") or "")
            if source_type in source_types or any(word in text for word in words):
                hits += 1
        rows.append((name, hits))
    return rows


def _diagnosis_lines(diagnosis: dict[str, Any]) -> list[str]:
    """把已尝试的层/查询/未命中整理成「查过什么、为什么空」的事实清单。"""
    lines: list[str] = []
    queries = [str(q) for q in (diagnosis.get("queries") or []) if str(q).strip()]
    if queries:
        lines.append(f"- 已下发检索词（{len(queries)} 条）：" + "；".join(queries[:6]))
    for layer, stats in (diagnosis.get("layer_stats") or {}).items():
        calls = int(stats.get("calls") or 0)
        if not calls:
            continue
        lines.append(
            f"- 已试层 {layer}：调用 {calls} 次、命中 {int(stats.get('hits') or 0)} 条、"
            f"未命中 {int(stats.get('misses') or 0)} 次"
        )
    misses = diagnosis.get("misses") or []
    for miss in misses[:8]:
        lines.append(
            f"- 未命中：{miss.get('layer') or '—'}/{miss.get('source_type') or '—'}"
            f"；检索词「{str(miss.get('query') or '')[:40]}」；原因 {str(miss.get('reason') or '')[:80]}"
        )
    for gap in diagnosis.get("gaps") or []:
        tried = gap.get("tried_layers") or []
        lines.append(
            f"- 缺口槽位：{gap.get('name') or gap.get('slot')}（{gap.get('slot')}）；"
            f"已试 {'/'.join(tried) or '—'}；可补层 {'/'.join(gap.get('candidate_layers') or []) or '—'}"
        )
    for reason in (diagnosis.get("skip_reasons") or {}).values():
        lines.append(f"- 跳层原因：{str(reason)[:100]}")
    for item in (diagnosis.get("not_open") or [])[:6]:
        lines.append(f"- 未开放底座：{item}")
    return lines


def build_gap_report_body(
    task_spec: dict[str, Any],
    pool: list[dict[str, Any]],
    answerability: dict[str, Any],
    evidence: list[dict[str, Any]],
    required_entities: list[str] | None = None,
    diagnosis: dict[str, Any] | None = None,
) -> str:
    """缺口报告模板：必须点名所问实体、写清无数据维度与已试源，并声明结论强度。

    2026-12-12 修复：原模板只写「证据不足」的泛化表述，报告正文不出现所问实体，
    被实体一致性硬拦判为「实体不符」。缺口可以交付，但不得退化成近似实体或泛化套话。
    """
    diagnosis = diagnosis or {}
    entities = [str(e).strip() for e in (required_entities or []) if str(e).strip()]
    entity_hits = {entity: _entity_dimension_hits(entity, evidence) for entity in entities}
    focus = entities[0] if entities else ""
    if focus:
        missing = [name for name, hits in entity_hits[focus] if hits == 0]
        present = [f"{name} {hits} 条" for name, hits in entity_hits[focus] if hits]
        missing_text = "、".join(missing) or "—"
        present_text = "、".join(present) or "—"
        summary = (
            f"- 所问实体「{focus}」本次取证结果：{present_text}；"
            f"该实体 {len(missing)} 项维度无数据（{missing_text}）。\n"
            f"- 未用近似实体顶替（如以同品牌其他车型、同级车系的数据代替「{focus}」）；"
            "缺口对结论强度的影响：不足以支撑任何结论型建议或定量排序，仅按已获取证据交付。"
        )
    else:
        summary = (
            "- 本次未解析出可校验的实体，按缺口交付；结论强度：不足以给出结论型建议。"
        )
    lines = [
        "# 缺口报告：证据不足以给出结论型建议",
        "",
        "## 结论摘要",
        summary,
        "",
        "## 一、锁定口径",
    ]
    for key, item in (task_spec.get("caliber") or {}).items():
        lines.append(f"- {item.get('name')}（{key}）：{item.get('value')}"
                     + (f"；界定={item['definition']}" if item.get("definition") else ""))
    lines += ["", "## 二、所问实体与数据缺口（点名）", ""]
    if entities:
        lines.append("- 所问实体：" + "、".join(f"「{entity}」" for entity in entities))
        for entity in entities:
            hits = entity_hits.get(entity) or []
            lines.append(
                f"- 「{entity}」各维度命中：" +
                "、".join(f"{name} {count} 条" for name, count in hits)
                + f"（共 {len(hits)} 项，0 条即该维度无数据）"
            )
    else:
        lines.append("- 所问实体：未解析出实体（不视为库内无该车型，见已试源）")
    tried = _diagnosis_lines(diagnosis)
    if tried:
        lines.append("- 已尝试的源与查询：")
        lines.extend("  " + line for line in tried)
    lines += ["", "## 三、样本池（当前已抽取）", "",
              "| 品牌 | 车型 | 动力 | 指导价 | 车身结构 | 来源 |",
              "|---|---|---|---|---|---|"]
    for row in pool[:30]:
        lines.append(f"| {row.get('brand') or '—'} | {row.get('model')} | "
                     f"{row.get('powertrain') or '—'} | {row.get('guide_price') or '—'} | "
                     f"{row.get('body_structure') or '—'} | {'、'.join(row.get('sources') or [])} |")
    if not pool:
        lines.append("| — | — | — | — | — | 样本池为空 |")
    lines += ["", "## 四、未通过项", ""]
    for reason in answerability.get("reasons") or ["未知"]:
        lines.append(f"- {reason}")
    lines += ["", "## 五、已获取证据（仅事实，不含结论）", ""]
    for idx, item in enumerate(evidence[:12], start=1):
        lines.append(
            f"- [cite:{idx}]（{item.get('tier')}）{item.get('title')}"
            f" — {item.get('locator')}（回执 {item.get('receipt')}）"
        )
    lines.append("")
    return "\n".join(lines)
