"""触发规则：置信度、幂等指纹、目标冷却、日配额。"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from typing import Any

from automation.state import daily_count


def fingerprint(event: dict[str, Any]) -> str:
    key = "|".join(
        [
            str(event.get("type", "")),
            str(event.get("target_model", "")).strip().lower(),
            str(event.get("event_id", "")),
        ],
    )
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def decide(
    event: dict[str, Any],
    state: dict[str, Any],
    *,
    max_per_day: int = 3,
    cooldown_days: int = 7,
    now: datetime | None = None,
) -> dict[str, Any]:
    """返回 {trigger, reason, fingerprint}；不修改状态。"""

    now = now or datetime.now()
    fp = fingerprint(event)
    if event.get("confidence") not in {"high", "medium"}:
        return {"trigger": False, "reason": "低置信事件，转人工确认", "fingerprint": fp}
    if fp in (state.get("seen") or {}):
        return {"trigger": False, "reason": "事件已处理（幂等命中）", "fingerprint": fp}
    if int((state.get("failures") or {}).get(fp, 0)) >= 3:
        return {"trigger": False, "reason": "连续失败熔断，转人工处理", "fingerprint": fp}
    target = str(event.get("target_model", "")).strip()
    last = (state.get("cooldown") or {}).get(target)
    if last:
        try:
            if now - datetime.fromisoformat(str(last)) < timedelta(days=cooldown_days):
                return {"trigger": False, "reason": f"目标 {target} 处于冷却期", "fingerprint": fp}
        except ValueError:
            pass
    if daily_count(state) >= max_per_day:
        return {"trigger": False, "reason": f"日触发上限 {max_per_day} 已到", "fingerprint": fp}
    return {"trigger": True, "reason": "满足触发条件", "fingerprint": fp}
