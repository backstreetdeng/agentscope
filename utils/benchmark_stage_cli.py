"""竞品对标阶段入口：按阶段读取断点产物，缺上游直接报错，不隐式重算。

用法示例：
    python -m utils.benchmark_stage_cli status --run <run_id>
    python -m utils.benchmark_stage_cli run --run <run_id> --stage report:02-结论先行 --then assemble,validate
    python -m utils.benchmark_stage_cli run --run <run_id> --stage board:price
    python -m utils.benchmark_stage_cli run --run <run_id> --from s5
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

RUNS_DIR = ROOT / "runtime" / "skill-runs"
STAGE_ORDER = ("s1", "s2", "s3", "s4", "s5", "s6", "s7", "s8", "s9")
BOARD_KEYS = ("price", "size", "powertrain", "adas", "chassis", "cockpit")
# 成本口径与 harness 一致：¥25/M token。
COST_PER_TOKEN = 25.0 / 1_000_000


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16] if path.is_file() else ""


class StageRun:
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir
        self.outputs = run_dir / "outputs"
        self.working = run_dir / "working"
        self.state_path = run_dir / "stage-state.json"
        self.state = _load_json(self.state_path) if self.state_path.is_file() else {"stages": {}}
        self.state.setdefault("stages", {})

    def record(self, stage: str, *, status: str, started: float, artifacts: list[Path],
               tokens_in: int = 0, tokens_out: int = 0, tool_calls: int = 0,
               model_calls: int | None = None, key: str = "", error: str = "") -> dict[str, Any]:
        entries = [str(item.relative_to(self.run_dir)) for item in artifacts if item.exists()]
        entry = {
            "status": status,
            "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "model_calls": (model_calls if model_calls is not None
                            else (1 if tokens_in or tokens_out else 0)),
            "input_tokens": tokens_in,
            "output_tokens": tokens_out,
            "total_tokens": tokens_in + tokens_out,
            "cost_cny": round((tokens_in + tokens_out) * COST_PER_TOKEN, 4),
            "tool_calls": tool_calls,
            "artifacts": entries,
            "key": key,
            "error": error,
        }
        self.state["stages"][stage] = entry
        _write_json(self.state_path, self.state)
        # job manifest 同步阶段成本，供 job-final 直接查询。
        manifest = self.run_dir / "state.json"
        if manifest.is_file():
            try:
                data = _load_json(manifest)
                data["stages"] = self.state["stages"]
                _write_json(manifest, data)
            except (OSError, ValueError, TypeError):
                pass
        return entry

    def require(self, *relatives: str) -> None:
        missing = [rel for rel in relatives if not (self.run_dir / rel).is_file()]
        if missing:
            raise SystemExit(
                f"缺上游产物：{'、'.join(missing)}。请先跑对应阶段；本命令不会隐式重算上游。"
            )


def _config() -> dict[str, Any]:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env", override=True)
    return _load_json(ROOT / "model_config" / "config.json")


def _request_data(run: StageRun) -> dict[str, Any]:
    for name in ("request.json", "state.json",
                 "inputs/request.json", "inputs/state.json"):
        path = run.run_dir / name
        if not path.is_file():
            continue
        try:
            return _load_json(path)
        except (OSError, ValueError):
            continue
    return {}


def _question(run: StageRun) -> str:
    data = _request_data(run)
    text = str(data.get("question") or (data.get("request") or {}).get("question") or "")
    if text:
        return text
    raise SystemExit("缺题面：run 目录下 request.json/state.json 没有 question。")


def _parse_stage(run: StageRun, _: dict[str, Any]) -> list[Path]:
    data = _request_data(run)
    target = str(data.get("target") or "").strip()
    competitors = [str(item).strip() for item in (data.get("competitors") or [])
                   if str(item).strip()]
    out = run.outputs / "scope.json"
    if target:
        # 回放：request.json 已带解析结果，直接复用，不再调用模型重算。
        _write_json(out, {"target": target, "competitors": competitors,
                          "scope_notes": [], "source": "request.json"})
        return [out]
    from utils.benchmark_evidence import extract_scope

    target, competitors, notes = asyncio.run(extract_scope(_config(), _question(run)))
    _write_json(out, {"target": target, "competitors": competitors, "scope_notes": notes})
    return [out]


def _plan_stage(run: StageRun, _: dict[str, Any]) -> list[Path]:
    from utils.benchmark_board_plan import infer_board_applicability

    applicability = infer_board_applicability(_question(run))
    out = run.outputs / "boards.json"
    _write_json(out, applicability)
    return [out]


def _freeze_stage(run: StageRun, _: dict[str, Any]) -> list[Path]:
    plan = run.outputs / "benchmark-plan-frozen.json"
    run.require("outputs/benchmark-plan-frozen.json")
    data = _load_json(plan)
    if not (data.get("audit") or {}).get("passed", True):
        raise SystemExit("冻结计划未通过审核，拒绝继续。")
    return [plan]


def _board_stage(run: StageRun, key: str, config: dict[str, Any] | None = None) -> list[Path]:
    """单板块真实执行：只装配该板块的规划、工具、ReAct 决策与复盘。

    产物写 outputs/board-runs/<key>/，再按板块替换回主 dag，其它板块节点保持不变。
    """
    run.require("outputs/benchmark-dag.json")
    from agents.benchmark_agent import build_benchmark_dag_tools
    from utils.benchmark_evidence import run_benchmark_evidence
    from utils.benchmark_validation import _merge_dag_evidence
    from utils.harness import RunHarness, set_active_harness

    config = config if config is not None else _config()
    question = _question(run)
    budget = int((config.get("benchmark_board") or {}).get("token_budget") or 150_000)
    board_dir = run.outputs / "board-runs" / key
    board_dir.mkdir(parents=True, exist_ok=True)
    tools = build_benchmark_dag_tools(knowledge_trace_path=str(run.outputs))
    harness = RunHarness(f"{run.run_dir.name}-board-{key}", "competitor_benchmark")
    set_active_harness(harness)
    failure = ""
    try:
        result = asyncio.run(run_benchmark_evidence(
            config=config, question=question, tools=tools, run_id=run.run_dir.name,
            path=board_dir / "benchmark-dag.json",
            max_seconds=240, max_nodes=16, max_waves=3,
            react_boards={key}, board_filter={key}, token_budget=budget,
        ))
    except RuntimeError as exc:
        if "token budget" not in str(exc):
            raise
        # 预算在节点执行中触发：保留主 dag 与矩阵原样，只记录本板块失败原因。
        failure = str(exc)
        result = {"evidence": [], "evidence_gaps": [failure]}
    summary = harness.summary([])
    usage = result.get("token_usage") or {}
    def _pick(name: str) -> int:
        return int(usage.get(name) or summary.get(name) or 0)
    input_tokens = _pick("input_tokens")
    output_tokens = _pick("output_tokens")
    tokens_total = _pick("total_tokens")
    model_calls = _pick("model_calls")
    dag_path = board_dir / "benchmark-dag.json"
    board_dag = _load_json(dag_path) if dag_path.is_file() else {"nodes": []}
    board_nodes = [node for node in board_dag.get("nodes") or []
                   if isinstance(node, dict) and str(node.get("board")) == key]
    tool_calls = sum(
        len(node.get("calls") or []) if isinstance(node.get("calls"), list)
        else int(node.get("calls") or 0)
        for node in board_nodes
    )
    gaps = [str(item) for item in (result.get("evidence_gaps") or [])]
    budget_stopped = any("token budget" in item for item in gaps)
    if not failure and tokens_total <= budget:
        main_dag = _load_json(run.outputs / "benchmark-dag.json")
        kept = [node for node in main_dag.get("nodes") or []
                if isinstance(node, dict) and str(node.get("board")) != key]
        main_dag["nodes"] = kept + board_nodes
        _write_json(run.outputs / "benchmark-dag.json", main_dag)
        matrix_path = run.outputs / "benchmark-matrix.json"
        if matrix_path.is_file():
            matrix = _load_json(matrix_path)
            _merge_dag_evidence(matrix, run.outputs)
            _write_json(matrix_path, matrix)
    budget_exceeded = bool(failure) or tokens_total > budget or budget_stopped
    out = run.outputs / f"stage-board-{key}.json"
    _write_json(out, {
        "board": key,
        "mode": "live",
        "nodes": len(board_nodes),
        "failed": sum(1 for node in board_nodes if str(node.get("status")) == "failed"),
        "elapsed_ms": int(summary.get("elapsed_ms") or 0),
        "model_calls": model_calls,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": tokens_total,
        "cost_cny": round(tokens_total * COST_PER_TOKEN, 4),
        "tool_calls": tool_calls,
        "token_budget": budget,
        "budget_exceeded": budget_exceeded,
        "other_boards_touched": [],
        "evidence": len(result.get("evidence") or []),
        "gaps": (result.get("evidence_gaps") or [])[:10],
        "error": failure,
        "dag_path": str(dag_path.relative_to(run.run_dir)),
    })
    run.state.setdefault("_tokens", {})[key] = {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "model_calls": model_calls,
        "tool_calls": tool_calls,
    }
    _write_json(run.state_path, run.state)
    if budget_exceeded:
        raise SystemExit(
            f"板块 {key} 触发 token 上限（{tokens_total}）。"
            + (f"原因：{failure}" if failure else ""))
    return [out]


def _evidence_stage(run: StageRun, _: dict[str, Any]) -> list[Path]:
    run.require("outputs/benchmark-dag.json", "outputs/benchmark-matrix.json")
    from utils.benchmark_validation import _merge_dag_evidence

    matrix = _load_json(run.outputs / "benchmark-matrix.json")
    _merge_dag_evidence(matrix, run.outputs)
    out = run.outputs / "benchmark-matrix.json"
    _write_json(out, matrix)
    return [out]


def _matrix_stage(run: StageRun, _: dict[str, Any]) -> list[Path]:
    run.require("outputs/benchmark-matrix.json")
    import app

    matrix = _load_json(run.outputs / "benchmark-matrix.json")
    dag = _load_json(run.outputs / "benchmark-dag.json") if (run.outputs / "benchmark-dag.json").is_file() else {}
    failed = {str(node.get("id")) for node in dag.get("nodes") or []
              if isinstance(node, dict) and str(node.get("status")) == "failed"}
    app._normalize_matrix_cells(matrix, failed)
    app._backfill_missing_contract_fields(matrix)
    errors = app._prewrite_matrix_errors(matrix)
    out = run.outputs / "benchmark-matrix.json"
    _write_json(out, matrix)
    if errors:
        raise SystemExit("矩阵写入前校验失败：" + "；".join(errors[:6]))
    return [out]


async def _write_chapter(run: StageRun, part: str, config: dict[str, Any]) -> Path:
    from utils import benchmark_chapter_writer as writer

    run.require("outputs/benchmark-matrix.json", "outputs/benchmark-dag.json")
    spec = next((item for item in writer.CHAPTER_SPECS if item["part"] == part), None)
    if spec is None:
        raise SystemExit(f"未知章节：{part}；可选：{'、'.join(item['part'] for item in writer.CHAPTER_SPECS)}")
    matrix = _load_json(run.outputs / "benchmark-matrix.json")
    dag = _load_json(run.outputs / "benchmark-dag.json")
    from utils.harness import RunHarness, set_active_harness

    harness = RunHarness(f"{run.run_dir.name}-{part}", "competitor_benchmark")
    set_active_harness(harness)
    shared = writer.build_shared_digest(matrix, dag, _question(run))
    result = await writer._write_one(
        spec, config=config, shared=shared, matrix=matrix,
        parts_dir=run.working / "report-parts",
        deadline=time.monotonic() + 150,
    )
    body = result.get("text") if result.get("ok") else writer._fallback_part(
        spec, matrix, str(result.get("reason") or "失败"))
    out = run.working / "report-parts" / f"{part}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(str(body).strip() + "\n", encoding="utf-8")
    run.state.setdefault("_tokens", {})[part] = {
        "input_tokens": result.get("input_tokens", 0),
        "output_tokens": result.get("output_tokens", 0),
        "attempts": result.get("attempts", 0),
    }
    _write_json(run.state_path, run.state)
    if not result.get("ok"):
        raise SystemExit(f"章节 {part} 失败：{result.get('reason')}")
    return out


def _assemble_stage(run: StageRun, _: dict[str, Any]) -> list[Path]:
    from utils.report_parts import assemble_parts

    parts = run.working / "report-parts"
    if not parts.is_dir() or not list(parts.glob("*.md")):
        raise SystemExit("缺分章稿：working/report-parts 为空。")
    result = assemble_parts(run.run_dir, "outputs/benchmark-report.md")
    if not result.get("passed"):
        raise SystemExit("装配失败：" + "；".join(result.get("failures") or []))
    return [run.outputs / "benchmark-report.md"]


def _validate_stage(run: StageRun, _: dict[str, Any]) -> list[Path]:
    from utils.benchmark_report_harness import evaluate_report_draft
    from utils.benchmark_validation import validate_matrix

    run.require("outputs/benchmark-report.md", "outputs/benchmark-matrix.json")
    matrix = _load_json(run.outputs / "benchmark-matrix.json")
    text = (run.outputs / "benchmark-report.md").read_text(encoding="utf-8")
    draft = evaluate_report_draft(text, matrix)
    matrix_issues = validate_matrix(matrix)
    out = run.outputs / "stage-validation.json"
    _write_json(out, {
        "report_passed": draft.get("passed"),
        "report_problems": draft.get("problems"),
        "conclusions_checked": (draft.get("conclusions") or {}).get("checked"),
        "matrix_issues": matrix_issues[:20],
    })
    if not draft.get("passed") or matrix_issues:
        raise SystemExit("验收未通过，详见 outputs/stage-validation.json")
    return [out]


def execute(run: StageRun, stage: str, config: dict[str, Any]) -> list[Path]:
    if stage == "parse":
        return _parse_stage(run, config)
    if stage == "plan":
        return _plan_stage(run, config)
    if stage == "freeze":
        return _freeze_stage(run, config)
    if stage.startswith("board:"):
        return _board_stage(run, stage.split(":", 1)[1], config)
    if stage == "evidence":
        return _evidence_stage(run, config)
    if stage == "matrix":
        return _matrix_stage(run, config)
    if stage == "assemble":
        return _assemble_stage(run, config)
    if stage == "validate":
        return _validate_stage(run, config)
    if stage.startswith("report:"):
        part = stage.split(":", 1)[1]
        return [asyncio.run(_write_chapter(run, part, config))]
    raise SystemExit(f"未知阶段：{stage}")


def _stage_id(stage: str) -> str:
    if stage in ("parse",):
        return "s1"
    if stage == "plan":
        return "s2"
    if stage == "freeze":
        return "s3"
    if stage.startswith("board:"):
        return "s4"
    if stage == "evidence":
        return "s5"
    if stage == "matrix":
        return "s6"
    if stage.startswith("report:"):
        return "s7"
    if stage == "assemble":
        return "s8"
    if stage == "validate":
        return "s9"
    return "s0"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="竞品对标阶段入口")
    sub = parser.add_subparsers(dest="command", required=True)
    status = sub.add_parser("status")
    status.add_argument("--run", required=True)
    run_p = sub.add_parser("run")
    run_p.add_argument("--run", required=True)
    run_p.add_argument("--stage", default="")
    run_p.add_argument("--from", dest="from_stage", default="")
    run_p.add_argument("--then", default="")
    run_p.add_argument("--token-budget", type=int, default=0)
    args = parser.parse_args(argv)

    run = StageRun(RUNS_DIR / args.run)
    if not run.run_dir.is_dir():
        raise SystemExit(f"run 不存在：{run.run_dir}")
    if args.command == "status":
        print(json.dumps(run.state.get("stages") or {}, ensure_ascii=False, indent=2))
        return 0

    config = _config()
    if args.token_budget > 0:
        config.setdefault("benchmark_board", {})["token_budget"] = args.token_budget
    stages: list[str] = []
    if args.from_stage:
        start = args.from_stage if args.from_stage.startswith("s") else f"s{args.from_stage}"
        if start not in STAGE_ORDER:
            raise SystemExit(f"未知阶段编号：{args.from_stage}")
        for code in STAGE_ORDER[STAGE_ORDER.index(start):]:
            stages.extend({
                "s1": ["parse"], "s2": ["plan"], "s3": ["freeze"],
                "s4": [f"board:{key}" for key in BOARD_KEYS],
                "s5": ["evidence"], "s6": ["matrix"],
                "s7": ["report:02-结论先行", "report:07-核心判定矩阵", "report:05-分维度判读",
                       "report:09-证据索引", "report:01-摘要", "report:10-数据缺口",
                       "report:04-数据与口径", "report:03-目标与竞品池", "report:06-档位判断"],
                "s8": ["assemble"], "s9": ["validate"],
            }[code])
    elif args.stage:
        stages = [args.stage]
        if args.then:
            stages.extend(item.strip() for item in args.then.split(",") if item.strip())
    else:
        raise SystemExit("需要 --stage 或 --from")

    for stage in stages:
        started = time.monotonic()
        stage_id = _stage_id(stage)
        try:
            artifacts = execute(run, stage, config)
        except SystemExit as exc:
            run.record(stage, status="failed", started=started, artifacts=[],
                       error=str(exc) or "缺上游或校验失败")
            raise
        tokens = (run.state.get("_tokens") or {}).get(stage.split(":", 1)[-1], {})
        entry = run.record(
            stage, status="completed", started=started, artifacts=artifacts,
            tokens_in=int(tokens.get("input_tokens") or 0),
            tokens_out=int(tokens.get("output_tokens") or 0),
            model_calls=tokens.get("model_calls"),
            tool_calls=int(tokens.get("tool_calls") or 0),
            key=_sha(artifacts[0]) if artifacts else "",
        )
        print(json.dumps({"stage": stage, "id": stage_id, **entry}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
