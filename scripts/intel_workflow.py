# -*- coding: utf-8 -*-
"""产业情报工作流编排（INTEL-001）：采集 → 清洗 → 入库，单入口可重复执行。

频次（MVP执行方案 §4）：召回/情报 日采；政策/NHTSA 周采。
幂等：采集侧 URL 去重；清洗确定性覆盖；入库 request_id+SHA256 双重去重（重跑=门户返回 duplicate，不重复入库）。
重试：单步失败重试 N 次（默认 2），间隔 20s；重试耗尽记 failed 并写 reason。
台账：forecast-engine/temp/intel-workflow/ledger.jsonl 追加每次执行；
状态：同目录 state.json（每源最近执行时间/结果/条数/失败原因/启停/频次），供网页监控读取。

用法：
    python scripts/intel_workflow.py run --sources recall          # 立即跑指定源（含配置中的清洗/入库）
    python scripts/intel_workflow.py due                           # 跑所有 enabled 且到期的源
    python scripts/intel_workflow.py daemon --interval 300         # 常驻循环（供调度/启停）
    python scripts/intel_workflow.py set --source recall --enabled off
    python scripts/intel_workflow.py state                         # 打印状态
"""
from __future__ import annotations

import argparse
import importlib
import json
import subprocess
import sys
import time
from argparse import Namespace
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import industry_intel_mvp as mvp  # noqa: E402

CONFIG_PATH = ROOT / "forecast-engine" / "config" / "intel_workflow.json"
STATE_DIR = ROOT / "forecast-engine" / "temp" / "intel-workflow"
STATE_PATH = STATE_DIR / "state.json"
LEDGER_PATH = STATE_DIR / "ledger.jsonl"
LOCK_PATH = STATE_DIR / "workflow.lock"

TZ = timezone(timedelta(hours=8))
DEFAULT_CONFIG = {
    "sources": {
        "recall": {"enabled": True, "freq": "daily", "clean": True, "ingest": True},
        "intel": {"enabled": True, "freq": "daily", "clean": False, "ingest": False},
        "policy": {"enabled": True, "freq": "weekly", "clean": False, "ingest": False},
        "export": {"enabled": True, "freq": "weekly", "clean": False, "ingest": False},
    },
    "retries": 2,
    "retry_wait_s": 20,
}
# 各源采集命令（复用 industry_intel_mvp.py，只开对应线）
COLLECT_ARGS = {
    "recall": ["--skip-policy", "--skip-intel", "--skip-export"],
    "intel": ["--skip-policy", "--skip-recall", "--skip-export"],
    "policy": ["--skip-intel", "--skip-recall", "--skip-export"],
    "export": ["--skip-policy", "--skip-intel", "--skip-recall"],
}
COUNT_KEY = {"recall": "recall_rows", "intel": "intel_leads",
             "policy": "policy_rows", "export": "export_rows"}


def now() -> datetime:
    return datetime.now(TZ)


def load_config() -> dict:
    if CONFIG_PATH.exists():
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2),
                           encoding="utf-8")
    return json.loads(json.dumps(DEFAULT_CONFIG))


def load_state() -> dict:
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    return {"sources": {}}


def save_state(state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def append_ledger(entry: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with LEDGER_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def acquire_lock() -> bool:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if LOCK_PATH.exists():
        try:
            info = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
            ts = datetime.fromisoformat(info["ts"])
            if (now() - ts).total_seconds() < 1800 and info.get("pid"):
                return False  # 另一工作流在跑
        except (json.JSONDecodeError, KeyError, ValueError):
            pass
    LOCK_PATH.write_text(json.dumps({"pid": os.getpid(), "ts": now().isoformat()}),
                         encoding="utf-8")
    return True


def release_lock() -> None:
    LOCK_PATH.unlink(missing_ok=True)


import os  # noqa: E402


def is_due(src_state: dict, freq: str) -> bool:
    last = src_state.get("last_run_ok") or src_state.get("last_run")
    if not last:
        return True
    last_dt = datetime.fromisoformat(last)
    if freq == "daily":
        return last_dt.date() < now().date()
    if freq == "weekly":
        return last_dt.isocalendar()[:2] != now().isocalendar()[:2]
    if freq == "monthly":
        return (last_dt.year, last_dt.month) != (now().year, now().month)
    return True


def run_step(cmd: list[str], retries: int, wait_s: int) -> tuple[bool, str, str]:
    """执行单步，失败重试。返回 (ok, 最后输出, 错误摘要)。"""
    err = ""
    for attempt in range(1, max(1, retries) + 1):
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        proc = subprocess.run([sys.executable, "-B", *cmd], cwd=str(ROOT),
                              capture_output=True, env=env, timeout=3600)
        out = (proc.stdout or b"").decode("utf-8", "replace")[-2000:]
        if proc.returncode == 0:
            return True, out, ""
        err = f"attempt{attempt} rc={proc.returncode}: {(proc.stderr or b'').decode('utf-8','replace')[-300:]}"
        time.sleep(wait_s)
    return False, "", err


def parse_collect_counts(out: str, source: str) -> int:
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{") and COUNT_KEY[source] in line:
            try:
                return int(json.loads(line).get(COUNT_KEY[source]) or 0)
            except json.JSONDecodeError:
                pass
    return 0


def run_source(source: str, cfg: dict) -> dict:
    entry: dict = {"source": source, "ts": now().isoformat(), "steps": {},
                   "status": "success", "error": "", "counts": {}}
    t0 = time.time()
    today = now().strftime("%Y%m%d")
    today_dir = mvp.INBOX_ROOT / today
    today_dir.mkdir(parents=True, exist_ok=True)

    # 1) 采集（政策线为只读 DB 模式：不自采，直接跳过采集）
    ok = True
    if cfg.get("mode") == "readonly_db":
        entry["steps"]["collect"] = "skipped_readonly_db"
        entry["counts"]["collected"] = 0
        entry["note"] = "只读消费 WorkBuddy 政策库（policycrawlerdb）；不自采、不采集"
    else:
        ok, out, err = run_step(["scripts/industry_intel_mvp.py", *COLLECT_ARGS[source]],
                                cfg.get("retries", 2), cfg.get("retry_wait_s", 20))
        entry["steps"]["collect"] = "ok" if ok else "failed"
        entry["counts"]["collected"] = parse_collect_counts(out, source) if ok else 0
    if not ok:
        entry.update(status="failed", error=f"采集失败：{err}")
        return entry

    # 2) 清洗（按线路单独执行；政策线只读 DB，不进入清洗）
    if cfg.get("clean"):
        ok2, _, err2 = run_step(["scripts/intel_clean_ingest.py", "--date", today,
                                 "--line", source],
                                cfg.get("retries", 2), cfg.get("retry_wait_s", 20))
        entry["steps"]["clean"] = "ok" if ok2 else "failed"
        report = today_dir / f"clean-report-{source}.json"
        if not report.exists():
            report = today_dir / "clean-report.json"
        if ok2 and report.exists():
            r = json.loads(report.read_text(encoding="utf-8"))
            entry["counts"]["cleaned"] = r.get("kept", 0)
        if not ok2:
            entry.update(status="failed", error=f"清洗失败：{err2}")
            return entry

    # 3) 入库（仅 ingest=true 的源；幂等由 request_id+SHA256 保证）
    if cfg.get("ingest"):
        wait_s = {"intel": 900, "export": 400}.get(source, 300)
        ok3, _, err3 = run_step(["scripts/intel_portal_upload.py", "--date", today,
                                 "--line", source, "--wait", str(wait_s)],
                                cfg.get("retries", 2), cfg.get("retry_wait_s", 20))
        entry["steps"]["ingest"] = "ok" if ok3 else "failed"
        receipt = today_dir / f"portal-upload-receipt-{source}.json"
        if not receipt.exists():
            receipt = today_dir / "portal-upload-receipt.json"
        if receipt.exists():
            r = json.loads(receipt.read_text(encoding="utf-8"))
            vs = r.get("verify_summary") or {}
            entry["counts"]["uploaded_pass"] = vs.get("pass", 0)
            entry["counts"]["upload_total"] = vs.get("total", 0)
        if not ok3:
            entry.update(status="failed", error=f"入库失败：{err3}")
            return entry

    entry["duration_s"] = round(time.time() - t0, 1)
    return entry


def update_state(state: dict, source: str, entry: dict, cfg_src: dict) -> None:
    s = state["sources"].setdefault(source, {})
    s.update({
        "enabled": cfg_src.get("enabled", True),
        "freq": cfg_src.get("freq", "daily"),
        "last_run": entry["ts"],
        "last_run_ok": entry["ts"] if entry["status"] == "success" else s.get("last_run_ok"),
        "last_status": entry["status"],
        "last_error": entry.get("error", ""),
        "counts": entry.get("counts", {}),
        "steps": entry.get("steps", {}),
        "mode": cfg_src.get("mode", "collect"),
        "note": entry.get("note", ""),
        "duration_s": entry.get("duration_s", 0),
    })


def main() -> int:
    ap = argparse.ArgumentParser(description="INTEL-001 采集→清洗→入库工作流")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_run = sub.add_parser("run")
    p_run.add_argument("--sources", required=True, help="逗号分隔：recall,intel,policy,export")
    p_run.add_argument("--force", action="store_true", help="忽略 enabled/due 直接跑")
    sub.add_parser("due")
    p_daemon = sub.add_parser("daemon")
    p_daemon.add_argument("--interval", type=int, default=300)
    p_set = sub.add_parser("set")
    p_set.add_argument("--source", required=True)
    p_set.add_argument("--enabled", choices=("on", "off"), required=True)
    sub.add_parser("state")
    args = ap.parse_args()

    cfg = load_config()

    if args.cmd == "state":
        print(json.dumps(load_state(), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "daemon":
        print(f"daemon 启动，每 {args.interval}s 检查到期源（Ctrl+C 停止）", flush=True)
        while True:
            try:
                subprocess.run([sys.executable, "-B", __file__, "due"], cwd=str(ROOT),
                               timeout=7200)
            except Exception as exc:  # noqa: BLE001
                print(f"daemon 循环异常：{type(exc).__name__}: {exc}", flush=True)
            time.sleep(args.interval)
        return 0
    if args.cmd == "set":
        cfg["sources"].setdefault(args.source, {})["enabled"] = args.enabled == "on"
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        state = load_state()
        state.setdefault("sources", {}).setdefault(args.source, {})["enabled"] = args.enabled == "on"
        save_state(state)
        print(f"{args.source} enabled={args.enabled == 'on'}")
        return 0

    if args.cmd == "run":
        sources = [x.strip() for x in args.sources.split(",") if x.strip()]
    else:  # due
        sources = [k for k, v in cfg["sources"].items()
                   if v.get("enabled") and is_due(load_state()["sources"].get(k, {}), v.get("freq", "daily"))]
    if args.cmd == "run" and getattr(args, "force", False):
        todo = sources
    else:
        todo = [k for k in sources if k in cfg["sources"]]

    if not todo:
        print("无待执行源")
        return 0
    if not acquire_lock():
        print("另一工作流实例运行中，跳过")
        return 0
    try:
        state = load_state()
        rc = 0
        for k in todo:
            if k not in cfg["sources"]:
                print(f"未知源：{k}")
                rc = 2
                continue
            print(f"=== {k} ===", flush=True)
            entry = run_source(k, cfg["sources"][k])
            update_state(state, k, entry, cfg["sources"][k])
            save_state(state)
            append_ledger(entry)
            print(json.dumps({x: entry[x] for x in ("source", "status", "counts", "error")},
                             ensure_ascii=False))
            if entry["status"] != "success":
                rc = 1
        return rc
    finally:
        release_lock()


if __name__ == "__main__":
    sys.exit(main())
