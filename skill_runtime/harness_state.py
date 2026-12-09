"""Harness 运行状态机：统一转移表与唯一写入入口。

约束：
- completed / delivered / partial / blocked 只能通过 transition_state 写入；
- delivered 目标额外要求 can_deliver=true（依赖 P0-1 的交付判定）；
- 每次接受或拒绝的转移都记录 who / why / evidence / at。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

STATE_MACHINE_VERSION = "harness-state-v1"

# 旧值 -> 新值；只做读取兼容，不改写历史记录。
STATE_ALIASES = {
    "executing": "running",
    "repair_required": "needs_repair",
    "delivery_validated": "completed",
}

# 旧 status 字段是兼容投影；delivered 仍投影为 completed，避免旧读者误判。
LEGACY_STATUS_PROJECTION = {
    "delivered": "completed",
}

TERMINAL_RUN_STATES = {
    "completed", "delivered", "partial", "blocked", "failed", "cancelled",
}
TERMINAL_JOB_STATES = {"completed", "blocked", "failed", "cancelled"}

# from -> 允许的 to。running/executing -> delivered 故意不开放。
RUN_TRANSITIONS: dict[str, set[str]] = {
    "created": {"running", "needs_repair", "failed", "cancelled"},
    "running": {"completed", "partial", "blocked", "needs_repair", "failed", "cancelled"},
    "needs_repair": {"running", "completed", "partial", "blocked", "failed", "cancelled"},
    "completed": {"delivered", "partial", "needs_repair"},
    "partial": {"running", "needs_repair", "delivered", "failed", "cancelled"},
    "blocked": {"running", "needs_repair", "failed", "cancelled"},
    "failed": {"running", "needs_repair", "cancelled"},
    "delivered": set(),
    "cancelled": set(),
}

JOB_TRANSITIONS: dict[str, set[str]] = {
    "queued": {"running", "blocked", "failed", "cancelled", "needs_repair"},
    "running": {"completed", "blocked", "failed", "cancelled", "needs_repair", "queued"},
    "needs_repair": {"queued", "running", "blocked", "failed", "cancelled"},
    "blocked": {"queued", "running", "failed", "cancelled"},
    "failed": {"queued", "running", "cancelled"},
    "cancelled": {"queued"},
    "completed": set(),
}


class IllegalStateTransition(RuntimeError):
    """非法状态转移；调用方应先持久化 state 中的 rejected 痕迹再向上抛。"""

    def __init__(self, from_state: str, to_state: str, reason: str = "") -> None:
        self.from_state = from_state
        self.to_state = to_state
        self.reason = reason
        super().__init__(
            f"非法状态转移 {from_state or '(empty)'} -> {to_state}"
            + (f"：{reason}" if reason else "")
        )


def canonical_state(value: Any) -> str:
    text = str(value or "").strip().lower()
    return STATE_ALIASES.get(text, text)


def legacy_status(state_value: str) -> str:
    canonical = canonical_state(state_value)
    return LEGACY_STATUS_PROJECTION.get(canonical, canonical)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _machine(state: dict[str, Any]) -> dict[str, Any]:
    machine = state.get("state_machine")
    if not isinstance(machine, dict):
        machine = {}
        state["state_machine"] = machine
    machine["version"] = STATE_MACHINE_VERSION
    if not isinstance(machine.get("state"), str) or not machine.get("state"):
        machine["state"] = canonical_state(state.get("status")) or "created"
    if not isinstance(machine.get("history"), list):
        machine["history"] = []
    if not isinstance(machine.get("rejected"), list):
        machine["rejected"] = []
    return machine


def transition_state(
    state: dict[str, Any],
    to_state: str,
    *,
    scope: str = "run",
    who: str = "",
    why: str = "",
    evidence: list[Any] | None = None,
    can_deliver: bool | None = None,
    run_id: str = "",
    job_id: str = "",
) -> dict[str, Any]:
    """在 state 上执行一次状态转移；成功返回 state，失败抛 IllegalStateTransition。

    纯内存操作，不负责落盘。被拒绝的尝试会写入 state_machine.rejected，
    调用方持久化 state 后即可留痕。
    """
    machine = _machine(state)
    from_raw = str(state.get("status") or "")
    from_state = canonical_state(machine.get("state") or from_raw)
    target = canonical_state(to_state)
    table = JOB_TRANSITIONS if str(scope) == "job" else RUN_TRANSITIONS
    evidence_list = list(evidence or [])
    record: dict[str, Any] = {
        "at": _now(),
        "run_id": str(run_id or state.get("run_id") or ""),
        "job_id": str(job_id or state.get("job_id") or ""),
        "scope": str(scope),
        "from": from_raw,
        "from_state": from_state,
        "to": target,
        "who": str(who or ""),
        "why": str(why or ""),
        "evidence": evidence_list,
    }

    if target == "delivered" and str(scope) == "run":
        allowed = (
            bool(can_deliver)
            if can_deliver is not None
            else bool((state.get("final") or {}).get("can_deliver"))
        )
        if not allowed:
            record["result"] = "rejected"
            record["reason"] = "delivered 只允许 can_deliver=true"
            machine["rejected"].append(record)
            raise IllegalStateTransition(from_state, target, record["reason"])

    if from_state == target:
        return state

    if target not in table.get(from_state, set()):
        record["result"] = "rejected"
        record["reason"] = f"{from_state} 不允许转移到 {target}"
        machine["rejected"].append(record)
        raise IllegalStateTransition(from_state, target, record["reason"])

    record["result"] = "accepted"
    machine["history"].append(record)
    if len(machine["history"]) > 500:
        del machine["history"][:-500]
    machine["state"] = target
    state["status"] = legacy_status(target)
    if target == "delivered":
        state["delivery"] = "delivered"
    elif target == "partial":
        state["delivery"] = "partial"
    elif target == "blocked":
        # 阻断也可能带部分交付（诊断报告），保留调用方已声明的 delivery。
        state["delivery"] = str(state.get("delivery") or "blocked")
    elif target in {"completed", "failed", "cancelled"}:
        state["delivery"] = str(state.get("delivery") or "")
    state["updated_at"] = record["at"]
    if target in TERMINAL_RUN_STATES or target in TERMINAL_JOB_STATES:
        state.setdefault("finished_at", record["at"])
    return state


def ensure_machine(state: dict[str, Any]) -> dict[str, Any]:
    """为旧 run-state 补一个只读状态机视图；不落盘、不改写历史。"""
    return _machine(state)
