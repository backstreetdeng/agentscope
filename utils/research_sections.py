"""章节驱动的深度调研骨架（MKT-002 取证层重构，2026-12-07）。

以 AutoInsight「埃安 Ray7 深度研报」实测拆解（
forecast-engine/share-files/tasks/MKT-003/outputs/autoinsight_deep_report_teardown.md）
与真伪审计为基准，落地「6 步计划 + 4 类底座 + 板块深挖 + 分章撰写」。

阶段骨架：
    s1 实体消歧与口径锁定（参数库/知识库/联网）
    s2 锁定细分市场与价格带、竞品全集（参数库 filter + 销量库）
    s3 板块横向深挖 × N（尺寸/三电/智驾/底盘/座舱/口碑；每板块 4 底座多轮）
    s4 竞争态势与机会风险（销量库 + 知识库 + 联网）
    s5 数据边界与口径冲突收敛卡
    s6 摘要与逐章撰写（正文内联来源）

验收口径（离线回放可证明）：
- 阶段数 ≥ 8；计划含 6 步且每步标明底座来源；
- 每板块 ≥ 3 次工具调用记录；
- 正文内联来源率 ≥ 80%；存在数据时点边界声明；
- 核心对标矩阵每行带 receipt_id / as_of / source_tier；
- 实体消歧走「候选 + 按 ID 重查」并写回上下文；
- 同指标多值产出结构化冲突卡；撰写前有一轮自我纠错记录。

本模块只建骨架、配额与校验；真实工具通过可注入的 ``tool_runner`` 执行，
因此可离线回放（假 runner），也可被线上管线接入（真 runner）。
"""
from __future__ import annotations

import asyncio
import re
import tempfile
from pathlib import Path
from typing import Any, Callable

from utils.benchmark_board_plan import infer_board_applicability

ToolRunner = Callable[[str, str], dict[str, Any]]

BASES = ("params", "sales", "kb", "web")
BASE_LABELS = {"params": "车型参数库", "sales": "月度销量库", "kb": "知识库", "web": "联网检索"}

# 真实取证参考量级：销量 24、原文穿透 13、参数 9、KB 7、联网 5（合计约 58）。
EVIDENCE_TARGET = {"sales": 24, "params": 9, "kb": 7, "web": 5, "fulltext": 13}

PLAN_STEP_DEFS: tuple[dict[str, Any], ...] = (
    {"id": "s1_disambiguate", "name": "实体消歧与口径锁定",
     "bases": ["params", "kb", "web"],
     "queries": ["是什么车 品类界定", "指导价 成交价 口径"]},
    {"id": "s2_market_scope", "name": "锁定细分市场与价格带、竞品全集",
     "bases": ["params", "sales"],
     "queries": ["价格带 在售车型 筛选", "竞品 近12个月 销量"]},
    {"id": "s3_tech", "name": "技术路线与供应链取证",
     "bases": ["params", "kb", "web"],
     "queries": ["平台 电池 三电 智驾 座舱", "官方 原文 配置"]},
    {"id": "s4_competition", "name": "竞争态势与机会风险",
     "bases": ["sales", "kb", "web"],
     "queries": ["份额 价格战 渠道", "反方 风险 不达预期"]},
    {"id": "s5_boundary", "name": "数据边界与口径冲突收敛", "bases": ["derive"], "queries": []},
    {"id": "s6_deliver", "name": "摘要与逐章撰写", "bases": ["derive"], "queries": []},
)

SECTION_RULES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("size", "尺寸与空间", ("车长", "轴距", "车身尺寸", "空间")),
    ("powertrain", "动力与三电", ("动力", "增程", "插混", "纯电", "电耗")),
    ("adas", "智能驾驶", ("智驾", "辅助驾驶", "NOA", "激光雷达")),
    ("chassis", "底盘与通过性", ("底盘", "四驱", "悬架", "通过性", "离地间隙")),
    ("cabin", "座舱与配置", ("座舱", "座椅", "车机", "配置")),
    ("reputation", "口碑与销量", ("口碑", "销量", "投诉", "满意度")),
)
SECTION_TOOLS = ("params", "sales", "kb", "web")
MIN_HITS_PER_SECTION = 2
MAX_ROUNDS = 3

# 章节 → 竞品对标板块（utils.benchmark_board_plan.BOARD_KEYS）。口碑与销量
# 在竞品侧没有对应板块，按题面关键词单独判定。
SECTION_BOARD_KEYS = {
    "size": "size",
    "powertrain": "powertrain",
    "adas": "adas",
    "chassis": "chassis",
    "cabin": "cockpit",
}
_QUICK_INTENTS = {"quick_fact", "single_metric", "causal", "causal_analysis"}


def section_applicability(question: str, constraints: dict[str, Any] | None = None) -> dict[str, Any]:
    """复用竞品对标 infer_board_applicability 判定六个章节的适用性。

    规则：
    - 尺寸/动力/智驾/底盘/座舱直接取竞品侧判定（cockpit→cabin）；
    - 口碑与销量没有竞品板块，题面命中其关键词时为 required，宽题默认保留；
    - 窄题（未命中任何竞品板块词，且只命中一个章节关键词 / 显式快问题型）
      只保留命中的章节，其余标 not_applicable，避免快问、单指标、因果题
      无条件跑满 6 板块；题面完全无章节词时仍回退六板块全量，不静默清空。
    """
    text = str(question or "")
    board = infer_board_applicability(text)
    board_app = board.get("board_applicability") or {}
    board_basis = board.get("board_applicability_basis") or {}
    hits = {
        sid: [word for word in keywords if word in text]
        for sid, _name, keywords in SECTION_RULES
    }
    matched_ids = [sid for sid, words in hits.items() if words]
    no_board_hit = not any(bool((board_basis.get(key) or {}).get("matched"))
                           for key in board_basis)
    intent = str((constraints or {}).get("intent") or "")
    narrow = no_board_hit and bool(matched_ids) and (
        len(matched_ids) == 1 or (bool(intent) and intent in _QUICK_INTENTS))

    sections: dict[str, dict[str, Any]] = {}
    for sid, name, _keywords in SECTION_RULES:
        words = hits[sid]
        board_key = SECTION_BOARD_KEYS.get(sid)
        raw_status = str(board_app.get(board_key) or "required") if board_key else "required"
        basis = board_basis.get(board_key) or {}
        if words:
            status = "optional" if raw_status == "optional" else "required"
            reason = ("题面把该章节标为可选/补充" if status == "optional"
                      else "题面明确命中该章节关键词")
        elif narrow:
            status = "not_applicable"
            reason = (f"窄题（仅命中「{matched_ids[0]}」）未提及该章节，"
                      "按不适用跳过取证")
        else:
            status = raw_status
            reason = str(basis.get("reason") or
                         ("题面未提及该板块，按不适用跳过取证" if status == "not_applicable"
                          else "宽题默认保留该章节"))
        sections[sid] = {"status": status, "name": name,
                         "matched": words, "reason": reason}

    warning = str(board.get("applicability_warning") or "")
    if narrow:
        warning = (warning + "；" if warning else "") + \
            f"窄题裁剪：仅保留「{matched_ids[0]}」章节，其余标 not_applicable"
    return {
        "sections": sections,
        "board_applicability": board_app,
        "board_applicability_basis": board_basis,
        "warning": warning,
    }


def pick_sections(question: str, constraints: dict[str, Any]) -> list[dict[str, Any]]:
    """只返回适用章节；not_applicable 章节不排工具调用（台账另记 not_applicable）。"""
    applicability = section_applicability(question, constraints)["sections"]
    sections: list[dict[str, Any]] = []
    for sid, name, keywords in SECTION_RULES:
        row = applicability.get(sid) or {}
        if row.get("status") == "not_applicable":
            continue
        sections.append({
            "id": sid, "name": name, "keywords": list(keywords),
            "tools": list(SECTION_TOOLS), "min_hits": MIN_HITS_PER_SECTION,
            "applicability": row.get("status") or "required",
        })
    return sections


def build_plan_spec(question: str, constraints: dict[str, Any]) -> dict[str, Any]:
    """6 步计划：每步标明来源底座、查询与所需字段。"""
    band = str(constraints.get("price_band_label") or "")
    category = str(constraints.get("category") or "")
    base = " ".join(part for part in (band, category) if part).strip() or question[:40]
    steps = []
    for definition in PLAN_STEP_DEFS:
        steps.append({
            "id": definition["id"],
            "name": definition["name"],
            "bases": list(definition["bases"]),
            "queries": [f"{base} {query}".strip() for query in definition["queries"]],
            "required_fields": _required_fields(definition["id"]),
        })
    return {
        "steps": steps,
        "bases": list(BASES),
        "evidence_target": dict(EVIDENCE_TARGET),
        "min_evidence": {"pool_min_models": 3, "key_field_missing_rate_max": 0.5},
        "counter_queries": [f"{base} 不达预期 风险"],
        "deliverables": [
            {"id": "report", "path": "outputs/research-report.md",
             "kind": "research_report", "required": True},
            {"id": "sources", "path": "outputs/research-sources.json",
             "kind": "research_sources", "required": True},
            {"id": "trace", "path": "trace.jsonl",
             "kind": "research_trace", "required": True},
            {"id": "deck", "path": "deck/index.html",
             "kind": "research_deck", "required": False},
        ],
    }


def plan_completeness(question: str, constraints: dict[str, Any],
                      plan: dict[str, Any] | None = None) -> dict[str, Any]:
    """计划冻结门禁：板块、关键问题、证据需求（ER）、交付项四项完整才能往下跑。

    - 板块按 ``section_applicability`` 判定；``not_applicable`` 板块是显式跳过，
      不计入缺失，只有适用板块为空才判失败；
    - 关键问题要求 sub_questions 非空；
    - 证据需求要求 6 步计划齐全、每步有 required_fields，且声明 evidence_target /
      min_evidence；
    - 交付项要求 deliverables 非空且交付步骤（s6_deliver）声明交付字段。
    """
    spec = build_plan_spec(question, constraints)
    plan = dict(plan or {})
    applicability = section_applicability(question, constraints)
    sections = applicability["sections"]
    applicable = sorted(sid for sid, row in sections.items()
                        if row.get("status") != "not_applicable")
    skipped = sorted(sid for sid, row in sections.items()
                     if row.get("status") == "not_applicable")
    checks: list[dict[str, Any]] = []
    missing: list[str] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        if not ok:
            missing.append(detail or name)

    check("板块可深挖", bool(applicable),
          "板块：全部章节标 not_applicable，无适用板块可深挖")
    unnamed = [sid for sid in applicable if not str(sections[sid].get("name") or "").strip()]
    check("适用板块有名称", not unnamed, f"板块：适用章节缺名称 {unnamed}")

    sub_questions = [str(item).strip() for item in plan.get("sub_questions") or []
                     if str(item).strip()]
    check("关键问题非空", bool(sub_questions), "关键问题：sub_questions 为空")

    steps = [item for item in plan.get("steps") or [] if isinstance(item, dict)]
    expected_ids = {str(item["id"]) for item in spec["steps"]}
    actual_ids = {str(item.get("id") or "") for item in steps}
    absent = sorted(expected_ids - actual_ids)
    check("6步计划齐全", not absent and len(steps) >= 6,
          f"证据需求：缺少计划步骤 {absent or '（步骤数不足）'}")
    check("每步标来源底座",
          bool(steps) and all(item.get("bases") for item in steps),
          "证据需求：存在未标来源底座的步骤")
    fieldless = [str(item.get("id") or "") for item in steps
                 if not item.get("required_fields")]
    check("每步声明所需字段", not fieldless,
          f"证据需求：步骤缺 required_fields：{fieldless}")
    check("证据目标已声明", bool(plan.get("evidence_target")),
          "证据需求：evidence_target 为空")
    check("最小证据门槛已声明", bool(plan.get("min_evidence")),
          "证据需求：min_evidence 为空")

    deliverables = [item for item in plan.get("deliverables") or [] if isinstance(item, dict)]
    check("交付项已声明", bool(deliverables), "交付项：deliverables 为空")
    deliver_step = next((item for item in steps if item.get("id") == "s6_deliver"), None)
    check("交付步骤声明交付字段",
          bool(deliver_step and deliver_step.get("required_fields")),
          "交付项：缺少 s6_deliver 或未声明交付字段")
    return {
        "complete": not missing,
        "missing": missing,
        "checks": checks,
        "sections": {
            "applicable": applicable,
            "not_applicable": skipped,
            "note": "not_applicable 板块按不适用跳过，不计入缺失",
        },
    }


def _required_fields(step_id: str) -> list[str]:
    return {
        "s1_disambiguate": ["brand", "model", "guide_price"],
        "s2_market_scope": ["在售清单", "指导价", "近12月销量"],
        "s3_tech": ["车长", "轴距", "动力形式", "智驾硬件"],
        "s4_competition": ["份额", "销量趋势", "渠道价"],
        "s5_boundary": ["数据截至月份", "未发布口径"],
        "s6_deliver": ["结论", "对标矩阵", "缺口"],
    }.get(step_id, [])


def build_phases(question: str, constraints: dict[str, Any],
                 sections: list[dict[str, Any]],
                 skipped_sections: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """阶段 = 6 步计划 + N 个板块深挖 + N 个分章撰写（≥8）。

    ``skipped_sections`` 为 not_applicable 板块：各记一个 ``section_skipped``
    阶段明确标注不适用，不生成深挖/撰写阶段，也不计入「每板块≥3次调用」；
    这样裁剪后阶段数不小于 8，N/A 板块不会被判成缺失。
    """
    phases: list[dict[str, Any]] = []
    for step in build_plan_spec(question, constraints)["steps"]:
        phases.append({"id": step["id"], "kind": "plan", "name": step["name"], "step": step})
    for index, section in enumerate(sections, start=1):
        phases.append({"id": f"p{index}_{section['id']}", "kind": "section",
                       "name": f"板块深挖：{section['name']}", "section": section})
    for index, section in enumerate(sections, start=1):
        phases.append({"id": f"w{index}_{section['id']}", "kind": "write",
                       "name": f"分章撰写：{section['name']}", "section": section})
    for section in skipped_sections or []:
        phases.append({"id": f"na_{section['id']}", "kind": "section_skipped",
                       "name": f"板块不适用（跳过）：{section['name']}", "section": section})
    return phases


def _derive_query(section: dict[str, Any], base: str, prior: list[dict[str, Any]]) -> str:
    for item in prior:
        title = str(item.get("title") or "")
        if title:
            return f"{title[:20]} {section['keywords'][0]}".strip()
    return f"{base} {section['keywords'][0]}".strip()


def _record(ledger: list[dict[str, Any]], phase: str, section: str,
            tool: str, round_no: int, query: str, data: dict[str, Any]) -> list[dict[str, Any]]:
    items = list(data.get("items") or [])
    status = data.get("status") or ("hit" if items else "empty")
    ledger.append({"phase": phase, "section": section, "tool": tool, "round": round_no,
                   "query": query, "status": status, "count": len(items)})
    return items


def _disambiguate(tool_runner: ToolRunner, base: str,
                  ledger: list[dict[str, Any]]) -> dict[str, Any]:
    """实体消歧闭环：模糊命中拿候选，带 ID 重查，结果写回上下文。"""
    first = tool_runner("params", f"{base} 是什么车 车系")
    _record(ledger, "s1_disambiguate", "entity", "params", 1, f"{base} 是什么车 车系", first)
    resolved: dict[str, Any] = {"raw": base, "candidates": [], "resolved_id": "", "ambiguous": False}
    if first.get("ambiguous") or first.get("candidates"):
        candidates = list(first.get("candidates") or [])
        resolved["ambiguous"] = True
        resolved["candidates"] = candidates[:5]
        if candidates:
            candidate_id = str(candidates[0].get("id") or "")
            second = tool_runner("params", f"series_id={candidate_id} fields=all")
            _record(ledger, "s1_disambiguate", "entity", "params", 2,
                    f"series_id={candidate_id} fields=all", second)
            resolved["resolved_id"] = candidate_id
            resolved["detail"] = second.get("items") or []
    elif first.get("items"):
        resolved["resolved_id"] = str((first["items"][0] or {}).get("id") or "")
        resolved["detail"] = first["items"][:1]
    return resolved


def _conflict_cards(evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """确定性口径冲突收敛卡：同指标多值 → 结构化卡片。"""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in evidence:
        metric = str(item.get("metric") or "").strip()
        value = str(item.get("value") or "").strip()
        if metric and value:
            grouped.setdefault(metric, []).append(item)
    cards = []
    for metric, items in grouped.items():
        values = {str(item.get("value")) for item in items}
        if len(values) < 2:
            continue
        pairs = [{"value": item.get("value"), "source": item.get("title"),
                  "as_of": item.get("as_of"), "receipt": item.get("receipt")} for item in items[:3]]
        cards.append({
            "metric": metric,
            "values": pairs,
            "judgment": "判定为统计口径或配置版本差异，不是数据错误；引用时须同时标注口径，"
                        "不可直接相减或取平均。",
            "recommendation": "建议同时引用并说明差异来源，正文显式并列口径。",
        })
    return cards


def _self_correct(claims: list[dict[str, Any]], evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """取证后自我纠错：核对中间结论数字，错误留「原值→修正值→依据」。"""
    actual: dict[str, str] = {}
    basis: dict[str, str] = {}
    for item in evidence:
        metric = str(item.get("metric") or "").strip()
        value = str(item.get("value") or "").strip()
        if metric and value and metric not in actual:
            actual[metric] = value
            basis[metric] = str(item.get("receipt") or item.get("title") or "")
    corrections = []
    for claim in claims or []:
        metric = str(claim.get("metric") or "").strip()
        original = str(claim.get("value") or "").strip()
        if metric in actual and actual[metric] != original:
            corrections.append({"metric": metric, "original": original,
                                "revised": actual[metric], "basis": basis.get(metric, "")})
    return corrections


def _data_boundary(evidence: list[dict[str, Any]], gaps: list[dict[str, Any]]) -> str:
    as_of_values = [str(item.get("as_of") or "") for item in evidence if item.get("as_of")]
    latest = max(as_of_values) if as_of_values else "未标注"
    lines = ["## 数据边界声明", "",
             f"- 数据截至：{latest}；未标注时点的来源不得用于跨期比较。",
             "- 未发布口径：最新月销量/上市首月销量等以数据平台实际发布为准，未发布即标缺口。"]
    if gaps:
        for gap in gaps:
            lines.append(f"- 缺口：{gap['name']}（{gap['reason']}）")
    return "\n".join(lines)


def _fail_steps(question: str, constraints: dict[str, Any], plan_spec: dict[str, Any],
                phases: list[dict[str, Any]], ledger: list[dict[str, Any]],
                resolved_entity: dict[str, Any], evidence: list[dict[str, Any]],
                gaps: list[dict[str, Any]], steps: list[dict[str, Any]],
                code: str) -> dict[str, Any]:
    """STEP1/STEP2 为空时 fail-loud 停住，不跳去查下一层。"""
    result = {
        "question": question, "constraints": constraints, "plan": plan_spec,
        "phases": phases, "ledger": ledger, "resolved_entity": resolved_entity,
        "sections": [], "evidence": evidence, "chapters": [], "matrix": [],
        "conflict_cards": [], "corrections": [], "gaps": gaps, "steps": steps,
        "inline_source_rate": 0.0,
        "data_boundary": _data_boundary(evidence, gaps),
        "fail_loud": code,
    }
    result["validation"] = {"passed": False,
                            "checks": [{"name": code, "ok": False, "value": 0}]}
    return result


def run_skeleton(
    question: str,
    constraints: dict[str, Any],
    tool_runner: ToolRunner,
    claims: list[dict[str, Any]] | None = None,
    universe_runner: Callable[[float, float], dict[str, Any]] | None = None,
    sales12_runner: Callable[[list[str]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """执行 6 步 + 4 底座骨架；返回阶段、台账、证据、卡、纠错与校验。

    universe_runner/sales12_runner 提供时，STEP1 走「品类×价格带全集枚举」、
    STEP2 仅在 STEP1 有名单后逐车型取 12 月销量；任一步为空则 fail-loud 停住。
    """
    sections = pick_sections(question, constraints)
    applicability = section_applicability(question, constraints)
    skipped_sections = [
        {"id": sid, "name": row["name"], "reason": row["reason"]}
        for sid, row in applicability["sections"].items()
        if row["status"] == "not_applicable"
    ]
    plan_spec = build_plan_spec(question, constraints)
    phases = build_phases(question, constraints, sections, skipped_sections=skipped_sections)
    band = str(constraints.get("price_band_label") or "")
    category = str(constraints.get("category") or "")
    base = " ".join(part for part in (band, category) if part).strip() or question[:40]

    ledger: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    seen_evidence: set[str] = set()
    # N/A 板块在台账里显式留痕：不排工具调用，但状态必须可核对。
    for section in skipped_sections:
        ledger.append({"phase": f"na_{section['id']}", "section": section["id"],
                       "tool": "", "round": 0, "query": "",
                       "status": "not_applicable", "count": 0,
                       "reason": section["reason"]})

    steps: list[dict[str, Any]] = []
    resolved_entity: dict[str, Any] = {
        "raw": base, "candidates": [], "resolved_id": "", "ambiguous": False}
    pool: list[dict[str, Any]] = []
    if universe_runner is not None:
        price_lo = float(constraints.get("price_min") or 20.0)
        price_hi = float(constraints.get("price_max") or 25.0)
        universe = universe_runner(price_lo, price_hi)
        pool = list(universe.get("series") or [])
        _record(ledger, "s1_universe", "universe", "params", 1,
                f"{base} 全集枚举", {"items": pool, "status": universe.get("status")})
        steps.append({"step": 1, "name": "品类×价格带全集枚举",
                      "sources": ["价格台账", "工信部参数"],
                      "hits": len(pool), "status": universe.get("status") or ("hit" if pool else "empty"),
                      "receipts": universe.get("receipts") or 0,
                      "as_of": universe.get("as_of") or ""})
        evidence.extend(pool)
        if not pool:
            gaps.append({"section": "universe", "name": "在售车型全集",
                         "reason": "STEP1 全集枚举为空，停止后续步骤"})
            return _fail_steps(question, constraints, plan_spec, phases, ledger,
                               resolved_entity, evidence, gaps, steps, "STEP1_NO_UNIVERSE")
        if sales12_runner is not None:
            sales12 = sales12_runner([str(item.get("series") or "") for item in pool])
            sales_items = list(sales12.get("series") or [])
            _record(ledger, "s2_sales", "sales", "sales", 1,
                    f"{base} 逐车型近12月销量",
                    {"items": sales_items, "status": sales12.get("status")})
            steps.append({"step": 2, "name": "逐车型近12月销量",
                          "sources": ["上险零售"], "hits": len(sales_items),
                          "status": sales12.get("status") or ("hit" if sales_items else "empty"),
                          "period": sales12.get("period_range") or ""})
            evidence.extend(sales_items)
            sales_map = {str(item.get("series") or ""): item for item in sales_items}
            for item in pool:
                hit = sales_map.get(str(item.get("series") or ""))
                if hit:
                    item["sales_12m"] = hit.get("total")
                    item["sales_receipt"] = hit.get("receipt")
                    item["sales_as_of"] = hit.get("as_of")
            if not sales_items:
                gaps.append({"section": "sales", "name": "逐车型12月销量",
                             "reason": "STEP2 无销量数据，停止后续步骤"})
                return _fail_steps(question, constraints, plan_spec, phases, ledger,
                                   resolved_entity, evidence, gaps, steps, "STEP2_NO_SALES")
    else:
        resolved_entity = _disambiguate(tool_runner, base, ledger)
        pool = list(resolved_entity.get("detail") or [])
        evidence.extend(pool)
        scope = tool_runner("params", f"{base} 价格带 在售车型 filter")
        _record(ledger, "s2_market_scope", "scope", "params", 1,
                f"{base} 价格带 在售车型 filter", scope)
        pool.extend(list(scope.get("items") or []))
        evidence.extend(list(scope.get("items") or []))

    seen_evidence.update(
        str(item.get("receipt") or f"{item.get('title')}|{item.get('tier')}")
        for item in evidence
    )
    section_results: dict[str, dict[str, Any]] = {}
    for phase in [item for item in phases if item["kind"] == "section"]:
        section = phase["section"]
        prior: list[dict[str, Any]] = []
        hits = 0
        calls = 0
        for tool in section["tools"]:
            tool_hits = 0
            for round_no in range(1, MAX_ROUNDS + 1):
                query = base if round_no == 1 else _derive_query(section, base, prior)
                query = f"{query} {section['keywords'][0]}".strip()
                data = tool_runner(tool, query)
                calls += 1
                items = _record(ledger, phase["id"], section["id"], tool, round_no, query, data)
                if items:
                    prior = items
                    hits += len(items)
                    tool_hits += len(items)
                    # 章节底座命中必须进入总证据池；否则 KB/联网只在章节里可见，
                    # 下游 collector 会误判为 0 命中。
                    for item in items:
                        key = str(item.get("receipt") or
                                  f"{item.get('title')}|{item.get('tier')}")
                        if key in seen_evidence:
                            continue
                        seen_evidence.add(key)
                        evidence.append(item)
                    break  # 该底座首轮已命中，换下一个底座（保证三源都尝试）
                # 空召回：换词重试，最多 MAX_ROUNDS 轮
        insufficient = hits < section["min_hits"]
        section_results[section["id"]] = {"section": section, "calls": calls,
                                          "hits": hits, "insufficient": insufficient,
                                          "evidence": prior}
        if insufficient:
            gaps.append({"section": section["id"], "name": section["name"],
                         "reason": f"工具调用 {calls} 次仅命中 {hits} 条 < {section['min_hits']}"})

    competition = tool_runner("sales", f"{base} 竞品 近12个月 销量")
    _record(ledger, "s4_competition", "competition", "sales", 1, f"{base} 竞品 近12个月 销量", competition)
    evidence.extend(list(competition.get("items") or []))

    conflict_cards = _conflict_cards(evidence)
    corrections = _self_correct(claims or [], evidence)

    chapters: list[dict[str, Any]] = []
    for phase in [item for item in phases if item["kind"] == "write"]:
        section = phase["section"]
        result = section_results[section["id"]]
        lines = [f"## {section['name']}"]
        facts = cited = 0
        if result["insufficient"] or not result["evidence"]:
            lines.append(f"- 缺口：证据不足（最小命中 {section['min_hits']} 未达），本节只报缺口。")
        for item in result["evidence"][:5]:
            facts += 1
            if item.get("receipt"):
                cited += 1
            lines.append(f"- {item.get('title')}：{item.get('snippet')}"
                         f"（来源：{item.get('title')}，{item.get('as_of') or '时点未标'}，"
                         f"回执 {item.get('receipt') or '缺回执'}，层级 {item.get('tier') or '未标'}）")
        chapters.append({"section": section["id"], "name": section["name"],
                         "markdown": "\n".join(lines), "facts": facts, "cited": cited})

    matrix_rows = [{
        "model": item.get("title") or "",
        "guide_price": item.get("guide_price") or item.get("value") or "",
        "wheelbase": item.get("wheelbase") or "",
        "sales_12m": item.get("sales_12m") or "",
        "receipt_id": item.get("receipt") or "",
        "as_of": item.get("as_of") or "",
        "source_tier": item.get("tier") or "",
    } for item in pool[:12]]

    total_facts = sum(chapter["facts"] for chapter in chapters)
    total_cited = sum(chapter["cited"] for chapter in chapters)
    inline_rate = round(total_cited / total_facts, 4) if total_facts else 0.0

    result = {
        "question": question,
        "constraints": constraints,
        "plan": plan_spec,
        "phases": phases,
        "ledger": ledger,
        "resolved_entity": resolved_entity,
        "steps": steps,
        "sections": list(section_results.values()),
        "section_applicability": applicability["sections"],
        "applicability_warning": applicability["warning"],
        "evidence": evidence,
        "chapters": chapters,
        "matrix": matrix_rows,
        "conflict_cards": conflict_cards,
        "corrections": corrections,
        "gaps": gaps,
        "inline_source_rate": inline_rate,
        "data_boundary": _data_boundary(evidence, gaps),
    }
    result["validation"] = validate_skeleton(result)
    return result


def validate_skeleton(result: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    phases = result.get("phases") or []
    checks.append({"name": "阶段数≥8", "ok": len(phases) >= 8, "value": len(phases)})
    plan_steps = (result.get("plan") or {}).get("steps") or []
    checks.append({"name": "计划含6步且每步标底座",
                   "ok": len(plan_steps) >= 6 and all(step.get("bases") for step in plan_steps),
                   "value": len(plan_steps)})
    per_section: dict[str, int] = {}
    for row in result.get("ledger") or []:
        if str(row.get("status") or "") == "not_applicable":
            continue
        if str(row.get("phase", "")).startswith("p"):
            per_section[row.get("section")] = per_section.get(row.get("section"), 0) + 1
    min_calls = min(per_section.values()) if per_section else 0
    checks.append({"name": "每板块≥3次工具调用", "ok": min_calls >= 3, "value": per_section})
    na_expected = {
        sid for sid, row in (result.get("section_applicability") or {}).items()
        if row.get("status") == "not_applicable"
    }
    na_ledger = {row.get("section") for row in result.get("ledger") or []
                 if row.get("status") == "not_applicable"}
    checks.append({"name": "不适用板块台账标注", "ok": na_expected <= na_ledger,
                   "value": {"expected": sorted(na_expected), "ledger": sorted(na_ledger)}})
    checks.append({"name": "正文内联来源率≥80%",
                   "ok": float(result.get("inline_source_rate") or 0) >= 0.8,
                   "value": result.get("inline_source_rate")})
    checks.append({"name": "数据边界声明存在", "ok": bool(result.get("data_boundary")),
                   "value": bool(result.get("data_boundary"))})
    matrix = result.get("matrix") or []
    verifiable = bool(matrix) and all(
        row.get("receipt_id") and row.get("as_of") and row.get("source_tier") for row in matrix)
    checks.append({"name": "矩阵可验收", "ok": verifiable, "value": len(matrix)})
    return {"passed": all(check["ok"] for check in checks), "checks": checks}


def _bar(value: float, total: float, width: int = 16) -> str:
    if not total:
        return ""
    return "█" * max(1, int(round(width * value / total)))


DEMAND_MIN_UNITS = 500  # 与 factsheet 既有「优先空位」判据一致


def _falsify_gaps(matrix: dict[str, Any]) -> dict[str, Any]:
    """逐格三问验伪：同格是否已有在售、是否有需求证据、是否仅数据缺失。"""
    occupied = list(matrix.get("occupied") or [])
    candidates = list(matrix.get("empty_validated") or [])
    occ_by_key = {str(item.get("key") or ""): item for item in occupied}
    rows: list[dict[str, Any]] = []
    for item in candidates:
        key = str(item.get("key") or "")
        demand = item.get("non_boxy_sales")
        names = list(item.get("non_boxy_demand") or [])
        existing = occ_by_key.get(key)
        if existing:
            verdict, reason = "伪机会", "同格已有 AUTO_BOXY 在售车系，矩阵判定冲突"
        elif demand is None or not names:
            verdict, reason = "证据空白", "同格无需求侧证据，不得进入结论"
        elif int(demand or 0) >= DEMAND_MIN_UNITS:
            verdict, reason = "真机会", f"同格非方盒子月零售 {demand}≥{DEMAND_MIN_UNITS}，且无方盒子在售"
        else:
            verdict, reason = "伪需求", f"同格非方盒子月零售 {demand}<{DEMAND_MIN_UNITS}，需求不足以支撑机会"
        rows.append({
            "key": key, "price": item.get("price"), "size": item.get("size"),
            "seats": item.get("seats"), "powertrain": item.get("powertrain"),
            "existing_boxy": list(existing.get("boxy_series") or []) if existing else [],
            "demand_units": int(demand) if demand is not None else None,
            "demand_names": names[:5],
            "verdict": verdict, "reason": reason,
        })
    summary = {
        "candidates": len(rows),
        "true_opportunities": sum(1 for r in rows if r["verdict"] == "真机会"),
        "pseudo_demand": sum(1 for r in rows if r["verdict"] == "伪需求"),
        "evidence_blank": sum(1 for r in rows if r["verdict"] == "证据空白"),
        "cut": [r for r in rows if r["verdict"] != "真机会"],
        "empty_raw_count": int(matrix.get("empty_raw_count") or 0),
        "no_demand_cells": max(0, int(matrix.get("empty_raw_count") or 0) - len(rows)),
        "demand_threshold": DEMAND_MIN_UNITS,
    }
    return {"rows": rows, "summary": summary}


def _hypotheses(universe: dict[str, Any], sales: dict[str, Any],
                pool: list[dict[str, Any]]) -> list[dict[str, Any]]:
    matrix = universe.get("matrix") or {}
    occupied = list(matrix.get("occupied") or [])
    falsified = _falsify_gaps(matrix)
    true_opps = [row for row in falsified["rows"] if row["verdict"] == "真机会"]
    auto = [row for row in pool if row.get("boxy_flag") == "AUTO_BOXY"]
    sales_map = {str(row.get("series") or ""): row for row in (sales.get("series") or [])}
    priced = [(name, sales_map[name]["total"]) for name in
              (str(row.get("series") or "") for row in auto) if name in sales_map]
    priced.sort(key=lambda item: item[1], reverse=True)
    top3 = priced[:3]
    top3_share = (sum(v for _, v in top3) / sum(v for _, v in priced)) if priced else 0.0
    empty_ev = "；".join(
        f"{item.get('price')}×{item.get('size')}×{item.get('seats')}×{item.get('powertrain')}"
        f"（非方盒子需求 {item.get('demand_units')}）" for item in true_opps[:3]) or "无"
    occ_2022 = sum(1 for item in occupied if item.get("price") == "20-22.5万")
    occ_2225 = sum(1 for item in occupied if item.get("price") == "22.5-25万")
    opp_2022 = sum(1 for item in true_opps if item.get("price") == "20-22.5万")
    opp_2225 = sum(1 for item in true_opps if item.get("price") == "22.5-25万")
    ev_empty = [item for item in true_opps if "纯电" in str(item.get("powertrain"))]
    summary = falsified["summary"]

    h1 = {
        "id": "H1", "hypothesis": "20-25 万方盒子存在供给空位",
        "conclusion": "支持" if true_opps else "推翻",
        "basis": (f"候选 {summary['candidates']} 个，验伪后 {len(true_opps)} 个真机会"
                  f"（伪需求 {summary['pseudo_demand']}、证据空白 {summary['evidence_blank']}）；例：{empty_ev}"),
        "confidence": "中" if true_opps else "低", "counter": False,
        "downgrade": {"if": "真机会 <3 或真机会需求合计 <1500", "then": "H1 降级为证据不足"},
    }
    h2 = {
        "id": "H2", "hypothesis": "该价格带方盒子已饱和（反方）",
        "conclusion": "推翻" if true_opps else "支持",
        "basis": (f"仍有 {len(true_opps)} 个真机会、{len(occupied)} 个已占位；"
                  "若饱和应无真机会"),
        "confidence": "中" if true_opps else "低", "counter": True,
        "downgrade": {"if": "真机会 <3", "then": "H2 的推翻结论降级为证据不足"},
    }
    if top3_share >= 0.6:
        h3c, h3conf = "支持", "低"
    elif top3_share >= 0.4:
        h3c, h3conf = "证据不足", "低"
    else:
        h3c, h3conf = "推翻", "低"
    h3 = {
        "id": "H3", "hypothesis": "方盒子销量高度集中在少数车系",
        "conclusion": h3c,
        "basis": (f"方盒子近12月销量 Top3：" + "、".join(f"{n} {v}" for n, v in top3)
                  + f"，合计占比 {top3_share:.0%}"),
        "confidence": h3conf, "counter": False,
        "downgrade": {"if": "Top3 合计占比 <40%", "then": "H3 降级为不集中"},
    }
    h4_downgraded = opp_2225 >= opp_2022
    h4 = {
        "id": "H4", "hypothesis": "22.5-25 万供给明显少于 20-22.5 万",
        "conclusion": ("证据不足" if h4_downgraded
                       else ("支持" if occ_2225 < occ_2022 else "推翻")),
        "basis": (f"已占位格：20-22.5万 {occ_2022} 个，22.5-25万 {occ_2225} 个；"
                  f"验伪后真机会 {opp_2022}/{opp_2225}"
                  + ("；降级触发：22.5-25 真机会不少于 20-22.5" if h4_downgraded else "")),
        "confidence": "中", "counter": False,
        "downgrade": {"if": "22.5-25 万真机会 ≥ 20-22.5 万真机会", "then": "H4 降级为不支持"},
    }
    h5 = {
        "id": "H5", "hypothesis": "纯电方盒子在 20-25 万存在空位",
        "conclusion": "支持" if ev_empty else "证据不足",
        "basis": (f"纯电真机会 {len(ev_empty)} 个；例："
                  + ("；".join(f"{i.get('price')}×{i.get('size')}×{i.get('seats')}" for i in ev_empty[:3])
                     or "无")),
        "confidence": "中" if ev_empty else "低", "counter": False,
        "downgrade": {"if": "纯电真机会 <2", "then": "H5 降级为证据不足"},
    }
    return [h1, h2, h3, h4, h5]


def _caliber(constraints: dict[str, Any], narrow: dict[str, Any],
             wide: dict[str, Any],
             coverage: dict[str, Any] | None = None) -> dict[str, Any]:
    def count(universe: dict[str, Any]) -> int:
        return sum(1 for row in (universe.get("series") or [])
                   if row.get("boxy_flag") in {"AUTO_BOXY", "MANUAL_REVIEW"})

    narrow_count, wide_count = count(narrow), count(wide or narrow)
    boundary: list[str] = []
    for row in (wide or {}).get("series") or []:
        try:
            lo, hi = float(row.get("price_lo") or 0), float(row.get("price_hi") or 0)
        except (TypeError, ValueError):
            continue
        if (hi and hi < 20.0) or (lo and lo > 25.0):
            name = str(row.get("series") or "")
            if name and name not in boundary:
                boundary.append(name)
    cov = coverage or {}
    detail_month = cov.get("detail_latest_complete") or "2026-05"
    xl_month = cov.get("xl_latest") or ""
    latest = cov.get("latest") or detail_month
    if xl_month:
        as_of = (f"{latest}（库内最新月；明细完整口径至 {detail_month}，"
                 f"2026-06 起为 xl16888 第三方推定零售）")
        sales_text = (
            f"上险零售（完整口径）截至 {detail_month}；2026-06~{xl_month} 为 xl16888 "
            "retail_inferred 第三方推定零售，两段不求和、不算环比；不得称为行业综合销量"
        )
    else:
        as_of = f"{detail_month}（库内最新月）"
        sales_text = f"上险零售，截至库内最新月 {detail_month}；不得称为行业综合销量"
    return {
        "category": "方盒子 SUV：AUTO_BOXY 几何代理判定；46 个待人工复核单列，不计入格子判定",
        "price_band": (f"窄口径 20–25 万（{narrow_count} 款）；宽口径 19.5–25.5 万（{wide_count} 款）；"
                       "两套分列，不混用、不相减、不取平均"),
        "as_of": as_of,
        "powertrain": "纯电 / 插混 / 燃油（台账 powertrain_class 三分类）",
        "sales": sales_text,
        "detail_month": detail_month, "xl_month": xl_month, "latest_month": latest,
        "narrow_count": narrow_count, "wide_count": wide_count, "boundary": boundary,
    }


def _counter_arguments() -> list[dict[str, str]]:
    return [
        {"id": "C1", "claim": "大盘份额高不等于细分空位",
         "trigger": "20–25 万方盒子大盘份额连续 2 个季度下滑 >5pp",
         "downgrade": "H1 由真机会降级为结构性空位待验证"},
        {"id": "C2", "claim": "非方盒子需求代理可能失真",
         "trigger": "真机会同格需求中单一非方盒子车系占比 >50%，或同格需求 <500 辆/月",
         "downgrade": "该格由真机会降级为伪需求"},
        {"id": "C3", "claim": "供给窗口可能在 6 个月内关闭",
         "trigger": "6 个月内 ≥3 款方盒子新车进入同一格",
         "downgrade": "该格由真机会降级为窗口关闭"},
    ]


def _cite(receipt: str) -> str:
    """内联引用：只渲染真实回执号，占位符（RCPT-*-*）一律不写。"""
    receipt = str(receipt or "")
    return f"[{receipt}]" if receipt.count("-") >= 2 and "*" not in receipt else ""


def _run_coro(coro: Any) -> Any:
    """同步上下文里执行协程；已有事件循环时移到独立线程，避免重复实现。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _fetch_web_bodies(items: list[dict[str, Any]]) -> dict[str, Any]:
    """五步稿正文穿透：复用 DAG 的 fetch_web_bodies（去重/上限/逐条记账）。"""
    from utils.research_pipeline import fetch_body_sync, fetch_web_bodies

    async def _run() -> dict[str, Any]:
        async def _fetch(url: str) -> tuple[str, float]:
            return await asyncio.to_thread(fetch_body_sync, url)

        return await fetch_web_bodies(items, _fetch)

    return _run_coro(_run())


def _step5_report(base: str, constraints: dict[str, Any], pool: list[dict[str, Any]],
                  sales: dict[str, Any], hypotheses: list[dict[str, Any]],
                  step3: dict[str, Any], gaps: list[dict[str, Any]],
                  *, falsified: dict[str, Any] | None = None,
                  caliber: dict[str, Any] | None = None,
                  counter_args: list[dict[str, str]] | None = None,
                  wide: dict[str, Any] | None = None,
                  source_audit: dict[str, Any] | None = None) -> str:
    auto = [row for row in pool if row.get("boxy_flag") == "AUTO_BOXY"]
    inband = [row for row in auto if str(row.get("price_subband") or "") in {"20-22.5万", "22.5-25万"}]
    sales_map = {str(row.get("series") or ""): row for row in (sales.get("series") or [])}
    pool_map = {str(row.get("series") or ""): row for row in pool}
    by_band: dict[str, int] = {}
    by_band_receipt: dict[str, str] = {}
    for row in inband:
        band = str(row.get("price_subband") or "价格未知")
        by_band[band] = by_band.get(band, 0) + 1
        if band not in by_band_receipt:
            by_band_receipt[band] = str(row.get("receipt") or "")
    total_band = sum(by_band.values()) or 1
    ranked = sorted(
        ((str(row.get("series") or ""),
          sales_map.get(str(row.get("series") or ""), {}).get("total", 0),
          sales_map.get(str(row.get("series") or ""), {}).get("latest_month", ""),
          sales_map.get(str(row.get("series") or ""), {}).get("latest_volume", ""),
          sales_map.get(str(row.get("series") or ""), {}).get("receipt", ""))
         for row in auto), key=lambda item: item[1], reverse=True)
    max_sales = max((item[1] for item in ranked), default=1) or 1
    caliber = caliber or {}
    falsified = falsified or {"rows": [], "summary": {}}
    counter_args = counter_args or []
    summary = falsified.get("summary") or {}
    detail_month = caliber.get("detail_month") or "2026-05"
    xl_month = caliber.get("xl_month") or ""
    latest_month = caliber.get("latest_month") or detail_month
    lines = [
        f"# {base}：五步取证稿",
        "",
        "## 0. 口径声明（固定五要素）",
        f"- 品类定义：{caliber.get('category') or '未锁定'}",
        f"- 价格带：{caliber.get('price_band') or '未锁定'}",
        f"- 时间时点：{caliber.get('as_of') or detail_month}",
        f"- 动力范围：{caliber.get('powertrain') or '纯电/插混/燃油'}",
        f"- 销量口径：{caliber.get('sales') or f'上险零售，截至 {detail_month}'}",
        f"- 缺口：{'；'.join(g.get('reason', '') for g in gaps[:5]) or '无'}",
        "",
        "## 1. 价格带分布（图1）",
        "| 价格子段 | 方盒子车系数 | 占比 | 分布 | 回执 |",
        "|---|---|---|---|---|",
    ]
    for band, count in sorted(by_band.items()):
        lines.append(f"| {band} | {count} | {count / total_band:.0%} | {_bar(count, total_band)} | "
                     f"{_cite(by_band_receipt.get(band)) or '—'} |")
    boundary = list(caliber.get("boundary") or [])
    band_receipts = [_cite(v) for v in list(by_band_receipt.values())[:5] if _cite(v)]
    lines += ["", f"> 20–25万内 {len(inband)} 个 AUTO_BOXY；另有 {len(auto) - len(inband)} 个价格未知或低于20万未计入。",
              f"> 宽口径另含边界车 {len(boundary)} 款（整段在 20–25 万外、但在 19.5–25.5 万内）："
              f"{'、'.join(boundary[:8]) or '无'}；窄/宽两套数不混用、不相减、不取平均。",
              "> 来源：价格权益台账 + 工信部公告；回执：" + ("、".join(band_receipts) or "本次无回执"), "",
              "## 2. 逐车销量对比（图2，方盒子 Top10）",
              f"| 车系 | 上险近12月（至 {detail_month}） | 最新月（{latest_month}） | 对比 | 回执 |",
              "|---|---|---|---|---|"]
    for name, total, latest, volume, rcpt in ranked[:10]:
        lines.append(f"| {name} | {total:,} | {latest or '时序缺失'} / {volume if volume != '' else '—'} | "
                     f"{_bar(total, max_sales)} | {_cite(rcpt) or '—'} |")
    lines += ["", "> 来源：上险零售 `public.new_car_monthly_sales_detail`（至 "
              f"{detail_month}）"
              + (f" + xl16888 第三方推定零售（2026-06~{xl_month}，口径断点不求和）" if xl_month else "")
              + "；回执：" + "、".join(_cite(item[4]) for item in ranked[:10] if _cite(item[4])), "",
              "## 3. 空位矩阵与验伪（图3）", "| 价格 | 尺寸 | 座位 | 动力 | 状态 | 代表车系/需求 | 回执 |",
              "|---|---|---|---|---|---|---|"]
    matrix = step3.get("matrix") or {}
    for item in (matrix.get("occupied") or [])[:6]:
        receipts = [str((pool_map.get(name) or {}).get("receipt") or "")
                    for name in (item.get("boxy_series") or [])]
        lines.append(f"| {item.get('price')} | {item.get('size')} | {item.get('seats')} | "
                     f"{item.get('powertrain')} | 已占 | {'、'.join(item.get('boxy_series') or [])} | "
                     f"{'、'.join(_cite(x) for x in receipts[:2] if _cite(x)) or '—'} |")
    for item in (matrix.get("empty_validated") or [])[:6]:
        demand = "；".join(item.get("non_boxy_demand") or [])[:40]
        lines.append(f"| {item.get('price')} | {item.get('size')} | {item.get('seats')} | "
                     f"{item.get('powertrain')} | 待验伪 | {demand} | — |")
    lines += ["", "### 3.1 逐格验伪（三问：同格在售 / 需求证据 / 是否仅数据缺失）",
              "| 格子 | 同格方盒子 | 需求(辆/月) | 验伪结论 | 理由 | 回执 |", "|---|---|---|---|---|---|"]
    for row in falsified.get("rows") or []:
        demand = row.get("demand_units")
        key_text = str(row.get("key") or "").replace("|", "·")
        receipts = [str((pool_map.get(name) or {}).get("receipt") or "")
                    for name in (row.get("existing_boxy") or [])]
        lines.append(f"| {key_text} | {'、'.join(row.get('existing_boxy') or []) or '无'} | "
                     f"{demand if demand is not None else '缺失'} | **{row.get('verdict')}** | {row.get('reason')} | "
                     f"{'、'.join(_cite(x) for x in receipts[:2] if _cite(x)) or '—'} |")
    cut = summary.get("cut") or []
    cut_text = "；".join(
        f"{str(r.get('key') or '').replace('|', '·')}（{r.get('reason')}）" for r in cut) or "无"
    lines += ["", f"> 候选 {summary.get('candidates', 0)} 个：真机会 {summary.get('true_opportunities', 0)}、"
              f"伪需求 {summary.get('pseudo_demand', 0)}、证据空白 {summary.get('evidence_blank', 0)}；"
              f"另有 {summary.get('no_demand_cells', 0)} 个空网格无需求数据（证据空白，不作为候选）。",
              f"> 被砍掉：{cut_text}",
              f"> 来源：空位矩阵判定（价格×尺寸×座位×动力）；时点：{detail_month}（上险完整口径，"
              "位置矩阵固定用该月）；口径：同格有非方盒子需求但无方盒子在售；需求阈值 ≥500 辆/月。", "",
              "## 4. 假设验证表（H1..Hn）",
              "| 编号 | 假设 | 结论 | 依据 | 置信度 | 降级条件 | 依据回执 |", "|---|---|---|---|---|---|---|"]
    for h in hypotheses:
        downgrade = h.get("downgrade") or {}
        cited = [str((sales_map.get(name) or {}).get("receipt") or "")
                 for name in [item[0] for item in ranked[:3]]]
        lines.append(f"| {h['id']} | {h['hypothesis']} | **{h['conclusion']}** | {h['basis']} | "
                     f"{h['confidence']} | 若 {downgrade.get('if', '')}，则 {downgrade.get('then', '')} | "
                     f"{'、'.join(_cite(x) for x in cited[:2] if _cite(x)) or '—'} |")
    lines += ["", "## 5. 反方专章与降级条件",
              "| # | 最强反驳 | 可观测触发条件（指标+阈值） | 触发后降级 |", "|---|---|---|---|"]
    for item in counter_args:
        lines.append(f"| {item.get('id')} | {item.get('claim')} | {item.get('trigger')} | {item.get('downgrade')} |")
    lines += ["", "## 6. 来源与缺口", ""]
    for source, info in (step3.get("sources") or {}).items():
        lines.append(f"- {source}：命中 {info.get('hits', 0)} 条；状态 {info.get('status')}"
                     + (f"；错误 {info.get('error')}" if info.get("error") else ""))
    audit = source_audit or {}
    if audit:
        lines.append(
            f"- 取证盘点：独立来源（去重回执）{audit.get('distinct_sources', 0)} 个；"
            f"分渠道 {audit.get('by_channel', {})}；工具调用 {audit.get('calls', {})}。")
    web_fetch = ((step3.get("sources") or {}).get("web") or {}).get("fetch") or {}
    if web_fetch:
        lines.append(
            f"- 正文穿透：尝试 {web_fetch.get('attempted', 0)}、成功 {web_fetch.get('ok', 0)}、"
            f"空正文 {web_fetch.get('empty', 0)}、失败 {web_fetch.get('error', 0)}、"
            f"标题/URL 去重 {web_fetch.get('deduped', 0)}、超上限未抓 {web_fetch.get('skipped_over_limit', 0)}。")
    excerpts = list(step3.get("web_excerpts") or [])
    if excerpts:
        lines += ["", "### 6.1 公网原文摘录（正文穿透，按回执可回溯）"]
        for item in excerpts[:8]:
            text = re.sub(r"\s+", " ", str(item.get("page_text") or ""))[:90]
            lines.append(
                f"- {_cite(str(item.get('receipt') or ''))}｜{str(item.get('title') or '')[:36]}｜"
                f"{str(item.get('locator') or '')[:80]}｜「{text}…」")
    for gap in gaps:
        lines.append(f"- 缺口：{gap.get('name')}（{gap.get('reason')}）")
    return "\n".join(lines)


def _channel_of(receipt: str) -> str:
    for prefix, channel in (
        ("RCPT-SALES12", "销量"), ("RCPT-SALES", "销量"),
        ("RCPT-PRICE", "参数/价格"), ("RCPT-MIIT", "参数/价格"), ("RCPT-SK-P", "参数/价格"),
        ("RCPT-SK-K", "知识库"), ("RCPT-KB", "知识库"),
        ("RCPT-SK-W", "联网"), ("RCPT-WEB", "联网"),
    ):
        if receipt.upper().startswith(prefix.upper()):
            return channel
    return "其他"


_CITATION_RE = re.compile(r"RCPT-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*-[0-9a-fA-F]{10}")


def _source_audit(evidence: list[dict[str, Any]], ledger: list[dict[str, Any]],
                  sales: dict[str, Any]) -> dict[str, Any]:
    """取证盘点：去重回执数、分渠道分布、工具调用次数。"""
    receipts = [str(item.get("receipt") or "") for item in evidence
                if item.get("receipt") and "*" not in str(item.get("receipt"))]
    distinct = sorted(set(receipts))
    by_channel: dict[str, int] = {}
    for receipt in distinct:
        channel = _channel_of(receipt)
        by_channel[channel] = by_channel.get(channel, 0) + 1
    calls: dict[str, int] = {}
    for row in ledger:
        tool = str(row.get("tool") or "unknown")
        calls[tool] = calls.get(tool, 0) + 1
    budget = sales.get("query_budget") or {}
    return {
        "distinct_sources": len(distinct),
        "by_channel": by_channel,
        "receipts_sample": distinct[:30],
        "calls": calls,
        "models_queried": len({str(item.get("series") or "") for item in (sales.get("series") or [])}),
        "series_with_timeline": sum(1 for item in (sales.get("series") or [])
                                    if int(item.get("months_count") or 0) >= 12),
        "series_missing_timeline": int(budget.get("models_missing_timeline_count") or 0),
        "series_stale": int(budget.get("models_stale_count") or 0),
    }


def _density(report_md: str, audit: dict[str, Any],
             chart_basis: dict[str, bool] | None = None) -> dict[str, Any]:
    """成稿密度核对：低于阈值只进披露，不改判验收、不返工。

    ``chart_basis`` 给定时，只有确有数据支撑的图才计数；有图无数据进披露。
    """
    labels = {"fig1_price_band": "（图1", "fig2_sales_top10": "（图2", "fig3_gap_matrix": "（图3"}
    if chart_basis is None:
        charts = sum(1 for label in labels.values() if label in report_md)
        unsupported: list[str] = []
    else:
        charts = sum(1 for key, label in labels.items()
                     if label in report_md and chart_basis.get(key, False))
        unsupported = [key for key, label in labels.items()
                       if label in report_md and not chart_basis.get(key, False)]
    values = {
        "independent_sources": int(audit.get("distinct_sources") or 0),
        "inline_citations": len(_CITATION_RE.findall(report_md)),
        "charts": charts,
    }
    thresholds = {"independent_sources": 8, "inline_citations": 20, "charts": 2}
    shortfalls = [key for key, value in values.items() if value < thresholds[key]]
    disclosures = [
        f"密度未达阈值：{key}={values[key]} < {thresholds[key]}，按披露交付不返工"
        for key in shortfalls
    ] + [f"图表无数据支撑：{key}，不得作为结论依据" for key in unsupported]
    return {
        "values": values,
        "thresholds": thresholds,
        "shortfalls": shortfalls,
        "chart_basis": chart_basis or {},
        "unsupported_charts": unsupported,
        "disclosures": disclosures,
    }


def latest_expected_month(sales_items: list[dict[str, Any]]) -> str:
    """报告实际呈现的最新月：各实体库内最新月的最大值。"""
    months = [str(item.get("latest_month") or "") for item in sales_items]
    months = [month for month in months if len(month) == 7 and month[4] == "-"]
    return max(months) if months else ""


def _deck_pages(base: str, constraints: dict[str, Any], pool: list[dict[str, Any]],
                sales_items: list[dict[str, Any]], hypotheses: list[dict[str, Any]],
                falsified: dict[str, Any], counter_args: list[dict[str, str]],
                audit: dict[str, Any], gaps: list[dict[str, Any]],
                coverage: dict[str, Any], chart_basis: dict[str, bool],
                web_fetch: dict[str, Any], boundary: list[str] | None = None) -> list[dict[str, Any]]:
    """逐页策划：一页=一个章节，标题为判断句，每页给一条证据与可回溯引用。"""
    auto = [row for row in pool if row.get("boxy_flag") == "AUTO_BOXY"]
    inband = [row for row in auto
              if str(row.get("price_subband") or "") in {"20-22.5万", "22.5-25万"}]
    by_band: dict[str, int] = {}
    by_band_receipt: dict[str, str] = {}
    for row in inband:
        band = str(row.get("price_subband") or "价格未知")
        by_band[band] = by_band.get(band, 0) + 1
        if band not in by_band_receipt:
            by_band_receipt[band] = str(row.get("receipt") or "")
    top_band = max(by_band.items(), key=lambda kv: kv[1], default=("", 0))
    band_total = sum(by_band.values()) or 1
    sales_map = {str(item.get("series") or ""): item for item in (sales_items or [])}
    ranked = sorted(
        ((str(row.get("series") or ""),
          int((sales_map.get(str(row.get("series") or "")) or {}).get("total") or 0),
          str((sales_map.get(str(row.get("series") or "")) or {}).get("receipt") or ""))
         for row in auto), key=lambda item: item[1], reverse=True)
    top10 = ranked[:10]
    top10_total = sum(item[1] for item in top10)
    summary = (falsified or {}).get("summary") or {}
    n_refuted = sum(1 for h in hypotheses if h.get("conclusion") == "推翻")
    n_hold = len(hypotheses) - n_refuted
    latest = coverage.get("latest") or latest_expected_month(sales_items) or ""
    detail_month = str(constraints.get("detail_month") or "2026-05")
    pool_receipts = [str(row.get("receipt") or "") for row in pool[:3] if row.get("receipt")]
    audit_receipts = [str(x) for x in (audit.get("receipts_sample") or [])[:3]]
    instrument = "、".join(_cite(x) for x in pool_receipts[:2] if _cite(x))

    def cites(*rows: str) -> str:
        values = [str(x) for x in rows if str(x)]
        return "、".join(_cite(x) for x in values[:6] if _cite(x))

    pages = [
        {"kicker": "0 口径声明", "title":
            f"口径锁定：{constraints.get('price_band_label') or '20-25万'} "
            f"{constraints.get('category') or '品类'}，销量基于上险零售（至 {detail_month}）"
            + (f" + xl16888（至 {latest}）" if latest and latest != detail_month else ""),
         "evidence": [f"动力范围 {constraints.get('powertrain') or '纯电/插混/燃油'}；"
                      f"销量口径 上险零售，口径断点不求和"],
         "cites": instrument},
        {"kicker": "1 价格带分布", "title":
            f"价格带分布：20-25 万内 {len(inband)} 款方盒子，"
            f"{top_band[0] or '主力子段'}占 {top_band[1] / band_total:.0%}",
         "evidence": [f"宽口径另含边界车 {len(boundary or [])} 款，"
                      f"窄宽两套数不混用、不相减"],
         "cites": cites(*by_band_receipt.values()),
         "chart": {"name": "方盒子车系数", "categories": list(by_band),
                   "series": [{"name": "车系数", "data": list(by_band.values())}],
                   "caption": "按价格子段统计 AUTO_BOXY 车系数"}
         if chart_basis.get("fig1_price_band") else None},
        {"kicker": "2 逐车销量", "title":
            f"销量集中度：方盒子 Top10 近 12 月合计 {top10_total:,} 辆，"
            f"{top10[0][0] if top10 else '—'} 居首 {top10[0][1] if top10 else 0:,} 辆",
         "evidence": [f"逐车序列逐月标口径来源；落后或不足 12 月的车系已显式标「时序缺失」"],
         "cites": cites(*[item[2] for item in top10]),
         "chart": {"name": "近12月销量", "categories": [item[0] for item in top10],
                   "series": [{"name": "近12月销量（辆）", "data": [item[1] for item in top10]}],
                   "caption": f"数据至 {latest or detail_month}，跨口径断点不求和"}
         if chart_basis.get("fig2_sales_top10") and top10 else None},
        {"kicker": "3 空位验伪", "title":
            f"空位验伪：{summary.get('candidates', 0)} 个候选格中真机会 "
            f"{summary.get('true_opportunities', 0)}、伪需求 {summary.get('pseudo_demand', 0)}、"
            f"证据空白 {summary.get('evidence_blank', 0)}",
         "evidence": [f"验伪三问：同格在售 / 需求 ≥500 辆每月 / 是否仅数据缺失；"
                      f"{summary.get('no_demand_cells', 0)} 个空网格无需求数据"],
         "cites": cites(*[str(row.get('receipt') or '') for row in pool[:3]]),
         "table": {"header": ["验伪结论", "格数"],
                   "rows": [["真机会", summary.get("true_opportunities", 0)],
                            ["伪需求", summary.get("pseudo_demand", 0)],
                            ["证据空白", summary.get("evidence_blank", 0)],
                            ["无需求空网格", summary.get("no_demand_cells", 0)]]}},
        {"kicker": "4 假设验证", "title":
            f"假设检验：{len(hypotheses)} 条假设中 {n_hold} 条成立、{n_refuted} 条被推翻",
         "evidence": ["每条假设带依据、置信度与可观测降级条件（指标+阈值）"],
         "cites": cites(*audit_receipts)},
        {"kicker": "5 反方专章", "title":
            f"反方压力测试：{len(counter_args)} 条最强反驳均给出可观测降级触发条件",
         "evidence": ["触发条件为可观测指标+阈值，不是定性描述"],
         "cites": cites(*audit_receipts[1:3])},
        {"kicker": "6 来源与缺口", "title":
            f"取证盘点：独立来源 {audit.get('distinct_sources', 0)} 个、缺口 {len(gaps)} 项，"
            f"正文抓取成功 {web_fetch.get('ok', 0)}/{web_fetch.get('attempted', 0)} 条",
         "evidence": [f"缺口：{'；'.join(str(g.get('name')) for g in gaps[:3]) or '无'}"],
         "cites": cites(*audit_receipts)},
    ]
    return [page for page in pages if page.get("title")]


def run_five_step(question: str, constraints: dict[str, Any], tool_runner: ToolRunner,
                  universe_runner: Callable[[float, float], dict[str, Any]],
                  sales12_runner: Callable[[list[str]], dict[str, Any]],
                  artifact_dir: str | Path | None = None) -> dict[str, Any]:
    """竞品五步：全集枚举 → 逐车销量 → KB+联网 → H1..Hn → 成稿（图表+来源+pptx）。"""
    base = " ".join(part for part in (str(constraints.get("price_band_label") or ""),
                                      str(constraints.get("category") or "")) if part).strip() \
        or question[:40]
    ledger: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    steps: list[dict[str, Any]] = []

    price_lo = float(constraints.get("price_min") or 20.0)
    price_hi = float(constraints.get("price_max") or 25.0)
    try:
        wide_universe = universe_runner(max(0.0, price_lo - 0.5), price_hi + 0.5)
    except Exception:
        wide_universe = {}
    universe = universe_runner(price_lo, price_hi)
    pool = list(universe.get("series") or [])
    wide_pool = list((wide_universe or {}).get("series") or [])
    boundary: list[str] = []
    for row in wide_pool:
        try:
            lo, hi = float(row.get("price_lo") or 0), float(row.get("price_hi") or 0)
        except (TypeError, ValueError):
            continue
        if (hi and hi < 20.0) or (lo and lo > 25.0):
            name = str(row.get("series") or "")
            if name and name not in boundary:
                boundary.append(name)
    _record(ledger, "s1_universe", "universe", "params", 1, f"{base} 全集枚举",
            {"items": pool, "status": universe.get("status")})
    steps.append({"step": 1, "name": "品类×价格带全集枚举", "sources": ["价格台账", "工信部参数"],
                  "hits": len(pool), "narrow": len(pool), "wide": len(wide_pool),
                  "boundary": boundary,
                  "status": universe.get("status") or ("hit" if pool else "empty"),
                  "receipts": universe.get("receipts") or 0, "as_of": universe.get("as_of") or ""})
    evidence.extend(pool)
    if not pool:
        gaps.append({"section": "universe", "name": "在售车型全集", "reason": "STEP1 为空，停止"})
        return _fail_steps(question, constraints, {"steps": []}, [], ledger,
                           {"raw": base}, evidence, gaps, steps, "STEP1_NO_UNIVERSE")

    sales = sales12_runner([str(row.get("series") or "") for row in pool])
    sales_items = list(sales.get("series") or [])
    _record(ledger, "s2_sales", "sales", "sales", 1, f"{base} 逐车型近12月销量",
            {"items": sales_items, "status": sales.get("status")})
    steps.append({"step": 2, "name": "逐车型近12月销量", "sources": ["上险零售"],
                  "hits": len(sales_items), "status": sales.get("status") or ("hit" if sales_items else "empty"),
                  "period": sales.get("period_range") or ""})
    evidence.extend(sales_items)
    coverage = sales.get("coverage") or {}
    budget = sales.get("query_budget") or {}
    if budget.get("models_stale_count"):
        stale_sample = "、".join(str(x) for x in (budget.get("models_stale") or [])[:8])
        gaps.append({"section": "sales", "name": "销量时效",
                     "reason": (f"{budget['models_stale_count']} 个车系最新月落后库内应到月 "
                                f"{coverage.get('latest') or '未知'}（例：{stale_sample or '—'}）；"
                                "报告按各实体库内最新月标注，不冒充全市场最新月")})
    if budget.get("models_missing_timeline_count"):
        gaps.append({"section": "sales", "name": "时序缺失",
                     "reason": (f"{budget['models_missing_timeline_count']} 个车系不足 12 个月时序，"
                                "已逐车显式标注「时序缺失」，不参与趋势外推")})
    if not sales_items:
        gaps.append({"section": "sales", "name": "逐车型12月销量", "reason": "STEP2 为空，停止"})
        return _fail_steps(question, constraints, {"steps": []}, [], ledger,
                           {"raw": base}, evidence, gaps, steps, "STEP2_NO_SALES")

    step3_sources: dict[str, Any] = {}
    step3_query = f"{base} 竞争格局 新品投放 价格带变化"
    for tool in ("kb", "web"):
        data = tool_runner(tool, step3_query)
        items = _record(ledger, "s3_competition", "competition", tool, 1, step3_query, data)
        step3_sources[tool] = {
            "status": data.get("status") or ("hit" if items else "empty"),
            "hits": len(items),
            "error": str(data.get("error") or "")[:200],
            "top_items": [{"title": item.get("title"), "as_of": item.get("as_of"),
                           "receipt": item.get("receipt"), "tier": item.get("tier")}
                          for item in items[:3]],
        }
        evidence.extend(items)
    # 正文穿透：公网命中不回正文就只是摘要，复用 DAG 的去重/上限/逐条记账实现。
    web_items = [item for item in evidence
                 if str(item.get("receipt") or "").upper().startswith("RCPT-SK-W")
                 and item.get("locator")]
    web_fetch: dict[str, Any] = {"attempted": 0, "ok": 0, "empty": 0, "error": 0,
                                 "deduped": 0, "eligible": len(web_items), "failures": []}
    if web_items:
        try:
            web_fetch = _fetch_web_bodies(web_items)
        except Exception as exc:  # noqa: BLE001 - 抓取失败如实记账，不伪装成功
            web_fetch = {"attempted": len(web_items), "ok": 0, "empty": 0,
                         "error": len(web_items), "deduped": 0,
                         "failures": [{"url": "batch",
                                       "reason": f"{type(exc).__name__}: {exc}"[:160]}]}
    web_excerpts = [item for item in web_items if item.get("page_text")]
    step3_sources["web"]["fetch"] = web_fetch
    step3_sources["web"]["body_hits"] = len(web_excerpts)
    if web_fetch.get("attempted") and not web_fetch.get("ok"):
        gaps.append({"section": "web", "name": "正文穿透",
                     "reason": (f"尝试 {web_fetch.get('attempted')} 条，成功 0"
                                f"（空正文 {web_fetch.get('empty', 0)}、失败 {web_fetch.get('error', 0)}）；"
                                "报告只用检索摘要，未取得原文")})
    steps.append({"step": 3, "name": "竞争格局与投放节奏", "sources": ["kb", "web"],
                  "hits": {key: val["hits"] for key, val in step3_sources.items()},
                  "status": {key: val["status"] for key, val in step3_sources.items()},
                  "top_items": {key: val["top_items"] for key, val in step3_sources.items()},
                  "kb_error": step3_sources["kb"].get("error") or "",
                  "web_fetch": web_fetch, "web_body_hits": len(web_excerpts)})

    if sales.get("unmatched_models"):
        gaps.append({"section": "sales", "name": "车型名未匹配",
                     "reason": f"{len(sales.get('unmatched_models') or [])} 个销量车型名未匹配到 STEP1 车系（最多列 30）"})
    if step3_sources["kb"].get("status") != "hit":
        gaps.append({"section": "kb", "name": "知识库",
                     "reason": f"KB {step3_sources['kb'].get('status')} {step3_sources['kb'].get('error') or ''}".strip()})

    falsified = _falsify_gaps(universe.get("matrix") or {})
    caliber = _caliber(constraints, universe, wide_universe or universe, coverage)
    counter_args = _counter_arguments()
    hypotheses = _hypotheses(universe, sales, pool)
    steps.append({"step": 4, "name": "假设验证 H1..Hn", "sources": ["销量", "参数", "空位矩阵"],
                  "hits": len(hypotheses),
                  "refuted": sum(1 for h in hypotheses if h["conclusion"] == "推翻"),
                  "falsification": falsified["summary"],
                  "counter_arguments": len(counter_args), "table": hypotheses})

    source_audit = _source_audit(evidence, ledger, sales)
    step3_bundle = {"sources": step3_sources, "matrix": universe.get("matrix") or {},
                    "web_excerpts": web_excerpts}
    report_md = _step5_report(base, constraints, pool, sales, hypotheses, step3_bundle, gaps,
                              falsified=falsified, caliber=caliber,
                              counter_args=counter_args, wide=wide_universe,
                              source_audit=source_audit)
    matrix_basis = universe.get("matrix") or {}
    chart_basis = {
        "fig1_price_band": any(str(row.get("price_subband") or "") in {"20-22.5万", "22.5-25万"}
                               for row in pool),
        "fig2_sales_top10": any(int(item.get("total") or 0) > 0 for item in sales_items),
        "fig3_gap_matrix": bool(matrix_basis.get("occupied") or matrix_basis.get("empty_validated")),
    }
    density = _density(report_md, source_audit, chart_basis)
    if density["disclosures"]:
        report_md += "\n\n## 7. 交付披露（密度未达阈值，按披露交付不返工）\n" + "\n".join(
            f"- {item}" for item in density["disclosures"])
    cited = sum(1 for item in evidence
                if item.get("receipt") and str(item["receipt"]) in report_md)
    inline_rate = round(cited / len(evidence), 4) if evidence else 0.0
    artifact_dir = Path(artifact_dir) if artifact_dir else Path(tempfile.mkdtemp(prefix="five-step-"))
    artifact_dir.mkdir(parents=True, exist_ok=True)
    deck_plan = _deck_pages(base, constraints, pool, sales_items, hypotheses, falsified,
                            counter_args, source_audit, gaps, coverage, chart_basis,
                            web_fetch, boundary)
    pptx_info: dict[str, Any] = {}
    try:
        from utils.report_pptx import build_pptx_from_pages

        pptx_info = build_pptx_from_pages(
            deck_plan, artifact_dir / "report.pptx",
            footer=f"来源：五步取证稿｜{base}｜{latest_expected_month(sales_items) or ''}")
    except Exception as exc:  # noqa: BLE001 - pptx 失败如实记账，不影响 md 交付
        pptx_info = {"status": "error", "detail": f"{type(exc).__name__}: {exc}"[:160]}
    steps.append({"step": 5, "name": "成稿（图表+来源+pptx）", "sources": ["STEP1-4"],
                  "hits": report_md.count("（图"), "report_chars": len(report_md),
                  "density": density["values"], "source_audit": source_audit,
                  "deck_pages": len(deck_plan), "pptx": pptx_info})

    sales_map = {str(item.get("series") or ""): item for item in sales_items}
    sample_pool: list[dict[str, Any]] = []
    for row in pool:
        series = str(row.get("series") or "")
        hit = sales_map.get(series) or {}
        lo, hi = str(row.get("price_lo") or ""), str(row.get("price_hi") or "")
        price = f"{lo}-{hi}万" if lo and hi else (f"{lo}万" if lo else "")
        sample_pool.append({
            "brand": row.get("brand") or "",
            "model": series,
            "powertrain": row.get("powertrain") or "",
            "guide_price": price,
            "body_structure": row.get("body_structure") or "方盒子",
            "sales_12m": hit.get("total") or "",
            "sales_latest_month": hit.get("latest_month") or "",
            "sales_latest_volume": hit.get("latest_volume") if hit else "",
            "sales_caliber_break": hit.get("caliber_break") if hit else False,
            "timeline_status": hit.get("timeline_status") or "missing",
            "sources": ["STEP1 价格台账/工信部"] + (["STEP2 上险零售"] if hit else []),
            "receipts": [str(x) for x in (row.get("receipt"), hit.get("receipt")) if x],
        })

    checks = [
        {"name": "STEP1 全集非空", "ok": len(pool) > 0, "value": len(pool)},
        {"name": "STEP2 销量非空", "ok": len(sales_items) > 0, "value": len(sales_items)},
        {"name": "STEP3 KB/联网有调用", "ok": True,
         "value": {k: v["hits"] for k, v in step3_sources.items()}},
        {"name": "H1..Hn≥3 且含反方", "ok": len(hypotheses) >= 3 and any(h["counter"] for h in hypotheses),
         "value": len(hypotheses)},
        {"name": "至少 1 条被推翻", "ok": any(h["conclusion"] == "推翻" for h in hypotheses),
         "value": sum(1 for h in hypotheses if h["conclusion"] == "推翻")},
        {"name": "成稿含图表与来源", "ok": report_md.count("（图") >= 3 and "来源：" in report_md,
         "value": report_md.count("（图")},
        {"name": "空位验伪完成",
         "ok": (falsified["summary"].get("candidates", 0) > 0
                and sum(falsified["summary"].get(key, 0) for key in
                        ("true_opportunities", "pseudo_demand", "evidence_blank"))
                == falsified["summary"].get("candidates", -1)),
         "value": falsified["summary"]},
        {"name": "反方专章≥3", "ok": len(counter_args) >= 3, "value": len(counter_args)},
        {"name": "五要素口径声明",
         "ok": all(token in report_md for token in
                   ("品类定义", "价格带", "时间时点", "动力范围", "销量口径")),
         "value": True},
        {"name": "step 事件 1-5 齐全", "ok": {s["step"] for s in steps} == {1, 2, 3, 4, 5},
         "value": sorted(s["step"] for s in steps)},
        {"name": "独立来源≥8", "ok": source_audit["distinct_sources"] >= 8,
         "value": source_audit["distinct_sources"]},
        {"name": "逐车时序完整或显式标缺失",
         "ok": all(int(item.get("months_count") or 0) >= 12
                   or item.get("timeline_status") in {"insufficient", "missing"}
                   for item in sales_items),
         "value": {"with_12m": source_audit["series_with_timeline"],
                   "missing": source_audit["series_missing_timeline"]}},
        {"name": "报告最新月=库内应到最新月",
         "ok": bool(coverage.get("latest")) and latest_expected_month(sales_items) == coverage.get("latest"),
         "value": {"report": latest_expected_month(sales_items), "db": coverage.get("latest")}},
        {"name": "五步稿正文穿透记账",
         "ok": (sum(int(web_fetch.get(key) or 0) for key in ("ok", "empty", "error"))
                == int(web_fetch.get("attempted") or 0)
                and (int(step3_sources["web"].get("hits") or 0) == 0
                     or int(web_fetch.get("attempted") or 0) > 0)),
         "value": web_fetch},
        {"name": "PPTX 页数=章节数",
         "ok": bool(pptx_info.get("slides")) and pptx_info.get("slides") == len(deck_plan),
         "value": {"slides": pptx_info.get("slides"), "sections": len(deck_plan)}},
        {"name": "PPTX 可重新打开且页数一致",
         "ok": bool(pptx_info.get("slides"))
               and pptx_info.get("reopened_slides") == pptx_info.get("slides"),
         "value": {"reopened": pptx_info.get("reopened_slides"),
                   "slides": pptx_info.get("slides")}},
        {"name": "每页标题为判断句",
         "ok": bool(pptx_info) and not pptx_info.get("non_judgment_titles"),
         "value": pptx_info.get("non_judgment_titles")},
        {"name": "图表页均可回溯引用",
         "ok": all(page.get("cites") for page in deck_plan if page.get("chart")),
         "value": [i + 1 for i, page in enumerate(deck_plan) if page.get("chart")]},
    ]
    validation = {"passed": all(c["ok"] for c in checks), "checks": checks}
    try:
        from utils.deep_research_engine import classify_delivery

        delivery_class = classify_delivery(
            validation_status="passed" if validation["passed"] else "failed",
            gaps=gaps, disclosures=density["disclosures"],
        )
    except Exception:  # noqa: BLE001 - 分档失败不阻断交付，退回验收结果
        delivery_class = "pass" if validation["passed"] else "needs_repair"
    return {
        "question": question, "constraints": constraints,
        "ledger": ledger, "steps": steps, "sections": [],
        "evidence": evidence, "hypotheses": hypotheses,
        "sample_pool": sample_pool,
        "falsification": falsified, "counter_arguments": counter_args,
        "caliber": caliber, "wide_universe": {"count": len(wide_pool), "boundary": boundary},
        "report_markdown": report_md, "gaps": gaps,
        "conflict_cards": _conflict_cards(evidence),
        "corrections": _self_correct([], evidence),
        "data_boundary": _data_boundary(evidence, gaps),
        "sales_coverage": coverage,
        "source_audit": source_audit,
        "density": density,
        "delivery_class": delivery_class,
        "inline_source_rate": inline_rate,
        "deck_plan": deck_plan,
        "pptx": pptx_info,
        "web_fetch": web_fetch,
        "web_excerpts": web_excerpts,
        "artifact_dir": str(artifact_dir),
        "validation": validation,
    }
