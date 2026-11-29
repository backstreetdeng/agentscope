"""事件源：款型配置新增批次 + 知识库上市/发布事件。"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from automation.state import now_iso

LAUNCH_WORDS = ("上市", "发布", "预售", "改款", "新款", "首发", "亮相", "开启预订")


def scan_miit_events(since_days: int = 7, limit: int = 20) -> dict[str, Any]:
    """按 create_time 增量扫描款型配置新增（只读）。"""

    events: list[dict[str, Any]] = []
    errors: list[str] = []
    try:
        import psycopg2

        from tools.miit_tools import _load_env

        cfg = _load_env()
        conn = psycopg2.connect(
            host=cfg.get("NEW_CAR_PG_HOST", "192.168.3.146"),
            port=int(cfg.get("NEW_CAR_PG_PORT", "5432")),
            dbname=cfg.get("NEW_CAR_PG_DATABASE", "vectordb"),
            user=cfg.get("NEW_CAR_PG_USER", ""),
            password=cfg.get("NEW_CAR_PG_PASSWORD", ""),
            connect_timeout=8,
        )
        try:
            with conn.cursor() as cur:
                since = datetime.now() - timedelta(days=max(1, since_days))
                cur.execute(
                    'SELECT model_name, min(create_time) AS first_seen, '
                    'max(create_time) AS last_seen, count(*) AS n '
                    'FROM "miit".ods_pz_base_info WHERE create_time >= %s '
                    'GROUP BY model_name ORDER BY last_seen DESC, n DESC LIMIT %s',
                    (since, max(1, min(limit, 50))),
                )
                rows = cur.fetchall()
        finally:
            conn.close()
        for model_name, first_seen, last_seen, count in rows:
            model = str(model_name or "").strip()
            if not model:
                continue
            day = (last_seen or first_seen or datetime.now()).strftime("%Y-%m-%d")
            spec_count = int(count)
            # 款型数异常多通常是批量导入/补录，不是单次新车公告，转人工确认。
            confidence = "high" if spec_count <= 12 else "low"
            suffix = "（款型数偏多，疑似批量导入，待人工确认）" if confidence == "low" else ""
            events.append(
                {
                    "event_id": f"miit:{model}:{day}",
                    "type": "miit_new_model",
                    "title": f"款型配置新增：{model}（{spec_count} 个款型）{suffix}",
                    "target_model": model,
                    "brand": "",
                    "confidence": confidence,
                    "detected_at": now_iso(),
                    "source": "miit",
                    "evidence": [
                        {
                            "name": "款型配置信息库（miit schema）",
                            "url": "",
                            "published_at": day,
                        },
                    ],
                    "payload": {
                        "model_name": model,
                        "spec_count": spec_count,
                        "first_seen": first_seen.isoformat() if first_seen else "",
                        "last_seen": last_seen.isoformat() if last_seen else "",
                    },
                },
            )
    except Exception as exc:  # noqa: BLE001 - 事件源失败写台账，不中断其他源
        errors.append(f"miit 扫描失败：{type(exc).__name__}: {exc}"[:300])
    return {"events": events, "errors": errors}


def scan_knowledge_events(
    since_days: int = 3,
    limit: int = 10,
    store: Any = None,
) -> dict[str, Any]:
    """扫描知识库中的上市/发布类文章，转为对标任务事件。"""

    errors: list[str] = []
    events: list[dict[str, Any]] = []
    try:
        if store is not None:
            docs = store.docs
        else:
            from knowledge.db import KnowledgeDB

            db = KnowledgeDB()
            if db.available:
                try:
                    docs = db.search("", days=max(1, since_days), limit=50)
                finally:
                    db.close()
            else:
                from knowledge.store import KnowledgeStore

                docs = KnowledgeStore().docs
        cutoff = datetime.now().astimezone() - timedelta(days=max(1, since_days))
        for doc in docs:
            title = str(doc.get("title") or "")
            if not any(word in title for word in LAUNCH_WORDS):
                continue
            published = str(doc.get("published_at") or "")
            if published:
                try:
                    value = datetime.fromisoformat(published)
                    if value.tzinfo is None:  # 文件存储为 naive；DB 为带时区
                        value = value.replace(tzinfo=cutoff.tzinfo)
                    if value < cutoff:
                        continue
                except ValueError:
                    pass
            models = [str(item) for item in doc.get("models") or [] if item]
            brands = [str(item) for item in doc.get("brands") or [] if item]
            target = (
                max(models, key=len) if models else (brands[0] if brands else title[:20])
            )
            confidence = "medium" if models else "low"
            events.append(
                {
                    "event_id": f"knowledge:{doc.get('doc_id')}",
                    "type": "knowledge_launch",
                    "title": title,
                    "target_model": target,
                    "brand": brands[0] if brands else "",
                    "confidence": confidence,
                    "detected_at": now_iso(),
                    "source": "knowledge",
                    "evidence": [
                        {
                            "name": doc.get("source_name", ""),
                            "url": doc.get("url", ""),
                            "published_at": doc.get("published_at", ""),
                        },
                    ],
                    "payload": {
                        "doc_id": doc.get("doc_id"),
                        "tags": doc.get("tags", []),
                        "models": models,
                        "brands": brands,
                    },
                },
            )
            if len(events) >= max(1, limit):
                break
    except Exception as exc:  # noqa: BLE001
        errors.append(f"知识库事件扫描失败：{type(exc).__name__}: {exc}"[:300])
    return {"events": events, "errors": errors}


def scan_events(since_days: int = 7, knowledge_since_days: int = 3) -> dict[str, Any]:
    miit = scan_miit_events(since_days=since_days)
    knowledge = scan_knowledge_events(since_days=knowledge_since_days)
    return {
        "events": miit["events"] + knowledge["events"],
        "errors": miit["errors"] + knowledge["errors"],
        "sources": {
            "miit": len(miit["events"]),
            "knowledge": len(knowledge["events"]),
        },
    }
