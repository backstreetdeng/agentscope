"""计划审核与冻结：在板块计划生成后、建 DAG 前做确定性检查。

约束（P0-3）：
- 只做规则检查，不调用模型；结果沿用 P0-1 门禁口径
  （blocked/gate_passed/can_continue/severity/required_actions）；
- 审核不通过不出图、不进入执行，返回可定位到板块/问题的失败项与修订建议；
- 计划状态只能经 planned -> plan_validated -> frozen 转移，冻结落 plan 哈希；
- 下游建图前用 ``verify_frozen_plan`` 校验哈希，冻结后改计划必须走
  ``revise_plan`` 带原因重审。
"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any

PLAN_SCHEMA_VERSION = 1
PLAN_FILENAME = "benchmark-plan-frozen.json"
PLAN_GATE_NAME = "benchmark-plan-gate@1"

PLAN_STATES = ("planned", "plan_validated", "frozen")
PLAN_TRANSITIONS: dict[str, set[str]] = {
    "planned": {"plan_validated"},
    "plan_validated": {"frozen", "planned"},
    "frozen": {"planned"},  # 仅 revise_plan 带原因时允许
}

BOARD_KEYS = ("price", "size", "powertrain", "adas", "chassis", "cockpit")
# 五类硬板块：板块类检查适用性，维度类检查计划问题是否显式覆盖或声明不适用。
HARD_CATEGORIES: dict[str, dict[str, tuple[str, ...]]] = {
    "价格与权益": {"boards": ("price",), "dimensions": ("价格与权益",)},
    "动力与续航": {"boards": ("powertrain",), "dimensions": ("动力与续航",)},
    "配置差异": {"boards": ("adas", "cockpit"), "dimensions": ("配置差异",)},
    "销量": {"boards": (), "dimensions": ("月销量", "销量")},
    "口碑": {"boards": (), "dimensions": ("口碑",)},
}


class PlanGateError(RuntimeError):
    """计划审核或冻结失败；``result`` 携带门禁结果供调用方返回失败项。"""

    def __init__(self, message: str, result: dict[str, Any] | None = None) -> None:
        self.result = result
        super().__init__(message)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def _failure(code: str, message: str, *, board: str = "", question: str = "",
             suggestion: str = "") -> dict[str, Any]:
    return {
        "code": code,
        "board": board,
        "question": question,
        "message": message,
        "suggestion": suggestion,
    }


def _transition(plan: dict[str, Any], to_state: str, *, who: str, why: str,
                evidence: Any = None) -> dict[str, Any]:
    current = str(plan.get("status") or "planned")
    if to_state not in PLAN_TRANSITIONS.get(current, set()):
        raise PlanGateError(f"非法计划状态转移 {current} -> {to_state}")
    plan.setdefault("history", []).append({
        "at": _now(),
        "from": current,
        "to": to_state,
        "who": str(who or ""),
        "why": str(why or ""),
        "evidence": evidence if evidence is not None else [],
    })
    plan["status"] = to_state
    return plan


def _target_document(pool_resolution: dict[str, Any] | None, plan_target: str) -> dict[str, Any]:
    info = dict((pool_resolution or {}).get("target") or {})
    locked = bool(info.get("locked"))
    series = str(info.get("series") or "")
    return {
        "name": str(plan_target or info.get("input") or ""),
        "locked": locked,
        "series": series,
        "car_id": str(info.get("car_id") or ""),
        "unique": bool(locked and series),
        "reason": str(info.get("reason") or info.get("input") or ""),
    }


def build_plan_document(
    *,
    run_id: str,
    question: str,
    target: dict[str, Any],
    competitors: list[str],
    board_applicability: dict[str, Any],
    board_applicability_basis: dict[str, Any],
    boards: dict[str, Any],
    questions: list[dict[str, Any]],
    not_applicable_dimensions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """组装待审计划；状态固定从 planned 开始。"""
    return {
        "schema_version": PLAN_SCHEMA_VERSION,
        "run_id": str(run_id or ""),
        "question": str(question or ""),
        "target": dict(target or {}),
        "competitors": [str(item) for item in (competitors or [])],
        "board_applicability": dict(board_applicability or {}),
        "board_applicability_basis": dict(board_applicability_basis or {}),
        "boards": {str(key): dict(value) for key, value in (boards or {}).items()},
        "questions": [dict(item) for item in (questions or [])],
        "not_applicable_dimensions": dict(not_applicable_dimensions or {}),
        "status": "planned",
        "revision": 1,
        "history": [{
            "at": _now(), "from": "", "to": "planned",
            "who": "build_plan_document", "why": "计划生成", "evidence": [],
        }],
        "audit": {},
        "plan_hash": "",
        "frozen_at": "",
    }


def build_plan_document_from_dag(
    dag_state: dict[str, Any],
    *,
    run_id: str = "",
) -> dict[str, Any]:
    """回放旧运行：从 benchmark-dag.json 还原计划并进入 planned。"""
    pool = dict(dag_state.get("pool") or {})
    recommendation = dict(pool.get("recommendation") or {})
    target = dict(recommendation.get("target") or {})
    locked = bool(target.get("locked") or pool.get("locked"))
    series = str(target.get("series") or "")
    members = [dict(item) for item in (pool.get("members") or []) if isinstance(item, dict)]
    competitors = [
        str(item.get("name")) for item in members
        if item.get("name") and not item.get("is_target")
    ]
    return build_plan_document(
        run_id=run_id or str(dag_state.get("run_id") or ""),
        question=str((recommendation.get("question") or dag_state.get("question") or "")),
        target={
            "name": str(dag_state.get("target") or target.get("input") or ""),
            "locked": locked,
            "series": series,
            "car_id": str(target.get("car_id") or ""),
            "unique": bool(locked and series),
            "reason": str(target.get("reason") or pool.get("message") or ""),
        },
        competitors=competitors,
        board_applicability=dict(dag_state.get("board_applicability") or {}),
        board_applicability_basis=dict(dag_state.get("board_applicability_basis") or {}),
        boards=dict(dag_state.get("board_plans") or {}),
        questions=list(dag_state.get("questions") or []),
    )


def audit_plan(plan: dict[str, Any]) -> GateResult:
    """确定性审核：目标唯一、适配有理由、五类硬板块、问题挂证据槽。"""
    failures: list[dict[str, Any]] = []
    target = dict(plan.get("target") or {})
    if not (target.get("locked") and target.get("unique") and str(target.get("series") or "").strip()):
        failures.append(_failure(
            "target_unresolved",
            f"目标车型未在库中唯一解析：{target.get('reason') or target.get('name') or '缺失'}",
            suggestion="先在库内锁定唯一车系（locked=true 且 series 非空）后重新生成计划",
        ))

    applicability = dict(plan.get("board_applicability") or {})
    basis = dict(plan.get("board_applicability_basis") or {})
    for key in BOARD_KEYS:
        status = applicability.get(key)
        if status not in ("required", "optional", "not_applicable"):
            failures.append(_failure(
                "board_status_invalid",
                f"板块 {key} 适配状态缺失或非法：{status!r}",
                board=key,
                suggestion="为每个板块给出 required/optional/not_applicable",
            ))
            continue
        if status == "not_applicable":
            reason = str((basis.get(key) or {}).get("reason") or "").strip()
            if not reason:
                failures.append(_failure(
                    "not_applicable_without_reason",
                    f"板块 {key} 声明 not_applicable 但未写理由",
                    board=key,
                    suggestion="补充不适用理由，或改为 required/optional",
                ))

    questions = [dict(item) for item in (plan.get("questions") or []) if isinstance(item, dict)]
    dimensions = {str(item.get("dimension") or "") for item in questions}
    not_applicable_dimensions = dict(plan.get("not_applicable_dimensions") or {})
    for category, spec in HARD_CATEGORIES.items():
        board_keys = spec["boards"]
        if board_keys:
            present = [
                key for key in board_keys
                if applicability.get(key) in ("required", "optional")
            ]
            declared = [
                key for key in board_keys
                if applicability.get(key) == "not_applicable"
                and str((basis.get(key) or {}).get("reason") or "").strip()
            ]
            if present or declared:
                continue
        elif any(name in dimensions for name in spec["dimensions"]):
            continue
        elif str(not_applicable_dimensions.get(category) or "").strip():
            continue
        failures.append(_failure(
            "hard_category_missing",
            f"硬板块「{category}」缺失且未声明 not_applicable",
            board=board_keys[0] if board_keys else "",
            suggestion=f"补齐「{category}」板块，或显式声明 not_applicable 并写理由",
        ))

    boards = dict(plan.get("boards") or {})
    for key in BOARD_KEYS:
        if applicability.get(key) not in ("required", "optional"):
            continue
        board_plan = boards.get(key)
        if not isinstance(board_plan, dict):
            failures.append(_failure(
                "board_plan_missing",
                f"板块 {key} 适用但没有研究计划",
                board=key,
                suggestion="为该板块生成至少一条业务问题",
            ))
            continue
        rows = [dict(item) for item in (board_plan.get("research_questions") or [])
                if isinstance(item, dict)]
        if not rows:
            failures.append(_failure(
                "board_without_questions",
                f"板块 {key} 没有任何业务问题",
                board=key,
                suggestion="为板块补至少一条业务问题并挂到证据槽",
            ))
            continue
        for row in rows:
            question_id = str(row.get("id") or "")
            if not str(row.get("question") or "").strip():
                failures.append(_failure(
                    "question_without_text",
                    f"板块 {key} 的问题 {question_id or '(未命名)'} 缺少业务问句",
                    board=key, question=question_id,
                    suggestion="补全业务问句文本",
                ))
            metrics = [str(item) for item in (row.get("metrics") or []) if str(item).strip()]
            if not metrics:
                failures.append(_failure(
                    "question_without_evidence_slot",
                    f"板块 {key} 的问题 {question_id or '(未命名)'} 未挂证据槽",
                    board=key, question=question_id,
                    suggestion="补充 metrics 证据槽（如续航/电池/指导价）",
                ))

    for row in questions:
        dimension = str(row.get("dimension") or "")
        if not dimension or not str(row.get("topic") or row.get("question") or "").strip():
            failures.append(_failure(
                "question_without_evidence_slot",
                f"维度问题 {dimension or '(未命名)'} 缺少维度或业务问句",
                question=dimension,
                suggestion="为每个维度问题补 dimension 与 topic",
            ))

    passed = not failures
    suggestions = list(dict.fromkeys(
        item["suggestion"] for item in failures if item.get("suggestion")
    ))
    return {
        "blocked": not passed,
        "passed": passed,
        "gate_passed": passed,
        "can_continue": passed,
        "severity": "ok" if passed else "blocking",
        "name": PLAN_GATE_NAME,
        "reason": "计划审核通过" if passed else f"计划审核未通过：{len(failures)} 项",
        "required_actions": suggestions[:40],
        "failures": failures,
        "metrics": {
            "checks": {
                "target_unique": not any(item["code"] == "target_unresolved" for item in failures),
                "board_statuses": sum(
                    1 for item in failures
                    if item["code"] in ("board_status_invalid", "not_applicable_without_reason")
                ) == 0,
                "hard_categories": not any(
                    item["code"] == "hard_category_missing" for item in failures
                ),
                "board_questions": not any(
                    item["code"] in ("board_plan_missing", "board_without_questions",
                                     "question_without_text", "question_without_evidence_slot")
                    for item in failures
                ),
            },
            "board_count": len(boards),
            "question_count": sum(
                len((item or {}).get("research_questions") or [])
                for item in boards.values() if isinstance(item, dict)
            ),
        },
    }


def plan_fingerprint(
    *,
    target: str,
    boards: dict[str, Any],
    applicability: dict[str, Any],
    questions: list[dict[str, Any]],
) -> str:
    """计划指纹：下游用同一输入重算，哈希不一致即视为冻结后改动。"""
    core = {
        "target": str(target or ""),
        "boards": boards or {},
        "board_applicability": applicability or {},
        "dimensions": [
            str((item or {}).get("dimension") or "")
            for item in (questions or []) if isinstance(item, dict)
        ],
    }
    raw = json.dumps(core, ensure_ascii=False, sort_keys=True, default=str)
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def freeze_plan(
    plan: dict[str, Any],
    path: Path | str,
    *,
    who: str = "plan_gate",
    audit: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """审核通过后冻结并落盘；审核不通过抛 PlanGateError（带失败项）。"""
    path = Path(path)
    current = str(plan.get("status") or "planned")
    if current == "frozen":
        raise PlanGateError("计划已冻结；修改必须走 revise_plan 并重新审核")
    if current not in PLAN_TRANSITIONS:
        raise PlanGateError(f"未知计划状态：{current}")
    if current == "planned":
        result = audit or audit_plan(plan)
        plan["audit"] = result
        if not result.get("passed"):
            _write(path, plan)
            raise PlanGateError(str(result.get("reason") or "计划审核未通过"), result)
        _transition(plan, "plan_validated", who=who, why="计划审核通过",
                    evidence={"plan_hash": "pending", "failures": []})
    if str(plan.get("status")) != "plan_validated":
        raise PlanGateError("必须通过计划审核后才能冻结")
    if not (plan.get("audit") or {}).get("passed"):
        raise PlanGateError("计划未经审核通过，不能冻结")

    plan_hash = plan_fingerprint(
        target=str((plan.get("target") or {}).get("name")
                   or (plan.get("target") or {}).get("series") or ""),
        boards=dict(plan.get("boards") or {}),
        applicability=dict(plan.get("board_applicability") or {}),
        questions=list(plan.get("questions") or []),
    )
    _transition(plan, "frozen", who=who, why="审核通过后冻结计划",
                evidence={"plan_hash": plan_hash})
    plan["plan_hash"] = plan_hash
    plan["frozen_at"] = _now()
    _write(path, plan)
    return plan


def load_plan(path: Path | str) -> dict[str, Any]:
    path = Path(path)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def verify_frozen_plan(
    frozen: dict[str, Any] | Path | str,
    *,
    target: str,
    boards: dict[str, Any],
    applicability: dict[str, Any],
    questions: list[dict[str, Any]],
) -> str:
    """下游建图前校验：必须已冻结、审核通过、哈希与当前计划一致。"""
    if isinstance(frozen, (str, Path)):
        frozen = load_plan(frozen)
    if not isinstance(frozen, dict) or frozen.get("status") != "frozen":
        raise PlanGateError("计划未冻结，下游拒绝建图")
    audit = frozen.get("audit") if isinstance(frozen.get("audit"), dict) else {}
    if not audit.get("passed"):
        raise PlanGateError("计划未经审核通过，下游拒绝建图")
    expected = str(frozen.get("plan_hash") or "")
    actual = plan_fingerprint(
        target=target, boards=boards, applicability=applicability, questions=questions,
    )
    if not expected or expected != actual:
        raise PlanGateError("计划哈希不一致：冻结后计划被改动，必须走修订重审")
    return expected


def revise_plan(
    frozen: dict[str, Any],
    path: Path | str,
    *,
    reason: str,
    updates: dict[str, Any] | None = None,
    who: str = "plan_gate",
) -> dict[str, Any]:
    """冻结后修订：必须带原因，回到 planned 后重新审核与冻结。"""
    if str(frozen.get("status") or "") != "frozen":
        raise PlanGateError("只有已冻结计划可以走修订流程")
    if not str(reason or "").strip():
        raise PlanGateError("修订计划必须写明原因")
    revised = deepcopy(frozen)
    _transition(revised, "planned", who=who, why=f"修订重审：{reason}",
                evidence={"reason": reason, "previous_hash": frozen.get("plan_hash")})
    revised["revision"] = int(frozen.get("revision") or 1) + 1
    revised["plan_hash"] = ""
    revised["frozen_at"] = ""
    revised["audit"] = {}
    for key, value in (updates or {}).items():
        revised[key] = value
    return freeze_plan(revised, path, who=who)
