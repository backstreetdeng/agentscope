"""联网检索证据的可追溯回执与留痕。

设计口径：
- 不预设检索工具顺序、查询轮次或降级链；Agent 按当前缺口自主选择工具和问法。
- 本模块只做三件事：把工具返回结果规范化、生成可引用回执、追加到统一留痕文件。
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import Any

from knowledge.fallback_trace import append_trace_event

GAP_STATEMENT = "知识库 0 命中，联网补证未取得可用证据"
AVAILABLE_SEARCH_TOOLS = (
    "any_search",
    "tavily_search",
    "agent_reach_search",
    "web_fetch",
    "playwright_scraper",
)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def parse_numbered_text(text: str) -> list[dict[str, Any]]:
    """解析 AnySearch / Tavily 的编号文本结果。"""

    results: list[dict[str, Any]] = []
    for block in re.split(r"(?m)^\s*(?=\d+\.\s)", str(text or "")):
        match = re.match(r"\s*(\d+)\.\s*(.+)", block)
        if not match:
            continue
        url_match = re.search(r"(?m)^URL:\s*(\S+)", block)
        if not url_match:
            continue
        snippet = re.search(r"(?m)^摘要:\s*(.+)", block)
        results.append(
            {
                "title": match.group(2).strip().splitlines()[0][:300],
                "url": url_match.group(1).strip(),
                "published_at": "",
                "snippet": (snippet.group(1).strip()[:1200] if snippet else ""),
            }
        )
    return results


def normalize_items(raw: list[dict[str, Any]], tool: str, query: str) -> list[dict[str, Any]]:
    """统一证据字段并按 URL 去重。"""

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url.startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        items.append(
            {
                "title": str(item.get("title") or url)[:300],
                "url": url,
                "published_at": str(item.get("published_at") or item.get("published") or ""),
                "snippet": str(item.get("snippet") or item.get("highlights") or "")[:1200],
                "tool": tool,
                "query": query,
                "observed_at": _now(),
            }
        )
    return items


def assign_receipts(items: list[dict[str, Any]], tool: str, query: str) -> list[dict[str, Any]]:
    """为每条证据分配可追溯回执号。相同工具+查询会得到稳定编号，便于复核。"""

    digest = hashlib.sha1(f"{tool}|{query}".encode("utf-8")).hexdigest()[:8].upper()
    for index, item in enumerate(items, start=1):
        item["receipt_id"] = f"RCPT-WEB-{digest}-{index:02d}"
    return items


def receipt_suffix(items: list[dict[str, Any]]) -> str:
    """把回执号附在工具输出末尾，确保模型可直接引用。"""

    if not items:
        return ""
    lines = ["", "", "【可引用回执】"]
    for item in items:
        lines.append(
            f"- {item.get('receipt_id', '')} | {str(item.get('title') or '')[:80]} | {item.get('url', '')}"
        )
    return "\n".join(lines)


def record_search_event(
    trace_path: str | None,
    tool: str,
    query: str,
    items: list[dict[str, Any]] | None = None,
    *,
    status: str = "success",
    error: str = "",
    elapsed_ms: int = 0,
) -> dict[str, Any]:
    """记录一次检索工具调用；有结果时标记为 web_evidence_found。"""

    evidence = assign_receipts(normalize_items(items or [], tool, query), tool, query)
    failed = status in {"failed", "error", "missing_dependency"} or bool(error)
    event = {
        "schema_version": 1,
        "status": "web_evidence_found" if evidence else ("tool_failed" if failed else "tool_empty"),
        "trigger": "agent_search",
        "tool": tool,
        "query": query,
        "attempts": [
            {
                "tool": tool,
                "query": query,
                "status": status,
                "hits": len(evidence),
                "elapsed_ms": max(0, int(elapsed_ms)),
                "error": str(error or "")[:300],
                "receipt_ids": [item["receipt_id"] for item in evidence],
            }
        ],
        "evidence": evidence,
    }
    if not evidence:
        event["gap_statement"] = GAP_STATEMENT
    saved = append_trace_event(trace_path, event)
    event["trace_path"] = str(saved.get("trace_path") or "")
    return event


def build_gap(
    query: str,
    *,
    brand: str = "",
    model: str = "",
    tag: str = "",
    knowledge_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """返回“当前缺哪条证据”的判定结果，不规定补证顺序。"""

    meta = knowledge_meta or {}
    warning = str(meta.get("warning") or "")
    return {
        "dimension": "knowledge_base",
        "query": {"query": query, "brand": brand, "model": model, "tag": tag},
        "db_status": meta.get("db_status"),
        "result_status": meta.get("result_status"),
        "total_documents": meta.get("total_documents"),
        "warning": warning,
        "message": (
            warning if warning else "知识库 0 命中；需要联网检索补齐当前缺口"
        ),
        "required_fields": ["title", "url", "published_at", "key_fact"],
        "available_tools": list(AVAILABLE_SEARCH_TOOLS),
        "instruction": (
            "按当前缺口自行选择检索工具、查询词和轮次；工具失败可自行换源或换问法；"
            "每条证据必须带工具、查询、时间、回执号或 URL；查不到原样写缺口，不得标 na。"
        ),
    }


def record_knowledge_empty(
    trace_path: str | None,
    query: str,
    *,
    brand: str = "",
    model: str = "",
    tag: str = "",
    knowledge_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """记录知识库 0 命中（与库不可用区分），并返回缺口判定。"""

    gap = build_gap(query, brand=brand, model=model, tag=tag, knowledge_meta=knowledge_meta)
    event = {
        "schema_version": 1,
        "status": "knowledge_empty",
        "trigger": "knowledge_empty",
        "tool": "knowledge_search",
        "query": gap["query"],
        "knowledge": knowledge_meta or {},
        "attempts": [
            {
                "tool": "knowledge_search",
                "query": query,
                "status": "empty",
                "hits": 0,
                "elapsed_ms": 0,
                "error": "",
                "receipt_ids": [],
            }
        ],
        "evidence": [],
        "gap": gap,
        "gap_statement": GAP_STATEMENT,
    }
    saved = append_trace_event(trace_path, event)
    event["trace_path"] = str(saved.get("trace_path") or "")
    return event
