"""收口长时间停留在 running 的 skill run-state。

只做一件事：把满足「status=running 且超过 --min-idle-minutes 无更新」的
run-state 标为 failed，写 error=orphan_recovered、恢复时间与原因。
不删除任何文件，不修改其它状态，不改动日志/产物。

用法：
    ..\\Scripts\\python.exe -B ops/recover_orphan_benchmark_runs.py --dry-run
    ..\\Scripts\\python.exe -B ops/recover_orphan_benchmark_runs.py --apply
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
RUNS_DIR = ROOT / "runtime" / "skill-runs"


def _iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _parse_time(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.astimezone()


def _last_seen(path: Path, state: dict[str, Any]) -> datetime | None:
    times = [
        _parse_time(state.get("updated_at")),
        _parse_time(state.get("created_at")),
    ]
    times = [item for item in times if item is not None]
    try:
        times.append(datetime.fromtimestamp(path.stat().st_mtime).astimezone())
    except OSError:
        pass
    return max(times) if times else None


def _source(state: dict[str, Any], run_id: str) -> str:
    skill = str(state.get("skill_name") or state.get("skill_id") or "").strip()
    if skill:
        return skill
    parts = run_id.split("-")
    return parts[0] if parts else "unknown"


def scan(min_idle_minutes: int) -> list[dict[str, Any]]:
    now = datetime.now().astimezone()
    rows: list[dict[str, Any]] = []
    for path in sorted(RUNS_DIR.glob("*/run-state.json")):
        try:
            state = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(state, dict) or state.get("status") != "running":
            continue
        seen = _last_seen(path, state)
        if seen is None:
            continue
        idle_minutes = (now - seen).total_seconds() / 60
        if idle_minutes < min_idle_minutes:
            continue
        rows.append({
            "run_id": path.parent.name,
            "path": path,
            "state": state,
            "created_at": str(state.get("created_at") or ""),
            "updated_at": str(state.get("updated_at") or ""),
            "last_seen": seen.isoformat(timespec="seconds"),
            "idle_minutes": round(idle_minutes, 1),
            "source": _source(state, path.parent.name),
        })
    return rows


def recover(row: dict[str, Any]) -> None:
    state = row["state"]
    now = _iso_now()
    reason = (
        f"run-state 停留在 running 且 {row['idle_minutes'] / 60:.1f} 小时无更新；"
        "无活跃 stage-state 心跳，判定为孤儿运行"
    )
    state["previous_status"] = "running"
    state["status"] = "failed"
    state["error"] = "orphan_recovered"
    state["orphan_recovered_at"] = now
    state["orphan_reason"] = reason
    state["orphan_last_seen_at"] = row["last_seen"]
    machine = state.get("state_machine")
    if isinstance(machine, dict):
        machine["state"] = "failed"
        history = machine.get("history")
        if isinstance(history, list):
            history.append({
                "at": now,
                "run_id": row["run_id"],
                "job_id": "",
                "scope": "run",
                "from": "running",
                "from_state": "running",
                "to": "failed",
                "who": "orphan_recovery",
                "why": reason,
                "evidence": [],
                "result": "accepted",
            })
    row["path"].write_text(
        json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def report(rows: list[dict[str, Any]], target: Path) -> None:
    lines = [
        f"# 孤儿 running run-state 收口 · {datetime.now().astimezone():%Y-%m-%d %H:%M} (+08:00)",
        "",
        "> 只把长时间 running 的 run-state 标为 failed（error=orphan_recovered）；"
        "未删除任何文件，未改动其它数据。",
        "",
        f"总数：**{len(rows)}**",
        "",
        "| # | run_id | 起始时间 | 最后更新 | 来源 | 停滞小时 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for index, row in enumerate(rows, start=1):
        lines.append(
            f"| {index} | {row['run_id']} | {row['created_at']} | "
            f"{row['last_seen']} | {row['source']} | {row['idle_minutes'] / 60:.1f} |"
        )
    lines += ["", "## 按日期分布", "", "| 日期 | 数量 |", "| --- | --- |"]
    counts: dict[str, int] = {}
    for row in rows:
        day = row["run_id"].split("-")[1] if "-" in row["run_id"] else "unknown"
        counts[day] = counts.get(day, 0) + 1
    for day, count in sorted(counts.items()):
        lines.append(f"| {day} | {count} |")
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="收口孤儿 running run-state")
    parser.add_argument("--apply", action="store_true", help="实际写入；缺省只预览")
    parser.add_argument("--dry-run", action="store_true", help="只预览，不写入")
    parser.add_argument("--min-idle-minutes", type=int, default=60,
                        help="running 超过该分钟数无更新才视为孤儿")
    parser.add_argument("--report", default="", help="清单输出路径")
    args = parser.parse_args(argv)

    rows = scan(args.min_idle_minutes)
    for row in rows:
        print(f"{row['run_id']}\t{row['created_at']}\t{row['source']}\t"
              f"{row['idle_minutes'] / 60:.1f}h")
    print(f"TOTAL={len(rows)}")
    if args.apply and not args.dry_run:
        for row in rows:
            recover(row)
        target = Path(args.report) if args.report else (
            ROOT / "outputs" / "decisions"
            / f"orphan-recovery-{datetime.now().astimezone():%Y-%m-%d}.md")
        target.parent.mkdir(parents=True, exist_ok=True)
        report(rows, target)
        print(f"REPORT={target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
