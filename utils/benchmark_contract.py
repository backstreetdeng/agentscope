"""竞品对标证据等级契约（冻结版 v1）。

规格文档：docs/benchmark-validation-contract.md
本模块是证据等级的唯一事实源：

- 矩阵单元格只保存 ``receipt_id``（回执引用），不保存 ``source_tier``；
- ``tier(cell) = max(该格所有回执在证据台账里的等级)``，纯函数、幂等、顺序无关；
- 模型写稿、DAG 回填、渲染器都不得手写等级，只能追加/替换回执引用；
- 证据失效时从台账删除回执并写审计记录，等级随之重算，不存在「降级动作」。

等级仲裁：P0（工信部/库内结构化申报） > P1（厂商官方配置页） > P2（联网/知识库）。
同等级多条回执时取 ``published_at``/``retrieved_at`` 最新者为主，其余保留为佐证。
"""
from __future__ import annotations

from typing import Any, Iterable

CONTRACT_VERSION = "2026-12-09.1"
TIER_ORDER = {"P0": 3, "P1": 2, "P2": 1, "P3": 0}
VALID_TIERS = tuple(TIER_ORDER)
MISSING_TIER = "missing"
CONTRACT_VERSION = "mkt001-v1"
DEFAULT_TIER = "P2"

_OFFICIAL_CONFIG_TOKENS = ("官方配置页", "官网配置", "oem_config", "configuration")
_INVALID_RELEVANCE = ("无效证据", "待验证线索")

# 来源类型 → 证据等级。第三方聚合销量是库内结构化数据，但不是工信部申报，
# 只能到 P1；社媒评论/垂媒口碑是观点样本，只能到 P2。
# ``structured`` 不再无条件 P0：只有 MIIT/申报类结构化来源才是 P0。
SOURCE_KIND_TIERS: dict[str, str] = {
    "third_party_aggregator": "P1",
    "social_comment": "P2",
    "reputation_review": "P2",
    "web": "P2",
}
_DECLARATION_SOURCE_KINDS = {"miit", "official_declaration", "declaration"}
_MIIT_TOKENS = ("pz_name", "工信部", "申报", "miit")

# 板块级英文维度 -> 校验规则可识别的中文维度。
# 写入器与校验器共用这一张表，避免各处再自建别名。
DIMENSION_ALIASES: dict[str, str] = {
    "price": "指导价",
    "size": "尺寸",
    "powertrain": "CLTC纯电续航",
    "adas": "智驾硬件",
    "cockpit": "中控屏幕尺寸",
    "chassis": "悬架形式",
    "sales": "月销量",
    "policy": "政策",
    "百公里电耗": "百公里耗电量",
}


def canonical_dimension(name: Any) -> str:
    """把板块键/中文维度统一成规则层可识别的维度名。"""

    text = str(name or "").strip()
    return DIMENSION_ALIASES.get(text.lower(), text)


def receipt_date(item: dict[str, Any] | None) -> str:
    """回执日期：优先发布日期，其次抓取日期/口径日期。"""

    if not isinstance(item, dict):
        return ""
    for key in ("published_at", "retrieved_at", "as_of", "date", "data_cutoff_month"):
        value = str(item.get(key) or "").strip()
        if value:
            return value
    return ""


def receipt_source_type(item: dict[str, Any] | None) -> str:
    """来源类型只允许 structured / online / missing。

    第三方聚合销量等库内结构化源也归为 structured；是否 P0 由等级判定，
    不能因为 source_type=structured 就自动升 P0。
    """

    if not isinstance(item, dict):
        return "missing"
    kind = str(item.get("source_kind") or item.get("source_type") or "").lower()
    if kind in _DECLARATION_SOURCE_KINDS | {"structured", "third_party_aggregator"}:
        return "structured"
    if evidence_tier(item) == "P0":
        return "structured"
    return "online"


def receipt_is_usable(item: dict[str, Any] | None) -> bool:
    """无效回执剔除规则的唯一实现。

    仅在证据明确否定时剔除；缺少字段视为未标注，不据此丢弃。
    """

    if not isinstance(item, dict):
        return False
    verdict = str(item.get("verdict") or "").lower()
    if verdict and verdict not in ("supported", "ok", "pass", "passed"):
        return False
    if item.get("provenance_verified") is False:
        return False
    if str(item.get("relevance") or "") in _INVALID_RELEVANCE:
        return False
    return True


def cell_tier_or_missing(
    cell: dict[str, Any], ledger: dict[str, dict[str, Any]],
) -> str:
    """有可用回执时取最高等级；没有时返回显式 ``missing``，不再默认 P2。"""

    tiers = [tier for _, tier in cell_receipt_tiers(cell, ledger)]
    if not tiers:
        return MISSING_TIER
    return max(tiers, key=lambda tier: TIER_ORDER.get(tier, 0))


def receipt_ids(value: Any) -> list[str]:
    """把 receipt_id 字段（字符串/列表/逗号分隔）归一为编号列表。"""

    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value or "").strip()
    if not text:
        return []
    parts = [part.strip() for part in text.replace("，", ",").replace("、", ",").replace(";", ",").split(",")]
    return [part for part in parts if part]


_SOURCE_TYPE_TO_KIND: dict[str, str] = {
    "online": "web",
    "web": "web",
    "structured": "structured",
    "third_party_aggregator": "third_party_aggregator",
    "social_comment": "social_comment",
    "reputation_review": "reputation_review",
}


def tier_from_source_type(source_type: Any) -> str:
    """按来源类型派生证据等级；降级格创建/回填时不得再由调用方手写等级。"""

    kind = str(source_type or "online").strip().lower()
    return evidence_tier({"source_kind": _SOURCE_TYPE_TO_KIND.get(kind, kind)})


def evidence_tier(item: dict[str, Any] | None) -> str:
    """证据台账单条记录的等级；显式等级优先，否则按来源类型判定。

    第三方聚合销量（xl16888）→ P1；社媒评论/垂媒口碑 → P2；
    ``structured`` 只有 MIIT/申报类来源才是 P0，其余库内结构化数据为 P1。
    """
    if not isinstance(item, dict):
        return DEFAULT_TIER
    explicit = str(item.get("tier") or item.get("source_tier") or "").upper()
    if explicit in TIER_ORDER:
        return explicit
    kind = str(item.get("source_kind") or "").lower()
    mapped = SOURCE_KIND_TIERS.get(kind)
    if mapped:
        return mapped
    blob = " ".join(
        str(item.get(key) or "")
        for key in ("source", "source_name", "source_kind", "source_type", "summary", "quote", "url")
    )
    lowered = blob.lower()
    if kind in _DECLARATION_SOURCE_KINDS or any(token in lowered for token in _MIIT_TOKENS):
        return "P0"
    if any(token in blob for token in _OFFICIAL_CONFIG_TOKENS):
        return "P1"
    if kind in {"structured", "database", "in_library"}:
        # 非 MIIT 的库内结构化数据（如上险销量）按市场数据记 P1。
        return "P1"
    return DEFAULT_TIER


def ledger_index(evidence: Iterable[dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    """证据台账：``{回执编号: 证据记录}``。"""

    index: dict[str, dict[str, Any]] = {}
    for item in evidence or []:
        if isinstance(item, dict) and item.get("id"):
            index[str(item["id"])] = item
    return index


def cell_receipt_tiers(
    cell: dict[str, Any], ledger: dict[str, dict[str, Any]],
) -> list[tuple[str, str]]:
    """返回 ``[(回执编号, 等级)]``；不在台账里的回执不参与定级。"""

    rows: list[tuple[str, str]] = []
    for rid in receipt_ids(cell.get("receipt_id")):
        item = ledger.get(rid)
        if item is not None:
            rows.append((rid, evidence_tier(item)))
    return rows


def cell_tier(cell: dict[str, Any], ledger: dict[str, dict[str, Any]]) -> str:
    """格等级 = 该格所有台账回执等级的最大值；无可用回执时默认 P2。"""

    tiers = [tier for _, tier in cell_receipt_tiers(cell, ledger)]
    if not tiers:
        return DEFAULT_TIER
    return max(tiers, key=lambda tier: TIER_ORDER.get(tier, 0))


def _recency(item: dict[str, Any]) -> str:
    for key in ("published_at", "retrieved_at", "as_of", "date"):
        value = str(item.get(key) or "").strip()
        if value:
            return value
    return ""


def primary_receipt(cell: dict[str, Any], ledger: dict[str, dict[str, Any]]) -> str:
    """同等级多条回执时，取发布日期最新者为主；日期相同按编号稳定排序。"""

    rows = cell_receipt_tiers(cell, ledger)
    if not rows:
        return ""
    best_tier = max((tier for _, tier in rows), key=lambda tier: TIER_ORDER.get(tier, 0))
    top = [(rid, ledger[rid]) for rid, tier in rows if tier == best_tier]
    top.sort(key=lambda pair: (_recency(pair[1]), pair[0]), reverse=True)
    return top[0][0]


def tier_rank(tier: str | None) -> int:
    return TIER_ORDER.get(str(tier or "").upper(), 0)


def materialize_tiers(
    matrix: dict[str, Any], evidence: Iterable[dict[str, Any]] | None = None,
) -> int:
    """唯一允许写入格等级的出口：把派生结果写回 ``source_tier`` 供展示。

    这不是第二个事实源——值完全由台账计算；清空 ``source_tier`` 后重算结果不变。
    """

    ledger = ledger_index(evidence if evidence is not None else matrix.get("evidence"))
    changed = 0
    for cell in matrix.get("cells") or []:
        if not isinstance(cell, dict):
            continue
        tier = cell_tier_or_missing(cell, ledger)
        if str(cell.get("source_tier") or "").upper() != tier:
            cell["source_tier"] = tier
            changed += 1
    return changed


def manual_tier_assignments(matrix: dict[str, Any]) -> list[str]:
    """审计：找出与台账派生值不一致的手写等级（用于证明没有第二事实源）。"""

    ledger = ledger_index(matrix.get("evidence"))
    issues: list[str] = []
    for index, cell in enumerate(matrix.get("cells") or [], start=1):
        if not isinstance(cell, dict):
            continue
        declared = str(cell.get("source_tier") or "").upper()
        if declared not in TIER_ORDER:
            continue
        derived = cell_tier(cell, ledger)
        if declared != derived:
            issues.append(
                f"cell#{index} {cell.get('model')}/{cell.get('dimension')}: "
                f"声明 {declared}，台账派生 {derived}"
            )
    return issues
