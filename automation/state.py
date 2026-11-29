"""自动化状态：开关、指纹、冷却、日配额、最后扫描结果。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from automation.paths import STATE_FILE, ensure_dirs


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def default_state() -> dict[str, Any]:
    return {
        "version": "mkt001-auto-v1",
        "enabled": False,
        "daily": {"date": "", "count": 0},
        "seen": {},
        "cooldown": {},
        "failures": {},
        "last_scan_at": "",
        "last_scan_summary": {},
    }


def load_state() -> dict[str, Any]:
    if not STATE_FILE.is_file():
        return default_state()
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001 - 状态损坏时从默认值恢复
        return default_state()
    merged = default_state()
    merged.update(state if isinstance(state, dict) else {})
    return merged


def save_state(state: dict[str, Any]) -> None:
    ensure_dirs()
    cutoff = (datetime.now() - timedelta(days=30)).isoformat(timespec="seconds")
    state["seen"] = {
        key: value for key, value in (state.get("seen") or {}).items()
        if str(value) >= cutoff
    }
    state["cooldown"] = {
        key: value for key, value in (state.get("cooldown") or {}).items()
        if str(value) >= cutoff
    }
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def today_key() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def daily_count(state: dict[str, Any]) -> int:
    daily = state.get("daily") or {}
    return int(daily.get("count", 0)) if daily.get("date") == today_key() else 0


def mark_seen(state: dict[str, Any], fingerprint: str) -> None:
    state.setdefault("seen", {})[fingerprint] = now_iso()


def mark_failure(state: dict[str, Any], fingerprint: str) -> int:
    failures = state.setdefault("failures", {})
    failures[fingerprint] = int(failures.get(fingerprint, 0)) + 1
    return failures[fingerprint]


def clear_failure(state: dict[str, Any], fingerprint: str) -> None:
    (state.get("failures") or {}).pop(fingerprint, None)


def mark_triggered(state: dict[str, Any], fingerprint: str, target: str) -> None:
    mark_seen(state, fingerprint)
    state.setdefault("cooldown", {})[target] = now_iso()
    state["daily"] = {"date": today_key(), "count": daily_count(state) + 1}
