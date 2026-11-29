"""Phase 3 运行目录。"""
from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
AUTO_DIR = PROJECT_ROOT / "runtime" / "auto-benchmark"
STATE_FILE = AUTO_DIR / "state.json"
TASKS_DIR = AUTO_DIR / "tasks"
RUNS_DIR = AUTO_DIR / "runs"
EVENTS_DIR = AUTO_DIR / "events"


def ensure_dirs() -> None:
    for path in (AUTO_DIR, TASKS_DIR, RUNS_DIR, EVENTS_DIR):
        path.mkdir(parents=True, exist_ok=True)
