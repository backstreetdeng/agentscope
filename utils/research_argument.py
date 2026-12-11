"""M3.5-A 论证层：可证伪子问题 → 证据要求 → 按证据要求取证。

定位（增量层，不推倒既有 DAG）：
- 既有 ``research_semantic`` 的槽位继续保留，但降级为「源类型路由」；
- 本模块把槽位改写成可证伪子问题（叶子带 falsifiable_as / refuted_if / observable），
  为每个子问题生成证据要求（ER：指标·口径·时间窗·对手全集·所需源类型），
  并给出确定性满足判定与反向补查检索词；
- 只做确定性结构，不调模型、不查库；真实取证仍由既有 DAG 节点完成，
  本模块只负责「取证前定要求、取证后判满足/缺口」。

字段口径以 ``deep-research-contract.md`` v1.1 的论证契约为基线；
ACH 证伪（假设×证据矩阵、否证结论）在本模块 M3.5-B 段实现，判断形成属 M3.5-C。
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any
from urllib.parse import urlparse

# 证据要求必写字段（缺一即该子问题标 gap，绝不默认补齐）。
REQUIRED_ER_FIELDS = (
    "er_id", "issue_id", "metric", "window", "universe", "source_types",
    "tier_required", "min_independent_sources", "accept_if", "reject_if", "degrade_to",
)

_LAYER_TIER = {"db": "DB", "kb": "KB", "web": "WEB"}
_LAYER_LABEL = {"db": "数据库", "kb": "知识库", "web": "联网检索"}

# 槽位 → 证据要求指标（name 取子问题 observable；这里给单位与定义）。
_METRIC_BY_SLOT: dict[str, tuple[str, str]] = {
    "universe": ("款", "指导价{band}、品类{category}、{window}在售全集"),
    "params": ("项", "车长/轴距/动力形式/智驾硬件等公告硬参数"),
    "sales": ("辆", "近12个月销量序列，上险零售或推定零售，口径以回执为准"),
    "price": ("元", "指导价、现金优惠与金融权益，须带监测日"),
    "reputation": ("条", "车主原文与口碑标签，须可回溯到具体来源"),
    "policy": ("份", "适用政策文件与地方实施细则"),
    "policy_local": ("份", "地区适用的以旧换新/购置税/补贴细则"),
    "tech": ("条", "动力形式、平台、电池与智驾方案"),
    "market": ("条", "细分市场格局、份额与竞品销量"),
    "competition": ("条", "竞品对比与对标结论"),
    "overview": ("条", "主题事实、背景与边界"),
}

# 槽位 → 可证伪子问题（问题 / 可证伪命题 / 可观测指标 / 推翻条件）。
_ISSUE_BY_SLOT: dict[str, tuple[str, str, str]] = {
    "universe": (
        "该价格带同品类在售车型集合是否为可枚举全集",
        "在{band}{category}在售清单中，可枚举车型数为 0",
        "在售车型数",
        "存在 ≥1 款{band}{category}在售车型且成员可逐个列名并带回执",
    ),
    "params": (
        "该车公告参数是否覆盖关键维度",
        "库内无该车车长或轴距的公告记录",
        "公告参数覆盖项数",
        "存在 ≥1 条带车长与轴距的公告回执",
    ),
    "sales": (
        "该车近12个月销量序列是否存在且口径一致",
        "库内无该车近12个月销量记录",
        "近12月销量",
        "存在 ≥1 条带月份与销量的回执，且口径已声明",
    ),
    "price": (
        "该车指导价与权益是否有可核对台账记录",
        "价格台账中无该车在售价格或权益记录",
        "指导价与权益",
        "存在 ≥1 条带监测日与来源的价格权益回执",
    ),
    "reputation": (
        "该车车主口碑是否有 ≥2 条独立原文",
        "可回溯车主原文少于 2 条",
        "车主口碑原文条数",
        "存在 ≥2 条不同来源的车主原文或标签回执",
    ),
    "policy": (
        "适用政策是否有可验证文件",
        "无与该题相关的政策文件或适用范围记录",
        "适用政策文件数",
        "存在 ≥1 份带发文机关与发布日期的政策文件",
    ),
    "policy_local": (
        "地方政策细则是否适用并已取证",
        "该地区无适用的地方细则",
        "地方政策细则数",
        "存在 ≥1 份该地区细则且含适用条件",
    ),
    "tech": (
        "技术路线是否有 ≥2 个独立来源",
        "技术路线来源少于 2 个独立来源",
        "技术路线来源数",
        "存在 ≥2 条不同来源的动力/平台/电池/智驾证据",
    ),
    "market": (
        "细分市场格局是否有可核对来源",
        "无可核对的市场份额或竞品销量来源",
        "竞争格局来源数",
        "存在 ≥2 条不同来源的份额或竞品销量证据",
    ),
    "competition": (
        "竞争对标是否有可核对来源",
        "无可核对的竞品对比证据",
        "竞争对标来源数",
        "存在 ≥2 条不同来源的竞品对比证据",
    ),
    "overview": (
        "主题概况是否有可核对来源",
        "无可核对的概况来源",
        "主题概况来源数",
        "存在 ≥2 条不同来源的主题事实证据",
    ),
}

_MARKET_LIKE_SLOTS = {"market", "competition", "tech", "overview"}


def _layers_for_slot(slot_id: str) -> list[str]:
    if slot_id in _MARKET_LIKE_SLOTS:
        return ["kb", "web"]
    if slot_id == "universe":
        return ["db", "kb", "web"]
    return ["db", "kb", "web"]


def _window_label(time_window: dict[str, str]) -> str:
    label = str((time_window or {}).get("label") or "").strip()
    if label:
        return label
    end = str((time_window or {}).get("end") or "")[:7]
    return end


def _universe_issue(band: str, category: str, window: str) -> dict[str, Any]:
    question_text, falsifiable, observable, refuted = _ISSUE_BY_SLOT["universe"]
    return {
        "id": "I.universe", "slot": "universe", "retrieval_slot": "market",
        "parent": "ROOT", "level": 1, "dimension": "价格带×品类",
        "question": question_text,
        "falsifiable_as": falsifiable.format(band=band, category=category),
        "observable": observable,
        "refuted_if": refuted.format(band=band, category=category, window=window),
        "layers": _layers_for_slot("universe"),
        "status": "pending",
    }


def build_issue_tree(question: str, understood: dict[str, Any],
                     resolved: dict[str, Any]) -> list[dict[str, Any]]:
    """把槽位改写成可证伪子问题；市场类题额外加「对手全集」子问题。"""
    constraints = (understood or {}).get("constraints") or {}
    time_window = (resolved or {}).get("time_window") or (understood or {}).get("time_window") or {}
    band = str(constraints.get("price_band_label") or "").strip()
    category = str(constraints.get("category") or "").strip()
    window = _window_label(time_window) or str(date.today().year)
    slots = (resolved or {}).get("slots") or (understood or {}).get("slots") or []
    issues: list[dict[str, Any]] = []

    if band and category:
        issues.append(_universe_issue(band, category, window))

    for slot in slots:
        slot_id = str(slot.get("id") or "overview")
        spec = _ISSUE_BY_SLOT.get(slot_id)
        if not spec:
            continue
        question_text, falsifiable, observable, refuted = spec
        issues.append({
            "id": f"I.{slot_id}", "slot": slot_id, "retrieval_slot": slot_id,
            "parent": "ROOT", "level": 1, "dimension": str(slot.get("name") or slot_id),
            "question": question_text,
            "falsifiable_as": falsifiable.format(band=band, category=category),
            "observable": observable,
            "refuted_if": refuted.format(band=band, category=category, window=window),
            "layers": list(slot.get("layers") or _layers_for_slot(slot_id)),
            "status": "pending",
        })
    return issues


# ---------------------------------------------------------------------------
# A2：模型生成子问题 + 确定性校验（缺字段回落规则模板并标 degraded）
# ---------------------------------------------------------------------------
REQUIRED_ISSUE_FIELDS = ("question", "dimension", "falsifiable_as", "observable", "refuted_if")


def _model_issue(raw: dict[str, Any], index: int) -> dict[str, Any]:
    slot = str(raw.get("slot") or "").strip().lower()
    return {
        "id": f"I.m{index}", "slot": slot,
        "retrieval_slot": "market" if slot == "universe" else slot,
        "parent": "ROOT", "level": 1,
        "dimension": str(raw.get("dimension") or slot).strip(),
        "question": str(raw.get("question") or "").strip(),
        "falsifiable_as": str(raw.get("falsifiable_as") or "").strip(),
        "observable": str(raw.get("observable") or "").strip(),
        "refuted_if": str(raw.get("refuted_if") or "").strip(),
        "layers": _layers_for_slot(slot),
        "status": "pending", "source": "model",
    }


def _validate_plan_issues(raw_issues: list[Any]) -> tuple[list[dict[str, Any]],
                                                          list[dict[str, Any]]]:
    """校验模型子问题：字段缺失/slot 非法即整条无效，不做静默补齐。"""
    valid: list[dict[str, Any]] = []
    invalid: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_issues, start=1):
        if not isinstance(raw, dict):
            invalid.append({"index": index, "reasons": ["not_object"]})
            continue
        reasons = [field for field in REQUIRED_ISSUE_FIELDS
                   if not str(raw.get(field) or "").strip()]
        slot = str(raw.get("slot") or "").strip().lower()
        if slot not in _ISSUE_BY_SLOT:
            reasons.append("slot_invalid")
        if reasons:
            invalid.append({"index": index, "reasons": reasons,
                            "question": str(raw.get("question") or "")[:80]})
            continue
        valid.append(_model_issue(raw, index))
    return valid, invalid


def build_issue_tree_with_meta(question: str, understood: dict[str, Any],
                               resolved: dict[str, Any]) -> tuple[list[dict[str, Any]],
                                                                  dict[str, Any]]:
    """优先采用模型子问题；任一条缺必写字段则整体回落规则模板并标 degraded。

    返回 ``(issues, meta)``；meta 记录 tree_source / degraded / invalid_issues /
    guards / plan_issues_present，供报告如实标注树的来源与降级原因。
    """
    understood = understood or {}
    plan_issues = understood.get("plan_issues") or []
    meta: dict[str, Any] = {
        "tree_source": "rules", "degraded": False,
        "invalid_issues": [], "guards": [],
        "plan_issues_present": bool(plan_issues),
    }
    if plan_issues:
        valid, invalid = _validate_plan_issues(plan_issues)
        if invalid:
            meta.update({"degraded": True, "invalid_issues": invalid})
            return build_issue_tree(question, understood, resolved), meta
        if valid:
            constraints = understood.get("constraints") or {}
            time_window = (resolved or {}).get("time_window") or understood.get("time_window") or {}
            band = str(constraints.get("price_band_label") or "").strip()
            category = str(constraints.get("category") or "").strip()
            if band and category and not any(issue["slot"] == "universe" for issue in valid):
                window = _window_label(time_window) or str(date.today().year)
                valid = [_universe_issue(band, category, window)] + valid
                meta["guards"].append("universe_appended")
            meta["tree_source"] = "model"
            return valid, meta
    return build_issue_tree(question, understood, resolved), meta


def _metric_for(issue: dict[str, Any], constraints: dict[str, Any],
                window_label: str) -> dict[str, str]:
    slot = str(issue.get("slot") or "overview")
    unit, definition = _METRIC_BY_SLOT.get(slot, _METRIC_BY_SLOT["overview"])
    band = str(constraints.get("price_band_label") or "").strip()
    category = str(constraints.get("category") or "").strip()
    return {
        "name": str(issue.get("observable") or "").strip(),
        "unit": unit,
        "definition": definition.format(band=band, category=category, window=window_label),
    }


def _missing_fields(req: dict[str, Any]) -> list[str]:
    missing: list[str] = []
    for field in REQUIRED_ER_FIELDS:
        if field not in req or req.get(field) in (None, "", [], {}):
            missing.append(field)
    metric = req.get("metric") or {}
    for key in ("name", "unit", "definition"):
        if not str(metric.get(key) or "").strip():
            missing.append(f"metric.{key}")
    window = req.get("window") or {}
    for key in ("start", "end"):
        if not str(window.get(key) or "").strip():
            missing.append(f"window.{key}")
    universe = req.get("universe") or {}
    if not str(universe.get("enumeration_rule") or "").strip():
        missing.append("universe.enumeration_rule")
    return list(dict.fromkeys(missing))


def build_evidence_requirements(issues: list[dict[str, Any]], constraints: dict[str, Any],
                                time_window: dict[str, str]) -> list[dict[str, Any]]:
    """为每个子问题生成证据要求；缺必写字段的子问题标 gap，不进「满足」。"""
    today = date.today()
    constraints = constraints or {}
    window_label = _window_label(time_window or {})
    start = str((time_window or {}).get("start") or f"{today.year}-01-01")
    end = str((time_window or {}).get("end") or today.isoformat())
    band = str(constraints.get("price_band_label") or "").strip()
    category = str(constraints.get("category") or "").strip()
    requirements: list[dict[str, Any]] = []
    for index, issue in enumerate(issues, start=1):
        slot = str(issue.get("slot") or "overview")
        layers = list(issue.get("layers") or _layers_for_slot(slot))
        universe = (
            {"type": "对手全集", "enumeration_rule":
                f"指导价∈{band or '题面价格带'}、品类={category or '题面品类'}、在售且可列名",
             "min_size": 3}
            if slot == "universe" else
            {"type": "主题实体全集",
             "enumeration_rule": "题面实体/品牌在库内的去重记录，不替换为近似实体",
             "min_size": 1}
        )
        req = {
            "er_id": f"ER-{index:02d}",
            "issue_id": str(issue.get("id") or f"I{index}"),
            "issue_slot": slot,
            "retrieval_slot": str(issue.get("retrieval_slot") or slot),
            "hid": [],
            "metric": _metric_for(issue, constraints, window_label),
            "window": {"start": start, "end": end, "as_of_required": True},
            "universe": universe,
            "source_types": layers,
            "source_priority": list(layers),
            "tier_required": [_LAYER_TIER[layer] for layer in layers if layer in _LAYER_TIER],
            "min_independent_sources": 1 if slot == "universe" else 2,
            "accept_if": "独立来源数达标且层级/时间窗一致，冲突已收敛",
            "reject_if": "仅单一来源、层级不足、口径未声明或时间窗越界",
            "degrade_to": "降级为线索，不进结论",
        }
        missing = _missing_fields(req)
        if missing:
            req["_incomplete"] = missing
            issue["status"] = "gap"
            issue["gap_reason"] = "evidence_requirement_incomplete:" + ",".join(missing)
        requirements.append(req)
    return requirements


def _independence_key(item: dict[str, Any]) -> str:
    layer = str(item.get("layer") or "")
    source_type = str(item.get("source_type") or "")
    locator = str(item.get("locator") or "")
    if layer == "web":
        host = urlparse(locator).netloc.lower()
        return f"web:{host or source_type}"
    if layer == "kb":
        return f"kb:{locator or item.get('title') or source_type}"
    return f"db:{source_type}"


def _independent_count(items: list[dict[str, Any]]) -> int:
    return len({_independence_key(item) for item in items})


def _month(text: Any) -> str:
    match = re.search(r"(20\d{2})[-./年]?(\d{1,2})", str(text or ""))
    if not match:
        return ""
    return f"{match.group(1)}-{int(match.group(2)):02d}"


def _window_ok(items: list[dict[str, Any]], window: dict[str, Any]) -> bool:
    if not window.get("as_of_required"):
        return True
    start, end = _month(window.get("start")), _month(window.get("end"))
    if not start or not end:
        return True
    dates = [str(item.get("as_of") or "") for item in items if item.get("as_of")]
    if not dates:
        return False
    parsed = [value for value in (_month(text) for text in dates) if value]
    if not parsed:
        return True
    return any(start <= value <= end for value in parsed)


def _requery_for(req: dict[str, Any], tried: list[str]) -> list[str]:
    remaining = [layer for layer in req.get("source_priority") or [] if layer not in tried]
    band = str((req.get("universe") or {}).get("enumeration_rule") or "")
    base = str((req.get("metric") or {}).get("name") or "")
    out: list[str] = []
    for layer in remaining[:2]:
        label = _LAYER_LABEL.get(layer, layer)
        out.append(f"{base} {label}定向补查")
    if not out and band:
        out.append(f"{base} 换口径补查")
    return out


def _universe_query(req: dict[str, Any]) -> str:
    definition = str((req.get("metric") or {}).get("definition") or "").strip()
    return f"{definition} 在售车型 清单" if definition else "在售车型 清单"


def evaluate_requirements(requirements: list[dict[str, Any]],
                          evidence: list[dict[str, Any]],
                          universe: dict[str, Any] | None = None,
                          tried_layers: dict[str, list[str]] | None = None) -> list[dict[str, Any]]:
    """按证据要求逐条判定 satisfied / insufficient / gap，并给反向补查词。"""
    tried_layers = tried_layers or {}
    universe = universe or {}
    statuses: list[dict[str, Any]] = []
    for req in requirements:
        slot = str(req.get("issue_slot") or "")
        entry: dict[str, Any] = {
            "er_id": req.get("er_id"), "issue_id": req.get("issue_id"),
            "issue_slot": slot, "metric": (req.get("metric") or {}).get("name"),
            "state": "insufficient", "independent": 0,
            "required": int(req.get("min_independent_sources") or 0),
            "reasons": [], "requery": [], "receipts": [],
        }
        if req.get("_incomplete"):
            entry.update({"state": "gap", "reasons": [
                "证据要求不完整：缺 " + ",".join(req["_incomplete"])]})
            statuses.append(entry)
            continue
        if str((req.get("universe") or {}).get("type")) == "对手全集":
            count = int(universe.get("count") or len(universe.get("members") or []))
            min_size = int((req.get("universe") or {}).get("min_size") or 1)
            entry["universe_count"] = count
            if count >= min_size:
                entry["state"] = "satisfied"
            else:
                entry["reasons"].append(f"对手全集 {count} < 最小 {min_size}")
                entry["requery"] = [_universe_query(req)]
            statuses.append(entry)
            continue
        matched = [item for item in evidence
                   if item.get("accepted", True) and slot in (item.get("slot_ids") or [])]
        entry["independent"] = _independent_count(matched)
        entry["receipts"] = [str(item.get("receipt") or "") for item in matched[:5]]
        tier_ok = (not req.get("tier_required")
                   or any(str(item.get("tier")) in req["tier_required"] for item in matched))
        window_ok = _window_ok(matched, req.get("window") or {})
        if entry["independent"] < entry["required"]:
            entry["reasons"].append(
                f"独立来源 {entry['independent']} < {entry['required']}")
        if not tier_ok:
            entry["reasons"].append("来源层级不满足要求")
        if not window_ok:
            entry["reasons"].append("证据时点越界或缺失")
        if not entry["reasons"]:
            entry["state"] = "satisfied"
        else:
            entry["requery"] = _requery_for(
                req, list(tried_layers.get(slot) or []))
        statuses.append(entry)
    return statuses


def derive_queries(requirements: list[dict[str, Any]], constraints: dict[str, Any] | None = None,
                   entities: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """证据要求 → 检索词（带 er_id/issue_id）；不复用槽位静态模板。"""
    constraints = constraints or {}
    entities = entities or []
    band = str(constraints.get("price_band_label") or "").strip()
    category = str(constraints.get("category") or "").strip()
    entity = ""
    for expected in ("model", "brand"):
        entity = next((str(item.get("canonical")) for item in entities
                       if str(item.get("type")) == expected and item.get("canonical")), "")
        if entity:
            break
    out: list[dict[str, Any]] = []
    for req in requirements:
        if req.get("_incomplete"):
            continue
        metric = str((req.get("metric") or {}).get("name") or "").strip()
        if not metric:
            continue
        parts = [entity, band, category, metric, "证据要求"]
        window = _month((req.get("window") or {}).get("end"))
        query = " ".join(part for part in parts if part).strip()
        if window:
            query = f"{query} {window}"
        out.append({
            "query": query,
            "er_id": req.get("er_id"),
            "issue_id": req.get("issue_id"),
            "issue_slot": req.get("issue_slot"),
            "slot": req.get("retrieval_slot") or req.get("issue_slot"),
            "channel": "both",
            "purpose": f"满足证据要求 {req.get('er_id')}：{metric}",
        })
    return out


# ---------------------------------------------------------------------------
# B：ACH 证伪（假设登记 → 证据×假设矩阵 → 显式否证结论）
# ---------------------------------------------------------------------------
# 反证词：用于把已入证据里方向相反的表述识别为否证线索，而不是只当支持。
_CONTRA_WORDS = (
    "失败", "下滑", "下降", "不达预期", "未达预期", "投诉", "风险", "瓶颈",
    "退坡", "收紧", "削减", "饱和", "价格战", "亏损", "召回", "负面", "质疑",
    "空位已被", "份额下滑", "需求疲软",
)


def _item_text(item: dict[str, Any]) -> str:
    return " ".join(str(item.get(key) or "") for key in ("title", "snippet", "page_text"))


def _counter_key(item: dict[str, Any]) -> str:
    locator = str(item.get("locator") or item.get("url") or "").strip()
    if locator:
        return f"counter:{locator}"
    return f"counter:{str(item.get('title') or '')[:80]}"


def build_hypotheses(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把可证伪子问题登记为待检验假设（hid 稳定、可回溯到 issue_id）。"""
    hypotheses: list[dict[str, Any]] = []
    for index, issue in enumerate(issues or [], start=1):
        hypotheses.append({
            "hid": f"H{index}",
            "issue_id": str(issue.get("id") or ""),
            "slot": str(issue.get("slot") or ""),
            "statement": str(issue.get("question") or ""),
            "expectation": str(issue.get("falsifiable_as") or ""),
        })
    return hypotheses


def evaluate_ach(hypotheses: list[dict[str, Any]], evidence: list[dict[str, Any]],
                 counter_items: list[dict[str, Any]] | None = None,
                 injected: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """构建证据×假设矩阵：反证独立来源 ≥ 支持来源判否证，出现反证判削弱。

    ``counter_items`` 来自反方检索回执；``injected`` 用于对抗测试/人工注入的反证，
    两者都按 issue_id 归属，未标注 issue_id 时视为对全部假设成立的反方证据。
    """
    accepted = [item for item in evidence or [] if item.get("accepted", True)]
    counters = [item for item in [*(counter_items or []), *(injected or [])]
                if isinstance(item, dict)]
    rows: list[dict[str, Any]] = []
    refuted: list[str] = []
    weakened: list[str] = []
    supported: list[str] = []
    unresolved: list[str] = []
    log: list[str] = []
    for hyp in hypotheses or []:
        slot = str(hyp.get("slot") or "")
        matched = [item for item in accepted
                   if slot and slot in (item.get("slot_ids") or [])]
        support = [item for item in matched
                   if not any(word in _item_text(item) for word in _CONTRA_WORDS)]
        negated = [item for item in matched
                   if any(word in _item_text(item) for word in _CONTRA_WORDS)]
        direct = [item for item in counters
                  if not item.get("issue_id")
                  or str(item.get("issue_id")) == str(hyp.get("issue_id"))]
        support_n = _independent_count(support)
        contra_n = _independent_count(negated) + len({_counter_key(item) for item in direct})
        if contra_n and contra_n >= support_n:
            state = "refuted"
            refuted.append(hyp["hid"])
        elif contra_n:
            state = "weakened"
            weakened.append(hyp["hid"])
        elif support_n >= 2:
            state = "supported"
            supported.append(hyp["hid"])
        else:
            state = "unresolved"
            unresolved.append(hyp["hid"])
        rows.append({
            "hid": hyp.get("hid"), "issue_id": hyp.get("issue_id"), "slot": slot,
            "statement": hyp.get("statement"), "expectation": hyp.get("expectation"),
            "support": support_n, "contra": contra_n,
            "support_receipts": [str(item.get("receipt") or item.get("locator") or "")
                                 for item in support[:3]],
            "contra_receipts": [str(item.get("locator") or item.get("url") or item.get("title") or "")
                                for item in [*direct, *negated][:3]],
            "state": state,
        })
        log.append(f"{hyp['hid']} {state}：支持 {support_n} / 反证 {contra_n}")
    if refuted:
        judgement = "该判断被否证"
    elif weakened:
        judgement = "该判断被削弱"
    elif supported:
        judgement = "未发现反证，判断暂立"
    else:
        judgement = "证据不足，暂不下结论"
    return {
        "hypotheses": hypotheses or [],
        "matrix": rows,
        "judgement": judgement,
        "refuted": refuted,
        "weakened": weakened,
        "supported": supported,
        "unresolved": unresolved,
        "counter_evidence": len(counters),
        "falsification_log": log,
    }


def render_falsification_section(ach: dict[str, Any]) -> str:
    """把 ACH 结果渲染成报告章节；没有假设时返回空串，不虚构否证结论。"""
    matrix = (ach or {}).get("matrix") or []
    if not matrix:
        return ""
    judgement = str(ach.get("judgement") or "")
    lines = [
        "## 否证结论",
        "",
        f"- 主判断状态：**{judgement}**（反方证据 {ach.get('counter_evidence', 0)} 条；"
        f"被否证 {len(ach.get('refuted') or [])} 条、被削弱 {len(ach.get('weakened') or [])} 条假设）。",
        "",
        "| 假设 | 子问题 | 支持来源 | 反证来源 | 状态 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in matrix:
        lines.append(
            f"| {row.get('hid')} | {str(row.get('statement') or '')[:60]} | "
            f"{row.get('support')} | {row.get('contra')} | {row.get('state')} |")
    lines.extend([
        "",
        "> 状态口径：反证独立来源 ≥ 支持来源判「否证」；只要出现反证判「削弱」；"
        "无反驳且支持 ≥2 判「暂立」。反方检索回执与注入反证均按 issue_id 归属。",
    ])
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# C：判断形成（结构化字段 + 置信度依据 + 修正痕迹 + 反事实校验）
# ---------------------------------------------------------------------------
CONFIDENCE_LEVELS = ("高", "中", "低")
REQUIRED_BASIS_FIELDS = (
    "evidence_tiers", "independent_sources", "cross_validated",
    "ach_state", "falsification", "rule", "score",
)
_TIER_SCORE = {"DB": 0.75, "KB": 0.70, "WEB": 0.55}
_ACTION_BY_SLOT = {
    "universe": "据此锁定对手全集，定价/卖点对标不再漏项",
    "sales": "按该销量口径更新目标与排产",
    "price": "据此调整价格带与权益策略",
    "policy": "据此评估政策敏感车型的投放节奏",
    "policy_local": "据此细化地区补贴与渠道话术",
    "params": "据此校核配置对标口径",
    "reputation": "据此修正口碑短板与传播重点",
    "tech": "据此校准技术路线判断",
    "market": "据此调整细分市场进入/加码决策",
    "competition": "据此确定竞争应对优先级",
    "overview": "据此收窄后续取证范围",
}


def _evidence_ids(item: dict[str, Any]) -> str:
    if item.get("n"):
        return f"[cite:{item['n']}]"
    return str(item.get("receipt") or item.get("locator") or item.get("title") or "")


def _judgment_statement(issue: dict[str, Any], state: str) -> tuple[str, str, dict[str, str] | None]:
    """返回 (原判断, 现判断, 修正痕迹)；被削弱/否证时必须留下前后对照。"""
    dimension = str(issue.get("dimension") or issue.get("slot") or "")
    question = str(issue.get("question") or "").rstrip("？?")
    original = f"{dimension}：{question} → 答案为「成立」"
    if state == "refuted":
        revised = f"{dimension}：原判断被否证，修正为「现有反证不支持该结论」"
    elif state == "weakened":
        revised = f"{dimension}：原判断被削弱，修正为「证据存在反向冲突，结论降为待验证」"
    else:
        return original, original, None
    return original, revised, {"before": original, "after": revised}


def _confidence(ach_state: str, support: list[dict[str, Any]]) -> tuple[float, str, dict[str, Any]]:
    tiers = sorted({str(item.get("tier") or "") for item in support
                    if str(item.get("tier") or "")})
    independent = _independent_count(support)
    base = max((_TIER_SCORE.get(tier, 0.40) for tier in tiers), default=0.40)
    score = base
    if independent >= 2:
        score += 0.10
    cross_validated = len(tiers) >= 2
    if cross_validated:
        score += 0.05
    if ach_state == "supported":
        score += 0.05
    elif ach_state == "unresolved":
        score -= 0.10
    elif ach_state == "weakened":
        score = min(score, 0.50)
    elif ach_state == "refuted":
        score = min(score, 0.25)
    score = max(0.0, min(score, 0.95))
    level = "高" if score >= 0.75 else ("中" if score >= 0.50 else "低")
    basis = {
        "evidence_tiers": tiers or ["无"],
        "independent_sources": independent,
        "cross_validated": cross_validated,
        "ach_state": ach_state,
        "falsification": "有反证，已降档" if ach_state in {"weakened", "refuted"} else "未发现反证",
        "rule": "层级基础分 + 独立来源≥2(+0.10) + 跨层交叉(+0.05) + ACH 支持(+0.05)；"
                "削弱封顶 0.50、否证封顶 0.25、无证据封顶 0.40",
        "score": round(score, 2),
    }
    return score, level, basis


def build_judgments(issues: list[dict[str, Any]], ach: dict[str, Any],
                    evidence: list[dict[str, Any]],
                    requirements: list[dict[str, Any]] | None = None,
                    universe: dict[str, Any] | None = None,
                    bind_log: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """把 ACH 后的子问题形成结构化判断：证据编号、置信度依据、反事实、行动含义。

    被否证/削弱的假设直接改写判断句并留「原判断→修正为」痕迹，置信度强制降档；
    回溯不到实际证据的判断标「无证据判断」并降为低置信，不允许静默当成结论。
    """
    accepted = [item for item in evidence or [] if item.get("accepted", True)]
    matrix = {str(row.get("issue_id")): row for row in (ach or {}).get("matrix") or []}
    bind_map = {str(item.get("issue_id")): item for item in bind_log or []}
    requirements = requirements or []
    judgments: list[dict[str, Any]] = []
    for index, issue in enumerate(issues or [], start=1):
        issue_id = str(issue.get("id") or "")
        slot = str(issue.get("slot") or "")
        row = matrix.get(issue_id) or {}
        state = str(row.get("state") or "unresolved")
        matched = [item for item in accepted
                   if slot and slot in (item.get("slot_ids") or [])]
        support = [item for item in matched
                   if not any(word in _item_text(item) for word in _CONTRA_WORDS)]
        universe_count = 0
        if slot == "universe":
            universe_count = int((universe or {}).get("count")
                                 or len((universe or {}).get("members") or []))
            if universe_count > 0:
                matched = [*matched, {"tier": "DB", "source_type": "universe",
                                      "locator": "universe", "accepted": True}]
                support = [*support, {"tier": "DB", "source_type": "universe",
                                      "locator": "universe", "accepted": True}]
        evidence_ids = [value for value in (_evidence_ids(item) for item in matched) if value]
        evidence_ids = list(dict.fromkeys(evidence_ids))[:5]
        if universe_count:
            evidence_ids = list(dict.fromkeys(
                [f"universe:{universe_count}款", *evidence_ids]))[:5]
        er_ids = [str(req.get("er_id")) for req in requirements
                  if str(req.get("issue_id")) == issue_id and req.get("er_id")]
        trace_ids = list(dict.fromkeys([*er_ids, issue_id, *evidence_ids]))
        original, statement, revision = _judgment_statement(issue, state)
        score, level, basis = _confidence(state, support)
        no_evidence = not matched
        bind_entry = bind_map.get(issue_id) or {}
        bind_attempts = int(bind_entry.get("attempts") or 0)
        bound_receipts = [str(item.get("receipt")) for item in matched
                          if item.get("receipt")]
        if no_evidence:
            score, level = min(score, 0.40), "低"
            basis["falsification"] = "无实际证据回执，已降为无证据判断"
        elif not support:
            score, level = min(score, 0.35), "低"
            basis["falsification"] = "仅有反向回执，未形成正向支撑"
        bind_note = ""
        if no_evidence:
            bind_note = (f"已补查 {bind_attempts} 次仍无回执" if bind_attempts
                         else "未触发补查（无可补查层级）")
        counterfactual = (
            f"若{issue.get('refuted_if')}，该判断不成立" if issue.get("refuted_if")
            else "若出现与支撑证据相反的一手回执，该判断不成立"
        )
        judgments.append({
            "judgment_id": f"J{index}",
            "issue_id": issue_id,
            "slot": slot,
            "statement": statement,
            "original_statement": original,
            "revision": revision,
            "support_evidence_ids": evidence_ids,
            "support_trace_ids": trace_ids,
            "bound_receipts": bound_receipts,
            "bind_attempts": bind_attempts,
            "bind_note": bind_note,
            "counter_evidence_ids": list(row.get("contra_receipts") or []),
            "confidence": level,
            "confidence_score": round(score, 2),
            "confidence_basis": basis,
            "ach_state": state,
            "counterfactual": counterfactual,
            "actionable_implication": _ACTION_BY_SLOT.get(
                slot, "按该判断调整后续取证与决策优先级"),
            "no_evidence": no_evidence,
            "status": "无证据判断" if no_evidence else "有证据",
        })
    return judgments


def validate_judgments(judgments: list[dict[str, Any]]) -> dict[str, Any]:
    """判断字段校验：反事实为空、依据缺失、否证仍给高置信判失败；

    回溯不到实际证据的判断单独计入 ``degraded``（已标「无证据判断」并降为低置信），
    不与字段校验失败混为一谈。
    """
    failures: list[dict[str, Any]] = []
    degraded: list[dict[str, Any]] = []
    for judgment in judgments or []:
        jid = judgment.get("judgment_id")
        if not str(judgment.get("counterfactual") or "").strip():
            failures.append({"judgment_id": jid, "field": "counterfactual",
                             "reason": "反事实字段为空"})
        if not judgment.get("support_evidence_ids"):
            degraded.append({"judgment_id": jid,
                             "reason": "无证据判断，已降级"})
        basis = judgment.get("confidence_basis") or {}
        for key in REQUIRED_BASIS_FIELDS:
            if key not in basis or basis.get(key) in (None, "", []):
                failures.append({"judgment_id": jid, "field": f"confidence_basis.{key}",
                                 "reason": "置信度依据缺字段"})
        if judgment.get("confidence") not in CONFIDENCE_LEVELS:
            failures.append({"judgment_id": jid, "field": "confidence",
                             "reason": "置信度档位非法"})
        if (judgment.get("ach_state") in {"weakened", "refuted"}
                and judgment.get("confidence") == "高"):
            failures.append({"judgment_id": jid, "field": "confidence",
                             "reason": "被削弱/否证的假设不得给高置信"})
        if judgment.get("ach_state") in {"weakened", "refuted"} and not judgment.get("revision"):
            failures.append({"judgment_id": jid, "field": "revision",
                             "reason": "被削弱/否证但缺原判断→修正痕迹"})
    return {"passed": not failures, "failures": failures, "degraded": degraded}


def render_judgment_section(judgments: list[dict[str, Any]],
                            validation: dict[str, Any] | None = None) -> str:
    """渲染「核心判断」表；修正痕迹与无证据判断单独列出，不省略反事实。"""
    if not judgments:
        return ""
    validation = validation or validate_judgments(judgments)
    lines = [
        "## 核心判断（结构化）",
        "",
        "| 判断 | 置信度 | 置信度依据 | 绑定回执 | 反方证据 | 反事实 | 补查/降级 | 可行动含义 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for judgment in judgments:
        basis = judgment.get("confidence_basis") or {}
        basis_text = (
            f"{'/'.join(basis.get('evidence_tiers') or []) or '无'}；"
            f"独立 {basis.get('independent_sources', 0)}；"
            f"交叉验证{'是' if basis.get('cross_validated') else '否'}；"
            f"ACH {basis.get('ach_state')}；{basis.get('falsification')}；"
            f"score {basis.get('score')}"
        )
        receipts = judgment.get("bound_receipts") or judgment.get("support_evidence_ids") or []
        if judgment.get("no_evidence"):
            bind_state = f"降级：{judgment.get('bind_note') or '无证据判断'}"
        else:
            bind_state = "—"
        lines.append(
            f"| {judgment.get('statement')} | {judgment.get('confidence')} | "
            f"{basis_text} | {'、'.join(receipts) or '无'} | "
            f"{'、'.join(judgment.get('counter_evidence_ids') or []) or '无'} | "
            f"{judgment.get('counterfactual')} | {bind_state} | "
            f"{judgment.get('actionable_implication')} |")
    revisions = [judgment for judgment in judgments if judgment.get("revision")]
    if revisions:
        lines.extend(["", "**修正痕迹（原判断 → 修正为）**"])
        for judgment in revisions:
            revision = judgment["revision"]
            lines.append(f"- {judgment['judgment_id']}：原判断「{revision['before']}」→ 修正为「{revision['after']}」")
    no_evidence = [judgment for judgment in judgments if judgment.get("no_evidence")]
    if no_evidence:
        lines.extend(["", "**无证据判断（已降级）**：" + "、".join(
            f"{judgment.get('judgment_id')}（{judgment.get('bind_note') or '无回执'}）"
            for judgment in no_evidence)])
    lines.extend([
        "",
        f"> 判断校验：{'通过' if validation.get('passed') else '失败'}；"
        f"失败项 {len(validation.get('failures') or [])} 条；"
        f"无证据降级 {len(validation.get('degraded') or [])} 条。",
    ])
    return "\n".join(lines)


