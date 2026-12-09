"""问题→能力路由层（MKT-002 取证层修复，2026-12-07）。

目标：解决「手上已有多路内部工具（miit 参数 / 上险销量 / 价格台账 / 新车节奏 /
公众号 / 热榜 / 口碑），但深研只打 KB」的问题。

设计：
- 能力清单来自 ``tools.capability_registry.SPECS``，不在这里硬编码工具清单；
  新增能力只要在注册表登记 ``callable=True`` 且名称/输出契约含对应角色词，
  就会被 ``build_route`` 自动发现。
- 本模块只保留「角色关键词」与「调用参数适配」两类必要映射：
  角色关键词用于从注册表挑能力；参数适配把统一查询词翻译成各工具入参。
- 只做映射与尝试，不做判断；失败/空召回如实返回，由调用方写台账。
"""
from __future__ import annotations

from typing import Any

from tools.capability_registry import SPECS

# 角色 → 关键词：匹配 spec.name/type/output_contract/notes/gap 的文本。
# 这是业务语义映射，不是工具硬编码；新能力的名称/契约含这些词即可被拾取。
_ROLE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "params": ("参数", "配置", "公告", "款型"),
    "sales": ("销量", "上险", "交付", "月度序列"),
    "price": ("价格", "权益", "优惠", "现价"),
    "reputation": ("口碑", "评论", "评价", "标签", "原文"),
    "new_car": ("上市", "新车", "规划", "日历"),
    "policy": ("政策", "购置税", "补贴", "法规", "以旧换新"),
    "knowledge": ("知识", "研报", "文档", "检索"),
    "hotlist": ("热榜", "热度", "榜单"),
    "wechat": ("公众号", "文章"),
    "social": ("声量", "社媒", "抖音"),
    "web": ("联网", "搜索", "网页", "抓取"),
}

# 槽位 → 需要的角色（顺序即优先）
_SLOT_ROLES: dict[str, tuple[str, ...]] = {
    "params": ("params",),
    "sales": ("sales",),
    "price": ("price",),
    "reputation": ("reputation", "social"),
    "policy": ("policy",),
    "policy_local": ("policy",),
    "market": ("knowledge", "sales", "new_car", "hotlist"),
    "tech": ("params", "knowledge"),
    "competition": ("knowledge", "sales", "new_car"),
    "overview": ("knowledge", "new_car", "hotlist"),
}

# 无车型锚点的市场/清单问题：补齐这几类内部能力，避免只打 KB。
_MARKET_ROLES: tuple[str, ...] = ("params", "price", "sales", "new_car")

_PRIORITY_ORDER = {"P0": 0, "P1": 1, "P2": 2}


def _spec_text(spec: Any) -> str:
    return " ".join(
        str(part or "")
        for part in (spec.name, spec.type, spec.output_contract, spec.notes, spec.gap)
    )


def _role_specs(role: str) -> list[Any]:
    words = _ROLE_KEYWORDS.get(role, ())
    found = [
        spec for spec in SPECS.values()
        if spec.callable and any(word in _spec_text(spec) for word in words)
    ]
    found.sort(key=lambda spec: _PRIORITY_ORDER.get(spec.priority, 9))
    return found


def build_route(
    slots: list[dict[str, Any]],
    constraints: dict[str, Any] | None,
    resolved: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """按槽位与意图从注册表挑选候选能力；返回去重后的能力清单。"""
    constraints = constraints or {}
    resolved = resolved or {}
    roles: list[str] = []
    for slot in slots or []:
        for role in _SLOT_ROLES.get(str(slot.get("id") or ""), ()):
            if role not in roles:
                roles.append(role)
    has_model = any(
        str(entity.get("type")) == "model"
        for entity in (resolved.get("entities") or [])
    )
    market_like = bool(
        constraints.get("category") or constraints.get("price_band_label")
    )
    if not has_model and market_like:
        for role in _MARKET_ROLES:
            if role not in roles:
                roles.append(role)
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for role in roles:
        for spec in _role_specs(role)[:2]:
            if spec.key in seen:
                continue
            seen.add(spec.key)
            candidates.append({
                "role": role,
                "key": spec.key,
                "name": spec.name,
                "tool_name": spec.tool_name,
                "priority": spec.priority,
                "source_type": spec.source_type,
            })
    return candidates


def primary_query(constraints: dict[str, Any] | None, question: str) -> str:
    """路由统一查询词：优先「价格带 + 品类」，无约束时退回问题短句。"""
    constraints = constraints or {}
    band = str(constraints.get("price_band_label") or "").strip()
    category = str(constraints.get("category") or "").strip()
    composed = " ".join(part for part in (band, category) if part).strip()
    return composed or str(question or "").strip()[:40]


def call_params(key: str, query: str) -> tuple[str | None, dict[str, Any]]:
    """把统一查询词翻译成各能力的调用入参；未适配的能力返回 (None, {})。

    返回 (tool_name, payload)；tool_name=None 表示该能力暂无可执行适配器，
    调用方应在台账里记 ``no_adapter``，而不是静默当作 0 命中。
    """
    if key == "miit_db":
        return "miit_search_models", {"model": query, "limit": 10}
    if key == "sales_db":
        return "benchmark_monthly_sales", {"model": query, "months": 12}
    if key == "price_http":
        return "price_rights_query", {"query": query, "size": 10}
    if key == "newcar_rhythm_db":
        return "new_car_rhythm", {"model": query, "limit": 20}
    if key == "reputation_db":
        return "reputation_reviews", {"model": query, "limit": 10}
    if key == "rsh_hotlist":
        return "rsh_hotlist_query", {"mode": "keyword", "keyword": query, "limit": 10}
    if key == "wechat_mp":
        return "wechat_articles", {"keyword": query, "limit": 10}
    return None, {}
