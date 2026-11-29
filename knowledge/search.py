"""知识库只读检索入口：PostgreSQL（knowledge schema）优先，文件存储回退。"""
from __future__ import annotations

from typing import Any

from knowledge.db import KnowledgeDB
from knowledge.paths import DB_BLOCKER
from knowledge.store import KnowledgeStore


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
    own_db = db is None
    db = db or KnowledgeDB()
    db_error = ""
    try:
        if db.available:
            try:
                items = db.search(query, brand=brand, model=model, tag=tag, days=days, limit=limit)
                stats = db.stats()
                return {
                    "status": "success",
                    "store": "postgres",
                    "db_status": "ok",
                    "db_error": "",
                    "total_documents": stats["total"],
                    "count": len(items),
                    "items": items,
                }
            except Exception as exc:  # noqa: BLE001 - 查询失败回退文件并显式标注
                db_error = f"{type(exc).__name__}: {exc}"[:300]
        else:
            db_error = db.error
    finally:
        if own_db:
            db.close()

    store = KnowledgeStore()
    items = store.search(query, brand=brand, model=model, tag=tag, days=days, limit=limit)
    stats = store.stats()
    return {
        "status": "success",
        "store": "file",
        "db_status": "blocked",
        "db_blocker": DB_BLOCKER,
        "db_error": db_error,
        "total_documents": stats["total"],
        "count": len(items),
        "items": items,
    }


def knowledge_status(db: KnowledgeDB | None = None) -> dict[str, Any]:
    own_db = db is None
    db = db or KnowledgeDB()
    db_error = ""
    try:
        if db.available:
            try:
                return {
                    "status": "success",
                    "store": "postgres",
                    "db_status": "ok",
                    "db_error": "",
                    **db.stats(),
                }
            except Exception as exc:  # noqa: BLE001
                db_error = f"{type(exc).__name__}: {exc}"[:300]
        else:
            db_error = db.error
    finally:
        if own_db:
            db.close()
    return {
        "status": "success",
        "store": "file",
        "db_status": "blocked",
        "db_blocker": DB_BLOCKER,
        "db_error": db_error,
        **KnowledgeStore().stats(),
    }
