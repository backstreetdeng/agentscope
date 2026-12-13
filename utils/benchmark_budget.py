"""预算/超时/重试/人工介入记录（Harness P1-T4）。

输入是阶段记录（``stage-state.json`` 的 ``stages``），输出是单 run 级
``run-budget.json`` 与可追加的 ``intervention.jsonl``。

约束：
- 只读阶段记录、只写 run 目录内的聚合产物，不调模型、不联网；
- 预算以阶段契约的 ``token_budget`` 为准，``0`` 表示无独立硬预算，不判超支；
- 人工介入必须写明 kind/actor，未知 kind 直接报错，避免记录变成自由文本。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from utils.benchmark_stage_contract import StageContract, contract_for

BUDGET_SCHEMA_VERSION = "run-budget@1"
BUDGET_FILENAME = "run-budget.json"
INTERVENTION_FILENAME = "intervention.jsonl"
INTERVENTION_KINDS = ("approve_budget", "override_gate", "manual_fix", "abort", "resume")


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _contract(stage: str) -> StageContract | None:
    try:
        return contract_for(stage)
    except (ValueError, TypeError):
        return None


def _tokens(entry: dict[str, Any]) -> int:
    if entry.get("actual_tokens"):
        return int(entry.get("actual_tokens") or 0)
    return int(entry.get("tokens_in") or 0) + int(entry.get("tokens_out") or 0)


def aggregate_budget(state: dict[str, Any], *, run_id: str = "") -> dict[str, Any]:
    """把阶段记录聚合成单 run 预算视图（不写盘）。"""
    stages = state.get("stages") if isinstance(state.get("stages"), dict) else {}
    items: list[dict[str, Any]] = []
    total_tokens = 0
    for stage, entry in stages.items():
        if not isinstance(entry, dict):
            continue
        contract = _contract(stage)
        token_budget = contract.token_budget if contract else 0
        used = _tokens(entry)
        total_tokens += used
        items.append({
            "stage": stage,
            "stage_id": contract.stage_id if contract else "",
            "status": str(entry.get("status") or ""),
            "token_budget": token_budget,
            "tokens": used,
            "over_budget": bool(token_budget and used > token_budget),
            "minutes_budget": round((contract.timeout_seconds if contract else 0) / 60, 2),
            "failure_class": str(entry.get("failure_class") or ""),
            "recovery_action": str(entry.get("recovery_action") or ""),
            "retried": str(entry.get("recovery_action") or "") == "retry",
        })
    return {
        "schema_version": BUDGET_SCHEMA_VERSION,
        "run_id": str(run_id or ""),
        "generated_at": _now(),
        "total_tokens": total_tokens,
        "stages": items,
    }


def summarize_budget(budget: dict[str, Any]) -> dict[str, Any]:
    """统计超支阶段、超时、重试与预算类失败。"""
    stages = budget.get("stages") or []
    return {
        "total_tokens": int(budget.get("total_tokens") or 0),
        "over_budget_stages": [item["stage"] for item in stages if item.get("over_budget")],
        "timeouts": sum(1 for item in stages if item.get("failure_class") == "timeout"),
        "retries": sum(1 for item in stages if item.get("retried")),
        "budget_failures": sum(
            1 for item in stages if item.get("failure_class") == "budget_exceeded"),
    }


def write_budget(run_dir: Path, budget: dict[str, Any]) -> Path:
    path = Path(run_dir) / BUDGET_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(budget, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)
    return path


def record_intervention(
    path: Path | str,
    *,
    run_id: str = "",
    stage: str = "",
    kind: str = "",
    actor: str = "",
    note: str = "",
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """追加一条人工介入记录；kind 必须在白名单内。"""
    if kind not in INTERVENTION_KINDS:
        raise ValueError(f"未知人工介入类型：{kind}")
    record = {
        "schema_version": BUDGET_SCHEMA_VERSION,
        "recorded_at": _now(),
        "run_id": str(run_id or ""),
        "stage": str(stage or ""),
        "kind": kind,
        "actor": str(actor or ""),
        "note": str(note or ""),
        "before": dict(before or {}),
        "after": dict(after or {}),
    }
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def load_interventions(path: Path | str) -> list[dict[str, Any]]:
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


def build_run_budget(run_dir: Path | str, *, run_id: str = "") -> dict[str, Any]:
    """读取 ``stage-state.json`` 并组装 + 落盘 run 级预算。"""
    run_dir = Path(run_dir)
    state = _read_json(run_dir / "stage-state.json")
    budget = aggregate_budget(state, run_id=run_id or run_dir.name)
    write_budget(run_dir, budget)
    return budget
