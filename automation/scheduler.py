"""事件触发调度器：扫描 → 规则 → 幂等任务 → dry-run 或无头执行 → 台账。

默认关闭。真实执行需同时满足：--execute --enable 或环境变量 AUTO_BENCHMARK_ENABLED=1（B-02）。
"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime
from typing import Any

from automation.events import scan_events
from automation.executor import build_question, execute_task
from automation.paths import RUNS_DIR, ensure_dirs
from automation.rules import decide
from automation.state import (
    clear_failure,
    daily_count,
    load_state,
    mark_failure,
    mark_triggered,
    now_iso,
    save_state,
)


def _enabled(explicit: bool) -> bool:
    return explicit or os.getenv("AUTO_BENCHMARK_ENABLED", "") == "1"


def _cycle_id() -> str:
    return "auto-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]


def run_cycle(
    *,
    dry_run: bool = True,
    enable: bool = False,
    max_tasks: int = 3,
    cooldown_days: int = 7,
    since_days: int = 7,
    events: list[dict[str, Any]] | None = None,
    execute: Any = None,
) -> dict[str, Any]:
    ensure_dirs()
    state = load_state()
    scan = (
        {"events": events, "errors": [], "sources": {"injected": len(events)}}
        if events is not None
        else scan_events(since_days=since_days)
    )
    if not dry_run and not _enabled(enable):
        summary = {
            "cycle_id": _cycle_id(),
            "status": "blocked",
            "reason": "真实执行需 --enable 或 AUTO_BENCHMARK_ENABLED=1（B-02）",
            "scanned": len(scan["events"]),
            "triggered": 0,
            "decisions": [],
        }
        _save_cycle(summary)
        return summary

    decisions: list[dict[str, Any]] = []
    executed: list[dict[str, Any]] = []
    triggered = 0
    for event in scan["events"]:
        if triggered >= max_tasks:
            decisions.append({"event_id": event.get("event_id"), "trigger": False,
                              "reason": f"本轮任务上限 {max_tasks} 已到"})
            continue
        decision = decide(
            event, state, max_per_day=max_tasks, cooldown_days=cooldown_days,
        )
        decisions.append(
            {"event_id": event.get("event_id"), "target": event.get("target_model"),
             **decision},
        )
        if not decision["trigger"]:
            continue
        triggered += 1
        task_id = "auto-" + decision["fingerprint"][:12]
        task = {
            "task_id": task_id,
            "fingerprint": decision["fingerprint"],
            "created_at": now_iso(),
            "mode": "dry-run" if dry_run else "agent",
            "event": event,
            "question": build_question(event),
        }
        runner = execute or execute_task
        try:
            result = runner(task, "dry-run" if dry_run else "agent")
            executed.append(result)
            # dry-run 不消耗事件与日配额，便于反复预演；只有真实成功才落幂等与冷却。
            if not dry_run:
                if result.get("status") == "success":
                    mark_triggered(state, decision["fingerprint"], str(event.get("target_model", "")))
                    clear_failure(state, decision["fingerprint"])
                else:
                    mark_failure(state, decision["fingerprint"])
        except Exception as exc:  # noqa: BLE001 - 失败留待下轮重试
            mark_failure(state, decision["fingerprint"])
            executed.append({"task_id": task_id, "status": "failed",
                             "error": f"{type(exc).__name__}: {exc}"[:300]})

    summary = {
        "cycle_id": _cycle_id(),
        "status": "success" if not scan["errors"] else "partial",
        "mode": "dry-run" if dry_run else "agent",
        "started_at": now_iso(),
        "scanned": len(scan["events"]),
        "triggered": len(executed),
        "decisions": decisions,
        "executed": executed,
        "scan_errors": scan["errors"],
        "daily_count": daily_count(state),
    }
    state["last_scan_at"] = now_iso()
    state["last_scan_summary"] = {
        key: summary[key] for key in ("cycle_id", "status", "mode", "scanned", "triggered")
    }
    save_state(state)
    _save_cycle(summary)
    return summary


def _save_cycle(summary: dict[str, Any]) -> None:
    (RUNS_DIR / f"{summary['cycle_id']}.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MKT-001 Phase 3 事件触发调度器（默认关闭）")
    parser.add_argument("--once", action="store_true", help="只跑一轮")
    parser.add_argument("--daemon", action="store_true", help="常驻循环（不注册系统任务）")
    parser.add_argument("--interval", type=int, default=3600, help="常驻轮询秒数")
    parser.add_argument("--execute", action="store_true", help="真实调用模型（需 --enable）")
    parser.add_argument("--enable", action="store_true", help="确认启用真实执行（B-02）")
    parser.add_argument("--max-tasks", type=int, default=3, help="单轮/单日任务上限")
    parser.add_argument("--cooldown-days", type=int, default=7)
    parser.add_argument("--since-days", type=int, default=7)
    parser.add_argument("--status", action="store_true", help="打印当前状态")
    args = parser.parse_args(argv)

    if args.status:
        persisted = load_state()
        env_value = os.getenv("AUTO_BENCHMARK_ENABLED", "")
        state = {
            "effective_enabled": _enabled(False),
            "switch": "AUTO_BENCHMARK_ENABLED=1 或 --enable",
            "env_value": env_value,
            "note": "enabled 字段为历史持久值；是否允许真实执行看 effective_enabled",
            **persisted,
        }
        print(json.dumps(state, ensure_ascii=False, indent=2))
        return 0
    dry_run = not args.execute
    if args.daemon:
        while True:
            summary = run_cycle(
                dry_run=dry_run, enable=args.enable, max_tasks=args.max_tasks,
                cooldown_days=args.cooldown_days, since_days=args.since_days,
            )
            print(json.dumps(summary, ensure_ascii=False))
            time.sleep(max(60, args.interval))
    summary = run_cycle(
        dry_run=dry_run, enable=args.enable, max_tasks=args.max_tasks,
        cooldown_days=args.cooldown_days, since_days=args.since_days,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["status"] in {"success", "partial"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
