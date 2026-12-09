"""分段重放已落盘 run 的竞品对标阶段，避免每次改动都整轮重跑。

用法（项目根执行）::

    ..\Scripts\python.exe -B scripts\replay_benchmark_stage.py ^
        --run runtime\skill-runs\skill-20261206-153040-6460a069 --stage validate

    # 只重放矩阵装配（归一/回执改绑/结论补链），默认不覆盖原产物
    ..\Scripts\python.exe -B scripts\replay_benchmark_stage.py --run <run> --stage assemble

    # 只重放报告渲染
    ..\Scripts\python.exe -B scripts\replay_benchmark_stage.py --run <run> --stage report

阶段：
    validate  复用整轮同一个 benchmark_report_check，对已落盘矩阵+报告重跑门禁
    assemble  只跑 close_conclusion_chains + 矩阵结构归一，输出每项修复计数
    report    用已落盘矩阵重新装配报告（默认不覆盖，加 --write 才落盘）

默认把本次重放结果写到 ``<run>/replay/<stage>-<时间戳>.json``，不修改原 run 产物。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _read_text(path: Path) -> str:
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8-sig", errors="replace")


def _context(outputs_dir: Path, run_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        outputs_dir=outputs_dir,
        working_dir=outputs_dir.parent / "working",
        root=outputs_dir.parent,
        run_id=run_id,
    )


def _stored_diagnostics(outputs_dir: Path) -> dict[str, Any]:
    path = outputs_dir / "benchmark-diagnostics.json"
    if not path.is_file():
        return {}
    try:
        payload = _read_json(path)
    except (OSError, ValueError):
        return {}
    return payload.get("report_check") or {}


def _baseline(run_id: str) -> dict[str, Any] | None:
    path = PROJECT_ROOT / "tests" / "fixtures" / "benchmark_regression" / "baseline.json"
    if not path.is_file():
        return None
    try:
        payload = _read_json(path)
    except (OSError, ValueError):
        return None
    entry = (payload.get("baseline") or {}).get(run_id)
    if not entry:
        return None
    checked = int(entry.get("conclusions_checked") or 0)
    return {
        "matrix_failures": [f"baseline:{entry.get('matrix_failures')}"] * int(entry.get("matrix_failures") or 0),
        "conclusions": {
            "checked": checked,
            "passed": max(0, checked - int(entry.get("conclusion_failures") or 0)),
        },
        "_baseline_entry": entry,
    }


def _compare(expected: dict[str, Any], replay: dict[str, Any],
             label: str) -> dict[str, Any]:
    """逐项比较重放结果与整轮/基线判定。"""

    expected_matrix = expected.get("matrix_failures") or []
    replay_matrix = replay.get("matrix_failures") or []
    expected_con = expected.get("conclusions") or {}
    replay_con = replay.get("conclusions") or {}
    details: list[str] = []
    notes: list[str] = []
    if len(replay_matrix) > len(expected_matrix):
        details.append(
            f"matrix_failures 增加：{label} {len(expected_matrix)} 项 / 重放 {len(replay_matrix)} 项"
        )
    elif len(replay_matrix) < len(expected_matrix):
        notes.append(
            f"matrix_failures 减少：{label} {len(expected_matrix)} 项 / 重放 {len(replay_matrix)} 项"
        )
    if int(expected_con.get("checked") or 0) != int(replay_con.get("checked") or 0):
        details.append(
            f"conclusions.checked 不一致：{label} {expected_con.get('checked')} / 重放 {replay_con.get('checked')}"
        )
    if int(replay_con.get("passed") or 0) < int(expected_con.get("passed") or 0):
        details.append(
            f"conclusions.passed 减少：{label} {expected_con.get('passed')} / 重放 {replay_con.get('passed')}"
        )
    if "sections" in expected and bool((expected.get("sections") or {}).get("passed")) != bool((replay.get("sections") or {}).get("passed")):
        details.append("sections.passed 不一致")
    return {
        "consistent": not details,
        "expected_source": label,
        "details": details,
        "notes": notes,
        "expected_matrix_failures": len(expected_matrix),
        "replay_matrix_failures": len(replay_matrix),
        "expected_conclusions": f"{expected_con.get('passed')}/{expected_con.get('checked')}",
        "replay_conclusions": f"{replay_con.get('passed')}/{replay_con.get('checked')}",
    }


def stage_validate(outputs_dir: Path, run_id: str) -> dict[str, Any]:
    import app  # 复用整轮门禁实现，保证与实跑同一条判定链
    from utils.benchmark_validation import close_conclusion_chains

    matrix_path = outputs_dir / "benchmark-matrix.json"
    matrix = _read_json(matrix_path) if matrix_path.is_file() else None
    answer = _read_text(outputs_dir / "benchmark-report.md")
    dag_result = None
    dag_path = outputs_dir / "benchmark-dag.json"
    if dag_path.is_file():
        dag_result = _read_json(dag_path)
    # 与整轮一致：先跑装配修复（结论补链/矩阵归一），再进门禁。
    # 只重放门禁而不重放装配，会拿半截中间态判定，失败项虚高。
    assembled, matrix2, info = close_conclusion_chains(answer, matrix, outputs_dir=outputs_dir)
    with tempfile.TemporaryDirectory() as tmp:
        replay_dir = Path(tmp)
        if matrix2 is not None:
            (replay_dir / "benchmark-matrix.json").write_text(
                json.dumps(matrix2, ensure_ascii=False), encoding="utf-8",
            )
        (replay_dir / "benchmark-report.md").write_text(assembled or "", encoding="utf-8")
        context = SimpleNamespace(
            outputs_dir=replay_dir,
            working_dir=outputs_dir,
            root=PROJECT_ROOT,
            run_id=run_id,
        )
        replay = app.benchmark_report_check(
            context, assembled, dag_result=dag_result, tool_events=None,
        )
    stored = _stored_diagnostics(outputs_dir)
    expected = _baseline(run_id) or stored
    label = "基线" if _baseline(run_id) else "整轮落盘"
    return {
        "stage": "validate",
        "run": run_id,
        "assembly": {
            "changed": bool(info.get("changed")),
            "info": info,
            "cells": len((matrix2 or {}).get("cells") or []),
        },
        "replay": {
            "passed": replay.get("passed"),
            "matrix_failures": replay.get("matrix_failures"),
            "conclusions": replay.get("conclusions"),
            "sections": replay.get("sections"),
            "sales_labels": replay.get("sales_labels"),
            "depth": replay.get("depth"),
        },
        "stored": {
            "passed": None,
            "matrix_failures": stored.get("matrix_failures"),
            "conclusions": stored.get("conclusions"),
            "sections": stored.get("sections"),
        },
        "consistency": _compare(expected, replay, label),
    }


def stage_assemble(outputs_dir: Path, run_id: str, write: bool) -> dict[str, Any]:
    from utils.benchmark_validation import close_conclusion_chains

    matrix_path = outputs_dir / "benchmark-matrix.json"
    matrix = _read_json(matrix_path) if matrix_path.is_file() else None
    answer = _read_text(outputs_dir / "benchmark-report.md")
    report2, matrix2, info = close_conclusion_chains(answer, matrix, outputs_dir=outputs_dir)
    result: dict[str, Any] = {
        "stage": "assemble",
        "run": run_id,
        "changed": bool(info.get("changed")),
        "info": info,
        "report_chars": len(report2 or ""),
        "cells": len((matrix2 or {}).get("cells") or []),
    }
    if write and matrix2 is not None:
        out_dir = outputs_dir / "replay"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "benchmark-matrix.assembled.json").write_text(
            json.dumps(matrix2, ensure_ascii=False, indent=2), encoding="utf-8-sig",
        )
        (out_dir / "benchmark-report.assembled.md").write_text(report2 or "", encoding="utf-8")
        result["written"] = str(out_dir)
    return result


def stage_report(outputs_dir: Path, run_id: str, write: bool) -> dict[str, Any]:
    import app

    matrix_path = outputs_dir / "benchmark-matrix.json"
    if not matrix_path.is_file():
        return {"stage": "report", "run": run_id, "error": "缺少 benchmark-matrix.json"}
    answer = _read_text(outputs_dir / "benchmark-report.md")
    dag_result = None
    dag_path = outputs_dir / "benchmark-dag.json"
    if dag_path.is_file():
        dag_result = _read_json(dag_path)
    context = _context(outputs_dir, run_id)
    rendered, assembly = app.assemble_benchmark_report(
        context, answer, dag_result=dag_result, tool_events=None, force_deterministic=False,
    )
    result: dict[str, Any] = {
        "stage": "report",
        "run": run_id,
        "report_chars": len(rendered or ""),
        "assembly": {
            key: assembly.get(key)
            for key in ("source", "strategy", "deterministic", "parts")
            if isinstance(assembly, dict) and key in assembly
        },
    }
    if write:
        out_dir = outputs_dir / "replay"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "benchmark-report.rendered.md").write_text(rendered or "", encoding="utf-8")
        result["written"] = str(out_dir)
    return result


def stage_knowledge(outputs_dir: Path, run_id: str) -> dict[str, Any]:
    """重放知识检索段落：同一批 query 走当前网关，对比改前判定与改后命中。"""

    from tools.knowledge_tools import KnowledgeSearchTool

    dag_path = outputs_dir / "benchmark-dag.json"
    if not dag_path.is_file():
        return {"stage": "knowledge", "run": run_id, "error": "缺少 benchmark-dag.json"}
    dag = _read_json(dag_path)
    nodes = [
        node for node in dag.get("nodes") or []
        if str(node.get("tool") or "").split("__")[-1] == "knowledge_search"
    ]
    # 历史上多数知识检索发生在 ReAct 内部（不是 DAG 节点），空召回记录在
    # knowledge-web-fallback.json。这里把两类 query 合并，才能核对“16 次全空”。
    empty_queries: list[str] = []
    fallback_path = outputs_dir / "knowledge-web-fallback.json"
    if fallback_path.is_file():
        try:
            events = _read_json(fallback_path).get("events") or []
        except (OSError, ValueError):
            events = []
        for event in events:
            if str(event.get("status") or "") not in ("knowledge_empty", "tool_empty"):
                continue
            raw = event.get("query")
            text = str((raw or {}).get("query") if isinstance(raw, dict) else raw or "")
            if text:
                empty_queries.append(text)
    tool = KnowledgeSearchTool(trace_path=str(outputs_dir / "replay" / "knowledge-trace.json"))
    rows: list[dict[str, Any]] = []
    seen: dict[str, dict[str, Any]] = {}
    queue: list[tuple[str, str]] = []
    for node in nodes:
        query = str((node.get("args") or {}).get("query") or node.get("question") or "")
        if query:
            stored = node.get("kb_result") or {}
            queue.append((query, str(stored.get("verdict") or "unrecorded")))
    for query in empty_queries:
        if query not in {item[0] for item in queue}:
            queue.append((query, "empty"))
    for query, before in queue:
        if query in seen:
            seen[query]["occurrences"] += 1
            continue
        chunk = asyncio.run(tool.call(query=query, limit=5))
        payload = json.loads(chunk.content[0].text)
        items = payload.get("items") or []
        row = {
            "query": query[:120],
            "before_verdict": before,
            "before_count": 0,
            "after_status": str(payload.get("status") or ""),
            "after_coverage": str(payload.get("coverage") or ""),
            "after_count": int(payload.get("count") or 0),
            "after_strong": int(payload.get("strong_count") or 0),
            "backend": str(payload.get("backend") or ""),
            "domain": str(payload.get("domain") or ""),
            "warning": str(payload.get("backend_warning") or ""),
            "first_title": str((items[0] or {}).get("title") or "")[:80] if items else "",
            "document_id": str((items[0] or {}).get("document_id") or "") if items else "",
            "chunk_id": str((items[0] or {}).get("chunk_id") or "") if items else "",
            "occurrences": 1,
        }
        seen[query] = row
        rows.append(row)

    def tally(key: str) -> dict[str, int]:
        counts: dict[str, int] = {}
        for row in rows:
            value = str(row.get(key) or "")
            counts[value] = counts.get(value, 0) + int(row.get("occurrences") or 1)
        return counts

    before_tally = tally("before_verdict")
    after_tally = tally("after_status")
    return {
        "stage": "knowledge",
        "run": run_id,
        "nodes": len(nodes),
        "empty_events": len(empty_queries),
        "unique_queries": len(rows),
        "before": before_tally,
        "after": after_tally,
        "before_empty": int(before_tally.get("empty") or 0) + int(before_tally.get("unrecorded") or 0),
        "after_covered": int(after_tally.get("hit") or 0),
        "rows": rows,
    }


def stage_gates(outputs_dir: Path, run_id: str) -> dict[str, Any]:
    """只重放板块级中间门禁与分层交付判定，不调用任何模型/工具。"""

    from utils.benchmark_cell_state import (
        CellStateMachine, board_gap_ledger, delivery_verdict,
    )

    dag_path = outputs_dir / "benchmark-dag.json"
    if not dag_path.is_file():
        return {"stage": "gates", "run": run_id, "error": "缺少 benchmark-dag.json"}
    dag = _read_json(dag_path)
    machine = CellStateMachine()
    gates: dict[str, dict[str, Any]] = {}
    for board, rows in (dag.get("react_acceptance") or {}).items():
        if not isinstance(rows, list):
            continue
        gates[board] = machine.gate_board(str(board), rows)
    gaps = board_gap_ledger(machine.snapshot())
    hard = [key for key, value in (dag.get("board_applicability") or {}).items()
            if value == "required"]
    verdict = delivery_verdict(gates, gaps, hard_boards=hard)
    stored_gates = dag.get("cell_gates") or {}
    stored_verdict = ((dag.get("budget_metrics") or {}).get("delivery_verdict") or {})
    before_failures = sum(len((gate or {}).get("failures") or [])
                          for gate in stored_gates.values())
    after_failures = sum(len(gate.get("failures") or []) for gate in gates.values())
    return {
        "stage": "gates",
        "run": run_id,
        "boards": len(gates),
        "before": {
            "gates": len(stored_gates), "failures": before_failures,
            "delivery_status": str(stored_verdict.get("status") or "unrecorded"),
        },
        "after": {
            "gates": len(gates), "failures": after_failures,
            "delivery_status": verdict["status"],
            "blockers": verdict["blockers"],
            "gaps": verdict["gap_count"],
        },
        "consistent": after_failures <= before_failures,
        "rows": {
            board: {
                "passed": gate.get("passed"),
                "evidence_cells": gate.get("evidence_cells"),
                "failures": gate.get("failures"),
            }
            for board, gate in gates.items()
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="分段重放竞品对标 run")
    parser.add_argument("--run", required=True, help="runtime/skill-runs/<run_id> 目录")
    parser.add_argument("--stage", choices=("validate", "assemble", "report", "knowledge", "gates"),
                        default="validate")
    parser.add_argument("--write", action="store_true", help="把重放产物写到 <run>/replay/")
    args = parser.parse_args()

    run_dir = Path(args.run)
    if not run_dir.is_absolute():
        run_dir = (PROJECT_ROOT / run_dir).resolve()
    outputs_dir = run_dir / "outputs"
    if not outputs_dir.is_dir():
        print(f"找不到 outputs 目录：{outputs_dir}", file=sys.stderr)
        return 2

    if args.stage == "validate":
        result = stage_validate(outputs_dir, run_dir.name)
    elif args.stage == "assemble":
        result = stage_assemble(outputs_dir, run_dir.name, args.write)
    elif args.stage == "knowledge":
        result = stage_knowledge(outputs_dir, run_dir.name)
    elif args.stage == "gates":
        result = stage_gates(outputs_dir, run_dir.name)
    else:
        result = stage_report(outputs_dir, run_dir.name, args.write)

    result["generated_at"] = datetime.now().isoformat(timespec="seconds")
    replay_dir = run_dir / "replay"
    replay_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_path = replay_dir / f"{args.stage}-{stamp}.json"
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    summary: dict[str, Any] = {
        "stage": result.get("stage"),
        "result_path": str(out_path),
        "consistency": result.get("consistency"),
        "matrix_failures": len((result.get("replay") or {}).get("matrix_failures") or []),
        "conclusions": (result.get("replay") or {}).get("conclusions", {}).get("checked"),
        "conclusions_passed": (result.get("replay") or {}).get("conclusions", {}).get("passed"),
        "info": result.get("info"),
    }
    if result.get("stage") == "gates":
        summary.update({
            "boards": result.get("boards"), "before": result.get("before"),
            "after": result.get("after"), "consistent": result.get("consistent"),
        })
    if result.get("stage") == "knowledge":
        summary.update({
            "nodes": result.get("nodes"), "empty_events": result.get("empty_events"),
            "unique_queries": result.get("unique_queries"),
            "before": result.get("before"), "after": result.get("after"),
            "before_empty_or_unrecorded": result.get("before_empty"),
            "after_covered": result.get("after_covered"),
        })
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
