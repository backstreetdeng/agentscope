"""DeepSeek Search / Fetch 官方 API 的最小客户端。

FastAPI 封装 ``fastapi_search.py`` 依赖本模块的 ``DeepSeekSearchClient`` 与
``DeepSeekSearchError``；原交付包未附带本文件，这里按 DeepSeek 官方文档
（https://api-docs.deepseek.com/zh-cn/guides/search/）补齐，接口与封装保持一致：

- ``search(query, count, need_content, ori_question, localization) -> list[dict]``
- ``fetch(url) -> {"title": str, "content": str}``
- ``balance() -> dict``

官方端点：
- ``POST https://api.deepseek.com/v1/tools/search``
- ``POST https://api.deepseek.com/v1/tools/fetch``
- ``GET  https://api.deepseek.com/user/balance``

计费：成功且产生结果才计费；失败、空结果、超时不计费。客户端只负责发出请求，
是否计费以官方响应为准，本模块不做本地扣费。
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_TIMEOUT = 60
DEFAULT_MAX_RETRIES = 2
# 官方文档：408/429/5xx 可等待后重试；其它 4xx 不重试。
RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


class DeepSeekSearchError(RuntimeError):
    """DeepSeek Search / Fetch 调用失败。"""


class DeepSeekSearchClient:
    def __init__(
        self,
        api_key: str,
        base_url: str | None = None,
        timeout: int = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> None:
        self.api_key = str(api_key or "").strip()
        if not self.api_key:
            raise DeepSeekSearchError("DEEPSEEK_API_KEY 未配置")
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = max(5, int(timeout))
        self.max_retries = max(0, int(max_retries))

    # ---------- 底层请求 ----------
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _request(self, request: urllib.request.Request) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    raw = response.read(4 * 1024 * 1024)
                try:
                    payload = json.loads(raw.decode("utf-8", errors="replace"))
                except ValueError as exc:
                    raise DeepSeekSearchError(f"返回非 JSON：{exc}") from exc
                if not isinstance(payload, dict):
                    raise DeepSeekSearchError("返回结构不是 JSON 对象")
                return payload
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    detail = exc.read(8192).decode("utf-8", errors="replace")
                except Exception:  # noqa: BLE001 - 读取错误体失败不影响主判断
                    detail = ""
                message = _error_message(detail) or str(exc.reason)
                last_error = DeepSeekSearchError(f"HTTP {exc.code}: {message}")
                if exc.code in RETRYABLE_STATUS and attempt < self.max_retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise last_error from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = DeepSeekSearchError(f"{type(exc).__name__}: {exc}")
                if attempt < self.max_retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise last_error from exc
        raise last_error or DeepSeekSearchError("未知错误")

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=self._headers(),
            method="POST",
        )
        return self._request(request)

    # ---------- 对外接口 ----------
    def search(
        self,
        query: str,
        count: int = 10,
        need_content: bool = False,
        ori_question: str | None = None,
        localization: str = "",
    ) -> list[dict[str, Any]]:
        query = str(query or "").strip()
        if not 1 <= len(query) <= 128:
            raise DeepSeekSearchError("query 必须为 1~128 个字符")
        payload: dict[str, Any] = {
            "query": query,
            "count": max(1, min(int(count or 10), 50)),
            "need_content": bool(need_content),
            "localization": str(localization or ""),
        }
        if ori_question:
            payload["ori_question"] = str(ori_question)[:128]
        response = self._post("/v1/tools/search", payload)
        results = response.get("results")
        if results is None:
            return []
        if not isinstance(results, list):
            raise DeepSeekSearchError("results 字段不是数组")
        return [row for row in results if isinstance(row, dict)]

    def fetch(self, url: str) -> dict[str, Any]:
        url = str(url or "").strip()
        if not url.startswith(("http://", "https://")) or len(url) > 8192:
            raise DeepSeekSearchError("url 必须是长度不超过 8192 的 http/https 地址")
        response = self._post("/v1/tools/fetch", {"url": url})
        return {
            "title": str(response.get("title") or ""),
            "content": str(response.get("content") or ""),
        }

    def balance(self) -> dict[str, Any]:
        request = urllib.request.Request(
            self.base_url + "/user/balance",
            headers=self._headers(),
            method="GET",
        )
        return self._request(request)


def _error_message(raw: str) -> str:
    """从 OpenAI 兼容错误体中取出可读 message。"""
    text = (raw or "").strip()
    if not text:
        return ""
    try:
        payload = json.loads(text)
    except ValueError:
        return text[:500]
    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or text)[:500]
    return text[:500]
