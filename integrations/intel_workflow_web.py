# -*- coding: utf-8 -*-
"""产业情报工作流网页监控（INTEL-001）：供首页【产业情报数据底座】卡片【监控】弹窗使用。

- payload():  汇总 state.json + config + daemon 进程状态
- toggle():   启停某信源（写 config + state）
- run_now():  立即执行某信源（后台子进程，同一时间只允许一个）
- daemon_start()/daemon_stop(): 启停常驻调度循环（子进程，pid 落盘防重复）

只动 forecast-engine/config 与 forecast-engine/temp/intel-workflow 下的工作流文件；
不写库、不碰采集脚本逻辑。
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "intel_workflow.py"
STATE_PATH = ROOT / "forecast-engine" / "temp" / "intel-workflow" / "state.json"
CONFIG_PATH = ROOT / "forecast-engine" / "config" / "intel_workflow.json"
DAEMON_PID_PATH = ROOT / "forecast-engine" / "temp" / "intel-workflow" / "daemon.pid"

_lock = threading.Lock()
_run_proc: subprocess.Popen | None = None
SOURCE_LABELS = {"recall": "召回（召回中心 jpaas）", "intel": "情报（车质网+CnEVPost）",
                 "policy": "政策（只读 WorkBuddy 库）", "export": "出海（NHTSA）"}
FREQ_LABELS = {"daily": "每日", "weekly": "每周", "monthly": "每月"}


def _read_json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _daemon_running() -> dict:
    pid_info = _read_json(DAEMON_PID_PATH, {})
    pid = pid_info.get("pid")
    running = False
    if pid:
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32  # noqa: F841 - Windows 探活
            handle = kernel32.OpenProcess(0x1000, False, int(pid))
            running = bool(handle)
            if handle:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            running = False
    return {"running": running, "pid": pid if running else None}


def payload() -> dict:
    state = _read_json(STATE_PATH, {"sources": {}})
    config = _read_json(CONFIG_PATH, {"sources": {}})
    sources = []
    for name, cfg in (config.get("sources") or {}).items():
        st = (state.get("sources") or {}).get(name, {})
        counts = st.get("counts") or {}
        sources.append({
            "source": name,
            "label": SOURCE_LABELS.get(name, name),
            "freq": ("只读" if cfg.get("mode") == "readonly_db"
                     else FREQ_LABELS.get(cfg.get("freq"), cfg.get("freq", ""))),
            "mode": cfg.get("mode", "collect"),
            "enabled": bool(cfg.get("enabled")),
            "last_run": (st.get("last_run") or "")[:19].replace("T", " "),
            "last_status": st.get("last_status") or "未执行",
            "last_error": st.get("last_error") or "",
            "counts": counts,
            "steps": st.get("steps") or {},
            "duration_s": st.get("duration_s") or 0,
        })
    return {"ok": True, "sources": sources, "daemon": _daemon_running(),
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}


def toggle(source: str, enabled: bool) -> dict:
    cfg = _read_json(CONFIG_PATH, None)
    if cfg is None or source not in (cfg.get("sources") or {}):
        return {"ok": False, "error": f"未知信源：{source}"}
    with _lock:
        cfg["sources"][source]["enabled"] = bool(enabled)
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        state = _read_json(STATE_PATH, {"sources": {}})
        state.setdefault("sources", {}).setdefault(source, {})["enabled"] = bool(enabled)
        STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "source": source, "enabled": bool(enabled)}


def run_now(source: str) -> dict:
    global _run_proc
    if source not in SOURCE_LABELS:
        return {"ok": False, "error": f"未知信源：{source}"}
    with _lock:
        if _run_proc is not None and _run_proc.poll() is None:
            return {"ok": False, "error": "已有一次执行在进行，请稍后刷新查看。"}
        _run_proc = subprocess.Popen(
            [sys.executable, "-B", str(SCRIPT), "run", "--sources", source, "--force"],
            cwd=str(ROOT),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"ok": True, "source": source, "pid": _run_proc.pid,
                "note": "已后台执行，稍后刷新查看结果。"}


def daemon_start() -> dict:
    info = _daemon_running()
    if info["running"]:
        return {"ok": True, "note": f"调度已在运行（pid={info['pid']}）。", "pid": info["pid"]}
    proc = subprocess.Popen(
        [sys.executable, "-B", str(SCRIPT), "daemon", "--interval", "300"],
        cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    DAEMON_PID_PATH.parent.mkdir(parents=True, exist_ok=True)
    DAEMON_PID_PATH.write_text(json.dumps({"pid": proc.pid}, ensure_ascii=False), encoding="utf-8")
    return {"ok": True, "pid": proc.pid, "note": "调度已启动（每 300s 检查到期信源）。"}


def daemon_stop() -> dict:
    info = _daemon_running()
    if not info["running"]:
        DAEMON_PID_PATH.unlink(missing_ok=True)
        return {"ok": True, "note": "调度未在运行。"}
    try:
        subprocess.run(["taskkill", "/PID", str(info["pid"]), "/T", "/F"],
                       capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": f"停止失败：{exc}"}
    DAEMON_PID_PATH.unlink(missing_ok=True)
    return {"ok": True, "note": "调度已停止。"}
