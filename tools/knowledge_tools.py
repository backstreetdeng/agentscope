"""竞品知识库检索工具：WeKnora 直连判有无，门户只补文档定位。

2026-12-06 实测修正：主路改为门户 `/api/search/knowledge`（账号密码换 Bearer
token 已走通），WeKnora 降为备路。门户返回的 score 仍按原分级规则判强/弱相关；
备路召回只作降级台账，状态如实标空，不作为有效知识证据。降级原因写进
``backend_reason`` / ``fallback`` / ``backend_warning``，运行告警与数据边界可见。
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any

from agentscope.message import TextBlock
from agentscope.tool import ToolChunk

from knowledge.evidence import (
    AVAILABLE_SEARCH_TOOLS,
    record_knowledge_empty,
)

from knowledge.weknora import record_receipt, search_weknora, split_query
from tools.custom_tools import ReadOnlyBusinessTool, record_tool_call


# 按查询词判定资料领域，作为网关检索 domain；未命中则不限制领域。
_DOMAIN_HINTS = (
    ("质量召回", ("召回", "缺陷", "投诉", "质量")),
    ("政策标准", ("政策", "法规", "标准", "购置税", "补贴", "双积分", "公告")),
    ("企业与资本", ("企业", "资本", "融资", "上市", "股权", "投资")),
    ("市场研究", ("销量", "市场", "份额", "趋势", "竞争", "上险", "价格")),
    ("新能源汽车", ("新能源", "电池", "续航", "充电", "电动车", "纯电", "增程")),
)


def _domain_for_query(query: str) -> str | None:
    text = str(query or "")
    for name, words in _DOMAIN_HINTS:
        if any(word in text for word in words):
            return name
    return None


_GATEWAY_CLIENT: Any = None


def _gateway_client():
    global _GATEWAY_CLIENT
    if _GATEWAY_CLIENT is None:
        from knowledge.gateway_client import PortalGatewayClient
        _GATEWAY_CLIENT = PortalGatewayClient()
    return _GATEWAY_CLIENT


def _backend_choice() -> str:
    local_mode = str(os.getenv("KNOWLEDGE_BACKEND") or "").strip().lower()
    return "weknora" if local_mode == "weknora" else "gateway"


def _date_from_title(title: str) -> str:
    match = re.search(r"(20\d{2})[.\-/]?(\d{2})[.\-/]?(\d{2})", str(title or ""))
    if not match:
        return ""
    return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"


def _gateway_payload(query: str, limit: int) -> dict[str, Any]:
    """调 18982 网关检索，归一成与旧返回一致的证据结构。"""

    client = _gateway_client()
    domain = _domain_for_query(query)
    started = time.monotonic()
    resp = client.search(query, domain=domain, limit=limit)
    raw_items = list(resp.get("items") or [])[:limit]
    items: list[dict[str, Any]] = []
    for raw in raw_items:
        title = str(raw.get("title") or raw.get("filename") or "")
        body = str(raw.get("snippet") or raw.get("content") or "")
        items.append({
            "title": title,
            "source": "知识门户",
            "snippet": body,
            "content": body,
            "quote": body[:600],
            "score": raw.get("score"),
            "rerank_score": raw.get("rerank_score"),
            "relevance": str(raw.get("relevance") or ""),
            "matched_terms": list(raw.get("matched_terms") or []),
            "document_id": str(raw.get("document_id") or ""),
            "chunk_id": str(raw.get("chunk_id") or ""),
            "external_document_id": str(raw.get("external_document_id") or ""),
            "domain": str(raw.get("domain") or domain or ""),
            "filename": str(raw.get("filename") or title),
            "url": str(raw.get("url") or ""),
            "published_at": _date_from_title(title),
        })
    # 首条按 /kb/fetch 取正文，证据引用用标题+日期，正文可回源。
    if items and items[0]["document_id"] and items[0]["chunk_id"]:
        try:
            fetched = client.fetch(
                items[0]["document_id"], items[0]["chunk_id"],
                items[0]["external_document_id"] or None,
            )
            text = str(fetched.get("content") or "")
            if text:
                items[0].update({
                    "content": text, "fetched": True,
                    "page_number": fetched.get("page_number"),
                    "page_notice": fetched.get("page_notice") or "",
                })
        except Exception:  # noqa: BLE001 - 正文取不到不影响检索命中
            pass
    strong = sum(1 for item in items if item.get("relevance") == "strong")
    weak = sum(1 for item in items if item.get("relevance") != "strong")
    status = "hit" if strong else ("empty" if not items else "weak_only")
    return {
        "status": status,
        "result_status": status,
        "backend": "gateway",
        "store": "portal",
        "backend_reason": f"gateway:{client.base_url}",
        "query": query,
        "domain": domain or "",
        "engine": str(resp.get("engine") or ""),
        "count": len(items),
        "strong_count": strong,
        "weak_count": weak,
        "weak_only": bool(items and not strong),
        "items": items,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "limit_notice": "本工具单次最多 10 条；网关按资料领域检索，非固定两个专题库",
        "limitations": "命中含 document_id/chunk_id；正文按 /kb/fetch 取回，标题+日期作参考来源",
        "error_type": "",
    }


def _norm_title(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).lower()


def _attach_portal_ids(direct_items: list[dict[str, Any]],
                       portal_items: list[dict[str, Any]]) -> int:
    by_title: dict[str, dict[str, Any]] = {}
    for item in portal_items:
        for key in (item.get("title"), item.get("filename")):
            if key:
                by_title.setdefault(_norm_title(key), item)
    matched = 0
    for item in direct_items:
        portal = by_title.get(_norm_title(item.get("title"))) or by_title.get(
            _norm_title(item.get("filename"))
        )
        if not portal:
            continue
        matched += 1
        item["portal_document_id"] = portal.get("document_id")
        item["portal_version_id"] = portal.get("version_id")
        item["portal_chunk_id"] = portal.get("chunk_id")
        item["portal_external_document_id"] = portal.get("external_document_id")
        item["portal_page_number"] = portal.get("page_number")
        item["portal_page_notice"] = portal.get("page_notice")
    return matched


class KnowledgeSearchTool(ReadOnlyBusinessTool):
    """知识检索：主路调 127.0.0.1:18982 网关，WeKnora 仅作降级备路。

    - 网关返回标题、摘要、document_id/chunk_id、资料领域与强/弱相关；
    - 首条按 ``/kb/fetch`` 取正文，参考来源用标题+日期；
    - 网关不可用才降级 WeKnora，降级原因进回执、告警与数据边界，备路召回按空处理；
    - 首次 0 条只拆词重试一次，每次尝试单独一条回执。
    """

    name = "knowledge_search"
    description = (
        "检索知识门户并给出可回源证据。主路走本机知识网关，按资料领域（政策标准、质量召回、市场研究、"
        "新能源汽车、企业与资本等）检索，返回标题、摘要、document_id/chunk_id、来源领域、强/弱相关标记与 RCPT-KB 回执。"
        "strong/weak 是检索覆盖门，不等于证据等级；weak 原文 chunk 仍按四级评定（按内容定级，不预置辅助级）。"
        "正文可用 document_id+chunk_id 经网关 /kb/fetch 取回，参考来源用标题+日期。"
        "网关不可用才降级备路，降级原因会写进回执与数据边界，备路召回按空处理。"
        "首次 0 条自动拆词重试一次并单独留回执。"
        "status 区分 hit/empty/weak_only/error；empty 时按缺口自行选择联网工具补证，error 不得当作 0 命中。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "检索关键词，如“零跑B10 价格 权益”"},
            "limit": {"type": "integer", "description": "返回条数，最大 10", "minimum": 1},
            "with_page": {
                "type": "boolean",
                "description": "命中后是否对门户结果按需查询页码（最多前 3 条）；默认 false",
            },
        },
        "required": [],
    }

    def __init__(self, trace_path: str | None = None) -> None:
        super().__init__()
        self.trace_path = str(trace_path) if trace_path else None

    def _direct(self, query: str, limit: int, intent_query: str | None = None,
                *, attempt: int = 1, retry_of: str = "") -> tuple[dict[str, Any], str]:
        result = search_weknora(query, limit=limit, intent_query=intent_query)
        result["backend"] = "weknora"
        receipt = record_receipt(
            self.trace_path, result, attempt=attempt, retry_of=retry_of,
        )
        return result, receipt["receipt_id"]

    async def call(self, query: str = "", limit: int = 10, with_page: bool = False) -> ToolChunk:
        wanted = _backend_choice()
        reason = (
            f"gateway:{_gateway_client().base_url}" if wanted == "gateway"
            else "weknora:forced_backend"
        )
        record_tool_call(
            self.name, "running",
            f"query={query[:60]}; decision={wanted}; reason={reason}",
        )
        receipts: list[str] = []
        retry_info: dict[str, Any] | None = None
        fallback: dict[str, Any] | None = None
        fallback_warning = ""
        portal_info: dict[str, Any] | None = None
        backend = wanted
        try:
            limit = max(1, min(int(limit or 10), 10))
            if wanted == "gateway":
                try:
                    final = _gateway_payload(query, limit)
                    receipt = record_receipt(self.trace_path, final, purpose="search")
                    direct_receipt = str(receipt.get("receipt_id") or "")
                    receipts.append(direct_receipt)
                except Exception as exc:  # noqa: BLE001 - 网关失败才降级
                    kind = str(getattr(exc, "kind", "") or type(exc).__name__)
                    failure = record_receipt(self.trace_path, {
                        "status": "error", "result_status": "error",
                        "backend": "gateway", "query": query,
                        "count": 0, "strong_count": 0, "weak_count": 0,
                        "items": [], "error_type": kind, "error": str(exc)[:200],
                    }, purpose="search")
                    receipts.append(str(failure.get("receipt_id") or ""))
                    backend = "weknora"
                    raw, direct_receipt = self._direct(query, limit)
                    receipts.append(direct_receipt)
                    fallback = {
                        "from": "gateway", "to": "weknora", "reason": kind,
                        "detail": str(exc)[:200],
                        "result_status": str(raw.get("status") or ""),
                        "result_count": int(raw.get("count") or 0),
                        "items": list(raw.get("items") or []),
                    }
                    # 备路结果不得被下游当成有效知识证据：状态如实标空，
                    # 原始召回只保留在 fallback 台账里供人工核对。
                    final = {
                        **raw, "status": "empty", "result_status": "empty",
                        "count": 0, "strong_count": 0, "weak_count": 0, "items": [],
                        "message": "知识库网关不可用，备路结果按空处理，不作为有效来源",
                    }
                    fallback_warning = (
                        f"知识库主路网关不可用（{kind}），已降级到备路 WeKnora；"
                        "备路召回一律按空结果处理，不得写成知识库情报或有效来源。"
                    )
            else:
                final, direct_receipt = self._direct(query, limit)
                receipts.append(direct_receipt)

            if final.get("status") == "empty" and fallback is None:
                split = split_query(query)
                if split:
                    if wanted == "gateway":
                        retry = _gateway_payload(split, limit)
                        record = record_receipt(
                            self.trace_path, retry, attempt=2,
                            retry_of=direct_receipt, purpose="search",
                        )
                        retry_receipt = str(record.get("receipt_id") or "")
                    else:
                        retry, retry_receipt = self._direct(
                            split, limit, query, attempt=2, retry_of=direct_receipt,
                        )
                    receipts.append(retry_receipt)
                    retry_info = {
                        "performed": True,
                        "split_query": split,
                        "status": retry.get("status"),
                        "count": retry.get("count", 0),
                        "strong_count": retry.get("strong_count", 0),
                        "weak_count": retry.get("weak_count", 0),
                        "receipt_ids": [retry_receipt],
                        "retry_of": direct_receipt,
                    }
                    final = retry

            if backend == "weknora":
                portal_info = {"status": "skipped", "reason": "gateway_main_path"}

            status = str(final.get("status") or "error")
            strong = int(final.get("strong_count") or 0)
            weak = int(final.get("weak_count") or 0)
            payload: dict[str, Any] = {
                **final,
                "backend": backend,
                "decision_backend": backend,
                "backend_requested": wanted,
                "backend_reason": reason,
                "backend_warning": fallback_warning,
                "fallback": fallback,
                "portal_enrichment": portal_info,
                "receipt_ids": receipts,
                "coverage": "covered" if strong else ("weak_only" if final.get("count") else "none"),
                "retry_attempt": retry_info,
                "first_attempt": {
                    "receipt_id": direct_receipt,
                    "status": final.get("status"),
                    "backend": backend,
                    "count": final.get("count", 0),
                },
            }
            if fallback:
                record_tool_call(
                    self.name, "warning",
                    payload.get("backend_warning") or f"知识库主路失败，已降级备路：{fallback.get('reason')}",
                )
            if status == "empty":
                event = record_knowledge_empty(
                    self.trace_path,
                    query,
                    knowledge_meta={
                        "store": backend,
                        "backend": backend,
                        "db_status": "empty",
                        "result_status": "empty",
                        "count": final.get("count", 0),
                        "strong_count": strong,
                        "weak_count": weak,
                        "weak_only": bool(final.get("weak_only")),
                        "receipt_ids": receipts,
                        "warning": payload.get("backend_warning") or "",
                        "fallback_reason": (fallback or {}).get("reason", ""),
                    },
                )
                payload.update({
                    "gap": event.get("gap") or {},
                    "gap_statement": event.get("gap_statement"),
                    "available_tools": list(AVAILABLE_SEARCH_TOOLS),
                    "instruction": (event.get("gap") or {}).get("instruction"),
                    "message": (
                        f"返回 {weak} 条弱相关，均不计入已覆盖"
                        if final.get("weak_only") else "知识库 0 条结果"
                    ),
                })
            elif status in ("error", "timeout"):
                payload["message"] = (
                    "知识库直连不可达或鉴权失败，本次没有查成（非 0 命中）"
                    if status == "error" else "知识库直连超时，本次没有查成（非 0 命中）"
                )
            record_tool_call(
                self.name,
                status,
                "receipt={}; decision={}; reason={}; fallback={}; query={}; count={}; strong={}; weak={}; retry={}; enrich={}; error={}".format(
                    ",".join(receipts), backend, reason,
                    (fallback or {}).get("reason", ""), query[:60],
                    payload.get("count", 0), strong, weak,
                    (retry_info or {}).get("split_query", ""),
                    (portal_info or {}).get("status", ""), str(payload.get("error_type") or ""),
                ),
            )
        except Exception as exc:  # noqa: BLE001 - 工具失败显式返回，不静默
            payload = {
                "status": "error",
                "result_status": "error",
                "error": f"{type(exc).__name__}: {exc}"[:300],
                "receipt_ids": receipts,
                "items": [],
            }
            record_tool_call(self.name, "error", payload["error"])
        return ToolChunk(content=[TextBlock(text=json.dumps(payload, ensure_ascii=False, indent=2))])
