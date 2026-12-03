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

PROJECT_DIR = Path(__file__).resolve().parents[1]
HISTORY_ROOT = PROJECT_DIR / "outputs" / "mkt001-benchmark"

_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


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
        "has_report": has_report,
        "has_matrix": has_matrix,
        "final": final,
        "final_blocked": final.get("blocked"),
        "report_url": _report_url(history_id),
        "matrix_url": _matrix_url(history_id),
        "artifacts": artifacts,
    }


def list_runs(limit: int = 50) -> list[dict[str, Any]]:
    """按完成时间倒序列出已有竞品对标运行（只读）。"""
    if not HISTORY_ROOT.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for run_dir in HISTORY_ROOT.iterdir():
        if not run_dir.is_dir() or not _SAFE_ID.fullmatch(run_dir.name):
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
    payload["status"] = str(state.get("status") or "")
    payload["completed_stages"] = state.get("completed_stages") or []
    payload["final"] = state.get("final") if isinstance(state.get("final"), dict) else {}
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
        (run_dir / "benchmark-matrix.json").write_text(
            json.dumps(matrix, ensure_ascii=False, indent=2), encoding="utf-8",
        )
    (run_dir / "report.md").write_text(str(report or ""), encoding="utf-8")

    state = state if isinstance(state, dict) else {}
    target, competitors = _target_and_competitors({}, matrix, fallback_target)
    payload = {
        "run_id": history_id,
        "target": target,
        "competitors": competitors,
        "question": str(question or ""),
        "trigger": str(trigger or "manual"),
        "completed_at": _now(),
        "workspace": str(workspace or ""),
        "status": str(state.get("status") or ""),
        "completed_stages": state.get("completed_stages") or [],
        "final": state.get("final") if isinstance(state.get("final"), dict) else {},
        "report_check": report_check if isinstance(report_check, dict) else {},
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
