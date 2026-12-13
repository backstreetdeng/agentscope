"""局部重跑与定向补证（Harness P1-T3）：repair 计划、子运行与两道护栏。

护栏：
1. 子运行（``relation=repair``）不得再派生孙子运行：再次 resume 时直接判 ``blocked``
   并写人工介入记录，随后抛 ``RepairDepthExceeded``，不静默继续；
2. 子运行只做内部追溯：计划里 ``frontend_run_id`` 始终等于父 run，前端历史/jobs
   的 run_id 不变；子 run 目录名以父 run 开头，便于反查。

全程离线：只读/写 run 目录，不调用模型、不联网。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from skill_runtime.core import SkillRunContext

MAX_REPAIR_DEPTH = 1
REPAIR_PLAN_FILENAME = "repair-plan.json"
REPAIR_RELATION = "repair"


class RepairDepthExceeded(RuntimeError):
    """子运行不允许再派生修复运行。"""


def _now_stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    items: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict):
            items.append(data)
    return items


def load_recovery_excerpt(run_dir: Path | str) -> list[dict[str, Any]]:
    """取仍未被 abort 收口的恢复记录，作为补证依据。"""
    records = _read_jsonl(Path(run_dir) / "recovery.jsonl")
    return [item for item in records if str(item.get("action") or "") != "abort"]


def failed_stages(run_dir: Path | str) -> list[dict[str, Any]]:
    """从 ``stage-state.json`` 取失败阶段及其失败分类。"""
    state = _read_json(Path(run_dir) / "stage-state.json")
    stages = state.get("stages") if isinstance(state.get("stages"), dict) else {}
    failed: list[dict[str, Any]] = []
    for stage, entry in stages.items():
        if not isinstance(entry, dict) or str(entry.get("status") or "") != "failed":
            continue
        failed.append({
            "stage": stage,
            "failure_class": str(entry.get("failure_class") or ""),
            "recovery_action": str(entry.get("recovery_action") or ""),
        })
    return failed


def build_repair_plan(
    run_dir: Path | str,
    *,
    stage: str = "",
    reason: str = "",
) -> dict[str, Any]:
    """生成修复计划：失败阶段、范围、父 run 与前端可见 run。"""
    run_dir = Path(run_dir)
    state = _read_json(run_dir / "run-state.json")
    parent_run_id = str(state.get("run_id") or run_dir.name)
    failures = failed_stages(run_dir)
    requested = str(stage or "").strip()
    scope = [requested] if requested else [item["stage"] for item in failures]
    failed_stage = requested or (failures[0]["stage"] if failures else "")
    return {
        "schema_version": "repair-plan@1",
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "parent_run_id": parent_run_id,
        "frontend_run_id": parent_run_id,
        "relation": REPAIR_RELATION,
        "failed_stage": failed_stage,
        "scope": scope,
        "reason": str(reason or ""),
        "failed_stages": failures,
        "recovery_excerpt": load_recovery_excerpt(run_dir)[:10],
    }


def _stub_package(state: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(
        skill_id=str(state.get("skill_id") or ""),
        name=str(state.get("skill_name") or ""),
        package_hash=str(state.get("package_hash") or ""),
        policy={},
    )


def _block_repair_resume(run_dir: Path, state: dict[str, Any], failed_stage: str) -> None:
    run_id = str(state.get("run_id") or run_dir.name)
    parent_run_id = str(state.get("parent_run_id") or "")
    note = (
        f"子运行不允许再派生：run={run_id}，父 run={parent_run_id or '未记录'}，"
        f"失败阶段={failed_stage or '未记录'}，被拦原因=repair 深度已达上限 {MAX_REPAIR_DEPTH}"
    )
    context = SkillRunContext(_stub_package(state), run_dir.parent, run_id=run_id)
    try:
        context.transition(
            "blocked",
            who="resolve_resume",
            why=note,
            evidence=[{"parent_run_id": parent_run_id, "failed_stage": failed_stage}],
        )
    except Exception:  # noqa: BLE001 - 已终态无法转移时仍要拦截并留下介入记录
        pass
    from utils.benchmark_budget import record_intervention

    record_intervention(
        run_dir / "intervention.jsonl", run_id=run_id, stage=failed_stage,
        kind="abort", actor="system", note=note,
        before={"parent_run_id": parent_run_id, "relation": str(state.get("relation") or "")},
        after={"status": "blocked", "blocked_by": "repair_depth"},
    )


def create_repair_run(
    parent_run_dir: Path | str,
    *,
    stage: str = "",
    reason: str = "",
) -> tuple[Path, dict[str, Any]]:
    """在父 run 之下创建 repair 子运行，写 repair-plan.json；子运行不可再派生。"""
    parent_dir = Path(parent_run_dir).resolve()
    state = _read_json(parent_dir / "run-state.json")
    if not state:
        raise FileNotFoundError(f"父 run 不存在 run-state.json：{parent_dir}")
    if str(state.get("relation") or "") == REPAIR_RELATION:
        plan = build_repair_plan(parent_dir, stage=stage, reason=reason)
        _block_repair_resume(parent_dir, state, plan["failed_stage"])
        raise RepairDepthExceeded(
            f"子运行 {state.get('run_id')} 已达 repair 深度上限，禁止再派生；"
            f"父 run={state.get('parent_run_id') or '未记录'}，失败阶段={plan['failed_stage'] or '未记录'}"
        )

    plan = build_repair_plan(parent_dir, stage=stage, reason=reason)
    child_run_id = f"{plan['parent_run_id']}-repair-{_now_stamp()}"
    parent_context = SkillRunContext(
        _stub_package(state), parent_dir.parent, run_id=plan["parent_run_id"])
    child = SkillRunContext.create_child_run(
        parent_context, relation=REPAIR_RELATION,
        reason=reason or f"局部重跑 {plan['failed_stage'] or '未指定阶段'}",
        run_id=child_run_id,
    )
    child_dir = Path(child.root)
    (child_dir / REPAIR_PLAN_FILENAME).write_text(
        json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    return child_dir, plan


def resolve_resume(
    parent_context: SkillRunContext,
    *,
    stage: str = "",
    reason: str = "",
) -> tuple[SkillRunContext, dict[str, Any]]:
    """生产 resume 入口：把“复用同一 run”改为“新建 repair 子运行”。"""
    child_dir, plan = create_repair_run(parent_context.root, stage=stage, reason=reason)
    child_state = _read_json(child_dir / "run-state.json")
    child = SkillRunContext(_stub_package(child_state), child_dir.parent, run_id=child_dir.name)
    return child, plan
