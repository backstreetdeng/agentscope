# -*- coding: utf-8 -*-
"""深度调研 DAG 实测：3 题（车型/政策/销量+权益+口碑）对照纯公网基线。

运行（项目根）：
    ..\\Scripts\\python.exe -B scripts\\research_dag_benchmark.py

输出：outputs/MKT-002/20261206-dag-live/results.json | results.md | manifest.json
边界：只读取证，不写业务库、不提交 Git；报告正文不在本实测范围。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from utils.research_pipeline import run_pure_web_baseline, run_research  # noqa: E402

OUTPUT_DIR = ROOT / "outputs" / "MKT-002" / "20261206-dag-live"

QUESTIONS = [
    {
        "id": "q1_model",
        "type": "车型：公告参数 + 上险销量",
        "question": "理想L9 2026款公告参数与 2025-2026 年上险销量是多少？",
    },
    {
        "id": "q2_policy",
        "type": "政策：全国口径 + 广东地方适用条件",
        "question": "2026 年新能源汽车购置税、以旧换新政策在广东的适用条件是什么？",
    },
    {
        "id": "q3_sales",
        "type": "销量/权益/口碑：零跑B10",
        "question": "零跑B10 2026 年价格权益与车主口碑如何？",
    },
]


def _compact_sources(sources: list[dict]) -> list[dict]:
    out = []
    for item in sources:
        out.append({
            "layer": item["layer"],
            "source_type": item["source_type"],
            "tier": item["tier"],
            "title": item["title"],
            "locator": item["locator"],
            "as_of": item["as_of"],
            "query": item["query"],
            "slot_ids": item["slot_ids"],
            "confidence": item["confidence"],
            "receipt": item["receipt"],
            "snippet": item["snippet"],
            "page_chars": len(item.get("page_text") or ""),
        })
    return out


def _compact_trace(trace: list[dict]) -> list[dict]:
    return [
        {
            "node_id": row["node_id"],
            "title": row["title"],
            "status": row["status"],
            "attempt": row["attempt"],
            "duration_ms": row["duration_ms"],
            "summary": row["summary"],
            "receipt_count": len(row.get("receipts") or []),
            "miss_count": len(row.get("misses") or []),
            "metrics": row.get("metrics") or {},
        }
        for row in trace
    ]


def _totals(layer_stats: dict) -> dict:
    return {
        "calls": sum(item["calls"] for item in layer_stats.values()),
        "hits": sum(item["hits"] for item in layer_stats.values()),
        "misses": sum(item["misses"] for item in layer_stats.values()),
    }


def _compare(dag: dict, baseline: dict) -> dict:
    dag_totals = _totals(dag["layer_stats"])
    return {
        "calls": {"dag": dag_totals["calls"], "baseline": baseline["calls"],
                  "delta": dag_totals["calls"] - baseline["calls"]},
        "hits": {"dag": dag_totals["hits"], "baseline": baseline["hits"],
                 "delta": dag_totals["hits"] - baseline["hits"]},
        "misses": {"dag": dag_totals["misses"], "baseline": baseline["misses"],
                   "delta": dag_totals["misses"] - baseline["misses"]},
        "elapsed_ms": {"dag": dag["elapsed_ms"], "baseline": baseline["elapsed_ms"],
                       "delta": dag["elapsed_ms"] - baseline["elapsed_ms"]},
        "web_hits_share_dag": dag["layer_stats"]["web"]["share"],
    }


async def _run_one(item: dict) -> dict:
    print(f"\n[run] {item['id']} {item['question']}", flush=True)
    started = time.monotonic()
    dag = await run_research(item["question"], use_model=True)
    print(f"[dag] {item['id']} elapsed={dag['elapsed_ms']}ms "
          f"layers={ {k: v['hits'] for k, v in dag['layer_stats'].items()} } "
          f"skipped={dag['dag']['skipped']}", flush=True)
    queries = (dag.get("understand") or {}).get("retrieval_queries") or [item["question"]]
    print(f"[baseline] {item['id']} queries={queries[:4]}", flush=True)
    baseline = await asyncio.to_thread(run_pure_web_baseline, item["question"], queries)
    print(f"[baseline] {item['id']} calls={baseline['calls']} hits={baseline['hits']} "
          f"elapsed={baseline['elapsed_ms']}ms error={baseline['error'][:60]}", flush=True)
    return {
        "id": item["id"],
        "type": item["type"],
        "question": item["question"],
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "dag": {
            "elapsed_ms": dag["elapsed_ms"],
            "understand": {
                "plan_source": (dag.get("understand") or {}).get("plan_source"),
                "intent": (dag.get("understand") or {}).get("intent"),
                "queries": (dag.get("understand") or {}).get("retrieval_queries"),
                "model_error": (dag.get("understand") or {}).get("model_error"),
            },
            "resolved": dag.get("resolved"),
            "coverage": dag.get("coverage"),
            "unresolved_required_slots": dag.get("unresolved_required_slots"),
            "layer_stats": dag["layer_stats"],
            "source_stats": dag["source_stats"],
            "totals": _totals(dag["layer_stats"]),
            "skipped": dag["dag"]["skipped"],
            "dynamic_nodes": dag["dag"]["dynamic_nodes"],
            "failed": dag["dag"]["failed"],
            "nodes": dag["dag"]["nodes"],
            "trace": _compact_trace(dag["dag"]["trace"]),
            "gaps": dag["gaps"],
            "conflicts": dag["conflicts"],
            "not_open": dag["not_open"],
            "sources": _compact_sources(dag["sources"]),
            "misses": dag["misses"],
        },
        "baseline": {
            "queries": baseline["queries"],
            "search_calls": baseline["search_calls"],
            "fetch_calls": baseline["fetch_calls"],
            "calls": baseline["calls"],
            "hits": baseline["hits"],
            "fetched": baseline["fetched"],
            "misses": baseline["misses"],
            "elapsed_ms": baseline["elapsed_ms"],
            "error": baseline["error"],
            "sources": baseline["sources"],
        },
        "comparison": _compare(dag, baseline),
    }


def _write_markdown(payload: dict) -> None:
    lines = [
        "# 深度调研 DAG 实测结果（MKT-002）",
        "",
        f"- 生成时间：{payload['generated_at']}",
        "- 模式：检索模式（n0→n7），报告正文不在本次实测范围",
        "- 边界：只读；不提交 Git；未开放底座显式记 not_open",
        "",
        "## 一、总览",
        "",
        "| 题目 | 类型 | DAG 调用 | DAG 命中 | DAG 未命中 | DAG 耗时 | 纯公网调用 | 纯公网命中 | 纯公网耗时 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in payload["questions"]:
        c = row["comparison"]
        lines.append(
            f"| {row['id']} | {row['type']} | {c['calls']['dag']} | {c['hits']['dag']} | "
            f"{c['misses']['dag']} | {c['elapsed_ms']['dag']} ms | {c['calls']['baseline']} | "
            f"{c['hits']['baseline']} | {c['elapsed_ms']['baseline']} ms |"
        )
    lines += ["", "## 二、分层占比", "",
              "| 题目 | 结构化底座 命中/占比 | 知识库 命中/占比 | 公网 命中/占比 | 跳过节点 | 动态补证 |",
              "|---|---|---|---|---|---|"]
    for row in payload["questions"]:
        stats = row["dag"]["layer_stats"]
        def cell(layer: str) -> str:
            item = stats[layer]
            return f"{item['hits']}（{item['calls']} 调用，{item['share']:.0%}）"
        lines.append(
            f"| {row['id']} | {cell('db')} | {cell('kb')} | {cell('web')} | "
            f"{', '.join(row['dag']['skipped']) or '无'} | "
            f"{', '.join(row['dag']['dynamic_nodes']) or '0 个'} |"
        )
    lines += ["", "## 三、逐题明细", ""]
    for row in payload["questions"]:
        dag = row["dag"]
        lines += [
            f"### {row['id']}｜{row['question']}",
            "",
            f"- 语义：plan_source={dag['understand']['plan_source']}，意图={dag['understand']['intent']}；"
            f"查询={dag['understand']['queries']}",
            f"- 必需槽位覆盖：{json.dumps(dag['coverage'], ensure_ascii=False)}",
            f"- 未覆盖槽位：{dag['unresolved_required_slots'] or '无'}",
            f"- 分层统计：{json.dumps(dag['layer_stats'], ensure_ascii=False)}",
            f"- 缺口：{json.dumps(dag['gaps'], ensure_ascii=False)}",
            f"- 冲突：{json.dumps(dag['conflicts'], ensure_ascii=False)}",
            "",
            "节点 trace：",
            "",
            "| 节点 | 状态 | 耗时(ms) | 回执数 | 缺口数 | 摘要 |",
            "|---|---|---:|---:|---:|---|",
        ]
        for node in dag["trace"]:
            lines.append(
                f"| {node['node_id']} | {node['status']} | {node['duration_ms']} | "
                f"{node['receipt_count']} | {node['miss_count']} | {node['summary'][:120]} |"
            )
        lines += ["", "命中来源（前 12 条）：", ""]
        for item in dag["sources"][:12]:
            lines.append(
                f"- [{item['tier']}] {item['title']}｜{item['as_of'] or '无时点'}｜"
                f"{item['source_type']}｜{item['receipt']}｜{item['locator'][:100]}"
            )
        if dag["misses"]:
            lines += ["", "未命中记录：", ""]
            for miss in dag["misses"][:12]:
                lines.append(
                    f"- [{miss['layer']}/{miss['source_type']}] {miss['query']}｜{miss['reason']}"
                )
        lines += ["", "纯公网基线：", "",
                  f"- 查询={row['baseline']['queries']}；搜索 {row['baseline']['search_calls']} 次、"
                  f"抓取 {row['baseline']['fetch_calls']} 次；命中来源 {row['baseline']['hits']} 条；"
                  f"耗时 {row['baseline']['elapsed_ms']} ms；错误={row['baseline']['error'] or '无'}",
                  ""]
    lines += [
        "## 四、边界与如实说明",
        "",
        "- 统一注册表未提供 `entity.resolve`：本实测的实体/槽位由规则词表解析，结果带 `catalog=rules`，未解析项留在 `unresolved`。",
        "- 注册表已补入 `public.policy_record`（`policy_record_search`）：政策题的地方条件在 DB 层由业务台账命中（2026 广东促消费补贴），无需知识库兜底；`policy_document` 继续提供国家级政策原文。",
        "- 未开放底座（汽车热榜、产业情报）在各题 `not_open` 中显式列出，不冒充 0 命中。",
        "- hits 只统计有内容的证据条目；空召回、弱相关、未命中一律进 misses。",
        "- 基线 hits 是 `execute_retrieval` 通过相关性过滤的网页来源数，受 MAX_SOURCES=16 上限约束；"
        "与 DAG 的“可用证据条目”不是同一口径，不能只按数量判断优劣。",
        "- 动态补证节点只在存在“未试层”缺口时插入；本次 3 题若为 0，表示缺口已在三层内试完，不代表能力缺失（引擎能力测试见 temp/20261206-dag-rebuild/dag_capability_test.py）。",
        "",
    ]
    (OUTPUT_DIR / "results.md").write_text("\n".join(lines), encoding="utf-8")


async def main() -> int:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    print(f"output: {OUTPUT_DIR}", flush=True)
    rows = []
    for item in QUESTIONS:
        rows.append(await _run_one(item))
    payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "task": "MKT-002",
        "mode": "retrieval_only",
        "questions": rows,
        "honesty": {
            "entity_resolve": "注册表未提供 entity.resolve，按规则词表解析并保留 unresolved",
            "policy_record": "注册表已补 policy_record_db，广东地方政策由业务台账在 DB 层命中",
            "not_open": ["汽车热榜", "产业情报"],
            "git": "未提交",
        },
    }
    results_path = OUTPUT_DIR / "results.json"
    results_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_markdown(payload)
    manifest = {
        "task": "MKT-002",
        "run_id": "20261206-dag-live",
        "purpose": "深度调研 DAG 三层取证实测（3 题）与纯公网基线对照",
        "generated_at": payload["generated_at"],
        "files": {
            "results.json": "逐题分层调用/命中/未命中、trace、缺口、基线对照",
            "results.md": "人读版结果与边界说明",
        },
        "rebuild": "..\\Scripts\\python.exe -B scripts\\research_dag_benchmark.py",
        "cleanup": "可保留；结果用于验收与复盘，不作为业务生产数据",
        "boundary": "只读取证；未写业务库；未提交 Git；报告正文未生成",
        "hashes": {
            name: hashlib.sha256((OUTPUT_DIR / name).read_bytes()).hexdigest()
            for name in ("results.json", "results.md")
        },
    }
    (OUTPUT_DIR / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[done] {results_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
