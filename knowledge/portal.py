"""知识门户「找资料」客户端（`knowledge_search` 主路）。

2026-12-01 定论：主路门户 `/api/search/knowledge`，备路 WeKnora 直连。
门户底层同为 WeKnora，但多 document_id/version_id/chunk_id、资料领域与页码查询。
本模块只读；鉴权优先 `X-API-Key`，没有 Key 或 Key 过期时用
`PORTAL_USERNAME/PORTAL_PASSWORD` 登录换 Bearer token（2026-12-06 实测可用）。
两种凭据都没有才降级备路，且降级原因必须显式写进回执与告警。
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
# 截止日不写死在代码里：由 PORTAL_KEY_DEADLINE（YYYY-MM-DD）配置；未配置表示不设截止。
MAX_PAGE_LOOKUPS = 3
NO_RELIABLE_PAGE = "无可靠页码"
_TOKEN_CACHE: dict[str, Any] = {"token": "", "expires_at": 0.0}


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
        "username": pick("PORTAL_USERNAME"),
        "password": pick("PORTAL_PASSWORD"),
        "timeout": pick("PORTAL_TIMEOUT", "15"),
    }


def key_deadline() -> date | None:
    """门户 Key 截止日；由 PORTAL_KEY_DEADLINE 配置，未配置即不设截止。"""

    raw = (os.getenv("PORTAL_KEY_DEADLINE")
           or str(_env_file().get("PORTAL_KEY_DEADLINE") or "")).strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def key_expired() -> bool:
    deadline = key_deadline()
    return bool(deadline and date.today() > deadline)


def backend_mode() -> str:
    """返回 auto|portal|weknora。

    ``auto`` 只要具备可用凭据就走门户主路：优先 API Key（未过配置的截止日）；
    没有 Key 或 Key 已过期时用 ``PORTAL_USERNAME/PORTAL_PASSWORD`` 登录换
    Bearer token（2026-12-06 实测可用）。两种凭据都没有才降级 WeKnora，
    降级原因由 ``backend_reason`` / ``backend_warning`` 显式给出，不静默。
    """

    local = _env_file()
    mode = (os.getenv("KNOWLEDGE_BACKEND") or str(local.get("KNOWLEDGE_BACKEND") or "auto")).strip().lower()
    if mode not in ("auto", "portal", "weknora"):
        mode = "auto"
    if mode != "auto":
        return mode
    cfg = portal_config()
    if cfg["api_key"] and not key_expired():
        return "portal"
    if cfg["username"] and cfg["password"]:
        return "portal"
    return "weknora"


def backend_reason() -> str:
    """当前后端选择的可读原因，写进回执，避免静默降级。"""

    cfg = portal_config()
    if cfg["api_key"] and not key_expired():
        return "portal:api_key"
    if cfg["username"] and cfg["password"]:
        note = "；PORTAL_API_KEY 已过期，改用账号密码登录" if key_expired() else ""
        return f"portal:password_login{note}"
    if cfg["api_key"] and key_expired():
        return (
            "weknora:portal_key_expired"
            f"（PORTAL_KEY_DEADLINE={key_deadline().isoformat() if key_deadline() else ''}，"
            "且无账号密码可用）"
        )
    return (
        "weknora:no_portal_credential"
        "（缺少 PORTAL_API_KEY，且 PORTAL_USERNAME/PORTAL_PASSWORD 不完整）"
    )


def backend_warning() -> str:
    """降级告警文案；主路可用时返回空串。"""

    if backend_mode() == "portal":
        return ""
    return (
        "知识库主路不可用，已降级到备路 WeKnora；"
        "备路召回一律按空结果处理，不得写成知识库情报或有效来源。"
        f"原因：{backend_reason()}"
    )


_CATEGORY_CACHE: dict[str, Any] = {"at": 0.0, "items": []}
_DOC_IDS_CACHE: dict[str, Any] = {}


def portal_categories(timeout: float | None = None) -> list[dict[str, Any]]:
    """资料领域（分类）与文档数；缓存 10 分钟，用于回执审计与检索范围。"""

    if _CATEGORY_CACHE["items"] and time.time() - float(_CATEGORY_CACHE["at"]) < 600:
        return list(_CATEGORY_CACHE["items"])
    payload = _request("GET", "/api/categories", timeout=float(timeout or 15))
    items = payload.get("items") if isinstance(payload, dict) else payload
    items = [item for item in (items or []) if isinstance(item, dict) and item.get("name")]
    _CATEGORY_CACHE.update({"at": time.time(), "items": items})
    return list(items)


def _category_doc_ids(category_id: str, timeout: float | None = None) -> set[str]:
    """某分类下的文档 ID 集合；按页拉全，缓存 10 分钟。"""

    cached = _DOC_IDS_CACHE.get(category_id)
    if cached and time.time() - float(cached.get("at") or 0) < 600:
        return set(cached.get("ids") or [])
    ids: set[str] = set()
    page = 1
    while page <= 20:
        payload = _request(
            "GET",
            f"/api/documents?category_id={urllib.parse.quote(category_id)}&page={page}&page_size=100",
            timeout=float(timeout or 15),
        )
        items = payload.get("items") or []
        for item in items:
            doc_id = str(item.get("id") or "")
            if doc_id:
                ids.add(doc_id)
        total = int(payload.get("total") or 0)
        if not items or page * 100 >= total:
            break
        page += 1
    _DOC_IDS_CACHE[category_id] = {"at": time.time(), "ids": sorted(ids)}
    return ids


def _resolve_scope(scope_categories: list[str] | None,
                   timeout: float | None = None) -> tuple[set[str], list[str]]:
    """分类名/ID → 允许的文档 ID 集合，返回 (文档 ID, 命中的分类名)。"""

    wanted = [str(item).strip() for item in (scope_categories or []) if str(item).strip()]
    if not wanted:
        return set(), []
    categories = portal_categories(timeout)
    lookup: dict[str, dict[str, Any]] = {}
    for item in categories:
        for key in (str(item.get("id") or ""), str(item.get("name") or ""),
                    str(item.get("slug") or "")):
            if key:
                lookup[key] = item
    allowed: set[str] = set()
    matched: list[str] = []
    for name in wanted:
        item = lookup.get(name)
        if item is None:
            # 允许按子串匹配“政策”“召回”这类短名。
            item = next((row for row in categories
                         if name in str(row.get("name") or "")), None)
        if item is None:
            continue
        matched.append(str(item.get("name") or name))
        allowed |= _category_doc_ids(str(item.get("id") or ""), timeout)
    return allowed, matched


def _login_token(cfg: dict[str, str], timeout: float) -> str:
    """账号密码换 Bearer token；token 缓存在进程内，失败不缓存。"""

    now = time.time()
    if _TOKEN_CACHE.get("token") and float(_TOKEN_CACHE.get("expires_at") or 0) > now:
        return str(_TOKEN_CACHE["token"])
    username, password = cfg.get("username") or "", cfg.get("password") or ""
    if not username or not password:
        raise PortalError("missing_key", "缺少 PORTAL_API_KEY，且 PORTAL_USERNAME/PORTAL_PASSWORD 不完整")
    data = json.dumps({"username": username, "password": password},
                      ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        cfg["base_url"] + "/api/auth/login", data=data, method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raise PortalError("auth", f"门户登录失败 HTTP {exc.code}", http_status=exc.code) from exc
    except (socket.timeout, TimeoutError) as exc:
        raise PortalError("timeout", "门户登录超时") from exc
    except urllib.error.URLError as exc:
        raise PortalError("unreachable", f"门户登录不可达：{exc.reason}") from exc
    token = str((payload or {}).get("access_token") or "")
    if not token:
        raise PortalError("auth", "门户登录响应缺少 access_token")
    _TOKEN_CACHE.update({"token": token, "expires_at": now + 1500})
    return token


def _auth_headers(cfg: dict[str, str], timeout: float) -> dict[str, str]:
    if cfg["api_key"]:
        return {"X-API-Key": cfg["api_key"], "Content-Type": "application/json"}
    token = _login_token(cfg, timeout)
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _request(method: str, path: str, *, body: dict[str, Any] | None = None,
             timeout: float = 15.0) -> dict[str, Any]:
    cfg = portal_config()
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        cfg["base_url"] + path, data=data, method=method,
        headers=_auth_headers(cfg, timeout),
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
                  intent_query: str | None = None, timeout: float | None = None,
                  scope_categories: list[str] | None = None) -> dict[str, Any]:
    """门户找资料；返回与 WeKnora 相同的四态与强/弱分档。

    ``scope_categories`` 按资料领域（分类名或 ID）限定检索范围。门户检索接口
    本身只接受 query/limit（2026-12-06 实测其余参数被忽略），因此这里先取该
    分类下的文档 ID，再对门户返回结果做范围过滤；未指定时不限范围。
    """

    started = time.time()
    cfg = portal_config()
    intent = intent_query or query
    base: dict[str, Any] = {
        "backend": "portal",
        "store": "portal",
        "backend_reason": backend_reason(),
        "query": query,
        "intent_query": intent,
        "retry": bool(intent_query and intent_query != query),
        "limit_notice": "本工具单次最多 10 条（门户上限 50），非全量",
        "limitations": "可给逐字片段与 document/chunk 标识；页码按需查询，PDF 可定位、DOCX 等常无可靠页码",
        "elapsed_ms": 0,
        "error_type": "",
    }
    scope: dict[str, Any] = {"requested": list(scope_categories or []), "applied": False}
    try:
        wanted_limit = max(1, min(int(limit or MAX_RESULTS), MAX_RESULTS))
        allowed_ids: set[str] = set()
        if scope_categories:
            allowed_ids, matched = _resolve_scope(scope_categories, timeout)
            scope.update({
                "applied": bool(allowed_ids), "categories": matched,
                "document_count": len(allowed_ids),
            })
        # 指定范围时多取一些再由文档 ID 过滤，避免范围外的前 10 条把范围内证据挤掉。
        request_limit = 50 if scope.get("applied") else wanted_limit
        payload = _request(
            "POST", "/api/search/knowledge",
            body={"query": query, "limit": request_limit},
            timeout=float(timeout or cfg["timeout"] or 15),
        )
        raw_items = payload.get("items") or []
        if not isinstance(raw_items, list):
            raise PortalError("parse", "检索结果 items 不是数组")
        if allowed_ids:
            raw_items = [item for item in raw_items
                         if str((item or {}).get("document_id") or "") in allowed_ids]
        items = _normalize(raw_items, intent)[:wanted_limit]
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
            "scope": scope,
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
            "scope": scope,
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
