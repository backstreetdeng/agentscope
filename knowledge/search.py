"""知识库只读检索入口（已停用）。

2026-12-01 决策：自建 `knowledge` schema 退化，知识库迁至 WeKnora。
本模块函数保留签名以免调用方崩溃，但只返回显式的弃用状态，不再读库/读文件。
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # 仅为保留类型签名；运行时不导入已弃用的存储实现
    from knowledge.db import KnowledgeDB

DEPRECATED_SINCE = "2026-12-01"
DEPRECATION_MESSAGE = "该知识库已弃用，请走 WeKnora"
REPLACEMENT = "WeKnora"


def _deprecated_payload() -> dict[str, Any]:
    return {
        "status": "deprecated",
        "deprecated": True,
        "deprecated_since": DEPRECATED_SINCE,
        "message": DEPRECATION_MESSAGE,
        "replacement": REPLACEMENT,
        "store": "deprecated",
        "db_status": "deprecated",
        "result_status": "deprecated",
        "db_error": "",
        "total_documents": 0,
        "count": 0,
        "items": [],
    }


def search_knowledge(
    query: str = "",
    *,
    brand: str = "",
    model: str = "",
    tag: str = "",
    days: int = 180,
    limit: int = 10,
    db: KnowledgeDB | None = None,
) -> dict[str, Any]:
    """已停用：调用方仍可安全调用，返回 status=deprecated 与替代源 WeKnora。"""
    return _deprecated_payload()


def knowledge_status(db: KnowledgeDB | None = None) -> dict[str, Any]:
    """已停用：返回状态同 search_knowledge，避免被误判为“空库/可用”。"""
    return _deprecated_payload()
