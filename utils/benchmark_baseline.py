"""运行基线（Harness P1-T5）：固定一次运行依赖的版本与数据快照。

内容：Skill/DAG/Prompt/门禁/状态机/计划哈希 + 模型与工具 + 仓库提交 +
数据源状态摘要。纯离线，不调模型、不联网；git 读取失败时留空并标注来源。

约束：
- 不覆盖 manifest；基线单独落 ``baseline.json``，缺字段留空不猜；
- 差异比较按点号展平，只报告不同项，不判断“变好/变坏”。
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

BASELINE_VERSION = "run-baseline@1"
BASELINE_FILENAME = "baseline.json"
DATA_STATUS_NAME = "DATA-STATUS.md"


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _sha256_file(path: Path, *, limit: int = 16) -> str:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return digest[:limit]


def data_snapshot(project_root: Path) -> dict[str, str]:
    """数据源状态摘要：DATA-STATUS.md 的内容哈希 + 修改时间。"""
    path = Path(project_root) / DATA_STATUS_NAME
    if not path.is_file():
        return {"source": "unavailable", "sha256": "", "updated_at": ""}
    return {
        "source": DATA_STATUS_NAME,
        "sha256": _sha256_file(path),
        "updated_at": datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(
            timespec="seconds"),
    }


def repo_commit(project_root: Path) -> str:
    """读取仓库当前提交；git 不可用或超时返回空串。"""
    try:
        result = subprocess.run(
            ["git", "-C", str(project_root), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _rule_version(manifest_versions: dict[str, Any] | None = None) -> str:
    from utils.benchmark_recovery import RECOVERY_SCHEMA_VERSION
    from utils.benchmark_stage_contract import CONTRACT_VERSION

    parts = [CONTRACT_VERSION, RECOVERY_SCHEMA_VERSION]
    gate = str((manifest_versions or {}).get("gate_version") or "")
    if gate:
        parts.append(gate)
    return "+".join(parts)


def baseline_versions(
    project_root: Path,
    run_dir: Path | None = None,
    *,
    commit: str | None = None,
) -> dict[str, Any]:
    """采集与运行环境相关的版本字段（不含 manifest 内的业务版本）。"""
    snapshot = data_snapshot(project_root)
    return {
        "baseline_version": BASELINE_VERSION,
        "repo_commit": commit if commit is not None else repo_commit(project_root),
        "data_snapshot": snapshot,
        "rule_version": _rule_version(),
    }


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _plan_hash(run_dir: Path) -> str:
    plan = _read_json(Path(run_dir) / "outputs" / "benchmark-plan-frozen.json")
    return str(plan.get("plan_hash") or plan.get("hash") or "")


def collect_baseline(
    project_root: Path,
    run_dir: Path,
    *,
    commit: str | None = None,
) -> dict[str, Any]:
    """汇总一次运行的工程基线；缺 manifest 时明确标注来源而非留空猜值。"""
    run_dir = Path(run_dir)
    manifest = _read_json(run_dir / "manifest.json")
    manifest_versions = manifest.get("versions") if isinstance(manifest.get("versions"), dict) else {}
    versions: dict[str, Any] = dict(manifest_versions)
    versions.update(baseline_versions(project_root, run_dir, commit=commit))
    versions["rule_version"] = _rule_version(manifest_versions)
    plan_hash = _plan_hash(run_dir)
    if plan_hash:
        versions["plan_hash"] = plan_hash
    elif "plan_hash" not in versions:
        versions["plan_hash"] = ""
    model = manifest.get("model") if isinstance(manifest.get("model"), dict) else {}
    tools = manifest.get("tools") if isinstance(manifest.get("tools"), list) else []
    input_data = manifest.get("input") if isinstance(manifest.get("input"), dict) else {}
    return {
        "schema_version": BASELINE_VERSION,
        "run_id": str(manifest.get("run_id") or run_dir.name),
        "manifest_source": "manifest.json" if manifest else "unavailable",
        "versions": versions,
        "model": model,
        "tools": list(tools),
        "input_digest": str(input_data.get("input_digest") or ""),
        "collected_at": _now(),
    }


def write_baseline(run_dir: Path, baseline: dict[str, Any]) -> Path:
    path = Path(run_dir) / BASELINE_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(baseline, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)
    return path


def read_baseline(run_dir: Path) -> dict[str, Any]:
    return _read_json(Path(run_dir) / BASELINE_FILENAME)


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    flat: dict[str, Any] = {}
    if isinstance(value, dict):
        for key, item in value.items():
            flat.update(_flatten(item, f"{prefix}.{key}" if prefix else str(key)))
    else:
        flat[prefix] = value
    return flat


def diff_baseline(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    """按展平键比较两份基线；返回 changed/same/identical。"""
    left_flat = _flatten(left)
    right_flat = _flatten(right)
    changed: dict[str, dict[str, Any]] = {}
    same: list[str] = []
    for key in sorted(set(left_flat) | set(right_flat)):
        left_value = left_flat.get(key)
        right_value = right_flat.get(key)
        if left_value == right_value:
            same.append(key)
        else:
            changed[key] = {"left": left_value, "right": right_value}
    return {"changed": changed, "same": same, "identical": not changed}
