"""②c：口碑四级链（KB 前置门 → BCI → 认证口碑 MCP → 社媒 MCP → 联网兜底）。

口碑拆两张表，独立判定、禁止合并：
- 认证车主口碑：汽车之家 / 懂车帝原始认证车主评价；
- 社媒声量：bci.comment_item 的抖音/小红书/微博评论，非车主样本。

每级都写回执，0 命中也要留。只有全部级别均 0 命中且无 error 才判 no_data；
任一级 error 只能判 blocked/partial。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from utils.benchmark_model_aliases import canonical_model
from utils.benchmark_contract import evidence_tier

PLATFORMS = (("dy", "抖音"), ("xhs", "小红书"), ("wb", "微博"))
BCI_PLATFORM_CODES = tuple(code for code, _ in PLATFORMS)
BCI_SERIES_ALIASES = {
    "RAY7": ("ray7", "埃安ray7"),
    "埃安RAY7": ("ray7", "埃安ray7"),
    "埃安Ray7": ("ray7", "埃安ray7"),
    # 银河TT 在 bci 采集侧登记为「吉利银河ttultra」，不加别名会把 362 条评论判成 0。
    "银河TT": ("银河tt", "吉利银河ttultra", "吉利银河tt"),
}
REPUTATION_DIMENSIONS = ("认证车主口碑", "社媒声量")
_PROJECT_ROOT = Path(__file__).resolve().parents[1]


def normalize_model_name(name: str) -> str:
    """口碑源车型名归一：先走规范别名表，再补 BCI 的 RAY7 大小写写法。"""

    text = str(name or "").strip()
    canonical = canonical_model(text)
    compact = re.sub(r"\s+", "", canonical)
    upper = compact.upper()
    if upper in BCI_SERIES_ALIASES:
        return "Ray7" if upper.replace("埃安", "") == "RAY7" else canonical
    return canonical


def model_key(name: str) -> str:
    return hashlib.sha1(normalize_model_name(name).encode("utf-8")).hexdigest()[:8]


def bci_series_keys(name: str) -> list[str]:
    canonical = normalize_model_name(name)
    compact = re.sub(r"\s+", "", canonical).lower()
    upper = compact.upper()
    variants = set(BCI_SERIES_ALIASES.get(upper, ())) | {compact}
    if upper == "RAY7":
        variants.update(BCI_SERIES_ALIASES["RAY7"])
    return sorted(variants)


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat() if value.tzinfo else value.isoformat()
    return str(value or "")


def _date(value: Any) -> str:
    text = _iso(value)
    return text[:10] if text else ""


def _receipt(
    prefix: str, model: str, level: str, count: int, as_of: str,
    source_kind: str, source: str, summary: str, status: str = "supported",
    error: str = "",
) -> dict[str, Any]:
    rid = f"{prefix}-{model_key(model)}-{level.upper()}"
    item = {
        "id": rid,
        "source_kind": source_kind,
        "source": source,
        "source_tier": evidence_tier({"source_kind": source_kind}),
        "entities": [normalize_model_name(model)],
        "summary": summary,
        "published_at": as_of,
        "retrieved_at": datetime.now().isoformat(timespec="seconds"),
        "verdict": status,
        "provenance_verified": True,
        "relevance": "有效证据" if count else "无命中",
        "count": count,
    }
    if error:
        item["note"] = error[:300]
    return item


def _level(level: str, receipt: dict[str, Any], status: str, count: int,
           error: str = "", **extra: Any) -> dict[str, Any]:
    payload = {
        "level": level,
        "status": status,
        "count": count,
        "receipt_id": receipt["id"],
        "receipt": receipt,
        "as_of": receipt.get("published_at") or "",
        "error": error,
    }
    payload.update(extra)
    return payload


def _ensure_env() -> None:
    path = _PROJECT_ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _mcp_tool_call(plugin_id: str, tool_suffix: str, kwargs: dict[str, Any],
                   timeout: float = 90.0) -> dict[str, Any]:
    _ensure_env()
    from integrations.market_mcp_plugins import market_mcp_plugin_catalog

    plugin = next(p for p in market_mcp_plugin_catalog({}) if p.plugin_id == plugin_id)
    token = plugin.resolve_token()
    if not token:
        raise RuntimeError(f"未配置 {plugin.token_env}")

    async def _call() -> dict[str, Any]:
        client = plugin.build_client(token)
        tools = await client.list_tools()
        tool = next((item for item in tools if str(item.name).endswith(tool_suffix)), None)
        if tool is None:
            raise RuntimeError(f"{plugin_id} MCP 未暴露 {tool_suffix}")
        result = await tool(**kwargs)
        texts: list[str] = []
        for block in getattr(result, "content", None) or []:
            text = block.get("text") if isinstance(block, dict) else getattr(block, "text", None)
            if text:
                texts.append(str(text))
        raw = "\n".join(texts).strip()
        if not raw:
            raise RuntimeError(f"{tool_suffix} 返回空")
        return json.loads(raw)

    return asyncio.run(asyncio.wait_for(_call(), timeout=timeout))


def _mentions(model: str, *texts: Any) -> bool:
    """社媒/联网结果必须命中车型名，避免把泛化搜索结果算成该车型口碑。"""

    targets = {normalize_model_name(model).lower(), *bci_series_keys(model)}
    blob = " ".join(str(text) for text in texts if text).lower()
    return any(target and target in blob for target in targets)


def kb_gate(model: str) -> dict[str, Any]:
    """现有知识库前置门：只判定有无，不把 KB 命中算进认证/社媒任一表。"""

    from tools.knowledge_tools import _gateway_payload

    payload = _gateway_payload(f"{normalize_model_name(model)} 口碑 车主评价", 5)
    status = str(payload.get("status") or "")
    count = int(payload.get("count") or 0)
    if status in ("error", "timeout"):
        raise RuntimeError(payload.get("message") or f"KB {status}")
    receipt = _receipt(
        "RCPT-KB", model, "KB", count, _date(payload.get("as_of")) or datetime.now().date().isoformat(),
        "reputation_review", "knowledge_gate", f"KB 前置门命中 {count} 条", "supported" if count else "empty",
    )
    return _level("kb", receipt, "ok" if count else "empty", count)


def bci_social(model: str) -> dict[str, Any]:
    """bci.comment_item 直连只读 SQL，按 series_name + platform + captured_at 统计。"""

    import psycopg2

    from tools.miit_tools import _load_env

    cfg = _load_env()
    keys = bci_series_keys(model)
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
            cur.execute(
                """SELECT lower(replace(t.series_name, ' ', '')), i.platform,
                          count(*), min(i.captured_at), max(i.captured_at)
                   FROM bci.comment_item i
                   JOIN bci.comment_task t ON t.task_id = i.task_id
                   WHERE lower(replace(t.series_name, ' ', '')) = ANY(%s)
                     AND i.platform = ANY(%s)
                   GROUP BY 1, 2""",
                (keys, list(BCI_PLATFORM_CODES)),
            )
            rows = cur.fetchall()
    finally:
        conn.close()

    counts = {code: 0 for code in BCI_PLATFORM_CODES}
    windows: list[datetime] = []
    for _series, platform, count, min_at, max_at in rows:
        if platform in counts:
            counts[platform] += int(count or 0)
        windows.extend([item for item in (min_at, max_at) if item])
    total = sum(counts.values())
    as_of = _date(max(windows)) if windows else datetime.now().date().isoformat()
    window = {
        "from": _iso(min(windows)) if windows else "",
        "to": _iso(max(windows)) if windows else "",
    }
    breakdown = " / ".join(f"{label} {counts[code]:,}" for code, label in PLATFORMS)
    receipt = _receipt(
        "RCPT-BCI", model, "BCI", total, as_of, "social_comment",
        "bci.comment_item",
        f"社媒评论 {total:,} 条（{breakdown}）；时间窗 {window['from'] or '-'} ~ {window['to'] or '-'}；非车主样本",
        "supported" if total else "empty",
    )
    return _level(
        "bci", receipt, "ok" if total else "empty", total,
        platforms=counts, time_window=window,
    )


def certified_reputation(model: str) -> dict[str, Any]:
    """汽车之家 / 懂车帝认证车主原始口碑。"""

    counts: dict[str, int] = {}
    errors: list[str] = []
    as_of = ""
    for source in ("autohome", "dongchedi"):
        try:
            data = _mcp_tool_call(
                "reputation", "reputation_search_source_reviews",
                {"params": {"model": normalize_model_name(model), "source": source,
                            "limit": 1, "response_format": "json"}},
            )
            if not data.get("success", True):
                raise RuntimeError(str(data.get("error") or "MCP 返回失败"))
            counts[source] = int(data.get("total_count") or data.get("count") or 0)
            for row in data.get("items") or []:
                as_of = max(as_of, str(row.get("updated_at") or row.get("published_date") or ""))
        except Exception as exc:  # noqa: BLE001 - 单源失败如实记录，不冒充 0
            errors.append(f"{source}: {type(exc).__name__}: {exc}")
            counts[source] = 0
    total = sum(counts.values())
    if not as_of:
        as_of = datetime.now().date().isoformat()
    summary = f"认证车主口碑 {total} 条（汽车之家 {counts.get('autohome', 0)} / 懂车帝 {counts.get('dongchedi', 0)}）"
    if errors:
        summary += "；错误：" + "；".join(errors)
    receipt = _receipt(
        "RCPT-REP", model, "REP", total, _date(as_of), "reputation_review",
        "reputation_data_mcp/reputation_search_source_reviews", summary,
        "supported" if total else "empty", "；".join(errors),
    )
    if errors and total == 0:
        status = "error"
    elif errors:
        status = "partial"
    else:
        status = "ok" if total else "empty"
    return _level("rep", receipt, status, total, "；".join(errors), sources=counts)


def social_mcp(model: str) -> dict[str, Any]:
    """社媒 MCP 只读工具；禁止 collect_model_hot_comments 等写库工具。"""

    data = _mcp_tool_call(
        "social", "search_social_posts",
        {"platform": "douyin", "keyword": normalize_model_name(model),
         "time_range": "month", "limit": 20, "sort": "relevance"},
    )
    posts = [
        post for post in (data.get("posts") or [])
        if isinstance(post, dict) and _mentions(
            model, post.get("title"), post.get("content"),
            post.get("summary"), post.get("text"),
        )
    ]
    count = len(posts)
    as_of = datetime.now().date().isoformat()
    receipt = _receipt(
        "RCPT-SOC", model, "SOC", count, as_of, "social_comment",
        "social_media_data_mcp/search_social_posts",
        f"社媒 MCP 只读检索 {count} 条（抖音；非车主样本）",
        "supported" if count else "empty",
    )
    return _level("soc", receipt, "ok" if count else "empty", count,
                  platform="douyin", sample_scope="非车主样本")


def web_fallback(model: str) -> dict[str, Any]:
    """联网检索兜底；结果只作补充回执，不并入认证/社媒计数。"""

    from tools.search_layer import get_router

    response = get_router().search(f"{normalize_model_name(model)} 车主 口碑 评价", count=5)
    items = [
        item for item in (response.results or [])
        if isinstance(item, dict) and _mentions(
            model, item.get("title"), item.get("snippet"),
            item.get("summary"), item.get("content"),
        )
    ]
    count = len(items) if response.ok else 0
    error = "" if response.ok else str(response.error or "联网检索失败")
    receipt = _receipt(
        "RCPT-WEB", model, "WEB", count, datetime.now().date().isoformat(),
        "reputation_review", "web_search", f"联网兜底 {count} 条", "supported" if count else "empty", error,
    )
    status = "ok" if count else ("error" if error else "empty")
    return _level("web", receipt, status, count, error)


def run_reputation_chain(
    model: str,
    *,
    kb: Callable[[str], dict[str, Any]] | None = None,
    bci: Callable[[str], dict[str, Any]] | None = None,
    rep: Callable[[str], dict[str, Any]] | None = None,
    soc: Callable[[str], dict[str, Any]] | None = None,
    web: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """严格按 KB → BCI → REP → SOC → WEB 走完；每级都留回执。"""

    runners = (
        ("kb", kb or kb_gate), ("bci", bci or bci_social),
        ("rep", rep or certified_reputation), ("soc", soc or social_mcp),
        ("web", web or web_fallback),
    )
    levels: dict[str, dict[str, Any]] = {}
    receipts: list[dict[str, Any]] = []
    for name, runner in runners:
        try:
            result = runner(model)
        except Exception as exc:  # noqa: BLE001 - 单级异常不能当 0 命中
            receipt = _receipt(
                f"RCPT-{name.upper()}", model, name.upper(), 0,
                datetime.now().date().isoformat(), "reputation_review", name,
                f"{name} 检索失败：{type(exc).__name__}: {exc}", "error", str(exc),
            )
            result = _level(name, receipt, "error", 0, f"{type(exc).__name__}: {exc}")
        levels[name] = result
        receipts.append(result["receipt"])

    errors = [name for name, item in levels.items() if item.get("status") == "error"]
    # KB 是前置门，不是四级口碑源；其不可达只记回执，不参与 no_data 判定。
    blocking_errors = [name for name in ("bci", "rep", "soc", "web")
                       if levels[name].get("status") == "error"]
    total_hits = sum(
        int(levels[name].get("count") or 0)
        for name in ("bci", "rep", "soc", "web")
    )
    if blocking_errors:
        status = "blocked" if total_hits == 0 else "partial"
    elif total_hits == 0:
        status = "no_data"
    else:
        status = "ok"

    certified = levels["rep"]
    social = levels["bci"]
    chain_text = " → ".join(
        f"{name}:{levels[name].get('count', 0)}" + (f"({levels[name].get('status')})" if levels[name].get("status") == "error" else "")
        for name in ("kb", "bci", "rep", "soc", "web")
    )
    return {
        "model": normalize_model_name(model),
        "status": status,
        "chain": chain_text,
        "levels": levels,
        "receipts": receipts,
        "certified": {
            "count": int(certified.get("count") or 0),
            "sources": certified.get("sources") or {},
            "status": certified.get("status"),
            "receipt_id": certified.get("receipt_id"),
            "as_of": certified.get("as_of"),
            "note": "认证车主口径（汽车之家/懂车帝），不含社媒",
        },
        "social": {
            "count": int(social.get("count") or 0),
            "platforms": social.get("platforms") or {},
            "time_window": social.get("time_window") or {},
            "status": social.get("status"),
            "receipt_id": social.get("receipt_id"),
            "as_of": social.get("as_of"),
            "sample_scope": "非车主样本",
            "note": "bci.comment_item 社媒评论，不得冒充车主口碑",
        },
        "errors": errors,
    }


def _upsert_cell(matrix: dict[str, Any], model: str, dimension: str, **fields: Any) -> dict[str, Any]:
    cell = next(
        (item for item in matrix.setdefault("cells", [])
         if item.get("model") == model and item.get("dimension") == dimension),
        None,
    )
    if cell is None:
        cell = {"model": model, "dimension": dimension}
        matrix["cells"].append(cell)
    cell.update(fields)
    cell.pop("source_tier", None)
    return cell


def enrich_matrix_reputation(
    matrix: dict[str, Any], models: list[str] | None = None, **runners: Any,
) -> dict[str, Any]:
    """把认证/社媒两张表分别写入矩阵，并追加五级回执。"""

    names = models or [
        str(item.get("name")) for item in matrix.get("models") or []
        if item.get("name")
    ]
    known = {str(item.get("name")) for item in matrix.setdefault("dimensions", []) if isinstance(item, dict)}
    for dimension in REPUTATION_DIMENSIONS:
        if dimension not in known:
            matrix["dimensions"].append({"name": dimension, "category": "reputation"})

    evidence = matrix.setdefault("evidence", [])
    evidence_ids = {str(item.get("id")) for item in evidence if isinstance(item, dict)}
    summary: dict[str, Any] = {}
    for model in names:
        result = run_reputation_chain(model, **runners)
        summary[model] = result
        for receipt in result["receipts"]:
            if receipt["id"] not in evidence_ids:
                evidence.append(receipt)
                evidence_ids.add(receipt["id"])

        cert = result["certified"]
        cert_count = int(cert["count"])
        if cert_count:
            _upsert_cell(
                matrix, model, "认证车主口碑",
                value=cert_count, unit="条", status="single_source",
                receipt_id=cert["receipt_id"], as_of=cert["as_of"],
                source_type="online", evidence_origin="p2_fallback",
                note=(
                    f"认证车主口径｜汽车之家 {int((cert['sources'] or {}).get('autohome', 0))} 条 / "
                    f"懂车帝 {int((cert['sources'] or {}).get('dongchedi', 0))} 条；不含社媒"
                ),
            )
        else:
            reason = "认证车主口碑 0 命中；" + result["chain"]
            cert_status = "na" if cert.get("status") in ("empty", "ok") else "insufficient"
            if cert_status == "insufficient":
                reason = "认证车主口碑未能确认（" + str(cert.get("status")) + "）；" + result["chain"]
            _upsert_cell(
                matrix, model, "认证车主口碑",
                value="", unit="条", status=cert_status,
                receipt_id=cert["receipt_id"], as_of=cert["as_of"],
                source_type="online", missing_reason=reason, note=reason,
            )

        social = result["social"]
        social_count = int(social["count"])
        platform_text = " / ".join(
            f"{label} {int((social['platforms'] or {}).get(code, 0)):,}"
            for code, label in PLATFORMS
        )
        window = social.get("time_window") or {}
        if social_count:
            _upsert_cell(
                matrix, model, "社媒声量",
                value=social_count, unit="条", status="single_source",
                receipt_id=social["receipt_id"], as_of=social["as_of"],
                source_type="online", evidence_origin="p2_fallback",
                sample_scope="非车主样本",
                note=(
                    f"非车主样本｜{platform_text}；时间窗 {window.get('from') or '-'} ~ "
                    f"{window.get('to') or '-'}；不等同认证车主口碑"
                ),
            )
        else:
            reason = "社媒声量 0 命中；" + result["chain"]
            social_status = "na" if social.get("status") in ("empty", "ok") else "insufficient"
            if social_status == "insufficient":
                reason = "社媒声量未能确认（" + str(social.get("status")) + "）；" + result["chain"]
            _upsert_cell(
                matrix, model, "社媒声量",
                value="", unit="条", status=social_status,
                receipt_id=social["receipt_id"], as_of=social["as_of"],
                source_type="online", missing_reason=reason, note=reason,
                sample_scope="非车主样本",
            )
    matrix["reputation_chain"] = summary
    return summary
