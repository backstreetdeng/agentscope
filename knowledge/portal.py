"""知识门户「找资料」客户端（`knowledge_search` 主路）。

2026-12-01 定论：主路门户 `/api/search/knowledge`，备路 WeKnora 直连。
门户底层同为 WeKnora，但多 document_id/version_id/chunk_id、资料领域与页码查询。
本模块只读；鉴权 `X-API-Key` 从环境变量读取，缺 Key 时由工具层自动落备路。
"""
from __future__ import annotations

import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path
from typing import Any

from knowledge.paths import PROJECT_ROOT
from knowledge.weknora import (
    MAX_RESULTS,
    STRONG_SCORE_THRESHOLD,
    _classify,
)

DEFAULT_BASE_URL = "http://192.168.3.146:18981"
PORTAL_KEY_DEADLINE = date(2026, 12, 4)  # 三天内未拿到 Key，主路定死为 WeKnora
MAX_PAGE_LOOKUPS = 3
NO_RELIABLE_PAGE = "无可靠页码"


class PortalError(RuntimeError):
    def __init__(self, kind: str, message: str, *, http_status: int = 0) -> None:
        super().__init__(message)
        self.kind = kind
        self.http_status = http_status


def _env_file() -> dict[str, str]:
    values: dict[str, str] = {}
    for name in (".env", ".env.new-car"):
        path = PROJECT_ROOT / name
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    return values


def portal_config() -> dict[str, str]:
    local = _env_file()

    def pick(key: str, default: str = "") -> str:
        return (os.getenv(key) or str(local.get(key) or "") or default).strip()

    return {
        "base_url": pick("PORTAL_BASE_URL", DEFAULT_BASE_URL).rstrip("/"),
        "api_key": pick("PORTAL_API_KEY"),
        "timeout": pick("PORTAL_TIMEOUT", "15"),
    }


def backend_mode() -> str:
    """返回 auto|portal|weknora；auto 在缺 Key 或超过 2026-12-04 时落 weknora。"""

    local = _env_file()
    mode = (os.getenv("KNOWLEDGE_BACKEND") or str(local.get("KNOWLEDGE_BACKEND") or "auto")).strip().lower()
    if mode not in ("auto", "portal", "weknora"):
        mode = "auto"
    if mode != "auto":
        return mode
    if not portal_config()["api_key"]:
        return "weknora"
    if date.today() > PORTAL_KEY_DEADLINE:
        return "weknora"
    return "portal"


def _request(method: str, path: str, *, body: dict[str, Any] | None = None,
             timeout: float = 15.0) -> dict[str, Any]:
    cfg = portal_config()
    if not cfg["api_key"]:
        raise PortalError("missing_key", "PORTAL_API_KEY 未配置")
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        cfg["base_url"] + path, data=data, method=method,
        headers={"X-API-Key": cfg["api_key"], "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            try:
                return json.loads(raw)
            except json.JSONDecodeError as exc:
                raise PortalError("parse", f"响应不是合法 JSON：{exc}") from exc
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:300]
        except Exception:  # noqa: BLE001
            pass
        kind = "auth" if exc.code in (401, 403) else "http"
        raise PortalError(kind, f"HTTP {exc.code}：{detail or exc.reason}", http_status=exc.code) from exc
    except (socket.timeout, TimeoutError) as exc:
        raise PortalError("timeout", f"连接/读取超时（{timeout}s）") from exc
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (socket.timeout, TimeoutError)):
            raise PortalError("timeout", f"连接/读取超时（{timeout}s）") from exc
        raise PortalError("unreachable", f"服务不可达：{reason}") from exc


def _normalize(items: list[dict[str, Any]], intent: str) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in items:
        metadata = item.get("metadata") or {}
        title = str(item.get("title") or item.get("filename") or metadata.get("title")
                    or metadata.get("filename") or "")
        snippet = str(
            item.get("evidence_excerpt") or item.get("snippet") or item.get("content")
            or metadata.get("content") or ""
        )
        base_score = item.get("base_score") or metadata.get("base_score")
        if base_score is None:
            # 门户不返回 base_score，只返回原始检索分 score（量纲 0.011~0.016，与 WeKnora base 接近），
            # 作为分档代理值；它不等于 WeKnora 的 base_score，报告需注明。
            base_score = item.get("score")
        if base_score is None:
            tier, reason, signals = "weak", "portal_score_unavailable", ""
        else:
            tier, reason, signals = _classify(intent, f"{title} {snippet}", base_score)
        normalized.append({
            "title": title,
            "snippet": snippet[:800],
            "source": str(item.get("source") or metadata.get("source") or "知识门户"),
            "url": str(item.get("url") or item.get("source_url") or metadata.get("url") or ""),
            "filename": str(item.get("filename") or metadata.get("filename") or ""),
            "document_id": str(item.get("document_id") or ""),
            "version_id": str(item.get("version_id") or ""),
            "version_no": item.get("version_no"),
            "chunk_id": str(item.get("chunk_id") or ""),
            "external_document_id": str(item.get("external_document_id") or ""),
            "knowledge_base_id": str(item.get("knowledge_base_id") or ""),
            "chunk_index": item.get("chunk_index"),
            "matched_terms": item.get("matched_terms") or [],
            "category": str(item.get("category") or metadata.get("category") or ""),
            "score": item.get("score"),
            "base_score": base_score,
            "base_score_kind": "portal_score_proxy" if item.get("base_score") is None else "base_score",
            "rerank_score": item.get("rerank_score") if item.get("rerank_score") is not None else item.get("score"),
            "relevance_basis": str(item.get("relevance_basis") or ""),
            "relevance": tier,
            "coverage_eligible": tier == "strong",
            "relevance_reason": reason,
            "query_signals": signals,
            "page_number": None,
            "page_notice": "未请求页码",
            "locator": "",
        })
    return normalized


def search_portal(query: str, *, limit: int = MAX_RESULTS,
                  intent_query: str | None = None, timeout: float | None = None) -> dict[str, Any]:
    """门户找资料；返回与 WeKnora 相同的四态与强/弱分档。"""

    started = time.time()
    cfg = portal_config()
    intent = intent_query or query
    base: dict[str, Any] = {
        "backend": "portal",
        "store": "portal",
        "query": query,
        "intent_query": intent,
        "retry": bool(intent_query and intent_query != query),
        "limit_notice": "本工具单次最多 10 条（门户上限 50），非全量",
        "limitations": "可给逐字片段与 document/chunk 标识；页码按需查询，PDF 可定位、DOCX 等常无可靠页码",
        "elapsed_ms": 0,
        "error_type": "",
    }
    try:
        payload = _request(
            "POST", "/api/search/knowledge",
            body={"query": query, "limit": max(1, min(int(limit or MAX_RESULTS), MAX_RESULTS))},
            timeout=float(timeout or cfg["timeout"] or 15),
        )
        raw_items = payload.get("items") or []
        if not isinstance(raw_items, list):
            raise PortalError("parse", "检索结果 items 不是数组")
        items = _normalize(raw_items, intent)[: max(1, min(int(limit or MAX_RESULTS), MAX_RESULTS))]
        strong = sum(1 for item in items if item["relevance"] == "strong")
        weak = len(items) - strong
        status = "hit" if strong else "empty"
        return {
            **base,
            "status": status,
            "result_status": status,
            "count": len(items),
            "strong_count": strong,
            "weak_count": weak,
            "weak_only": bool(items) and strong == 0,
            "items": items,
            "engine": str(payload.get("engine") or ""),
            "warnings": payload.get("warnings") or [],
            "relevance_rule": {
                "threshold": STRONG_SCORE_THRESHOLD,
                "sample_size": 89,
                "calibration": "沿用 WeKnora 89 条标定；门户未暴露 base_score 时一律记弱相关",
            },
            "elapsed_ms": int((time.time() - started) * 1000),
        }
    except PortalError as exc:
        return {
            **base,
            "status": "timeout" if exc.kind == "timeout" else "error",
            "result_status": "timeout" if exc.kind == "timeout" else "error",
            "count": 0,
            "strong_count": 0,
            "weak_count": 0,
            "weak_only": False,
            "items": [],
            "error_type": exc.kind,
            "error": str(exc)[:300],
            "http_status": exc.http_status,
            "elapsed_ms": int((time.time() - started) * 1000),
        }


def fetch_page(item: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
    """按需查 chunk 上下文取页码；拿不到时返回「无可靠页码」。"""

    document_id = str(item.get("document_id") or "")
    chunk_id = str(item.get("chunk_id") or "")
    if not document_id or not chunk_id:
        return {"page_number": None, "page_notice": NO_RELIABLE_PAGE}
    cfg = portal_config()
    query = {}
    if item.get("external_document_id"):
        query["external_document_id"] = item["external_document_id"]
    path = f"/api/search/documents/{urllib.parse.quote(document_id)}/chunks/{urllib.parse.quote(chunk_id)}"
    if query:
        path += "?" + urllib.parse.urlencode(query)
    try:
        payload = _request("GET", path, timeout=float(timeout or cfg["timeout"] or 15))
        page = payload.get("page_number")
        notice = str(payload.get("page_notice") or "")
        if page is None and not notice:
            notice = NO_RELIABLE_PAGE
        return {
            "page_number": page,
            "page_notice": notice,
            "version_id": payload.get("version_id") or item.get("version_id"),
        }
    except PortalError as exc:
        return {"page_number": None, "page_notice": f"{NO_RELIABLE_PAGE}（{exc.kind}）"}


def enrich_pages(items: list[dict[str, Any]], *, limit: int = MAX_PAGE_LOOKUPS) -> None:
    for item in items[:limit]:
        item.update(fetch_page(item))
    for item in items[limit:]:
        item["page_number"] = None
        item["page_notice"] = "未请求页码"
