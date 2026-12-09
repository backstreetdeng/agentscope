"""竞品对标超时预算的唯一配置入口。

所有阶段超时都从 ``model_config/config.json`` 的 ``benchmark_timeouts`` 读取，
代码里只保留兜底默认值；不允许在业务流程里散落新的魔法数字。

阶段约定：
- dag：DAG 取证（规划 + 节点执行 + ReAct 补证）
- report：报告撰写（模型流式/一次性回复、空正文重试、修复轮）
- validate：报告装配、交付门禁、检索台账与历史登记

超时不再静默：超时后写 ``needs_repair``，并把 run_id、失败阶段、已完成阶段
记进 ``run-state.json``，便于按 run_id 续跑。
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Iterable

from skill_runtime.harness_state import canonical_state, transition_state

DEFAULTS: dict[str, int] = {
    "total_seconds": 1800,
    "dag_seconds": 600,
    "report_seconds": 900,
    "validate_seconds": 120,
    "repair_round_seconds": 300,
    "empty_retry_seconds": 180,
    "dag_tool_seconds": 70,
    "dag_planner_seconds": 60,
    "react_node_seconds": 90,
    "react_decision_seconds": 90,
    "react_decision_retries": 2,
}

STAGES = ("dag", "report", "validate")

CONFIG_SECTION = "benchmark_timeouts"


# 阶段产物就绪判定：报告阶段必须已产出矩阵，否则对应计划任务不能算完成。
_STAGE_ARTIFACTS = {"dag": "benchmark-dag.json", "report": "benchmark-matrix.json"}


def _stage_artifacts_ready(context: Any, stage: str) -> bool | None:
    filename = _STAGE_ARTIFACTS.get(stage)
    if not filename:
        return True
    outputs = getattr(context, "outputs_dir", None)
    if outputs is None:
        return None
    return (Path(outputs) / filename).is_file()


def reconcile_benchmark_plan(
    context: Any,
    *,
    stage: str,
    status: str,
    reason: str = "",
    summary: str = "",
    evidence: list[str] | None = None,
) -> list[str]:
    """由调度器按阶段收口计划任务；上下文不支持时静默跳过（测试替身等）。"""

    handler = getattr(context, "reconcile_plan_stage", None)
    if not callable(handler):
        return []
    return handler(
        stage, status=status, reason=reason, summary=summary, evidence=evidence,
    )


def finalize_benchmark_plan(
    context: Any,
    *,
    completed_stages: list[str] | None = None,
    failed_stage: str = "",
    reason: str = "",
) -> list[str]:
    """运行收口：确保没有计划任务停在 pending/running。"""

    handler = getattr(context, "finalize_plan", None)
    if not callable(handler):
        return []
    return handler(
        completed_stages=completed_stages, failed_stage=failed_stage, reason=reason,
    )


class BenchmarkStageTimeout(RuntimeError):
    """某个阶段超过预算；stage/completed 用于向调用方说明卡在哪。"""

    def __init__(self, stage: str, seconds: int, completed_stages: Iterable[str] | None = None) -> None:
        self.stage = stage
        self.seconds = int(seconds)
        self.completed_stages = list(completed_stages or [])
        done = "、".join(self.completed_stages) if self.completed_stages else "无"
        super().__init__(
            f"竞品对标阶段超时：{stage} 超过 {self.seconds}s；已完成阶段：{done}"
        )


def benchmark_timeouts(config: dict[str, Any] | None = None) -> dict[str, int]:
    """合并配置与默认值，保证每个键都是正整数。"""

    raw = {}
    if isinstance(config, dict):
        section = config.get(CONFIG_SECTION)
        if isinstance(section, dict):
            raw = section
    merged: dict[str, int] = {}
    for key, default in DEFAULTS.items():
        value = raw.get(key, default)
        try:
            number = int(value)
        except (TypeError, ValueError):
            number = int(default)
        # 重试次数允许 0（只调用一次）；其余秒数至少 1 秒。
        merged[key] = max(0, number) if key.endswith("_retries") else max(1, number)
    return merged


def stage_seconds(config: dict[str, Any] | None, stage: str) -> int:
    values = benchmark_timeouts(config)
    return values[f"{stage}_seconds"]


async def run_stage(
    stage: str,
    awaitable: Awaitable[Any],
    seconds: int,
    completed_stages: Iterable[str] | None = None,
) -> Any:
    """按阶段预算等待任务；超时抛 BenchmarkStageTimeout（协程会被取消）。"""

    try:
        return await asyncio.wait_for(awaitable, timeout=max(1, int(seconds)))
    except TimeoutError as exc:
        raise BenchmarkStageTimeout(stage, seconds, completed_stages) from exc


def mark_benchmark_interrupted(
    context: Any,
    *,
    stage: str,
    timeout_seconds: int,
    completed_stages: Iterable[str] | None = None,
    reason: str = "",
    artifacts: dict[str, str] | None = None,
) -> dict[str, Any]:
    """把运行标记为 needs_repair，并保留 run_id / 已完成阶段 / 产物路径。

    ``context`` 是 ``SkillRunContext``；这里只读写 run-state，不改取证产物。
    """

    completed = [str(item) for item in (completed_stages or [])]
    state = context.load_state()
    transition_state(
        state, "needs_repair", scope="run", who="mark_benchmark_interrupted",
        why=reason or f"{stage} 阶段超时",
        evidence=[{"stage": stage, "timeout_seconds": int(timeout_seconds)}],
        run_id=context.run_id,
    )
    state["run_id"] = context.run_id
    resume = dict(state.get("resume") or {})
    attempt = int(resume.get("attempts") or 0) + 1
    resume.update({
        "run_id": context.run_id,
        "failed_stage": stage,
        "timeout_seconds": int(timeout_seconds),
        "completed_stages": completed,
        "reason": reason or f"{stage} 阶段超时",
        "attempts": attempt,
        "aborted_at": datetime.now().isoformat(timespec="seconds"),
        "workspace": str(context.root),
        "artifacts": dict(artifacts or {}),
    })
    state["resume"] = resume
    context.save_state(state)
    _sync_manifest(context, state)
    context.checkpoint(
        f"阶段超时：{stage}（{timeout_seconds}s）；已完成阶段："
        f"{('、'.join(completed) if completed else '无')}；可凭 run_id 续跑。",
        {
            "stage": stage,
            "timeout_seconds": int(timeout_seconds),
            "completed_stages": completed,
            "run_id": context.run_id,
            "resume": resume,
        },
    )
    # 失败阶段的计划任务落为 failed，下游未执行落为 blocked，不留 pending。
    finalize_benchmark_plan(
        context, completed_stages=completed, failed_stage=stage,
        reason=reason or f"{stage} 阶段超时",
    )
    return context.load_state()


def resume_stage(state: dict[str, Any]) -> str:
    """从 run-state 读出上次卡住的阶段；无记录时返回空串。"""

    resume = state.get("resume") if isinstance(state.get("resume"), dict) else {}
    return str(resume.get("failed_stage") or "")


def _advance_state(state: dict[str, Any], stage: str, status: str) -> list[str]:
    previous_resume = state.get("resume") if isinstance(state.get("resume"), dict) else {}
    completed = [str(item) for item in (state.get("completed_stages") or [])]
    for item in previous_resume.get("completed_stages") or []:
        if str(item) not in completed:
            completed.append(str(item))
    if stage not in completed:
        completed.append(stage)
    ordered = [item for item in STAGES if item in completed]
    state["completed_stages"] = ordered
    state.pop("resume", None)
    current = canonical_state(state.get("status"))
    target = canonical_state(status)
    if current == "delivered" and target == "completed":
        # delivered 已包含 completed；后续阶段收口不再降级状态机。
        return ordered
    transition_state(
        state, status, scope="run", who="mark_benchmark_stage_completed",
        why=f"{stage} 阶段收口", evidence=[{"stage": stage, "status": status}],
        run_id=str(state.get("run_id") or ""),
    )
    return ordered


def _completed_allowed(state: dict[str, Any], final_blocked: bool | None) -> bool:
    """completed 的唯一放行条件：validation=passed 且 final.blocked=false。"""

    validation = state.get("validation") if isinstance(state.get("validation"), dict) else {}
    return validation.get("status") == "passed" and final_blocked is False


def _reject_completed(state: dict[str, Any], final_blocked: bool | None, where: str) -> None:
    validation = state.get("validation") if isinstance(state.get("validation"), dict) else {}
    raise ValueError(
        f"{where} 拒绝写入 completed：只有 validation=passed 且 final.blocked=false 才允许；"
        f"当前 validation={validation.get('status')!r}, final_blocked={final_blocked!r}"
    )


def _sync_manifest(context: Any, state: dict[str, Any]) -> None:
    try:
        from skill_runtime.run_manifest import finalize_manifest

        finalize_manifest(context, state)
    except Exception:  # noqa: BLE001 - manifest 同步失败不阻断状态收口
        pass


def mark_benchmark_stage_completed(
    context: Any,
    *,
    stage: str,
    status: str = "running",
    final_blocked: bool | None = None,
) -> dict[str, Any]:
    """阶段成功后回写：记录已完成阶段、清 resume 标记、推进运行状态。

    只动 run-state，不碰 DAG/报告产物。``status`` 在报告/校验未完成时用
    ``running``，全链路通过后才用 ``completed``；写 ``completed`` 时必须同时
    传入 ``final_blocked=False``，且 run-state 的 validation 已 passed，避免
    “status=completed 但 final.blocked=true”的并存状态。
    """

    state = context.load_state()
    if status == "completed" and not _completed_allowed(state, final_blocked):
        _reject_completed(state, final_blocked, "mark_benchmark_stage_completed")
    ordered = _advance_state(state, stage, status)
    state["run_id"] = context.run_id
    context.save_state(state)
    _sync_manifest(context, state)
    context.checkpoint(
        f"阶段完成：{stage}；已完成阶段：{'、'.join(ordered)}；运行状态：{status}。",
        {"stage": stage, "completed_stages": ordered, "status": status, "run_id": context.run_id},
    )
    # 调度器收口：阶段跑完即自动把对应计划任务置完成，不依赖模型最后补状态。
    reconciled: list[str] = []
    if stage == "validate" and status == "completed":
        reconciled = reconcile_benchmark_plan(
            context, stage="validate", status="completed",
            summary="调度器收口：交付门禁通过，独立验收成立",
            evidence=["report_check.passed=true"],
        )
    elif stage in _STAGE_ARTIFACTS:
        ready = _stage_artifacts_ready(context, stage)
        if ready:
            reconciled = reconcile_benchmark_plan(
                context, stage=stage, status="completed",
                summary=f"调度器收口：{stage} 阶段已完成",
            )
        elif ready is False:
            reconciled = reconcile_benchmark_plan(
                context, stage=stage, status="failed",
                reason=f"{stage} 阶段结束但未产出 {_STAGE_ARTIFACTS[stage]}",
            )
    if reconciled:
        state = context.load_state()
    return state


def mark_stage_completed_file(
    run_state_path: Path | str,
    *,
    stage: str,
    status: str = "running",
    final_blocked: bool | None = None,
) -> dict[str, Any] | None:
    """按 run-state 文件回写阶段完成；文件不存在则不动（独立脚本无 run-state）。

    供 DAG 取证函数在自身结束时调用，保证网页/定时/脚本三种入口一致。
    与 ``mark_benchmark_stage_completed`` 共用 completed 门禁。
    """

    path = Path(run_state_path)
    if not path.is_file():
        return None
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict) or not state.get("run_id"):
        return None
    if status == "completed" and not _completed_allowed(state, final_blocked):
        _reject_completed(state, final_blocked, "mark_stage_completed_file")
    ordered = _advance_state(state, stage, status)
    # 文件入口（DAG 取证函数自收口）同样回填计划任务，避免只认 context 入口。
    from skill_runtime.core import reconcile_plan_dict

    reconcile_plan_dict(
        state,
        stage=stage,
        status="completed",
        summary=f"调度器收口：{stage} 阶段已完成",
    )
    state["updated_at"] = datetime.now().isoformat(timespec="seconds")
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    checkpoint = path.parent / "checkpoints.jsonl"
    try:
        with checkpoint.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "at": datetime.now().isoformat(timespec="seconds"),
                "message": f"阶段完成：{stage}；已完成阶段：{'、'.join(ordered)}；运行状态：{status}。",
                "data": {"stage": stage, "completed_stages": ordered, "status": status,
                         "run_id": state["run_id"]},
            }, ensure_ascii=False) + "\n")
    except OSError:
        pass
    return state


def elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
