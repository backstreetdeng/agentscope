"""知识门户检索网关客户端（供上层 agent 调用）。

调用本机 ``knowledge.gateway`` 服务，不直接接触门户凭据。
服务地址默认 ``http://127.0.0.1:18982``，可用 ``PORTAL_GATEWAY_URL`` 覆盖。

用法：
    from knowledge.gateway_client import PortalGatewayClient

    client = PortalGatewayClient()
    hits = client.search("新能源车购置税政策", domain="政策标准", limit=5)
    chunk = client.fetch(hits["items"][0]["document_id"], hits["items"][0]["chunk_id"])

失败抛 ``PortalGatewayError``（带 ``kind``），不静默返回空。
"""
from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.request
from typing import Any

DEFAULT_BASE_URL = "http://127.0.0.1:18982"
DEFAULT_TIMEOUT = 60.0


class PortalGatewayError(RuntimeError):
    def __init__(self, kind: str, message: str, http_status: int = 0) -> None:
        super().__init__(message)
        self.kind = kind
        self.http_status = http_status


class PortalGatewayClient:
    def __init__(self, base_url: str | None = None, timeout: float = DEFAULT_TIMEOUT) -> None:
        self.base_url = (base_url or os.getenv("PORTAL_GATEWAY_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + path, data=data, method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            kind, message = "http", f"HTTP {exc.code}"
            try:
                payload = json.loads(exc.read().decode("utf-8", "replace"))
                kind = str(payload.get("error_type") or kind)
                message = str(payload.get("message") or message)
            except Exception:  # noqa: BLE001
                pass
            raise PortalGatewayError(kind, message, exc.code) from exc
        except (socket.timeout, TimeoutError) as exc:
            raise PortalGatewayError("gateway_timeout", f"网关超时（{self.timeout}s）") from exc
        except urllib.error.URLError as exc:
            raise PortalGatewayError("gateway_unreachable", f"网关不可达：{exc.reason}") from exc

    def search(self, query: str, domain: str | None = None, limit: int = 10) -> dict[str, Any]:
        """检索知识门户；返回 count/items（标题、摘要、文档 id、chunk id、来源领域、相关度）。"""

        body: dict[str, Any] = {"query": query, "limit": limit}
        if domain:
            body["domain"] = domain
        return self._post("/kb/search", body)

    def fetch(self, document_id: str, chunk_id: str,
              external_document_id: str | None = None) -> dict[str, Any]:
        """按文档 id + chunk id 取正文片段；external_document_id 可省略。"""

        body: dict[str, Any] = {"document_id": document_id, "chunk_id": chunk_id}
        if external_document_id:
            body["external_document_id"] = external_document_id
        return self._post("/kb/fetch", body)


_DEFAULT_CLIENT: PortalGatewayClient | None = None


def default_client() -> PortalGatewayClient:
    global _DEFAULT_CLIENT
    if _DEFAULT_CLIENT is None:
        _DEFAULT_CLIENT = PortalGatewayClient()
    return _DEFAULT_CLIENT


def search(query: str, domain: str | None = None, limit: int = 10) -> dict[str, Any]:
    return default_client().search(query, domain=domain, limit=limit)


def fetch(document_id: str, chunk_id: str,
          external_document_id: str | None = None) -> dict[str, Any]:
    return default_client().fetch(document_id, chunk_id, external_document_id)
