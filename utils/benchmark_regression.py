"""固定回归集与离线执行器（Harness P2-T1）。

一套已落盘 fixture run 目录 → 逐例重放 → 记分板，供跨版本比对（P2-T2）与合并前
门禁（P2-T3）消费。纯离线：不调模型、不联网、不写库。

约束：
- 回归集是冻结文件，结构非法直接抛 ``RegressionSetError``，不返回兜底集合；
- 记分板只读 run 目录里已落盘的产物，不重算判定、不改门禁阈值；
- 每例输出目录名必须与 case id 相同：离线报告首行与「非空白」自引用行会回显
  运行目录名，换名会造成 6–7 字的假回归（2026-12-14 实测）。
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SET_VERSION = "benchmark-regression-set@1"
SET_RELATIVE = Path("tests/fixtures/benchmark_regression/delivery-set.json")
RESULT_FILENAME = "regression-result.json"
OFFLINE_RUNNER = Path("scripts/run_benchmark_offline.py")
ARTIFACTS = (
    "REPORT-LINES.json",
    "stage-validation.json",
    "md-html-number-diff.json",
    "milestone-m1.json",
    "lead-matrix.json",
    "dimension-map.json",
)


class RegressionSetError(ValueError):
    """回归集文件缺失、结构非法或 case 定义不完整。"""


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


def load_set(path: Path | str | None = None) -> dict[str, Any]:
    """读取并校验回归集；默认读项目内冻结文件。"""
    target = Path(path) if path else PROJECT_ROOT / SET_RELATIVE
    if not target.is_file():
        raise RegressionSetError(f"回归集文件不存在：{target}")
    try:
        data = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise RegressionSetError(f"回归集不是合法 JSON：{target}（{exc}）") from exc
    if not isinstance(data, dict):
        raise RegressionSetError("回归集根节点必须是对象")
    version = str(data.get("schema_version") or "")
    if version != SET_VERSION:
        raise RegressionSetError(f"未知回归集版本：{version or '(空)'}，期望 {SET_VERSION}")
    cases = data.get("cases")
    if not isinstance(cases, list) or not cases:
        raise RegressionSetError("回归集必须至少包含一个 case")
    seen: set[str] = set()
    for index, case in enumerate(cases):
        if not isinstance(case, dict):
            raise RegressionSetError(f"case[{index}] 必须是对象")
        case_id = str(case.get("id") or "").strip()
        if not case_id:
            raise RegressionSetError(f"case[{index}] 缺 id")
        if case_id in seen:
            raise RegressionSetError(f"case id 重复：{case_id}")
        seen.add(case_id)
        if not str(case.get("fixtures") or "").strip():
            raise RegressionSetError(f"{case_id} 缺 fixtures")
    data["set_path"] = str(target)
    return data


def _count(value: Any) -> int:
    return len(value) if isinstance(value, list) else 0


def collect_scorecard(run_dir: Path | str) -> dict[str, Any]:
    """从 run 目录产物汇总记分板；缺产物按 0/False 记，并列出缺失项。"""
    root = Path(run_dir)
    artifacts = {name: _read_json(root / name) for name in ARTIFACTS}
    missing = [name for name in ARTIFACTS if not (root / name).is_file()]
    lines = artifacts["REPORT-LINES.json"]
    stage = artifacts["stage-validation.json"]
    diff = artifacts["md-html-number-diff.json"]
    milestone = artifacts["milestone-m1.json"]
    lead = artifacts["lead-matrix.json"]
    dimension = artifacts["dimension-map.json"]

    judgments = lines.get("judgments") if isinstance(lines.get("judgments"), dict) else {}
    sources = lines.get("sources") if isinstance(lines.get("sources"), dict) else {}
    figures = lines.get("figures") if isinstance(lines.get("figures"), dict) else {}
    chars = lines.get("chars") if isinstance(lines.get("chars"), dict) else {}
    gate = milestone.get("delivery_gate") if isinstance(milestone.get("delivery_gate"), dict) else {}
    checks = milestone.get("checks") if isinstance(milestone.get("checks"), list) else []

    return {
        "milestone_passed": bool(milestone.get("milestone_passed")),
        "milestone_check_count": len(checks),
        "coverage": {
            "judgments": int(judgments.get("qualified") or 0),
            "sources": int(sources.get("qualified") or 0),
            "figures": max(int(figures.get("html_figures") or 0), int(figures.get("md_images") or 0)),
            "nonspace": int(chars.get("nonspace") or 0),
            "verdict_rows": int(judgments.get("verdict_rows") or 0),
            "traceable_judgments": int(lead.get("traceable_lead_or_lag") or 0),
            "dimensions": int(dimension.get("dimension_count") or 0),
        },
        "blocked": {
            "matrix_issues": _count(stage.get("matrix_issues")),
            "judgment_gates": _count(stage.get("judgment_gates")),
            "report_problems": _count(stage.get("report_problems")),
            "missing_sections": _count(stage.get("missing_sections")),
        },
        "quality": {
            "report_passed": bool(stage.get("report_passed")),
            "md_html_identical": bool(diff.get("passed")) and not diff.get("md_only")
            and not diff.get("html_only"),
            "delivery_gate_passed": bool(gate.get("passed")),
        },
        "cost": {"tokens": 0, "cny": 0.0, "source": "offline"},
        "missing_artifacts": missing,
    }


def run_case(case: dict[str, Any], out_dir: Path, *, timeout: int = 900) -> int:
    """重放一个 case：调用离线运行器，输出目录名必须等于 case id。"""
    fixtures = PROJECT_ROOT / str(case["fixtures"])
    if not fixtures.is_dir():
        raise RegressionSetError(f"fixtures 不存在：{fixtures}")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [sys.executable, "-B", str(OFFLINE_RUNNER),
         "--fixtures", str(fixtures), "--out", str(out_dir), "--assert-milestone"],
        cwd=str(PROJECT_ROOT), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout, check=False,
    )
    (out_dir / "replay-stdout.txt").write_text(
        (proc.stdout or "") + ("\n[stderr]\n" + proc.stderr if proc.stderr else ""),
        encoding="utf-8")
    return proc.returncode


def run_set(
    data: dict[str, Any],
    out_root: Path | str,
    *,
    runner: Callable[[dict[str, Any], Path], int] | None = None,
) -> dict[str, Any]:
    """逐例重放并落 ``regression-result.json``；任一律非 0 即整体未通过。"""
    root = Path(out_root)
    root.mkdir(parents=True, exist_ok=True)
    call = runner or run_case
    items: list[dict[str, Any]] = []
    for case in data["cases"]:
        out_dir = root / str(case["id"])
        started = time.perf_counter()
        exit_code = call(case, out_dir)
        elapsed = round(time.perf_counter() - started, 2)
        scorecard = collect_scorecard(out_dir)
        items.append({
            "id": str(case["id"]),
            "task": str(case.get("task") or ""),
            "fixtures": str(case["fixtures"]),
            "out_dir": str(out_dir),
            "exit_code": int(exit_code),
            "elapsed_seconds": elapsed,
            **scorecard,
        })
    payload = {
        "schema_version": SET_VERSION,
        "generated_at": _now(),
        "set_version": str(data.get("schema_version") or ""),
        "set_path": str(data.get("set_path") or ""),
        "out_root": str(root),
        "case_count": len(items),
        "passed": all(item["exit_code"] == 0 for item in items),
        "cases": items,
    }
    (root / RESULT_FILENAME).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


QUALITY_KEYS = ("report_passed", "md_html_identical", "delivery_gate_passed")
# 单例离线重放耗时只作提示、不判定；实测约 10s，取 6 倍余量。
ELAPSED_WARN_SECONDS = 60.0

# 改动路径 → 必跑用例。命中顺序从上到下，"default" 兜底为全量（不认识就保守跑）。
# 规则只表达「哪些改动可能影响判定/装配链」，不替代单元测试。
TRIGGER_RULES: tuple[dict[str, Any], ...] = (
    {
        "name": "forecast-engine:skip",
        "prefixes": ("forecast-engine/",),
        "cases": "none",
        "why": "预测引擎独立线，不走竞品判定/装配链",
    },
    {
        "name": "docs:skip",
        "prefixes": ("docs/", "outputs/", "temp/", "backup/", "runtime/"),
        "suffixes": (".md",),
        "cases": "none",
        "why": "文档与产物不改变判定结果",
    },
    {
        "name": "other-taskline:skip",
        "prefixes": ("utils/model_", "utils/research_"),
        "files": ("utils/config.py",),
        "cases": "none",
        "why": "模型路由与深度研报线，不在竞品判定链上",
    },
    {
        "name": "regression-fixtures:all",
        "prefixes": ("tests/fixtures/benchmark_regression/",),
        "cases": "all",
        "why": "回归集与基线自身改动必须全量重跑，防止基线被改松",
    },
    {
        "name": "unit-tests:skip",
        "prefixes": ("tests/",),
        "cases": "none",
        "why": "单测自带执行入口，不重复跑离线重放",
    },
    {
        "name": "benchmark-chain:all",
        "prefixes": ("utils/benchmark_", "utils/same_source_report.py",
                     "scripts/build_", "scripts/count_delivery_lines.py",
                     "scripts/check_delivery_lines.py", "scripts/run_benchmark_offline.py"),
        "files": ("app.py",),
        "cases": "all",
        "why": "判定表/报告/门禁/矩阵任一环节改动都影响交付链",
    },
    {
        "name": "skills:all",
        "prefixes": ("skills/", "skill_runtime/"),
        "cases": "all",
        "why": "Skill 运行时改变阶段产物",
    },
)
DEFAULT_RULE = {"name": "default:unknown->all", "cases": "all", "why": "不认识就保守全量"}


def _normalize_path(path: str) -> str:
    return str(path or "").replace("\\", "/").strip()


def _match_rule(path: str) -> dict[str, Any]:
    for rule in TRIGGER_RULES:
        if path in (rule.get("files") or ()):
            return rule
        if any(path.startswith(prefix) for prefix in rule.get("prefixes") or ()):
            return rule
        if any(path.endswith(suffix) for suffix in rule.get("suffixes") or ()):
            return rule
    return DEFAULT_RULE


def select_cases(changed_files: list[str], data: dict[str, Any]) -> dict[str, Any]:
    """按改动路径选必跑用例；空输入=全量，未知路径=全量。"""
    all_ids = [str(case["id"]) for case in data.get("cases") or []]
    paths = [item for item in (_normalize_path(raw) for raw in changed_files or []) if item]
    if not paths:
        return {"case_ids": all_ids, "matched_rules": [], "skipped_paths": [],
                "reason": "未提供改动路径，按全量回归执行"}
    matched_ids: set[str] = set()
    rules_hit: list[str] = []
    skipped: list[str] = []
    for path in paths:
        rule = _match_rule(path)
        name = str(rule["name"])
        if name not in rules_hit:
            rules_hit.append(name)
        if rule["cases"] == "all":
            matched_ids.update(all_ids)
        else:
            skipped.append(path)
    selected = [case_id for case_id in all_ids if case_id in matched_ids]
    reason = "文档/其它任务线改动，本次无需回归" if not selected else (
        f"命中 {len(rules_hit)} 条规则，运行 {len(selected)}/{len(all_ids)} 例")
    return {"case_ids": selected, "matched_rules": rules_hit,
            "skipped_paths": skipped, "reason": reason}


def git_changed_files(project_root: Path | None = None, *, ref: str = "HEAD") -> list[str]:
    """取相对 ``ref`` 的已跟踪改动路径；git 不可用返回空列表（调用方按全量处理）。"""
    root = Path(project_root) if project_root else PROJECT_ROOT
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "diff", "--name-only", ref],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def compare_result_to_baseline(result: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """把一次结果记分板与冻结基线逐项比对，返回回归项与改进项。

    相等判据：覆盖率与阻断项逐项严格相等（阻断项减少也报——可能是门禁没跑，
    需人工确认后重冻结）；质量三项只许不降；耗时只记录；成本离线恒 0。
    """
    baseline = {str(case["id"]): case for case in data.get("cases") or []}
    results = {str(item["id"]): item for item in result.get("cases") or []}
    regressions: list[dict[str, Any]] = []
    improvements: list[dict[str, Any]] = []
    cases: list[dict[str, Any]] = []

    for case_id, case in baseline.items():
        expected = case.get("expected") or {}
        item = results.get(case_id)
        if item is None:
            regressions.append({"case": case_id, "field": "case.missing",
                                "expected": "present", "actual": "missing"})
            cases.append({"id": case_id, "missing": True, "elapsed_seconds": 0.0,
                          "elapsed_warning": False})
            continue
        for field in ("exit_code", "milestone_passed"):
            expected_value = expected.get(field)
            actual_value = item.get(field)
            if expected_value is not None and actual_value != expected_value:
                regressions.append({"case": case_id, "field": field,
                                    "expected": expected_value, "actual": actual_value})
        for group in ("coverage", "blocked"):
            for key, expected_value in (expected.get(group) or {}).items():
                actual_value = (item.get(group) or {}).get(key)
                if actual_value != expected_value:
                    regressions.append({"case": case_id, "field": f"{group}.{key}",
                                        "expected": expected_value, "actual": actual_value})
        for key in QUALITY_KEYS:
            expected_value = bool((expected.get("quality") or {}).get(key))
            actual_value = bool((item.get("quality") or {}).get(key))
            if expected_value and not actual_value:
                regressions.append({"case": case_id, "field": f"quality.{key}",
                                    "expected": expected_value, "actual": actual_value})
            elif actual_value and not expected_value:
                improvements.append({"case": case_id, "field": f"quality.{key}",
                                     "expected": expected_value, "actual": actual_value})
        expected_tokens = int((expected.get("cost") or {}).get("tokens") or 0)
        actual_tokens = int((item.get("cost") or {}).get("tokens") or 0)
        if actual_tokens != expected_tokens:
            regressions.append({"case": case_id, "field": "cost.tokens",
                                "expected": expected_tokens, "actual": actual_tokens})
        elapsed = float(item.get("elapsed_seconds") or 0.0)
        cases.append({"id": case_id, "missing": False, "elapsed_seconds": elapsed,
                      "elapsed_warning": elapsed > ELAPSED_WARN_SECONDS})

    return {
        "schema_version": SET_VERSION,
        "compared_at": _now(),
        "passed": not regressions,
        "case_count": len(baseline),
        "regressions": regressions,
        "improvements": improvements,
        "unexpected_cases": sorted(set(results) - set(baseline)),
        "cases": cases,
    }


def build_set_from_result(result: dict[str, Any]) -> dict[str, Any]:
    """把一次运行结果转成冻结回归集（只保留判据字段，不含耗时/输出路径）。"""
    cases = []
    for item in result.get("cases") or []:
        cases.append({
            "id": str(item["id"]),
            "task": str(item.get("task") or ""),
            "fixtures": str(item["fixtures"]),
            "expected": {
                "exit_code": int(item["exit_code"]),
                "milestone_passed": bool(item.get("milestone_passed")),
                "coverage": dict(item.get("coverage") or {}),
                "blocked": dict(item.get("blocked") or {}),
                "quality": dict(item.get("quality") or {}),
            },
        })
    return {
        "schema_version": SET_VERSION,
        "description": (
            "竞品对标离线回归集（P2-T1 冻结）：4 例判定/装配链重放。"
            "期望值来自 2026-12-14 HEAD 实跑；输出目录名须等于 case id，"
            "否则报告首行回显的目录名会造成非空白字数假回归。"
        ),
        "frozen_at": _now(),
        "cases": cases,
    }


def freeze_set(result: dict[str, Any], path: Path | str | None = None) -> Path:
    """用一次运行结果重写冻结回归集文件（重冻结必须留说明）。"""
    target = Path(path) if path else PROJECT_ROOT / SET_RELATIVE
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = build_set_from_result(result)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return target
