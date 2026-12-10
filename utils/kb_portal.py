# -*- coding: utf-8 -*-
"""知识门户（192.168.3.146:18981）只读检索客户端（MKT-002 KB 接入，2026-12-06）。

复用 scripts/intel_portal_upload.py 的地址与鉴权方式：.env 的
PORTAL_BASE_URL（默认 http://192.168.3.146:18981）/ PORTAL_USERNAME / PORTAL_PASSWORD，
登录换 Bearer token。不另造凭据，只读、不写库。

实测结论（2026-12-06 探测，见 temp/20261206-kb-integration/probe_*.py）：
- 无服务端关键词/向量检索端点（/api/search、/api/retrieval、/api/query 等均 404，
  /api/documents 的 search/q/keyword 参数被服务端忽略——冷僻词与常用词返回同一列表）。
- 可用能力：GET /api/documents 分页全量清单（234 篇，含 title/folder_path/category/tags）、
  GET /api/documents/{id}/download 原文（单篇约 60ms）。
- 因此检索层在本地实现：多查询 bigram 打分（标题/路径/分类/tags）+ 命中原文片段抽取，
  片段带文档标识与窗口位置，可回溯。「向量语义检索」待门户提供端点后替换打分器，
  本实现不假装有向量检索。

九域过滤：folder_path 顶层（行业研究/政策标准/产业情报/待分类/综合管理/项目交付…），
与门户分类树对齐；按传入 domains 白名单过滤。
"""
from __future__ import annotations

import hashlib
import re
import time
import threading
from datetime import date
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = ROOT / ".env"

_LIST_TTL_SECONDS = 300.0
_KNOWN_DOMAINS = ("行业研究", "政策标准", "产业情报", "待分类", "综合管理", "项目交付")
_RERANK_URL_DEFAULT = "http://192.168.3.146:8082/rerank"
_RERANK_TIMEOUT = 8.0
_RERANK_CANDIDATES = 8
_RERANK_TEXT_CHARS = 1200


def _read_env() -> dict[str, str]:
    env: dict[str, str] = {}
    try:
        for line in ENV_PATH.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except OSError:
        pass
    return env


# 业务域标签映射（用户 2026-12-10 定）：门户语义接口不返回 business_domain，
# 本地按标题/片段/目录关键词映射，供报告来源清单按域阅读；无命中归「综合」。
_DOMAIN_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("政策", ("政策", "补贴", "法规", "标准", "工信部", "公告", "准入", "双积分")),
    ("口碑", ("口碑", "投诉", "质量", "可靠性", "故障", "满意度", "召回", "用户评价")),
    ("技术", ("技术", "参数", "配置", "平台", "电池", "续航", "智驾", "架构", "供应链", "配套", "成本")),
    ("市场", ("销量", "市场份额", "价格", "竞争", "格局", "渗透率", "批发", "零售", "上险", "细分", "趋势")),
)


def infer_business_domain(*texts: str) -> str:
    """按关键词规则推断业务域标签；全部未命中返回「综合」。"""
    blob = " ".join(str(t or "") for t in texts)
    for label, keywords in _DOMAIN_RULES:
        if any(word in blob for word in keywords):
            return label
    return "综合"


class KbPortalError(Exception):
    """知识门户异常；kind ∈ unavailable|auth|timeout|http，供报告显式告警用。"""

    def __init__(self, kind: str, detail: str):
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail[:200]


def _bigrams(text: str) -> set[str]:
    text = re.sub(r"[\s\d\-_.md（）()/：:，,。]+", "", text or "").lower()
    if len(text) < 2:
        return {text} if text else set()
    return {text[i:i + 2] for i in range(len(text) - 1)} | {text}


def _tags_text(tags: Any) -> str:
    """tags 字段归一：门户实际返回 str 列表或 dict 列表（{name:...}），兜底 str。"""
    if isinstance(tags, list):
        parts = []
        for t in tags:
            if isinstance(t, dict):
                parts.append(str(t.get("name") or t.get("tag") or ""))
            else:
                parts.append(str(t))
        return " ".join(p for p in parts if p)
    return str(tags or "")


def _rerank_scores(query: str, documents: list[str], timeout: float = _RERANK_TIMEOUT) -> list[float] | None:
    """146 rerank 服务轻量封装（与 customer_insight.retrieval_service 同一底座）。

    返回与 documents 等长的相关性分数列表；服务不可达/超时/响应不完整一律返回
    None，由调用方显式回落 bigram 序并在 hit 上标注，不静默假装精排过。
    """
    if not documents:
        return None
    import json as _json
    import urllib.request as _rq

    env = _read_env()
    url = env.get("RERANK_URL") or _RERANK_URL_DEFAULT
    try:
        req = _rq.Request(
            url,
            data=_json.dumps({"query": query, "documents": documents, "top_k": len(documents)}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with _rq.urlopen(req, timeout=timeout) as resp:
            data = _json.loads(resp.read().decode("utf-8", errors="replace"))
        results = data.get("results") or []
        if not results:
            return None
        scores: list[float | None] = [None] * len(documents)
        for item in results:
            try:
                idx = int(item.get("index", -1))
            except (TypeError, ValueError):
                continue
            if 0 <= idx < len(documents):
                scores[idx] = float(item.get("relevance_score", item.get("score", 0.0)))
        if any(s is None for s in scores):
            return None
        return [float(s) for s in scores]
    except Exception:
        return None


def score_document(doc: dict, query_bigrams: set[str]) -> float:
    """元数据打分：标题命中权重 3，分类/路径权重 1.5，tags 权重 1。纯逻辑可单测。"""
    if not query_bigrams:
        return 0.0
    title_bi = _bigrams(doc.get("title") or "")
    cat_bi = _bigrams(
        (doc.get("folder_path") or "") + "|"
        + ((doc.get("category") or {}).get("name") if isinstance(doc.get("category"), dict) else str(doc.get("category") or "")))
    tags_bi = _bigrams(_tags_text(doc.get("tags")))
    score = 3.0 * len(query_bigrams & title_bi) + 1.5 * len(query_bigrams & cat_bi) + 1.0 * len(query_bigrams & tags_bi)
    denom = max(len(query_bigrams), 1)
    return round(score / denom, 3)


def extract_snippet(text: str, query_bigrams: set[str], max_chars: int = 400) -> tuple[str, int]:
    """原文片段抽取：找查询词命中最密集的窗口，返回 (片段, 行号)。纯逻辑可单测。"""
    if not text:
        return "", 0
    lines = text.splitlines()
    best_line, best_score = 0, -1
    for idx, line in enumerate(lines):
        hits = len(_bigrams(line) & query_bigrams)
        if hits > best_score:
            best_line, best_score = idx, hits
    if best_score <= 0:
        head = lines[0][:max_chars]
        return head, 1
    start = max(best_line - 1, 0)
    end = min(best_line + 3, len(lines))
    snippet = "\n".join(lines[start:end]).strip()[:max_chars]
    return snippet, best_line + 1


class KbPortalClient:
    """只读客户端：清单缓存（TTL 300s）+ 本地混合打分 + 命中原文片段抽取。"""

    def __init__(self, base_url: str | None = None, username: str | None = None,
                 password: str | None = None, timeout: float = 12.0):
        env = _read_env()
        self.base_url = (base_url or env.get("PORTAL_BASE_URL") or "http://192.168.3.146:18981").rstrip("/")
        self.username = username if username is not None else env.get("PORTAL_USERNAME", "")
        self.password = password if password is not None else env.get("PORTAL_PASSWORD", "")
        self.timeout = timeout
        self._token: str = ""
        self._docs: list[dict] | None = None
        self._docs_at = 0.0
        self._lock = threading.Lock()

    # ---- 鉴权 ----
    def _ensure_token(self) -> None:
        if self._token:
            return
        if not self.username or not self.password:
            raise KbPortalError("auth", "缺 PORTAL_USERNAME / PORTAL_PASSWORD 配置")
        s = self._session()
        try:
            r = s.post(f"{self.base_url}/api/auth/login",
                       json={"username": self.username, "password": self.password},
                       timeout=self.timeout)
        except requests.Timeout as exc:
            raise KbPortalError("timeout", f"登录超时 {self.timeout}s") from exc
        except requests.RequestException as exc:
            raise KbPortalError("unavailable", f"门户不可达 {self.base_url}: {type(exc).__name__}") from exc
        if r.status_code == 401:
            raise KbPortalError("auth", "门户鉴权失败（用户名或密码错误）")
        if r.status_code != 200:
            raise KbPortalError("http", f"登录失败 HTTP {r.status_code}")
        self._token = str((r.json() or {}).get("access_token") or "")
        if not self._token:
            raise KbPortalError("auth", "登录响应缺 access_token")

    def _session(self) -> requests.Session:
        if not hasattr(self, "_s"):
            self._s = requests.Session()
        self._s.headers["Authorization"] = f"Bearer {self._token}"
        return self._s

    def _request(self, method: str, path: str, retry_auth: bool = True, **kw) -> requests.Response:
        self._ensure_token()
        try:
            r = self._session().request(method, self.base_url + path, timeout=self.timeout, **kw)
        except requests.Timeout as exc:
            raise KbPortalError("timeout", f"{path} 超时 {self.timeout}s") from exc
        except requests.RequestException as exc:
            raise KbPortalError("unavailable", f"{path} 不可达: {type(exc).__name__}") from exc
        if r.status_code == 401 and retry_auth:
            self._token = ""
            return self._request(method, path, retry_auth=False, **kw)
        return r

    # ---- 清单 ----
    def list_documents(self, force: bool = False) -> list[dict]:
        with self._lock:
            if self._docs is not None and not force and time.time() - self._docs_at < _LIST_TTL_SECONDS:
                return self._docs
            docs: list[dict] = []
            page = 1
            while True:
                r = self._request("GET", "/api/documents", params={"page": page, "page_size": 100})
                if r.status_code != 200:
                    raise KbPortalError("http", f"清单拉取失败 HTTP {r.status_code}（page={page}）")
                j = r.json() or {}
                items = j.get("items") or []
                docs.extend(items)
                total = int(j.get("total") or 0)
                if not items or len(docs) >= total or page >= 30:
                    break
                page += 1
            self._docs = docs
            self._docs_at = time.time()
            return docs

    def download_document(self, doc_id: str) -> str:
        r = self._request("GET", f"/api/documents/{doc_id}/download")
        if r.status_code != 200:
            raise KbPortalError("http", f"原文下载失败 HTTP {r.status_code}（doc={doc_id[:8]}）")
        return r.content.decode("utf-8", errors="replace")

    # ---- 语义检索（门户 /api/search/knowledge，chunk 级混合检索+模型重排）----
    def _knowledge_search(self, queries: list[str], top_docs: int) -> list[dict]:
        """门户原生检索接口（POST /api/search/knowledge {query, limit}）。

        服务端做正文 chunk 词面召回 + cross-encoder 模型重排（quality_mode=rerank），
        返回 chunk 级命中（score/rerank_score/matched_terms/evidence_excerpt）。
        2026-12-10 实测：登录 Bearer 可程序直调；零词面重叠的同义改写仍命中相关
        chunk（temp/20261210-deep-research-e2e/search_resp_B.json）。异常向上抛，
        由 search() 显式回落。
        """
        self._ensure_token()
        payload = {"query": " ".join(queries), "limit": max(top_docs * 2, top_docs)}
        r = self._session().post(f"{self.base_url}/api/search/knowledge", json=payload,
                                 timeout=max(self.timeout, 20.0))
        if r.status_code != 200:
            raise KbPortalError("http", f"search/knowledge HTTP {r.status_code}")
        items = (r.json() or {}).get("items") or []
        hits: list[dict] = []
        for it in items[:top_docs]:
            snippet = str(it.get("evidence_excerpt") or (it.get("content") or ""))[:420]
            as_of = str(it.get("document_year") or "")[:10]
            hits.append({
                "title": str(it.get("title") or it.get("filename") or ""),
                "doc_id": str(it.get("document_id") or ""),
                "chunk_id": str(it.get("chunk_id") or ""),
                "url": f"{self.base_url}/api/documents/{it.get('document_id')}",
                "folder_path": "",
                "business_domain": infer_business_domain(
                    it.get("title") or it.get("filename"), snippet),
                "snippet": snippet,
                "snippet_line": 0,
                "score": float(it.get("score") or 0.0),
                "rerank_score": (float(it["rerank_score"]) if it.get("rerank_score") is not None else None),
                "ranked_by": "portal_semantic",
                "relevance_basis": str(it.get("relevance_basis") or ""),
                "matched_terms": [str(t) for t in (it.get("matched_terms") or [])],
                "source": "kb",
                "as_of": as_of,
                "matched_queries": [str(t) for t in (it.get("matched_terms") or [])],
                "receipt": "RCPT-KB-" + hashlib.sha1(
                    f"{it.get('document_id')}:{it.get('chunk_id')}".encode("utf-8")).hexdigest()[:10].upper(),
            })
        return hits

    # ---- 检索 ----
    def search(
        self,
        queries: list[str],
        domains: list[str] | None = None,
        top_docs: int = 6,
        min_score: float = 0.5,
        snippet_chars: int = 420,
        fetch_timeout: float = 15.0,
    ) -> list[dict]:
        """多查询混合检索：元数据 bigram 召回 → reranker 精排 → top_docs 原文片段。

        精排复用 146 rerank 服务（bge-reranker，与 customer_insight 同一底座）：
        bigram 只打元数据（标题/路径/分类/tags），reranker 对「查询 vs 原文前段」
        语义相关性重排，弥补纯词面召回的语义缺口。rerank 不可达时**显式**回落
        bigram 序（hit.ranked_by 标注），不静默假装精排过。

        返回 hits：[{title, doc_id, url, folder_path, business_domain, snippet,
                    snippet_line, score, rerank_score, ranked_by, source="kb",
                    as_of, matched_queries, receipt}]（fallback 时命中首条附 rerank_warning）。
        不可达/鉴权失败/超时抛 KbPortalError（调用方显式告警，不静默降级）。

        检索路径（2026-12-10 起）：默认优先门户原生语义接口 _knowledge_search
        （chunk 级混合检索+模型重排）；接口失败或零命中时显式回落「bigram 元数据
        召回 + reranker 精排」并在命中首条标注 retrieval_note。设环境变量
        KB_SEMANTIC_SEARCH=0 可强制走本地路径（单测/降级开关）。
        """
        semantic_note = ""
        if not domains and _read_env().get("KB_SEMANTIC_SEARCH", "1") != "0":
            try:
                semantic_hits = self._knowledge_search(queries, top_docs)
                if semantic_hits:
                    return semantic_hits
                semantic_note = "门户语义检索零命中，已回落本地 bigram+rerank 召回"
            except Exception as exc:  # noqa: BLE001 - 显式回落并标注，不中断检索
                semantic_note = f"门户语义检索不可用（{type(exc).__name__}: {exc}），已回落本地 bigram+rerank 召回"
        docs = self.list_documents()
        if domains:
            allow = set(domains)
            docs = [d for d in docs if (d.get("folder_path") or "").strip("/").split("/")[0] in allow]
        query_bigrams: set[str] = set()
        per_query: list[tuple[str, set[str]]] = []
        for q in queries:
            bi = _bigrams(q)
            per_query.append((q, bi))
            query_bigrams |= bi
        if not query_bigrams:
            return []
        scored: list[tuple[float, dict, set[str]]] = []
        for d in docs:
            if not d.get("core_searchable", True):
                continue
            matched: set[str] = set()
            total = 0.0
            for q, bi in per_query:
                s = score_document(d, bi)
                if s >= min_score:
                    matched.add(q)
                    total += s
            if matched:
                scored.append((total / len(per_query), d, matched))
        scored.sort(key=lambda t: -t[0])
        # reranker 精排：取 bigram 前 N 候选，下载原文前段做 cross-encoder 重排。
        candidates = scored[:max(top_docs, _RERANK_CANDIDATES)]
        rerank_scores: list[float] | None = None
        rerank_warning = ""
        if candidates:
            texts: list[str] = []
            for _, d, _m in candidates:
                body = ""
                try:
                    text = self.download_document(str(d.get("id")))
                    body = re.sub(r"\s+", " ", text)[:_RERANK_TEXT_CHARS]
                except KbPortalError:
                    body = str(d.get("title") or "")
                texts.append(f"{d.get('title') or ''}\n{body}")
            rerank_scores = _rerank_scores(" ".join(queries), texts)
            if rerank_scores is None:
                rerank_warning = (
                    f"rerank 服务不可达（{_RERANK_URL_DEFAULT}），本次按 bigram 元数据序返回，未做语义精排")
        if rerank_scores is not None:
            order = sorted(range(len(candidates)), key=lambda i: -rerank_scores[i])
            ranked_by = "rerank"
        else:
            order = list(range(len(candidates)))
            ranked_by = "bigram_fallback"
        hits: list[dict] = []
        for rank_idx in order[:top_docs]:
            score, d, matched = candidates[rank_idx]
            snippet, line_no = "", 0
            try:
                text = self.download_document(str(d.get("id")))
                snippet, line_no = extract_snippet(text, query_bigrams, snippet_chars)
            except KbPortalError:
                snippet, line_no = "（原文下载失败，仅元数据命中）", 0
            folder = (d.get("folder_path") or "").strip("/")
            hit = {
                "title": str(d.get("title") or ""),
                "doc_id": str(d.get("id") or ""),
                "url": f"{self.base_url}/api/documents/{d.get('id')}",
                "folder_path": folder,
                "business_domain": infer_business_domain(
                    d.get("title"), snippet, folder),
                "snippet": snippet,
                "snippet_line": line_no,
                "score": score,
                "rerank_score": (rerank_scores[rank_idx] if rerank_scores is not None else None),
                "ranked_by": ranked_by,
                "source": "kb",
                "as_of": str((d.get("created_at") or date.today().isoformat()))[:10],
                "matched_queries": sorted(matched),
                "receipt": "RCPT-KB-" + hashlib.sha1(
                    str(d.get("id")).encode("utf-8")).hexdigest()[:10].upper(),
            }
            if rerank_warning and not hits:
                hit["rerank_warning"] = rerank_warning
            if semantic_note and not hits:
                hit["retrieval_note"] = semantic_note
            hits.append(hit)
        return hits


def extend_kb_retrieval(
    query: str,
    sources: list[dict[str, Any]],
    log: list[dict[str, Any]] | None = None,
    top_docs: int = 3,
) -> int:
    """DAG 补证轮的 KB 入口（对标 extend_retrieval/extend_fetch）：单查询再查知识库，
    新命中并入 sources（按 doc_id 去重、重编号），返回新增条数。
    KB 不可达时返回 0 并写日志（补证轮失败不阻断，主链路 t2 已有显式告警）。"""
    client = KbPortalClient()
    try:
        hits = client.search([query], top_docs=top_docs)
    except KbPortalError as exc:
        if log is not None:
            log.append({"stage": "kb", "status": "error", "kind": exc.kind, "detail": exc.detail,
                        "queries": [query]})
        return 0
    existing_ids = {s.get("doc_id") for s in sources if s.get("origin") == "kb"}
    added = 0
    for h in hits:
        if h["doc_id"] in existing_ids:
            continue
        existing_ids.add(h["doc_id"])
        sources.append({
            "n": 0, "title": h["title"], "url": h["url"], "tier": "KB", "origin": "kb",
            "as_of": h["as_of"], "snippet": h["snippet"], "page_text": h["snippet"],
            "doc_id": h["doc_id"], "business_domain": h["business_domain"],
            "snippet_line": h["snippet_line"], "score": h["score"],
            "receipt": h.get("receipt", ""),
        })
        added += 1
    if added:
        _renumber(sources)
    if log is not None:
        log.append({"stage": "kb", "status": "ok", "hits": added, "queries": [query]})
    return added


def _renumber(sources: list[dict[str, Any]]) -> None:
    for idx, item in enumerate(sources, start=1):
        item["n"] = idx


def execute_kb_retrieval(
    queries: list[str],
    log: list[dict[str, Any]] | None = None,
    domains: list[str] | None = None,
    top_docs: int = 6,
) -> tuple[list[dict[str, Any]], str | None]:
    """KB 第一道检索的编排入口：异常转显式 warning（不静默降级），正常返回 hits。

    返回 (hits, warning)；warning 为 None 表示 KB 层正常。
    """
    client = KbPortalClient()
    started = time.time()
    try:
        hits = client.search(queries, domains=domains, top_docs=top_docs)
    except KbPortalError as exc:
        warning = f"内部知识库检索失败（{exc.kind}）：{exc.detail}"
        if log is not None:
            log.append({"stage": "kb", "status": "error", "kind": exc.kind,
                        "detail": exc.detail, "queries": list(queries)})
        return [], warning
    if log is not None:
        log.append({"stage": "kb", "status": "ok", "hits": len(hits), "elapsed_s": round(time.time() - started, 2),
                    "queries": list(queries),
                    "titles": [h["title"][:40] for h in hits[:6]]})
    return hits, None
