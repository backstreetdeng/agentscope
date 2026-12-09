# -*- coding: utf-8 -*-
"""产业情报一句话查询（INTEL-001「明天可用」链路）。

用法：
    python scripts/intel_query.py --question "最近 90 天有哪些汽车召回？"
    python scripts/intel_query.py --question "比亚迪最近有什么投诉" --day 20261204
    python scripts/intel_query.py --question "最近召回" --rerun-node n1_collect

输出：
    outputs/intel-query/<run_id>-query/result.json   完整清单 + trace
    outputs/intel-query/<run_id>-query/result.md     人读清单
每条的字段：title / url / sha256 / readback / tier / tier_source。
语义不明确时返回 clarify，不猜。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from utils.intel_pipeline import run_intel_query, save_result  # noqa: E402


def _md(result: dict) -> str:
    lines = [
        f"# 产业情报查询 · {result.get('generated_at', '')}",
        "",
        f"- 问题：{result.get('question', '')}",
        f"- 状态：`{result.get('status', '')}`",
    ]
    if result.get("clarify"):
        lines.append(f"- 需要澄清：{result['clarify']}")
    slots = result.get("slots") or {}
    if slots:
        lines.append(f"- 线路：{', '.join(slots.get('lines') or [])}｜时间窗："
                     f"{(slots.get('time_window') or {}).get('label', '')}")
    gate = result.get("gate") or {}
    summary = result.get("summary") or {}
    lines += [
        f"- 条数：{summary.get('items', 0)}｜tier：{summary.get('tier', {})}"
        f"｜回读：{summary.get('readback', {})}",
        f"- 门禁：{'通过' if gate.get('passed') else '未通过'}"
        f"（检查 {gate.get('checked', 0)}，失败 {len(gate.get('failures') or [])}）",
        "",
        "| # | 线路 | 标题 | 发布日期 | tier | URL | sha256 | 回读 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for idx, item in enumerate(result.get("items") or [], 1):
        tier = item.get("tier") or "空"
        if item.get("tier_source") and item.get("tier_source") != "final":
            tier += f"（{item['tier_source']}）"
        readback = item.get("readback") or ""
        if item.get("gate_status") == "failed":
            readback += " ❌"
        lines.append(
            f"| {idx} | {item.get('line_label') or item.get('line')} | "
            f"{str(item.get('title') or '').replace('|', '/')[:60]} | "
            f"{str(item.get('published_at') or '')[:10]} | {tier} | "
            f"{item.get('url') or ''} | `{(item.get('sha256') or '')[:16]}…` | {readback} |"
        )
    failures = gate.get("failures") or []
    if failures:
        lines += ["", "## 门禁失败明细", ""] + [f"- {row}" for row in failures]
    trace = result.get("trace") or []
    if trace:
        lines += ["", "## DAG trace", "", "| 节点 | 状态 | 耗时(ms) | 摘要 |", "|---|---|---|---|"]
        for row in trace:
            lines.append(f"| {row.get('node_id')} | {row.get('status')} | "
                         f"{row.get('duration_ms', 0)} | {str(row.get('summary') or '')[:120]} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="产业情报一句话查询")
    ap.add_argument("--question", required=True)
    ap.add_argument("--day", default="", help="指定产物日期 YYYYMMDD；默认取最近有产物的一天")
    ap.add_argument("--force-collect", action="store_true", help="产物过期也强制补采")
    ap.add_argument("--rerun-node", default="", help="单节点重跑（当前支持 n1_collect）")
    ap.add_argument("--no-save", action="store_true")
    ap.add_argument("--json", action="store_true", help="只打印 JSON")
    args = ap.parse_args()

    result = asyncio.run(run_intel_query(
        args.question, day=args.day or None,
        force_collect=args.force_collect, rerun_node=args.rerun_node,
    ))
    out_dir = None
    if not args.no_save:
        out_dir = save_result(result)
        (out_dir / "result.md").write_text(_md(result), encoding="utf-8")

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(_md(result))
        if out_dir:
            print(f"产物：{out_dir}")
    return 0 if result.get("status") in {"ok", "clarify", "empty"} else 1


if __name__ == "__main__":
    sys.exit(main())
