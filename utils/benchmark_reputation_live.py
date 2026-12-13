# -*- coding: utf-8 -*-
"""S3 波2：口碑真源，只做免费三段（知识库 → bci 社媒 → 本地垂媒插件）。

范围与硬约束：

- 本轮不联网采集、不调大模型、不启用社媒插件；只走三段免费源：
  1. 知识库检索：本机门户网关（127.0.0.1:18982），不可达时降级到 146 WeKnora；
  2. ``bci.comment_item`` 只读：小红书/抖音/微博评论，按车系名匹配；
  3. 本地垂媒插件（127.0.0.1:7860）：汽车之家 / 懂车帝认证车主口碑。
- 矩阵「口碑」格只写**认证车主**口径（汽车之家 + 懂车帝）；社媒评论是
  「非车主样本」，只作旁证写进 note，不并入格值（沿用
  ``utils/benchmark_reputation_chain.py`` 的两张表分开判定口径）。
- 免费三段跑完仍无认证口碑时，``missing_status`` 记 ``tier_exhausted_free_only``，
  不得判成「无口碑」；联网检索和社媒插件留待后续波次。
- 开关隔离：本模块只被 ``scripts/build_wave2_reputation.py`` 显式调用；
  ``scripts/run_benchmark_offline.py`` 默认 ``--source fixtures``，不导入本模块。
"""

from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent

DIMENSION = "口碑"
FREE_ONLY_REASON = "tier_exhausted_free_only"

AH_SOURCE = "autohome"
DC_SOURCE = "dongchedi"
SOURCE_LABELS = {AH_SOURCE: "汽车之家", DC_SOURCE: "懂车帝"}
SOURCE_TABLES = {
    AH_SOURCE: "public.autohome_koubei",
    DC_SOURCE: "public.dongchedi_koubei",
}

LOCAL_BASE_URL = "http://127.0.0.1:7860"
REPUTATION_PLUGIN_ID = "reputation"
REPUTATION_TOOL = "reputation_search_source_reviews"

# 口碑不存在 P0 申报 / P1 官方配置来源，P2 降级必须留穷尽证明。
P0_ATTEMPT = {
    "tier": "P0",
    "source": "miit.ods_pz_detail_info / miit.autohome_newcar_specs",
    "query": "认证车主口碑/评价字段",
    "result": "no_field",
}
P1_ATTEMPT = {
    "tier": "P1",
    "source": "oem_config",
    "query": "认证车主口碑",
    "result": "not_configured",
}

# 知识库命中必须能对上车型，否则只是「口碑/车主」关键词伪相关（如 问界M8 报告）。
MODEL_ALIASES: dict[str, tuple[str, ...]] = {
    "Ray7": ("ray7", "埃安ray7"),
    "银河TT": ("银河tt", "吉利银河tt", "ttultra", "tt ultra"),
    "长安启源A06": ("a06", "启源a06", "长安启源a06"),
    "日产N7": ("n7", "日产n7", "nissan n7"),
}


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def model_key(name: str) -> str:
    return hashlib.sha1(str(name).encode("utf-8")).hexdigest()[:8]


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _date(value: Any) -> str:
    text = str(value or "")
    match = re.match(r"(20\d{2}-\d{2}-\d{2})", text)
    return match.group(1) if match else ""


def _http_get_json(path: str, params: dict[str, Any] | None = None,
                   timeout: float = 90.0, base_url: str = LOCAL_BASE_URL) -> dict[str, Any]:
    url = base_url.rstrip("/") + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _receipt(rid: str, kind: str, source: str, source_name: str,
             summary: str, as_of: str, count: int,
             quote: str = "", tier: str = "P2") -> dict[str, Any]:
    return {
        "id": rid,
        "source_kind": kind,
        "source": source,
        "source_name": source_name,
        "source_type": "online",
        "tier": tier,
        "entities": [],
        "summary": summary,
        "quote": quote[:300],
        "published_at": as_of,
        "retrieved_at": _now(),
        "verdict": "supported" if count else "empty",
        "provenance_verified": True,
        "relevance": "有效证据" if count else "无命中",
        "count": int(count),
    }


def _mentions_model(model: str, text: str) -> bool:
    """标题/摘要是否真的提到该车系；纯关键词『口碑』不算。"""

    haystack = str(text or "").lower()
    for alias in MODEL_ALIASES.get(model, (model.lower(),)):
        if alias.isascii():
            if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", haystack):
                return True
        elif alias in haystack:
            return True
    return False


# ---------------------------------------------------------------------------
# 第 1 段：知识库
# ---------------------------------------------------------------------------

def kb_probe(
    model: str,
    *,
    gateway_search: Callable[[str], dict[str, Any]] | None = None,
    weknora_search: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """先走门户网关；网关不可达/0 命中时再走 146 WeKnora。

    WeKnora 只有 strong_count 算知识命中，weak 召回按既有口径不算证据。
    """

    query = f"{model} 口碑 车主评价"
    from utils.benchmark_reputation_chain import _ensure_env

    _ensure_env()
    if gateway_search is None:
        from knowledge.gateway_client import PortalGatewayClient

        gateway_search = PortalGatewayClient().search
    if weknora_search is None:
        from knowledge.weknora import search_weknora

        weknora_search = search_weknora
    attempts: list[dict[str, Any]] = []
    count = 0
    status = "empty"
    try:
        payload = gateway_search(query)
        items = [row for row in payload.get("items") or [] if isinstance(row, dict)]
        total = int(payload.get("count") or len(items))
        strong_items = [row for row in items if row.get("relevance") == "strong"]
        strong = int(payload.get("strong_count") if payload.get("strong_count") is not None
                     else len(strong_items))
        weak = int(payload.get("weak_count") or max(total - strong, 0))
        mentioned = [row for row in strong_items
                     if _mentions_model(model, f"{row.get('title') or ''} {row.get('snippet') or ''}")]
        mentioned_ids = {id(row) for row in mentioned}
        rejected = [str(row.get("title") or "")[:80] for row in strong_items
                    if id(row) not in mentioned_ids]
        # 只有 strong 且真提到该车系，才算知识命中；weak / 关键词伪相关不算证据。
        count = len(mentioned)
        status = "ok" if count else ("strong_irrelevant" if strong else
                                     ("weak_only" if total else "empty"))
        attempts.append({
            "backend": "portal_gateway", "ok": True, "status": status,
            "count": total, "strong_count": strong, "weak_count": weak,
            "model_matched": count,
            "titles": [str(row.get("title") or "")[:80] for row in mentioned][:5],
            "strong_rejected_titles": rejected[:5],
        })
    except Exception as exc:  # noqa: BLE001 - 单段失败如实记录，不当 0 命中
        status = "error"
        attempts.append({"backend": "portal_gateway", "ok": False,
                         "status": "error",
                         "error": f"{type(exc).__name__}: {exc}"[:200]})
    if count == 0 and weknora_search is not None:
        try:
            payload = weknora_search(query)
            strong = int(payload.get("strong_count") or 0)
            weak = int(payload.get("weak_count") or 0)
            wk_status = str(payload.get("status") or ("ok" if strong else "empty"))
            attempts.append({"backend": "weknora", "ok": True,
                             "status": wk_status, "strong_count": strong,
                             "weak_count": weak,
                             "knowledge_bases": payload.get("knowledge_bases")})
            gw_strong = sum(int(item.get("strong_count") or 0) for item in attempts
                            if item.get("backend") == "portal_gateway")
            if strong:
                count = strong
                status = "ok"
            elif wk_status in ("error", "timeout"):
                status = "strong_irrelevant" if gw_strong else "error"
            else:
                status = "strong_irrelevant" if gw_strong else "empty"
                count = 0
        except Exception as exc:  # noqa: BLE001
            attempts.append({"backend": "weknora", "ok": False,
                             "status": "error",
                             "error": f"{type(exc).__name__}: {exc}"[:200]})
            gw_strong = sum(int(item.get("strong_count") or 0) for item in attempts
                            if item.get("backend") == "portal_gateway")
            status = "strong_irrelevant" if gw_strong else "error"
    receipt = _receipt(
        f"RCPT-W2-KB-{model_key(model)}", "reputation_review", "knowledge_gate",
        "知识库检索（门户网关 → WeKnora）",
        f"知识库检索「{query}」强命中 {count} 条；段落状态 {status}",
        datetime.now().date().isoformat(), count, query,
    )
    return {"level": "kb", "query": query, "status": status, "count": count,
            "attempts": attempts, "receipt": receipt}


# ---------------------------------------------------------------------------
# 第 2 段：bci.comment_item
# ---------------------------------------------------------------------------

def bci_probe(
    model: str,
    *,
    conn_factory: Callable[[], Any] | None = None,
    series_keys: Callable[[str], list[str]] | None = None,
) -> dict[str, Any]:
    """按车系名匹配 bci 评论，只统计抖音/小红书/微博三平台。"""

    from utils.benchmark_reputation_chain import bci_series_keys as default_keys

    keys = (series_keys or default_keys)(model)
    conn = (conn_factory or _bci_connect)()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT i.platform, count(*), min(i.captured_at), max(i.captured_at)
                   FROM bci.comment_item i
                   JOIN bci.comment_task t ON t.task_id = i.task_id
                   WHERE lower(replace(t.series_name, ' ', '')) = ANY(%s)
                     AND i.platform = ANY(%s)
                   GROUP BY 1""",
                (keys, ["dy", "xhs", "wb"]),
            )
            rows = cur.fetchall()
    finally:
        conn.close()

    platforms: dict[str, int] = {}
    windows: list[Any] = []
    for platform, count, min_at, max_at in rows:
        platforms[str(platform)] = platforms.get(str(platform), 0) + int(count or 0)
        windows.extend([item for item in (min_at, max_at) if item])
    total = sum(platforms.values())
    as_of = _date(max(windows)) if windows else datetime.now().date().isoformat()
    window = {"from": str(min(windows))[:19] if windows else "",
              "to": str(max(windows))[:19] if windows else ""}
    receipt = _receipt(
        f"RCPT-W2-BCI-{model_key(model)}", "social_comment", "bci.comment_item",
        "抖音/小红书/微博评论（非车主样本）",
        f"{model} 社媒评论 {total} 条（匹配键 {keys}）；时间窗 {window['from'] or '-'} ~ {window['to'] or '-'}",
        as_of, total,
    )
    return {"level": "bci", "status": "ok" if total else "empty",
            "count": total, "platforms": platforms,
            "series_keys": keys, "time_window": window, "receipt": receipt}


def _bci_connect() -> Any:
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
    conn.set_session(readonly=True)
    return conn


# ---------------------------------------------------------------------------
# 第 3 段：本地垂媒插件（7860 → 146 口碑 MCP）
# ---------------------------------------------------------------------------

def plugin_status(http_get: Callable[..., dict[str, Any]] | None = None) -> dict[str, Any]:
    getter = http_get or _http_get_json
    try:
        payload = getter("/api/mcp-plugins", timeout=20)
    except Exception as exc:  # noqa: BLE001
        return {"ready": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
    plugin = next(
        (item for item in payload.get("plugins") or []
         if isinstance(item, dict) and item.get("id") == REPUTATION_PLUGIN_ID),
        {},
    )
    tools = list(plugin.get("tools") or [])
    return {
        "ready": plugin.get("status") == "ready",
        "status": plugin.get("status"),
        "url": plugin.get("url"),
        "tool_count": plugin.get("tool_count"),
        "has_tool": any(str(item).endswith(REPUTATION_TOOL) for item in tools),
    }


def rep_probe(
    model: str,
    *,
    http_get: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """7860 → 口碑 MCP：汽车之家 / 懂车帝各查一次，取 total_count 与最新发布日。"""

    getter = http_get or _http_get_json
    counts: dict[str, int] = {}
    latest: dict[str, str] = {}
    series_ids: dict[str, Any] = {}
    errors: dict[str, str] = {}
    version = ""
    for source in (AH_SOURCE, DC_SOURCE):
        try:
            payload = getter(
                "/api/reputation/reviews",
                params={"model": model, "source": source, "limit": 5}, timeout=90,
            )
            if payload.get("success") is not True:
                raise RuntimeError(str(payload.get("error") or "口碑接口未返回 success"))
            counts[source] = int(payload.get("total_count") or 0)
            version = version or str(payload.get("data_version") or "")
            items = [row for row in payload.get("items") or [] if isinstance(row, dict)]
            dates = [_date(row.get("published_date") or row.get("updated_at")) for row in items]
            latest[source] = max([item for item in dates if item], default="")
            series_ids[source] = sorted({row.get("series_id") for row in items
                                         if row.get("series_id") is not None})
        except Exception as exc:  # noqa: BLE001 - 单源失败不能冒充 0
            counts[source] = 0
            latest[source] = ""
            errors[source] = f"{type(exc).__name__}: {exc}"[:200]
    total = sum(counts.values())
    as_of = max([item for item in latest.values() if item], default="") or datetime.now().date().isoformat()

    receipts: dict[str, dict[str, Any]] = {}
    for source in (AH_SOURCE, DC_SOURCE):
        count = int(counts.get(source) or 0)
        receipts[source] = _receipt(
            f"RCPT-W2-REP-{model_key(model)}-{'AH' if source == AH_SOURCE else 'DC'}",
            "reputation_review",
            f"{SOURCE_TABLES[source]} / {LOCAL_BASE_URL}/api/reputation/reviews",
            f"{SOURCE_LABELS[source]}认证车主口碑",
            f"{SOURCE_LABELS[source]}认证车主口碑 {count} 条；最新发布 "
            f"{latest.get(source) or '-'}；批次 {version[:8] or '-'}",
            latest.get(source) or as_of, count,
            f"model={model}; source={source}; series_id={series_ids.get(source)}",
        )
    status = "error" if len(errors) == 2 else ("partial" if errors else ("ok" if total else "empty"))
    return {
        "level": "rep", "status": status, "count": total,
        "sources": counts, "latest": latest, "series_ids": series_ids,
        "errors": errors, "data_version": version, "receipts": receipts,
        "queries": len(counts),
    }


# ---------------------------------------------------------------------------
# 组装单元格与 diff
# ---------------------------------------------------------------------------

def build_cell(model: str, kb: dict[str, Any], bci: dict[str, Any],
               rep: dict[str, Any]) -> dict[str, Any]:
    """认证车主口碑格；三段全空时落 na + tier_exhausted_free_only。"""

    total = int(rep.get("count") or 0)
    sources = rep.get("sources") or {}
    ah = int(sources.get(AH_SOURCE) or 0)
    dc = int(sources.get(DC_SOURCE) or 0)
    bci_total = int(bci.get("count") or 0)
    kb_count = int(kb.get("count") or 0)
    latest = max([item for item in (rep.get("latest") or {}).values() if item], default="")
    version = str(rep.get("data_version") or "")[:8] or "-"
    platform_text = " / ".join(
        f"{label} {int(counts):,}" for label, counts in
        (("抖音", (bci.get("platforms") or {}).get("dy", 0)),
         ("小红书", (bci.get("platforms") or {}).get("xhs", 0)),
         ("微博", (bci.get("platforms") or {}).get("wb", 0)))
    )
    note = (
        f"认证车主口径（汽车之家 {ah:,} / 懂车帝 {dc:,}）；平台评分字段存在但未统一折算，"
        f"不输出合并情感分；旁证：社媒 {bci_total:,} 条（{platform_text}，非车主样本，不并入）；"
        f"知识库强命中 {kb_count}；口碑批次 {version}"
    )
    if total:
        receipt_ids = [
            rep["receipts"][source]["id"]
            for source in (AH_SOURCE, DC_SOURCE)
            if int(sources.get(source) or 0) > 0
        ]
        return {
            "model": model,
            "dimension": DIMENSION,
            "value": str(total),
            "unit": "条",
            "status": "confirmed" if len(receipt_ids) >= 2 else "single_source",
            "receipt_id": receipt_ids,
            "as_of": latest or datetime.now().date().isoformat(),
            "note": note,
            "evidence_origin": "p2_fallback",
            "missing_reason": "",
            "source_tier": "P2",
            "source_type": "online",
            "source_attempts": [dict(P0_ATTEMPT), dict(P1_ATTEMPT)],
            "downgraded": True,
            "downgrade_reason": "口碑只存在于 P2 认证车主/社媒样本；P0 申报与 P1 官方配置无此字段",
        }
    reason = (
        f"{FREE_ONLY_REASON}：认证车主口碑 0（汽车之家 0/懂车帝 0）；"
        f"知识库强命中 0（{_kb_brief(kb)}）；社媒 {bci_total:,} 条为非车主样本不并入；"
        "免费三段已穷尽，联网检索与社媒插件本轮未启用，不得判为『无口碑』"
    )
    return {
        "model": model,
        "dimension": DIMENSION,
        "value": "na",
        "unit": "条",
        "status": "na",
        "receipt_id": [],
        "as_of": datetime.now().date().isoformat(),
        "note": reason + "｜" + note,
        "evidence_origin": "p2_fallback",
        "missing_reason": reason,
        "source_tier": "missing",
        "source_type": "missing",
        "source_attempts": [dict(P0_ATTEMPT), dict(P1_ATTEMPT)],
        "downgraded": True,
        "downgrade_reason": "免费口段未命中，保留缺口待联网/社媒插件补齐",
        "missing_status": FREE_ONLY_REASON,
    }


def _kb_brief(kb: dict[str, Any]) -> str:
    parts = []
    for item in kb.get("attempts") or []:
        backend = item.get("backend")
        if item.get("ok"):
            parts.append(f"{backend}={item.get('status')}"
                         f"(strong {item.get('strong_count', item.get('count', 0))})")
        else:
            parts.append(f"{backend}=error")
    return "；".join(parts) or "未执行"


def apply_wave2(matrix: dict[str, Any], probes: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """把口碑格写回矩阵；只动 ``口碑`` 一格/车，其他维度原样。"""

    evidence = matrix.setdefault("evidence", [])
    known = {str(item.get("id")) for item in evidence if isinstance(item, dict)}
    replaced = 0
    added = 0
    cells: list[dict[str, Any]] = []
    for model, probe in probes.items():
        rep = probe["rep"]
        for source, receipt in (rep.get("receipts") or {}).items():
            if receipt["id"] not in known:
                receipt["entities"] = [model]
                evidence.append(receipt)
                known.add(receipt["id"])
        cell = build_cell(model, probe["kb"], probe["bci"], rep)
        cells.append(cell)
        target = next(
            (item for item in matrix.setdefault("cells", [])
             if item.get("model") == model and item.get("dimension") == DIMENSION),
            None,
        )
        if target is None:
            matrix["cells"].append(dict(cell))
            added += 1
        else:
            target.update(cell)
            replaced += 1
    return {"cells": cells, "replaced": replaced, "added": added}


def build_wave2_diff(baseline: dict[str, Any], result: dict[str, Any],
                     probes: dict[str, dict[str, Any]],
                     plugin: dict[str, Any] | None = None) -> dict[str, Any]:
    """逐格对照 fixtures 基线；同时给出三级命中率（带分母）。"""

    base_cells = {
        (str(cell.get("model")), str(cell.get("dimension"))): cell
        for cell in baseline.get("cells") or []
    }
    rows = []
    counts = {"na_to_value": 0, "value_to_na_value": 0, "value_changed": 0,
              "unchanged": 0, "added": 0, "still_missing": 0}
    for cell in result["cells"]:
        base = base_cells.get((cell["model"], cell["dimension"]))
        base_value = str((base or {}).get("value") or "").strip()
        base_na = (base or {}).get("status") in ("na", "missing", None, "")
        live_na = cell["status"] == "na"
        if base is None:
            change = "新增格"
            counts["added"] += 1
        elif base_na and not live_na:
            change = "由缺转有"
            counts["na_to_value"] += 1
        elif not base_na and live_na:
            change = "由有转缺"
            counts["value_to_na_value"] += 1
        elif base_na and live_na:
            change = "仍缺"
            counts["still_missing"] += 1
        elif base_value == str(cell["value"]):
            change = "值相同"
            counts["unchanged"] += 1
        else:
            change = "值变化"
            counts["value_changed"] += 1
        rows.append({
            "model": cell["model"],
            "dimension": cell["dimension"],
            "baseline": {"value": base_value, "status": (base or {}).get("status")},
            "live": {"value": cell["value"], "status": cell["status"],
                     "missing_reason": cell.get("missing_reason", "")},
            "change": change,
        })

    kb_queries = sum(len(probe["kb"].get("attempts") or []) for probe in probes.values())
    kb_cars = sum(1 for probe in probes.values() if probe["kb"]["count"] > 0)
    bci_cars = sum(1 for probe in probes.values() if probe["bci"]["count"] > 0)
    rep_queries = sum(int(probe["rep"].get("queries") or 0) for probe in probes.values())
    rep_cars = sum(1 for probe in probes.values() if probe["rep"]["count"] > 0)
    bci_total = sum(probe["bci"]["count"] for probe in probes.values())
    rep_total = sum(probe["rep"]["count"] for probe in probes.values())
    platforms: dict[str, int] = {}
    for probe in probes.values():
        for code, count in (probe["bci"].get("platforms") or {}).items():
            platforms[code] = platforms.get(code, 0) + int(count)
    return {
        "generated_at": _now(),
        "wave": "S3-WAVE2",
        "dimension": DIMENSION,
        "scope": "免费三段：知识库 + bci 社媒 + 146 认证车主口碑；不联网、不调大模型、不启用社媒插件",
        "tiers": {
            "kb": {
                "queries": kb_queries,
                "cars_queried": len(probes),
                "cars_with_strong_hits": kb_cars,
                "strong_hits": sum(probe["kb"]["count"] for probe in probes.values()),
                "strong_rejected": sum(
                    len(attempt.get("strong_rejected_titles") or [])
                    for probe in probes.values() for attempt in probe["kb"].get("attempts") or []),
                "gateway_ok": all(
                    any(attempt.get("backend") == "portal_gateway" and attempt.get("ok")
                        for attempt in probe["kb"].get("attempts") or [])
                    for probe in probes.values()) if probes else False,
                "detail": {m: probe["kb"] for m, probe in probes.items()},
            },
            "bci": {
                "queries": len(probes),
                "cars_matched": bci_cars,
                "comments": bci_total,
                "platforms": platforms,
                "detail": {m: {k: probe["bci"].get(k) for k in
                               ("status", "count", "platforms", "series_keys", "time_window")}
                           for m, probe in probes.items()},
            },
            "rep": {
                "queries": rep_queries,
                "cars_matched": rep_cars,
                "comments": rep_total,
                "sources": {m: probe["rep"].get("sources") for m, probe in probes.items()},
                "data_version": next((probe["rep"].get("data_version") for probe in probes.values()
                                      if probe["rep"].get("data_version")), ""),
                "plugin": plugin or {},
            },
        },
        "cells": rows,
        "value_to_na_cells": [row for row in rows if row["change"] == "由有转缺"],
        "na_to_value_cells": [row["model"] for row in rows if row["change"] == "由缺转有"],
        "summary": counts,
        "missing_reasons": {FREE_ONLY_REASON: sum(
            1 for probe in probes.values() if probe["rep"]["count"] == 0)},
    }


def probe_all(models: list[str], *, gateway_search=None, weknora_search=None,
              http_get=None, conn_factory=None,
              plugin: dict[str, Any] | None = None) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    plugin = plugin or (plugin_status(http_get) if http_get else plugin_status())
    probes: dict[str, dict[str, Any]] = {}
    for model in models:
        rep = rep_probe(model, http_get=http_get) if http_get else rep_probe(model)
        rep["plugin"] = plugin
        if not plugin.get("ready"):
            rep["status"] = "error"
            rep["errors"]["plugin"] = f"口碑插件未就绪：{plugin.get('status') or plugin.get('error')}"
        probes[model] = {
            "kb": kb_probe(model, gateway_search=gateway_search, weknora_search=weknora_search),
            "bci": bci_probe(model, conn_factory=conn_factory),
            "rep": rep,
        }
    return probes, plugin


__all__ = [
    "DIMENSION", "FREE_ONLY_REASON", "apply_wave2", "bci_probe", "build_cell",
    "build_wave2_diff", "kb_probe", "plugin_status", "probe_all", "rep_probe",
]
