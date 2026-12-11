# -*- coding: utf-8 -*-
"""判定矩阵的唯一写入入口。

所有板块、所有路径写 ``benchmark-matrix.json`` 的单元格字段都必须经过本模块：

- ``canonicalize_matrix`` 负责把各板块写法归一成固定契约；
- ``write_matrix`` 是唯一落盘函数（内部使用原子写）；
- 回执取舍/剔除规则只在本模块与 ``utils.benchmark_contract`` 定义，其它模块只读。

契约字段（每个单元格都必须存在）::

    model, dimension, value, status,
    receipt_id, as_of, source_tier, unit, source_type, missing_reason

``source_tier`` 由回执台账派生；没有可用回执时写 ``missing``，并在
``missing_reason`` 里写清原因，绝不留空或伪造来源。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Iterable

from utils.benchmark_contract import (
    CONTRACT_VERSION,
    MISSING_TIER,
    canonical_dimension,
    cell_tier_or_missing,
    evidence_tier,
    ledger_index,
    receipt_date,
    receipt_ids,
    receipt_is_usable,
    receipt_source_type,
    tier_rank,
)
from utils.benchmark_matrix_guard import atomic_write_text
from utils.benchmark_manual_backfill import apply_manual_backfill
from utils.benchmark_validation import (
    _dimension_rule,
    _load_receipts,
    _model_match,
    _numbers_in_text,
    _sales_supported,
    _value_supported,
)

CONTRACT_KEYS = (
    "receipt_id", "as_of", "source_tier", "unit", "source_type", "missing_reason",
)

# 板块键可能对应多个参数槽位；源检索与值支撑检查按顺序逐个尝试。
_BOARD_RULE_DIMENSIONS: dict[str, tuple[str, ...]] = {
    "price": ("指导价", "先享价", "限时价", "经销商价"),
    "size": ("尺寸", "轴距"),
    "powertrain": ("CLTC纯电续航", "电池能量", "百公里耗电量", "驱动形式", "整备质量", "电动机最大功率"),
    "adas": ("智驾硬件",),
    "cockpit": ("中控屏幕尺寸",),
    "chassis": ("悬架形式",),
    "sales": ("月销量",),
    "policy": ("政策",),
}

_UNIT_BY_DIMENSION: dict[str, str] = {
    "price": "万元",
    "size": "mm",
    "powertrain": "km",
    "sales": "辆",
    "adas": "TOPS",
}
_DEFAULT_UNITS = (("指导价", "万元"), ("续航", "km"), ("尺寸", "mm"), ("销量", "辆"))

_CONFIRMED_STATUSES = {"confirmed", "majority", "disputed", "conflict", "ok"}
_LEGACY_STATUS = {
    "ok": "confirmed",
    "verified": "confirmed",
    "complete": "confirmed",
}


def _rule_dimensions(dimension: Any) -> tuple[str, ...]:
    text = str(dimension or "").strip()
    board = _BOARD_RULE_DIMENSIONS.get(text.lower())
    if board:
        return board
    canonical = canonical_dimension(text)
    return tuple(dict.fromkeys((canonical, text))) if text else (canonical,)


def _source_tokens(cell: dict[str, Any]) -> list[str]:
    tokens = receipt_ids(cell.get("receipt_id"))
    for part in re.split(r"[;；,，、\s]+", str(cell.get("source") or "")):
        part = part.strip()
        if part and re.match(r"^[A-Z][A-Z0-9_-]{2,}$", part):
            tokens.append(part)
    return list(dict.fromkeys(tokens))


def _item_text(item: dict[str, Any]) -> str:
    return " ".join(
        str(item.get(key) or "")
        for key in ("summary", "quote", "value", "text")
    )


def _item_same_slot(cell: dict[str, Any], item: dict[str, Any]) -> bool:
    text = _item_text(item)
    if not text.strip():
        return False
    return any(
        keyword in text
        for dimension in _rule_dimensions(cell.get("dimension"))
        for keyword in _dimension_rule(dimension)["keywords"]
    )


def _item_supports(cell: dict[str, Any], item: dict[str, Any]) -> bool:
    text = _item_text(item)
    if not text.strip():
        return False
    for dimension in _rule_dimensions(cell.get("dimension")):
        rule = _dimension_rule(dimension)
        if not any(keyword in text for keyword in rule["keywords"]):
            continue
        if _value_supported(
            cell.get("value"), text,
            dimension=dimension, unit=str(cell.get("unit") or ""),
        ):
            return True
    return False


def _receipt_conflicts(
    receipts: list[tuple[str, dict[str, Any]]],
) -> list[str]:
    """同一事实多来源冲突：只报告，不删除；主回执仍按等级+时效取。"""

    if len(receipts) < 2:
        return []
    values: list[tuple[str, float]] = []
    for rid, item in receipts:
        numbers = _numbers_in_text(
            " ".join(str(item.get(key) or "") for key in ("summary", "quote"))
        )
        if len(numbers) == 1:
            values.append((rid, numbers[0]))
    distinct = {round(number, 4) for _, number in values}
    if len(values) >= 2 and len(distinct) > 1:
        return [f"{rid}={number:g}" for rid, number in values]
    return []


def _is_sales_dimension(dimension: Any) -> bool:
    text = str(dimension or "").lower()
    return text == "sales" or "销量" in str(dimension or "")


def _find_sales_receipts(
    cell: dict[str, Any], receipts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for row in receipts:
        payload = row.get("payload")
        if not isinstance(payload, dict):
            continue
        storage = str(payload.get("storage_table") or "").lower()
        if "sales" not in storage and "销量" not in str(row.get("raw") or ""):
            continue
        if str(payload.get("status") or "") != "ok" or payload.get("matched") is not True:
            continue
        if not _model_match(cell.get("model"), payload.get("model") or payload.get("matched_model")):
            continue
        supported, _ = _sales_supported(cell, [row])
        if supported:
            rows.append(row)
    return rows


def _sales_evidence(row: dict[str, Any]) -> dict[str, Any] | None:
    payload = row.get("payload")
    if not isinstance(payload, dict):
        return None
    receipt = payload.get("receipt") or {}
    # 数据回执编号优先于能力回执编号；同一能力调用下的多车型回执才可区分。
    rid = str(payload.get("receipt_id") or receipt.get("receipt_id") or row.get("id") or "")
    if not rid:
        return None
    as_of = str(receipt.get("as_of") or payload.get("data_cutoff_month") or "")
    model = str(payload.get("model") or payload.get("matched_model") or "")
    storage = str(payload.get("storage_table") or "")
    source_kind = str(payload.get("source_kind") or "")
    if not source_kind:
        source_kind = "third_party_aggregator" if "xl16888" in storage.lower() else "structured"
    items = [item for item in (payload.get("items") or []) if isinstance(item, dict)]
    latest = max(items, key=lambda item: str(item.get("month") or ""), default={})
    if latest.get("month"):
        summary = (
            f"{model} {latest.get('month')} 月销量 "
            f"{latest.get('sales_volume')} 辆"
        )
    else:
        avg = payload.get("recent_3m_avg")
        summary = f"{model} 近3月均销量 {avg} 辆" if avg is not None else f"{model} 月销量回执"
    return {
        "id": rid,
        "source": storage,
        "source_name": (
            "xl16888 第三方聚合月销量"
            if "xl16888" in storage.lower()
            else "库内月销量"
        ),
        "source_kind": source_kind,
        "summary": summary,
        "published_at": as_of,
        "as_of": as_of,
        "verdict": "supported",
        "provenance_verified": True,
        "relevance": "有效证据",
        "entities": [name for name in (model, payload.get("matched_model")) if name],
    }


def _ensure_evidence(matrix: dict[str, Any], item: dict[str, Any]) -> None:
    evidence = matrix.setdefault("evidence", [])
    if not isinstance(evidence, list):
        evidence = matrix["evidence"] = []
    for existing in evidence:
        if isinstance(existing, dict) and str(existing.get("id")) == str(item.get("id")):
            entities = existing.setdefault("entities", [])
            for name in item.get("entities") or []:
                if name not in entities:
                    entities.append(name)
            return
    evidence.append(item)


def _infer_unit(cell: dict[str, Any]) -> str:
    existing = str(cell.get("unit") or "").strip()
    if existing:
        return existing
    dimension = str(cell.get("dimension") or "")
    unit = _UNIT_BY_DIMENSION.get(dimension.lower(), "")
    if unit:
        return unit
    for token, candidate in _DEFAULT_UNITS:
        if token in dimension:
            return candidate
    return ""


def _p2_has_proof(cell: dict[str, Any]) -> bool:
    attempts = cell.get("source_attempts")
    return (
        isinstance(attempts, list)
        and bool(attempts)
        and bool(cell.get("downgraded"))
        and bool(str(cell.get("downgrade_reason") or "").strip())
        and str(cell.get("evidence_origin") or "") == "p2_fallback"
    )


def _mark_missing(cell: dict[str, Any], reason: str) -> None:
    value = str(cell.get("value") or "").strip()
    if value:
        note = str(cell.get("note") or "")
        cell["note"] = f"未验证原值：{value}" + (f"；{note}" if note else "")
        cell["value"] = ""
    cell["status"] = "missing"
    cell["receipt_id"] = cell.get("receipt_id") or ""
    cell["as_of"] = str(cell.get("as_of") or "")
    previous = str(cell.get("missing_reason") or "").strip()
    cell["missing_reason"] = reason if not previous or previous in reason else f"{reason}；{previous}"
    cell["source_tier"] = MISSING_TIER
    cell["source_type"] = "missing"


def _config_dimensions(matrix: dict[str, Any]) -> set[str]:
    return {
        str(item.get("name"))
        for item in matrix.get("dimensions") or []
        if isinstance(item, dict) and item.get("category") == "config" and item.get("name")
    }


def _canonicalize_cell(
    cell: dict[str, Any],
    matrix: dict[str, Any],
    ledger: dict[str, dict[str, Any]],
    receipt_rows: list[dict[str, Any]],
) -> None:
    status = str(cell.get("status") or "").strip().lower()
    cell["status"] = _LEGACY_STATUS.get(status, status or "insufficient")
    if cell.get("value") is None:
        cell["value"] = ""
    cell["unit"] = _infer_unit(cell)
    cell["missing_reason"] = str(cell.get("missing_reason") or "")

    if status == "na":
        cell["status"] = "na"
        cell["missing_reason"] = cell["missing_reason"] or "该维度不适用（na）"
        cell["receipt_id"] = cell.get("receipt_id") or ""
        cell["as_of"] = str(cell.get("as_of") or "")
        cell["source_tier"] = MISSING_TIER
        cell["source_type"] = "missing"
        return

    # 没有台账时无法判定回执真伪：保留已声明回执/等级，只补齐契约字段。
    if not ledger and receipt_ids(cell):
        ids = receipt_ids(cell)
        cell["receipt_id"] = ids[0] if len(ids) == 1 else ids
        cell["as_of"] = str(cell.get("as_of") or "") or str(cell.get("date") or "")
        tier = str(cell.get("source_tier") or "P2")
        cell["source_tier"] = tier
        cell["source_type"] = str(
            cell.get("source_type") or ("structured" if tier == "P0" else "online")
        )
        cell["missing_reason"] = ""
        return

    candidates: list[tuple[str, dict[str, Any]]] = []
    dropped: list[str] = []
    for rid in _source_tokens(cell):
        item = ledger.get(rid)
        if item is None:
            dropped.append(f"{rid}:不在证据台账")
            continue
        if not receipt_is_usable(item):
            dropped.append(f"{rid}:回执未通过验收")
            continue
        candidates.append((rid, item))

    supporting = [(rid, item) for rid, item in candidates if _item_supports(cell, item)]
    same_slot = [
        (rid, item) for rid, item in candidates
        if rid not in {r for r, _ in supporting} and _item_same_slot(cell, item)
    ]
    if not supporting:
        replacements = _find_supporting(cell, ledger)
        if replacements:
            dropped.extend(
                f"{rid}:回执未支撑当前值"
                for rid, _ in candidates if rid not in {r for r, _ in replacements}
            )
            supporting = replacements

    usable = supporting + same_slot
    sales_ok = False
    if not usable and _is_sales_dimension(cell.get("dimension")):
        rows = _find_sales_receipts(cell, receipt_rows)
        for row in rows:
            item = _sales_evidence(row)
            if not item:
                continue
            _ensure_evidence(matrix, item)
            ledger[str(item["id"])] = item
            usable.append((str(item["id"]), item))
            sales_ok = True

    if not usable:
        reason = "无可用回执"
        for rid, item in candidates:
            detail = f"{rid}:回执未支撑当前值或槽位不符（{str(item.get('summary') or '')[:30]}）"
            if detail not in dropped:
                dropped.append(detail)
        if dropped:
            reason += "：" + "；".join(dropped[:3])
        if cell.get("source"):
            reason += f"（原来源：{cell.get('source')}）"
        _mark_missing(cell, reason)
        return

    # 去重并保留所有同槽位回执；主回执优先取「能支撑当前值」的高等级回执。
    unique: dict[str, dict[str, Any]] = {}
    for rid, item in usable:
        unique.setdefault(rid, item)
    receipts = sorted(
        unique.items(),
        key=lambda pair: (
            _item_supports(cell, pair[1]),
            tier_rank(evidence_tier(pair[1])),
            receipt_date(pair[1]),
            pair[0],
        ),
        reverse=True,
    )
    if not sales_ok and not any(_item_supports(cell, item) for _, item in receipts):
        # 同槽位但取值不一致：不静默取舍，标 conflict 并保留两组来源。
        if same_slot:
            ids = [rid for rid, _ in receipts]
            cell["receipt_id"] = ids[0] if len(ids) == 1 else ids
            cell["as_of"] = str(cell.get("as_of") or "") or receipt_date(receipts[0][1]) or str(cell.get("date") or "")
            cell["source_tier"] = cell_tier_or_missing(cell, ledger)
            cell["source_type"] = receipt_source_type(receipts[0][1])
            cell["status"] = "conflict"
            conflicts = _receipt_conflicts(receipts) or [
                f"{rid}（{str(item.get('summary') or '')[:40]}）" for rid, item in receipts[:3]
            ]
            cell["note"] = "回执冲突：" + "；".join(conflicts) + "；来源：" + "、".join(ids)
            cell["missing_reason"] = "多来源冲突未消解"
            return
        details = "；".join(
            f"{rid}（{str(item.get('summary') or '')[:40]}）"
            for rid, item in receipts[:3]
        )
        _mark_missing(cell, f"回执槽位/取值不匹配：{details}")
        return

    ids = [rid for rid, _ in receipts]
    cell["receipt_id"] = ids[0] if len(ids) == 1 else ids
    cell["as_of"] = str(cell.get("as_of") or "") or receipt_date(receipts[0][1]) or str(cell.get("date") or "")
    cell["source_tier"] = cell_tier_or_missing(cell, ledger)
    cell["source_type"] = receipt_source_type(receipts[0][1])

    value_text = str(cell.get("value") or "")
    if "未取到" in value_text:
        # 复合值只有部分字段有回执：保留已验证部分，显式标部分缺失，不得按完整值交付。
        match = re.search(r"([；。]\s*[^；。]*未取到[^；。]*)$", value_text)
        if match:
            missing_clause = match.group(1).lstrip("；。 ")
            verified = value_text[:match.start()].strip("；。 ")
        else:
            missing_clause = "部分字段未取到"
            verified = value_text
        cell["value"] = verified
        cell["status"] = "missing"
        cell["partial_missing"] = True
        cell["missing_reason"] = f"部分字段未取到：{missing_clause}"
        cell["source_tier"] = MISSING_TIER
        cell["source_type"] = "missing"
        return

    if cell["source_tier"] == "P2" and not _p2_has_proof(cell):
        # P2 单源（含 config 与市场指导价）必须有 P0/P1 穷尽证明。
        _mark_missing(
            cell,
            "P2 单源缺 P0/P1 降级证明（source_attempts/downgraded/downgrade_reason/p2_fallback）",
        )
        return

    if cell["status"] in _CONFIRMED_STATUSES:
        cell["status"] = "confirmed"
    elif cell["status"] in ("", "insufficient") and str(cell.get("value") or "").strip():
        # 原 insufficient 是因缺回执降级；回执已补齐则恢复可回溯状态。
        cell["status"] = "confirmed" if cell["source_tier"] == "P0" else "single_source"

    conflicts = _receipt_conflicts(receipts)
    if conflicts:
        cell["status"] = "conflict"
        note = str(cell.get("note") or "")
        marker = "回执冲突：" + "；".join(conflicts) + "；来源：" + "、".join(ids)
        cell["note"] = marker + (f"；{note}" if note else "")
    cell["missing_reason"] = ""


def _find_supporting(
    cell: dict[str, Any], ledger: dict[str, dict[str, Any]],
) -> list[tuple[str, dict[str, Any]]]:
    found: list[tuple[str, dict[str, Any]]] = []
    for rid, item in ledger.items():
        if not receipt_is_usable(item):
            continue
        if str(item.get("source_type") or "").lower() == "web":
            # 联网兜底回执只在单元格显式引用时使用，不主动补位成 P2 降级。
            continue
        if not any(_model_match(entity, cell.get("model")) for entity in (item.get("entities") or [])):
            continue
        if not _item_supports(cell, item):
            continue
        text = " ".join(str(item.get(key) or "") for key in ("summary", "quote"))
        if not any(
            keyword in text
            for dimension in _rule_dimensions(cell.get("dimension"))
            for keyword in _dimension_rule(dimension)["keywords"]
        ):
            continue
        found.append((rid, item))
    # 保留所有支撑回执作为佐证，但按等级/时效稳定排序。
    found.sort(
        key=lambda pair: (tier_rank(evidence_tier(pair[1])), receipt_date(pair[1]), pair[0]),
        reverse=True,
    )
    return found[:8]


def _normalize_gaps(matrix: dict[str, Any]) -> None:
    gaps = matrix.get("gaps")
    if not isinstance(gaps, list):
        return
    normalized: list[str] = []
    for gap in gaps:
        if isinstance(gap, str):
            if gap.strip():
                normalized.append(gap.strip())
            continue
        if isinstance(gap, dict):
            parts = [
                str(gap.get(key) or "").strip()
                for key in ("gap", "dimension", "impact", "next_step")
            ]
            parts = [part for part in parts if part]
            if parts:
                normalized.append("｜".join(parts))
    matrix["gaps"] = normalized


def canonicalize_matrix(
    matrix: dict[str, Any],
    *,
    dag_evidence: Iterable[dict[str, Any]] | None = None,
    receipts_dir: str | Path | None = None,
) -> dict[str, Any]:
    """把任意板块写法归一成固定契约；返回审计摘要。"""

    evidence = list(matrix.get("evidence") or []) + list(dag_evidence or [])
    matrix.setdefault("contract_version", CONTRACT_VERSION)
    ledger = ledger_index(evidence)
    receipt_rows = _load_receipts(receipts_dir) if receipts_dir else []

    for cell in matrix.get("cells") or []:
        if isinstance(cell, dict):
            _canonicalize_cell(cell, matrix, ledger, receipt_rows)

    # 新增的销量回执先进入矩阵证据，再统一派生等级。
    ledger = ledger_index(list(matrix.get("evidence") or []) + list(dag_evidence or []))
    for cell in matrix.get("cells") or []:
        if isinstance(cell, dict):
            preserve_declared = (
                not ledger
                and bool(cell.get("receipt_id"))
                and bool(str(cell.get("source_tier") or "").strip())
            )
            if not preserve_declared:
                cell["source_tier"] = (
                    MISSING_TIER
                    if str(cell.get("status") or "") in ("na", "missing")
                    else cell_tier_or_missing(cell, ledger)
                )
            for key in CONTRACT_KEYS:
                cell.setdefault(key, "")
            if cell["source_tier"] == MISSING_TIER:
                cell["source_type"] = "missing"
                if not str(cell.get("missing_reason") or "").strip():
                    cell["missing_reason"] = "数据源空缺，未取得可用回执"
            else:
                cell["missing_reason"] = str(cell.get("missing_reason") or "")
                if not str(cell.get("source_type") or "").strip():
                    # 类型同样只从台账主回执派生，不靠模型手写。
                    usable = [
                        rid for rid in receipt_ids(cell.get("receipt_id"))
                        if rid in ledger and receipt_is_usable(ledger[rid])
                    ]
                    if usable:
                        primary = max(
                            usable,
                            key=lambda rid: (
                                tier_rank(evidence_tier(ledger[rid])),
                                receipt_date(ledger[rid]),
                                rid,
                            ),
                        )
                        cell["source_type"] = receipt_source_type(ledger[primary])
    _normalize_gaps(matrix)

    tiers = [
        str(cell.get("source_tier") or "")
        for cell in matrix.get("cells") or []
        if isinstance(cell, dict)
    ]
    return {
        "cells": len(tiers),
        "missing": sum(1 for tier in tiers if tier == MISSING_TIER),
        "tiers": {tier: tiers.count(tier) for tier in sorted(set(tiers))},
    }


def _load_dag_evidence(run_root: str | Path | None) -> list[dict[str, Any]]:
    if not run_root:
        return []
    path = Path(run_root) / "outputs" / "benchmark-dag.json"
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    return list(payload.get("evidence") or []) if isinstance(payload, dict) else []


def _load_web_evidence(run_root: str | Path | None) -> list[dict[str, Any]]:
    """把本轮 web 兜底回执并入台账；仅登记已存在的回执，不新增检索。"""

    if not run_root:
        return []
    path = Path(run_root) / "outputs" / "knowledge-web-fallback.json"
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    rows: list[dict[str, Any]] = []
    for event in (payload.get("events") or []) if isinstance(payload, dict) else []:
        for item in (event.get("evidence") or []) if isinstance(event, dict) else []:
            rid = str((item or {}).get("receipt_id") or "").strip()
            if not rid:
                continue
            rows.append({
                "id": rid,
                "source": str(item.get("tool") or "web"),
                "source_name": str(item.get("title") or ""),
                "source_type": "web",
                "summary": str(item.get("snippet") or ""),
                "url": str(item.get("url") or ""),
                "published_at": str(item.get("published_at") or item.get("observed_at") or ""),
                "verdict": "supported",
                "provenance_verified": True,
                "relevance": "有效证据",
            })
    return rows


def write_matrix(
    path: str | Path,
    matrix: dict[str, Any],
    *,
    run_root: str | Path | None = None,
    dag_evidence: Iterable[dict[str, Any]] | None = None,
    receipts_dir: str | Path | None = None,
    canonicalize: bool = True,
    encoding: str = "utf-8-sig",
    backfill_provider: Callable[[list[str]], dict[str, dict[str, tuple[str, str]]]] | None = None,
) -> dict[str, Any]:
    """唯一写入口：回填款型字段 → 规范化 → 原子落盘，返回审计摘要。

    回填在每次落盘前执行（``utils.benchmark_manual_backfill``）：
    重建会把人工回源补过的格冲掉（例如 N7 款型指导价回到 ``na``），
    回填按 ``car_id + 字段`` 从 ``miit.ods_pz_detail_info`` 复用同一份
    值/回执/等级，因此重建后无需任何人记得手工补。DB 不可达时静默跳过。
    """

    path = Path(path)
    backfill = apply_manual_backfill(matrix, provider=backfill_provider)
    if canonicalize:
        evidence = list(dag_evidence) if dag_evidence is not None else _load_dag_evidence(run_root)
        evidence.extend(_load_web_evidence(run_root))
        receipts = receipts_dir
        if receipts is None and run_root:
            candidate = Path(run_root) / "outputs" / "benchmark-receipts"
            receipts = candidate if candidate.is_dir() else None
        summary = canonicalize_matrix(matrix, dag_evidence=evidence, receipts_dir=receipts)
        errors = contract_errors(matrix)
        if errors:
            raise ValueError("矩阵写入契约不完整：" + "；".join(errors[:5]))
    else:
        summary = {"canonicalized": False}
    summary["manual_backfill"] = {
        key: backfill.get(key) for key in ("filled", "unchanged", "skipped", "degraded")
    }
    if backfill.get("cells"):
        summary["manual_backfill"]["cells"] = backfill["cells"]
    atomic_write_text(path, json.dumps(matrix, ensure_ascii=False, indent=2), encoding=encoding)
    return summary


def contract_errors(matrix: dict[str, Any]) -> list[str]:
    """检查每个格子是否带齐固定字段；供单测/审计使用。"""

    errors: list[str] = []
    for index, cell in enumerate(matrix.get("cells") or [], start=1):
        if not isinstance(cell, dict):
            errors.append(f"cell#{index}: 不是对象")
            continue
        missing = [key for key in CONTRACT_KEYS if key not in cell]
        if missing:
            errors.append(f"cell#{index} {cell.get('model')}/{cell.get('dimension')}: 缺少 {missing}")
        if not str(cell.get("source_tier") or "").strip():
            errors.append(f"cell#{index} {cell.get('model')}/{cell.get('dimension')}: source_tier 为空")
        if not str(cell.get("source_type") or "").strip():
            errors.append(f"cell#{index} {cell.get('model')}/{cell.get('dimension')}: source_type 为空")
        status = str(cell.get("status") or "")
        if status in ("na", "missing") and not str(cell.get("missing_reason") or "").strip():
            errors.append(f"cell#{index} {cell.get('model')}/{cell.get('dimension')}: {status} 缺 missing_reason")
        if status not in ("na", "missing") and not cell.get("receipt_id"):
            errors.append(f"cell#{index} {cell.get('model')}/{cell.get('dimension')}: 有值格无回执")
    return errors
