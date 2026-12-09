"""竞品对标运行历史：落盘到 outputs/mkt001-benchmark，供页面与项目台账直接读取。

每次对标完成后写一份目录：run.json（校验与运行元数据）、report.md（七段报告）、
benchmark-matrix.json（对标矩阵）。页面历史区与项目「任务与交付」都只读这里的
已有产出，不触发模型重跑。
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from utils.benchmark_matrix_writer import write_matrix

PROJECT_DIR = Path(__file__).resolve().parents[1]
HISTORY_ROOT = PROJECT_DIR / "outputs" / "mkt001-benchmark"

_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")

STATUS_LABELS = {
    "completed": "已通过",
    "blocked": "被拦",
    "partial": "部分交付 · 未通过校验",
    "needs_repair": "被拦（检查点保留）",
    "cancelled": "取消",
    "failed": "失败",
    "interrupted": "中断",
    "running": "运行中",
    "queued": "排队中",
    "reused": "复用 · 未重新分析",
}


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _parse_time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return parsed


def _duration_text(value: Any) -> str:
    try:
        total = max(0, int(value or 0)) // 1000
    except (TypeError, ValueError):
        total = 0
    if not total:
        return "—"
    minutes, seconds = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} 小时 {minutes} 分"
    if minutes:
        return f"{minutes} 分 {seconds} 秒"
    return f"{seconds} 秒"


def _iso_time(value: Any) -> str:
    parsed = _parse_time(value)
    return parsed.isoformat(timespec="seconds") if parsed else ""


def _state_duration_ms(state: dict[str, Any]) -> int:
    started = _parse_time(state.get("created_at"))
    finished = _parse_time(state.get("updated_at"))
    if not started or not finished:
        return 0
    return max(0, int((finished - started).total_seconds() * 1000))


def _job_duration_ms(job: dict[str, Any]) -> int:
    started = _parse_time(job.get("created_at"))
    finished = _parse_time(job.get("updated_at"))
    if not started or not finished:
        return 0
    return max(0, int((finished - started).total_seconds() * 1000))


def _read_run_state(run_id: str) -> dict[str, Any]:
    """读取运行态（执行起点/终点）；历史展示只读，不存在时返回空。"""

    path = PROJECT_DIR / "runtime" / "skill-runs" / str(run_id or "") / "run-state.json"
    return _read_json(path) if path.is_file() else {}


def _timing_breakdown(
    state: dict[str, Any] | None,
    job: dict[str, Any] | None = None,
    existing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """拆分「排队时长」与「执行耗时」。

    排队 = 任务入队（job.created_at）到开始执行（run-state.created_at）；
    执行 = run-state.created_at 到收口（run-state.updated_at）。
    历史文案分开显示，避免把排队时间算成模型执行时间。
    """

    state = state if isinstance(state, dict) else {}
    job = job if isinstance(job, dict) else {}
    existing = existing if isinstance(existing, dict) else {}
    exec_start = _parse_time(state.get("created_at")) or _parse_time(existing.get("created_at"))
    exec_end = _parse_time(state.get("updated_at")) or _parse_time(existing.get("completed_at"))
    queue_start = _parse_time(job.get("created_at"))

    execution_ms = 0
    if exec_start and exec_end:
        execution_ms = max(0, int((exec_end - exec_start).total_seconds() * 1000))
    if not execution_ms:
        execution_ms = int(existing.get("execution_ms") or 0) or int(existing.get("duration_ms") or 0)
    if not execution_ms and state:
        execution_ms = _state_duration_ms(state)

    queue_ms = 0
    if queue_start and exec_start:
        queue_ms = max(0, int((exec_start - queue_start).total_seconds() * 1000))
    elif existing:
        queue_ms = int(existing.get("queue_ms") or 0)
    if not queue_ms and existing:
        # 旧 run.json 只存了总时长（排队+执行），用总时长减执行耗时反推排队。
        total = int(existing.get("duration_ms") or 0)
        if total > execution_ms:
            queue_ms = total - execution_ms

    execution_ms = max(0, execution_ms)
    queue_ms = max(0, queue_ms)
    return {
        "execution_ms": execution_ms,
        "queue_ms": queue_ms,
        "duration_ms": execution_ms + queue_ms,
        "execution_text": _duration_text(execution_ms),
        "queue_text": _duration_text(queue_ms),
    }


def _status_label(
    status: str,
    final: dict[str, Any],
    report_check: dict[str, Any],
    has_report: bool,
) -> str:
    raw = str(status or "").strip()
    final = final if isinstance(final, dict) else {}
    report_check = report_check if isinstance(report_check, dict) else {}
    blocked = bool(final.get("blocked"))
    can_deliver = final.get("can_deliver")
    if raw in {"interrupted", "cancelled", "needs_repair"}:
        return STATUS_LABELS[raw]
    if raw == "completed" and not blocked and can_deliver is not False:
        return STATUS_LABELS["completed"]
    if raw in {"blocked", "partial"} or blocked or can_deliver is False:
        return (
            STATUS_LABELS["partial"]
            if has_report or str(final.get("delivery") or "") == "partial"
            else STATUS_LABELS["blocked"]
        )
    if raw in STATUS_LABELS:
        return STATUS_LABELS[raw]
    if report_check.get("passed"):
        return STATUS_LABELS["completed"]
    return "未知"


def _replay_passed(report_check: dict[str, Any]) -> bool:
    """按当前门禁口径重放历史 report_check；仅用于展示，不回写产物。"""

    check = report_check if isinstance(report_check, dict) else {}
    if not check:
        return False
    conclusions = check.get("conclusions") or {}
    checked = int(conclusions.get("checked") or 0)
    return (
        not (check.get("matrix_failures") or [])
        and bool((check.get("sections") or {}).get("passed"))
        and bool((check.get("sales_labels") or {}).get("passed"))
        and bool((check.get("depth") or {}).get("passed"))
        and not (check.get("chain_failures") or [])
        and checked > 0
        and int(conclusions.get("passed") or 0) == checked
    )


def _gate_failures(report_check: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(report_check, dict) or not report_check:
        return []
    try:
        from utils.benchmark_partial_report import collect_gate_failures

        return collect_gate_failures(report_check)
    except Exception:  # noqa: BLE001 - 历史展示缺明细不影响落盘
        return []


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _report_url(history_id: str) -> str:
    return f"/outputs/mkt001-benchmark/{history_id}/report.md"


def _matrix_url(history_id: str) -> str:
    return f"/outputs/mkt001-benchmark/{history_id}/benchmark-matrix.json"


def _target_and_competitors(
    run: dict[str, Any], matrix: dict[str, Any], fallback_target: str = "",
) -> tuple[str, list[str]]:
    target = str(run.get("target") or matrix.get("target_model") or fallback_target or "").strip()
    competitors = run.get("competitors")
    if not isinstance(competitors, list):
        competitors = [
            str(item.get("name") or "").strip()
            for item in matrix.get("models") or []
            if isinstance(item, dict) and not item.get("is_target")
        ]
    return target, [name for name in competitors if name]


def _summarize(run_dir: Path) -> dict[str, Any] | None:
    run = _read_json(run_dir / "run.json")
    matrix = _read_json(run_dir / "benchmark-matrix.json")
    if not run and not matrix:
        return None
    target, competitors = _target_and_competitors(run, matrix)
    report_check = run.get("report_check") if isinstance(run.get("report_check"), dict) else {}
    sections = report_check.get("sections") if isinstance(report_check.get("sections"), dict) else {}
    conclusions = report_check.get("conclusions") if isinstance(report_check.get("conclusions"), dict) else {}
    validation = run.get("validation") if isinstance(run.get("validation"), dict) else {}
    final = run.get("final") if isinstance(run.get("final"), dict) else {}
    completed_at = (
        str(run.get("completed_at") or validation.get("checked_at") or "").strip()
        or datetime.fromtimestamp(run_dir.stat().st_mtime).astimezone().isoformat(timespec="seconds")
    )
    history_id = run_dir.name
    has_report = (run_dir / "report.md").is_file()
    has_matrix = (run_dir / "benchmark-matrix.json").is_file()
    status = str(run.get("status") or "")
    duration_ms = int(run.get("duration_ms") or 0)
    timing = _timing_breakdown(
        _read_run_state(history_id), None,
        {
            **run,
            "duration_ms": duration_ms,
            "execution_ms": run.get("execution_ms"),
            "queue_ms": run.get("queue_ms"),
        },
    )
    reason = str(run.get("reason") or final.get("reason") or "")
    raw_check = run.get("report_check") if isinstance(run.get("report_check"), dict) else {}
    stored_gate_failures = (
        run.get("gate_failures") if isinstance(run.get("gate_failures"), list) else []
    )
    original_status_label = str(
        run.get("status_label") or _status_label(status, final, raw_check, has_report)
    )
    normalized_check = raw_check
    if raw_check:
        # 旧 run 的 gate_failures 可能把空查询算成阻断项；按新口径重新拆分。
        from utils.benchmark_chain import split_chain_issues

        blocking_chain, chain_issue_defects = split_chain_issues(raw_check)
        normalized_check = dict(raw_check)
        normalized_check["chain_failures"] = blocking_chain
        normalized_check["chain_defects"] = chain_issue_defects
        replay_passed = _replay_passed(normalized_check)
        if replay_passed or not raw_check.get("passed"):
            normalized_check["passed"] = replay_passed
        gate_failures = _gate_failures(normalized_check)
    else:
        gate_failures = run.get("gate_failures") if isinstance(run.get("gate_failures"), list) else []
    from utils.benchmark_partial_report import collect_chain_defects

    chain_defects = collect_chain_defects(normalized_check)
    report_check = normalized_check
    replayed = (
        bool(raw_check) and not bool(raw_check.get("passed"))
        and _replay_passed(normalized_check)
    )
    if replayed:
        reason = "离线回放按新口径通过：检索链路空查询仅计缺陷，不拦交付"
    status_label = original_status_label
    if replayed:
        status_label = f"{STATUS_LABELS['completed']} · 新口径复判"
    reuse = run.get("reuse") if isinstance(run.get("reuse"), dict) else None
    if not reuse:
        reuse = None
    if reuse:
        # 复用记录不是新分析：历史里必须一眼看出“复用”而不是“刚跑完”。
        status_label = STATUS_LABELS["reused"]
    artifacts = []
    if has_report:
        artifacts.append({
            "kind": "benchmark_report",
            "label": "对标报告",
            "path": f"outputs/mkt001-benchmark/{history_id}/report.md",
            "url": _report_url(history_id),
        })
    if has_matrix:
        artifacts.append({
            "kind": "benchmark_matrix",
            "label": "对标矩阵",
            "path": f"outputs/mkt001-benchmark/{history_id}/benchmark-matrix.json",
            "url": _matrix_url(history_id),
        })
    return {
        "id": history_id,
        "run_id": str(run.get("run_id") or history_id),
        "target": target,
        "competitors": competitors[:8],
        "completed_at": completed_at,
        "question": str(run.get("question") or ""),
        "trigger": str(run.get("trigger") or ""),
        "report_check": {
            "passed": bool(report_check.get("passed")),
            "sections_passed": bool(sections.get("passed")),
            "conclusions_passed": int(conclusions.get("passed") or 0),
            "conclusions_checked": int(conclusions.get("checked") or 0),
        },
        "status": status,
        "status_label": status_label,
        "duration_ms": duration_ms,
        "duration_text": _duration_text(duration_ms),
        "execution_ms": timing["execution_ms"],
        "queue_ms": timing["queue_ms"],
        "execution_text": timing["execution_text"],
        "queue_text": timing["queue_text"],
        "reason": reason,
        "replayed": replayed,
        "original_status_label": original_status_label,
        "original_gate_failures": stored_gate_failures,
        "original_failure_count": len(stored_gate_failures),
        "gate_failures": gate_failures,
        "chain_defects": chain_defects,
        "chain_defect_count": len(chain_defects),
        "has_report": has_report,
        "has_matrix": has_matrix,
        "final": final,
        "final_blocked": final.get("blocked"),
        "reuse": reuse,
        "source_completed_at": str(
            run.get("source_completed_at")
            or (reuse.get("source_completed_at") if reuse else "")
            or ""
        ),
        "report_url": _report_url(history_id),
        "matrix_url": _matrix_url(history_id),
        "artifacts": artifacts,
    }


def _is_benchmark_history(run_dir: Path) -> bool:
    """排除误认领的历史目录：有运行态时以 skill_id 为准。"""
    state_path = PROJECT_DIR / "runtime" / "skill-runs" / run_dir.name / "run-state.json"
    if not state_path.is_file():
        return True
    state = _read_json(state_path)
    skill_id = str(state.get("skill_id") or state.get("skill_name") or "")
    return not skill_id or "benchmark" in skill_id


def list_runs(limit: int = 50) -> list[dict[str, Any]]:
    """按完成时间倒序列出已有竞品对标运行（只读）。"""
    if not HISTORY_ROOT.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for run_dir in HISTORY_ROOT.iterdir():
        if not run_dir.is_dir() or not _SAFE_ID.fullmatch(run_dir.name):
            continue
        if not _is_benchmark_history(run_dir):
            continue
        summary = _summarize(run_dir)
        if summary:
            items.append(summary)
    items.sort(key=lambda item: str(item.get("completed_at", "")), reverse=True)
    return items[:limit]


def load_run(history_id: str) -> dict[str, Any]:
    """读取一次运行的完整报告与矩阵；非法 ID 或不存在时抛出异常。"""
    if not _SAFE_ID.fullmatch(str(history_id or "")):
        raise ValueError("历史记录 ID 非法。")
    root = HISTORY_ROOT.resolve()
    run_dir = (root / history_id).resolve()
    if root not in run_dir.parents:
        raise ValueError("历史记录 ID 非法。")
    if not run_dir.is_dir():
        raise FileNotFoundError("历史记录不存在。")
    summary = _summarize(run_dir)
    if summary is None:
        raise FileNotFoundError("历史记录不存在。")
    try:
        report = (run_dir / "report.md").read_text(encoding="utf-8-sig")
    except OSError:
        report = ""
    return {
        "summary": summary,
        "run": _read_json(run_dir / "run.json"),
        "report": report,
        "matrix": _read_json(run_dir / "benchmark-matrix.json"),
    }


def update_run_state_snapshot(run_id: str, state: dict[str, Any]) -> None:
    """把 run-state 的最终状态回填进历史 run.json。

    交付门禁写 completed / final.blocked 发生在历史登记之后，这里补一次快照，
    让历史记录本身能独立核对“status=completed 且 final.blocked=false”。
    运行目录不存在时静默跳过（未登记历史即无可回填）。
    """
    history_id = str(run_id or "").strip()
    if not _SAFE_ID.fullmatch(history_id):
        return
    path = HISTORY_ROOT / history_id / "run.json"
    if not path.is_file() or not isinstance(state, dict):
        return
    payload = _read_json(path)
    final = state.get("final") if isinstance(state.get("final"), dict) else {}
    payload["status"] = str(state.get("status") or payload.get("status") or "")
    payload["status_label"] = _status_label(
        payload["status"], final,
        payload.get("report_check") if isinstance(payload.get("report_check"), dict) else {},
        (path.parent / "report.md").is_file(),
    )
    timing = _timing_breakdown(state, None, payload)
    for key in ("duration_ms", "execution_ms", "queue_ms", "execution_text", "queue_text"):
        payload[key] = timing[key]
    payload["reason"] = str(final.get("reason") or payload.get("reason") or "")
    payload["delivery"] = str(final.get("delivery") or payload.get("delivery") or "")
    payload["completed_stages"] = state.get("completed_stages") or []
    payload["final"] = final
    payload["validation"] = state.get("validation") if isinstance(state.get("validation"), dict) else {}
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8",
    )


def write_run(
    *,
    run_id: str,
    question: str,
    report: str,
    report_check: dict[str, Any],
    state: dict[str, Any] | None = None,
    workspace: str = "",
    matrix_path: Path | str | None = None,
    trigger: str = "manual",
    fallback_target: str = "",
) -> dict[str, Any]:
    """把一次完成的对标落盘并返回历史条目（用于项目台账与页面刷新）。"""
    history_id = str(run_id or "").strip()
    if not _SAFE_ID.fullmatch(history_id):
        raise ValueError("Run ID 非法，无法写入对标历史。")
    run_dir = HISTORY_ROOT / history_id
    run_dir.mkdir(parents=True, exist_ok=True)

    matrix: dict[str, Any] = {}
    source = Path(matrix_path) if matrix_path else None
    if source and source.is_file():
        try:
            matrix = json.loads(source.read_text(encoding="utf-8-sig"))
            if not isinstance(matrix, dict):
                matrix = {}
        except (OSError, ValueError):
            matrix = {}
    if matrix:
        write_matrix(
            run_dir / "benchmark-matrix.json", matrix,
            canonicalize=False, encoding="utf-8",
        )
    (run_dir / "report.md").write_text(str(report or ""), encoding="utf-8")

    state = state if isinstance(state, dict) else {}
    target, competitors = _target_and_competitors({}, matrix, fallback_target)
    final = state.get("final") if isinstance(state.get("final"), dict) else {}
    check = report_check if isinstance(report_check, dict) else {}
    failure = state.get("failure") if isinstance(state.get("failure"), dict) else {}
    status = str(state.get("status") or "")
    timing = _timing_breakdown(state)
    duration_ms = timing["duration_ms"]
    reason = str(
        final.get("reason") or failure.get("reason") or ""
    )
    payload = {
        "run_id": history_id,
        "skill_id": "competitor-benchmarking",
        "target": target,
        "competitors": competitors,
        "question": str(question or ""),
        "trigger": str(trigger or "manual"),
        "completed_at": _now(),
        "created_at": str(state.get("created_at") or ""),
        "updated_at": str(state.get("updated_at") or ""),
        "workspace": str(workspace or ""),
        "status": status,
        "status_label": _status_label(
            status, final, check, (run_dir / "report.md").is_file(),
        ),
        "duration_ms": duration_ms,
        "execution_ms": timing["execution_ms"],
        "queue_ms": timing["queue_ms"],
        "execution_text": timing["execution_text"],
        "queue_text": timing["queue_text"],
        "reason": reason,
        "gate_failures": _gate_failures(check),
        "delivery": str(final.get("delivery") or ""),
        "completed_stages": state.get("completed_stages") or [],
        "final": final,
        "report_check": check,
        "validation": state.get("validation") if isinstance(state.get("validation"), dict) else {},
        "files": {"report": "report.md", "matrix": "benchmark-matrix.json"},
    }
    (run_dir / "run.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8",
    )

    report_url = _report_url(history_id)
    matrix_url = _matrix_url(history_id)
    artifacts = []
    if (run_dir / "report.md").is_file():
        artifacts.append({
            "kind": "benchmark_report",
            "label": "对标报告",
            "path": f"outputs/mkt001-benchmark/{history_id}/report.md",
            "url": report_url,
        })
    if (run_dir / "benchmark-matrix.json").is_file():
        artifacts.append({
            "kind": "benchmark_matrix",
            "label": "对标矩阵",
            "path": f"outputs/mkt001-benchmark/{history_id}/benchmark-matrix.json",
            "url": matrix_url,
        })
    return {
        "history_id": history_id,
        "run_id": history_id,
        "target": target,
        "competitors": competitors,
        "completed_at": payload["completed_at"],
        "report_check": payload["report_check"],
        "report_url": report_url,
        "matrix_url": matrix_url,
        "artifacts": artifacts,
    }


def write_reuse_run(
    *,
    job_id: str,
    origin_history_id: str,
    origin_run_id: str,
    question: str,
    report: str,
    matrix: dict[str, Any] | None,
    report_check: dict[str, Any] | None,
    final: dict[str, Any] | None,
    gate_failures: list[Any] | None = None,
    source_completed_at: str = "",
    workspace: str = "",
    status: str = "completed",
) -> dict[str, Any]:
    """登记一次“复用已有运行”的历史记录。

    复用不是新分析：单独落一条历史并显式标记来源运行与生成时间，
    避免用户把它误认为刚跑出来的新结论。报告/矩阵按原样复制，便于直接打开核对。
    """
    history_id = str(job_id or "").strip()
    if not _SAFE_ID.fullmatch(history_id):
        raise ValueError("复用任务 ID 非法，无法登记历史。")
    run_dir = HISTORY_ROOT / history_id
    run_dir.mkdir(parents=True, exist_ok=True)
    text = str(report or "")
    if text:
        (run_dir / "report.md").write_text(text, encoding="utf-8")
    if isinstance(matrix, dict) and matrix:
        write_matrix(
            run_dir / "benchmark-matrix.json", matrix,
            canonicalize=False, encoding="utf-8",
        )
    reuse = {
        "mode": "full",
        "source_history_id": str(origin_history_id or ""),
        "source_run_id": str(origin_run_id or ""),
        "source_completed_at": str(source_completed_at or ""),
        "reused_at": _now(),
        "model_calls": 0,
    }
    check = report_check if isinstance(report_check, dict) else {}
    payload = {
        "run_id": history_id,
        "skill_id": "competitor-benchmarking",
        "origin_run_id": str(origin_run_id or ""),
        "origin_history_id": str(origin_history_id or ""),
        "reuse": reuse,
        "question": str(question or ""),
        "trigger": "reuse",
        "completed_at": _now(),
        "source_completed_at": str(source_completed_at or ""),
        "workspace": str(workspace or ""),
        "status": "reused",
        "status_label": STATUS_LABELS["reused"],
        "duration_ms": 0,
        "execution_ms": 0,
        "queue_ms": 0,
        "execution_text": "—",
        "queue_text": "—",
        "reason": "命中报告级缓存，未重新调用模型。",
        "gate_failures": list(gate_failures or []),
        "delivery": str((final or {}).get("delivery") or status or ""),
        "completed_stages": [],
        "final": final if isinstance(final, dict) else {},
        "report_check": check,
        "validation": {},
        "files": {"report": "report.md", "matrix": "benchmark-matrix.json"},
    }
    (run_dir / "run.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8",
    )
    return {
        "history_id": history_id,
        "run_id": history_id,
        "origin_history_id": str(origin_history_id or ""),
        "reuse": reuse,
        "report_url": _report_url(history_id),
        "matrix_url": _matrix_url(history_id),
    }


def _write_runtime_report(run_dir: Path, workspace: Path, run_id: str,
                          question: str, report_check: dict[str, Any],
                          dag: dict[str, Any], result: dict[str, Any],
                          state: dict[str, Any]) -> str:
    """从运行工作区取报告；只有部分交付报告时用真实 run_id 重新生成。"""
    full = run_dir / "outputs" / "benchmark-report.md"
    if full.is_file():
        try:
            return full.read_text(encoding="utf-8-sig")
        except OSError:
            pass
    partial = run_dir / "outputs" / "benchmark-partial-report.md"
    if report_check:
        try:
            from utils.benchmark_partial_report import build_partial_report

            markdown = build_partial_report(
                run_id=run_id,
                question=question,
                root=run_dir,
                report_check=report_check,
                dag_result=dag or result.get("dag"),
                retrieval_chain=result.get("retrieval_chain") or {},
                elapsed_ms=int(result.get("duration_ms") or _state_duration_ms(state)),
            )
            if partial.parent.is_dir():
                partial.write_text(markdown, encoding="utf-8")
            return markdown
        except Exception:  # noqa: BLE001 - 生成失败退回已有文件
            pass
    if partial.is_file():
        try:
            return partial.read_text(encoding="utf-8-sig")
        except OSError:
            return ""
    return ""


def _persist_history_entry(
    *,
    run_id: str,
    target: str,
    competitors: list[str],
    question: str,
    workspace: str,
    status: str,
    final: dict[str, Any],
    report_check: dict[str, Any],
    report: str,
    matrix: dict[str, Any] | None,
    duration_ms: int,
    reason: str,
    completed_stages: list[Any] | None = None,
    trigger: str = "runtime-backfill",
    completed_at: str = "",
    execution_ms: int = 0,
    queue_ms: int = 0,
) -> dict[str, Any]:
    run_dir = HISTORY_ROOT / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    if report:
        (run_dir / "report.md").write_text(report, encoding="utf-8")
    if matrix:
        write_matrix(
            run_dir / "benchmark-matrix.json", matrix,
            canonicalize=False, encoding="utf-8",
        )
    payload = {
        "run_id": run_id,
        "skill_id": "competitor-benchmarking",
        "target": target,
        "competitors": competitors,
        "question": question,
        "trigger": trigger,
        "completed_at": completed_at or _now(),
        "workspace": workspace,
        "status": status,
        "status_label": _status_label(
            status, final, report_check, (run_dir / "report.md").is_file(),
        ),
        "duration_ms": duration_ms,
        "execution_ms": execution_ms or duration_ms,
        "queue_ms": max(0, int(queue_ms or 0)),
        "execution_text": _duration_text(execution_ms or duration_ms),
        "queue_text": _duration_text(queue_ms),
        "reason": reason,
        "gate_failures": _gate_failures(report_check),
        "delivery": str((final or {}).get("delivery") or ""),
        "completed_stages": completed_stages or [],
        "final": final or {},
        "report_check": report_check or {},
        "validation": {},
        "files": {"report": "report.md", "matrix": "benchmark-matrix.json"},
    }
    (run_dir / "run.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    return payload


def record_terminal_job(job: dict[str, Any]) -> dict[str, Any] | None:
    """后台任务进入终态时兜底写历史（失败/取消/被拦/中断都不会消失）。

    已由交付流程登记过的运行只更新状态、耗时与原因，不覆盖既有报告内容。
    """
    if not isinstance(job, dict):
        return None
    status = str(job.get("status") or "")
    if status not in {"completed", "blocked", "failed", "cancelled", "needs_repair"}:
        return None
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    run_id = str(result.get("run_id") or job.get("skill_run_id") or "").strip()
    if not _SAFE_ID.fullmatch(run_id):
        return None
    run_dir = HISTORY_ROOT / run_id
    payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
    question = str(payload.get("question") or "")
    error = job.get("error") if isinstance(job.get("error"), dict) else {}
    final = result.get("final") if isinstance(result.get("final"), dict) else {}
    if not final:
        final = {
            "blocked": bool(result.get("blocked")) or status in {"blocked", "needs_repair"},
            "delivery": str(result.get("delivery") or ("partial" if status == "blocked" else status)),
        }
    reason = str(result.get("reason") or final.get("reason") or error.get("message") or "")
    runtime_state = _read_run_state(run_id)
    timing = _timing_breakdown(runtime_state, job)

    if (run_dir / "run.json").is_file():
        existing = _read_json(run_dir / "run.json")
        report_check = existing.get("report_check") if isinstance(existing.get("report_check"), dict) else {}
        if not report_check and isinstance(result.get("report_check"), dict):
            report_check = result["report_check"]
        existing["status"] = status
        existing["status_label"] = _status_label(
            status, final, report_check, (run_dir / "report.md").is_file(),
        )
        # 分开记录执行耗时与排队时长；duration_ms 保持总时长兼容旧口径。
        timing = _timing_breakdown(runtime_state, job, existing)
        existing.update(timing)
        if reason:
            existing["reason"] = reason
        if final:
            existing["final"] = final
        existing["updated_at"] = _now()
        (run_dir / "run.json").write_text(
            json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8",
        )
        return existing

    workspace = Path(str(result.get("workspace") or ""))
    if workspace.is_dir():
        run_root = workspace
    else:
        run_root = PROJECT_DIR / "runtime" / "skill-runs" / run_id
    report_check = result.get("report_check") if isinstance(result.get("report_check"), dict) else {}
    dag = _read_json(run_root / "outputs" / "benchmark-dag.json") if run_root.is_dir() else {}
    report = _write_runtime_report(run_root, run_root, run_id, question, report_check,
                                   dag, result, {}) if run_root.is_dir() else ""
    matrix = _read_json(run_root / "outputs" / "benchmark-matrix.json") if run_root.is_dir() else {}
    target = str(dag.get("target") or question[:40] or "")
    return _persist_history_entry(
        run_id=run_id,
        target=target,
        competitors=[],
        question=question,
        workspace=str(run_root),
        status=status,
        final=final,
        report_check=report_check,
        report=report,
        matrix=matrix or None,
        duration_ms=timing["duration_ms"],
        execution_ms=timing["execution_ms"],
        queue_ms=timing["queue_ms"],
        reason=reason,
        trigger="job-terminal",
        completed_at=_iso_time(job.get("updated_at")),
    )


def _enrich_existing_history(run_dir: Path, state: dict[str, Any],
                             job: dict[str, Any] | None) -> bool:
    payload = _read_json(run_dir / "run.json")
    if not payload:
        return False
    changed = False
    if payload.get("trigger") in {"runtime-backfill", "job-terminal"}:
        completed_at = _iso_time(
            (job or {}).get("updated_at")
            or state.get("updated_at")
            or state.get("created_at")
        )
        if completed_at and payload.get("completed_at") != completed_at:
            payload["completed_at"] = completed_at
            changed = True
    timing = _timing_breakdown(state, job, payload)
    for key in ("duration_ms", "execution_ms", "queue_ms", "execution_text", "queue_text"):
        if payload.get(key) != timing[key]:
            payload[key] = timing[key]
            changed = True
    if not payload.get("status"):
        payload["status"] = str(state.get("status") or "completed")
        changed = True
    final = payload.get("final") if isinstance(payload.get("final"), dict) else {}
    label = _status_label(
        payload["status"], final,
        payload.get("report_check") if isinstance(payload.get("report_check"), dict) else {},
        (run_dir / "report.md").is_file(),
    )
    if payload.get("status_label") != label:
        payload["status_label"] = label
        changed = True
    if not payload.get("reason"):
        final = payload.get("final") if isinstance(payload.get("final"), dict) else {}
        reason = str(final.get("reason") or "")
        if not reason and job:
            reason = str(
                (job.get("error") or {}).get("message") if isinstance(job.get("error"), dict) else ""
            )
        if reason:
            payload["reason"] = reason
            changed = True
    if not payload.get("question") and job:
        question = str((job.get("payload") or {}).get("question") or "")
        if question:
            payload["question"] = question
            changed = True
    if changed:
        (run_dir / "run.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8",
        )
    return changed


def _create_history_from_runtime(
    run_id: str, run_dir: Path, state: dict[str, Any],
    job: dict[str, Any] | None,
) -> bool:
    result = job.get("result") if job and isinstance(job.get("result"), dict) else {}
    raw_status = str(state.get("status") or (job or {}).get("status") or "")
    final = state.get("final") if isinstance(state.get("final"), dict) else {}
    if not final and result:
        final = {
            "blocked": bool(result.get("blocked")),
            "delivery": str(result.get("delivery") or ""),
            "reason": str(result.get("reason") or ""),
        }
    status = raw_status
    if raw_status in {"queued", "running"}:
        status = "interrupted"
        final = {
            "blocked": True,
            "delivery": "interrupted",
            "reason": "服务重启前任务未收口，无 final 事件；检查点保留。",
        }
    report_check = result.get("report_check") if isinstance(result.get("report_check"), dict) else {}
    payload = (job or {}).get("payload") if isinstance((job or {}).get("payload"), dict) else {}
    question = str(payload.get("question") or "")
    dag = _read_json(run_dir / "outputs" / "benchmark-dag.json")
    target = str(dag.get("target") or "")
    report = _write_runtime_report(run_dir, run_dir, run_id, question, report_check,
                                   dag, result, state)
    matrix = _read_json(run_dir / "outputs" / "benchmark-matrix.json")
    failure = state.get("failure") if isinstance(state.get("failure"), dict) else {}
    reason = str(final.get("reason") or failure.get("reason") or "")
    timing = _timing_breakdown(state, job)
    _persist_history_entry(
        run_id=run_id,
        target=target,
        competitors=[],
        question=question,
        workspace=str(run_dir),
        status=status,
        final=final,
        report_check=report_check,
        report=report,
        matrix=matrix or None,
        duration_ms=timing["duration_ms"],
        execution_ms=timing["execution_ms"],
        queue_ms=timing["queue_ms"],
        reason=reason,
        completed_stages=state.get("completed_stages") or [],
        completed_at=_iso_time(state.get("updated_at") or state.get("created_at")),
    )
    return True


def backfill_runtime_history(
    jobs_root: Path | str | None = None,
    runs_root: Path | str | None = None,
) -> dict[str, int]:
    """把 runtime 里已有但历史目录缺失的运行补登记；不覆盖已有报告。

    返回 ``{"created": n, "updated": n, "skipped": n, "job_only": n}``。
    """
    jobs_dir = Path(jobs_root) if jobs_root else PROJECT_DIR / "runtime" / "benchmark-jobs"
    runs_dir = Path(runs_root) if runs_root else PROJECT_DIR / "runtime" / "skill-runs"
    stats = {"created": 0, "updated": 0, "skipped": 0, "job_only": 0}
    jobs: dict[str, dict[str, Any]] = {}
    if jobs_dir.is_dir():
        for path in jobs_dir.glob("bm-*.json"):
            job = _read_json(path)
            if not job:
                continue
            result = job.get("result") if isinstance(job.get("result"), dict) else {}
            run_id = str(result.get("run_id") or job.get("skill_run_id") or "").strip()
            if _SAFE_ID.fullmatch(run_id):
                jobs[run_id] = job
    if runs_dir.is_dir():
        for run_path in sorted(runs_dir.iterdir()):
            if not run_path.is_dir() or not _SAFE_ID.fullmatch(run_path.name):
                continue
            state = _read_json(run_path / "run-state.json")
            if not state:
                continue
            skill_id = str(state.get("skill_id") or state.get("skill_name") or "")
            if "benchmark" not in skill_id and not (
                run_path / "outputs" / "benchmark-dag.json"
            ).is_file():
                continue
            run_id = str(state.get("run_id") or run_path.name)
            job = jobs.get(run_id) or jobs.get(run_path.name)
            job_status = str((job or {}).get("status") or "")
            if job_status in {"queued", "running"}:
                stats["skipped"] += 1
                continue
            history_dir = HISTORY_ROOT / run_id
            if (history_dir / "run.json").is_file():
                if _enrich_existing_history(history_dir, state, job):
                    stats["updated"] += 1
                else:
                    stats["skipped"] += 1
                continue
            try:
                if _create_history_from_runtime(run_id, run_path, state, job):
                    stats["created"] += 1
            except Exception:  # noqa: BLE001 - 单条回填失败不阻断其余
                stats["skipped"] += 1
    for run_id, job in jobs.items():
        if (HISTORY_ROOT / run_id / "run.json").is_file():
            continue
        if str(job.get("status") or "") in {"queued", "running"}:
            continue
        try:
            if record_terminal_job(job):
                stats["job_only"] += 1
        except Exception:  # noqa: BLE001 - 单条回填失败不阻断其余
            pass
    return stats
