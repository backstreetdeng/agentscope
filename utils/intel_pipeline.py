# -*- coding: utf-8 -*-
"""产业情报查询 DAG（INTEL-001，2026-12-06）。

八节点：语义 → 采集/发现 → 去重 → 清洗 → 分级 → 回读 → 门禁 → 汇总。
复用 `utils/research_dag.ResearchDAG`：显式依赖、条件跳过、动态补采（insert_before）、
单节点重跑（only/rerun）、trace 可还原。

边界：
- 节点只通过 `utils/intel_sources.py` 这一份线路注册表取产物适配器，不硬编码文件名；
- 采集复用 `scripts/industry_intel_mvp.py`，不新建采集器；
- 不写库；门户回读只读回执，不执行上传；
- 不猜：语义不明确直接返回 clarify，下游节点条件跳过。
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from utils import intel_semantic as sem
from utils import intel_sources as src
from utils.research_dag import ResearchDAG

ROOT = Path(__file__).resolve().parents[1]
OUTPUT_ROOT = ROOT / "outputs" / "intel-query"
MAX_ARTIFACT_AGE_DAYS = 7


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _clip(value: Any, limit: int = 300) -> str:
    text = str(value or "").strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def _has_artifacts(line: str, day: str) -> bool:
    return bool(day) and src.artifact_exists(line, day)


def _resolve_days(lines: list[str], preferred: str | None) -> dict[str, str]:
    """每条线路取「有产物的最近一天」；显式日期优先。"""
    days = src.available_days()
    out: dict[str, str] = {}
    for line in lines:
        if line in src.DB_LINES:
            out[line] = "db"
            continue
        if preferred and src.queryable_artifact_exists(line, preferred):
            out[line] = preferred
            continue
        found = ""
        for day in reversed(days):
            if src.queryable_artifact_exists(line, day):
                found = day
                break
        out[line] = found
    return out


def _line_age(day: str) -> int | None:
    return src.line_freshness(day).get("age_days") if day else None


def _run_collect(lines: list[str], timeout: int = 1800) -> tuple[int, str]:
    flags = src.collect_command(lines)
    if flags is None:
        return 2, "无可执行的采集命令"
    cmd = [sys.executable, "-B", str(src.MVP_SCRIPT), *flags]
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, env=env, timeout=timeout)
    out = (proc.stdout or b"").decode("utf-8", "replace")[-1500:]
    err = (proc.stderr or b"").decode("utf-8", "replace")[-800:]
    return proc.returncode, (out + "\n" + err).strip()


# ---------------------------------------------------------------------------
# 节点
# ---------------------------------------------------------------------------
async def _n0_semantic(ctx: dict[str, Any]) -> tuple[str, str]:
    parsed = sem.parse(ctx["question"])
    ctx["semantic"] = parsed
    ctx["clarify"] = "" if parsed["ok"] else parsed["clarify"]
    if parsed["ok"]:
        ctx["lines"] = parsed["slots"]["lines"]
        ctx["window"] = parsed["slots"]["time_window"]
    else:
        ctx["lines"] = (parsed.get("slots") or {}).get("lines") or []
        ctx["window"] = (parsed.get("slots") or {}).get("time_window") or {}
    ctx.setdefault("node_meta", {})["n0_semantic"] = {
        "metrics": {"lines": len(ctx["lines"])},
        "misses": ([{"reason": parsed["clarify"]}] if ctx["clarify"] else []),
    }
    if ctx["clarify"]:
        return "completed", f"需要澄清：{ctx['clarify']}"
    return "completed", (f"lines={ctx['lines']}; window={ctx['window'].get('label')}; "
                         f"output={parsed['slots']['output']}")


async def _n1_collect(ctx: dict[str, Any]) -> tuple[str, str]:
    lines = ctx["lines"]
    preferred = ctx.get("day") or None
    day_map = _resolve_days(lines, preferred)
    ctx["day_map"] = day_map
    missing = [line for line, day in day_map.items() if not day]
    stale = [line for line, day in day_map.items()
             if line not in src.DB_LINES and day
             and (_line_age(day) is None or (_line_age(day) or 0) > MAX_ARTIFACT_AGE_DAYS)]
    force = bool(ctx.get("force_collect")) or bool(ctx.get("rerun_node") == "n1_collect")
    to_collect = list(lines) if force else list(missing)
    if to_collect:
        ctx["collect"] = {"lines": to_collect, "returncode": None, "error": ""}
        try:
            code, output = _run_collect(to_collect)
        except subprocess.TimeoutExpired:
            code, output = 124, "采集超时"
        except Exception as exc:  # noqa: BLE001 - 采集失败如实记录
            code, output = 1, f"{type(exc).__name__}: {exc}"
        ctx["collect"].update({"returncode": code, "error": "" if code == 0 else output})
        if code == 0:
            day_map = _resolve_days(lines, preferred)
            ctx["day_map"] = day_map
        else:
            raise RuntimeError(f"补采失败 rc={code}: {_clip(output)}")
    ctx["node_meta"]["n1_collect"] = {
        "metrics": {"lines": len(lines), "collected": len(to_collect)},
        "misses": [{"line": line, "reason": "artifact_missing"}
                   for line, day in day_map.items() if not day],
    }
    summary = "；".join(f"{line}:{day or '无产物'}" for line, day in day_map.items())
    if stale and not force and not missing:
        return "skipped", f"产物仍新鲜（≤{MAX_ARTIFACT_AGE_DAYS} 天），不重复采集：{summary}"
    return "completed", f"产物定位：{summary}"


async def _n2_dedup(ctx: dict[str, Any]) -> tuple[str, str]:
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    duplicates: list[dict[str, str]] = []
    field_gaps: list[str] = []
    loaded_by_line: dict[str, int] = {}
    for line in ctx["lines"]:
        day = ctx.get("day_map", {}).get(line, "")
        loaded = src.load_line(line, day, ctx["window"])
        field_gaps.extend(loaded.get("field_gaps") or [])
        loaded_by_line[line] = len(loaded.get("items") or [])
        for item in loaded.get("items") or []:
            key = str(item.get("id") or item.get("url") or item.get("sha256") or "")
            if not key:
                key = item.get("sha256") or ""
            dedup_key = f"{line}:{key}" if key else ""
            if dedup_key and dedup_key in seen:
                duplicates.append({"line": line, "title": _clip(item.get("title"), 80),
                                   "key": dedup_key})
                continue
            if dedup_key:
                seen.add(dedup_key)
            items.append(item)
    ctx["items"] = items
    ctx["field_gaps"] = field_gaps
    slots = (ctx.get("semantic") or {}).get("slots") or {}
    terms = [t for t in (list(slots.get("models") or []) + list(slots.get("brands") or [])) if t]
    entity_filter = {"terms": terms, "before": len(items), "after": len(items)}
    if terms:
        filtered = [item for item in items
                    if any(term in str(item.get("title") or "") for term in terms)]
        items = filtered
        ctx["items"] = items
        entity_filter["after"] = len(items)
    ctx["entity_filter"] = entity_filter
    ctx.setdefault("node_meta", {})["n2_dedup"] = {
        "metrics": {"loaded": sum(loaded_by_line.values()), "kept": len(items),
                    "duplicates": len(duplicates), "by_line": loaded_by_line,
                    "entity_filter": entity_filter},
        "misses": field_gaps[:20],
    }
    extra = (f"；实体过滤 {entity_filter['before']}→{entity_filter['after']}"
             if terms else "")
    return "completed", (f"加载 {sum(loaded_by_line.values())}，去重后 {len(items)}；"
                         f"重复 {len(duplicates)}；字段缺口 {len(field_gaps)}{extra}")


async def _n3_clean(ctx: dict[str, Any]) -> tuple[str, str]:
    cleaned = 0
    for item in ctx["items"]:
        title = " ".join(str(item.get("title") or "").split())
        if title != item.get("title"):
            item["title"] = title
            cleaned += 1
        item["url"] = str(item.get("url") or "").strip()
    ctx.setdefault("node_meta", {})["n3_clean"] = {
        "metrics": {"items": len(ctx["items"]), "normalized": cleaned},
        "misses": [],
    }
    return "completed", f"清洗 {len(ctx['items'])} 条，规范化 {cleaned} 条"


async def _n4_grade(ctx: dict[str, Any]) -> tuple[str, str]:
    counts = {"L1": 0, "L2": 0, "L3": 0, "空": 0}
    for item in ctx["items"]:
        tier = str(item.get("tier") or "")
        counts[tier if tier in counts else "空"] += 1
    ctx["tier_counts"] = counts
    ctx.setdefault("node_meta", {})["n4_grade"] = {
        "metrics": counts, "misses": [],
    }
    return "completed", f"tier：L1 {counts['L1']}｜L2 {counts['L2']}｜L3 {counts['L3']}｜空 {counts['空']}"


async def _n5_readback(ctx: dict[str, Any]) -> tuple[str, str]:
    summary = {"PASS": 0, "FAIL": 0, "not_ingested": 0, "invalid": 0}
    for item in ctx["items"]:
        status = str(item.get("readback") or "invalid")
        summary[status if status in summary else "invalid"] += 1
        if status == "FAIL":
            item["gate_status"] = "failed"
        elif status == "invalid":
            item["gate_status"] = "failed"
        else:
            item["gate_status"] = "ok"
    ctx["readback_counts"] = summary
    ctx.setdefault("node_meta", {})["n5_readback"] = {
        "metrics": summary, "misses": [],
    }
    return "completed", (f"回读：PASS {summary['PASS']}｜FAIL {summary['FAIL']}｜"
                         f"未入库 {summary['not_ingested']}｜无效 {summary['invalid']}")


def _valid_sha(value: str) -> bool:
    text = str(value or "")
    return len(text) == 64 and all(c in "0123456789abcdef" for c in text.lower())


async def _n6_gate(ctx: dict[str, Any]) -> tuple[str, str]:
    """条目级 + 板块级门禁；在汇总之前全量校验，不静默通过。"""
    failures: list[str] = []
    failed_items: list[dict[str, str]] = []
    for idx, item in enumerate(ctx["items"], 1):
        problems: list[str] = []
        if not item.get("url"):
            problems.append("url 为空")
        if not _valid_sha(item.get("sha256") or ""):
            problems.append("sha256 无效")
        if item.get("readback") not in {"PASS", "FAIL", "not_ingested"}:
            problems.append("回读状态无效")
        if item.get("readback") == "FAIL":
            problems.append(f"回读不一致：{item.get('readback_detail')}")
        if str(item.get("tier") or "") not in {"L1", "L2", "L3"}:
            problems.append("tier 为空/非法")
        if problems:
            item["gate_status"] = "failed"
            failed_items.append({"title": _clip(item.get("title"), 80),
                                 "line": item.get("line"), "problems": "；".join(problems)})
            failures.append(f"#{idx} {item.get('line')}/{_clip(item.get('title'), 50)}: "
                            + "；".join(problems))
    empty_lines = []
    for line in ctx["lines"]:
        if not any(item.get("line") == line for item in ctx["items"]):
            empty_lines.append(line)
    passed = not failures
    ctx["gate"] = {
        "passed": passed,
        "checked": len(ctx["items"]),
        "failures": failures,
        "failed_items": failed_items,
        "empty_lines": empty_lines,
        "status": "passed" if passed else "blocked",
    }
    ctx.setdefault("node_meta", {})["n6_gate"] = {
        "metrics": {"checked": len(ctx["items"]), "failed": len(failed_items),
                    "empty_lines": len(empty_lines)},
        "misses": failures[:30],
    }
    text = f"检查 {len(ctx['items'])} 条，失败 {len(failed_items)}，空线路 {empty_lines or '无'}"
    if not passed:
        return "failed", text
    return "completed", text


async def _n7_assemble(ctx: dict[str, Any]) -> tuple[str, str]:
    items = sorted(ctx.get("items") or [], key=lambda i: (
        str(i.get("published_at") or ""), str(i.get("tier") or "")), reverse=True)
    ctx["result_items"] = items
    status = "clarify" if ctx.get("clarify") else (
        "blocked" if (ctx.get("gate") or {}).get("status") == "blocked"
        else ("empty" if not items else "ok"))
    ctx["result"] = {
        "status": status,
        "clarify": ctx.get("clarify") or "",
        "question": ctx["question"],
        "slots": (ctx.get("semantic") or {}).get("slots") or {},
        "days": ctx.get("day_map") or {},
        "items": items,
        "summary": {
            "items": len(items),
            "lines": {line: sum(1 for i in items if i.get("line") == line)
                      for line in ctx["lines"]},
            "tier": ctx.get("tier_counts") or {},
            "readback": ctx.get("readback_counts") or {},
            "duplicates": int((ctx.get("node_meta") or {}).get("n2_dedup", {})
                              .get("metrics", {}).get("duplicates") or 0),
            "field_gaps": len(ctx.get("field_gaps") or []),
            "entity_filter": ctx.get("entity_filter") or {},
        },
        "gate": ctx.get("gate") or {},
        "collect": ctx.get("collect") or {},
        "node_meta": ctx.get("node_meta") or {},
        "generated_at": _now(),
    }
    ctx.setdefault("node_meta", {})["n7_assemble"] = {
        "metrics": {"items": len(items)}, "misses": [],
    }
    return "completed", f"清单 {len(items)} 条；status={status}"


# ---------------------------------------------------------------------------
# 编排
# ---------------------------------------------------------------------------
def build_dag() -> ResearchDAG:
    dag = ResearchDAG()
    dag.add("n0_semantic", "语义槽位", [], _n0_semantic)
    dag.add("n1_collect", "采集/发现产物", ["n0_semantic"], _n1_collect,
            condition=lambda ctx: not ctx.get("clarify"),
            skip_reason="语义未明确，先回问用户")
    dag.add("n2_dedup", "去重", ["n1_collect"], _n2_dedup,
            condition=lambda ctx: not ctx.get("clarify"),
            skip_reason="语义未明确，先回问用户")
    dag.add("n3_clean", "清洗", ["n2_dedup"], _n3_clean,
            condition=lambda ctx: not ctx.get("clarify"),
            skip_reason="语义未明确，先回问用户")
    dag.add("n4_grade", "分级", ["n3_clean"], _n4_grade,
            condition=lambda ctx: not ctx.get("clarify"),
            skip_reason="语义未明确，先回问用户")
    dag.add("n5_readback", "sha256/回读", ["n4_grade"], _n5_readback,
            condition=lambda ctx: not ctx.get("clarify"),
            skip_reason="语义未明确，先回问用户")
    dag.add("n6_gate", "条目级+板块级门禁", ["n5_readback"], _n6_gate,
            condition=lambda ctx: not ctx.get("clarify"),
            skip_reason="语义未明确，先回问用户")
    dag.add("n7_assemble", "汇总清单", ["n6_gate"], _n7_assemble)
    return dag


async def run_intel_query(question: str, *, day: str | None = None,
                          force_collect: bool = False,
                          rerun_node: str = "") -> dict[str, Any]:
    started = time.monotonic()
    dag = build_dag()
    ctx: dict[str, Any] = {
        "question": question,
        "day": day,
        "force_collect": force_collect,
        "rerun_node": rerun_node,
        "node_meta": {},
        "_dag": dag,
    }
    await dag.run(ctx)
    elapsed_ms = int((time.monotonic() - started) * 1000)
    result = ctx.get("result") or {
        "status": "error", "question": question, "items": [], "gate": {},
    }
    result["trace"] = dag.trace_payload()
    result["elapsed_ms"] = elapsed_ms
    result["dag_nodes"] = [
        {"id": nid, "title": node["title"], "deps": node["deps"],
         "conditional": node["condition"] is not None}
        for nid, node in dag._nodes.items()
    ]
    result["skipped"] = [row["node_id"] for row in result["trace"] if row["status"] == "skipped"]
    result["failed_nodes"] = [row["node_id"] for row in result["trace"] if row["status"] == "failed"]
    if result["failed_nodes"] and result.get("status") == "ok":
        result["status"] = "blocked"
    return result


def save_result(result: dict[str, Any], *, tag: str = "query") -> Path:
    run_id = datetime.now().strftime("%Y%m%dT%H%M%S")
    out_dir = OUTPUT_ROOT / f"{run_id}-{tag}"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_dir
