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


def build_gap_report_body(
    task_spec: dict[str, Any],
    pool: list[dict[str, Any]],
    answerability: dict[str, Any],
    evidence: list[dict[str, Any]],
) -> str:
    lines = [
        "# 缺口报告：证据不足以给出结论型建议",
        "",
        "## 一、锁定口径",
    ]
    for key, item in (task_spec.get("caliber") or {}).items():
        lines.append(f"- {item.get('name')}（{key}）：{item.get('value')}"
                     + (f"；界定={item['definition']}" if item.get("definition") else ""))
    lines += ["", "## 二、样本池（当前已抽取）", "",
              "| 品牌 | 车型 | 动力 | 指导价 | 车身结构 | 来源 |",
              "|---|---|---|---|---|---|"]
    for row in pool[:30]:
        lines.append(f"| {row.get('brand') or '—'} | {row.get('model')} | "
                     f"{row.get('powertrain') or '—'} | {row.get('guide_price') or '—'} | "
                     f"{row.get('body_structure') or '—'} | {'、'.join(row.get('sources') or [])} |")
    if not pool:
        lines.append("| — | — | — | — | — | 样本池为空 |")
    lines += ["", "## 三、未通过项", ""]
    for reason in answerability.get("reasons") or ["未知"]:
        lines.append(f"- {reason}")
    lines += ["", "## 四、已获取证据（仅事实，不含结论）", ""]
    for idx, item in enumerate(evidence[:12], start=1):
        lines.append(
            f"- [cite:{idx}]（{item.get('tier')}）{item.get('title')}"
            f" — {item.get('locator')}（回执 {item.get('receipt')}）"
        )
    lines.append("")
    return "\n".join(lines)
