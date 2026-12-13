"""Skill discovery, package mounting, task graphs, and persistent run state.

This module deliberately contains no domain-specific monthly-report workflow.
It provides the same generic primitives for every Skill package: discover the
package, resolve package-relative resources, create an isolated run workspace,
persist an agent-authored task graph, and validate declared deliverables.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
from typing import Any
from uuid import uuid4

import yaml

from skill_runtime.harness_state import (
    STATE_MACHINE_VERSION,
    IllegalStateTransition,
    canonical_state,
    legacy_status,
    transition_state,
)


class SkillRuntimeError(RuntimeError):
    """Raised when a Skill package or run violates the runtime contract."""


def _now_iso() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def _sync_run_manifest(context: Any) -> None:
    try:
        from skill_runtime.run_manifest import finalize_manifest

        finalize_manifest(context)
    except Exception:  # noqa: BLE001 - manifest 同步失败不阻断运行主流程
        pass


def _safe_relative_path(value: str) -> Path:
    normalized = str(value or "").replace("\\", "/").strip().lstrip("/")
    path = Path(normalized)
    if not normalized or any(part in {"", ".", ".."} for part in path.parts):
        raise SkillRuntimeError(f"非法的 Skill 相对路径：{value!r}")
    return path


def _inside(root: Path, candidate: Path) -> Path:
    root = root.resolve()
    candidate = candidate.resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise SkillRuntimeError(f"路径超出允许范围：{candidate}") from exc
    return candidate


STAGE_SEQUENCE = ("dag", "report", "validate")

# 调度阶段与计划任务的标准绑定。模型建图时任务 ID 基本固定为下列值；
# 包内 policy.plan_stage_map 可覆盖/补充。未命中时按标题关键词兜底，
# 仍无法判定则归入取证阶段（dag）。
DEFAULT_PLAN_STAGE_IDS: dict[str, set[str]] = {
    "dag": {"inspect", "identify", "p0_config", "sales", "policy", "reputation", "crosscheck"},
    "report": {"matrix", "report", "assemble", "write_report"},
    "validate": {"validate", "validation", "accept", "verify"},
}

PLAN_STAGE_TITLE_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("validate", ("独立验收", "验收", "validate")),
    ("report", ("对标矩阵", "矩阵", "matrix", "报告", "report", "装配", "assembl")),
    ("dag", ("取证", "识别", "竞品池", "销量", "政策", "口碑", "交叉校验", "inspect", "evidence")),
)


def plan_stage_for(task: dict[str, Any], stage_map: dict[str, Any] | None = None) -> str:
    """判定一条计划任务归属哪个调度阶段；显式 stage 字段优先。"""

    explicit = str(task.get("stage") or "").strip().lower()
    if explicit in STAGE_SEQUENCE:
        return explicit
    task_id = str(task.get("id") or "").strip().lower()
    for stage in STAGE_SEQUENCE:
        configured = (stage_map or {}).get(stage) if isinstance(stage_map, dict) else None
        if isinstance(configured, (list, tuple, set)):
            if task_id and task_id in {str(item).strip().lower() for item in configured}:
                return stage
        if task_id and task_id in DEFAULT_PLAN_STAGE_IDS[stage]:
            return stage
    text = f"{task.get('id') or ''} {task.get('title') or ''}".lower()
    for stage, hints in PLAN_STAGE_TITLE_HINTS:
        if any(hint.lower() in text for hint in hints):
            return stage
    return "dag"


def reconcile_plan_dict(
    state: dict[str, Any],
    *,
    stage: str,
    status: str,
    stage_map: dict[str, Any] | None = None,
    summary: str = "",
    reason: str = "",
    evidence: list[str] | None = None,
    demote: bool = False,
) -> list[str]:
    """把绑定到某阶段的计划任务置为指定状态，返回被改写的任务 ID。

    ``completed`` 不覆盖模型已显式标记的 ``failed``（真失败不被洗白）；
    ``failed``/``blocked`` 默认不覆盖已完成的节点。``demote=True`` 仅在
    「阶段产物事后被证明不存在」时启用：允许把 completed 降为 failed，
    避免 plan 里显示完成而交付物为空。
    """

    changed: list[str] = []
    for task in state.get("plan") or []:
        if plan_stage_for(task, stage_map) != stage:
            continue
        current = str(task.get("status") or "pending")
        task_id = str(task.get("id") or "")
        if status == "completed":
            if current in {"completed", "failed"}:
                continue
            task["status"] = "completed"
            task["summary"] = (summary or f"调度器收口：{stage} 阶段已完成")[:1000]
            if evidence:
                task["evidence"] = [str(item) for item in evidence][:20]
        elif status in {"failed", "blocked"}:
            if current == "completed" and not demote:
                continue
            task["status"] = status
            base = summary or f"调度器收口：{stage} 阶段未成功结束"
            task["summary"] = (base + (f"；原因：{reason}" if reason else ""))[:1000]
        else:
            continue
        changed.append(task_id)
    return changed


def finalize_plan_dict(
    state: dict[str, Any],
    *,
    completed_stages: list[str] | None = None,
    failed_stage: str = "",
    reason: str = "",
    stage_map: dict[str, Any] | None = None,
) -> list[str]:
    """运行收口：把仍停在 pending/running 的任务按阶段结果落定，绝不留 pending。"""

    completed = {str(item) for item in (completed_stages or state.get("completed_stages") or [])}
    failed_index = STAGE_SEQUENCE.index(failed_stage) if failed_stage in STAGE_SEQUENCE else -1
    changed: list[str] = []
    for task in state.get("plan") or []:
        current = str(task.get("status") or "pending")
        if current not in {"pending", "running"}:
            continue
        stage = plan_stage_for(task, stage_map)
        if stage in completed:
            task["status"] = "completed"
            task["summary"] = f"调度器收口：{stage} 阶段已完成，任务随阶段收口"
        else:
            task["status"] = "failed" if stage == failed_stage else "blocked"
            base = (
                f"调度器收口：{stage} 阶段未完成（{failed_stage} 阶段失败）"
                if failed_stage
                else f"调度器收口：{stage} 阶段未执行"
            )
            task["summary"] = (base + (f"；原因：{reason}" if reason else ""))[:1000]
        changed.append(str(task.get("id") or ""))
    return changed


def _frontmatter(path: Path) -> tuple[dict[str, Any], str]:
    text = path.read_text(encoding="utf-8")
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n?", text, re.DOTALL)
    if not match:
        raise SkillRuntimeError(f"SKILL.md 缺少 YAML frontmatter：{path}")
    metadata = yaml.safe_load(match.group(1)) or {}
    if not isinstance(metadata, dict):
        raise SkillRuntimeError(f"SKILL.md frontmatter 必须是对象：{path}")
    return metadata, text[match.end():]


@dataclass(frozen=True)
class SkillPackage:
    """A validated Skill folder and its discoverable metadata."""

    skill_id: str
    name: str
    description: str
    root: Path
    skill_markdown: str
    instructions: str
    interface: dict[str, Any]
    policy: dict[str, Any]
    dependencies: dict[str, Any]
    artifact_template: dict[str, Any] | None
    package_hash: str

    def resolve(self, relative_path: str, *, must_exist: bool = True) -> Path:
        path = _inside(self.root, self.root / _safe_relative_path(relative_path))
        if must_exist and not path.exists():
            raise SkillRuntimeError(f"Skill 资源不存在：{relative_path}")
        return path

    def resources(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for path in sorted(self.root.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(self.root).as_posix()
            group = relative.split("/", 1)[0] if "/" in relative else "root"
            rows.append(
                {
                    "path": relative,
                    "group": group,
                    "bytes": path.stat().st_size,
                    "editable": False,
                }
            )
        return rows

    def runtime_prompt(self, run_id: str) -> str:
        asset_hint = ""
        if self.artifact_template:
            asset_hint = (
                "\n模板清单已由运行时验证："
                + json.dumps(self.artifact_template, ensure_ascii=False)
            )
        return (
            f"你正在通过通用 Skill Runtime 执行 ${self.name}。\n"
            f"skill_id={self.skill_id}; run_id={run_id}; package_hash={self.package_hash[:12]}。\n"
            "这不是提示词模拟：完整 Skill 包已只读挂载，必须通过 skill_package_* 工具按需读取 references、assets 和清单；"
            "若包内提供 scripts/，可用 skill_run_script 在隔离工作区执行，不要把脚本内容改写成临时提示词。"
            "所有输出写入本次运行工作区。开始时先调用 skill_plan_tasks 建立可验证任务图，执行中持续更新任务状态和检查点。"
            "不要声称资源不存在，除非 skill_package_inspect 或 skill_read_resource 返回不存在。"
            "不要只给操作说明；在具备工具时必须继续调用工具完成产物。"
            "若交付物是 PPTX，必须通过 presentation_validate；运行环境支持桌面 Office 时再调用 "
            "presentation_powerpoint_validate 做增强验收。"
            "最终仅在 skill_validate_run 通过后才能声称任务完成。"
            + asset_hint
            + "\n\n# Skill instructions\n\n"
            + self.instructions.strip()
        )


class SkillRegistry:
    """Discover complete Skill packages below one or more roots."""

    def __init__(self, roots: list[Path]) -> None:
        self.roots = [Path(root).resolve() for root in roots]

    def discover(self) -> dict[str, SkillPackage]:
        packages: dict[str, SkillPackage] = {}
        for root in self.roots:
            if not root.is_dir():
                continue
            for skill_file in root.glob("*/SKILL.md"):
                package = self._load(skill_file.parent)
                packages[package.skill_id] = package
                packages.setdefault(package.name, package)
        return packages

    def get(self, skill_id: str) -> SkillPackage:
        packages = self.discover()
        package = packages.get(str(skill_id).strip())
        if package is None:
            available = sorted({item.skill_id for item in packages.values()})
            raise SkillRuntimeError(
                f"未找到 Skill {skill_id!r}；可用 Skill：{', '.join(available)}"
            )
        return package

    @staticmethod
    def _load(root: Path) -> SkillPackage:
        skill_file = root / "SKILL.md"
        frontmatter, body = _frontmatter(skill_file)
        name = str(frontmatter.get("name") or root.name).strip()
        description = str(frontmatter.get("description") or "").strip()
        if not name or not description:
            raise SkillRuntimeError(f"Skill 名称或描述缺失：{skill_file}")

        agent_config: dict[str, Any] = {}
        agent_file = root / "agents" / "openai.yaml"
        if agent_file.is_file():
            loaded = yaml.safe_load(agent_file.read_text(encoding="utf-8")) or {}
            if isinstance(loaded, dict):
                agent_config = loaded

        artifact_template = None
        manifest_file = root / "artifact-template.json"
        if manifest_file.is_file():
            artifact_template = json.loads(manifest_file.read_text(encoding="utf-8"))
            if not isinstance(artifact_template, dict):
                raise SkillRuntimeError(f"artifact-template.json 必须是对象：{manifest_file}")
            for key in ("reference", "preview"):
                value = artifact_template.get(key)
                if value:
                    candidate = _inside(root, root / _safe_relative_path(str(value)))
                    if not candidate.is_file():
                        raise SkillRuntimeError(f"模板清单引用的资源不存在：{value}")

        digest = hashlib.sha256()
        # Python import caches are execution side effects, not Skill versions.
        # Including them would make an unchanged run unable to resume after its
        # own first import. Keep every source/asset/config in the version hash.
        for path in sorted(item for item in root.rglob("*") if item.is_file()
                           and "__pycache__" not in item.relative_to(root).parts
                           and item.suffix not in {".pyc", ".pyo"}):
            digest.update(path.relative_to(root).as_posix().encode("utf-8"))
            digest.update(str(path.stat().st_size).encode("ascii"))
            if path.stat().st_size <= 1024 * 1024:
                digest.update(path.read_bytes())

        return SkillPackage(
            skill_id=root.name,
            name=name,
            description=description,
            root=root.resolve(),
            skill_markdown=skill_file.read_text(encoding="utf-8"),
            instructions=body,
            interface=dict(agent_config.get("interface") or {}),
            policy=dict(agent_config.get("policy") or {}),
            dependencies=dict(agent_config.get("dependencies") or {}),
            artifact_template=artifact_template,
            package_hash=digest.hexdigest(),
        )


class SkillRunContext:
    """Persistent state and isolated workspace for one Skill execution."""

    def __init__(
        self,
        package: SkillPackage,
        runtime_root: Path,
        run_id: str | None = None,
        *,
        parent_run_id: str | None = None,
        relation: str = "",
    ) -> None:
        self.package = package
        self.run_id = run_id or (
            "skill-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8]
        )
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", self.run_id):
            raise SkillRuntimeError(f"非法的 Skill run_id：{self.run_id!r}")
        self.root = Path(runtime_root).resolve() / self.run_id
        self.inputs_dir = self.root / "inputs"
        self.working_dir = self.root / "working"
        self.outputs_dir = self.root / "outputs"
        self.state_path = self.root / "run-state.json"
        self.checkpoints_path = self.root / "checkpoints.jsonl"
        for path in (self.inputs_dir, self.working_dir, self.outputs_dir):
            path.mkdir(parents=True, exist_ok=True)
        if self.state_path.is_file():
            existing = self.load_state()
            existing_parent = existing.get("parent_run_id")
            if parent_run_id and existing_parent not in (None, "", parent_run_id):
                raise SkillRuntimeError(
                    f"运行 {self.run_id} 已有父运行 {existing_parent}，拒绝改写为 {parent_run_id}"
                )
        else:
            state = {
                "schema_version": 1,
                "run_id": self.run_id,
                "skill_id": package.skill_id,
                "skill_name": package.name,
                "package_hash": package.package_hash,
                "parent_run_id": parent_run_id,
                "relation": str(relation or ""),
                "status": "created",
                "created_at": _now_iso(),
                "updated_at": _now_iso(),
                "state_machine": {
                    "version": STATE_MACHINE_VERSION,
                    "state": "created",
                    "history": [],
                    "rejected": [],
                },
                "plan": [],
                "artifacts": [],
                "artifact_validations": [],
                "validation": {"status": "pending", "checks": []},
                "delivery": "",
            }
            self.save_state(state)
        try:
            from skill_runtime.run_manifest import write_initial_manifest

            write_initial_manifest(self)
        except Exception:  # noqa: BLE001 - manifest 失败不阻断旧运行可读
            pass

    def load_state(self) -> dict[str, Any]:
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def save_state(self, state: dict[str, Any]) -> None:
        """状态唯一落盘入口：status 变化必须由 harness_state.transition 产生。

        旧 run-state 没有 state_machine 时，只要 status 不变仍可正常保存，
        不批量迁移、不补写历史文件。
        """
        if self.state_path.is_file():
            try:
                previous = self.load_state()
            except Exception:  # noqa: BLE001 - 损坏态交给上层报错
                previous = {}
            old_status = str(previous.get("status") or "")
            new_status = str(state.get("status") or "")
            if old_status != new_status:
                machine = state.get("state_machine") if isinstance(state.get("state_machine"), dict) else {}
                projected = legacy_status(str(machine.get("state") or ""))
                if not machine or projected != new_status:
                    raise SkillRuntimeError(
                        "运行状态只能通过 harness_state.transition 写入："
                        f"{old_status!r} -> {new_status!r}"
                    )
        state["updated_at"] = _now_iso()
        temp = self.state_path.with_suffix(".tmp")
        temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(self.state_path)

    def transition(
        self,
        to_state: str,
        *,
        who: str = "",
        why: str = "",
        evidence: list[Any] | None = None,
        can_deliver: bool | None = None,
    ) -> dict[str, Any]:
        """运行状态的唯一写入入口；非法转移先留痕再抛出。"""
        state = self.load_state()
        before = canonical_state(
            (state.get("state_machine") or {}).get("state") or state.get("status")
        )
        try:
            transition_state(
                state,
                to_state,
                scope="run",
                who=who,
                why=why,
                evidence=evidence,
                can_deliver=can_deliver,
                run_id=self.run_id,
            )
        except IllegalStateTransition:
            self.save_state(state)
            raise
        target = canonical_state(to_state)
        if before != target:
            self.save_state(state)
            self.checkpoint(
                f"状态转移 {before} -> {target}",
                {
                    "who": who,
                    "why": why,
                    "evidence": list(evidence or []),
                },
            )
            try:
                from skill_runtime.run_manifest import finalize_manifest

                finalize_manifest(self, state)
            except Exception:  # noqa: BLE001 - manifest 同步失败不阻断状态转移
                pass
        return state

    @classmethod
    def create_child_run(
        cls,
        parent: "SkillRunContext",
        *,
        relation: str = "repair",
        reason: str = "",
        run_id: str | None = None,
    ) -> "SkillRunContext":
        """创建一个显式关联父运行的子运行（续跑/补证/修复）。"""
        child = cls(
            parent.package,
            parent.root.parent,
            run_id=run_id,
            parent_run_id=parent.run_id,
            relation=relation,
        )
        source = Path(parent.inputs_dir) / "request.json"
        if source.is_file():
            (Path(child.inputs_dir) / "request.json").write_text(
                source.read_text(encoding="utf-8"), encoding="utf-8"
            )
        child.transition(
            "running",
            who="create_child_run",
            why=reason or f"relation={relation}",
            evidence=[{"parent_run_id": parent.run_id, "relation": relation}],
        )
        return child

    def _stage_map(self) -> dict[str, Any]:
        policy = self.package.policy if isinstance(self.package.policy, dict) else {}
        mapping = policy.get("plan_stage_map")
        return mapping if isinstance(mapping, dict) else {}

    def set_plan(self, tasks: list[dict[str, Any]]) -> dict[str, Any]:
        if not tasks:
            raise SkillRuntimeError("任务图不能为空。")
        state = self.load_state()
        previous = {
            str(item.get("id")): item for item in state.get("plan") or [] if item.get("id")
        }
        completed_stages = [str(item) for item in state.get("completed_stages") or []]
        resume = state.get("resume") if isinstance(state.get("resume"), dict) else {}
        failed_stage = str(resume.get("failed_stage") or "")
        failed_index = STAGE_SEQUENCE.index(failed_stage) if failed_stage in STAGE_SEQUENCE else -1
        normalized = []
        seen: set[str] = set()
        for index, item in enumerate(tasks, start=1):
            task_id = str(item.get("id") or f"task-{index}").strip()
            if task_id in seen:
                raise SkillRuntimeError(f"任务 ID 重复：{task_id}")
            seen.add(task_id)
            entry = {
                "id": task_id,
                "title": str(item.get("title") or task_id).strip(),
                "success_criteria": str(item.get("success_criteria") or "").strip(),
                "depends_on": [str(value) for value in item.get("depends_on") or []],
                "stage": plan_stage_for(item, self._stage_map()),
                "status": "pending",
                "summary": "",
                "evidence": [],
                "attempts": 0,
            }
            prior = previous.get(task_id)
            if prior and str(prior.get("status") or "") in {
                "running", "completed", "failed", "blocked",
            }:
                # 重建任务图不得抹掉已跑出的进度与失败判定。
                entry["status"] = str(prior.get("status"))
                entry["summary"] = str(prior.get("summary") or "")
                entry["evidence"] = [str(value) for value in prior.get("evidence") or []]
                entry["attempts"] = int(prior.get("attempts") or 0)
            elif entry["stage"] in completed_stages:
                # 计划晚于阶段建立时，由调度器回填已完成阶段，不依赖模型自觉。
                entry["status"] = "completed"
                entry["summary"] = f"调度器回填：{entry['stage']} 阶段已完成"
            elif failed_index >= 0 and STAGE_SEQUENCE.index(entry["stage"]) >= failed_index:
                entry["status"] = (
                    "failed" if STAGE_SEQUENCE.index(entry["stage"]) == failed_index else "blocked"
                )
                entry["summary"] = f"调度器回填：上游 {failed_stage} 阶段未完成"
            normalized.append(entry)
        state["plan"] = normalized
        transition_state(
            state,
            "running",
            who="set_plan",
            why="任务图已建立",
            evidence=[{"task_count": len(normalized)}],
            run_id=self.run_id,
        )
        self.save_state(state)
        _sync_run_manifest(self)
        self.checkpoint("任务图已建立", {"task_count": len(normalized)})
        return state

    def update_task(
        self,
        task_id: str,
        status: str,
        summary: str = "",
        evidence: list[str] | None = None,
    ) -> dict[str, Any]:
        allowed = {"pending", "running", "completed", "failed", "blocked"}
        if status not in allowed:
            raise SkillRuntimeError(f"不支持的任务状态：{status}")
        state = self.load_state()
        task = next((item for item in state.get("plan", []) if item.get("id") == task_id), None)
        if task is None:
            raise SkillRuntimeError(f"任务图中不存在节点：{task_id}")
        task["status"] = status
        task["summary"] = str(summary or "")[:1000]
        task["evidence"] = [str(item) for item in (evidence or [])][:20]
        task["attempts"] = int(task.get("attempts", 0)) + (1 if status == "running" else 0)
        self.save_state(state)
        self.checkpoint(
            f"任务 {task_id} 更新为 {status}",
            {"summary": task["summary"], "evidence": task["evidence"]},
        )
        return task

    def reconcile_plan_stage(
        self,
        stage: str,
        *,
        status: str = "completed",
        summary: str = "",
        reason: str = "",
        evidence: list[str] | None = None,
        demote: bool = False,
    ) -> list[str]:
        """调度器按阶段收口任务状态；不依赖模型在最后一轮自己补 update_task。"""

        if stage not in STAGE_SEQUENCE:
            raise SkillRuntimeError(f"未知调度阶段：{stage}")
        state = self.load_state()
        changed = reconcile_plan_dict(
            state,
            stage=stage,
            status=status,
            stage_map=self._stage_map(),
            summary=summary,
            reason=reason,
            evidence=evidence,
            demote=demote,
        )
        if changed:
            self.save_state(state)
            self.checkpoint(
                f"调度器收口阶段 {stage}：{status}",
                {"tasks": changed, "status": status, "reason": reason},
            )
        return changed

    def finalize_plan(
        self,
        *,
        completed_stages: list[str] | None = None,
        failed_stage: str = "",
        reason: str = "",
    ) -> list[str]:
        """运行结束前的最后兜底：pending/running 全部落定。"""

        state = self.load_state()
        changed = finalize_plan_dict(
            state,
            completed_stages=completed_stages,
            failed_stage=failed_stage,
            reason=reason,
            stage_map=self._stage_map(),
        )
        if changed:
            self.save_state(state)
            self.checkpoint(
                "计划任务最终收口",
                {"tasks": changed, "failed_stage": failed_stage, "reason": reason},
            )
        return changed

    def record_delivery(
        self,
        delivery: str,
        *,
        reason: str = "",
        delivery_class: str = "",
        evidence: list[Any] | None = None,
    ) -> dict[str, Any]:
        """交付档位回写：三档 delivered / partial / blocked，落 run-state.delivery。

        与状态机分工：状态机负责生命周期（completed/needs_repair 等），本方法负责
        「本次交付成色」。delivered 只允许在 validation=passed 时写入；validation
        未通过时只能 blocked，避免出现 validation=failed 却 delivered 的假交付。
        """
        level = str(delivery or "").strip().lower()
        if level not in {"delivered", "partial", "blocked"}:
            raise SkillRuntimeError(f"不支持的交付档位：{delivery!r}（只允许 delivered/partial/blocked）")
        state = self.load_state()
        validation = state.get("validation") if isinstance(state.get("validation"), dict) else {}
        validation_status = str(validation.get("status") or "pending")
        if level == "delivered" and validation_status != "passed":
            raise SkillRuntimeError(
                f"交付门禁拒绝：validation={validation_status} 时不得写 delivered"
            )
        state["delivery"] = level
        state["delivery_detail"] = {
            "class": str(delivery_class or ""),
            "validation": validation_status,
            "reason": str(reason or "")[:500],
            "evidence": [str(item) for item in (evidence or [])][:20],
            "recorded_at": _now_iso(),
        }
        self.save_state(state)
        self.checkpoint(
            f"交付档位回写：{level}",
            {"class": delivery_class, "validation": validation_status, "reason": reason},
        )
        _sync_run_manifest(self)
        return state

    def checkpoint(self, message: str, data: dict[str, Any] | None = None) -> None:
        payload = {
            "at": _now_iso(),
            "message": str(message)[:1000],
            "data": data or {},
        }
        with self.checkpoints_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def workspace_path(self, relative_path: str, *, must_exist: bool = False) -> Path:
        path = _inside(self.root, self.root / _safe_relative_path(relative_path))
        if must_exist and not path.exists():
            raise SkillRuntimeError(f"运行工作区资源不存在：{relative_path}")
        return path

    def copy_asset(self, source_relative_path: str, output_name: str) -> Path:
        source = self.package.resolve(source_relative_path)
        target = _inside(self.outputs_dir, self.outputs_dir / _safe_relative_path(output_name))
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        self.register_artifact(target, "working_copy")
        self.checkpoint(
            "已从 Skill 包复制资产",
            {"source": source_relative_path, "output": target.relative_to(self.root).as_posix()},
        )
        return target

    def register_artifact(self, path: Path, kind: str) -> None:
        path = _inside(self.root, path)
        if not path.is_file():
            raise SkillRuntimeError(f"交付物不存在：{path}")
        state = self.load_state()
        relative = path.relative_to(self.root).as_posix()
        row = {"path": relative, "kind": kind, "bytes": path.stat().st_size}
        previous = next(
            (item for item in state.get("artifacts", []) if item.get("path") == relative),
            None,
        )
        state["artifacts"] = [
            item for item in state.get("artifacts", []) if item.get("path") != relative
        ] + [row]
        # A validator commonly re-registers the same untouched artifact.  Keep
        # prior independent gates in that case; otherwise a later structural
        # check would erase an already-passed content check.  Any content or
        # kind change still invalidates the prior evidence as required.
        unchanged = bool(
            previous
            and previous.get("kind") == row["kind"]
            and previous.get("bytes") == row["bytes"]
        )
        if not unchanged:
            state["artifact_validations"] = [
                item for item in state.get("artifact_validations", []) if item.get("path") != relative
            ]
        self.save_state(state)

    def record_artifact_validation(
        self,
        path: Path,
        validator: str,
        passed: bool,
        detail: Any,
    ) -> None:
        path = _inside(self.root, path)
        relative = path.relative_to(self.root).as_posix()
        state = self.load_state()
        row = {
            "path": relative,
            "validator": str(validator),
            "passed": bool(passed),
            "detail": detail,
            "checked_at": _now_iso(),
        }
        state["artifact_validations"] = [
            item
            for item in state.get("artifact_validations", [])
            if not (item.get("path") == relative and item.get("validator") == validator)
        ] + [row]
        self.save_state(state)

    def validate(
        self,
        required_artifacts: list[str] | None = None,
        *,
        finalize_status: bool = True,
        defer_plan_stages: set[str] | None = None,
    ) -> dict[str, Any]:
        """独立验收任务图与交付物。

        ``finalize_status=False`` 时，验收通过只写 validation，不把 run 状态写成
        completed；竞品对标等带“交付门禁”的 Skill 由门禁通过后再写 completed，
        避免 final.blocked=true 与 status=completed 并存。
        """
        state = self.load_state()
        checks: list[dict[str, Any]] = []
        plan = state.get("plan") or []
        checks.append(
            {
                "id": "plan_exists",
                "passed": bool(plan),
                "detail": f"任务节点 {len(plan)} 个",
            }
        )
        if (self.package.artifact_template or {}).get("kind") == "presentation":
            presentations = [
                item for item in state.get("artifacts", [])
                if item.get("kind") == "presentation" and str(item.get("path", "")).lower().endswith(".pptx")
            ]
            checks.append(
                {
                    "id": "presentation_deliverable",
                    "passed": bool(presentations),
                    "detail": (
                        f"PPTX 交付物 {len(presentations)} 个"
                        if presentations
                        else "尚未登记经过编辑与检查的 PPTX 交付物"
                    ),
                }
            )
            validations = state.get("artifact_validations", [])
            validator_labels = {
                "pptx_structure": "PPTX 结构验收",
                "powerpoint_render": "Microsoft PowerPoint 打开与逐页渲染验收",
            }
            required_validators = self.package.policy.get(
                "required_artifact_validators", ["pptx_structure"]
            )
            for validator in required_validators:
                label = validator_labels.get(str(validator), str(validator))
                matching = [
                    item
                    for item in validations
                    if item.get("validator") == validator
                    and item.get("passed")
                    and any(item.get("path") == deck.get("path") for deck in presentations)
                ]
                checks.append(
                    {
                        "id": validator,
                        "passed": bool(matching),
                        "detail": f"{label}已通过" if matching else f"{label}尚未通过",
                    }
                )
        if (self.package.artifact_template or {}).get("kind") == "document":
            required_kinds = self.package.policy.get("required_artifact_kinds", ["document"])
            for kind in required_kinds:
                artifacts = [item for item in state.get("artifacts", []) if item.get("kind") == kind]
                checks.append({"id": f"document:{kind}", "passed": bool(artifacts),
                               "detail": f"{kind} 已登记" if artifacts else f"缺少 {kind} 交付物"})
                for validator in self.package.policy.get("required_artifact_validators", []):
                    matching = [item for item in state.get("artifact_validations", [])
                                if item.get("validator") == validator and item.get("passed")
                                and any(item.get("path") == artifact.get("path") for artifact in artifacts)]
                    checks.append({"id": f"{kind}:{validator}", "passed": bool(matching),
                                   "detail": "独立验收通过" if matching else "尚未通过独立验收"})
        deferred = {str(item) for item in (defer_plan_stages or set())}
        unfinished = [
            item.get("id")
            for item in plan
            if item.get("status") != "completed"
            and plan_stage_for(item, self._stage_map()) not in deferred
        ]
        pending = [item.get("id") for item in plan if item.get("status") == "pending"]
        failed = [item.get("id") for item in plan if item.get("status") == "failed"]
        blocked = [item.get("id") for item in plan if item.get("status") == "blocked"]
        detail = "全部完成"
        if unfinished:
            detail = (
                f"未完成：{unfinished}；pending={pending} failed={failed} blocked={blocked}"
            )
        checks.append(
            {
                "id": "plan_completed",
                "passed": bool(plan) and not unfinished,
                "detail": detail,
            }
        )
        for relative in required_artifacts or []:
            try:
                path = self.workspace_path(relative, must_exist=True)
                passed = path.is_file() and path.stat().st_size > 0
                detail = f"{relative}; bytes={path.stat().st_size if path.exists() else 0}"
            except Exception as exc:
                passed = False
                detail = f"{relative}; {exc}"
            checks.append({"id": f"artifact:{relative}", "passed": passed, "detail": detail})
        passed = all(item["passed"] for item in checks)
        state["validation"] = {
            "status": "passed" if passed else "failed",
            "checked_at": _now_iso(),
            "checks": checks,
        }
        if finalize_status:
            if passed:
                if canonical_state(state.get("status")) == "created":
                    transition_state(
                        state, "running", who="validate", why="验收前启动运行",
                        evidence=[{"check": "package_acceptance", "result": "passed"}],
                        run_id=self.run_id,
                    )
                transition_state(
                    state, "completed", who="validate", why="独立验收通过并收口执行",
                    evidence=[{"validation": state["validation"]}],
                    run_id=self.run_id,
                )
            else:
                transition_state(
                    state, "needs_repair", who="validate", why="独立验收未通过",
                    evidence=[{"validation": state["validation"]}],
                    run_id=self.run_id,
                )
        elif not passed:
            transition_state(
                state, "needs_repair", who="validate", why="独立验收未通过",
                evidence=[{"validation": state["validation"]}],
                run_id=self.run_id,
            )
        elif canonical_state(state.get("status")) != "completed":
            # 验收通过不等于交付完成；保持/回到 running，等交付门禁写 completed。
            transition_state(
                state, "running", who="validate", why="独立验收通过，等待交付门禁",
                evidence=[{"validation": state["validation"]}],
                run_id=self.run_id,
            )
        self.save_state(state)
        _sync_run_manifest(self)
        self.checkpoint("运行验收完成", state["validation"])
        return state["validation"]
