"""文件存储（JSONL）与检索；PostgreSQL 存储待 B-01 授权后接入。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from knowledge.paths import DOCS_FILE, ensure_dirs


def tokens_of(query: str) -> list[str]:
    return [token for token in str(query or "").lower().split() if token]


def score_document(doc: dict[str, Any], tokens: list[str]) -> float:
    """标题 > 摘要 > 正文 > 标签的加权命中分；无关键词时统一 1.0。"""
    if not tokens:
        return 1.0
    title = str(doc.get("title") or "").lower()
    summary = str(doc.get("summary") or "").lower()
    body = str(doc.get("body_text") or "").lower()
    tags = " ".join(doc.get("tags") or []).lower()
    score = 0.0
    for token in tokens:
        score += 3.0 * title.count(token)
        score += 1.5 * summary.count(token)
        score += 1.0 * min(body.count(token), 5)
        if token in tags:
            score += 2.0
    return score


def build_result(doc: dict[str, Any], tokens: list[str]) -> dict[str, Any]:
    return {
        "doc_id": doc.get("doc_id"),
        "title": doc.get("title"),
        "url": doc.get("url"),
        "source_id": doc.get("source_id"),
        "source_name": doc.get("source_name"),
        "published_at": doc.get("published_at"),
        "fetched_at": doc.get("fetched_at"),
        "summary": doc.get("summary"),
        "snippet": _snippet(doc, tokens),
        "tags": doc.get("tags", []),
        "brands": doc.get("brands", []),
        "models": doc.get("models", []),
        "content_hash": doc.get("content_hash"),
    }


class KnowledgeStore:
    """单进程 JSONL 存储：URL 与内容哈希双去重。"""

    def __init__(self, path: Path = DOCS_FILE) -> None:
        self.path = path
        self.docs: list[dict[str, Any]] = self._load()
        self._urls = {str(doc.get("canonical_url") or doc.get("url")) for doc in self.docs}
        self._hashes = {str(doc.get("content_hash")) for doc in self.docs}

    def _load(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        docs: list[dict[str, Any]] = []
        for line in self.path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict) and item.get("doc_id"):
                docs.append(item)
        return docs

    def has_url(self, url: str) -> bool:
        return str(url).split("#")[0] in self._urls

    def has_hash(self, content_hash: str) -> bool:
        return str(content_hash) in self._hashes

    def add(self, doc: dict[str, Any]) -> str:
        url = str(doc.get("canonical_url") or doc.get("url") or "").split("#")[0]
        content_hash = str(doc.get("content_hash") or "")
        if not url or not content_hash:
            return "invalid"
        if url in self._urls:
            return "duplicate_url"
        if content_hash in self._hashes:
            return "duplicate_hash"
        ensure_dirs()
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(doc, ensure_ascii=False) + "\n")
        self.docs.append(doc)
        self._urls.add(url)
        self._hashes.add(content_hash)
        return "added"

    def stats(self) -> dict[str, Any]:
        by_source: dict[str, int] = {}
        by_tag: dict[str, int] = {}
        for doc in self.docs:
            by_source[doc.get("source_id", "")] = by_source.get(doc.get("source_id", ""), 0) + 1
            for tag in doc.get("tags", []):
                by_tag[tag] = by_tag.get(tag, 0) + 1
        return {
            "total": len(self.docs),
            "by_source": by_source,
            "by_tag": dict(sorted(by_tag.items(), key=lambda item: -item[1])),
            "file": str(self.path),
            "file_exists": self.path.is_file(),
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
        cutoff = datetime.now() - timedelta(days=max(0, int(days))) if days else None
        scored: list[tuple[float, dict[str, Any]]] = []
        for doc in self.docs:
            if brand and brand not in (doc.get("brands") or []):
                continue
            if model and model not in (doc.get("models") or []):
                continue
            if tag and tag not in (doc.get("tags") or []):
                continue
            published = str(doc.get("published_at") or "")
            if cutoff and published:
                try:
                    if datetime.fromisoformat(published) < cutoff:
                        continue
                except ValueError:
                    pass
            score = score_document(doc, tokens)
            if score <= 0:
                continue
            scored.append((score, doc))
        scored.sort(key=lambda item: (item[0], item[1].get("published_at", "")), reverse=True)
        return [build_result(doc, tokens) for _score, doc in scored[: max(1, min(int(limit), 50))]]


def _snippet(doc: dict[str, Any], tokens: list[str], size: int = 180) -> str:
    body = str(doc.get("body_text") or "")
    lowered = body.lower()
    position = min((lowered.find(token) for token in tokens if lowered.find(token) >= 0), default=-1)
    if position < 0:
        return body[:size]
    start = max(0, position - size // 3)
    return body[start:start + size]
