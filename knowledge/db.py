"""PostgreSQL 存储（knowledge schema）：文档写入、检索、采集台账。

连接沿用 NEW_CAR_PG_*（3.146 `vectordb` 库，业务角色 `vectordb`）。
DB 不可用时由调用方回退文件存储（`knowledge/store.py`），并显式返回 db_status=blocked。
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from knowledge.paths import DB_SCHEMA
from knowledge.store import build_result, score_document, tokens_of

_COLUMNS = (
    "doc_id", "source_id", "source_name", "url", "canonical_url", "title",
    "published_at", "fetched_at", "summary", "body_text", "content_hash",
    "tags", "brands", "models", "word_count",
)


def _connect_kwargs() -> dict[str, Any]:
    from tools.miit_tools import _load_env

    cfg = _load_env()
    return {
        "host": cfg.get("NEW_CAR_PG_HOST", "192.168.3.146"),
        "port": int(cfg.get("NEW_CAR_PG_PORT", "5432")),
        "dbname": cfg.get("NEW_CAR_PG_DATABASE", "vectordb"),
        "user": cfg.get("NEW_CAR_PG_USER", ""),
        "password": cfg.get("NEW_CAR_PG_PASSWORD", ""),
        "connect_timeout": 8,
    }


def _iso(value: Any) -> str:
    return value.isoformat(timespec="seconds") if isinstance(value, datetime) else str(value or "")


def _row_to_doc(row: dict[str, Any]) -> dict[str, Any]:
    doc = dict(row)
    doc["published_at"] = _iso(doc.get("published_at"))
    doc["fetched_at"] = _iso(doc.get("fetched_at"))
    for key in ("tags", "brands", "models"):
        doc[key] = list(doc.get(key) or [])
    return doc


class KnowledgeDB:
    """knowledge.documents / knowledge.collect_runs 读写（单连接，短事务）。"""

    def __init__(self) -> None:
        self.error = ""
        self._conn = None
        try:
            import psycopg2
            import psycopg2.extras

            self._extras = psycopg2.extras
            self._conn = psycopg2.connect(**_connect_kwargs())
            self._conn.autocommit = False
        except Exception as exc:  # noqa: BLE001 - 连接失败显式回退，不静默
            self.error = f"{type(exc).__name__}: {exc}"[:300]
            self._conn = None

    @property
    def available(self) -> bool:
        return self._conn is not None

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None

    def _cursor(self) -> Any:
        return self._conn.cursor(cursor_factory=self._extras.RealDictCursor)

    def __enter__(self) -> "KnowledgeDB":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ── 写入 ──────────────────────────────────────────────────────────────
    def has_url(self, url: str) -> bool:
        canonical = str(url).split("#")[0]
        with self._conn.cursor() as cur:
            cur.execute(
                f"SELECT 1 FROM {DB_SCHEMA}.documents WHERE canonical_url = %s LIMIT 1",
                (canonical,),
            )
            return cur.fetchone() is not None

    def upsert_document(self, doc: dict[str, Any]) -> str:
        """按 doc_id 落库；URL/内容哈希与其他文档冲突时返回重复标记。"""
        canonical = str(doc.get("canonical_url") or doc.get("url") or "").split("#")[0]
        content_hash = str(doc.get("content_hash") or "")
        doc_id = str(doc.get("doc_id") or "")
        if not doc_id or not canonical or not content_hash:
            return "invalid"
        with self._conn.cursor() as cur:
            cur.execute(
                f"SELECT doc_id FROM {DB_SCHEMA}.documents WHERE canonical_url = %s",
                (canonical,),
            )
            row = cur.fetchone()
            if row and row[0] != doc_id:
                return "duplicate_url"
            if row:
                cur.execute(
                    f"""UPDATE {DB_SCHEMA}.documents SET
                        source_id=%s, source_name=%s, url=%s, title=%s, published_at=%s,
                        fetched_at=%s, summary=%s, body_text=%s, content_hash=%s,
                        tags=%s, brands=%s, models=%s, word_count=%s
                        WHERE doc_id=%s""",
                    (
                        doc.get("source_id", ""), doc.get("source_name", ""),
                        canonical, doc.get("title", ""),
                        doc.get("published_at") or None, doc.get("fetched_at") or None,
                        doc.get("summary", ""), doc.get("body_text", ""), content_hash,
                        list(doc.get("tags") or []), list(doc.get("brands") or []),
                        list(doc.get("models") or []), int(doc.get("word_count") or 0),
                        doc_id,
                    ),
                )
                self._conn.commit()
                return "updated"
            cur.execute(
                f"SELECT doc_id FROM {DB_SCHEMA}.documents WHERE content_hash = %s",
                (content_hash,),
            )
            row = cur.fetchone()
            if row and row[0] != doc_id:
                return "duplicate_hash"
            cur.execute(
                f"""INSERT INTO {DB_SCHEMA}.documents
                    ({", ".join(_COLUMNS)})
                    VALUES ({", ".join(["%s"] * len(_COLUMNS))})
                    ON CONFLICT (doc_id) DO UPDATE SET
                        source_id=EXCLUDED.source_id, source_name=EXCLUDED.source_name,
                        url=EXCLUDED.url, canonical_url=EXCLUDED.canonical_url,
                        title=EXCLUDED.title, published_at=EXCLUDED.published_at,
                        fetched_at=EXCLUDED.fetched_at, summary=EXCLUDED.summary,
                        body_text=EXCLUDED.body_text, content_hash=EXCLUDED.content_hash,
                        tags=EXCLUDED.tags, brands=EXCLUDED.brands, models=EXCLUDED.models,
                        word_count=EXCLUDED.word_count""",
                (
                    doc_id, doc.get("source_id", ""), doc.get("source_name", ""),
                    canonical, canonical, doc.get("title", ""),
                    doc.get("published_at") or None, doc.get("fetched_at") or None,
                    doc.get("summary", ""), doc.get("body_text", ""), content_hash,
                    list(doc.get("tags") or []), list(doc.get("brands") or []),
                    list(doc.get("models") or []), int(doc.get("word_count") or 0),
                ),
            )
            self._conn.commit()
            return "added"

    def record_run(self, ledger: dict[str, Any]) -> None:
        with self._conn.cursor() as cur:
            cur.execute(
                f"""INSERT INTO {DB_SCHEMA}.collect_runs
                    (run_id, started_at, finished_at, status, db_skipped, ledger)
                    VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                    ON CONFLICT (run_id) DO UPDATE SET
                        finished_at=EXCLUDED.finished_at, status=EXCLUDED.status,
                        db_skipped=EXCLUDED.db_skipped, ledger=EXCLUDED.ledger""",
                (
                    str(ledger.get("run_id") or ""),
                    ledger.get("started_at") or datetime.now().isoformat(timespec="seconds"),
                    ledger.get("finished_at") or None,
                    str(ledger.get("status") or ""),
                    bool(ledger.get("db_skipped", False)),
                    json.dumps(ledger, ensure_ascii=False, default=str),
                ),
            )
            self._conn.commit()

    # ── 读取 ──────────────────────────────────────────────────────────────
    def count(self) -> int:
        with self._conn.cursor() as cur:
            cur.execute(f"SELECT count(*) FROM {DB_SCHEMA}.documents")
            return int(cur.fetchone()[0])

    def stats(self) -> dict[str, Any]:
        with self._conn.cursor() as cur:
            cur.execute(f"SELECT count(*) FROM {DB_SCHEMA}.documents")
            total = int(cur.fetchone()[0])
            cur.execute(
                f"SELECT source_id, count(*) FROM {DB_SCHEMA}.documents GROUP BY 1 ORDER BY 2 DESC"
            )
            by_source = {str(row[0]): int(row[1]) for row in cur.fetchall()}
            cur.execute(
                f"""SELECT tag, count(*) FROM
                    (SELECT unnest(tags) AS tag FROM {DB_SCHEMA}.documents) t
                    GROUP BY 1 ORDER BY 2 DESC, 1"""
            )
            by_tag = {str(row[0]): int(row[1]) for row in cur.fetchall()}
        return {
            "total": total,
            "by_source": by_source,
            "by_tag": by_tag,
            "file": f"postgres:{DB_SCHEMA}.documents",
            "file_exists": True,
        }

    def search(
        self,
        query: str = "",
        *,
        brand: str = "",
        model: str = "",
        tag: str = "",
        days: int = 180,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        tokens = tokens_of(query)
        sql = f"""
            SELECT doc_id, title, url, source_id, source_name, published_at, fetched_at,
                   summary, body_text, tags, brands, models, content_hash
            FROM {DB_SCHEMA}.documents
            WHERE (%(brand)s = '' OR %(brand)s = ANY(brands))
              AND (%(model)s = '' OR %(model)s = ANY(models))
              AND (%(tag)s = '' OR %(tag)s = ANY(tags))
              AND (%(days)s::int = 0 OR published_at IS NULL
                   OR published_at >= now() - make_interval(days => %(days)s::int))
            ORDER BY published_at DESC NULLS LAST
            LIMIT 500
        """
        with self._cursor() as cur:
            cur.execute(sql, {"brand": brand, "model": model, "tag": tag, "days": max(0, int(days))})
            docs = [_row_to_doc(row) for row in cur.fetchall()]
        scored = []
        for doc in docs:
            score = score_document(doc, tokens)
            if score <= 0:
                continue
            scored.append((score, doc))
        scored.sort(key=lambda item: (item[0], item[1].get("published_at", "")), reverse=True)
        return [build_result(doc, tokens) for _score, doc in scored[: max(1, min(int(limit), 50))]]
