"""维度去重契约（S1 T1.2）：同一指标多名合并成唯一 id，并收敛同维同车多格。

职责边界（避免出现第三套别名表）：

- 本模块只管「同一指标的多名合并」：把矩阵里叫法不同的同一指标收敛到一个唯一 id。
- 不改写矩阵快照里的维度名（矩阵是冻结输入，改名字等于改产物口径）。
- 不替代 ``utils/benchmark_contract.py`` 的 ``DIMENSION_ALIASES``：那张表供校验器识别板块键/规则维度。

两条硬规则：

1. 合并组必须写 ``basis``（为什么是同一个指标）。写不出理由的维度不合并，保留双 id。
2. 同维同车多格按确定性优先级收敛；数值冲突不静默丢弃，进 ``conflicts`` 供复核。

用法::

    from utils.benchmark_dimension_map import canonical_dimension, merge_cells, build_payload, validate

    cells_by_dim = {}
    merged, report = merge_cells(matrix["cells"])
    for (dim, model), cell in merged.items():
        cells_by_dim.setdefault(dim, {})[model] = cell
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from utils.benchmark_contract import tier_rank

CONTRACT_VERSION = "2026-12-12.1"

# 维度合并组：canonical 是唯一 id，members 含 canonical 本身。
# basis 必须说明「凭什么算同一个指标」，不能只写「同义」。
DEDUP_GROUPS: tuple[dict[str, Any], ...] = (
    {
        "canonical": "CLTC纯电续航",
        "members": ("CLTC纯电续航", "CLTC续航"),
        "basis": "同为 CLTC 工况纯电续航（km）；「CLTC续航」3 格为 na、日产N7 615km 与「CLTC纯电续航」同值，是旧写法留下的重复维。",
    },
    {
        "canonical": "百公里电耗",
        "members": ("百公里电耗", "电耗"),
        "basis": "同为 CLTC 工况百公里电耗（kWh/100km）；「电耗」在样例里全部为 na，是旧写法遗留的空维。",
    },
    {
        "canonical": "悬架形式",
        "members": ("悬架形式", "后悬架"),
        "basis": "样例中「悬架形式」逐车取值与「后悬架」完全相同（五连杆/五连杆/五连杆/多连杆），"
                 "是同一份后悬架数据的两种叫法；前悬架另立一维，不并入。",
    },
    {
        "canonical": "车机系统",
        "members": ("车机系统", "智能座舱"),
        "basis": "同为座舱软件维度；「智能座舱」在样例里全部为 na，与「车机系统」重复占位。"
                 "座舱硬件芯片另立一维（座舱芯片），不并入。",
    },
)

# 唯一 id 上限：36 个维度名至少合并 4 组 → 最多 32 个唯一 id。
# 2026-12-13 波3 起由 28 扩到 32：新增 4 个真实价格维度（懂车帝自报 / 汽车之家自报 /
# 编辑行情 / 落地价估算），三者必须分列不得合并；合并组数下限 4 与其他断言不变。
MAX_CANONICAL = 32

_DUPLICATE_OF: dict[str, str] = {
    member: group["canonical"]
    for group in DEDUP_GROUPS
    for member in group["members"]
    if member != group["canonical"]
}
_BASIS_BY_CANONICAL: dict[str, str] = {group["canonical"]: group["basis"] for group in DEDUP_GROUPS}

_MISSING_TOKENS = {"", "na", "—", "-", "none", "null"}
_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")


def canonical_dimension(name: Any) -> str:
    """维度名 → 唯一 id；未进合并组的维度原样返回（保留双 id 也算已映射）。"""

    text = str(name or "").strip()
    return _DUPLICATE_OF.get(text, text)


def duplicate_of(name: Any) -> str:
    """该维度是哪个唯一 id 的重复名；不是重复名时返回空串。"""

    return _DUPLICATE_OF.get(str(name or "").strip(), "")


def _text(value: Any) -> str:
    return str(value or "").replace("●", "").replace("\u3000", " ").strip()


def _number(value: Any) -> float | None:
    text = _text(value).replace("\n", " ")
    if text.lower() in _MISSING_TOKENS:
        return None
    match = _NUMBER_RE.search(text)
    return float(match.group()) if match else None


def _usable(cell: dict[str, Any]) -> bool:
    return _text(cell.get("value")).lower() not in _MISSING_TOKENS


def _preference(cell: dict[str, Any]) -> tuple:
    """同维同车多格的取舍顺序：confirmed > 有值 > 等级高 > 写法干净 > 稳定排序。"""

    value = _text(cell.get("value"))
    receipt = cell.get("receipt_id")
    receipt_text = ",".join(receipt) if isinstance(receipt, (list, tuple)) else str(receipt or "")
    return (
        str(cell.get("status") or "") != "confirmed",
        not _usable(cell),
        -tier_rank(str(cell.get("source_tier") or "")),
        "●" in str(cell.get("value") or "") or "\n" in str(cell.get("value") or ""),
        value,
        receipt_text,
        str(cell.get("as_of") or ""),
    )


def _conflict(dim: str, canonical: str, model: str, cells: list[dict[str, Any]]) -> str:
    """同维同车的可用值互相矛盾时给出复核条目；写法差异（●/换行/单位后缀）不算冲突。"""

    usable = [cell for cell in cells if _usable(cell)]
    numbers = {n for n in (_number(cell.get("value")) for cell in usable) if n is not None}
    if len(numbers) > 1:
        shown = "、".join(_text(cell.get("value")) for cell in usable)
        return f"{canonical}/{model}（原维度 {dim}）：同格数值不一致 {shown}"
    texts = {_text(cell.get("value")) for cell in usable if _number(cell.get("value")) is None}
    if len(texts) > 1:
        shown = "、".join(sorted(texts))
        return f"{canonical}/{model}（原维度 {dim}）：同格文本不一致 {shown}"
    return ""


def merge_cells(cells: Iterable[dict[str, Any]]) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, Any]]:
    """按唯一 id + 车型收敛单元格，返回 ``{(canonical, model): cell}`` 与去重报告。"""

    buckets: dict[tuple[str, str], list[dict[str, Any]]] = {}
    input_count = 0
    for cell in cells or []:
        if not isinstance(cell, dict):
            continue
        input_count += 1
        key = (canonical_dimension(cell.get("dimension")), str(cell.get("model") or ""))
        buckets.setdefault(key, []).append(cell)

    merged: dict[tuple[str, str], dict[str, Any]] = {}
    conflicts: list[str] = []
    dropped_by_dimension: dict[str, int] = {}
    for (canonical, model), group in buckets.items():
        picked = sorted(group, key=_preference)[0]
        merged[(canonical, model)] = picked
        if len(group) > 1:
            dropped_by_dimension[canonical] = dropped_by_dimension.get(canonical, 0) + len(group) - 1
            found = _conflict(str(picked.get("dimension") or ""), canonical, model, group)
            if found:
                conflicts.append(found)

    report = {
        "input_cells": input_count,
        "output_cells": len(merged),
        "dropped": input_count - len(merged),
        "dropped_by_dimension": dict(sorted(dropped_by_dimension.items())),
        "conflicts": conflicts,
    }
    return merged, report


def build_payload(matrix: dict[str, Any], source: str = "") -> dict[str, Any]:
    """生成 ``dimension-map.json`` 的内容：映射表 + 合并组 + 去重报告。"""

    dimensions = sorted({str(cell.get("dimension") or "").strip()
                        for cell in (matrix.get("cells") or [])
                        if isinstance(cell, dict) and str(cell.get("dimension") or "").strip()})
    mapping = {dim: canonical_dimension(dim) for dim in dimensions}
    grouped: dict[str, list[str]] = {}
    for dim, canonical in mapping.items():
        grouped.setdefault(canonical, []).append(dim)
    _, cell_report = merge_cells(matrix.get("cells") or [])
    groups = [
        {
            "canonical": canonical,
            "dimensions": sorted(grouped[canonical]),
            "basis": _BASIS_BY_CANONICAL.get(canonical, ""),
        }
        for canonical in sorted(grouped)
        if len(grouped[canonical]) > 1
    ]
    return {
        "contract_version": CONTRACT_VERSION,
        "source_matrix": source,
        "rule": "维度名 → 唯一 id；矩阵快照的维度名不改写，去重只发生在判定与展示层。",
        "map": mapping,
        "dimension_count": len(mapping),
        "canonical_count": len(set(mapping.values())),
        "max_canonical": MAX_CANONICAL,
        "groups": groups,
        "duplicate_of": {dim: canonical for dim, canonical in mapping.items() if canonical != dim},
        "identity_dimensions": sorted(dim for dim, canonical in mapping.items() if canonical == dim),
        "cells": cell_report,
    }


def validate(matrix: dict[str, Any], payload: dict[str, Any] | None = None) -> list[str]:
    """验收断言：任一不过即返回非空，由调用方决定是否中断。"""

    payload = payload or build_payload(matrix)
    issues: list[str] = []
    mapping = payload.get("map") or {}
    dimensions = {str(cell.get("dimension") or "").strip()
                  for cell in (matrix.get("cells") or []) if isinstance(cell, dict)}
    unmapped = sorted(dim for dim in dimensions if dim and dim not in mapping)
    if unmapped:
        issues.append(f"矩阵维度未进映射表：{unmapped}")
    canonicals = set(mapping.values())
    if len(canonicals) > MAX_CANONICAL:
        issues.append(f"唯一 id {len(canonicals)} 个，超过上限 {MAX_CANONICAL}（去重没生效或新增重复维度）")
    if len(payload.get("groups") or []) < len(DEDUP_GROUPS):
        issues.append(f"合并组只有 {len(payload.get('groups') or [])} 组，少于契约声明的 {len(DEDUP_GROUPS)} 组")
    empty = sorted(dim for dim, canonical in mapping.items() if not canonical)
    if empty:
        issues.append(f"维度映射到空 id：{empty}")
    conflicts = (payload.get("cells") or {}).get("conflicts") or []
    if conflicts:
        issues.append("同格数值冲突未复核：" + "；".join(conflicts[:5]))
    return issues
