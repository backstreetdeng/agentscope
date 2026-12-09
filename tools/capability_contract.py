"""统一能力契约：回执格式、错误类型与 tier 定义。

所有注册表工具都必须返回同一层回执（receipt），至少包含：
``tool / source / source_type / fetched_at / location / tier / status / row_count / as_of``。
失败必须抛 ``CapabilityError``（带 ``error_type``），不得静默返回空列表或空字典。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

CONTRACT_VERSION = "v1"

# 数据源层级沿用竞品/预测链路既定口径：P0=结构化权威源，P1=可用补充源，P2=线索源。
TIER_LABELS = {
    "P0": "结构化权威源（库表/官方台账/官方公告）",
    "P1": "可复核补充源（连接器/MCP/知识库）",
    "P2": "线索源（联网/媒体/社媒聚合）",
}

# 错误类型固定枚举，禁止把失败伪装成 empty。
ERROR_TYPES = {
    "invalid_input": "入参不合法",
    "not_configured": "缺少地址或凭据",
    "auth": "鉴权失败",
    "unreachable": "端点不可达",
    "timeout": "调用超时",
    "http_error": "上游返回非 2xx",
    "parse_error": "返回结构无法解析",
    "upstream_error": "上游明确报错",
    "not_found": "目标数据不存在",
    "unsupported": "当前能力不支持该操作",
}


def now_iso() -> str:
    try:
        return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
    except Exception:  # noqa: BLE001 - 时区数据缺失时退回本地时间
        return datetime.now().isoformat(timespec="seconds")


class CapabilityError(RuntimeError):
    """统一能力错误；``error_type`` 只能取 ERROR_TYPES 的键。"""

    def __init__(
        self,
        error_type: str,
        message: str,
        *,
        source: str = "",
        location: str = "",
        tier: str = "",
        cause: BaseException | None = None,
    ) -> None:
        if error_type not in ERROR_TYPES:
            error_type = "upstream_error"
        super().__init__(message)
        self.error_type = error_type
        self.source = source
        self.location = location
        self.tier = tier
        self.cause = cause

    def as_dict(self) -> dict[str, Any]:
        return {
            "error_type": self.error_type,
            "message": str(self),
            "source": self.source,
            "location": self.location,
            "tier": self.tier,
        }


def _receipt_id(tool: str, source: str, location: str) -> str:
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    digest = hashlib.sha1(f"{tool}|{source}|{location}|{now_iso()}".encode("utf-8")).hexdigest()[:8].upper()
    return f"RCPT-CAP-{stamp}-{digest}"


def build_receipt(
    *,
    tool: str,
    tier: str,
    source: str,
    source_type: str,
    location: str = "",
    status: str = "ok",
    row_count: int = 0,
    as_of: str = "",
    error_type: str = "",
    error: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """生成标准回执。``status`` 取 ok / empty / error / unsupported。"""
    receipt = {
        "receipt_id": _receipt_id(tool, source, location),
        "contract_version": CONTRACT_VERSION,
        "tool": tool,
        "tier": tier,
        "source": source,
        "source_type": source_type,
        "location": location,
        "fetched_at": now_iso(),
        "status": status,
        "row_count": int(row_count),
        "as_of": as_of,
        "error_type": error_type,
        "error": error[:300],
    }
    if extra:
        receipt.update({k: v for k, v in extra.items() if k not in receipt})
    return receipt


def json_text(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)
