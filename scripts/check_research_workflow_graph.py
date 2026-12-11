#!/usr/bin/env python3
"""深研默认 pipeline DAG 的图-码一致性校验（M1.5-D5）。

用法：
  python -B scripts/check_research_workflow_graph.py            # 校验，漂移则退出 1
  python -B scripts/check_research_workflow_graph.py --write    # 按当前代码重写图描述

图描述文件 docs/research-pipeline-graph.json 是提交入库的「图」；代码改图不改时
校验必须失败，防止工作流图与 build_dag() 静默脱节。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
GRAPH_PATH = PROJECT_ROOT / "docs" / "research-pipeline-graph.json"
sys.path.insert(0, str(PROJECT_ROOT))


def actual_graph() -> dict[str, dict]:
    from utils.research_pipeline import build_dag

    dag = build_dag()
    out: dict[str, dict] = {}
    for node_id, node in dag._nodes.items():
        out[node_id] = {
            "title": node.get("title", ""),
            "deps": sorted(node.get("deps") or []),
            "conditional": node.get("condition") is not None,
            "requires": sorted(node.get("requires") or []),
            "outputs": sorted(node.get("outputs") or []),
        }
    return dict(sorted(out.items()))


def compare(actual: dict[str, dict], spec: dict[str, dict]) -> list[str]:
    diffs: list[str] = []
    actual_ids, spec_ids = set(actual), set(spec)
    for node_id in sorted(spec_ids - actual_ids):
        diffs.append(f"图中有、代码无：{node_id}")
    for node_id in sorted(actual_ids - spec_ids):
        diffs.append(f"代码有、图中无：{node_id}")
    for node_id in sorted(actual_ids & spec_ids):
        a, s = actual[node_id], spec[node_id]
        if a.get("deps") != s.get("deps"):
            diffs.append(f"{node_id} deps 不一致：代码={a.get('deps')} 图={s.get('deps')}")
        if bool(a.get("conditional")) != bool(s.get("conditional")):
            diffs.append(f"{node_id} conditional 不一致：代码={a.get('conditional')} 图={s.get('conditional')}")
        if a.get("requires") != s.get("requires"):
            diffs.append(f"{node_id} requires 不一致：代码={a.get('requires')} 图={s.get('requires')}")
        if a.get("outputs") != s.get("outputs"):
            diffs.append(f"{node_id} outputs 不一致：代码={a.get('outputs')} 图={s.get('outputs')}")
    return diffs


def load_spec() -> dict[str, dict]:
    return json.loads(GRAPH_PATH.read_text(encoding="utf-8"))


def main(argv: list[str]) -> int:
    actual = actual_graph()
    if "--write" in argv:
        payload = {"_source": "utils.research_pipeline.build_dag()", "nodes": actual}
        GRAPH_PATH.parent.mkdir(parents=True, exist_ok=True)
        GRAPH_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {GRAPH_PATH.relative_to(PROJECT_ROOT)} ({len(actual)} nodes)")
        return 0
    if not GRAPH_PATH.exists():
        print(f"图描述缺失：{GRAPH_PATH.relative_to(PROJECT_ROOT)}（先运行 --write）")
        return 1
    spec = load_spec().get("nodes") or {}
    diffs = compare(actual, spec)
    if diffs:
        print("图-码不一致，差异如下：")
        for line in diffs:
            print("  - " + line)
        return 1
    print(f"图-码一致：{len(actual)} 个节点无差异")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
