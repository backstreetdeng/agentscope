"""任务执行器：dry-run 落任务卡；agent 模式无头调用竞品对标智能体并验收矩阵。"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from automation.paths import TASKS_DIR, ensure_dirs
from automation.state import now_iso


def build_question(event: dict[str, Any]) -> str:
    target = str(event.get("target_model") or "").strip() or "目标车型"
    evidence = "；".join(
        f"{item.get('name', '')} {item.get('url', '')} {item.get('published_at', '')}".strip()
        for item in event.get("evidence", [])
    )
    return (
        f"请对目标车型「{target}」执行一次竞品对标。触发事件：{event.get('title', '')}"
        f"（来源 {event.get('source', '')}，时间 {event.get('detected_at', '')}；证据：{evidence or '无'}）。\n"
        "要求：\n"
        "1. 按 skill 的 report-standard 七段结构输出 Markdown 报告；\n"
        "2. 将矩阵写入 outputs/benchmark-matrix.json 并运行 validate_matrix；\n"
        "3. 口碑/访谈/问卷/知识库任一数据源未接入时，写入「数据与口径」「数据缺口」，不得静默跳过；\n"
        "4. 每条 So What 必须带有效证据编号，正文数字必须可在矩阵或证据索引中找到出处。"
    )


def _write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def execute_task(task: dict[str, Any], mode: str = "dry-run") -> dict[str, Any]:
    """执行一个任务；mode=agent 时才真正调用模型。"""

    ensure_dirs()
    task_id = str(task["task_id"])
    task_dir = TASKS_DIR / task_id
    task_dir.mkdir(parents=True, exist_ok=True)
    _write(task_dir / "task.json", task)
    if mode != "agent":
        result = {
            "task_id": task_id,
            "status": "dry_run",
            "started_at": now_iso(),
            "question": task["question"],
            "note": "未调用模型；真实执行需 --execute --enable（B-02 调度启用授权）",
        }
        _write(task_dir / "result.json", result)
        return result

    started = datetime.now()
    try:
        from app import run_agent_once

        payload = asyncio.run(
            run_agent_once("competitor_benchmark", task["question"], trigger="scheduler"),
        )
        answer = str(payload.get("answer") or "")
        matrix_check: dict[str, Any] = {"found": False, "failures": []}
        skill_run = payload.get("skill_run") or {}
        workspace = skill_run.get("workspace") or ""
        if workspace:
            matrix_path = Path(workspace) / "outputs" / "benchmark-matrix.json"
            if matrix_path.is_file():
                try:
                    matrix = json.loads(matrix_path.read_text(encoding="utf-8-sig"))
                    from utils.benchmark_validation import validate_matrix

                    matrix_check = {"found": True, "path": str(matrix_path),
                                    "failures": validate_matrix(matrix)}
                except Exception as exc:  # noqa: BLE001
                    matrix_check = {"found": True, "path": str(matrix_path),
                                    "failures": [f"矩阵读取失败：{type(exc).__name__}: {exc}"]}
        report_check = payload.get("report_check") or {}
        passed = (
            not payload.get("blocked")
            and matrix_check.get("found")
            and not matrix_check.get("failures")
            and bool(report_check.get("passed"))
        )
        # 门禁不通过时只留诊断，不产出 answer.md；同时清掉上一轮可能残留的交付文件。
        answer_file = task_dir / "answer.md"
        diagnostics_file = task_dir / "diagnostics.md"
        if passed:
            answer_file.write_text(answer, encoding="utf-8")
            if diagnostics_file.exists():
                diagnostics_file.unlink()
            delivery = {"answer_file": str(answer_file)}
        else:
            if answer_file.exists():
                answer_file.unlink()
            diagnostics_file.write_text(answer or "未通过交付门禁。", encoding="utf-8")
            delivery = {"diagnostics_file": str(diagnostics_file)}
        result = {
            "task_id": task_id,
            "status": "success" if passed else "failed_acceptance",
            "started_at": started.isoformat(timespec="seconds"),
            "finished_at": now_iso(),
            "elapsed_seconds": round((datetime.now() - started).total_seconds(), 1),
            "workspace": workspace,
            "matrix_check": matrix_check,
            "report_check": report_check,
            "blocked": bool(payload.get("blocked")),
            "tool_event_count": len(payload.get("tool_events") or []),
            **delivery,
        }
    except Exception as exc:  # noqa: BLE001 - 失败写台账，由调度器决定重试
        result = {
            "task_id": task_id,
            "status": "failed",
            "started_at": started.isoformat(timespec="seconds"),
            "finished_at": now_iso(),
            "error": f"{type(exc).__name__}: {exc}"[:500],
        }
        _write(task_dir / "result.json", result)
        raise
    _write(task_dir / "result.json", result)
    return result
