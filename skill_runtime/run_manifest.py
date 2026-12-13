"""Run manifest：每条运行的输入快照、版本标识与生命周期时间。

兼容策略：新运行启动即落 manifest.json；旧运行不改写 run-state，
由 backfill_from_artifacts 从 run-state / benchmark-dag / 历史 run.json 补齐。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from skill_runtime.harness_state import STATE_MACHINE_VERSION, canonical_state

MANIFEST_SCHEMA_VERSION = 1
MANIFEST_NAME = "manifest.json"
SECRET_HINTS = ("key", "token", "secret", "password", "authorization", "cookie")
MODEL_KEYS = ("model", "model_name", "base_url", "baseUrl", "api_base", "temperature", "max_tokens")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if hasattr(value, "to_dict"):
        try:
            data = value.to_dict()
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001
            return {}
    return {}


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def _merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


def _skill_version(context: Any) -> str:
    package = getattr(context, "package", None)
    root = Path(getattr(package, "root", "") or "")
    data = _read_json(root / "manifest.json") if str(root) else {}
    return str(data.get("version") or "")


def _dag_version() -> str:
    try:
        from utils.benchmark_research_dag import VERSION as dag_version

        return str(dag_version)
    except Exception:  # noqa: BLE001 - 版本标识缺失不应阻断运行
        return ""


def _prompt_version(instruction: str) -> str:
    if not instruction:
        return ""
    return "sha256:" + hashlib.sha256(instruction.encode("utf-8")).hexdigest()[:16]


def _safe_model(config: dict[str, Any] | None) -> dict[str, Any]:
    config = config if isinstance(config, dict) else {}
    provider_name = str(config.get("active_provider") or config.get("provider") or "")
    providers = config.get("providers") if isinstance(config.get("providers"), dict) else {}
    provider = providers.get(provider_name) if isinstance(providers.get(provider_name), dict) else {}
    gateway: dict[str, Any] = {}
    for key, value in provider.items():
        lower = str(key).lower()
        if any(hint in lower for hint in SECRET_HINTS):
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            gateway[str(key)] = value
    model_name = str(
        provider.get("model") or provider.get("model_name")
        or config.get("model") or config.get("model_name") or ""
    )
    return {
        "provider": provider_name,
        "model": model_name,
        "base_url": str(provider.get("base_url") or provider.get("baseUrl") or ""),
        "gateway": gateway,
        "source": "runtime_config" if provider else "unavailable",
    }


def _input_payload(
    *,
    question: str = "",
    sources: Any = None,
    trigger: str = "",
    params: dict[str, Any] | None = None,
    dag_result: Any = None,
    board_applicability: Any = None,
) -> dict[str, Any]:
    dag = _as_dict(dag_result)
    if isinstance(board_applicability, str):
        boards = [board_applicability]
    elif isinstance(board_applicability, (list, dict)):
        boards = board_applicability
    else:
        boards = dag.get("board_applicability") or dag.get("boards") or []
    return {
        "question": str(question or ""),
        "original_question": str(question or ""),
        "source": str(trigger or ""),
        "sources": list(sources or []) if isinstance(sources, (list, tuple)) else ([] if not sources else [str(sources)]),
        "target": str(dag.get("target") or dag.get("target_model") or ""),
        "competitors": list(dag.get("competitors") or dag.get("competitor_models") or []),
        "boards": boards,
        "key_params": dict(params or {}),
        "input_digest": str(dag.get("input_digest") or ""),
    }


def _minimal_manifest(context: Any, state: dict[str, Any]) -> dict[str, Any]:
    package = getattr(context, "package", None)
    now = _now()
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "run_id": str(getattr(context, "run_id", "") or state.get("run_id") or ""),
        "job_id": "",
        "parent_run_id": state.get("parent_run_id"),
        "relation": str(state.get("relation") or ""),
        "skill": {
            "id": str(getattr(package, "skill_id", "") or state.get("skill_id") or ""),
            "name": str(getattr(package, "name", "") or state.get("skill_name") or ""),
            "version": _skill_version(context),
            "package_hash": str(state.get("package_hash") or getattr(package, "package_hash", "") or ""),
        },
        "versions": {
            "package_hash": str(state.get("package_hash") or getattr(package, "package_hash", "") or ""),
            "skill_version": _skill_version(context),
            "dag_version": "",
            "prompt_version": "",
            "gate_version": "",
            "state_machine_version": STATE_MACHINE_VERSION,
        },
        "input": _input_payload(),
        "model": _safe_model(None),
        "tools": [],
        "timeouts": {},
        "status": str(state.get("status") or "created"),
        "delivery": str(state.get("delivery") or ""),
        "started_at": str(state.get("created_at") or now),
        "finished_at": state.get("finished_at"),
        "updated_at": now,
    }


def write_initial_manifest(context: Any) -> dict[str, Any]:
    """新运行启动即落 manifest；已有 manifest 不覆盖。"""
    path = Path(context.root) / MANIFEST_NAME
    if path.is_file():
        return _read_json(path)
    state = context.load_state()
    manifest = _minimal_manifest(context, state)
    _write_json(path, manifest)
    return manifest


def _baseline_versions(context: Any) -> dict[str, Any]:
    """运行基线字段（仓库提交、数据快照、规则版本）；失败时返回空 dict 不阻断落盘。"""
    try:
        from utils.benchmark_baseline import baseline_versions

        root = Path(context.root)
        project_root = root.parents[2] if len(root.parents) > 2 else root
        data = baseline_versions(project_root)
        data.pop("baseline_version", None)
        return data
    except (ImportError, OSError, ValueError, IndexError):
        return {}


def write_benchmark_manifest(
    context: Any,
    *,
    question: str,
    sources: Any = None,
    trigger: str = "",
    config: dict[str, Any] | None = None,
    timeouts: dict[str, Any] | None = None,
    instruction: str = "",
    tools: list[str] | None = None,
    job_id: str = "",
    params: dict[str, Any] | None = None,
    board_applicability: Any = None,
) -> dict[str, Any]:
    """在初始 manifest 上补齐 benchmark 任务输入、模型与版本标识。"""
    state = context.load_state()
    path = Path(context.root) / MANIFEST_NAME
    manifest = _read_json(path) or _minimal_manifest(context, state)
    manifest.setdefault("versions", {})
    manifest["versions"].update({
        "package_hash": str(state.get("package_hash") or ""),
        "skill_version": _skill_version(context),
        "dag_version": _dag_version(),
        "prompt_version": _prompt_version(instruction),
        "gate_version": "benchmark-report-gate@1",
        "state_machine_version": STATE_MACHINE_VERSION,
    })
    manifest["versions"].update(_baseline_versions(context))
    manifest["skill"] = {
        "id": str(state.get("skill_id") or ""),
        "name": str(state.get("skill_name") or ""),
        "version": _skill_version(context),
        "package_hash": str(state.get("package_hash") or ""),
    }
    manifest["job_id"] = str(job_id or manifest.get("job_id") or "")
    manifest["parent_run_id"] = state.get("parent_run_id", manifest.get("parent_run_id"))
    manifest["relation"] = str(state.get("relation") or manifest.get("relation") or "")
    manifest["input"] = _input_payload(
        question=question, sources=sources, trigger=trigger, params=params,
        board_applicability=board_applicability,
    )
    manifest["model"] = _safe_model(config)
    manifest["tools"] = list(tools or [])
    manifest["timeouts"] = dict(timeouts or {})
    manifest["status"] = str(state.get("status") or "created")
    manifest["delivery"] = str(state.get("delivery") or "")
    manifest["updated_at"] = _now()
    _write_json(path, manifest)
    _write_json(Path(context.inputs_dir) / "request.json", dict(manifest["input"]))
    return manifest


def update_benchmark_manifest_from_dag(
    context: Any,
    *,
    dag_result: Any,
    board_applicability: Any = None,
) -> dict[str, Any]:
    """DAG 完成后把目标车型/对标车型/板块/输入摘要补进 manifest 与 inputs。"""
    path = Path(context.root) / MANIFEST_NAME
    manifest = _read_json(path)
    if not manifest:
        manifest = write_initial_manifest(context)
    dag = _as_dict(dag_result)
    patch = _input_payload(
        question=str((manifest.get("input") or {}).get("question") or ""),
        sources=(manifest.get("input") or {}).get("sources") or [],
        trigger=str((manifest.get("input") or {}).get("source") or ""),
        params=(manifest.get("input") or {}).get("key_params") or {},
        dag_result=dag,
        board_applicability=board_applicability,
    )
    manifest["input"] = _merge(dict(manifest.get("input") or {}), patch)
    versions = manifest.setdefault("versions", {})
    if not versions.get("dag_version"):
        versions["dag_version"] = _dag_version()
    versions["dag_version"] = str(dag.get("version") or versions.get("dag_version") or _dag_version())
    manifest["updated_at"] = _now()
    _write_json(path, manifest)
    _write_json(Path(context.inputs_dir) / "request.json", dict(manifest["input"]))
    return manifest


def finalize_manifest(context: Any, state: dict[str, Any] | None = None) -> dict[str, Any]:
    """从 run-state 收口 status/delivery/finished_at；不改变已有输入快照。"""
    path = Path(context.root) / MANIFEST_NAME
    manifest = _read_json(path)
    if not manifest:
        manifest = write_initial_manifest(context)
    state = state if isinstance(state, dict) else context.load_state()
    manifest["status"] = str(state.get("status") or manifest.get("status") or "")
    manifest["delivery"] = str(state.get("delivery") or manifest.get("delivery") or "")
    if state.get("finished_at"):
        manifest["finished_at"] = state["finished_at"]
    elif canonical_state(manifest["status"]) in {
        "completed", "delivered", "partial", "blocked", "failed", "cancelled",
    }:
        manifest["finished_at"] = state.get("updated_at") or _now()
    manifest["updated_at"] = _now()
    _write_json(path, manifest)
    return manifest


def _history_for(project_root: Path, run_id: str) -> dict[str, Any]:
    return _read_json(project_root / "outputs" / "mkt001-benchmark" / run_id / "run.json")


def _legacy_skill_version(project_root: Path, skill_id: str) -> str:
    if not skill_id:
        return ""
    return str(_read_json(project_root / "skills" / skill_id / "manifest.json").get("version") or "")


def _legacy_prompt_version(project_root: Path, skill_id: str) -> str:
    path = project_root / "skills" / skill_id / "SKILL.md"
    if not skill_id or not path.is_file():
        return ""
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def _legacy_delivery(
    raw: Any,
    *,
    validated: bool,
    final: dict[str, Any],
) -> str:
    delivery = str(raw or "")
    if delivery == "delivered" and not validated and final.get("can_deliver") is not False:
        delivery = "partial"
    if delivery not in {"delivered", "partial", "blocked", "timeout_assembled"}:
        delivery = "blocked" if final.get("blocked") else ""
    return delivery


def build_manifest_from_artifacts(
    run_dir: Path,
    *,
    project_root: Path | None = None,
) -> dict[str, Any]:
    """只读回放：从 run-state / benchmark-dag / 历史 run.json 组装完整 manifest。"""
    run_dir = Path(run_dir)
    run_id = run_dir.name
    project_root = Path(project_root) if project_root else run_dir.parents[2]
    state = _read_json(run_dir / "run-state.json")
    outputs = run_dir / "outputs"
    dag = _read_json(outputs / "benchmark-dag.json")
    history = _history_for(project_root, run_id)
    old_inputs = _read_json(run_dir / "inputs" / "request.json")
    report_check = history.get("report_check") if isinstance(history.get("report_check"), dict) else {}
    final = state.get("final") if isinstance(state.get("final"), dict) else {}
    parent = state.get("parent_run_id") or old_inputs.get("parent_run_id")
    if parent is None:
        resume = state.get("resume") if isinstance(state.get("resume"), dict) else {}
        # 仅认显式 parent；resume.run_id 指向自身，不能当父运行。
        parent = resume.get("parent_run_id")
    status = str(state.get("status") or history.get("status") or "unknown")
    validation = state.get("validation") if isinstance(state.get("validation"), dict) else {}
    if not validation and isinstance(history.get("validation"), dict):
        validation = history["validation"]
    validated = str(validation.get("status") or "") == "passed"
    delivery = _legacy_delivery(
        state.get("delivery") or final.get("delivery") or history.get("delivery"),
        validated=validated,
        final=final,
    )
    skill_id = str(state.get("skill_id") or history.get("skill_id") or "")
    skill_version = str(
        history.get("skill_version") or _legacy_skill_version(project_root, skill_id)
    )
    prompt_version = str(
        history.get("prompt_version") or _legacy_prompt_version(project_root, skill_id)
    )
    gate_version = ""
    if report_check:
        gate_version = (
            f"{report_check.get('gate_id') or 'benchmark-report-gate'}"
            f"@{report_check.get('gate_version') or 1}"
        )
    started_at = str(
        state.get("created_at") or history.get("created_at") or history.get("started_at")
        or old_inputs.get("started_at") or ""
    )
    finished_at = (
        state.get("finished_at")
        or history.get("completed_at")
        or (state.get("updated_at") if canonical_state(status) in {
            "completed", "delivered", "partial", "blocked", "failed", "cancelled",
        } else None)
    )
    model = history.get("model") if isinstance(history.get("model"), dict) else {}
    if not model:
        model = old_inputs.get("model") if isinstance(old_inputs.get("model"), dict) else {}
    if not model:
        model = {
            "provider": "", "model": "", "base_url": "", "gateway": {},
            "source": "unavailable_in_legacy_artifacts",
        }
    tools = dag.get("tools") or dag.get("tool_ids") or history.get("tools") or []
    manifest = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "run_id": run_id,
        "job_id": str(history.get("job_id") or old_inputs.get("job_id") or ""),
        "parent_run_id": parent,
        "relation": str(state.get("relation") or old_inputs.get("relation") or ""),
        "skill": {
            "id": skill_id,
            "name": str(state.get("skill_name") or history.get("skill_name") or skill_id),
            "version": skill_version,
            "package_hash": str(state.get("package_hash") or history.get("package_hash") or ""),
        },
        "versions": {
            "package_hash": str(state.get("package_hash") or history.get("package_hash") or ""),
            "skill_version": skill_version,
            "dag_version": str(dag.get("version") or history.get("dag_version") or _dag_version()),
            "prompt_version": prompt_version,
            "gate_version": gate_version,
            "state_machine_version": STATE_MACHINE_VERSION,
            "source": "legacy_artifacts+current_code_snapshot",
        },
        "input": {
            "question": str(history.get("question") or old_inputs.get("question") or ""),
            "original_question": str(
                history.get("question") or old_inputs.get("original_question") or ""
            ),
            "source": str(history.get("trigger") or old_inputs.get("source") or ""),
            "sources": history.get("sources") or old_inputs.get("sources") or [],
            "target": str(
                dag.get("target") or history.get("target") or old_inputs.get("target") or ""
            ),
            "competitors": dag.get("competitors") or history.get("competitors")
            or old_inputs.get("competitors") or [],
            "boards": dag.get("board_applicability") or dag.get("board_coverage")
            or old_inputs.get("boards") or [],
            "key_params": old_inputs.get("key_params") or {},
            "input_digest": str(dag.get("input_digest") or old_inputs.get("input_digest") or ""),
        },
        "model": model,
        "tools": list(tools),
        "timeouts": history.get("timeouts") or old_inputs.get("timeouts") or {},
        "status": status,
        "delivery": delivery,
        "started_at": started_at,
        "finished_at": finished_at,
        "updated_at": _now(),
        "legacy_backfill": True,
        "backfilled_at": _now(),
    }
    return manifest


def backfill_from_artifacts(
    run_dir: Path,
    *,
    project_root: Path | None = None,
    write: bool = True,
) -> dict[str, Any]:
    """为旧运行补齐 manifest/inputs；不触碰 run-state.json。"""
    run_dir = Path(run_dir)
    manifest = build_manifest_from_artifacts(run_dir, project_root=project_root)
    if write:
        _write_json(run_dir / MANIFEST_NAME, manifest)
        request_path = run_dir / "inputs" / "request.json"
        if not request_path.is_file():
            _write_json(request_path, dict(manifest["input"]))
    return manifest


def load_manifest(
    run_dir: Path,
    *,
    project_root: Path | None = None,
    backfill: bool = True,
) -> dict[str, Any]:
    path = Path(run_dir) / MANIFEST_NAME
    if path.is_file():
        return _read_json(path)
    if backfill:
        return build_manifest_from_artifacts(Path(run_dir), project_root=project_root)
    return {}


def validate_manifest(manifest: dict[str, Any]) -> list[str]:
    """返回缺失的必填字段路径；空列表表示字段齐全。"""
    required = [
        "schema_version", "run_id", "parent_run_id", "relation", "skill", "versions",
        "input", "model", "tools", "timeouts", "status", "delivery",
        "started_at", "finished_at", "updated_at",
    ]
    missing: list[str] = []
    for key in required:
        if key not in manifest:
            missing.append(key)
    nested = {
        "versions": ["package_hash", "skill_version", "dag_version", "prompt_version",
                      "gate_version", "state_machine_version"],
        "input": ["question", "original_question", "source", "sources", "target",
                  "competitors", "boards", "key_params", "input_digest"],
        "model": ["provider", "model", "base_url", "gateway"],
    }
    for parent, keys in nested.items():
        data = manifest.get(parent) if isinstance(manifest.get(parent), dict) else {}
        for key in keys:
            if key not in data:
                missing.append(f"{parent}.{key}")
    return missing
