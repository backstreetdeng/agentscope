"""统一证据契约（MKT-003 P1-2 最小实现）。

本模块只做字段归一与校验：不读写任何存储，不 import 业务模块，纯标准库。
三处来源（MKT-001 月报研究节点、benchmark DAG-EV、访谈证据候选）在此收敛为
同一套 canonical 记录字段，便于后续调用方按需接入。
"""
from __future__ import annotations

import re

SCHEMA_VERSION = "evidence-v1"

SOURCE_KINDS = (
    "structured",
    "web",
    "knowledge",
    "interview",
    "survey",
    "policy",
    "sales",
    "unknown",
)
SOURCE_TIERS = ("P0", "P1", "P2", "P3", "unknown")
SOURCE_ROLES = ("original", "reprint", "aggregator", "unknown")

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")

# MKT-001 月报研究节点 domain → 统一 source_kind。
_MONTHLY_DOMAIN_KINDS = {
    "miit": "structured",
    "sales": "sales",
    "policy": "policy",
    "knowledge": "knowledge",
    "internet": "web",
}


def _text(value) -> str:
    return "" if value is None else str(value)


def _enum(value, allowed: tuple) -> str:
    text = _text(value).strip()
    return text if text in allowed else "unknown"


def _list(value) -> list:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [_text(item) for item in value]
    return [_text(value)]


def canonical_evidence(**fields) -> dict:
    """把任意来源的字段归一为统一证据记录（缺失用 ""/[]，未知枚举归 unknown）。"""
    return {
        "schema_version": _text(fields.get("schema_version")).strip() or SCHEMA_VERSION,
        "id": _text(fields.get("id")),
        "source_kind": _enum(fields.get("source_kind"), SOURCE_KINDS),
        "source_tier": _enum(fields.get("source_tier"), SOURCE_TIERS),
        "source_role": _enum(fields.get("source_role"), SOURCE_ROLES),
        "source_name": _text(fields.get("source_name")),
        "source_url": _text(fields.get("source_url")),
        "retrieved_at": _text(fields.get("retrieved_at")),
        "as_of": _text(fields.get("as_of")),
        "quote": _text(fields.get("quote")),
        "content_sha256": _text(fields.get("content_sha256")),
        "receipt_ids": _list(fields.get("receipt_ids")),
        "lineage": _list(fields.get("lineage")),
    }


def normalize_monthly_node(node: dict) -> dict:
    """归一 MKT-001 月报研究节点（id/domain/tool/receipt/response_sha256/retrieved_at）。"""
    node = node or {}
    node_id = _text(node.get("id"))
    args = node.get("args") if isinstance(node.get("args"), dict) else {}
    source_url = _text(node.get("url")) or _text(args.get("url"))
    return canonical_evidence(
        id=node_id,
        source_kind=_MONTHLY_DOMAIN_KINDS.get(_text(node.get("domain")), "unknown"),
        source_tier=node.get("source_tier"),
        source_role=node.get("source_role"),
        source_name=node.get("tool"),
        source_url=source_url,
        retrieved_at=node.get("retrieved_at"),
        as_of=node.get("as_of"),
        quote=node.get("quote"),
        content_sha256=node.get("response_sha256"),
        receipt_ids=[node_id] if node_id else [],
        lineage=node.get("lineage"),
    )


def _benchmark_kind(source_type) -> str:
    text = _text(source_type).strip().lower()
    if text == "structured":
        return "structured"
    for prefix, kind in (
        ("web", "web"),
        ("knowledge", "knowledge"),
        ("interview", "interview"),
        ("survey", "survey"),
        ("policy", "policy"),
        ("sales", "sales"),
    ):
        if text.startswith(prefix):
            return kind
    return "unknown"


def normalize_benchmark_evidence(ev: dict) -> dict:
    """归一 benchmark DAG-EV 证据（source_type/url_or_record_id/fingerprint 等）。"""
    ev = ev or {}
    return canonical_evidence(
        id=ev.get("id"),
        source_kind=_benchmark_kind(ev.get("source_type")),
        source_tier=ev.get("source_tier"),
        source_role=ev.get("source_role"),
        source_name=ev.get("source_name"),
        source_url=ev.get("url_or_record_id"),
        retrieved_at=ev.get("retrieved_at"),
        as_of=ev.get("as_of"),
        quote=ev.get("quote"),
        content_sha256=ev.get("fingerprint"),
        receipt_ids=ev.get("receipt_ids"),
        lineage=ev.get("lineage"),
    )


def _candidate_field(candidate, name: str):
    if isinstance(candidate, dict):
        return candidate.get(name)
    return getattr(candidate, name, None)


def normalize_evidence_candidate(candidate) -> dict:
    """归一访谈证据候选（对象或 dict：evidence_id/kind/interview_id/question_id/speaker/quote）。"""
    evidence_id = _text(_candidate_field(candidate, "evidence_id"))
    interview_id = _text(_candidate_field(candidate, "interview_id"))
    return canonical_evidence(
        id=evidence_id,
        source_kind="interview",
        source_name=f"interview:{interview_id}",
        receipt_ids=[evidence_id] if evidence_id else [],
    )


def evidence_time_anchor(record: dict) -> str:
    """回执的时点锚：优先 retrieved_at，其次 as_of；都没有返回空串。"""
    record = record or {}
    for key in ("retrieved_at", "as_of"):
        value = _text(record.get(key)).strip()
        if value:
            return value
    return ""


def validate_evidence(record: dict) -> list[str]:
    """返回证据记录的问题列表；无问题返回 []，不抛异常。"""
    if not isinstance(record, dict):
        return ["证据记录必须是 dict"]

    issues: list[str] = []

    if _text(record.get("schema_version")).strip() != SCHEMA_VERSION:
        issues.append(f"schema_version 必须为 {SCHEMA_VERSION}")

    if not _text(record.get("id")).strip():
        issues.append("id 不能为空")

    if _text(record.get("source_kind")).strip() not in SOURCE_KINDS:
        issues.append("source_kind 不在枚举内")

    if _text(record.get("source_tier")).strip() not in SOURCE_TIERS:
        issues.append("source_tier 不在枚举内")

    if _text(record.get("source_role")).strip() not in SOURCE_ROLES:
        issues.append("source_role 不在枚举内")

    receipts = record.get("receipt_ids")
    if isinstance(receipts, (list, tuple)):
        has_receipt = any(_text(item).strip() for item in receipts)
    else:
        has_receipt = bool(_text(receipts).strip())

    if not (
        _text(record.get("quote")).strip()
        or _text(record.get("source_url")).strip()
        or has_receipt
    ):
        issues.append("缺少出处：quote、source_url、receipt_ids 至少一个非空")

    if not evidence_time_anchor(record):
        issues.append("retrieved_at 与 as_of 至少一个非空")

    digest = _text(record.get("content_sha256")).strip()
    if digest and not _SHA256_RE.match(digest):
        issues.append("content_sha256 必须是 64 位十六进制")

    return issues
