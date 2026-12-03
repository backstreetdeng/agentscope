# -*- coding: utf-8 -*-
"""T1 证据空窗状态：横幅分级 + 计数 + 升级。

规则（2026-11-30 定）：
    - 无 T1：横幅显示“自 X 月 X 日起 T1 持续为空 N 天”；
    - N ≤ 7 天：notice；7 < N ≤ 30：warning；N > 30：critical，
      状态名从“待补检”改为“当前无经核验的政策证据”，月报与交付物必须写明；
    - 有 T1：状态清零（since 置空），横幅消失。
横幅强度随天数升级，避免变成没人看的常驻装饰。
"""
import csv
import datetime as dt
import json
import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EVENTS_CSV = os.path.join(BASE_DIR, "data", "events.csv")
STATE_PATH = os.path.join(BASE_DIR, "config", "evidence_state.json")
SEED_SINCE = "2026-11-30"   # 57 条自动回填降级为 T2 的日期


def t1_row_count(path=EVENTS_CSV):
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(line for line in f if not line.startswith("#")))
    except OSError:
        return 0
    return sum(1 for r in rows if (r.get("evidence_tier") or "").strip().upper() == "T1")


def _read_state(path=STATE_PATH):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write_state(state, path=STATE_PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def refresh_state(today=None):
    """维持 t1_empty_since：无 T1 且无起始日则记下今天；有 T1 则清空。"""
    today = today or dt.date.today()
    state = _read_state() or {"t1_empty_since": SEED_SINCE}
    t1 = t1_row_count()
    if t1 > 0:
        state["t1_empty_since"] = None
    elif not state.get("t1_empty_since"):
        state["t1_empty_since"] = today.isoformat()
    state["t1_rows"] = t1
    state["updated_at"] = today.isoformat()
    _write_state(state)
    return state


def compute_banner(today=None):
    """返回页面横幅载荷；有 T1 时 visible=False。"""
    today = today or dt.date.today()
    state = refresh_state(today)
    t1 = int(state.get("t1_rows") or 0)
    since = state.get("t1_empty_since")
    if t1 > 0 or not since:
        return {"visible": False, "t1_rows": t1, "days": 0, "since": None,
                "severity": "ok", "status_label": "有经核验系数",
                "title": "", "message": ""}
    days = max(0, (today - dt.date.fromisoformat(since)).days)
    month_day = "%d 月 %d 日" % (dt.date.fromisoformat(since).month, dt.date.fromisoformat(since).day)
    if days <= 7:
        severity, label = "notice", "待补检"
        action = "请尽快核对政策原文，补齐 quote 与 recalc。"
    elif days <= 30:
        severity, label = "warning", "待补检（已超一周）"
        action = "已超过一周仍无 T1：请指定评审负责人并给出补齐时间表。"
    else:
        severity, label = "critical", "当前无经核验的政策证据"
        action = "已超过 30 天：月报与交付物必须写明该状态，三情景差异只能由使用者假设产生。"
    message = "自 %s起 T1 持续为空 %d 天：当前无经核验的政策系数，三情景同值（差异需由使用者指定假设）。%s" % (
        month_day, days, action)
    return {"visible": True, "t1_rows": t1, "days": days, "since": since,
            "severity": severity, "status_label": label,
            "title": "T1 证据空窗 %d 天" % days, "message": message}
