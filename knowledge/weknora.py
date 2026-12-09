"""WeKnora 知识检索客户端（`knowledge_search` 的替代实现）。

2026-12-01 起自建 `knowledge` schema 退役，竞品链路的定性证据改由 WeKnora 提供。
本模块只做只读检索与回执，不写入任何知识库。

接口事实（以实测为准）：
- ``POST {WEKNORA_BASE_URL}/api/v1/knowledge-search``，鉴权头 ``X-API-Key``；
- 单次最多返回 10 条，``match_count`` / ``rerank`` / ``vector_threshold`` 会被静默忽略，非全量；
- ``score=1.0`` 是 rerank 归一化分，原始相关度在 ``metadata.base_score``；
- 不返回页码/段落定位，只能到 chunk 级。

四种状态严格区分：``hit`` / ``empty`` / ``error`` / ``timeout``；error 不伪装成 empty。
回执编号 ``RCPT-KB-*``，字段与 ``RCPT-RET-*`` 对齐（查询词/工具源/返回条数/时间/状态）。
"""
from __future__ import annotations

import json
import os
import re
import socket
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from knowledge.paths import PROJECT_ROOT

DEFAULT_BASE_URL = "http://192.168.3.146:18980"
DEFAULT_KB_NAMES = "政策与海外专题库,市场与用户专题库"
DEFAULT_TIMEOUT = 20.0
MAX_RESULTS = 10  # 服务端硬上限；传参也不会改变
RETURN_LIMIT_NOTICE = "单次最多返回 10 条，非全量（服务端静默忽略 match_count/rerank/vector_threshold）"

_KB_CACHE: dict[str, Any] = {"at": 0.0, "items": []}
_KB_CACHE_TTL = 600.0

# 相关性分档（2026-12-01 用 17 组真实查询 / 89 条返回标定）：
# base_score 量纲 0.0071~0.0164，语义命中组（n=72）p10=0.0083、p50=0.0117；
# 非命中组（n=17）同样覆盖 0.0079~0.0147，单靠分数无法区分，故用“查询词/实体命中 + 分数下限”。
# 下限取语义命中组 p10 向下取整到 0.0005：0.0080；低于此值即使词面命中也只算弱相关。
STRONG_SCORE_THRESHOLD = 0.0080
MODEL_ALIASES = {
    "零跑B10": ["零跑B10", "B10"],
    "铂智3X": ["铂智3X"],
    "iCAR 超级V23": ["iCAR", "V23"],
    "海狮05": ["海狮05"],
    "钛3": ["钛3"],
}
ASPECT_TERMS = [
    "以旧换新", "购置税", "双积分", "充电桩", "价格战", "销量", "车展",
    "价格", "权益", "续航", "智驾", "智能驾驶", "补贴", "配置", "口碑",
]

# 内容形态门：纯问句且无事实数据（数字/带单位数值）的 chunk 只能算线索，
# 不允许仅凭相似度分进入 strong。判定放在检索分级层（本模块），
# 与具体工具/页面无关，所有知识库命中统一生效。
_QUESTION_RE = re.compile(
    r"[?？]|什么|哪些|哪款|哪个|怎样|怎么|如何|多少|是否|为何|为什么"
    r"|什么时候|有何|区别|分别"
)
# 只认“事实数字”：≥3 位独立数字、小数，或带单位的数量；车型名里的 i6/ES8 不算。
_FACT_NUMBER_RE = re.compile(
    r"(?<![A-Za-z])\d{3,}(?![A-Za-z])"
    r"|\d+\.\d+"
    r"|\d+\s*(?:万|元|亿|km|公里|mm|cm|%|个|座|款|英寸|kWh|kW|N·m|L|吨|天|月|年)"
)
_FILE_LINE_RE = re.compile(r"\.(?:pdf|pptx|docx|xlsx|txt|csv)\b", re.IGNORECASE)


def _strip_leading_filename(text: str) -> str:
    """检索回执会在正文前拼文件名；首行是文件名时先去掉，避免标题里的年份干扰判定。"""

    lines = str(text or "").splitlines()
    if lines and _FILE_LINE_RE.search(lines[0]):
        lines = lines[1:]
    return "\n".join(lines).strip()


def _content_form(text: str) -> str:
    """返回 fact|question|empty：question=纯问句且无事实陈述，只能判线索级。"""

    body = _strip_leading_filename(text)
    if not body:
        return "empty"
    if _FACT_NUMBER_RE.search(body):
        return "fact"
    clauses = [part.strip() for part in re.split(r"[。！!？?；;\n]", body) if part.strip()]
    if not clauses:
        return "empty"
    statements = "".join(part for part in clauses if not _QUESTION_RE.search(part)).strip()
    if len(statements) >= 8:
        return "fact"
    return "question" if any(_QUESTION_RE.search(part) for part in clauses) else "fact"


class WeKnoraError(RuntimeError):
    """WeKnora 调用失败；``kind`` 为 auth/unreachable/http/parse。"""

    def __init__(self, kind: str, message: str, *, http_status: int = 0) -> None:
        super().__init__(message)
        self.kind = kind
        self.http_status = http_status


def _env_file() -> dict[str, str]:
    values: dict[str, str] = {}
    for name in (".env", ".env.new-car"):
        path = PROJECT_ROOT / name
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    return values


def _cfg() -> dict[str, str]:
    env_local = _env_file()

    def pick(key: str, default: str = "") -> str:
        return (os.getenv(key) or str(env_local.get(key) or "") or default).strip()

    return {
        "base_url": pick("WEKNORA_BASE_URL", DEFAULT_BASE_URL).rstrip("/"),
        "api_key": pick("WEKNORA_API_KEY"),
        "kb_ids": pick("WEKNORA_KB_IDS"),
        "kb_names": pick("WEKNORA_KB_NAMES", DEFAULT_KB_NAMES),
        "timeout": pick("WEKNORA_TIMEOUT", str(DEFAULT_TIMEOUT)),
    }


def _request(base_url: str, api_key: str, path: str, *, method: str = "GET",
             body: dict[str, Any] | None = None, timeout: float = DEFAULT_TIMEOUT) -> dict[str, Any]:
    if not api_key:
        raise WeKnoraError("auth", "WEKNORA_API_KEY 未配置")
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base_url + path, data=data, method=method,
        headers={"X-API-Key": api_key, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            try:
                return json.loads(raw)
            except json.JSONDecodeError as exc:
                raise WeKnoraError("parse", f"响应不是合法 JSON：{exc}") from exc
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:300]
        except Exception:  # noqa: BLE001
            pass
        kind = "auth" if exc.code in (401, 403) else "http"
        raise WeKnoraError(kind, f"HTTP {exc.code}：{detail or exc.reason}", http_status=exc.code) from exc
    except (socket.timeout, TimeoutError) as exc:
        raise WeKnoraError("timeout", f"连接/读取超时（{timeout}s）") from exc
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (socket.timeout, TimeoutError)):
            raise WeKnoraError("timeout", f"连接/读取超时（{timeout}s）") from exc
        raise WeKnoraError("unreachable", f"服务不可达：{reason}") from exc


def list_knowledge_bases(*, force: bool = False) -> list[dict[str, Any]]:
    """列出可见知识库（带缓存）。"""

    now = time.time()
    if not force and _KB_CACHE["items"] and now - _KB_CACHE["at"] < _KB_CACHE_TTL:
        return list(_KB_CACHE["items"])
    cfg = _cfg()
    payload = _request(cfg["base_url"], cfg["api_key"], "/api/v1/knowledge-bases",
                       timeout=float(cfg["timeout"] or DEFAULT_TIMEOUT))
    items = payload.get("data") or []
    if not isinstance(items, list):
        raise WeKnoraError("parse", "知识库列表格式异常")
    _KB_CACHE.update({"at": now, "items": items})
    return list(items)


def resolve_knowledge_bases() -> list[dict[str, Any]]:
    """按环境变量选择知识库：ID 优先，其次名称；默认排除“联调”库。"""

    cfg = _cfg()
    explicit_ids = [item.strip() for item in cfg["kb_ids"].split(",") if item.strip()]
    all_items = list_knowledge_bases()
    if explicit_ids:
        by_id = {str(item.get("id")): item for item in all_items}
        return [by_id.get(kb_id, {"id": kb_id, "name": kb_id}) for kb_id in explicit_ids]
    wanted = [item.strip() for item in cfg["kb_names"].split(",") if item.strip()]
    selected = [
        item for item in all_items
        if str(item.get("name") or "") in wanted and "联调" not in str(item.get("name") or "")
    ]
    if not selected:
        raise WeKnoraError(
            "config",
            "未匹配到知识库：请配置 WEKNORA_KB_IDS 或 WEKNORA_KB_NAMES（默认：政策与海外专题库,市场与用户专题库）",
        )
    return selected


def _normalize_items(items: list[dict[str, Any]], kb_names: dict[str, str]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in items:
        metadata = item.get("metadata") or {}
        content = str(item.get("matched_content") or item.get("content") or "")
        kb_id = str(item.get("knowledge_base_id") or "")
        normalized.append({
            "title": str(item.get("knowledge_title") or item.get("knowledge_filename") or ""),
            "snippet": content[:800],
            "source": str(item.get("knowledge_source") or item.get("knowledge_channel") or ""),
            "filename": str(item.get("knowledge_filename") or ""),
            "knowledge_id": str(item.get("knowledge_id") or ""),
            "knowledge_base_id": kb_id,
            "knowledge_base_name": kb_names.get(kb_id, ""),
            "chunk_index": item.get("chunk_index"),
            "rerank_score": item.get("score"),
            "base_score": metadata.get("base_score"),
            "match_type": item.get("match_type"),
            "locator": "",  # 服务端不返回页码/段落定位
        })
    return normalized


def split_query(query: str) -> str:
    """组合长词拆词：去掉纯修饰词，只保留主体；拆不动返回空串。"""

    parts = [part.strip() for part in query.split() if part.strip()]
    if len(parts) < 2:
        return ""
    core = [part for part in parts if not any(term in part for term in ASPECT_TERMS)]
    if len(core) == len(parts):
        return ""
    return " ".join(core)


def _classify(query: str, text: str, base_score: Any) -> tuple[str, str, str]:
    """返回 (strong|weak, reason, signals)。弱相关不得计入覆盖。"""

    lowered = text.lower()
    models = [name for name in MODEL_ALIASES if name.lower() in query.lower()]
    aspects = [term for term in ASPECT_TERMS if term in query]
    specific = [term for term in aspects if term != "政策"]
    signals: list[str] = []
    if models:
        model_hit = any(alias.lower() in lowered for name in models for alias in MODEL_ALIASES[name])
        aspect_hit = (not specific) or any(term in text for term in specific)
        signals = models + specific
        semantic = model_hit and aspect_hit
    elif specific:
        semantic = any(term in text for term in specific)
        signals = specific
    else:
        tokens = [token for token in query.split() if len(token) >= 2]
        semantic = any(token.lower() in lowered for token in tokens)
        signals = tokens
    try:
        score = float(base_score or 0)
    except (TypeError, ValueError):
        score = 0.0
    # 内容形态门先于分数门：纯问句即便词面命中、分数过线，也只算线索。
    if _content_form(text) == "question":
        return "weak", "question_only_no_facts", ",".join(signals)
    if semantic and score >= STRONG_SCORE_THRESHOLD:
        return "strong", "query_match_and_score", ",".join(signals)
    if semantic:
        return "weak", f"score_below_{STRONG_SCORE_THRESHOLD}", ",".join(signals)
    return "weak", "no_query_match", ",".join(signals)


def search_weknora(
    query: str,
    *,
    limit: int = MAX_RESULTS,
    knowledge_base_ids: list[str] | None = None,
    timeout: float | None = None,
    intent_query: str | None = None,
) -> dict[str, Any]:
    """检索 WeKnora，返回四种状态之一；不抛异常（配置/鉴权错误也转为 error）。

    ``intent_query`` 用于拆词重试时按原始问题判相关性（重试词可能只剩车型名）。
    只有 strong 计入覆盖；weak 仍返回并标注，但状态按 empty 处理。
    """

    started = time.time()
    cfg = _cfg()
    intent = intent_query or query
    try:
        bases = (
            [{"id": kb_id, "name": kb_id} for kb_id in knowledge_base_ids]
            if knowledge_base_ids else resolve_knowledge_bases()
        )
        kb_names = {str(item.get("id")): str(item.get("name") or "") for item in bases}
        payload = _request(
            cfg["base_url"], cfg["api_key"], "/api/v1/knowledge-search",
            method="POST",
            body={"query": query, "knowledge_base_ids": [str(item["id"]) for item in bases]},
            timeout=float(timeout or cfg["timeout"] or DEFAULT_TIMEOUT),
        )
        raw_items = payload.get("data") or []
        if not isinstance(raw_items, list):
            raise WeKnoraError("parse", "检索结果 data 不是数组")
        items = _normalize_items(raw_items, kb_names)
        items = items[: max(1, min(int(limit or MAX_RESULTS), MAX_RESULTS))]
        for item in items:
            tier, reason, signals = _classify(
                intent, f"{item.get('title') or ''} {item.get('snippet') or ''}",
                item.get("base_score"),
            )
            item["relevance"] = tier
            item["coverage_eligible"] = tier == "strong"
            item["relevance_reason"] = reason
            item["query_signals"] = signals
        strong = sum(1 for item in items if item["relevance"] == "strong")
        weak = len(items) - strong
        status = "hit" if strong else "empty"
        return {
            "status": status,
            "result_status": status,
            "query": query,
            "intent_query": intent,
            "retry": bool(intent_query and intent_query != query),
            "store": "weknora",
            "count": len(items),
            "strong_count": strong,
            "weak_count": weak,
            "weak_only": bool(items) and strong == 0,
            "items": items,
            "knowledge_bases": [
                {"id": str(item.get("id")), "name": str(item.get("name") or "")} for item in bases
            ],
            "relevance_rule": {
                "threshold": STRONG_SCORE_THRESHOLD,
                "sample_size": 89,
                "calibration": "17 组真实查询；语义命中组 n=72，p10=0.0083，阈值取 0.0080",
            },
            "limit_notice": RETURN_LIMIT_NOTICE,
            "limitations": "仅 chunk 级、无页码/段落定位；单次最多 10 条，非全量",
            "elapsed_ms": int((time.time() - started) * 1000),
            "error_type": "",
        }
    except WeKnoraError as exc:
        return {
            "status": "timeout" if exc.kind == "timeout" else "error",
            "result_status": "timeout" if exc.kind == "timeout" else "error",
            "store": "weknora",
            "query": query,
            "count": 0,
            "strong_count": 0,
            "weak_count": 0,
            "weak_only": False,
            "items": [],
            "knowledge_bases": [],
            "limit_notice": RETURN_LIMIT_NOTICE,
            "limitations": "仅 chunk 级、无页码/段落定位；单次最多 10 条，非全量",
            "elapsed_ms": int((time.time() - started) * 1000),
            "error_type": exc.kind,
            "error": str(exc)[:300],
            "http_status": exc.http_status,
        }
    except Exception as exc:  # noqa: BLE001 - 未预期异常也显式返回，不吞成 empty
        return {
            "status": "error",
            "result_status": "error",
            "store": "weknora",
            "query": query,
            "count": 0,
            "strong_count": 0,
            "weak_count": 0,
            "weak_only": False,
            "items": [],
            "knowledge_bases": [],
            "limit_notice": RETURN_LIMIT_NOTICE,
            "limitations": "仅 chunk 级、无页码/段落定位；单次最多 10 条，非全量",
            "elapsed_ms": int((time.time() - started) * 1000),
            "error_type": type(exc).__name__,
            "error": str(exc)[:300],
        }


def receipt_path(trace_path: str | None = None) -> Path:
    override = os.getenv("WEKNORA_RECEIPT_PATH", "").strip()
    if override:
        return Path(override)
    if trace_path:
        # 与 evidence trace（JSON）分开落盘，避免把 JSONL 混进 events 文件。
        path = Path(trace_path)
        return path.with_name(f"{path.stem}-weknora-receipts.jsonl")
    return PROJECT_ROOT / "runtime" / "knowledge-weknora" / "receipts.jsonl"


def _next_receipt_id(path: Path) -> str:
    last = 0
    if path.exists():
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                match = str(event.get("receipt_id") or "")
                if match.startswith("RCPT-KB-") and match[8:].isdigit():
                    last = max(last, int(match[8:]))
        except OSError:
            pass
    return f"RCPT-KB-{last + 1:04d}"


def record_receipt(trace_path: str | None, payload: dict[str, Any],
                   *, attempt: int = 1, retry_of: str = "", probe_of: str = "",
                   purpose: str = "search") -> dict[str, Any]:
    """追加一条 RCPT-KB 回执，字段与 RCPT-RET 对齐。"""

    path = receipt_path(trace_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    event = {
        "receipt_id": _next_receipt_id(path),
        "time": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S"),
        "query": payload.get("query", ""),
        "intent_query": payload.get("intent_query") or payload.get("query", ""),
        "tool": "knowledge_search",
        "source": payload.get("backend") or "weknora",
        "backend": payload.get("backend") or "weknora",
        "knowledge_bases": payload.get("knowledge_bases") or [],
        "result_count": int(payload.get("count") or 0),
        "strong_count": int(payload.get("strong_count") or 0),
        "weak_count": int(payload.get("weak_count") or 0),
        "status": payload.get("status"),
        "attempt": attempt,
        "retry_of": retry_of,
        "probe_of": probe_of,
        "purpose": purpose,
        "error_type": payload.get("error_type") or "",
        "error": payload.get("error") or "",
        "elapsed_ms": int(payload.get("elapsed_ms") or 0),
    }
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")
    return event
