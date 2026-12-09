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
    # 单轮硬预算合计 1500s（25 分钟）：DAG ≤720 + 报告 ≤600 + 校验 ≤120 + 收尾 60。
    # 报告段只认写入型工具和产物变化；DAG 抬到 720s 给复盘留出模型诊断与一次
    # 有界补证的时间。到点按已落盘分片确定性装配收口。
    "total_seconds": 1500,
    # DAG 软/硬上限：720s 到点先判状态，节点全部收口才延长到 900s；
    # 延长期间只允许装配/验收/落盘，禁止新检索与 ReAct。
    "dag_seconds": 720,
    "dag_hard_seconds": 900,
    # 阶段预算固定预留收口时间比例（约 15%）；节点执行不得占用这部分。
    "dag_closing_reserve_percent": 15,
    "report_seconds": 600,
    "validate_seconds": 120,
    "closing_seconds": 60,
    "repair_round_seconds": 120,
    "empty_retry_seconds": 120,
    "dag_tool_seconds": 70,
    "dag_planner_seconds": 60,
    "react_node_seconds": 90,
    # 单节点看门狗：超过即标 failed 并继续，不拖垮整图；运行时自身时限之外的最后一道保险。
    "react_node_watchdog_seconds": 120,
    "react_decision_seconds": 90,
    "react_decision_retries": 2,
    # 板块级预算：按该板块实际节点数动态分配，不再所有板块一刀切 300s。
    # 公式：clamp(overhead + 节点数 × per_node, min, max)，最终仍受 dag_seconds 约束。
    "react_board_seconds": 300,
    "react_board_node_seconds": 25,
    "react_board_overhead_seconds": 60,
    "react_board_min_seconds": 300,
    "react_board_max_seconds": 600,
    # 报告段模型流瞬断（httpcore.ReadError 等）的有界重试次数与退避基数。
    "report_transient_retries": 2,
    "report_retry_backoff_seconds": 5,
}

STAGES = ("dag", "report", "validate")

CONFIG_SECTION = "benchmark_timeouts"


# 阶段产物就绪判定：报告阶段必须已产出可解析矩阵 + 分章稿（或成稿），
# 否则「文件存在」会被误判成「阶段完成」。
_STAGE_ARTIFACTS = {"dag": "benchmark-dag.json", "report": "benchmark-matrix.json"}

REPORT_PARTS_REL = "working/report-parts"


def _matrix_ready(path: Path) -> bool:
    """矩阵必须能解析且有非空 cells；半截 JSON 不算产物就绪。"""

    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return isinstance(payload, dict) and bool(payload.get("cells"))


def _stage_artifacts_ready(context: Any, stage: str) -> bool | None:
    filename = _STAGE_ARTIFACTS.get(stage)
    if not filename:
        return True
    outputs = getattr(context, "outputs_dir", None)
    if outputs is None:
        return None
    outputs = Path(outputs)
    artifact = outputs / filename
    if not artifact.is_file():
        return False
    if stage == "dag":
        try:
            json.loads(artifact.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return False
        return True
    if stage == "report":
        # 报告阶段的可装配前提是矩阵完整可解析；分章稿缺失时装配可走确定性兜底，
        # 因此不以 report-parts 是否存在作为是否完成的判据，但矩阵格数必须与
        # working/cells.json 对齐，避免半截矩阵把 report 阶段误标为完成。
        if not _matrix_ready(artifact):
            return False
        from utils.benchmark_matrix_guard import matrix_completeness_errors

        try:
            payload = json.loads(artifact.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return False
        root = Path(getattr(context, "root", outputs.parent))
        return not matrix_completeness_errors(payload, root)
    return True


def reconcile_benchmark_plan(
    context: Any,
    *,
    stage: str,
    status: str,
    reason: str = "",
    summary: str = "",
    evidence: list[str] | None = None,
    demote: bool = False,
) -> list[str]:
    """由调度器按阶段收口计划任务；上下文不支持时静默跳过（测试替身等）。"""

    handler = getattr(context, "reconcile_plan_stage", None)
    if not callable(handler):
        return []
    return handler(
        stage, status=status, reason=reason, summary=summary, evidence=evidence,
        demote=demote,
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
    """某个阶段超过预算；stage/completed 用于向调用方说明卡在哪。

    ``extended`` 为真表示已从软上限延长到硬上限仍没跑完；此时 ``seconds``
    是硬上限，``soft_seconds`` 保留原软上限，便于报告写清「卡在哪一档」。
    """

    def __init__(
        self,
        stage: str,
        seconds: int,
        completed_stages: Iterable[str] | None = None,
        *,
        soft_seconds: int | None = None,
        hard_seconds: int | None = None,
        extended: bool = False,
    ) -> None:
        self.stage = stage
        self.seconds = int(seconds)
        self.soft_seconds = int(soft_seconds if soft_seconds is not None else seconds)
        self.hard_seconds = int(hard_seconds if hard_seconds is not None else seconds)
        self.extended = bool(extended)
        self.completed_stages = list(completed_stages or [])
        done = "、".join(self.completed_stages) if self.completed_stages else "无"
        suffix = "（已从软上限延长到硬上限，仍未跑完）" if self.extended else ""
        super().__init__(
            f"竞品对标阶段超时：{stage} 超过 {self.seconds}s{suffix}；已完成阶段：{done}"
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


def closing_reserve_seconds(config: dict[str, Any] | None = None, stage: str = "dag") -> int:
    """阶段预算中固定留给收口的秒数（默认 15%）；节点执行不得占用。"""

    values = benchmark_timeouts(config)
    soft = int(values.get(f"{stage}_seconds") or 0)
    percent = int(values.get("dag_closing_reserve_percent") or 0)
    if soft <= 1 or percent <= 0:
        return 0
    return max(0, min(soft - 1, int(soft * percent / 100)))


def dag_extend_decision(path: Path | str) -> tuple[bool, str]:
    """软上限到点时判断 DAG 是否只剩收口：节点全终态才允许延长到硬上限。

    读取 DAG 持续落盘的 ``benchmark-dag.json``；状态缺失/损坏/仍有 pending 或
    running 节点一律不延长，避免把「节点卡死」延长成更长的空等。
    """

    path = Path(path)
    if not path.is_file():
        return False, "DAG 状态文件不存在，无法确认节点是否已收口"
    try:
        state = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False, "DAG 状态文件无法解析，按未收口处理"
    if not isinstance(state, dict):
        return False, "DAG 状态格式异常，按未收口处理"
    if state.get("closing_only"):
        return True, "DAG 已标记只允许收口"
    nodes = state.get("nodes") if isinstance(state.get("nodes"), list) else []
    active = [
        node for node in nodes
        if isinstance(node, dict) and node.get("status") in ("pending", "running")
    ]
    if active:
        return False, f"仍有 {len(active)} 个节点未收口，不延长"
    if not nodes:
        return False, "尚无任何取证节点，延长不会产生新证据"
    return True, f"{len(nodes)} 个节点已全部收口，仅剩收口阶段"


class StageBudgetGate:
    """软/硬上限之间的收口闸门。

    软上限到点时，``can_extend`` 读取 DAG 实际状态；允许延长后把
    ``closing_only`` 置真，DAG 在延长期间只做装配/验收/落盘，
    不再发起新检索或 ReAct。
    """

    def __init__(
        self,
        decide: Any = None,
        *,
        soft_seconds: int = 0,
        hard_seconds: int = 0,
        closing_only_on_extend: bool = True,
    ) -> None:
        self._decide = decide
        self.soft_seconds = int(soft_seconds or 0)
        self.hard_seconds = int(hard_seconds or 0)
        self.closing_only_on_extend = bool(closing_only_on_extend)
        self.extended = False
        self.closing_only = False
        self.reason = ""

    def can_extend(self) -> bool:
        if self.hard_seconds <= self.soft_seconds:
            self.reason = "未配置硬上限"
            return False
        if self._decide is None:
            self.reason = "未提供收口判定"
            return False
        try:
            result = self._decide()
        except Exception as exc:  # noqa: BLE001 - 判定失败按不延长处理
            self.reason = f"收口判定失败：{type(exc).__name__}: {exc}"
            return False
        if isinstance(result, tuple):
            ok = bool(result[0])
            self.reason = str(result[1]) if len(result) > 1 else ""
        else:
            ok = bool(result)
            self.reason = "允许延长" if ok else "不允许延长"
        return ok

    def begin_extension(self) -> int:
        self.extended = True
        if self.closing_only_on_extend:
            self.closing_only = True
        return max(0, self.hard_seconds - self.soft_seconds)


async def run_stage(
    stage: str,
    awaitable: Awaitable[Any],
    seconds: int,
    completed_stages: Iterable[str] | None = None,
    *,
    hard_seconds: int = 0,
    gate: StageBudgetGate | None = None,
) -> Any:
    """按阶段预算等待任务；软上限到点且只剩收口时延长到硬上限。

    不延长或延长后仍超时，取消协程并抛 ``BenchmarkStageTimeout``；
    ``gate`` 的 ``closing_only`` 会在延长开始时置真，DAG 据此停掉新检索。
    """

    soft = max(1, int(seconds))
    hard = max(soft, int(hard_seconds or 0))
    task = asyncio.ensure_future(awaitable)
    try:
        done, _ = await asyncio.wait({task}, timeout=soft)
    except asyncio.CancelledError:
        task.cancel()
        raise
    if task in done:
        return task.result()
    extended = False
    if hard > soft and gate is not None and gate.can_extend():
        gate.begin_extension()
        extended = True
        try:
            done, _ = await asyncio.wait({task}, timeout=hard - soft)
        except asyncio.CancelledError:
            task.cancel()
            raise
        if task in done:
            return task.result()
    task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):
        pass
    raise BenchmarkStageTimeout(
        stage,
        hard if extended else soft,
        completed_stages,
        soft_seconds=soft,
        hard_seconds=hard,
        extended=extended,
    )


def flush_timeout_trace(
    harness: Any,
    outputs_dir: Path | str,
    *,
    stage: str,
    timeout_seconds: int,
    reason: str = "",
    dag_state: dict[str, Any] | None = None,
    tool_events: list[dict[str, Any]] | None = None,
    soft_seconds: int | None = None,
    extended: bool = False,
) -> dict[str, Any]:
    """超时/中断时也要落账：token、调用次数与各节点耗时写入 harness-trace。

    正常路径由 ``RunHarness.write`` 在阶段结束时落盘；超时分支会被取消，
    必须在这里补写，避免「超时即无账」。
    """

    events = list(tool_events or [])
    if harness is None:
        payload: dict[str, Any] = {"trace_id": "", "kind": "", "tool_calls": len(events)}
    else:
        payload = harness.summary(events)
    dag = dag_state if isinstance(dag_state, dict) else {}
    nodes = [node for node in dag.get("nodes") or [] if isinstance(node, dict)]
    status_counts: dict[str, int] = {}
    node_metrics = []
    for node in nodes:
        status = str(node.get("status") or "unknown")
        status_counts[status] = status_counts.get(status, 0) + 1
        node_metrics.append({
            "receipt_id": str(node.get("id") or ""),
            "tool": str(node.get("tool") or ""),
            "board": str(node.get("board") or ""),
            "status": status,
            "attempts": int(node.get("attempts") or 0),
            "elapsed_ms": int(node.get("elapsed_ms") or 0),
            "stop_reason": str(node.get("stop_reason") or node.get("error") or "")[:200],
        })
    payload.update({
        "partial": True,
        "timeout": {
            "stage": stage,
            "seconds": int(timeout_seconds),
            "soft_seconds": int(soft_seconds if soft_seconds is not None else timeout_seconds),
            "extended": bool(extended),
            "reason": reason,
        },
        "dag_status": str(dag.get("status") or ""),
        "evidence_count": len(dag.get("evidence") or []),
        "gap_count": len(dag.get("gaps") or dag.get("evidence_gaps") or []),
        "node_metrics": node_metrics,
        "node_status_counts": status_counts,
        "node_elapsed_ms_total": sum(item["elapsed_ms"] for item in node_metrics),
        "watchdog_timeouts": list(dag.get("watchdog_timeouts") or []),
    })
    path = Path(outputs_dir) / "harness-trace.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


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
        why=reason or f"{stage} 阶段超时", evidence=[{"stage": stage, "timeout_seconds": int(timeout_seconds)}],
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


def _stage_artifact_paths(context: Any, stage: str) -> dict[str, str]:
    outputs = getattr(context, "outputs_dir", None)
    root = getattr(context, "root", None)
    paths: dict[str, str] = {}
    if outputs is not None:
        paths["outputs_dir"] = str(outputs)
        filename = _STAGE_ARTIFACTS.get(stage)
        if filename:
            paths["expected"] = str(Path(outputs) / filename)
    if root is not None:
        paths["report_parts"] = str(Path(root) / REPORT_PARTS_REL)
    return paths


def record_benchmark_validation(
    context: Any,
    report_check: dict[str, Any] | None,
    *,
    stage: str = "validate",
) -> dict[str, Any]:
    """把交付门禁结果写成 validation 终态，避免被调度器以 pending 收口。

    失败时逐条列出阻断项（类别｜标题｜细节），便于页面和审计直接看到
    「是哪几项没过」，不再停留在 ``status=pending``。
    """

    from utils.benchmark_partial_report import collect_gate_failures, is_blocking_failure

    check = report_check if isinstance(report_check, dict) else {}
    try:
        failures = collect_gate_failures(check)
    except Exception:  # noqa: BLE001 - 诊断失败不能反过来阻断收口
        failures = []
    blocking = [item for item in failures if is_blocking_failure(item)]
    checks = [
        {
            "id": str(item.get("code") or item.get("title") or f"{stage}-failure"),
            "passed": False,
            "detail": (
                f"{item.get('category') or '门禁'}｜{item.get('title') or ''}："
                f"{item.get('detail') or item.get('missing') or ''}"
            )[:500],
        }
        for item in blocking
    ]
    passed = bool(check.get("passed")) and not blocking
    if not checks:
        checks.append({
            "id": "delivery_gate",
            "passed": passed,
            "detail": "交付门禁通过" if passed else "报告未达到交付门禁",
        })
    validation = {
        "status": "passed" if passed else "failed",
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "checks": checks,
    }
    state = context.load_state()
    state["validation"] = validation
    context.save_state(state)
    try:
        context.checkpoint("独立验收完成", validation)
    except Exception:  # noqa: BLE001 - checkpoint 失败不影响 validation 终态
        pass
    return validation


def mark_benchmark_delivery_incomplete(
    context: Any,
    *,
    stage: str,
    reason: str,
) -> dict[str, Any]:
    """交付阶段确认产物缺失时，把已回填的「阶段完成」降级。

    用于装配失败/报告未落盘的收口：completed_stages 去掉该阶段，
    对应计划任务从 completed 降为 failed（demote），与 final.blocked 同源。
    """

    state = context.load_state()
    completed = [str(item) for item in (state.get("completed_stages") or []) if str(item) != stage]
    state["completed_stages"] = [item for item in STAGES if item in completed]
    context.save_state(state)
    reconcile_benchmark_plan(
        context, stage=stage, status="failed", reason=reason, demote=True,
    )
    finalize_benchmark_plan(
        context, completed_stages=state["completed_stages"], failed_stage=stage, reason=reason,
    )
    context.checkpoint(
        f"交付不成立：{stage} 阶段产物缺失，撤回阶段完成标记。",
        {"stage": stage, "reason": reason, "completed_stages": state["completed_stages"]},
    )
    return context.load_state()


def mark_benchmark_stage_incomplete(
    context: Any,
    *,
    stage: str,
    reason: str,
    completed_stages: Iterable[str] | None = None,
) -> dict[str, Any]:
    """阶段跑完但产物不可用：不写 completed，改为 needs_repair + 计划任务 failed。

    与超时分支同一口径：run-state 的 completed_stages、计划任务状态与
    最终 final.blocked 三处都不得把「文件存在」当成「阶段完成」。
    """

    state = context.load_state()
    completed = [str(item) for item in (completed_stages if completed_stages is not None
                                        else state.get("completed_stages") or [])]
    completed = [item for item in completed if item != stage]
    transition_state(
        state, "needs_repair", scope="run", who="mark_benchmark_stage_incomplete",
        why=reason, evidence=[{"stage": stage, "completed_stages": completed}],
        run_id=context.run_id,
    )
    state["run_id"] = context.run_id
    state["completed_stages"] = [item for item in STAGES if item in completed]
    resume = dict(state.get("resume") or {})
    resume.update({
        "run_id": context.run_id,
        "failed_stage": stage,
        "completed_stages": state["completed_stages"],
        "reason": reason,
        "attempts": int(resume.get("attempts") or 0) + 1,
        "aborted_at": datetime.now().isoformat(timespec="seconds"),
        "workspace": str(getattr(context, "root", "")),
        "artifacts": _stage_artifact_paths(context, stage),
    })
    state["resume"] = resume
    context.save_state(state)
    _sync_manifest(context, state)
    context.checkpoint(
        f"阶段未完成：{stage}；产物不存在或未通过校验；已完成阶段："
        f"{('、'.join(state['completed_stages']) if state['completed_stages'] else '无')}。",
        {"stage": stage, "reason": reason, "completed_stages": state["completed_stages"],
         "resume": resume},
    )
    reconcile_benchmark_plan(
        context, stage=stage, status="failed", reason=reason,
    )
    finalize_benchmark_plan(
        context, completed_stages=state["completed_stages"], failed_stage=stage, reason=reason,
    )
    return context.load_state()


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
    阶段产物不存在或矩阵不可解析时，不写 completed，改走未完成分支。
    """

    state = context.load_state()
    if status == "completed" and not _completed_allowed(state, final_blocked):
        _reject_completed(state, final_blocked, "mark_benchmark_stage_completed")
    if stage in _STAGE_ARTIFACTS and _stage_artifacts_ready(context, stage) is False:
        return mark_benchmark_stage_incomplete(
            context, stage=stage,
            reason=(
                f"{stage} 阶段结束但产物不可用："
                f"{_STAGE_ARTIFACTS[stage]} 不存在／无法解析，"
                + ("或缺少 working/report-parts 分章稿" if stage == "report" else "")
            ).strip("；"),
            completed_stages=state.get("completed_stages") or [],
        )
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
        reconciled = reconcile_benchmark_plan(
            context, stage=stage, status="completed",
            summary=f"调度器收口：{stage} 阶段已完成，产物已存在且可解析",
            evidence=[_STAGE_ARTIFACTS[stage]],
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
