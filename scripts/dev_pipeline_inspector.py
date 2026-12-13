"""技术总监巡检：只读推断每个开发任务卡在开发链路哪一环。

链路（见 docs/dev-pipeline-inspection.md）：
    design → plan → tdd → verify → code-review → commit → finish

用法：
    ..\\Scripts\\python.exe -B scripts/dev_pipeline_inspector.py            # 有卡点才输出
    ..\\Scripts\\python.exe -B scripts/dev_pipeline_inspector.py --json     # 机器可读
    ..\\Scripts\\python.exe -B scripts/dev_pipeline_inspector.py --verbose  # 无卡点也回应一行

退出码：0=无卡点（静默），1=有卡点，2=无法巡检（不是 Git 仓库等）。
副作用：无。只读 Git、计划、产物与日志，不写文件、不跑测试、不改代码。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

STAGES = ("design", "plan", "tdd", "verify", "code-review", "commit", "finish")
STAGE_CN = {
    "design": "设计", "plan": "计划", "tdd": "实现+测试", "verify": "验证",
    "code-review": "评审", "commit": "提交", "finish": "收口",
}

# 计划/设计/验证产物的约定位置（相对项目根）
TASK_ROOT = Path("forecast-engine/share-files/tasks")
ARTIFACT_DIRS = {
    "design": Path(".claude/artifacts/designs"),
    "plan": Path(".claude/artifacts/plans"),
    "verify": Path(".claude/artifacts/verify"),
    "review": Path(".claude/artifacts/reviews"),
}

# 自动提交特征（IDE vault 备份、同步工具等）
AUTO_COMMIT_RE = re.compile(
    r"vault backup|obsidian|auto[- ]?commit|auto[- ]?save|automatic commit|syncthing|备份提交",
    re.I,
)
CODE_PREFIXES = (
    "utils/", "agents/", "tests/", "scripts/", "integrations/", "tools/",
    "pages/", "automation/", "mcp/", "model_adapters/", "app.py", "main.py",
)
JUNK_PREFIXES = (
    ".obsidian/", ".market_monthly_skill_backups/", "runtime/", "backup/",
    "logs/", "temp/", ".pytest_cache/",
)

HEADING_RE = re.compile(r"^(#{2,6})\s+(.+?)\s*$")
STATUS_LINE_RE = re.compile(r"^[-*+]\s*状态\s*[:：]\s*(.+)$")
CHECK_RE = re.compile(r"^[-*+]\s*\[([ xX])\]\s+(.+)$")
LINK_RE = re.compile(r"\]\(([^)\s]+)\)")
BACKTICK_RE = re.compile(r"`([^`]+)`")
BARE_PATH_RE = re.compile(
    r"(?:[A-Za-z0-9_.\-]+/)*[A-Za-z0-9_.\-]+\.(?:py|js|ts|tsx|json|csv|md|html|ps1|yaml|yml)"
)
LINE_SUFFIX_RE = re.compile(r":\d+(?:-\d+)?(?:,\d+(?:-\d+)?)*$")
IMPL_EXT = {".py", ".js", ".ts", ".tsx", ".ps1"}
TEST_MENTION_RE = re.compile(r"单测|测试|pytest|unittest|\d+\s*项")
TEST_LOG_RE = re.compile(r"(test|pytest|unittest|回归)", re.I)
RED_RE = re.compile(r"(\bFAILED\b|\d+\s+failed|FAILED \(failures=)")


def _now() -> float:
    return time.time()


def _ago_text(hours: float) -> str:
    if hours >= 48:
        return f"{hours / 24:.1f} 天"
    if hours >= 1:
        return f"{hours:.1f} 小时"
    return f"{hours * 60:.0f} 分钟"


def git(root: Path, *args: str, timeout: int = 60) -> str | None:
    """只读 Git 调用；失败返回 None（例如路径从未提交）。"""
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "--no-pager", *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def last_commit_ts(root: Path, paths: list[Path]) -> float | None:
    rel = [str(p.relative_to(root)) for p in paths if str(p).startswith(str(root))]
    if not rel:
        return None
    out = git(root, "log", "-1", "--format=%ct", "--", *rel)
    if not out or not out.strip().isdigit():
        return None
    return float(out.strip())


def newest_file(directory: Path, limit: int = 4000) -> tuple[float, Path] | None:
    best: tuple[float, Path] | None = None
    if not directory.exists():
        return None
    seen = 0
    for path in directory.rglob("*"):
        if not path.is_file():
            continue
        seen += 1
        if seen > limit:
            break
        try:
            ts = path.stat().st_mtime
        except OSError:
            continue
        if best is None or ts > best[0]:
            best = (ts, path)
    return best


@dataclass
class Task:
    task_id: str
    base_dir: Path | None = None
    plans: list[Path] = field(default_factory=list)
    designs: list[Path] = field(default_factory=list)
    verifies: list[Path] = field(default_factory=list)
    reviews: list[Path] = field(default_factory=list)
    artifacts: list[Path] = field(default_factory=list)

    def newest_artifact(self) -> tuple[float, Path] | None:
        best: tuple[float, Path] | None = None
        for path in self.artifacts:
            try:
                ts = path.stat().st_mtime
            except OSError:
                continue
            if best is None or ts > best[0]:
                best = (ts, path)
        return best

    def evidence_scope(self) -> list[Path]:
        scope = list(self.artifacts) + self.plans + self.designs + self.verifies
        if self.base_dir is not None:
            scope.append(self.base_dir)
        return scope


@dataclass
class Stall:
    stage: str
    task: str
    age_hours: float
    what: str
    next_step: str
    needs: str
    evidence: str = ""

    def line(self) -> str:
        return (
            f"[{STAGE_CN.get(self.stage, self.stage)}] {self.task} · 卡 {_ago_text(self.age_hours)} · "
            f"{self.what} · 下一步：{self.next_step} · 需要：{self.needs}"
        )

    def as_dict(self) -> dict:
        return {
            "stage": self.stage,
            "stage_cn": STAGE_CN.get(self.stage, self.stage),
            "task": self.task,
            "age_hours": round(self.age_hours, 1),
            "age_text": _ago_text(self.age_hours),
            "what": self.what,
            "next_step": self.next_step,
            "needs": self.needs,
            "evidence": self.evidence,
        }


# ---------------------------------------------------------------- 任务发现

def discover_tasks(root: Path, active_days: float) -> list[Task]:
    tasks: dict[str, Task] = {}

    def get(task_id: str) -> Task:
        return tasks.setdefault(task_id, Task(task_id=task_id))

    task_root = root / TASK_ROOT
    if task_root.is_dir():
        for directory in sorted(task_root.iterdir()):
            if not directory.is_dir():
                continue
            files = [p for p in directory.iterdir() if p.is_file()]
            plans = [
                p for p in files
                if p.suffix == ".md" and ("plan" in p.name.lower() or "方案" in p.name)
            ]
            designs = [p for p in files if p.suffix == ".md" and ("design" in p.name.lower() or "设计" in p.name)]
            if not files:
                continue
            task = get(directory.name)
            task.base_dir = directory
            task.plans.extend(plans)
            task.designs.extend(designs)
            task.artifacts.extend(files)
            outputs = directory / "outputs"
            newest = newest_file(outputs)
            if newest is not None:
                task.artifacts.append(newest[1])

    for kind, relative in ARTIFACT_DIRS.items():
        directory = root / relative
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.md")):
            task = get(path.stem)
            task.artifacts.append(path)
            if kind == "design":
                task.designs.append(path)
            elif kind in {"plan"}:
                task.plans.append(path)
            elif kind == "verify":
                task.verifies.append(path)
            elif kind == "review":
                task.reviews.append(path)

    cutoff = _now() - active_days * 86400
    active: list[Task] = []
    for task in tasks.values():
        newest = task.newest_artifact()
        if newest is None:
            continue
        if newest[0] >= cutoff:
            active.append(task)
            continue
        # 产物很旧但仍有未提交改动（常见于“改完忘了提交”），也算活跃
        if task.base_dir is not None:
            out = git(root, "status", "--porcelain", "--", str(task.base_dir.relative_to(root)))
            if out and out.strip():
                active.append(task)
    return active


# ---------------------------------------------------------------- 计划解析

@dataclass
class PlanItem:
    title: str
    status: str  # done / active / todo
    body: str


def normalize_status(raw: str) -> str:
    text = raw.strip()
    if text.startswith("已完成") or text.startswith("✅"):
        return "done"
    if text.startswith("未开始") or text.startswith("待做") or text.startswith("未启动"):
        return "todo"
    return "active"


def parse_plan(path: Path) -> list[PlanItem]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    raw_items: list[dict] = []
    current: dict | None = None
    for line in lines:
        heading = HEADING_RE.match(line)
        if heading and len(heading.group(1)) >= 3:
            if current is not None:
                raw_items.append(current)
            current = {"title": heading.group(2), "status": None, "body": []}
            continue
        if current is None:
            continue
        status = STATUS_LINE_RE.match(line)
        if status and current["status"] is None:
            current["status"] = status.group(1)
        current["body"].append(line)
    if current is not None:
        raw_items.append(current)

    if any(item["status"] for item in raw_items):
        return [
            PlanItem(item["title"], normalize_status(item["status"]), "\n".join(item["body"]))
            for item in raw_items if item["status"]
        ]

    # 退回复选框格式：- [ ] 步骤 / - [x] 步骤
    items: list[PlanItem] = []
    for line in lines:
        check = CHECK_RE.match(line)
        if check:
            done = check.group(1).lower() == "x"
            items.append(PlanItem(check.group(2).strip(), "done" if done else "todo", line))
    return items


def extract_paths(text: str, root: Path, plan_dir: Path) -> list[tuple[str, bool, bool]]:
    """返回 [(展示路径, 是否存在, 是否实现文件)]；只收集代码/测试类路径。"""
    raw: list[str] = [m.group(1) for m in LINK_RE.finditer(text)]
    raw += [m.group(1) for m in BACKTICK_RE.finditer(text)]
    raw += [m.group(0) for m in BARE_PATH_RE.finditer(text)]
    found: dict[str, tuple[bool, bool]] = {}
    for candidate in raw:
        token = candidate.strip()
        if not token or "://" in token or token.startswith("#"):
            continue
        token = token.split("#")[0].strip()
        token = LINE_SUFFIX_RE.sub("", token)
        if not token or token.startswith("/"):
            continue
        suffix = Path(token).suffix.lower()
        if suffix not in IMPL_EXT and suffix not in {".md", ".json", ".csv"}:
            continue
        is_impl = suffix in IMPL_EXT
        is_test = "tests/" in token.replace("\\", "/") or Path(token).name.startswith("test_")
        if not is_impl and not is_test:
            continue
        resolved = None
        for base in (plan_dir, root):
            trial = (base / token).resolve()
            if trial.exists():
                resolved = trial
                break
        found[token] = (resolved is not None, is_impl)
    return [(token, exists, is_impl) for token, (exists, is_impl) in found.items()]


# ---------------------------------------------------------------- 环节推断

def load_task_index(root: Path) -> list[str]:
    path = root / "forecast-engine/share-files/TASKS.md"
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def infer_stage(root: Path, task: Task, index_lines: list[str]) -> str:
    """按已有证据推断该任务已经走到哪一环（完成态），不猜测未产出产物的环节。"""
    level = 0
    if task.designs:
        level = max(level, 1)
    items = [item for plan in task.plans for item in parse_plan(plan)]
    if items:
        level = max(level, 2)
    for plan in task.plans:
        for item in parse_plan(plan):
            for _token, exists, is_impl in extract_paths(item.body, root, plan.parent):
                if is_impl and exists:
                    level = max(level, 3)
                    break
            if level >= 3:
                break
        if level >= 3:
            break
    for verify in task.verifies:
        try:
            text = verify.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if re.search(r"(结论|状态|结果|TEST_STATUS)\s*[:：]?\s*(PASS|通过|passed)", text, re.I):
            level = max(level, 4)
    if task.reviews:
        level = max(level, 5)
    if last_commit_ts(root, task.evidence_scope()) is not None:
        level = max(level, 6)
    prefix = f"| {task.task_id} "
    for line in index_lines:
        if line.strip().startswith(prefix) and ("已交付" in line or "已收口" in line):
            level = 7
            break
    if level == 0:
        return "未开始"
    return STAGES[level - 1]


# ---------------------------------------------------------------- 规则

def rule_plan_items(root: Path, task: Task, stall_hours: float) -> list[Stall]:
    """计划里有未完成项：未启动、声称在做但无实现、无测试证据。"""
    stalls: list[Stall] = []
    for plan in task.plans:
        items = parse_plan(plan)
        if not items:
            continue
        baseline = plan.stat().st_mtime
        committed = last_commit_ts(root, [plan])
        if committed:
            baseline = max(baseline, committed)
        age = (_now() - baseline) / 3600
        if age < stall_hours:
            continue
        for item in items:
            if item.status == "done":
                continue
            paths = extract_paths(item.body, root, plan.parent)
            if item.status == "todo":
                stalls.append(Stall(
                    stage="tdd", task=task.task_id, age_hours=age,
                    what=f"计划项「{item.title}」仍未启动",
                    next_step="按计划项先补失败测试再实现，产出可复跑的验收证据",
                    needs="执行 AI（当前值班）",
                    evidence=str(plan.name),
                ))
                continue
            missing_impl = [token for token, exists, is_impl in paths if is_impl and not exists]
            has_test = any(is_test for _, _, is_test in paths) or bool(TEST_MENTION_RE.search(item.body))
            reasons = []
            if missing_impl:
                reasons.append("实现文件缺失：" + "、".join(sorted(set(missing_impl))[:3]))
            if not has_test:
                reasons.append("没有任何测试/单测证据")
            if not reasons:
                continue
            stalls.append(Stall(
                stage="tdd", task=task.task_id, age_hours=age,
                what=f"计划项「{item.title}」标进行中但" + "；".join(reasons),
                next_step="补齐实现与对应测试并跑通，再更新计划项状态",
                needs="执行 AI（当前值班）" + ("；缺外部数据/权限时由用户提供" if missing_impl else ""),
                evidence=str(plan.name),
            ))
    return stalls


def rule_test_red(root: Path, active_days: float, stall_hours: float) -> list[Stall]:
    """最新一次测试结果是红的。"""
    candidates: list[Path] = []
    for directory in (root / "logs", root / ".work", root / ".claude" / "artifacts" / "verify"):
        if not directory.is_dir():
            continue
        for path in directory.rglob("*.log"):
            if TEST_LOG_RE.search(path.name):
                candidates.append(path)
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    cutoff = _now() - active_days * 86400
    for path in candidates[:12]:
        try:
            stat = path.stat()
            tail = path.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]
        except OSError:
            continue
        if stat.st_mtime < cutoff:
            break
        body = "\n".join(line for line in tail if line.strip())[-400:]
        if not RED_RE.search(body):
            continue
        age = (_now() - stat.st_mtime) / 3600
        if age < stall_hours:
            continue
        return [Stall(
            stage="tdd", task="(测试基线)", age_hours=age,
            what=f"最新测试日志 {path.name} 仍是红的",
            next_step="复现失败用例并修复；修不动就先隔离该用例并留证据",
            needs="执行 AI（当前值班）",
            evidence=str(path.relative_to(root)),
        )]
    return []


def git_ignored(root: Path, path: Path) -> bool:
    """生成产物常被 .git/info/exclude 排除，这类文件不该要求提交。"""
    try:
        rel = str(path.relative_to(root))
    except ValueError:
        return False
    proc = subprocess.run(
        ["git", "-C", str(root), "check-ignore", "-q", "--", rel],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return proc.returncode == 0


def rule_uncommitted(root: Path, tasks: list[Task], stall_hours: float) -> list[Stall]:
    """产物存在但长时间没有新提交。"""
    stalls: list[Stall] = []
    for task in tasks:
        newest = task.newest_artifact()
        if newest is None:
            continue
        ts, path = newest
        if git_ignored(root, path):
            continue
        committed = last_commit_ts(root, task.evidence_scope())
        if committed is not None and ts <= committed + 120:
            continue
        age = (_now() - ts) / 3600
        if age < stall_hours:
            continue
        stalls.append(Stall(
            stage="commit", task=task.task_id, age_hours=age,
            what=f"产物 {path.name} 已落盘但没有对应提交",
            next_step="把这次改动按语义拆成 feat/fix/docs 提交，并记录提交哈希",
            needs="用户：授权提交（项目规则：未经授权不提交）；执行 AI：整理提交内容",
            evidence=str(path.relative_to(root)) if str(path).startswith(str(root)) else str(path),
        ))
    return stalls


def rule_auto_commits(root: Path, stall_hours: float, log_limit: int = 200) -> list[Stall]:
    """Git 历史里自动备份提交混进了功能提交。"""
    out = git(root, "log", f"-{log_limit}", "--pretty=%h\x1f%ct\x1f%s")
    if not out:
        return []
    offenders: list[tuple[str, float, str, int]] = []
    checked = 0
    shown = 0
    for raw in out.splitlines():
        parts = raw.split("\x1f")
        if len(parts) < 3:
            continue
        sha, ts_text, subject = parts[0], parts[1], "\x1f".join(parts[2:])
        is_auto = bool(AUTO_COMMIT_RE.search(subject))
        if not is_auto and checked >= 40:
            continue
        if shown >= 60:
            break
        shown += 1
        files = git(root, "show", "--name-only", "--format=", sha)
        if files is None:
            continue
        changed = [f.strip() for f in files.splitlines() if f.strip()]
        if not is_auto:
            checked += 1
        code = [f for f in changed if f.startswith(CODE_PREFIXES)]
        junk = [f for f in changed if f.startswith(JUNK_PREFIXES)]
        mixed_auto = is_auto and code
        dirty_feature = (not is_auto) and junk and code
        if mixed_auto or dirty_feature:
            try:
                ts = float(ts_text)
            except ValueError:
                continue
            offenders.append((sha, ts, subject, len(code)))
    if not offenders:
        return []
    newest_sha, newest_ts, newest_subject, _ = max(offenders, key=lambda item: item[1])
    age = (_now() - newest_ts) / 3600
    if age > 24 * 45:
        return []  # 久远历史不再打扰
    return [Stall(
        stage="commit", task="(提交卫生)", age_hours=age,
        what=(
            f"最近 {log_limit} 条里有 {len(offenders)} 条自动/脏提交混入功能代码，"
            f"最新 {newest_sha}「{newest_subject}」"
        ),
        next_step="把混入的功能改动拆成语义化提交，并在本机 IDE/vault 插件关闭自动提交",
        needs="用户：在本机编辑器侧关闭 vault 自动提交；执行 AI：整理已混入的提交",
        evidence=newest_sha,
    )]


def rule_stage_gaps(
    root: Path, tasks: list[Task], stall_hours: float, gap_hours: float, active_days: float,
) -> list[Stall]:
    """某环节产物已就绪，但下一环节没有启动。"""
    stalls: list[Stall] = []
    fresh_cutoff = _now() - active_days * 86400
    for task in tasks:
        # 设计稿存在但计划没有启动（只看近期设计，且确实没有任何计划文件）
        for design in task.designs:
            if task.plans:
                continue
            try:
                design_ts = design.stat().st_mtime
            except OSError:
                continue
            if design_ts < fresh_cutoff:
                continue
            age = (_now() - design_ts) / 3600
            if age >= gap_hours:
                stalls.append(Stall(
                    stage="plan", task=task.task_id, age_hours=age,
                    what=f"设计稿 {design.name} 已落盘，但没有对应计划",
                    next_step="产出可判定步骤 + 每步验收证据的计划",
                    needs="执行 AI（当前值班）",
                    evidence=design.name,
                ))
        for plan in task.plans:
            items = parse_plan(plan)
            if not items or any(item.status != "done" for item in items):
                continue
            plan_ts = plan.stat().st_mtime
            committed = last_commit_ts(root, [plan])
            if committed is not None and committed >= plan_ts:
                continue
            age = (_now() - plan_ts) / 3600
            if age >= stall_hours:
                stalls.append(Stall(
                    stage="commit", task=task.task_id, age_hours=age,
                    what="计划项全部标完成，但没有对应提交",
                    next_step="核对 diff 后按语义提交，并在任务索引写提交哈希",
                    needs="用户：授权提交；执行 AI：核对并整理提交",
                    evidence=plan.name,
                ))
        for verify in task.verifies:
            try:
                text = verify.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if not re.search(r"(结论|状态|结果|TEST_STATUS)\s*[:：]?\s*(PASS|通过|passed)", text, re.I):
                continue
            verify_ts = verify.stat().st_mtime
            committed = last_commit_ts(root, task.evidence_scope())
            if committed is not None and committed >= verify_ts:
                continue
            age = (_now() - verify_ts) / 3600
            if age >= stall_hours:
                stalls.append(Stall(
                    stage="commit", task=task.task_id, age_hours=age,
                    what=f"验证已通过（{verify.name}），但改动没有提交",
                    next_step="提交并进入评审/收口环节",
                    needs="用户：授权提交；执行 AI：整理提交",
                    evidence=verify.name,
                ))
    return stalls


# ---------------------------------------------------------------- 入口

def inspect(root: Path, stall_hours: float, gap_hours: float, active_days: float) -> dict:
    if git(root, "rev-parse", "--show-toplevel") is None:
        raise RuntimeError(f"{root} 不是 Git 仓库，无法巡检")
    tasks = discover_tasks(root, active_days)
    stalls: list[Stall] = []
    for task in tasks:
        stalls += rule_plan_items(root, task, stall_hours)
    stalls += rule_test_red(root, active_days, stall_hours)
    stalls += rule_uncommitted(root, tasks, stall_hours)
    stalls += rule_auto_commits(root, stall_hours)
    stalls += rule_stage_gaps(root, tasks, stall_hours, gap_hours, active_days)
    order = {stage: index for index, stage in enumerate(STAGES)}
    stalls.sort(key=lambda item: (-item.age_hours, order.get(item.stage, 99)))
    index_lines = load_task_index(root)
    task_rows = []
    for task in tasks:
        stage = infer_stage(root, task, index_lines)
        task_rows.append({"task": task.task_id, "stage": stage,
                          "stage_cn": STAGE_CN.get(stage, "未开始")})
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "root": str(root),
        "thresholds": {
            "stall_hours": stall_hours,
            "stage_gap_hours": gap_hours,
            "active_days": active_days,
        },
        "active_tasks": task_rows,
        "stall_count": len(stalls),
        "stalls": [stall.as_dict() for stall in stalls],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="技术总监巡检：只读推断开发链路卡点")
    parser.add_argument("--root", default=str(ROOT), help="项目根目录（默认脚本所在仓库）")
    parser.add_argument("--stall-hours", type=float, default=12.0, help="判为卡住的小时阈值")
    parser.add_argument("--gap-hours", type=float, default=24.0, help="环节之间未启动的小时阈值")
    parser.add_argument("--active-days", type=float, default=7.0, help="只巡检近 N 天有动作的任务")
    parser.add_argument("--max-items", type=int, default=6, help="最多输出的卡点条数")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--verbose", action="store_true", help="无卡点也输出一行")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    try:
        report = inspect(root, args.stall_hours, args.gap_hours, args.active_days)
    except RuntimeError as exc:
        print(f"巡检无法执行：{exc}", flush=True)
        return 2

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1 if report["stall_count"] else 0

    stalls = report["stalls"]
    if not stalls:
        if args.verbose:
            print(
                f"无卡点（扫描 {len(report['active_tasks'])} 个活跃任务，"
                f"阈值 {args.stall_hours:g}h/{args.gap_hours:g}h）",
                flush=True,
            )
        return 0

    shown = stalls[: max(1, args.max_items)]
    print(
        f"技术总监巡检：{report['stall_count']} 处卡点（扫描 {len(report['active_tasks'])} 个活跃任务，"
        f"阈值 {args.stall_hours:g}h/{args.gap_hours:g}h，{report['generated_at']}）",
        flush=True,
    )
    for index, stall in enumerate(shown, start=1):
        print(f"{index}. {stall['stage_cn']}｜{stall['task']}｜卡了 {stall['age_text']}｜"
              f"{stall['what']}｜下一步：{stall['next_step']}｜需要：{stall['needs']}", flush=True)
    if len(stalls) > len(shown):
        print(f"…… 另有 {len(stalls) - len(shown)} 条同类卡点，用 --max-items 展开", flush=True)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
