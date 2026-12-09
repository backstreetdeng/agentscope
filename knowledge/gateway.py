"""知识门户检索网关（本机 FastAPI 服务）。

用途：上层 agent 不直接持有门户凭据，也不各自实现登录/重登逻辑，
统一调用本服务；本服务复用 ``knowledge.portal`` 的账号密码登录
（``PORTAL_USERNAME/PORTAL_PASSWORD``）与当前门户检索接口，不依赖
``PORTAL_API_KEY``。

接口：
- ``GET  /health``   门户连通性与后端状态
- ``POST /kb/search`` ``{query, domain?, limit?}`` 检索知识门户
- ``POST /kb/fetch``  ``{document_id, chunk_id, external_document_id?}`` 取正文片段

会话过期（门户返回 401/403）时自动清除进程内 token 并重登一次；
仍失败则返回带 ``error_type`` 的明确错误，不静默返回空。

启动（项目根目录）：
    ..\\Scripts\\python.exe -m knowledge.gateway --port 18982
或：
    ..\\Scripts\\python.exe -m uvicorn knowledge.gateway:app --host 127.0.0.1 --port 18982
"""
from __future__ import annotations

import argparse
import json
import logging
import threading
import time
import urllib.parse
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from knowledge import portal

LOG = logging.getLogger("knowledge.gateway")
MAX_LIMIT = 50  # 门户检索接口单次上限
DOMAIN_CACHE_TTL = 600.0
_RELOGIN_LOCK = threading.Lock()

app = FastAPI(title="知识门户检索网关", version="1.0")


class GatewayError(RuntimeError):
    def __init__(self, kind: str, message: str, http_status: int = 502) -> None:
        super().__init__(message)
        self.kind = kind
        self.http_status = http_status


class SearchRequest(BaseModel):
    query: str = ""
    domain: str | None = Field(default=None, description="资料领域名称/ID/slug，如 政策标准、质量召回")
    limit: int = Field(default=10, ge=1, le=MAX_LIMIT)


class FetchRequest(BaseModel):
    document_id: str = ""
    chunk_id: str = ""
    external_document_id: str | None = Field(default=None, description="可选，缺省时由文档 id 自动解析")


_KIND_STATUS = {
    "auth": 502,
    "timeout": 504,
    "unreachable": 502,
    "http": 502,
    "parse": 502,
}
_DOMAIN_MAP: dict[str, Any] = {"at": 0.0, "map": {}}


@app.exception_handler(GatewayError)
def _gateway_error_handler(_: Request, exc: GatewayError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.http_status,
        content={"ok": False, "error_type": exc.kind, "message": str(exc)},
    )


@app.exception_handler(RequestValidationError)
def _validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    detail = "; ".join(
        f"{'.'.join(str(part) for part in err.get('loc') or [])}: {err.get('msg')}"
        for err in exc.errors()
    )
    return JSONResponse(
        status_code=422,
        content={"ok": False, "error_type": "invalid_argument", "message": detail[:500]},
    )


def _to_gateway_error(exc: portal.PortalError) -> GatewayError:
    if exc.kind == "http" and exc.http_status == 404:
        return GatewayError("not_found", str(exc), 404)
    return GatewayError(exc.kind, str(exc), _KIND_STATUS.get(exc.kind, 502))


def _reset_token() -> None:
    portal._TOKEN_CACHE.update({"token": "", "expires_at": 0.0})


def _call(fn, *, allow_relogin: bool = True):
    """执行门户调用；鉴权失败且具备账号密码时清 token 重登一次。"""

    try:
        return fn()
    except portal.PortalError as exc:
        cfg = portal.portal_config()
        has_password = bool(cfg["username"] and cfg["password"])
        if allow_relogin and exc.kind == "auth" and has_password:
            with _RELOGIN_LOCK:
                LOG.warning("门户会话失效（%s），清除 token 后重登一次", exc)
                _reset_token()
                try:
                    return fn()
                except portal.PortalError as retry_exc:
                    raise _to_gateway_error(retry_exc) from retry_exc
        raise _to_gateway_error(exc) from exc


def _canonical_domain(name: str) -> dict[str, Any]:
    """资料领域名/ID/slug → 分类对象；找不到时报错而不是静默全库检索。"""

    wanted = name.strip()
    categories = _call(lambda: portal.portal_categories())
    for item in categories:
        if wanted in (str(item.get("id") or ""), str(item.get("name") or ""),
                      str(item.get("slug") or "")):
            return item
    for item in categories:
        if wanted and wanted in str(item.get("name") or ""):
            return item
    available = "、".join(str(item.get("name") or "") for item in categories if item.get("name"))
    raise GatewayError("unknown_domain", f"资料领域不存在：{name}；可选：{available}", 400)


def _domain_map() -> dict[str, str]:
    """文档 ID → 资料领域名；缓存 10 分钟，与分类/文档列表缓存同周期。"""

    now = time.time()
    if _DOMAIN_MAP["map"] and now - float(_DOMAIN_MAP["at"]) < DOMAIN_CACHE_TTL:
        return dict(_DOMAIN_MAP["map"])
    mapping: dict[str, str] = {}
    for item in _call(lambda: portal.portal_categories()):
        category_id = str(item.get("id") or "")
        category_name = str(item.get("name") or "")
        if not category_id or not category_name:
            continue
        doc_ids = _call(lambda cid=category_id: portal._category_doc_ids(cid))
        for doc_id in doc_ids:
            mapping.setdefault(doc_id, category_name)
    _DOMAIN_MAP.update({"at": now, "map": mapping})
    return dict(mapping)


def _do_search(req: SearchRequest) -> dict[str, Any]:
    started = time.time()
    query = req.query.strip()
    if not query:
        raise GatewayError("invalid_argument", "query 不能为空", 400)

    domain_name = ""
    allowed_ids: set[str] | None = None
    if req.domain and req.domain.strip():
        category = _canonical_domain(req.domain)
        domain_name = str(category.get("name") or "")
        allowed_ids = _call(lambda: portal._category_doc_ids(str(category.get("id") or "")))

    request_limit = MAX_LIMIT if allowed_ids is not None else req.limit
    payload = _call(lambda: portal._request(
        "POST", "/api/search/knowledge",
        body={"query": query, "limit": request_limit},
        timeout=float(portal.portal_config()["timeout"] or 15),
    ))
    raw_items = payload.get("items") or []
    if not isinstance(raw_items, list):
        raise GatewayError("parse", "门户检索结果 items 不是数组", 502)

    items = portal._normalize(raw_items, query)
    if allowed_ids is not None:
        items = [item for item in items if item["document_id"] in allowed_ids]
        for item in items:
            item["domain"] = domain_name
    else:
        mapping = _domain_map()
        for item in items:
            item["domain"] = mapping.get(item["document_id"], "")
    items = items[: req.limit]

    strong = sum(1 for item in items if item.get("relevance") == "strong")
    return {
        "ok": True,
        "query": query,
        "domain": domain_name or None,
        "count": len(items),
        "strong_count": strong,
        "weak_count": len(items) - strong,
        "weak_only": bool(items) and strong == 0,
        "limit": req.limit,
        "limit_notice": f"单次最多 {MAX_LIMIT} 条（门户上限），非全量",
        "engine": str(payload.get("engine") or ""),
        "backend_reason": portal.backend_reason(),
        "elapsed_ms": int((time.time() - started) * 1000),
        "items": [
            {
                "title": item.get("title") or "",
                "snippet": item.get("snippet") or "",
                "document_id": item.get("document_id") or "",
                "chunk_id": item.get("chunk_id") or "",
                "external_document_id": item.get("external_document_id") or "",
                "domain": item.get("domain") or "",
                "relevance": item.get("relevance") or "",
                "relevance_reason": item.get("relevance_reason") or "",
                "score": item.get("score"),
                "rerank_score": item.get("rerank_score"),
                "filename": item.get("filename") or "",
                "url": item.get("url") or "",
                "matched_terms": item.get("matched_terms") or [],
            }
            for item in items
        ],
        "warnings": payload.get("warnings") or [],
    }


def _do_fetch(req: FetchRequest) -> dict[str, Any]:
    document_id = req.document_id.strip()
    chunk_id = req.chunk_id.strip()
    if not document_id or not chunk_id:
        raise GatewayError("invalid_argument", "document_id 与 chunk_id 均不能为空", 400)

    timeout = float(portal.portal_config()["timeout"] or 15)
    meta: dict[str, Any] = {}
    try:
        meta = _call(lambda: portal._request(
            "GET", f"/api/documents/{urllib.parse.quote(document_id)}", timeout=timeout,
        ))
    except GatewayError as exc:
        if exc.kind == "not_found":
            raise
        # 文档详情失败不阻断：调用方已给 external_document_id 时仍可取片段。
        LOG.warning("文档详情查询失败（%s），继续尝试取片段", exc)

    external_id = (req.external_document_id or "").strip()
    if not external_id:
        external_id = str(((meta.get("engine_mapping") or {}).get("external_document_id")) or "")
    if not external_id:
        raise GatewayError(
            "not_found",
            "无法解析该文档的 external_document_id；请确认 document_id 正确，或显式传入该字段",
            404,
        )

    path = (
        f"/api/search/documents/{urllib.parse.quote(document_id)}"
        f"/chunks/{urllib.parse.quote(chunk_id)}"
        f"?external_document_id={urllib.parse.quote(external_id)}"
    )
    payload = _call(lambda: portal._request("GET", path, timeout=timeout))
    matched = payload.get("matched")
    if not isinstance(matched, dict):
        raise GatewayError("chunk_not_found", "门户未返回该 chunk，请核对 chunk_id", 404)

    content = str(matched.get("content") or "")
    category = meta.get("category")
    domain = str(category.get("name") or "") if isinstance(category, dict) else ""
    warnings = list(payload.get("warnings") or [])
    if not content:
        warnings.append("empty_content：门户返回的正文片段为空")

    return {
        "ok": True,
        "document_id": document_id,
        "chunk_id": chunk_id,
        "external_document_id": external_id,
        "title": str(meta.get("title") or ""),
        "domain": domain,
        "content": content,
        "page_number": payload.get("page_number"),
        "page_notice": str(payload.get("page_notice") or ""),
        "warnings": warnings,
    }


@app.get("/health")
def health() -> dict[str, Any]:
    cfg = portal.portal_config()
    result: dict[str, Any] = {
        "ok": True,
        "backend": portal.backend_mode(),
        "backend_reason": portal.backend_reason(),
        "base_url": cfg["base_url"],
        "has_api_key": bool(cfg["api_key"]),
        "has_password": bool(cfg["username"] and cfg["password"]),
    }
    try:
        payload = _call(lambda: portal._request("GET", "/api/categories", timeout=5), allow_relogin=True)
        items = payload.get("items") if isinstance(payload, dict) else payload
        result["portal_reachable"] = True
        result["category_count"] = len(items or [])
    except (GatewayError, Exception) as exc:  # noqa: BLE001 - 健康检查必须返回而不是抛出
        result.update({
            "ok": False,
            "portal_reachable": False,
            "error_type": getattr(exc, "kind", type(exc).__name__),
            "message": str(exc)[:300],
        })
    return result


@app.post("/kb/search")
def kb_search(req: SearchRequest) -> dict[str, Any]:
    return _do_search(req)


@app.post("/kb/fetch")
def kb_fetch(req: FetchRequest) -> dict[str, Any]:
    return _do_fetch(req)


def main() -> None:
    parser = argparse.ArgumentParser(description="知识门户检索网关")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18982)
    parser.add_argument("--log-level", default="info")
    args = parser.parse_args()
    logging.basicConfig(level=args.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s %(message)s")

    import uvicorn

    uvicorn.run("knowledge.gateway:app", host=args.host, port=args.port, log_level=args.log_level)


if __name__ == "__main__":
    main()
