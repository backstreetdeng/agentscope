"""竞品知识库检索工具：WeKnora 直连判有无，门户只补文档定位。

2026-12-01 冷门词实测结论：门户 `count`/`rerank_score` 无法区分相关与不相关
（编造词也回 10 条，靠“充电桩/补贴/政策”等碎片词命中），因此：
- **有无判断一律以 WeKnora 直连为准**；
- 门户仅在直连已命中时调用，用于补 `document_id/version_id/chunk_id`、页码与原件下载；
- 门户自己的 count/score 不作为证据，也不进入覆盖判定。
"""
from __future__ import annotations

import json
import re
from typing import Any

from agentscope.message import TextBlock
from agentscope.tool import ToolChunk

from knowledge.evidence import (
    AVAILABLE_SEARCH_TOOLS,
    record_knowledge_empty,
)
from knowledge.portal import (
    backend_mode,
    enrich_pages,
    search_portal,
)
from knowledge.weknora import record_receipt, search_weknora, split_query
from tools.custom_tools import ReadOnlyBusinessTool, record_tool_call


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
    """双源检索：WeKnora 直连判有无，门户补文档定位与原件。

    - 状态 `hit/empty/error/timeout` 只由 WeKnora 直连决定；门户 count/rerank 不参与；
    - 直连命中后才调门户，按标题匹配补 `document_id/version_id/chunk_id`；
      `with_page=true` 时对门户结果按需查页码（PDF 可靠，DOCX 写“无可靠页码”）；
    - 门户失败不影响直连结果，仅标 `portal_enrichment.status=failed`；
    - 首次 0 条只拆词重试一次（仍走直连），每次尝试单独一条回执。
    """

    name = "knowledge_search"
    description = (
        "检索知识库并给出可回源证据。**有无判断以 WeKnora 直连为准**；门户「找资料」仅在已命中时"
        "补 document_id/version_id/chunk_id、页码与原件下载，门户返回条数与 rerank 分不作为证据"
        "（实测对编造词也会返回 10 条碎片命中）。返回标题、来源、chunk、强/弱相关标记与 RCPT-KB 回执。"
        "strong/weak 是检索覆盖门，不等于证据等级；weak 原文 chunk 仍按四级评定（按内容定级，不预置辅助级）。"
        "门户「问资料」「智能体助手」的生成式回答只作线索导航，不进证据包。首次 0 条自动拆词重试一次并单独留回执。"
        "status 区分 hit/empty/error/timeout；empty 时按缺口自行选择联网工具补证，error/timeout 不得当作 0 命中。"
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

    def _enrich(self, query: str, limit: int, items: list[dict[str, Any]],
                with_page: bool) -> tuple[dict[str, Any], str]:
        portal = search_portal(query, limit=limit, intent_query=query)
        portal["backend"] = "portal"
        receipt = record_receipt(
            self.trace_path, portal, purpose="enrichment",
        )
        if with_page and portal.get("items"):
            enrich_pages(portal["items"])
        matched = _attach_portal_ids(items, portal.get("items") or [])
        info = {
            "status": portal.get("status"),
            "count": portal.get("count", 0),
            "strong_count": portal.get("strong_count", 0),
            "weak_count": portal.get("weak_count", 0),
            "matched_count": matched,
            "receipt_id": receipt["receipt_id"],
            "error_type": portal.get("error_type") or "",
            "error": portal.get("error") or "",
        }
        return info, receipt["receipt_id"]

    async def call(self, query: str = "", limit: int = 10, with_page: bool = False) -> ToolChunk:
        wanted = backend_mode()
        record_tool_call(self.name, "running", f"query={query[:60]}; decision=weknora; enrich={wanted}")
        receipts: list[str] = []
        retry_info: dict[str, Any] | None = None
        try:
            limit = max(1, min(int(limit or 10), 10))
            final, direct_receipt = self._direct(query, limit)
            receipts.append(direct_receipt)

            if final.get("status") == "empty":
                split = split_query(query)
                if split:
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

            portal_info: dict[str, Any] | None = None
            if final.get("status") == "hit":
                if wanted in ("auto", "portal"):
                    try:
                        portal_info, portal_receipt = self._enrich(
                            query, limit, final.get("items") or [], with_page,
                        )
                        receipts.append(portal_receipt)
                    except Exception as exc:  # noqa: BLE001 - 门户失败不影响直连结论
                        portal_info = {
                            "status": "failed",
                            "reason": f"{type(exc).__name__}: {exc}"[:200],
                        }
                else:
                    portal_info = {"status": "skipped", "reason": "backend_weknora"}

            status = str(final.get("status") or "error")
            strong = int(final.get("strong_count") or 0)
            weak = int(final.get("weak_count") or 0)
            payload: dict[str, Any] = {
                **final,
                "backend": "weknora",
                "decision_backend": "weknora",
                "backend_requested": wanted,
                "portal_enrichment": portal_info,
                "receipt_ids": receipts,
                "coverage": "covered" if strong else ("weak_only" if final.get("count") else "none"),
                "retry_attempt": retry_info,
                "first_attempt": {
                    "receipt_id": direct_receipt,
                    "status": final.get("status"),
                    "backend": "weknora",
                    "count": final.get("count", 0),
                },
            }
            if status == "empty":
                event = record_knowledge_empty(
                    self.trace_path,
                    query,
                    knowledge_meta={
                        "store": "weknora",
                        "backend": "weknora",
                        "db_status": "empty",
                        "result_status": "empty",
                        "count": final.get("count", 0),
                        "strong_count": strong,
                        "weak_count": weak,
                        "weak_only": bool(final.get("weak_only")),
                        "receipt_ids": receipts,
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
                "receipt={}; decision=weknora; query={}; count={}; strong={}; weak={}; retry={}; enrich={}; error={}".format(
                    ",".join(receipts), query[:60], payload.get("count", 0), strong, weak,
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
