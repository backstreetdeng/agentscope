"""异常分类与恢复记录（Harness P1-T2）。

定位：把分散在回执/日志里的失败收敛成统一 ``failure_class``，并按阶段契约
（``utils/benchmark_stage_contract``）给出恢复动作，逐条追加到 ``recovery.jsonl``。

约束：
- 纯规则、纯离线，不调用模型、不联网；
- 只做分类与记录，不代替调用方执行重试（重跑仍由阶段入口/上层决定）；
- 分类拿不准时落 ``unknown``，不猜；
- 预算类失败一律不自动重试（避免一次命令烧掉整轮预算）。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from utils.benchmark_stage_contract import CONTRACT_VERSION, StageContract, contract_for

RECOVERY_SCHEMA_VERSION = "recovery-v1"
RECOVERY_FILENAME = "recovery.jsonl"

FAILURE_CLASSES = (
    "timeout",
    "upstream_error",
    "invalid_input",
    "parse_error",
    "empty",
    "not_found",
    "permission_denied",
    "unsupported",
    "budget_exceeded",
    "retry_exhausted",
    "gate_blocked",
    "unknown",
)
RECOVERY_ACTIONS = (
    "retry",
    "fallback",
    "switch_source",
    "isolate",
    "degrade",
    "partial_deliver",
    "abort",
    "human_intervention",
)

_NO_RETRY_CLASSES = frozenset({"budget_exceeded", "permission_denied", "gate_blocked"})
_RETRYABLE_CLASSES = frozenset({"timeout", "upstream_error"})
_CLASS_ALIASES = {
    "budget": "budget_exceeded",
    "budget_step": "budget_exceeded",
    "budget_time": "budget_exceeded",
    "permission": "permission_denied",
    "upstream": "upstream_error",
    "parse": "parse_error",
    "not_found": "not_found",
    "retry_exhausted": "retry_exhausted",
}
_TEXT_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("token 上限", "token budget", "预算", "budget"), "budget_exceeded"),
    (("契约产物缺失", "验收未通过", "校验失败", "未通过审核", "gate"), "gate_blocked"),
    (("缺上游", "缺题面", "不存在", "missing"), "not_found"),
    (("权限", "permission", "unauthorized", "forbidden", "403"), "permission_denied"),
    (("超时", "timed out", "timeout"), "timeout"),
    (("json", "parse", "解析"), "parse_error"),
    (("empty", "空结果", "无结果"), "empty"),
    (("unsupported", "不支持"), "unsupported"),
)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def classify_failure(
    *,
    error: Any = "",
    stopped_reason: Any = "",
    classification: Any = "",
    status: Any = "",
) -> str:
    """把一次失败归到 ``FAILURE_CLASSES`` 之一；无法判断返回 ``unknown``。"""
    explicit = str(classification or "").strip().lower().replace(" ", "_")
    if explicit:
        explicit = _CLASS_ALIASES.get(explicit, explicit)
        if explicit in FAILURE_CLASSES:
            return explicit
        # harness_runtime 的 ok 不算失败；其余非枚举值继续走文本规则。
        if explicit == "ok":
            return "unknown"

    reason = str(stopped_reason or "").strip().upper()
    if "BUDGET" in reason:
        return "budget_exceeded"
    if "RETRY" in reason:
        return "retry_exhausted"
    if "TIMEOUT" in reason:
        return "timeout"

    text = f"{error or ''} {status or ''}".strip().lower()
    for needles, failure_class in _TEXT_RULES:
        if any(needle in text for needle in needles):
            return failure_class
    return "unknown"


def _resolve_contract(contract: StageContract | str | None) -> StageContract | None:
    if isinstance(contract, StageContract):
        return contract
    if isinstance(contract, str) and contract:
        try:
            return contract_for(contract)
        except ValueError:
            return None
    return None


def plan_recovery(
    failure_class: str,
    *,
    contract: StageContract | str | None = None,
    attempt: int = 0,
) -> dict[str, Any]:
    """按失败类型与阶段契约给出恢复动作；不执行动作。"""
    failure_class = _CLASS_ALIASES.get(str(failure_class or ""), str(failure_class or ""))
    if failure_class not in FAILURE_CLASSES:
        failure_class = "unknown"
    resolved = _resolve_contract(contract)
    retry_limit = resolved.retry_limit if resolved else 0
    policy = resolved.failure_policy if resolved else "abort"
    attempt = max(0, int(attempt or 0))
    remaining = max(0, retry_limit - attempt)

    policy_action = {
        "fallback": "fallback",
        "retry": "retry",
        "isolate": "isolate",
        "degrade": "degrade",
        "abort": "abort",
    }.get(policy, "abort")

    if failure_class == "budget_exceeded":
        action, remaining, why = "abort", 0, "预算类失败不自动重试"
    elif failure_class == "permission_denied":
        action, remaining, why = "human_intervention", 0, "权限问题需人工处理"
    elif failure_class in _RETRYABLE_CLASSES and remaining > 0:
        action, why = "retry", f"可重试失败，剩余 {remaining} 次"
    elif failure_class == "gate_blocked":
        action, why = policy_action, f"门禁未通过，按契约策略={policy}"
    else:
        action, why = policy_action, f"按契约策略={policy}"

    if action == "retry" and remaining <= 0:
        action, why = "abort", "重试次数已用尽"

    return {
        "failure_class": failure_class,
        "action": action,
        "will_retry": action == "retry",
        "remaining_retries": remaining,
        "reason": why,
        "stage_id": resolved.stage_id if resolved else "",
        "contract_version": CONTRACT_VERSION if resolved else "",
    }


def record_recovery(
    path: Path | str,
    *,
    run_id: str = "",
    stage: str = "",
    failure_class: str = "",
    reason: str = "",
    contract: StageContract | str | None = None,
    attempt: int = 0,
    outcome: str = "",
    checks: list[str] | None = None,
) -> dict[str, Any]:
    """追加一条恢复记录到 jsonl，并返回落盘内容。"""
    plan = plan_recovery(failure_class, contract=contract, attempt=attempt)
    record = {
        "schema_version": RECOVERY_SCHEMA_VERSION,
        "recorded_at": _now(),
        "run_id": str(run_id or ""),
        "stage": str(stage or ""),
        "stage_id": plan["stage_id"],
        "contract_version": plan["contract_version"],
        "failure_class": plan["failure_class"],
        "attempt": max(0, int(attempt or 0)),
        "action": plan["action"],
        "will_retry": plan["will_retry"],
        "remaining_retries": plan["remaining_retries"],
        "reason": str(reason or plan["reason"]),
        "outcome": str(outcome or ""),
        "checks": list(checks or []),
    }
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def load_recovery(path: Path | str) -> list[dict[str, Any]]:
    """读取恢复记录；坏行跳过，不抛异常。"""
    target = Path(path)
    if not target.is_file():
        return []
    records: list[dict[str, Any]] = []
    for line in target.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict):
            records.append(data)
    return records


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    """按失败类型聚合；``unresolved`` = 动作不是 abort/none 的记录数。"""
    by_class: dict[str, int] = {}
    for item in records:
        key = str(item.get("failure_class") or "unknown")
        by_class[key] = by_class.get(key, 0) + 1
    unresolved = sum(
        1 for item in records if str(item.get("action") or "") not in {"abort", "none", ""}
    )
    return {
        "total": len(records),
        "by_class": dict(sorted(by_class.items())),
        "unresolved": unresolved,
    }
