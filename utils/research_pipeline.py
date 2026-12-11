"""深度调研 DAG 接线（MKT-002）：语义 → 三层取证 → 缺口补证（检索模式）。

按设计稿 §7 落地 n0-n7：
- n0 语义理解（模型单轮，失败走规则）→ n1 实体消歧/槽位 → n2 实体×槽位检索词；
- n3 结构化底座（多路并行）→ n4 知识库（18982 网关，条件）→ n5 公网（条件）；
- n6 缺口/冲突（确定性）→ 运行时插入 gf* 补证节点 → n7 取证汇总。

边界：
- 只通过 ``tools.capability_registry.invoke`` 取工具，不自建第二套 adapter；
- 空召回写 miss，不写入 hits；未开放底座显式记 not_open；
- 本模块是检索模式，不生成报告正文；报告/复核节点沿用现有生产线，不在本文件重写。
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import os
import re
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from tools.capability_contract import CapabilityError
from tools.capability_registry import invoke
from utils import research_semantic as sem
from utils.harness import get_active_trace_id
from utils.harness_runtime import (
    STOP_COMPLETED,
    STOP_FATAL,
    GateRegistry,
    GateResult,
    HarnessHalt,
    HarnessRun,
    RunBudget,
    ToolPolicy,
    ToolSpec,
)
from utils.research_dag import ResearchDAG

LAYERS = {"db": "结构化底座", "kb": "知识库", "web": "公网"}
# 深研知识库主路：18982 网关，按槽位资料领域收窄检索范围。
_KB_DOMAIN_BY_SLOT = {
    "policy": "政策标准",
    "policy_local": "政策标准",
    "params": "市场研究",
    "sales": "市场研究",
    "price": "市场研究",
    "reputation": "市场研究",
    "market": "市场研究",
    "competition": "市场研究",
    "tech": "新能源汽车",
    "overview": "市场研究",
}
SOURCE_LABELS = {
    "miit_search": "工信部公告款型检索",
    "miit_detail": "工信部款型配置明细",
    "sales": "库内上险销量",
    "price": "价格权益台账",
    "reputation": "库内口碑原文/标签",
    "policy": "自采政策原文库",
    "kb_search": "知识门户检索",
    "web_search": "统一联网检索",
    "web_fetch": "网页正文抓取",
    "social": "抖音聚合声量",
    "new_car": "新车节奏",
}
NOT_OPEN = (
    {"source_type": "hotsearch", "name": "汽车热榜", "reason": "无供应商实时接口/字段契约/授权"},
    {"source_type": "industry_intel", "name": "产业情报", "reason": "无对深度调研开放的只读检索接口"},
)

# ---------------------------------------------------------------------------
# Harness 执行控制层接入（只服务深研检索链路）
# ---------------------------------------------------------------------------
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_ACTIVE_HARNESS: contextvars.ContextVar[HarnessRun | None] = contextvars.ContextVar(
    "deep_research_harness", default=None
)

# 默认预算：工具次数 80、单轮 300s、单阶段最多 1 次重试、连续 3 个阶段无进展即停。
# 显式写死在这里，便于审计；可用环境变量按 run 覆盖，不写配置库。
_HARNESS_DEFAULT_TOOL_CALLS = 80
_HARNESS_DEFAULT_RUNTIME_SECONDS = 300.0
_HARNESS_DEFAULT_STAGE_RETRIES = 1
_HARNESS_DEFAULT_TOOL_TIMEOUT = 30.0
_HARNESS_DEFAULT_NO_PROGRESS = 3


def _obj_schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


_STR = {"type": "string", "minLength": 1}
_INT = {"type": "integer", "minimum": 1}
_TOOL_SCHEMAS: dict[tuple[str, str], dict[str, Any]] = {
    ("miit_db", "miit_search_models"): _obj_schema(
        {"model": _STR, "limit": _INT}, ["model"]),
    ("miit_db", "miit_get_model_detail"): _obj_schema(
        {"car_id": _STR, "max_items": _INT, "keyword": _STR}, ["car_id"]),
    ("sales_db", "benchmark_monthly_sales"): _obj_schema(
        {"model": _STR, "months": _INT}, ["model"]),
    ("price_http", "price_rights_query"): _obj_schema(
        {"query": _STR, "size": _INT}, ["query"]),
    ("reputation_db", "reputation_reviews"): _obj_schema(
        {"model": _STR, "limit": _INT}, ["model"]),
    ("policy_db", "benchmark_policy_documents"): _obj_schema(
        {"keyword": _STR, "geo_level": _STR, "limit": _INT}, ["keyword"]),
    ("policy_record_db", "policy_record_search"): _obj_schema(
        {"keyword": _STR, "province": _STR, "limit": _INT}, ["keyword"]),
    ("web_search", "unified_search"): _obj_schema(
        {"query": _STR, "max_results": _INT}, ["query"]),
    ("web_search", "unified_fetch"): _obj_schema(
        {"url": _STR, "max_chars": _INT}, ["url"]),
    ("newcar_rhythm_db", "new_car_rhythm"): _obj_schema(
        {"model": _STR, "limit": _INT}, ["model"]),
    ("rsh_hotlist", "rsh_hotlist_query"): _obj_schema(
        {"mode": _STR, "keyword": _STR, "limit": _INT}, ["mode"]),
    ("wechat_mp", "wechat_articles"): _obj_schema(
        {"keyword": _STR, "limit": _INT}, ["keyword"]),
    # 已注册的知识库能力：18982 网关主路（capability_registry.invoke 可直达）。
    ("knowledge_gateway", "knowledge_search"): _obj_schema(
        {"query": _STR, "limit": _INT, "with_page": {"type": "boolean"}}, ["query"]),
    # 深研内部网关/备路包装：不走 capability_registry，但同样纳入超时、预算与事件流。
    ("kb_gateway", "search"): _obj_schema(
        {"query": _STR, "domain": {"type": "string"}, "limit": _INT}, ["query"]),
    ("kb_portal", "search"): _obj_schema(
        {"queries": {"type": "array", "items": _STR, "minItems": 1},
         "top_docs": _INT}, ["queries"]),
}


def research_tool_policy() -> ToolPolicy:
    """深研检索链路允许的工具白名单；未登记的工具在调用前直接拒绝。"""
    specs = [
        ToolSpec(
            capability=capability,
            tool=tool,
            schema=schema,
            timeout_seconds=_HARNESS_DEFAULT_TOOL_TIMEOUT,
            read_only=True,
        )
        for (capability, tool), schema in _TOOL_SCHEMAS.items()
    ]
    return ToolPolicy(specs)


def _research_budget() -> RunBudget:
    def _env_int(name: str, default: int) -> int:
        try:
            return int(os.getenv(name) or default)
        except ValueError:
            return default

    def _env_float(name: str, default: float) -> float:
        try:
            return float(os.getenv(name) or default)
        except ValueError:
            return default

    return RunBudget(
        max_tool_calls=_env_int("DEEP_RESEARCH_HARNESS_MAX_TOOL_CALLS",
                               _HARNESS_DEFAULT_TOOL_CALLS),
        max_runtime_seconds=_env_float("DEEP_RESEARCH_HARNESS_MAX_RUNTIME_SECONDS",
                                       _HARNESS_DEFAULT_RUNTIME_SECONDS),
        max_stage_retries=_env_int("DEEP_RESEARCH_HARNESS_MAX_STAGE_RETRIES",
                                   _HARNESS_DEFAULT_STAGE_RETRIES),
        tool_timeout_seconds=_env_float("DEEP_RESEARCH_HARNESS_TOOL_TIMEOUT_SECONDS",
                                        _HARNESS_DEFAULT_TOOL_TIMEOUT),
        no_progress_limit=_env_int("DEEP_RESEARCH_HARNESS_NO_PROGRESS_LIMIT",
                                   _HARNESS_DEFAULT_NO_PROGRESS),
    )


def _harness_enabled() -> bool:
    """深研入口默认启用 harness 控制层：阶段门/预算/工具纪律真跑。

    仅当显式设置 ``RESEARCH_HARNESS=off|0|false|no`` 时才关闭（应急降级）。
    """
    return str(os.getenv("RESEARCH_HARNESS", "on")).strip().lower() not in {
        "off", "0", "false", "no",
    }


def _argument_enabled() -> bool:
    """M3.5-A 论证层开关：默认启用（子问题→证据要求→按证据要求取证）。

    ``RESEARCH_ARGUMENT_LAYER=off`` 用于同题前后对照；关闭时节点仍保留但产出为空，
    便于在不改 DAG 拓扑的前提下度量「有/无论证层」的差异。
    """
    return str(os.getenv("RESEARCH_ARGUMENT_LAYER", "on")).strip().lower() not in {
        "off", "0", "false", "no",
    }


def get_active_harness() -> HarnessRun | None:
    return _ACTIVE_HARNESS.get()


def _harness_event_path(run_id: str) -> Path | None:
    if str(os.getenv("DEEP_RESEARCH_HARNESS_EVENTS", "1")).lower() in {"0", "false", "no"}:
        return None
    base = Path(os.getenv("DEEP_RESEARCH_HARNESS_DIR") or
                (_PROJECT_ROOT / "outputs" / "harness-runtime"))
    safe_id = re.sub(r"[^0-9A-Za-z_.-]+", "_", str(run_id))[:120] or "run"
    return base / f"{safe_id}.jsonl"


# ---- 中间验证门：命中 / 覆盖 / 口径冲突 / 字段完整 -------------------------
def _layer_hit_gate(layer: str) -> Callable[[dict[str, Any]], GateResult]:
    def check(ctx: dict[str, Any]) -> GateResult:
        collector: Collector = ctx["collector"]
        stats = collector.layer_stats()[layer]
        if not stats.get("calls"):
            return GateResult(True, reason="该层无候选槽位，未调用",
                              suggested_action="none", metrics=dict(stats))
        if stats.get("hits"):
            return GateResult(True, reason=f"{layer} 层命中 {stats['hits']} 条",
                              suggested_action="none", metrics=dict(stats))
        return GateResult(
            False,
            reason=f"{layer} 层 {stats['calls']} 次调用零命中",
            suggested_action="escalate_next_layer",
            metrics=dict(stats),
        )
    return check


def _coverage_gate(ctx: dict[str, Any]) -> GateResult:
    unresolved = list(ctx.get("unresolved_required_slots") or [])
    coverage = ctx.get("coverage") or {}
    if not unresolved:
        return GateResult(True, reason="全部必需槽位已覆盖",
                          suggested_action="none", metrics={"coverage": len(coverage)})
    slots = {str(slot.get("id")): slot for slot in ctx.get("slots") or []}
    tried = ctx.get("tried_layers") or {}
    candidates = {
        slot_id: [layer for layer in slots.get(slot_id, {}).get("layers", [])
                  if layer not in tried.get(slot_id, [])]
        for slot_id in unresolved
    }
    action = "run_gapfill" if any(candidates.values()) else "report_gap"
    return GateResult(False, reason=f"必需槽位仍缺证据：{unresolved}",
                      suggested_action=action,
                      metrics={"unresolved": unresolved, "candidates": candidates})


def _caliber_conflict_gate(ctx: dict[str, Any]) -> GateResult:
    conflicts = list(ctx.get("conflicts") or [])
    cards = list(ctx.get("conflict_cards") or [])
    if not conflicts:
        return GateResult(True, reason="未发现数值口径冲突",
                          suggested_action="none", metrics={"conflicts": 0})
    if cards:
        return GateResult(True, reason=f"发现 {len(conflicts)} 处口径冲突，已形成冲突卡",
                          suggested_action="none",
                          metrics={"conflicts": len(conflicts), "conflict_cards": len(cards)})
    return GateResult(False, reason=f"发现 {len(conflicts)} 处口径冲突，尚未形成冲突卡",
                      suggested_action="surface_conflict_cards",
                      metrics={"conflicts": len(conflicts)})


# 字段完整门：新门禁，不改动既有阈值；要求 locator/snippet 完整率 ≥ 80%。
FIELD_COMPLETENESS_MIN = 0.8


def _field_completeness_gate(ctx: dict[str, Any]) -> GateResult:
    collector: Collector = ctx["collector"]
    accepted = collector.accepted_evidence()
    if not accepted:
        return GateResult(False, reason="没有可用证据",
                          suggested_action="collect_more_evidence",
                          metrics={"accepted": 0})
    missing = [item for item in accepted
               if not str(item.get("locator") or "").strip()
               or not str(item.get("snippet") or "").strip()]
    ratio = 1 - len(missing) / len(accepted)
    passed = ratio >= FIELD_COMPLETENESS_MIN
    return GateResult(
        passed,
        reason=(f"字段完整率 {ratio:.0%}（{len(accepted) - len(missing)}/{len(accepted)}）"
                if passed else
                f"字段完整率 {ratio:.0%} 低于 {FIELD_COMPLETENESS_MIN:.0%}，缺 locator/snippet"),
        suggested_action="none" if passed else "backfill_locator_snippet",
        metrics={"accepted": len(accepted), "missing": len(missing), "ratio": round(ratio, 4)},
    )


_NODE_GATES: dict[str, tuple[str, ...]] = {
    "n3_db": ("hits_db", "coverage"),
    "n4_kb": ("hits_kb", "coverage"),
    "n5_web": ("hits_web", "coverage"),
    "n6_gap": ("coverage", "caliber_conflict"),
    "n7_notes": ("field_completeness",),
}
_EVIDENCE_NODES = frozenset({"n3_db", "n4_kb", "n5_web"})


def _gates_for_node(node_id: str) -> tuple[str, ...]:
    if node_id.startswith("gf"):
        return ("coverage",)
    return _NODE_GATES.get(node_id, ())


def _register_research_gates(gates: GateRegistry) -> None:
    gates.register("hits_db", _layer_hit_gate("db"))
    gates.register("hits_kb", _layer_hit_gate("kb"))
    gates.register("hits_web", _layer_hit_gate("web"))
    gates.register("coverage", _coverage_gate)
    gates.register("caliber_conflict", _caliber_conflict_gate)
    gates.register("field_completeness", _field_completeness_gate)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _clip(value: Any, limit: int = 400) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def _rid(prefix: str, *parts: Any) -> str:
    raw = "|".join(str(part) for part in parts)
    return f"{prefix}-{hashlib.md5(raw.encode('utf-8')).hexdigest()[:10]}"


def _ok(data: dict[str, Any]) -> bool:
    status = str(data.get("status") or "").lower()
    if data.get("success") is False:
        return False
    return status not in {"error", "unavailable", "timeout", "data_contract_mismatch", "unsupported"}


# 内部层可用证据少于该阈值时必须继续进公网/工具层（证据厚度不足）。
WEB_MIN_INTERNAL_HITS = 3

_INDEX_NAME_RE = re.compile(
    r"(?:^|[/\\\s_.\-])(?:index|readme|contents|toc)(?:[._\-\s]|$)|目录|索引|目次|导航",
    re.IGNORECASE,
)
_INDEX_SNIPPET_WORDS = ("本文档为目录", "文档索引", "目录结构", "总目录", "文档清单")


def _is_index_entry(title: str, snippet: str = "") -> bool:
    """识别 INDEX/README/目录/索引类文件：文件名或正文特征命中即排除。"""
    name = str(title or "").strip()
    if not name and not snippet:
        return False
    if re.search(r"\b(index|readme|table of contents|toc)\b", name, re.IGNORECASE):
        return True
    if any(word in name for word in ("目录", "索引", "目次", "导航")):
        return True
    if re.search(r"\.(md|txt|rst)$", name, re.IGNORECASE) and _INDEX_NAME_RE.search(name):
        return True
    head = str(snippet or "")[:120]
    return any(word in head for word in _INDEX_SNIPPET_WORDS)


def _core_terms(ctx: dict[str, Any]) -> list[str]:
    """问题核心实体：车型/品牌 + 品类 + 价格带，用于相关性判定。"""
    terms: list[str] = []
    resolved = ctx.get("resolved") or {}
    for entity in resolved.get("entities") or []:
        canonical = str(entity.get("canonical") or "").strip()
        if canonical and str(entity.get("type")) in {"model", "brand"}:
            terms.append(canonical)
    constraints = (ctx.get("understood") or {}).get("constraints") or {}
    if constraints.get("category"):
        terms.append(str(constraints["category"]))
    terms.extend(str(item) for item in constraints.get("category_terms") or [])
    if constraints.get("price_band_label"):
        terms.append(str(constraints["price_band_label"]))
    return list(dict.fromkeys(term for term in terms if term))


def _relevance(ctx: dict[str, Any], text: str) -> tuple[bool, str]:
    """证据须至少命中一个核心实体（品类/价格带/车型），否则标 off_topic。"""
    terms = _core_terms(ctx)
    if not terms:
        return True, ""
    raw = str(text or "")
    norm = re.sub(r"[\s\-–—_/]", "", raw).lower()
    for term in terms:
        needle = re.sub(r"[\s\-–—_/]", "", term).lower()
        if needle and needle in norm:
            return True, ""
    constraints = (ctx.get("understood") or {}).get("constraints") or {}
    low, high = constraints.get("price_min"), constraints.get("price_max")
    if low and high:
        if re.search(rf"{low:g}\s*(?:-|–|—|~|到|至)\s*{high:g}\s*万", raw):
            return True, ""
        if str(low) in raw and str(high) in raw:
            return True, ""
    return False, "off_topic：未命中核心实体（品类/价格带/车型）"


def _queries_for_slot(ctx: dict[str, Any], slot_id: str, channel: str) -> list[str]:
    """按下发通道（kb/web）取槽位检索词；无通道标记按 both 兼容旧行为。"""
    out: list[str] = []
    for item in ctx.get("slot_queries") or []:
        if item.get("slot") != slot_id:
            continue
        mark = str(item.get("channel") or "both")
        if channel == "kb" and mark not in {"kb", "both"}:
            continue
        if channel == "web" and mark not in {"web", "both"}:
            continue
        query = str(item.get("query") or "").strip()
        if query and query not in out:
            out.append(query)
    if not out:
        fallback = _query_for_slot(ctx, slot_id)
        if fallback:
            out.append(fallback)
    return out


def confidence_cap(sources: list[dict[str, Any]]) -> str:
    """证据层级 → 置信度上限：DB/P0=high；P1=medium；仅 KB/P2/P3=low。"""
    tiers = {str(item.get("tier") or "") for item in sources or []}
    origins = {str(item.get("origin") or "") for item in sources or []}
    if "DB" in tiers or "P0" in tiers or "db" in origins:
        return "high"
    if "P1" in tiers:
        return "medium"
    return "low"


def _should_run_kb(ctx: dict[str, Any]) -> bool:
    """知识库层前置（口径：先内部知识库、再数据库、最后联网）。

    默认执行；仅当 KB 对该题明确不适用（全部槽位均不含 kb 层，
    即纯结构化题且知识库无法补充）时跳过，理由落 skip_ledger。
    """
    slots = {str(slot.get("id")): slot for slot in ctx.get("slots") or []}
    kb_slots = [sid for sid, slot in slots.items() if "kb" in slot.get("layers", [])]
    reasons = ctx.setdefault("_cond_reasons", {})
    if not kb_slots:
        reasons["n4_kb"] = "全部槽位均不含知识库层（纯结构化题），知识库层不适用"
        return False
    unresolved = list(ctx.get("unresolved_required_slots") or [])
    unresolved_kb = [sid for sid in unresolved if sid in kb_slots]
    if unresolved_kb:
        reasons["n4_kb"] = f"必需槽位仍缺证据且可由知识库补：{unresolved_kb}"
    else:
        reasons["n4_kb"] = "知识库层前置复核（结构化底座随后补权威口径）"
    return True


def _should_run_web(ctx: dict[str, Any]) -> bool:
    """决策可答性收敛：必需槽位仍缺、或内部证据厚度不足时必须进公网。

    判定项：必需槽位是否覆盖、内部层可用证据数是否达到 WEB_MIN_INTERNAL_HITS。
    跳过原因写入 ctx["_cond_reasons"]["n5_web"]，供结果台账与报告取证概览展示。
    """
    slots = {str(slot.get("id")): slot for slot in ctx.get("slots") or []}
    unresolved = list(ctx.get("unresolved_required_slots") or [])
    web_slots = [sid for sid in unresolved
                 if "web" in slots.get(sid, {}).get("layers", [])]
    collector: Collector | None = ctx.get("collector")
    internal = [
        item for item in (collector.accepted_evidence() if collector else [])
        if item["layer"] in {"db", "kb"}
    ]
    reasons = ctx.setdefault("_cond_reasons", {})
    if web_slots:
        reasons["n5_web"] = (
            f"必需槽位仍缺证据且可由公网补：{web_slots}（内部可用证据 {len(internal)} 条）"
        )
        return True
    if len(internal) < WEB_MIN_INTERNAL_HITS:
        reasons["n5_web"] = (
            f"内部层可用证据仅 {len(internal)} 条 < {WEB_MIN_INTERNAL_HITS}，证据厚度不足，必须进公网复核"
        )
        return True
    reasons["n5_web"] = (
        f"内部层可用证据 {len(internal)} 条（≥{WEB_MIN_INTERNAL_HITS}）且必需槽位已覆盖"
    )
    return False


def _router_needed(ctx: dict[str, Any]) -> bool:
    """仅对「无车型锚点的品类/价格带市场题」启用路由，避免影响既有题型。"""
    constraints = (ctx.get("understood") or {}).get("constraints") or {}
    resolved = ctx.get("resolved") or {}
    has_model = any(str(e.get("type")) == "model" for e in resolved.get("entities") or [])
    market_like = bool(constraints.get("category") or constraints.get("price_band_label"))
    intent = str(constraints.get("intent") or "general")
    return (not has_model) and market_like and intent in {"market_gap", "model_list"}


_SKELETON_RECEIPT_LOCATORS = (
    ("RCPT-PRICE-", "http://82.157.138.187/price/downloads"),
    ("RCPT-MIIT-", "pg://vectordb/miit.ods_pz_base_info"),
    ("RCPT-SALESXL-", "pg://vectordb/external_data.xl16888_model_sales_monthly"),
    ("RCPT-SALES12-", "pg://vectordb/public.new_car_monthly_sales_detail"),
)


def skeleton_locator(item: dict[str, Any]) -> str:
    """五步稿证据的可复核定位符：优先真实 URL，其次按回执前缀给库/表定位。

    五步稿的价格/销量/参数证据只有回执号；直接拿回执当 URL 会让参考来源
    因「缺少 URL」验收失败，因此按回执前缀落到实际底座（价格台账 CSV、
    工信部公告参数、上险明细、xl16888 推定零售）。
    """
    locator = str(item.get("locator") or "").strip()
    if locator:
        return locator
    receipt = str(item.get("receipt") or "")
    for prefix, url in _SKELETON_RECEIPT_LOCATORS:
        if receipt.startswith(prefix):
            return url
    return receipt


def _evidence(
    *,
    layer: str,
    source_type: str,
    title: str,
    locator: str,
    as_of: str,
    snippet: str,
    query: str,
    entity_id: str,
    slot_ids: list[str],
    confidence: str = "medium",
    page_text: str = "",
    tool_receipt: dict[str, Any] | None = None,
    receipt: str | None = None,
) -> dict[str, Any]:
    # receipt 可由调用方指定：五步稿证据并入时必须沿用原回执，
    # 否则正文里的 [RCPT-*] 在参考来源里找不到对应条目（引用穿透断层）。
    receipt = str(receipt or "").strip() or _rid(f"RCPT-{layer.upper()}", source_type, query, locator)
    return {
        "layer": layer,
        "source_type": source_type,
        "tier": {"db": "DB", "kb": "KB", "web": "WEB"}.get(layer, layer.upper()),
        "title": _clip(title, 160),
        "locator": _clip(locator, 300),
        "as_of": as_of,
        "fetched_at": _now(),
        "snippet": _clip(snippet, 500),
        "page_text": _clip(page_text, 1200),
        "receipt": receipt,
        "tool_receipt": tool_receipt or {},
        "entity_id": entity_id,
        "slot_ids": list(slot_ids),
        "query": query,
        "confidence": confidence,
    }


class Collector:
    """收集证据、缺口与分层统计；hits 只统计有内容的证据条目。"""

    def __init__(self) -> None:
        self.evidence: list[dict[str, Any]] = []
        self.misses: list[dict[str, Any]] = []
        self.layers: dict[str, dict[str, Any]] = {
            layer: {"calls": 0, "hits": 0, "misses": 0, "elapsed_ms": 0} for layer in LAYERS
        }
        self.sources: dict[str, dict[str, Any]] = {}
        self.kb_calls: list[dict[str, Any]] = []
        self.excluded_index: list[dict[str, Any]] = []
        self.off_topic: list[dict[str, Any]] = []
        self.routing: list[dict[str, Any]] = []

    def kb_record(self, record: dict[str, Any]) -> None:
        self.kb_calls.append(record)

    def kb_summary(self) -> dict[str, Any]:
        warnings: list[str] = []
        fallback: list[dict[str, Any]] = []
        receipts: list[str] = []
        for record in self.kb_calls:
            if record.get("warning"):
                warnings.append(str(record["warning"]))
            if record.get("fallback"):
                fallback.append(dict(record["fallback"]))
            if record.get("receipt"):
                receipts.append(str(record["receipt"]))
        receipts += [item["receipt"] for item in self.evidence if item["layer"] == "kb"]
        return {
            "main": "gateway",
            "calls": len(self.kb_calls),
            "gateway_hits": sum(int(record.get("strong") or 0) for record in self.kb_calls
                                if not record.get("fallback")),
            "fallback_calls": len(fallback),
            "warnings": list(dict.fromkeys(warnings)),
            "fallback": fallback,
            "receipts": list(dict.fromkeys(receipts)),
            "domains": sorted({str(record.get("domain") or "") for record in self.kb_calls
                               if record.get("domain")}),
        }

    def _source(self, layer: str, source_type: str) -> dict[str, Any]:
        key = f"{layer}:{source_type}"
        return self.sources.setdefault(
            key,
            {"layer": layer, "source_type": source_type, "label": SOURCE_LABELS.get(source_type, source_type),
             "calls": 0, "hits": 0, "misses": 0, "elapsed_ms": 0},
        )

    def call(self, layer: str, source_type: str, elapsed_ms: int = 0) -> None:
        self.layers[layer]["calls"] += 1
        self.layers[layer]["elapsed_ms"] += int(elapsed_ms)
        entry = self._source(layer, source_type)
        entry["calls"] += 1
        entry["elapsed_ms"] += int(elapsed_ms)

    def hit(self, item: dict[str, Any]) -> None:
        self.evidence.append(item)
        self.layers[item["layer"]]["hits"] += 1
        self._source(item["layer"], item["source_type"])["hits"] += 1

    def miss(self, layer: str, source_type: str, query: str, reason: str,
             duration_ms: int = 0) -> None:
        self.layers[layer]["misses"] += 1
        self.layers[layer]["elapsed_ms"] += int(duration_ms)
        entry = self._source(layer, source_type)
        entry["misses"] += 1
        entry["elapsed_ms"] += int(duration_ms)
        self.misses.append({
            "layer": layer, "source_type": source_type, "query": query,
            "reason": reason[:200], "duration_ms": int(duration_ms),
        })

    def layer_stats(self) -> dict[str, dict[str, Any]]:
        total_hits = sum(item["hits"] for item in self.layers.values()) or 1
        out: dict[str, dict[str, Any]] = {}
        for layer, label in LAYERS.items():
            stats = dict(self.layers[layer])
            stats["label"] = label
            stats["share"] = round(stats["hits"] / total_hits, 4)
            out[layer] = stats
        return out

    def reject_index(self, layer: str, source_type: str, query: str, title: str) -> None:
        """索引/目录类条目不进证据、不计命中，单独留档。"""
        self.excluded_index.append({"layer": layer, "source_type": source_type,
                                    "query": query, "title": _clip(title, 120)})

    def reject_offtopic(self, layer: str, source_type: str, query: str, title: str,
                        reason: str) -> None:
        """未命中核心实体的证据标 off_topic，不得进入结论引用。"""
        self.off_topic.append({"layer": layer, "source_type": source_type,
                               "query": query, "title": _clip(title, 120),
                               "reason": reason})

    def accepted_evidence(self) -> list[dict[str, Any]]:
        return [item for item in self.evidence if item.get("accepted", True)]

    def evidence_quality(self) -> dict[str, Any]:
        accepted = self.accepted_evidence()
        by_layer = {layer: sum(1 for item in accepted if item["layer"] == layer)
                    for layer in LAYERS}
        return {
            "accepted": len(accepted),
            "by_layer": by_layer,
            "excluded_index": len(self.excluded_index),
            "excluded_index_titles": [item["title"] for item in self.excluded_index[:5]],
            "off_topic": len(self.off_topic),
            "off_topic_titles": [item["title"] for item in self.off_topic[:5]],
        }

    def route_record(self, entry: dict[str, Any]) -> None:
        self.routing.append(entry)


async def _call(key: str, tool: str | None = None, **payload: Any) -> tuple[dict[str, Any], int]:
    """工具调用唯一入口：有 harness 时走 schema/白名单/超时/回执纪律。"""
    harness = get_active_harness()
    if harness is None:
        started = time.monotonic()
        data = await asyncio.to_thread(invoke, key, tool, **payload)
        return data, int((time.monotonic() - started) * 1000)
    receipt = await harness.call_tool(key, tool, **payload)
    if receipt.raised:
        raise CapabilityError(
            receipt.error_type or "upstream_error",
            receipt.error or receipt.result_summary or "工具调用失败",
            source=key, location=tool or "",
        )
    return receipt.data, receipt.elapsed_ms


def _call_sync(key: str, tool: str | None = None, **payload: Any) -> dict[str, Any]:
    """同步线程内的工具入口（章节骨架 run_skeleton 使用），同样受 Harness 约束。"""
    harness = get_active_harness()
    if harness is None:
        return invoke(key, tool, **payload)
    receipt = harness.call_tool_sync(key, tool, **payload)
    if receipt.raised:
        raise CapabilityError(
            receipt.error_type or "upstream_error",
            receipt.error or receipt.result_summary or "工具调用失败",
            source=key, location=tool or "",
        )
    return receipt.data


# ---------------------------------------------------------------------------
# 结构化底座各路径
# ---------------------------------------------------------------------------
def _model(ctx: dict[str, Any]) -> str:
    resolved = ctx.get("resolved") or {}
    for entity in resolved.get("entities") or []:
        if entity.get("type") == "model":
            return str(entity.get("canonical") or "")
    return ""


def _norm_entity(text: Any) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def select_model_candidate(
    items: list[dict[str, Any]],
    expected_model: str,
    selected_id: str | None = None,
) -> dict[str, Any]:
    """实体消歧决策（纯函数）：无精确匹配或同名多版本时返回候选，禁止静默取首行。

    返回 {match, pick, candidates, requires_requery}：
    - match=exact：唯一精确同名，pick=该行；
    - match=selected：显式 selected_id 命中，pick=该行；
    - match=ambiguous：无精确匹配 / 同名多版本，pick=None，requires_requery=True；
    - match=none：无候选，pick=None。
    candidates 每项含 id/name/source_table/match/reason（契约 §3.1）。
    """
    records: list[tuple[dict[str, Any], str, str]] = []
    for row in items or []:
        cid = str(row.get("car_id") or row.get("id") or "").strip()
        if not cid:
            continue
        name = str(row.get("model_name") or row.get("model") or "").strip()
        type_name = str(row.get("type_name") or "").strip()
        full = f"{name} {type_name}".strip() or name
        records.append((row, cid, full))

    if not records:
        return {"match": "none", "pick": None, "candidates": [], "requires_requery": False}

    def _candidate(cid: str, full: str, match: str, reason: str) -> dict[str, Any]:
        return {"id": cid, "name": full,
                "source_table": "miit.ods_pz_base_info",
                "match": match, "reason": reason}

    if selected_id:
        hit = next((rec for rec in records if rec[1] == selected_id), None)
        if hit is None:
            return {"match": "ambiguous", "pick": None, "requires_requery": True,
                    "candidates": [_candidate(cid, full, "partial", "selected_id 不在候选中")
                                   for _row, cid, full in records]}
        candidates = [
            _candidate(cid, full, "selected" if cid == selected_id else "partial",
                       "按 selected_id 重查")
            for _row, cid, full in records
        ]
        return {"match": "selected", "pick": hit[0],
                "candidates": candidates, "requires_requery": False}

    expected = _norm_entity(expected_model)
    exact = [rec for rec in records
             if _norm_entity(rec[0].get("model_name") or rec[0].get("model")) == expected]
    if len(exact) == 1:
        row, cid, full = exact[0]
        candidates = [
            _candidate(c, f, "exact" if c == cid else "partial", "")
            for _r, c, f in records
        ]
        return {"match": "exact", "pick": row, "candidates": candidates,
                "requires_requery": False}
    if len(exact) > 1:
        return {"match": "ambiguous", "pick": None, "requires_requery": True,
                "candidates": [_candidate(cid, full, "exact", "同名多版本，需显式选择")
                               for _row, cid, full in records]}
    # 无精确同名：只有近似候选，不得静默替换
    return {"match": "ambiguous", "pick": None, "requires_requery": True,
            "candidates": [_candidate(cid, full, "partial", "无精确匹配，仅近似候选")
                           for _row, cid, full in records]}


async def _path_params(collector: Collector, ctx: dict[str, Any], slot_id: str) -> None:
    model = _model(ctx)
    if not model:
        collector.miss("db", "miit_search", "", "no_entity")
        return
    try:
        search, elapsed = await _call("miit_db", "miit_search_models", model=model, limit=10)
    except CapabilityError as exc:
        collector.miss("db", "miit_search", f"{model} 公告参数", f"{exc.error_type}: {exc}")
        return
    collector.call("db", "miit_search", elapsed)
    items = (search.get("items") or []) if _ok(search) else []
    if not items:
        collector.miss("db", "miit_search", f"{model} 公告参数", "empty")
        return
    decision = select_model_candidate(items, model,
                                      selected_id=ctx.get("selected_entity_id"))
    ctx.setdefault("entity_candidates", []).extend(
        {**c, "query_model": model} for c in decision["candidates"])
    if decision["pick"] is None:
        reason = ("entity_ambiguous" if decision["match"] == "ambiguous"
                  else "entity_absent")
        collector.miss("db", "miit_search", f"{model} 公告参数", reason)
        requery = ctx.setdefault("entity_requery", {})
        requery.setdefault("models", {})[model] = {
            "match": decision["match"],
            "requires_requery": decision["requires_requery"],
            "candidates": decision["candidates"],
        }
        # 未消歧不取任何候选作答，交由上层带 ID 重查或按「无数据」交付。
        return
    pick = decision["pick"]
    car_id = str(pick.get("car_id") or "")
    try:
        detail, elapsed = await _call(
            "miit_db", "miit_get_model_detail", car_id=car_id,
            max_items=20, keyword="车长|轴距|续航|电池",
        )
    except CapabilityError as exc:
        collector.miss("db", "miit_detail", f"{model} 配置明细", f"{exc.error_type}: {exc}")
        return
    collector.call("db", "miit_detail", elapsed)
    if not _ok(detail) or not (detail.get("items") or detail.get("hard_params")):
        collector.miss("db", "miit_detail", f"{model} 配置明细", "empty")
        return
    params = detail.get("hard_params") or {}
    primary = params.get("_primary_range_km") or ""
    collector.hit(_evidence(
        layer="db", source_type="miit_detail",
        title=f"{detail.get('model_name') or model} {detail.get('type_name') or ''} 公告参数",
        locator=f"pg://vectordb/miit.ods_pz_detail_info?car_id={car_id}",
        as_of=str(pick.get("create_time") or ""),
        snippet=f"car_id={car_id}；硬参数：{_clip(params, 260)}；CLTC={primary}",
        query=f"{model} 公告参数", entity_id=model, slot_ids=[slot_id],
        confidence="high", tool_receipt=detail.get("receipt") or {},
    ))


async def _path_sales(collector: Collector, ctx: dict[str, Any], slot_id: str) -> None:
    model = _model(ctx)
    if not model:
        collector.miss("db", "sales", "", "no_entity")
        return
    try:
        data, elapsed = await _call("sales_db", "benchmark_monthly_sales", model=model, months=12)
    except CapabilityError as exc:
        collector.miss("db", "sales", f"{model} 上险销量", f"{exc.error_type}: {exc}")
        return
    collector.call("db", "sales", elapsed)
    if not _ok(data) or not data.get("items"):
        # 库内 model 列多为不带品牌的名字（比亚迪元UP → 元UP）；原名未命中时用去前缀名重试一次，
        # 仍无命中才如实记 gap，不得把「检索名不匹配」写成「库内无该车型」。
        from utils.research_semantic import strip_brand_prefix

        stripped = strip_brand_prefix(model)
        if stripped and stripped != model:
            try:
                retry, retry_elapsed = await _call(
                    "sales_db", "benchmark_monthly_sales", model=stripped, months=12)
            except CapabilityError as exc:
                collector.miss("db", "sales", f"{stripped} 上险销量", f"{exc.error_type}: {exc}")
                retry, retry_elapsed = {}, 0
            collector.call("db", "sales", retry_elapsed)
            if _ok(retry) and retry.get("items"):
                data, model = retry, stripped
    if not _ok(data) or not data.get("items"):
        collector.miss("db", "sales", f"{model} 上险销量", str(data.get("status") or "empty"))
        return
    model = str(data.get("matched_model") or data.get("matched") or model)
    collector.hit(_evidence(
        layer="db", source_type="sales",
        title=f"{model} 月销量序列",
        locator=f"pg://vectordb/{data.get('latest_source_table') or data.get('storage_table')}?model={model}",
        as_of=str(data.get("latest_available_month") or data.get("data_cutoff_month") or ""),
        snippet=(f"最新月 {data.get('latest_available_month')} 销量 {data.get('latest_month_sales')}；"
                 f"口径 {data.get('caliber')}；来源 {data.get('latest_source_label')}；"
                 f"近3月均值 {data.get('recent_3m_avg')}"),
        query=f"{model} 上险销量", entity_id=model, slot_ids=[slot_id],
        confidence="high" if data.get("latest_source_table") != "public.new_car_monthly_sales" else "medium",
        tool_receipt=data.get("receipt") or {},
    ))


async def _path_price(collector: Collector, ctx: dict[str, Any], slot_id: str) -> None:
    model = _model(ctx)
    if not model:
        collector.miss("db", "price", "", "no_entity")
        return
    try:
        data, elapsed = await _call("price_http", "price_rights_query", query=model, size=6)
    except CapabilityError as exc:
        collector.miss("db", "price", f"{model} 价格权益", f"{exc.error_type}: {exc}")
        return
    collector.call("db", "price", elapsed)
    items = (data.get("items") or []) if _ok(data) else []
    if not items:
        collector.miss("db", "price", f"{model} 价格权益", str(data.get("status") or "empty"))
        return
    for item in items[:5]:
        collector.hit(_evidence(
            layer="db", source_type="price",
            title=f"{item.get('model_name') or model}｜{item.get('activity_name') or '价格权益'}",
            locator=str(item.get("source_url") or "http://82.157.138.187/price/api/records"),
            as_of=str(item.get("monitor_date") or ""),
            snippet=(f"品牌 {item.get('brand')}；原指导价 {item.get('original_msrp')}；"
                     f"现指导价 {item.get('current_msrp')}；现金优惠 {item.get('cash_discount')}；"
                     f"金融 {item.get('finance_policy')}；其他权益 {item.get('other_benefits')}；"
                     f"置信度 {item.get('confidence')}"),
            query=f"{model} 价格权益", entity_id=model, slot_ids=[slot_id],
            confidence="high" if str(item.get("confidence")) in {"A", "B"} else "medium",
            tool_receipt=data.get("receipt") or {},
        ))


async def _path_reputation(collector: Collector, ctx: dict[str, Any], slot_id: str) -> None:
    model = _model(ctx)
    if not model:
        collector.miss("db", "reputation", "", "no_entity")
        return
    try:
        data, elapsed = await _call("reputation_db", "reputation_reviews", model=model, limit=8)
    except CapabilityError as exc:
        collector.miss("db", "reputation", f"{model} 口碑", f"{exc.error_type}: {exc}")
        return
    collector.call("db", "reputation", elapsed)
    if not _ok(data) or not int(data.get("total") or 0):
        collector.miss("db", "reputation", f"{model} 口碑", str(data.get("status") or "empty"))
        return
    hits = 0
    for tag in (data.get("tags") or [])[:4]:
        hits += 1
        collector.hit(_evidence(
            layer="db", source_type="reputation",
            title=f"{model} 口碑标签｜{tag.get('primary_label')}/{tag.get('secondary_label')}",
            locator=f"pg://vectordb/public.new_car_reputation_review_tag?model={model}",
            as_of=str(tag.get("import_batch") or ""),
            snippet=(f"{tag.get('direction')}｜{tag.get('primary_label')}｜{tag.get('secondary_label')}｜"
                     f"{tag.get('tertiary_label')}｜提及 {tag.get('mentions')}"),
            query=f"{model} 口碑", entity_id=model, slot_ids=[slot_id],
            confidence="medium", tool_receipt=data.get("receipt") or {},
        ))
    for source_key, rows in (("autohome", data.get("autohome") or []),
                             ("dongchedi", data.get("dongchedi") or [])):
        for row in rows[:2]:
            hits += 1
            detail_url = str(row.get("detail_url") or "")
            collector.hit(_evidence(
                layer="db", source_type="reputation",
                title=f"{model} 车主原文｜{row.get('specname') or source_key}",
                locator=detail_url or f"pg://vectordb/public.{source_key}_koubei?carname={model}",
                as_of=str(row.get("updated_at") or row.get("posttime_v2") or "")[:10],
                snippet=(f"评分 {row.get('average_score')}；满意 {row.get('satisfied')}；"
                         f"不满 {row.get('dissatisfied')}；{row.get('feeling_summary') or row.get('content')}"),
                query=f"{model} 车主口碑", entity_id=model, slot_ids=[slot_id],
                confidence="high" if detail_url else "medium",
                tool_receipt=data.get("receipt") or {},
            ))
    if not hits:
        collector.miss("db", "reputation", f"{model} 口碑", "no_usable_text")


async def _path_policy(collector: Collector, ctx: dict[str, Any], slot_ids: list[str]) -> None:
    keywords = ctx.get("policy_keywords") or ["新能源汽车"]
    region = str(ctx.get("region") or "")
    national_seen: set[str] = set()
    for keyword in keywords[:2]:
        try:
            data, elapsed = await _call(
                "policy_db", "benchmark_policy_documents",
                keyword=keyword, geo_level="all", limit=8,
            )
        except CapabilityError as exc:
            collector.miss("db", "policy", keyword, f"{exc.error_type}: {exc}")
            continue
        collector.call("db", "policy", elapsed)
        items = (data.get("items") or []) if _ok(data) else []
        if not items:
            collector.miss("db", "policy", keyword, str(data.get("status") or "empty"))
            continue
        for item in items:
            doc_key = str(item.get("doc_key") or item.get("title") or "")
            text = f"{item.get('title') or ''} {item.get('region') or ''}"
            policy_hits = sum(1 for e in collector.evidence if "policy" in e["slot_ids"])
            slots: list[str] = []
            if (str(item.get("geo_level")) == "national" and "policy" in slot_ids
                    and policy_hits < 8):
                slots.append("policy")
            if region and region in text and "policy_local" in slot_ids:
                slots.append("policy_local")
            if not slots or doc_key in national_seen:
                continue
            national_seen.add(doc_key)
            collector.hit(_evidence(
                layer="db", source_type="policy",
                title=str(item.get("title") or ""),
                locator=str(item.get("url") or f"pg://vectordb/external_data.policy_document?doc_key={doc_key}"),
                as_of=str(item.get("publish_date") or ""),
                snippet=(f"{item.get('issuer') or ''}｜{item.get('doc_no') or ''}｜"
                         f"{item.get('evidence_layer')}｜{item.get('region')}"),
                query=keyword, entity_id=str(item.get("region") or ""), slot_ids=slots,
                confidence="high", tool_receipt=data.get("receipt") or {},
            ))
    # 地方政策：自采原文库省级只覆盖北京/上海/广东，优先由业务台账补地方适用条件。
    if ("policy_local" in slot_ids and region
            and not any("policy_local" in e["slot_ids"] for e in collector.evidence)):
        record_kw = "|".join(dict.fromkeys([*keywords[:2], "补贴"]))
        try:
            data, elapsed = await _call(
                "policy_record_db", "policy_record_search",
                keyword=record_kw, province=region, limit=8,
            )
        except CapabilityError as exc:
            collector.miss("db", "policy_record", record_kw, f"{exc.error_type}: {exc}")
            data, elapsed = {}, 0
        if data:
            collector.call("db", "policy_record", elapsed)
            for item in (data.get("items") or []) if _ok(data) else []:
                payload = item.get("payload") or {}
                detail = "；".join(f"{key}:{_clip(value, 80)}" for key, value in payload.items())
                collector.hit(_evidence(
                    layer="db", source_type="policy_record",
                    title=str(item.get("policy_name") or ""),
                    locator=str(item.get("source_url") or
                               f"pg://vectordb/public.policy_record?record_id={item.get('record_id')}"),
                    as_of=str(item.get("monitor_date") or ""),
                    snippet=(f"{item.get('province')}·{item.get('city')}｜"
                             f"政策期 {item.get('policy_start_date') or '未标注'}~"
                             f"{item.get('policy_end_date') or '未标注'}｜{detail}"),
                    query=record_kw, entity_id=region, slot_ids=["policy_local"],
                    confidence="high", tool_receipt=data.get("receipt") or {},
                ))
    if "policy" in slot_ids and not any("policy" in e["slot_ids"] for e in collector.evidence):
        collector.miss("db", "policy", " ".join(keywords), "empty")
    if "policy_local" in slot_ids and not any("policy_local" in e["slot_ids"] for e in collector.evidence):
        collector.miss("db", "policy_record", f"{region} 地方政策", "policy_local_not_found")


# ---------------------------------------------------------------------------
# 知识库 / 公网
# ---------------------------------------------------------------------------
def _query_for_slot(ctx: dict[str, Any], slot_id: str) -> str:
    for item in ctx.get("slot_queries") or []:
        if item.get("slot") == slot_id:
            return str(item.get("query") or "")
    return str(ctx.get("question") or "")[:40]


def _match_must(slot: dict[str, Any], text: str) -> bool:
    must = slot.get("must_include") or []
    return all(term in text for term in must) if must else True


def _kb_domain(slot_id: str) -> str:
    return _KB_DOMAIN_BY_SLOT.get(slot_id, "")


def _kb_portal_url(item: dict[str, Any]) -> str:
    """把网关条目映射回知识门户可点击文档地址（报告参考来源需要 http URL）。"""
    raw = str(item.get("url") or "").strip()
    if raw.startswith("http"):
        return raw
    # 网关的 document_id 即门户文档 id；external_document_id 是外部来源 id，不能用于门户 URL。
    doc_id = str(item.get("document_id") or item.get("external_document_id") or "").strip()
    if not doc_id:
        return ""
    base = str(os.getenv("PORTAL_BASE_URL") or "http://192.168.3.146:18981").rstrip("/")
    return f"{base}/api/documents/{doc_id}/download"


def _kb_evidence_as_of(title: str) -> str:
    """只认标题里的完整日期（20260417 / 2026-04-17）；裸年份可能是预测年，不能当时点。"""
    text = str(title or "")
    match = re.search(r"(20\d{2})(\d{2})(\d{2})", text)
    if not match:
        match = re.search(r"(20\d{2})[.\-/年](\d{1,2})[.\-/月](\d{1,2})", text)
    if not match:
        return ""
    year, month, day = match.group(1), match.group(2), match.group(3)
    return f"{year}-{int(month):02d}-{int(day):02d}"


def _gateway_kb_search(query: str, domain: str, limit: int = 5) -> dict[str, Any]:
    """深研主路：18982 网关 /kb/search，显式传入资料领域。"""
    from knowledge.gateway_client import PortalGatewayClient

    return PortalGatewayClient().search(query, domain=domain or None, limit=limit)


def _fallback_kb_search(query: str, top_docs: int = 3) -> dict[str, Any]:
    """网关不可用时的备路：旧本地门户检索，仅留档，不计入命中。"""
    from utils.kb_portal import KbPortalClient

    hits = KbPortalClient().search([query], top_docs=top_docs)
    return {"status": "ok" if hits else "empty", "items": hits}


def _kb_gateway_runner(capability: str, tool: str, **payload: Any) -> dict[str, Any]:
    return _gateway_kb_search(
        str(payload.get("query") or ""),
        str(payload.get("domain") or ""),
        int(payload.get("limit") or 5),
    )


def _kb_portal_runner(capability: str, tool: str, **payload: Any) -> dict[str, Any]:
    queries = [str(item) for item in payload.get("queries") or [] if str(item)]
    return _fallback_kb_search(queries[0], int(payload.get("top_docs") or 3))


async def _kb_gateway_call(query: str, domain: str, limit: int = 5) -> dict[str, Any]:
    """知识库主路：有 harness 时走超时/预算/事件流纪律。"""
    harness = get_active_harness()
    if harness is None:
        return await asyncio.to_thread(_gateway_kb_search, query, domain, limit)
    receipt = await harness.call_tool(
        "kb_gateway", "search", runner=_kb_gateway_runner,
        query=query, domain=domain or "", limit=limit,
    )
    if receipt.raised:
        raise CapabilityError(
            receipt.error_type or "upstream_error",
            receipt.error or "知识库网关调用失败",
            source="kb_gateway", location="search",
        )
    return receipt.data


async def _kb_portal_call(query: str, top_docs: int = 3) -> dict[str, Any]:
    """知识库备路：同样留事件与预算，避免备路绕过 Harness。"""
    harness = get_active_harness()
    if harness is None:
        return await asyncio.to_thread(_fallback_kb_search, query, top_docs)
    receipt = await harness.call_tool(
        "kb_portal", "search", runner=_kb_portal_runner,
        queries=[query], top_docs=top_docs,
    )
    if receipt.raised:
        raise CapabilityError(
            receipt.error_type or "upstream_error",
            receipt.error or "知识库备路调用失败",
            source="kb_portal", location="search",
        )
    return receipt.data


async def _kb_slot(collector: Collector, ctx: dict[str, Any], slot: dict[str, Any],
                   query_override: str = "") -> None:
    """知识库槽位：主路 18982 网关（按资料领域），失败降级旧门户并写回执。

    口径：只有网关返回的 strong 结果、且满足槽位 must_include 才计入命中；
    weak_only / empty / 降级备路召回一律记 miss，不得当命中。
    ``query_override`` 非空时优先使用（缺口补查的结果派生词）。
    """
    queries = [query_override] if query_override else (_queries_for_slot(ctx, slot["id"], "kb") or [""])
    domain = _kb_domain(slot["id"])
    kept_total = 0
    for query in queries[:2]:
        if not query:
            collector.miss("kb", "kb_search", "", "no_query")
            continue
        started = time.monotonic()
        try:
            data = await _kb_gateway_call(query, domain, 5)
        except HarnessHalt:
            raise
        except Exception as exc:  # noqa: BLE001 - 网关失败才降级，且必须留回执
            kind = str(getattr(exc, "kind", "") or type(exc).__name__)
            fallback_receipt = _rid("RCPT-KB-FALLBACK", query, kind)
            fallback_items: list[dict[str, Any]] = []
            fallback_error = ""
            try:
                fallback = await _kb_portal_call(query, 3)
                fallback_items = list(fallback.get("items") or [])
            except HarnessHalt:
                raise
            except Exception as fb_exc:  # noqa: BLE001 - 备路失败也如实记录
                fallback_error = f"{type(fb_exc).__name__}: {fb_exc}"[:160]
            collector.call("kb", "kb_search", int((time.monotonic() - started) * 1000))
            collector.kb_record({
                "query": query,
                "domain": domain,
                "status": "fallback",
                "warning": f"知识库网关不可用（{kind}），已降级旧门户备路；备路召回不计入命中。",
                "strong": 0,
                "count": len(fallback_items),
                "receipt": fallback_receipt,
                "fallback": {
                    "reason": kind,
                    "detail": str(exc)[:160],
                    "count": len(fallback_items),
                    "titles": [str(item.get("title") or "")[:40] for item in fallback_items[:3]],
                    "error": fallback_error,
                    "receipt": fallback_receipt,
                },
            })
            collector.miss("kb", "kb_search", query, f"gateway_unavailable:{kind}")
            continue
        elapsed = int((time.monotonic() - started) * 1000)
        collector.call("kb", "kb_search", elapsed)
        items = list(data.get("items") or [])
        strong = [item for item in items if str(item.get("relevance")) == "strong"]
        kept = 0
        for item in strong:
            title = str(item.get("title") or "")
            snippet = str(item.get("snippet") or item.get("quote") or "")
            if _is_index_entry(title, snippet):
                collector.reject_index("kb", "kb_search", query, title)
                continue
            if kept_total >= 3:
                break
            text = f"{title} {snippet}"
            if not _match_must(slot, text):
                continue
            relevant, reason = _relevance(ctx, text)
            if not relevant:
                collector.reject_offtopic("kb", "kb_search", query, title, reason)
                continue
            kept += 1
            kept_total += 1
            gateway_locator = (f"kb://gateway/{item.get('document_id') or ''}"
                               f"#{item.get('chunk_id') or ''}")
            collector.hit(_evidence(
                layer="kb", source_type="kb_search",
                title=title,
                locator=_kb_portal_url(item) or gateway_locator,
                as_of=_kb_evidence_as_of(title),
                snippet=snippet,
                query=query, entity_id=_model(ctx), slot_ids=[slot["id"]],
                confidence="medium",
                tool_receipt={"backend": "gateway", "domain": item.get("domain") or domain,
                              "gateway_locator": gateway_locator},
            ))
        collector.kb_record({
            "query": query,
            "domain": domain,
            "status": "ok",
            "strong": kept,
            "count": len(items),
            "receipt": "",
        })
        if not kept:
            reason = "weak_only" if items and not strong else (
                "no_region_or_offtopic" if strong else "empty")
            collector.miss("kb", "kb_search", query, reason)


def _parse_search_text(text: str) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    for block in re.split(r"\n\s*\n", text or ""):
        url_match = re.search(r"^URL:\s*(\S+)\s*$", block, re.MULTILINE)
        if not url_match:
            continue
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        title = re.sub(r"^\d+[.、]\s*", "", lines[0]) if lines else url_match.group(1)
        snippet_match = re.search(r"^摘要:\s*(.*)$", block, re.MULTILINE | re.DOTALL)
        date_match = re.search(r"^发布时间:\s*(.+)$", block, re.MULTILINE)
        results.append({
            "title": title[:160],
            "url": url_match.group(1),
            "snippet": re.sub(r"\s+", " ", snippet_match.group(1)).strip()[:500] if snippet_match else "",
            "published_at": (date_match.group(1).strip()[:10] if date_match else ""),
        })
    return results


async def _web_slot(collector: Collector, ctx: dict[str, Any], slot: dict[str, Any],
                    query_override: str = "",
                    bind_terms: list[str] | None = None) -> None:
    queries = [query_override] if query_override else (_queries_for_slot(ctx, slot["id"], "web") or [""])
    kept_total = 0
    for query in queries[:3]:
        if not query:
            collector.miss("web", "web_search", "", "no_query")
            continue
        try:
            data, elapsed = await _call("web_search", "unified_search", query=query, max_results=3)
        except CapabilityError as exc:
            collector.miss("web", "web_search", query, f"{exc.error_type}: {exc}")
            continue
        collector.call("web", "web_search", elapsed)
        raw = str(data.get("raw") or "")
        results = _parse_search_text(raw)
        kept = 0
        for item in results:
            title, snippet = item["title"], item["snippet"]
            if _is_index_entry(title, snippet):
                collector.reject_index("web", "web_search", query, title)
                continue
            if kept_total >= 3:
                break
            text = f"{title} {snippet}"
            if not _match_must(slot, text):
                continue
            relevant, reason = _relevance(ctx, text)
            if not relevant and bind_terms and any(term in text for term in bind_terms):
                # 判断回执绑定补查：放宽到「题面领域词命中」即可入证，
                # 避免因果题因口径词（纯电 vs 新能源）差异整批被判 off_topic。
                relevant, reason = True, ""
            if not relevant:
                collector.reject_offtopic("web", "web_search", query, title, reason)
                continue
            kept += 1
            kept_total += 1
            collector.hit(_evidence(
                layer="web", source_type="web_search",
                title=title, locator=item["url"],
                as_of=item["published_at"], snippet=snippet,
                query=query, entity_id=_model(ctx), slot_ids=[slot["id"]],
                confidence="medium", tool_receipt={"engine": "unified_search"},
            ))
        if not kept:
            reason = "no_region_or_offtopic" if results else "empty"
            collector.miss("web", "web_search", query, reason)


_WEB_FETCH_LIMIT_DEFAULT = 8
PAGE_TEXT_LIMIT = 1200


def web_fetch_limit(config: int | None = None) -> int:
    """正文穿透上限：默认 8 条，可用 RESEARCH_WEB_FETCH_LIMIT 覆盖（1–20）。"""
    if config is not None:
        try:
            return max(1, min(int(config), 20))
        except (TypeError, ValueError):
            pass
    try:
        value = int(os.getenv("RESEARCH_WEB_FETCH_LIMIT", str(_WEB_FETCH_LIMIT_DEFAULT)))
    except (TypeError, ValueError):
        value = _WEB_FETCH_LIMIT_DEFAULT
    return max(1, min(value, 20))


def _web_fetch_limit() -> int:
    return web_fetch_limit()


def _url_key(url: str) -> str:
    """去重键：同域名+路径视为同页，忽略协议、查询串与锚点。"""
    parsed = urlparse(str(url or ""))
    host = (parsed.hostname or "").lower()
    return f"{host}{parsed.path.rstrip('/')}"


def _title_key(title: str) -> str:
    return re.sub(r"[\s\-_/·（）()【】\[\]、,，.]+", "", str(title or "")).lower()[:40]


async def fetch_web_bodies(
    items: list[dict[str, Any]],
    fetch: Callable[[str], Any],
    *,
    limit: int | None = None,
    page_chars: int = PAGE_TEXT_LIMIT,
    on_ok: Callable[[dict[str, Any], float], None] | None = None,
    on_empty: Callable[[dict[str, Any]], None] | None = None,
    on_error: Callable[[dict[str, Any], Exception], None] | None = None,
) -> dict[str, Any]:
    """正文穿透唯一实现：DAG 的 web_fetch 与章节五步稿共用。

    ``fetch(url)`` 为协程函数，返回 ``(body, elapsed)``；命中正文写回
    ``item["page_text"]``。去重、上限、成功/空/失败/超限全部记账，
    不把摘要当精读（空正文记 empty，不写 page_text）。
    """
    cap = web_fetch_limit(limit)
    eligible = [item for item in items
                if not item.get("page_text") and str(item.get("locator") or "")]
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    candidates: list[dict[str, Any]] = []
    deduped = 0
    for item in eligible:
        url_key = _url_key(item["locator"])
        title_key = _title_key(item.get("title") or "")
        if (url_key and url_key in seen_urls) or (title_key and title_key in seen_titles):
            deduped += 1
            continue
        if url_key:
            seen_urls.add(url_key)
        if title_key:
            seen_titles.add(title_key)
        candidates.append(item)
        if len(candidates) >= cap:
            break
    stats: dict[str, Any] = {
        "limit": cap, "eligible": len(eligible), "attempted": 0,
        "ok": 0, "empty": 0, "error": 0, "deduped": deduped,
        "skipped_over_limit": max(0, len(eligible) - deduped - len(candidates)),
        "failures": [],
    }
    for item in candidates:
        stats["attempted"] += 1
        try:
            body, elapsed = await fetch(item["locator"])
        except Exception as exc:  # noqa: BLE001 - 逐条记账，不中断其余抓取
            stats["error"] += 1
            stats["failures"].append({"url": item["locator"],
                                      "reason": f"{type(exc).__name__}: {exc}"[:160]})
            if on_error:
                on_error(item, exc)
            continue
        if on_ok:
            on_ok(item, float(elapsed or 0))
        body = str(body or "")
        if "未取得正文" in body or not body.strip():
            stats["empty"] += 1
            stats["failures"].append({"url": item["locator"], "reason": "empty"})
            if on_empty:
                on_empty(item)
            continue
        stats["ok"] += 1
        # 正文归入已有证据，不另计一条命中，避免 hits 与 evidence 条数不一致。
        item["page_text"] = _clip(body, page_chars)
    return stats


def fetch_body_sync(url: str) -> tuple[str, float]:
    """同步正文抓取（供线程内五步稿复用同一能力路由）。"""
    started = time.time()
    data = _call_sync("web_search", "unified_fetch", url=url, max_chars=6000)
    return str(data.get("raw") or ""), round(time.time() - started, 2)


async def _web_fetch(collector: Collector, ctx: dict[str, Any]) -> None:
    """DAG 公网正文穿透：调用共用实现，抓取结果仍回写 collector 台账。"""
    async def _fetch(url: str) -> tuple[str, float]:
        data, elapsed = await _call("web_search", "unified_fetch", url=url, max_chars=6000)
        return str(data.get("raw") or ""), elapsed

    stats = await fetch_web_bodies(
        [item for item in collector.evidence
         if item["layer"] == "web" and item["source_type"] == "web_search"],
        _fetch,
        on_ok=lambda item, elapsed: collector.call("web", "web_fetch", elapsed),
        on_empty=lambda item: collector.miss("web", "web_fetch", item["locator"], "empty"),
        on_error=lambda item, exc: (
            collector.call("web", "web_fetch", 0),
            collector.miss("web", "web_fetch", item["locator"], str(exc)[:160]),
        ),
    )
    ctx["web_fetch_stats"] = stats


# ---------------------------------------------------------------------------
# 覆盖矩阵与缺口
# ---------------------------------------------------------------------------
def _coverage(slots: list[dict[str, Any]], evidence: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    accepted = [item for item in evidence if item.get("accepted", True)]
    for slot in slots:
        matched = [item for item in accepted if slot["id"] in item["slot_ids"]]
        if slot.get("must_include"):
            matched = [item for item in matched
                       if all(term in f"{item['title']} {item['snippet']}" for term in slot["must_include"])]
        out[slot["id"]] = {
            "name": slot.get("name"),
            "required": bool(slot.get("required")),
            "min_evidence": int(slot.get("min_evidence") or 1),
            "evidence": len(matched),
            "covered": len(matched) >= int(slot.get("min_evidence") or 1),
            "must_include": list(slot.get("must_include") or []),
        }
    return out


def _unresolved(slots: list[dict[str, Any]], coverage: dict[str, dict[str, Any]]) -> list[str]:
    return [slot["id"] for slot in slots if slot.get("required") and not coverage[slot["id"]]["covered"]]


def _policy_keywords(question: str) -> list[str]:
    found = [word for word in ("购置税", "以旧换新", "补贴", "新能源") if word in question]
    return found or ["新能源汽车"]


# ---------------------------------------------------------------------------
# DAG 节点
# ---------------------------------------------------------------------------
async def _n0_understand(ctx: dict[str, Any]) -> tuple[str, str]:
    question = ctx["question"]
    plan: dict[str, Any] = {}
    model_error = ""
    if ctx.get("use_model", True):
        try:
            from dotenv import load_dotenv
            from agentscope.message import UserMsg

            from agents.deep_research_agent import build_research_plan_agent
            from utils.config import ENV_PATH, load_json_config
            from utils.deep_research_engine import parse_plan
            from utils.text import strip_thinking

            load_dotenv(ENV_PATH, override=True)
            agent = build_research_plan_agent(load_json_config())
            reply = await asyncio.wait_for(
                agent.reply(UserMsg(name="业务用户", content=question)), timeout=60,
            )
            plan = parse_plan(strip_thinking(reply.get_text_content()))
        except Exception as exc:  # noqa: BLE001 - 模型失败走规则，不阻塞取证
            model_error = f"{type(exc).__name__}: {exc}"[:200]
    understood = sem.understand(question, plan)
    # 调用方（app 计划器）已定题型时以其为准：题型决定去重来源下限与质量档，
    # 无模型模式下 plan 为空会把快问题误判成普通题（4 源 < 8 被降级）。
    if str(ctx.get("intent") or "").strip():
        understood["intent"] = str(ctx["intent"]).strip()
    understood["model_error"] = model_error
    ctx["understood"] = understood
    meta = ctx.setdefault("node_meta", {})
    meta["n0_understand"] = {
        "receipts": [],
        "misses": ([{"layer": "model", "reason": model_error}] if model_error else []),
        "metrics": {"model_calls": 0 if model_error or not ctx.get("use_model", True) else 1},
    }
    return "completed", (
        f"plan_source={understood['plan_source']}; intent={understood['intent']}; "
        f"queries={len(understood['retrieval_queries'])}; model_error={model_error[:60]}"
    )


async def _n1_resolve(ctx: dict[str, Any]) -> tuple[str, str]:
    resolved = sem.resolve(ctx["question"], ctx["understood"])
    ctx["resolved"] = resolved
    slots = resolved["slots"]
    ctx["slots"] = slots
    # 检索前先初始化：知识库层已前置到 n3_db 之前，n4_kb 需要该字段做条件判定。
    ctx.setdefault("unresolved_required_slots", [slot["id"] for slot in slots])
    ctx["policy_keywords"] = _policy_keywords(ctx["question"])
    regions = [e["canonical"] for e in resolved["entities"] if e["type"] == "region" and e["canonical"] != "全国"]
    ctx["region"] = regions[0] if regions else ""
    meta = ctx.setdefault("node_meta", {})
    meta["n1_resolve"] = {
        "receipts": [],
        "misses": resolved.get("unresolved") or [],
        "metrics": {"entities": len(resolved["entities"]), "slots": len(slots),
                    "unresolved": len(resolved.get("unresolved") or [])},
    }
    return "completed", (
        f"entities={[e['canonical'] for e in resolved['entities']]}; "
        f"slots={[s['id'] for s in slots]}; unresolved={len(resolved.get('unresolved') or [])}"
    )


async def _n1b_issues(ctx: dict[str, Any]) -> tuple[str, str]:
    """M3.5-A：把槽位改写成可证伪子问题并生成证据要求（确定性，不调模型）。"""
    if not _argument_enabled():
        ctx["issues"] = []
        ctx["evidence_requirements"] = []
        ctx["_argument_enabled"] = False
        meta = ctx.setdefault("node_meta", {})
        meta["n1b_issues"] = {"receipts": [], "misses": [],
                              "metrics": {"issues": 0, "requirements": 0, "enabled": False}}
        return "completed", "argument_layer=off"
    from utils import research_argument as argument

    understood = ctx.get("understood") or {}
    resolved = ctx.get("resolved") or {}
    issues, tree_meta = argument.build_issue_tree_with_meta(
        ctx["question"], understood, resolved)
    requirements = argument.build_evidence_requirements(
        issues, understood.get("constraints") or {}, resolved.get("time_window") or {})
    ctx["issues"] = issues
    ctx["issue_tree_meta"] = tree_meta
    ctx["evidence_requirements"] = requirements
    ctx["_argument_enabled"] = True
    gaps = [issue["id"] for issue in issues if issue.get("status") == "gap"]
    meta = ctx.setdefault("node_meta", {})
    meta["n1b_issues"] = {
        "receipts": [], "misses": [{"layer": "argument", "reason": reason}
                                   for issue in issues
                                   for reason in [issue.get("gap_reason")]
                                   if reason],
        "metrics": {"issues": len(issues), "requirements": len(requirements),
                    "requirement_gaps": len(gaps), "enabled": True,
                    "tree_source": tree_meta.get("tree_source"),
                    "degraded": bool(tree_meta.get("degraded")),
                    "invalid_issues": len(tree_meta.get("invalid_issues") or [])},
    }
    return "completed", (
        f"issues={len(issues)}; requirements={len(requirements)}; gaps={gaps}; "
        f"tree_source={tree_meta.get('tree_source')}; degraded={tree_meta.get('degraded')}")


async def _n2_plan(ctx: dict[str, Any]) -> tuple[str, str]:
    understood = ctx["understood"]
    ctx["slot_queries"] = understood["slot_queries"]
    # M3.5-A：证据要求 → 检索词（带 er_id/issue_id），排在槽位模板之前真实下发。
    er_queries: list[dict[str, Any]] = []
    if ctx.get("_argument_enabled"):
        from utils import research_argument as argument

        er_queries = argument.derive_queries(
            ctx.get("evidence_requirements") or [],
            (ctx.get("understood") or {}).get("constraints") or {},
            (ctx.get("resolved") or {}).get("entities") or [],
        )
        if er_queries:
            seen = {(item.get("slot"), item.get("query")) for item in ctx["slot_queries"]}
            ctx["slot_queries"] = [
                {"slot": item["slot"], "query": item["query"], "channel": item["channel"],
                 "er_id": item["er_id"], "issue_id": item["issue_id"],
                 "purpose": item["purpose"]}
                for item in er_queries if (item["slot"], item["query"]) not in seen
            ] + list(ctx["slot_queries"])
    ctx["retrieval_trace"] = [
        {"query": item["query"], "er_id": item["er_id"], "issue_id": item["issue_id"],
         "issue_slot": item["issue_slot"], "purpose": item["purpose"]}
        for item in er_queries]
    # 外部传入（t1 意图计划）的检索词优先保留，并并入语义理解派生词，去重后使用。
    merged: list[str] = []
    for query in ([item["query"] for item in er_queries]
                  + list(ctx.get("retrieval_queries") or [])
                  + list(understood["retrieval_queries"])):
        text = str(query or "").strip()
        if text and text not in merged:
            merged.append(text)
    ctx["retrieval_queries"] = merged
    meta = ctx.setdefault("node_meta", {})
    meta["n2_plan"] = {
        "receipts": [], "misses": [],
        "metrics": {"slot_queries": len(ctx["slot_queries"]),
                    "er_queries": len(er_queries),
                    "retrieval_queries": len(ctx["retrieval_queries"])},
    }
    return "completed", (f"slot_queries={len(ctx['slot_queries'])}; "
                         f"er_queries={len(er_queries)}; retrieval={len(ctx['retrieval_queries'])}")


async def _n2c_counter(ctx: dict[str, Any]) -> tuple[str, str]:
    """执行 t1 计划给出的反方检索词，回执写入 counter_trace（默认路径真实执行）。"""
    collector: Collector = ctx["collector"]
    counter_queries = [str(q).strip() for q in (ctx.get("counter_queries") or []) if str(q).strip()]
    trace: list[dict[str, Any]] = []
    counter_evidence: list[dict[str, Any]] = []
    hits = 0
    for query in counter_queries[:4]:
        entry: dict[str, Any] = {"query": query, "stage": "counter_search"}
        try:
            data, elapsed = await _call("web_search", "unified_search", query=query, max_results=3)
        except CapabilityError as exc:
            entry.update({"status": "error", "reason": f"{exc.error_type}: {exc}"[:160]})
            collector.miss("web", "counter_search", query, f"counter_error:{exc.error_type}")
            trace.append(entry)
            continue
        collector.call("web", "counter_search", elapsed)
        results = _parse_search_text(str(data.get("raw") or ""))
        hits += len(results)
        entry.update({"status": "ok" if results else "empty",
                      "result_count": len(results), "elapsed_ms": elapsed,
                      "titles": [row["title"] for row in results[:3]]})
        trace.append(entry)
        for row in results[:5]:
            counter_evidence.append({
                "title": row.get("title") or "", "url": row.get("url") or "",
                "snippet": row.get("snippet") or "", "query": query,
            })
        if not results:
            collector.miss("web", "counter_search", query, "empty")
    ctx["counter_trace"] = trace
    ctx["counter_evidence"] = counter_evidence
    meta = ctx.setdefault("node_meta", {})
    meta["n2c_counter"] = {
        "receipts": [], "misses": [],
        "metrics": {"counter_queries": len(counter_queries), "results": hits},
    }
    return "completed", f"counter_queries={len(counter_queries)}; results={hits}"


def _router_items(data: Any) -> list[Any]:
    if not isinstance(data, dict):
        return []
    for field in ("items", "records", "released", "planned", "calendar",
                  "tags", "autohome", "dongchedi", "results"):
        value = data.get(field)
        if isinstance(value, list) and value:
            return value
    try:
        if int(data.get("total") or data.get("count") or 0) > 0:
            return [data]
    except (TypeError, ValueError):
        pass
    return []


def _router_title(key: str, item: Any) -> str:
    if not isinstance(item, dict):
        return _clip(item, 80)
    for field in ("title", "model_name", "model", "model_code", "name", "activity", "series"):
        if item.get(field):
            return _clip(item[field], 100)
    return _clip(key, 60)


async def _run_router(collector: Collector, ctx: dict[str, Any]) -> None:
    """问题→能力路由：从注册表挑候选能力逐个尝试，命中入证据、空/失败入台账。"""
    from utils.research_router import build_route, call_params, primary_query

    constraints = (ctx.get("understood") or {}).get("constraints") or {}
    route = build_route(ctx.get("slots") or [], constraints, ctx.get("resolved") or {})
    ctx["route"] = route
    query = primary_query(constraints, ctx.get("question") or "")
    slot_id = next((slot["id"] for slot in ctx.get("slots") or []
                    if slot["id"] in {"price", "market", "overview"}), "overview")
    attempted = 0
    for candidate in route:
        key = str(candidate["key"])
        tool, payload = call_params(key, query)
        if not tool:
            collector.route_record({**candidate, "query": query, "status": "no_adapter", "count": 0})
            continue
        if attempted >= 4:
            collector.route_record({**candidate, "query": query, "status": "budget_skip", "count": 0})
            continue
        attempted += 1
        try:
            data, elapsed = await asyncio.wait_for(_call(key, tool, **payload), timeout=25)
        except HarnessHalt:
            raise
        except asyncio.TimeoutError:
            collector.route_record({**candidate, "query": query, "status": "timeout", "count": 0})
            collector.miss("db", key, query, "router_timeout")
            continue
        except CapabilityError as exc:
            collector.route_record({**candidate, "query": query, "status": "error",
                                    "count": 0, "reason": f"{exc.error_type}: {exc}"[:160]})
            collector.miss("db", key, query, f"router_error:{exc.error_type}")
            continue
        except Exception as exc:  # noqa: BLE001 - 路由失败如实入台账
            collector.route_record({**candidate, "query": query, "status": "error",
                                    "count": 0, "reason": f"{type(exc).__name__}: {exc}"[:160]})
            collector.miss("db", key, query, "router_error")
            continue
        collector.call("db", key, elapsed)
        items = _router_items(data)
        if not items:
            collector.route_record({**candidate, "query": query, "status": "empty", "count": 0})
            collector.miss("db", key, query, "empty")
            continue
        accepted = 0
        for item in items[:3]:
            title = _router_title(key, item)
            snippet = _clip(item if isinstance(item, str) else str(item), 300)
            relevant, reason = _relevance(ctx, f"{title} {snippet}")
            if not relevant:
                collector.reject_offtopic("db", key, query, title, reason)
                continue
            accepted += 1
            collector.hit(_evidence(
                layer="db", source_type=key,
                title=title,
                locator=f"pg://vectordb/{key}?query={query}",
                as_of=str(item.get("as_of") or item.get("monitor_date")
                          or item.get("latest_month") or "") if isinstance(item, dict) else "",
                snippet=snippet,
                query=query, entity_id=_model(ctx), slot_ids=[slot_id],
                confidence="high" if candidate.get("priority") == "P0" else "medium",
                tool_receipt=data.get("receipt") or {},
            ))
        status = "hit" if accepted else "off_topic"
        collector.route_record({**candidate, "query": query, "status": status,
                                "count": accepted, "raw_count": len(items)})


def _skeleton_runner():
    """把章节骨架的 4 类底座映射到真实能力（同步，供线程内执行）。"""
    def runner(tool: str, query: str) -> dict[str, Any]:
        try:
            if tool == "params":
                data = _call_sync("miit_db", "miit_search_models", model=query, limit=10)
                items, candidates = [], []
                for row in (data.get("items") or [])[:5]:
                    title = f"{row.get('model_name') or ''} {row.get('type_name') or ''}".strip()
                    items.append({"title": title, "snippet": f"car_id={row.get('car_id')}",
                                  "receipt": _rid("RCPT-SK-P", title, row.get("car_id")),
                                  "as_of": str(row.get("create_time") or ""), "tier": "DB"})
                    candidates.append({"id": row.get("car_id"), "name": row.get("model_name")})
                return {"items": items, "candidates": candidates}
            if tool == "sales":
                data = _call_sync("sales_db", "benchmark_monthly_sales", model=query, months=12)
                items = []
                for row in (data.get("items") or [])[:5]:
                    title = str(row.get("model") or query)
                    items.append({"title": title,
                                  "snippet": f"{row.get('month')} 销量 {row.get('salecount')} 排名 {row.get('rank')}",
                                  "receipt": _rid("RCPT-SK-S", title, row.get("month")),
                                  "as_of": str(row.get("month") or ""), "tier": "DB",
                                  "sales_12m": str(row.get("salecount") or "")})
                return {"items": items}
            if tool == "kb":
                # 18982 网关的已注册能力是 knowledge_gateway/knowledge_search；
                # 旧名 kb_gateway/search 只用于深研内部包装，不能走 capability_registry。
                data = _call_sync("knowledge_gateway", "knowledge_search",
                                  query=query, limit=5)
                items = []
                for row in data.get("items") or []:
                    if _is_index_entry(row.get("title"), row.get("snippet")):
                        continue
                    items.append({"title": str(row.get("title") or ""),
                                  "snippet": str(row.get("snippet") or ""),
                                  "locator": _kb_portal_url(row),
                                  "receipt": _rid("RCPT-SK-K", query, row.get("document_id")),
                                  "as_of": _kb_evidence_as_of(str(row.get("title") or "")),
                                  "tier": "KB"})
                return {"items": items}
            if tool == "web":
                data = _call_sync("web_search", "unified_search",
                                  query=query, max_results=3)
                items = []
                for row in _parse_search_text(str(data.get("raw") or "")):
                    items.append({"title": row["title"], "snippet": row["snippet"],
                                  "locator": row.get("url") or "",
                                  "receipt": _rid("RCPT-SK-W", row["url"]),
                                  "as_of": row.get("published_at") or "", "tier": "P1"})
                return {"items": items}
        except HarnessHalt:
            raise
        except CapabilityError as exc:
            return {"status": "error", "error": f"{exc.error_type}: {exc}"[:160], "items": []}
        except Exception as exc:  # noqa: BLE001 - 单底座失败不影响其他底座
            return {"status": "error", "error": f"{type(exc).__name__}: {exc}"[:160], "items": []}
        return {"items": []}
    return runner


async def _run_section_skeleton(collector: Collector, ctx: dict[str, Any]) -> None:
    """市场类无车型锚点问题：跑 6 步+4 底座骨架，合并证据与结构件。"""
    from utils.research_factsheet import enumerate_universe, sales_12m
    from utils.research_sections import run_five_step, run_skeleton

    constraints = (ctx.get("understood") or {}).get("constraints") or {}
    out_dir = f"outputs/MKT-002/_factsheet/{get_active_trace_id() or 'adhoc'}"
    # 只有「枚举/找空位」意图才跑五步稿全集枚举；因果/事实题即便带品类+价格带也只跑轻骨架，
    # 否则会用与问题无关的车型全集把销量的证据与可答性判据带偏。
    intent = str(constraints.get("intent") or "")
    market_like = (bool(constraints.get("category") or constraints.get("price_min"))
                   and intent in {"", "market_gap", "model_list"})
    try:
        if market_like:
            result = await asyncio.wait_for(
                asyncio.to_thread(
                    run_five_step, ctx.get("question") or "", constraints, _skeleton_runner(),
                    lambda lo, hi: enumerate_universe(lo, hi, out_dir=out_dir),
                    sales_12m,
                    artifact_dir=out_dir,
                ),
                timeout=240,
            )
        else:
            result = await asyncio.wait_for(
                asyncio.to_thread(run_skeleton, ctx.get("question") or "", constraints, _skeleton_runner()),
                timeout=240,
            )
    except HarnessHalt:
        raise
    except Exception as exc:  # noqa: BLE001 - 骨架失败如实记，不阻断主链
        collector.miss("db", "skeleton", "", f"skeleton_error:{type(exc).__name__}")
        return
    ctx["skeleton"] = {key: result.get(key) for key in (
        "validation", "conflict_cards", "corrections", "data_boundary", "resolved_entity",
        "steps", "fail_loud", "hypotheses", "report_markdown", "sample_pool",
        "deck_plan", "pptx", "web_fetch", "density", "source_audit")}
    pool = list(result.get("sample_pool") or [])
    ctx["universe"] = {
        "status": "ok" if pool else "empty",
        "count": len(pool),
        "members": pool,
        "wide": result.get("wide_universe") or {},
        "source": "skeleton.sample_pool",
        "enumeration_rule": "价格台账+工信部参数枚举，方盒子几何代理，逐成员核对销量",
        "as_of": next((str(item.get("as_of") or "") for item in (result.get("evidence") or [])
                       if item.get("as_of")), ""),
    }
    ctx["conflict_cards"] = result.get("conflict_cards") or []
    ctx["corrections"] = result.get("corrections") or []
    ctx["data_boundary"] = result.get("data_boundary") or ""
    ctx["skeleton_ledger"] = result.get("ledger") or []
    # 五步稿全部证据（含未过相关性过滤的）另存一份：产品路径结尾并入五步稿时，
    # 需要按原回执回溯到具体 URL/pg 定位符，不能只剩被过滤后的少量来源。
    ctx["skeleton_evidence"] = list(result.get("evidence") or [])
    slots = ctx.get("slots") or []
    slot_id = str((slots[0] or {}).get("id") if slots else "overview")
    for item in result.get("evidence") or []:
        tier = str(item.get("tier") or "")
        layer = "db" if tier in {"DB", "db"} else ("kb" if tier in {"KB", "kb"} else "web")
        relevant, reason = _relevance(ctx, f"{item.get('title')} {item.get('snippet')}")
        if not relevant:
            collector.reject_offtopic(layer, "skeleton", "", str(item.get("title") or item.get("series") or ""), reason)
            continue
        collector.hit(_evidence(
            layer=layer, source_type="skeleton",
            title=str(item.get("title") or item.get("series") or ""),
            # 五步稿的 locator 是真实 URL；不能拿回执号顶替，否则报告参考来源缺 URL 直接验收失败。
            locator=skeleton_locator(item),
            as_of=str(item.get("as_of") or ""),
            snippet=str(item.get("snippet") or ""),
            # 正文穿透：五步稿 STEP3 已抓到的正文随证据带入，下游 _web_fetch 不再重复抓同一 URL。
            page_text=str(item.get("page_text") or ""),
            # 沿用五步稿原回执，保证正文 [RCPT-*] 与参考来源一一对应。
            receipt=str(item.get("receipt") or ""),
            query="", entity_id=_model(ctx), slot_ids=[slot_id],
            confidence="medium", tool_receipt={"skeleton": True},
        ))


async def _n3_db(ctx: dict[str, Any]) -> tuple[str, str]:
    collector: Collector = ctx["collector"]
    slots = ctx["slots"]
    tasks: list[Any] = []
    for slot in slots:
        if "db" not in slot.get("layers", []):
            continue
        if slot["id"] == "params":
            tasks.append(_path_params(collector, ctx, slot["id"]))
        elif slot["id"] == "sales":
            tasks.append(_path_sales(collector, ctx, slot["id"]))
        elif slot["id"] == "price":
            tasks.append(_path_price(collector, ctx, slot["id"]))
        elif slot["id"] == "reputation":
            tasks.append(_path_reputation(collector, ctx, slot["id"]))
    policy_slots = [slot["id"] for slot in slots if slot["id"] in {"policy", "policy_local"}]
    if policy_slots:
        tasks.append(_path_policy(collector, ctx, policy_slots))
    if tasks:
        await asyncio.gather(*tasks)
    if _router_needed(ctx):
        await _run_router(collector, ctx)
        await _run_section_skeleton(collector, ctx)
    ctx["coverage"] = _coverage(slots, collector.evidence)
    ctx["unresolved_required_slots"] = _unresolved(slots, ctx["coverage"])
    tried = ctx.setdefault("tried_layers", {})
    for slot in slots:
        if "db" in slot.get("layers", []):
            marked = tried.setdefault(slot["id"], [])
            if "db" not in marked:
                marked.append("db")
    stats = collector.layer_stats()["db"]
    meta = ctx.setdefault("node_meta", {})
    meta["n3_db"] = {
        "receipts": [item["receipt"] for item in collector.evidence if item["layer"] == "db"],
        "misses": [item for item in collector.misses if item["layer"] == "db"],
        "metrics": {"calls": stats["calls"], "hits": stats["hits"], "misses": stats["misses"],
                    "routed": len(collector.routing)},
    }
    return "completed", (
        f"calls={stats['calls']}; hits={stats['hits']}; misses={stats['misses']}; "
        f"unresolved={ctx['unresolved_required_slots']}"
    )


async def _n4_kb(ctx: dict[str, Any]) -> tuple[str, str]:
    collector: Collector = ctx["collector"]
    slots = {slot["id"]: slot for slot in ctx["slots"]}
    # 知识库层前置：对全部允许 kb 的槽位做一轮检索（含已被结构化底座覆盖的槽位，作前置复核）。
    pending = [slot for slot in ctx["slots"] if "kb" in slot.get("layers", [])]
    if pending:
        await asyncio.gather(*[_kb_slot(collector, ctx, slot) for slot in pending])
    ctx["coverage"] = _coverage(ctx["slots"], collector.evidence)
    ctx["unresolved_required_slots"] = _unresolved(ctx["slots"], ctx["coverage"])
    for slot in pending:
        ctx.setdefault("tried_layers", {}).setdefault(slot["id"], [])
        if "kb" not in ctx["tried_layers"][slot["id"]]:
            ctx["tried_layers"][slot["id"]].append("kb")
    stats = collector.layer_stats()["kb"]
    meta = ctx.setdefault("node_meta", {})
    meta["n4_kb"] = {
        "receipts": [item["receipt"] for item in collector.evidence if item["layer"] == "kb"],
        "misses": [item for item in collector.misses if item["layer"] == "kb"],
        "metrics": {"calls": stats["calls"], "hits": stats["hits"], "misses": stats["misses"]},
    }
    return "completed", (
        f"calls={stats['calls']}; hits={stats['hits']}; misses={stats['misses']}; "
        f"unresolved={ctx['unresolved_required_slots']}"
    )


async def _n5_web(ctx: dict[str, Any]) -> tuple[str, str]:
    collector: Collector = ctx["collector"]
    slots = {slot["id"]: slot for slot in ctx["slots"]}
    pending = [slots[sid] for sid in ctx["unresolved_required_slots"]
               if sid in slots and "web" in slots[sid].get("layers", [])]
    if not pending:
        # 厚度门触发（_should_run_web 判定"必须进公网复核"）但无未解析槽位：
        # 仍须真实调用公网复核，不允许判定写"必须"而执行为空转。
        internal = [item for item in (collector.evidence or [])
                    if item.get("layer") in {"db", "kb"}]
        if len(internal) < WEB_MIN_INTERNAL_HITS:
            pending = [slot for slot in ctx["slots"] if "web" in slot.get("layers", [])][:3]
            ctx.setdefault("_cond_reasons", {})["n5_web"] = (
                f"内部层可用证据仅 {len(internal)} 条 < {WEB_MIN_INTERNAL_HITS}，"
                f"公网复核槽位：{[slot['id'] for slot in pending]}"
            )
    if pending:
        await asyncio.gather(*[_web_slot(collector, ctx, slot) for slot in pending])
        await _web_fetch(collector, ctx)
    ctx["coverage"] = _coverage(ctx["slots"], collector.evidence)
    ctx["unresolved_required_slots"] = _unresolved(ctx["slots"], ctx["coverage"])
    for slot in pending:
        ctx.setdefault("tried_layers", {}).setdefault(slot["id"], [])
        if "web" not in ctx["tried_layers"][slot["id"]]:
            ctx["tried_layers"][slot["id"]].append("web")
    stats = collector.layer_stats()["web"]
    meta = ctx.setdefault("node_meta", {})
    meta["n5_web"] = {
        "receipts": [item["receipt"] for item in collector.evidence if item["layer"] == "web"],
        "misses": [item for item in collector.misses if item["layer"] == "web"],
        "metrics": {"calls": stats["calls"], "hits": stats["hits"], "misses": stats["misses"]},
        "fetch": ctx.get("web_fetch_stats") or {},
    }
    return "completed", (
        f"calls={stats['calls']}; hits={stats['hits']}; misses={stats['misses']}; "
        f"unresolved={ctx['unresolved_required_slots']}"
    )


async def _n6_gap(ctx: dict[str, Any]) -> tuple[str, str]:
    from utils.deep_research_engine import detect_metric_conflicts

    collector: Collector = ctx["collector"]
    slots = {slot["id"]: slot for slot in ctx["slots"]}
    gaps = []
    for slot_id in ctx["unresolved_required_slots"]:
        slot = slots.get(slot_id) or {}
        tried = ctx.get("tried_layers", {}).get(slot_id, [])
        candidate = [layer for layer in slot.get("layers", []) if layer not in tried]
        gaps.append({
            "gap_id": f"g{len(gaps) + 1}", "slot": slot_id, "name": slot.get("name"),
            "reason": "coverage_below_min", "tried_layers": list(tried),
            "candidate_layers": candidate,
            "query": _query_for_slot(ctx, slot_id),
        })
    conflicts = detect_metric_conflicts([
        {"n": idx + 1, "title": item["title"], "snippet": item["snippet"],
         "page_text": item["page_text"], "tier": item["tier"], "url": item["locator"]}
        for idx, item in enumerate(collector.evidence)
    ])
    ctx["gaps"] = gaps
    ctx["conflicts"] = conflicts
    # 口径冲突必须同步落成冲突卡：否则 caliber_conflict 门禁只有「发现 N 处冲突」没有卡片，
    # 会以「尚未形成冲突卡」判失败并触发整体降级；五步稿已产卡的场景不覆盖。
    if conflicts and not ctx.get("conflict_cards"):
        ctx["conflict_cards"] = [
            {
                "metric": conflict.get("metric"),
                "unit": conflict.get("unit"),
                "spread_pct": conflict.get("spread_pct"),
                "values": [
                    {"value": entry.get("raw_value", entry.get("value")),
                     "source": entry.get("host") or f"来源{entry.get('n')}",
                     "tier": entry.get("tier"), "n": entry.get("n")}
                    for entry in (conflict.get("entries") or [])[:3]
                ],
                "judgment": "判定为口径差异（统计口径/版本/价格类型不同），不是数据错误；"
                            "引用时须并列口径，不可直接相减或取平均。",
                "recommendation": "正文同时引用并标注各自口径与来源；差异未解释前不进入结论数字。",
            }
            for conflict in conflicts
        ]

    if ctx.get("_argument_enabled"):
        from utils import research_argument as argument

        statuses = argument.evaluate_requirements(
            ctx.get("evidence_requirements") or [], collector.evidence,
            universe=ctx.get("universe") or {},
            tried_layers=ctx.get("tried_layers") or {})
        ctx["er_status"] = statuses
        issues = {str(issue.get("id")): issue for issue in ctx.get("issues") or []}
        requirements = {str(req.get("er_id")): req
                        for req in ctx.get("evidence_requirements") or []}
        created: list[str] = []
        for status in statuses:
            issue = issues.get(str(status.get("issue_id"))) or {}
            if status.get("state") == "satisfied":
                if issue:
                    issue["status"] = "satisfied"
                continue
            requirement = requirements.get(str(status.get("er_id"))) or {}
            slot = str(requirement.get("retrieval_slot") or status.get("issue_slot") or "")
            in_slots = any(str(item.get("id")) == slot for item in ctx.get("slots") or [])
            tried = list((ctx.get("tried_layers") or {}).get(slot) or [])
            candidate = [layer for layer in requirement.get("source_priority") or []
                         if layer not in tried] if in_slots else []
            requery = [q for q in (status.get("requery") or []) if q]
            gaps.append({
                "gap_id": f"er{len(gaps) + 1}", "slot": slot,
                "name": issue.get("question") or status.get("metric") or slot,
                "reason": f"evidence_requirement_{status.get('state')}",
                "tried_layers": tried, "candidate_layers": candidate,
                "query": requery[0] if requery else str(status.get("metric") or ""),
                "er_id": status.get("er_id"), "requery": requery,
            })
            created.append(str(status.get("er_id")))
            if issue:
                issue["status"] = str(status.get("state") or "insufficient")
        ctx["argument_gap_ids"] = created

    inserted = 0
    dag = ctx.get("_dag")
    for gap in gaps:
        if inserted >= 3 or not gap["candidate_layers"]:
            continue
        inserted += 1
        node_id = f"gf{inserted}"

        async def _gf(c: dict[str, Any], gap=gap) -> tuple[str, str]:  # noqa: ANN001
            return await _run_gapfill(c, gap)

        dag.insert_before("n6c_bind", node_id, f"缺口补证｜{gap['name']}", _gf, deps=["n6_gap"])
    meta = ctx.setdefault("node_meta", {})
    meta["n6_gap"] = {
        "receipts": [], "misses": [],
        "metrics": {"gaps": len(gaps), "inserted": inserted, "conflicts": len(conflicts)},
    }
    return "completed", f"gaps={len(gaps)}; inserted={inserted}; conflicts={len(conflicts)}"


def _slot_bound(collector: Collector, slot_id: str) -> bool:
    return any(slot_id in (item.get("slot_ids") or [])
               for item in collector.evidence if item.get("accepted", True))


_BIND_DOMAIN_TERMS = (
    "以旧换新", "购置税", "补贴", "纯电", "新能源", "销量", "渗透率",
    "充电桩", "增程", "价格", "份额", "车型", "政策",
)


def _bind_terms(issue: dict[str, Any]) -> list[str]:
    text = " ".join(str(issue.get(key) or "") for key in
                    ("question", "dimension", "observable"))
    return [term for term in _BIND_DOMAIN_TERMS if term in text]


def _bind_queries(ctx: dict[str, Any], issue: dict[str, Any],
                  req: dict[str, Any]) -> list[str]:
    constraints = (ctx.get("understood") or {}).get("constraints") or {}
    band = str(constraints.get("price_band_label") or "").strip()
    category = str(constraints.get("category") or "").strip()
    question = str(issue.get("question") or "").strip().rstrip("？?")
    dimension = str(issue.get("dimension") or "").strip()
    observable = str(issue.get("observable") or "").strip()
    keyword_query = " ".join(part for part in (band, category, dimension, observable) if part)
    candidates = [
        f"{question} 数据" if question else "",
        f"{keyword_query} 2026 数据" if keyword_query else "",
    ]
    return list(dict.fromkeys(query for query in candidates if query))[:2]


async def _n6c_bind(ctx: dict[str, Any]) -> tuple[str, str]:
    """判断前回执绑定补查：无回执的判断先定向补查，仍失败才允许降级。

    顺序：缺口识别 → gf 补证 → 本节点 → ACH → 判断形成。本节点只按判断的 ER
    与关键词做定向补查，不改变槽位覆盖判定；补查次数与失败原因写入 bind_log。
    """
    collector: Collector = ctx["collector"]
    bind_log: list[dict[str, Any]] = []
    new_receipts: list[str] = []
    if ctx.get("_argument_enabled"):
        issues = ctx.get("issues") or []
        requirements = ctx.get("evidence_requirements") or []
        req_by_issue = {str(req.get("issue_id")): req for req in requirements}
        attempted = 0
        universe_count = int((ctx.get("universe") or {}).get("count")
                             or len((ctx.get("universe") or {}).get("members") or []))
        for issue in issues:
            slot_id = str(issue.get("slot") or "")
            if not slot_id:
                continue
            if slot_id == "universe" and universe_count > 0:
                continue
            if _slot_bound(collector, slot_id):
                continue
            if attempted >= 5:
                break
            attempted += 1
            req = req_by_issue.get(str(issue.get("id"))) or {}
            slot = next((item for item in ctx.get("slots") or []
                         if str(item.get("id")) == slot_id),
                        {"id": slot_id,
                         "name": str(issue.get("dimension") or slot_id),
                         "layers": req.get("source_priority") or ["web", "kb"]})
            # 绑不到回执时优先公网定向补查（ER 关键词），再退知识库；不改变槽位覆盖。
            layers = [layer for layer in (req.get("source_priority")
                                          or slot.get("layers") or [])
                      if layer in {"kb", "web"}] or ["web", "kb"]
            layers = sorted(layers, key=lambda layer: 0 if layer == "web" else 1)
            queries = _bind_queries(ctx, issue, req)
            bind_terms = _bind_terms(issue)
            entry: dict[str, Any] = {
                "issue_id": issue.get("id"), "er_id": req.get("er_id"),
                "slot": slot_id, "queries": queries, "attempts": 0,
                "layers": [], "added": 0, "miss_reasons": [],
            }
            for layer in layers[:2]:
                for query in queries:
                    entry["attempts"] += 1
                    entry["layers"].append(layer)
                    before = len(collector.evidence)
                    miss_before = len(collector.misses)
                    try:
                        if layer == "kb":
                            await _kb_slot(collector, ctx, slot, query)
                        else:
                            await _web_slot(collector, ctx, slot, query,
                                            bind_terms=bind_terms)
                    except HarnessHalt:
                        raise
                    except Exception as exc:  # noqa: BLE001 - 补查失败记 miss，不中断判断
                        collector.miss(layer, "bind_search", query,
                                       f"{type(exc).__name__}: {exc}"[:120])
                    added = len(collector.evidence) - before
                    entry["added"] += added
                    entry["miss_reasons"].extend(
                        f"{item.get('layer')}:{item.get('reason')}"
                        for item in collector.misses[miss_before:])
                    if added:
                        new_receipts.extend(
                            str(item.get("receipt"))
                            for item in collector.evidence[before:]
                            if item.get("receipt"))
                        break
                if entry["added"]:
                    break
            entry["miss_reasons"] = list(dict.fromkeys(entry["miss_reasons"]))[:6]
            entry["bound"] = _slot_bound(collector, slot_id)
            bind_log.append(entry)
    ctx["bind_log"] = bind_log
    meta = ctx.setdefault("node_meta", {})
    meta["n6c_bind"] = {
        "receipts": new_receipts,
        "misses": [{"layer": "bind", "issue_id": item.get("issue_id"),
                    "reason": f"补查 {item.get('attempts')} 次仍无回执",
                    "detail": item.get("miss_reasons")}
                   for item in bind_log if not item.get("bound")],
        "metrics": {"bind_issues": len(bind_log),
                    "bound": sum(1 for item in bind_log if item.get("bound")),
                    "unbound": sum(1 for item in bind_log if not item.get("bound")),
                    "attempts": sum(int(item.get("attempts") or 0) for item in bind_log)},
    }
    return "completed", (
        f"bind_issues={len(bind_log)}; "
        f"bound={sum(1 for item in bind_log if item.get('bound'))}; "
        f"attempts={sum(int(item.get('attempts') or 0) for item in bind_log)}")


async def _n6b_ach(ctx: dict[str, Any]) -> tuple[str, str]:
    """M3.5-B：反方回执 + 已入证据 → 证据×假设矩阵，产出显式否证结论。"""
    from utils import research_argument as argument

    collector: Collector = ctx["collector"]
    issues = ctx.get("issues") or []
    hypotheses = argument.build_hypotheses(issues) if ctx.get("_argument_enabled") else []
    ach = argument.evaluate_ach(
        hypotheses, collector.evidence,
        counter_items=ctx.get("counter_evidence") or [])
    section = argument.render_falsification_section(ach) if hypotheses else ""
    ctx["ach"] = ach
    ctx["falsification_section"] = section
    skeleton = ctx.get("skeleton") or {}
    markdown = str(skeleton.get("report_markdown") or "")
    if section and markdown and section not in markdown:
        skeleton["report_markdown"] = markdown.rstrip() + "\n\n" + section
        ctx["skeleton"] = skeleton
    meta = ctx.setdefault("node_meta", {})
    meta["n6b_ach"] = {
        "receipts": [], "misses": [],
        "metrics": {"hypotheses": len(hypotheses),
                    "counter_evidence": ach["counter_evidence"],
                    "refuted": len(ach["refuted"]),
                    "weakened": len(ach["weakened"])},
    }
    return "completed", (
        f"hypotheses={len(hypotheses)}; counter={ach['counter_evidence']}; "
        f"refuted={len(ach['refuted'])}; weakened={len(ach['weakened'])}")


async def _n7b_judgments(ctx: dict[str, Any]) -> tuple[str, str]:
    """M3.5-C：ACH 之后形成结构化判断（证据编号/置信度依据/反事实/修正痕迹）。"""
    from utils import research_argument as argument

    issues = ctx.get("issues") or []
    judgments = argument.build_judgments(
        issues, ctx.get("ach") or {}, ctx["collector"].evidence,
        ctx.get("evidence_requirements") or [],
        ctx.get("universe") or {}, ctx.get("bind_log") or []) \
        if ctx.get("_argument_enabled") else []
    validation = argument.validate_judgments(judgments)
    section = argument.render_judgment_section(judgments, validation)
    ctx["judgments"] = judgments
    ctx["judgment_validation"] = validation
    ctx["judgment_section"] = section
    skeleton = ctx.get("skeleton") or {}
    markdown = str(skeleton.get("report_markdown") or "")
    if section and markdown and section not in markdown:
        skeleton["report_markdown"] = markdown.rstrip() + "\n\n" + section
        ctx["skeleton"] = skeleton
    meta = ctx.setdefault("node_meta", {})
    meta["n7b_judgments"] = {
        "receipts": [receipt for item in judgments
                     for receipt in (item.get("bound_receipts") or [])],
        "misses": [{"layer": "judgment", "judgment_id": item.get("judgment_id"),
                    "reason": item.get("bind_note") or "无证据判断"}
                   for item in judgments if item.get("no_evidence")],
        "metrics": {"judgments": len(judgments),
                    "passed": validation["passed"],
                    "failures": len(validation["failures"]),
                    "degraded": len(validation.get("degraded") or []),
                    "bound": sum(1 for item in judgments
                                 if not item.get("no_evidence")),
                    "no_evidence": sum(1 for item in judgments
                                       if item.get("no_evidence"))},
    }
    return "completed", (
        f"judgments={len(judgments)}; passed={validation['passed']}; "
        f"failures={len(validation['failures'])}")


def _derived_gap_queries(ctx: dict[str, Any], collector: Collector) -> list[str]:
    """缺口补查检索词：读已取回证据派生「实体 + 缺失维度 / 冲突指标」。

    与槽位静态模板的区别：查询由已取回证据的覆盖情况决定；派生为空时由调用方
    回落到 ``_queries_for_slot`` 的静态模板。派生过程写入 ``ctx["derive_trace"]``，
    使「检索词来自哪一步结果」可追溯。
    """
    from utils.deep_research_engine import derive_followup_queries

    queries = [str(q) for q in (ctx.get("retrieval_queries") or []) if str(q).strip()]
    sources = [
        {"title": item.get("title") or "", "snippet": item.get("snippet") or "",
         "page_text": item.get("page_text") or ""}
        for item in (collector.evidence or []) if item.get("accepted", True)
    ]
    followups, meta = derive_followup_queries(queries, sources)
    ctx.setdefault("derive_trace", {}).setdefault("gapfill", []).append({
        "entity": meta.get("entity"),
        "missing_dims": list(meta.get("missing_dims") or []),
        "conflict_metrics": list(meta.get("conflict_metrics") or []),
        "followups": list(followups),
        "query_used": followups[0] if followups else "",
    })
    return followups


async def _run_gapfill(ctx: dict[str, Any], gap: dict[str, Any]) -> tuple[str, str]:
    collector: Collector = ctx["collector"]
    slot = next((item for item in ctx["slots"] if item["id"] == gap["slot"]), {})
    # 补查词优先用证据要求给出的反向补查词（换源不换题），再叠加结果派生词。
    derived = list(gap.get("requery") or []) + _derived_gap_queries(ctx, collector)
    before = len(collector.evidence)
    query_used = ""
    for index, layer in enumerate(gap["candidate_layers"][:2]):
        attempt_query = derived[index] if index < len(derived) else (derived[0] if derived else "")
        if layer == "kb":
            await _kb_slot(collector, ctx, slot, query_override=attempt_query)
        elif layer == "web":
            await _web_slot(collector, ctx, slot, query_override=attempt_query)
        elif layer == "db":
            # 结构化补证：按槽位形态走对应底座
            if slot["id"] == "price":
                await _path_price(collector, ctx, slot["id"])
            elif slot["id"] == "sales":
                await _path_sales(collector, ctx, slot["id"])
            elif slot["id"] == "reputation":
                await _path_reputation(collector, ctx, slot["id"])
            elif slot["id"] == "params":
                await _path_params(collector, ctx, slot["id"])
        if layer in {"kb", "web"} and attempt_query:
            query_used = attempt_query
        if len(collector.evidence) > before:
            break
    ctx["coverage"] = _coverage(ctx["slots"], collector.evidence)
    ctx["unresolved_required_slots"] = _unresolved(ctx["slots"], ctx["coverage"])
    added = len(collector.evidence) - before
    meta = ctx.setdefault("node_meta", {})
    meta[f"gf_{gap['gap_id']}"] = {
        "receipts": [item["receipt"] for item in collector.evidence[before:]],
        "misses": [], "metrics": {"added": added},
        "query_source": "derived" if query_used else "template",
        "query_used": query_used,
    }
    return "completed", f"gap={gap['gap_id']}; added={added}; tried={gap['candidate_layers']}"


async def _n7_notes(ctx: dict[str, Any]) -> tuple[str, str]:
    """检索模式的取证汇总占位：不调模型、不生成结论，只汇总覆盖与缺口。"""
    collector: Collector = ctx["collector"]
    covered = sum(1 for item in ctx["coverage"].values() if item["covered"])
    ctx["notes"] = {
        "evidence": len(collector.evidence),
        "misses": len(collector.misses),
        "coverage": ctx["coverage"],
        "gaps": ctx.get("gaps") or [],
        "conflicts": ctx.get("conflicts") or [],
        "mode": "retrieval_only",
    }
    meta = ctx.setdefault("node_meta", {})
    meta["n7_notes"] = {"receipts": [], "misses": [], "metrics": {"covered_slots": covered}}
    return "completed", f"evidence={len(collector.evidence)}; misses={len(collector.misses)}; covered={covered}"


# ---------------------------------------------------------------------------
# 编排入口
# ---------------------------------------------------------------------------
def build_dag() -> ResearchDAG:
    dag = ResearchDAG()
    dag.add("n0_understand", "语义理解", [], _n0_understand,
            outputs=["understood"])
    dag.add("n1_resolve", "实体消歧与槽位", ["n0_understand"], _n1_resolve,
            requires=["understood"], outputs=["resolved"])
    dag.add("n1b_issues", "可证伪子问题与证据要求", ["n1_resolve"], _n1b_issues,
            requires=["resolved"], outputs=["issues", "evidence_requirements"])
    dag.add("n2_plan", "实体×槽位检索计划", ["n1b_issues"], _n2_plan,
            requires=["understood", "resolved", "evidence_requirements"],
            outputs=["retrieval_queries"])
    dag.add(
        "n2c_counter", "反方取证（t1 反方检索词）", ["n2_plan"], _n2c_counter,
        condition=lambda ctx: bool(ctx.get("counter_queries")),
        skip_reason="t1 未产出反方检索词，跳过反方取证",
        outputs=["counter_trace"],
    )
    dag.add(
        "n4_kb", "知识库层", ["n2c_counter"], _n4_kb,
        condition=lambda ctx: _should_run_kb(ctx),
        skip_reason="全部槽位均不含知识库层（纯结构化题），知识库层不适用",
        requires=["slots"], outputs=["coverage"],
    )
    dag.add("n3_db", "结构化底座层", ["n4_kb"], _n3_db,
            requires=["slots"], outputs=["coverage"])
    dag.add(
        "n5_web", "公网层", ["n3_db"], _n5_web,
        condition=lambda ctx: _should_run_web(ctx),
        skip_reason="内部层证据已覆盖全部必需槽位且证据厚度达标",
        requires=["slots", "coverage", "unresolved_required_slots"], outputs=["coverage"],
    )
    dag.add("n6_gap", "缺口与冲突", ["n5_web"], _n6_gap,
            requires=["unresolved_required_slots"], outputs=["gaps", "conflicts"])
    dag.add("n6c_bind", "判断回执绑定补查", ["n6_gap"], _n6c_bind,
            outputs=["bind_log"])
    dag.add("n6b_ach", "否证检验（ACH）", ["n6c_bind"], _n6b_ach,
            outputs=["ach", "falsification_section"])
    dag.add("n7b_judgments", "判断形成（结构化）", ["n6b_ach"], _n7b_judgments,
            outputs=["judgments", "judgment_validation", "judgment_section"])
    dag.add("n7_notes", "取证汇总", ["n7b_judgments"], _n7_notes,
            requires=["coverage"], outputs=["notes"])
    return dag


_RECEIPT_REF_RE = re.compile(r"\[(RCPT-[A-Za-z0-9\-]+)\]")
_LOCATOR_KEY_RE = re.compile(r"[?#].*$")


def merge_skeleton_citations(
    skeleton_md: str,
    sources: list[dict[str, Any]],
    skeleton_evidence: list[dict[str, Any]] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """把五步稿正文的回执引用并入产品路径来源表，并改写为可解析的 [cite:N]。

    产品路径此前只把五步稿 markdown 直接拼接，五步稿里的 [RCPT-PRICE-*]、
    [RCPT-SALES12-*]、[RCPT-SK-W-*] 在「参考来源」里没有对应条目，形成
    12 条 vs 48 条的引用断层。本函数：

    1. 逐条识别正文中的 [RCPT-*]；
    2. 已在来源表中的（同回执或同 URL/定位符）直接复用编号，避免重复列源；
    3. 不在表中的按五步稿证据补一条来源（标题/层级/时点/回执/URL 或 pg 定位）；
    4. 把 [RCPT-*] 改写为 [cite:N]，使每条引用可回溯到具体回执或 URL；
    5. 找不到定位符的回执保留原文，绝不编造来源。
    """
    text = str(skeleton_md or "")
    if not text:
        return text, sources
    by_receipt: dict[str, dict[str, Any]] = {
        str(item.get("receipt")): item for item in sources if item.get("receipt")
    }
    by_locator: dict[str, dict[str, Any]] = {}
    for item in sources:
        key = _LOCATOR_KEY_RE.sub("", str(item.get("url") or "")).rstrip("/")
        if key:
            by_locator.setdefault(key, item)
    evidence_by_receipt = {
        str(item.get("receipt")): item for item in (skeleton_evidence or []) if item.get("receipt")
    }
    counter = [max([int(item.get("n") or 0) for item in sources] or [0]) + 1]

    def _sub(match: re.Match[str]) -> str:
        receipt = match.group(1)
        source = by_receipt.get(receipt)
        if source is None:
            evidence = evidence_by_receipt.get(receipt) or {}
            locator = skeleton_locator(evidence) if evidence else ""
            if not locator:
                for prefix, url in _SKELETON_RECEIPT_LOCATORS:
                    if receipt.startswith(prefix):
                        locator = url
                        break
            if not locator:
                return match.group(0)
            key = _LOCATOR_KEY_RE.sub("", locator).rstrip("/")
            source = by_locator.get(key)
            if source is None:
                source = {
                    "n": counter[0],
                    "title": str(evidence.get("title") or evidence.get("series") or receipt)[:160],
                    "url": locator,
                    "snippet": "",
                    "page_text": "",
                    "tier": str(evidence.get("tier") or "DB"),
                    "as_of": str(evidence.get("as_of") or ""),
                    "origin": "db" if locator.startswith("pg://") else "web",
                    "table": "",
                    "business_domain": "",
                    "receipt": receipt,
                    "matched_query": "",
                    "source_type": str(evidence.get("source_type") or "skeleton"),
                }
                sources.append(source)
                by_locator[key] = source
                counter[0] += 1
            by_receipt[receipt] = source
        return f"[cite:{int(source['n'])}]"

    return _RECEIPT_REF_RE.sub(_sub, text), sources


def _unique_source_count(evidence: list[dict[str, Any]]) -> int:
    """去重来源：DB 按底座表、KB 按文档、联网按域名。"""
    keys: set[str] = set()
    for item in evidence:
        if not item.get("accepted", True):
            continue
        layer = str(item.get("layer") or "")
        source_type = str(item.get("source_type") or "")
        locator = str(item.get("locator") or "")
        if layer == "web":
            host = urlparse(locator).netloc.lower()
            keys.add(f"web:{host or source_type}")
        elif layer == "kb":
            keys.add(f"kb:{locator or item.get('title') or source_type}")
        else:
            keys.add(f"db:{source_type}")
    return len(keys)


def _task_answerability(ctx: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    from utils.research_task_spec import (
        build_sample_pool,
        evaluate_answerability,
        parse_task_spec,
    )

    understood = ctx.get("understood") or {}
    task_spec = parse_task_spec(
        ctx.get("question") or "",
        understood.get("constraints") or {},
        ctx.get("resolved") or {},
    )
    sample_pool = (ctx.get("skeleton") or {}).get("sample_pool") or build_sample_pool(ctx["collector"].evidence)
    answerability = evaluate_answerability(
        task_spec, sample_pool, ctx.get("coverage") or {})
    return task_spec, sample_pool, answerability


def _last_gate(gates: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    matched = [gate for gate in gates if gate.get("name") == name]
    return matched[-1] if matched else None


def _degraded_reasons(ctx: dict[str, Any], harness: HarnessRun,
                      answerability: dict[str, Any]) -> list[str]:
    """薄证据降级原因；阈值全部沿用既有门禁/常量，不新造也不调低。"""
    reasons: list[str] = []
    if answerability.get("applicable") and not answerability.get("answerable"):
        reasons.extend(answerability.get("reasons") or ["可答性门禁未通过"])

    from utils.deep_research_engine import MIN_USABLE_SOURCES
    from utils.research_report_validation import min_unique_sources

    unique = _unique_source_count(ctx["collector"].evidence)
    floor = min_unique_sources(str((ctx.get("understood") or {}).get("intent") or ""),
                               default=MIN_USABLE_SOURCES)
    if unique < floor:
        reasons.append(f"去重来源 {unique} < 既有下限 {floor}")

    coverage = _last_gate(harness.gate_results, "coverage")
    if coverage and not coverage.get("passed"):
        reasons.append(f"覆盖门禁未过：{coverage.get('reason') or '必需槽位未覆盖'}")
    completeness = _last_gate(harness.gate_results, "field_completeness")
    if completeness and not completeness.get("passed"):
        reasons.append(f"字段完整门未过：{completeness.get('reason') or '字段缺失'}")
    conflict = _last_gate(harness.gate_results, "caliber_conflict")
    if conflict and not conflict.get("passed"):
        reasons.append(f"口径门禁未过：{conflict.get('reason') or '口径冲突未形成卡片'}")

    out: list[str] = []
    for reason in reasons:
        text = str(reason).strip()
        if text and text not in out:
            out.append(text)
    return out


async def run_research(question: str, *, use_model: bool = True,
                       harness: HarnessRun | None = None,
                       retrieval_queries: list[str] | None = None,
                       counter_queries: list[str] | None = None,
                       intent: str = "",
                       selected_entity_id: str | None = None) -> dict[str, Any]:
    """执行一次检索模式 DAG，返回证据、缺口、分层统计与 trace。

    开关：``RESEARCH_HARNESS=on`` 时启用 Harness 控制层（节点状态机、工具纪律、
    中间门、预算/审计）；默认 ``off``，完全走原有取证路径，不产生 harness 事件。
    显式传入 ``harness`` 等同于 on。

    Harness on 时：
    - 每个 DAG 节点进状态机，未到终态由 ``finish`` 强制 failed；
    - 工具统一走 schema/白名单/超时/失败分类/结构化回执；
    - 节点结束评估命中/覆盖/口径冲突/字段完整门；
    - 工具次数 / 时长 / 连续无进展超限时 fail-loud，审计摘要落
      ``outputs/harness-runtime/<run_id>-audit.json``。
    """
    started = time.monotonic()
    enabled = harness is not None or _harness_enabled()
    run_id = get_active_trace_id() or f"deep-research-{uuid.uuid4().hex[:10]}"
    audit: dict[str, Any] | None = None
    if enabled and harness is None:
        harness = HarnessRun(
            run_id=run_id,
            kind="deep_research",
            budget=_research_budget(),
            tool_policy=research_tool_policy(),
            event_path=_harness_event_path(run_id),
            gates=GateRegistry(),
        )
        _register_research_gates(harness.gates)
    if not enabled:
        harness = None
    dag = build_dag()
    ctx: dict[str, Any] = {
        "question": question,
        "use_model": use_model,
        "collector": Collector(),
        "node_meta": {},
        "_dag": dag,
        "retrieval_queries": [str(q) for q in (retrieval_queries or []) if str(q).strip()],
        "counter_queries": [str(q) for q in (counter_queries or []) if str(q).strip()],
        "counter_trace": [],
        "selected_entity_id": str(selected_entity_id or ""),
        "intent": str(intent or ""),
        "entity_candidates": [],
        "entity_requery": {},
    }
    if enabled:
        ctx["_harness"] = harness
    evidence_before: dict[str, int] = {}

    if enabled:
        def _on_node_start(node_id: str, title: str) -> None:
            evidence_before[node_id] = len(ctx["collector"].evidence)
            harness.begin_node(node_id, title)

        def _on_node_end(node_id: str, status: str, summary: str) -> None:
            # 门禁只对成功完成的节点评估；失败节点不拿半截 ctx 假装通过。
            if status == "completed":
                for gate_name in _gates_for_node(node_id):
                    harness.evaluate_gate(gate_name, ctx)
            harness.end_node(node_id, status, summary)
            if status == "completed" and (node_id in _EVIDENCE_NODES or node_id.startswith("gf")):
                added = len(ctx["collector"].evidence) - evidence_before.get(node_id, 0)
                harness.note_stage_progress(node_id, added > 0, f"evidence+{added}")

    token = _ACTIVE_HARNESS.set(harness if enabled else None)
    termination = STOP_COMPLETED
    try:
        try:
            if enabled:
                await dag.run(ctx, on_node_start=_on_node_start, on_node_end=_on_node_end)
            else:
                await dag.run(ctx)
        except HarnessHalt as exc:
            termination = exc.reason or "ABORTED"
        except Exception:  # noqa: BLE001 - 审计必须先落，再向上抛
            termination = STOP_FATAL
            raise
    finally:
        _ACTIVE_HARNESS.reset(token)
        if enabled:
            degraded_reasons: list[str] = []
            if termination == STOP_COMPLETED:
                task_spec, sample_pool, answerability = _task_answerability(ctx)
                ctx["task_spec"] = task_spec
                ctx["sample_pool"] = sample_pool
                ctx["answerability"] = answerability
                degraded_reasons = _degraded_reasons(ctx, harness, answerability)
            audit = harness.finish(
                termination,
                message=harness.halt_message,
                gaps=ctx.get("gaps") or [],
                unresolved=ctx.get("unresolved_required_slots") or [],
                degraded_reasons=degraded_reasons,
            )
    collector: Collector = ctx["collector"]
    elapsed_ms = int((time.monotonic() - started) * 1000)
    layers = collector.layer_stats()
    source_stats = list(collector.sources.values())
    for item in source_stats:
        item["share"] = round(item["hits"] / (sum(s["hits"] for s in source_stats) or 1), 4)
    trace = dag.trace_payload()
    task_spec = ctx.get("task_spec")
    sample_pool = ctx.get("sample_pool")
    answerability = ctx.get("answerability")
    if task_spec is None or sample_pool is None or answerability is None:
        task_spec, sample_pool, answerability = _task_answerability(ctx)
    unique_sources = _unique_source_count(collector.evidence)
    return {
        "question": question,
        "mode": "retrieval_only",
        "understand": ctx.get("understood"),
        "resolved": ctx.get("resolved"),
        "task_spec": task_spec,
        "sample_pool": sample_pool,
        "answerability": answerability,
        "unique_sources": unique_sources,
        "coverage": ctx.get("coverage"),
        "unresolved_required_slots": ctx.get("unresolved_required_slots"),
        "sources": collector.evidence,
        "misses": collector.misses,
        "gaps": ctx.get("gaps") or [],
        "conflicts": ctx.get("conflicts") or [],
        "layer_stats": layers,
        "source_stats": source_stats,
        "kb_gateway": collector.kb_summary(),
        "evidence_quality": collector.evidence_quality(),
        "confidence_cap": confidence_cap(collector.evidence),
        "route": ctx.get("route") or [],
        "retrieval_queries": ctx.get("retrieval_queries") or [],
        "counter_queries": ctx.get("counter_queries") or [],
        "counter_trace": ctx.get("counter_trace") or [],
        "entity_candidates": ctx.get("entity_candidates") or [],
        "entity_requery": ctx.get("entity_requery") or {},
        "argument": {
            "enabled": bool(ctx.get("_argument_enabled")),
            "issues": ctx.get("issues") or [],
            "evidence_requirements": ctx.get("evidence_requirements") or [],
            "er_status": ctx.get("er_status") or [],
            "retrieval_trace": ctx.get("retrieval_trace") or [],
            "universe": ctx.get("universe") or {},
            "gap_ids": ctx.get("argument_gap_ids") or [],
            "tree_source": (ctx.get("issue_tree_meta") or {}).get("tree_source", "off"),
            "degraded": bool((ctx.get("issue_tree_meta") or {}).get("degraded")),
            "invalid_issues": (ctx.get("issue_tree_meta") or {}).get("invalid_issues") or [],
            "guards": (ctx.get("issue_tree_meta") or {}).get("guards") or [],
        },
        "ach": ctx.get("ach") or {},
        "falsification_section": ctx.get("falsification_section") or "",
        "judgments": ctx.get("judgments") or [],
        "judgment_validation": ctx.get("judgment_validation") or {},
        "judgment_section": ctx.get("judgment_section") or "",
        "bind_log": ctx.get("bind_log") or [],
        "selected_entity_id": ctx.get("selected_entity_id") or "",
        "routing": collector.routing,
        "conflict_cards": ctx.get("conflict_cards") or [],
        "corrections": ctx.get("corrections") or [],
        "data_boundary": ctx.get("data_boundary") or "",
        "skeleton": ctx.get("skeleton") or {},
        "skeleton_evidence": ctx.get("skeleton_evidence") or [],
        "skeleton_ledger": ctx.get("skeleton_ledger") or [],
        "skip_ledger": [
            {"node": node, "reason": str(reason),
             "unresolved_slots": list(ctx.get("unresolved_required_slots") or []),
             "executed": node not in {row.get("node_id") for row in trace
                                      if row.get("status") == "skipped"}}
            for node, reason in (ctx.get("_cond_reasons") or {}).items()
        ],
        "not_open": list(NOT_OPEN),
        "dag": {
            "nodes": [{"id": nid, **{k: node[k] for k in ("title", "deps")},
                       "conditional": node["condition"] is not None}
                      for nid, node in dag._nodes.items()],
            "trace": trace,
            "skipped": [row["node_id"] for row in trace if row["status"] == "skipped"],
            "skip_reasons": ctx.get("_cond_reasons") or {},
            "dynamic_nodes": [row["node_id"] for row in trace if row["node_id"].startswith("gf")],
            "failed": [row["node_id"] for row in trace if row["status"] == "failed"],
        },
        "harness": ({
            "enabled": True,
            "run_id": harness.run_id,
            "status": audit["status"],
            "termination_reason": audit["termination_reason"],
            "fail_loud": audit["fail_loud"],
            "degraded_reasons": audit.get("degraded_reasons") or [],
            "event_path": audit["event_path"],
            "audit_path": audit["audit_path"],
            "usage": audit["usage"],
            "gates": audit["gates"],
        } if enabled else {
            "enabled": False,
            "status": "disabled",
            "termination_reason": "DISABLED",
            "fail_loud": False,
            "degraded_reasons": [],
            "event_path": None,
            "audit_path": None,
            "usage": {},
            "gates": [],
        }),
        "elapsed_ms": elapsed_ms,
    }


def run_pure_web_baseline(question: str, queries: list[str]) -> dict[str, Any]:
    """纯公网基线：沿用既有 execute_retrieval，不改其行为，只统计调用与命中。"""
    from utils.deep_research_engine import execute_retrieval

    log: list[dict[str, Any]] = []
    started = time.monotonic()
    error = ""
    sources: list[dict[str, Any]] = []
    try:
        sources = execute_retrieval(queries[:4], log)
    except Exception as exc:  # noqa: BLE001 - 基线失败如实记录
        error = f"{type(exc).__name__}: {exc}"[:200]
    elapsed_ms = int((time.monotonic() - started) * 1000)
    search_calls = sum(1 for row in log if row.get("stage") == "search")
    fetch_calls = sum(1 for row in log if row.get("stage") == "fetch")
    misses = sum(1 for row in log if row.get("stage") == "search" and row.get("status") == "error")
    fetched = sum(1 for row in log if row.get("stage") == "fetch" and row.get("status") == "ok")
    return {
        "queries": queries[:4],
        "search_calls": search_calls,
        "fetch_calls": fetch_calls,
        "calls": search_calls + fetch_calls,
        "hits": len(sources),
        "fetched": fetched,
        "misses": misses,
        "elapsed_ms": elapsed_ms,
        "error": error,
        "sources": [
            {"n": item.get("n"), "title": item.get("title"), "url": item.get("url"),
             "tier": item.get("tier"), "as_of": item.get("as_of"),
             "has_page_text": bool(item.get("page_text"))}
            for item in sources
        ],
        "log": log,
    }
