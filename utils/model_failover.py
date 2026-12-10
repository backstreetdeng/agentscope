"""API678 主备密钥：预检、余额/额度失败切换与脱敏留痕。

约束：
- 只在内存中读取 ``API678_KEY`` / ``API678_KEY_SUB``，不落盘、不打印完整密钥；
- 事件与 job 元数据只写尾号 4 位 + 哈希前缀，禁止写完整 key；
- 只在「余额不足/额度耗尽/402/配额」类错误时切换，且整轮只切一次。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

import httpx
from agentscope.credential import OpenAICredential
from agentscope.model import OpenAIChatModel

_QUOTA_TOKENS = (
    "余额不足", "额度耗尽", "额度不足", "余额", "欠费", "配额", "quota",
    "insufficient", "credit", "billing", "payment required", "402",
    "exceeded your current quota",
)


def key_id(key: str | None) -> str:
    """脱敏标识：尾号 4 位 + sha256 前 8 位。"""

    text = str(key or "")
    if not text:
        return ""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    return f"{text[-4:]}-{digest}"


def is_quota_error(exc: BaseException) -> bool:
    """判断异常是否属于余额/额度/配额类，只有这类才允许切备 key。"""

    status = getattr(exc, "status_code", None)
    if status == 402:
        return True
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(token.lower() in text for token in _QUOTA_TOKENS)


def _event_dir() -> Path:
    override = os.getenv("MODEL_KEY_EVENT_DIR")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[1] / "runtime" / "model-key-events"


def record_key_event(event: dict[str, Any]) -> None:
    """追加一条脱敏事件；写失败不阻断业务。"""

    payload = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **event}
    try:
        directory = _event_dir()
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{time.strftime('%Y%m%d')}.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except OSError:
        pass


def sub_key_env(provider: dict[str, Any]) -> str:
    return str(provider.get("api_key_env_sub") or "").strip()


def load_keys(provider: dict[str, Any]) -> tuple[str, str]:
    """返回 (主 key, 备 key)；任一未配置返回空串。"""

    main = os.getenv(str(provider.get("api_key_env") or "")) or ""
    env_sub = sub_key_env(provider)
    sub = os.getenv(env_sub) if env_sub else ""
    return main, (sub or "")


def _minimal_request(provider: dict[str, Any], key: str, timeout: float) -> None:
    base_url = str(provider.get("base_url") or "").rstrip("/")
    response = httpx.post(
        f"{base_url}/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={
            "model": str(provider.get("model") or ""),
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 1,
            "stream": False,
        },
        timeout=timeout,
    )
    response.raise_for_status()


def preflight_provider(provider: dict[str, Any], timeout: float = 20.0) -> dict[str, Any]:
    """任务启动前的轻量预检：主 key 不可用且属于余额类时才切备 key。

    返回 ``{"ok", "key_role", "key_id", "switched", "error"}``；两个 key 都
    不可用时 ``ok=False``，调用方不得启动任务。
    """

    main, sub = load_keys(provider)
    attempts: list[tuple[str, str]] = [("main", main)]
    if sub:
        attempts.append(("sub", sub))
    last_error = ""
    for index, (role, key) in enumerate(attempts):
        if not key:
            last_error = f"未配置 {provider.get('api_key_env') if role == 'main' else sub_key_env(provider)}"
            continue
        try:
            _minimal_request(provider, key, timeout)
        except Exception as exc:  # noqa: BLE001 - 预检失败需要按类型决定是否切 key
            last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
            record_key_event({
                "event": "preflight_failed", "key_role": role,
                "key_id": key_id(key), "reason": last_error,
            })
            if role == "main" and is_quota_error(exc) and sub:
                continue
            break
        result = {
            "ok": True, "key_role": role, "key_id": key_id(key),
            "switched": index > 0, "error": "",
        }
        # 预检即切备 key：本轮模型构建直接以备 key 为主。
        if role == "sub":
            os.environ["API678_KEY_PREFERRED"] = "sub"
        else:
            os.environ.pop("API678_KEY_PREFERRED", None)
        record_key_event({
            "event": "preflight_ok", "key_role": role,
            "key_id": result["key_id"], "switched": result["switched"],
        })
        return result
    return {"ok": False, "key_role": "", "key_id": "", "switched": False, "error": last_error}


class FailoverOpenAIChatModel(OpenAIChatModel):
    """主 key 遇余额/额度错误时切换到备 key 重试一次（仅一次）。"""

    def __init__(self, *, fallback_credential: OpenAICredential | None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._fallback_credential = fallback_credential
        self._switched = False

    def _current_key_id(self) -> str:
        return key_id(self.credential.api_key.get_secret_value())

    async def __call__(self, messages, tools=None, tool_choice=None, **kwargs):
        try:
            return await super().__call__(
                messages, tools=tools, tool_choice=tool_choice, **kwargs,
            )
        except Exception as exc:  # noqa: BLE001 - 只对余额类错误切换
            if self._switched or self._fallback_credential is None or not is_quota_error(exc):
                raise
            from_id = self._current_key_id()
            self.credential = self._fallback_credential
            self._switched = True
            record_key_event({
                "event": "switch", "key_from": from_id,
                "key_to": self._current_key_id(), "reason": str(exc)[:200],
                "result": "retrying",
            })
            try:
                return await super().__call__(
                    messages, tools=tools, tool_choice=tool_choice, **kwargs,
                )
            except Exception as second:  # noqa: BLE001
                record_key_event({
                    "event": "switch_failed", "key_from": from_id,
                    "key_to": self._current_key_id(),
                    "reason": str(second)[:200], "result": "failed",
                })
                raise RuntimeError(
                    "主/备 API678 key 均不可用："
                    f"{type(second).__name__}: {str(second)[:200]}"
                ) from second
