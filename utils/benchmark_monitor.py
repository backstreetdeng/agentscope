"""竞品对标监工的条件唤醒检查。

只读 ``runtime/skill-runs/*/stage-state.json``，不读 run-state：
- stage-state 最近 ``window_minutes`` 分钟内有写入 => 有活动，唤醒；
- 出现上次巡检未记录过的 failed 阶段 => 唤醒；
- 其余情况不唤醒，避免空闲态每 30 分钟重复读大文件、重复写报告。

去重写入：巡检记录末尾保存一行机器可读标记（signature/failed），
页面不变时不追加新段落；``commit_marker`` 只更新该标记。
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

STATE_RE = re.compile(r"<!--\s*benchmark-monitor-state:\s*(\{.*?\})\s*-->")
DEFAULT_STATE_FILE = "outputs/decisions"


def _iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError):
        return {}


def latest_report(root: Path) -> Path | None:
    """返回最近一份巡检记录；没有时返回 None。"""

    reports = sorted((root / DEFAULT_STATE_FILE).glob("monitor-*.md"))
    return reports[-1] if reports else None


def read_stage_states(root: Path) -> list[dict[str, Any]]:
    """读取全部 stage-state；只保留 run_id、写入时间与阶段内容。"""

    records: list[dict[str, Any]] = []
    for path in sorted((root / "runtime" / "skill-runs").glob("*/stage-state.json")):
        data = _read_json(path)
        stages = data.get("stages")
        if not isinstance(stages, dict):
            continue
        try:
            mtime = datetime.fromtimestamp(path.stat().st_mtime).astimezone()
        except OSError:
            continue
        records.append({
            "run_id": path.parent.name,
            "path": path,
            "mtime": mtime,
            "stages": stages,
        })
    return records


def stage_rows(records: list[dict[str, Any]]) -> list[str]:
    """把阶段状态压成稳定行；不包含 token/耗时等易变字段。"""

    rows: list[str] = []
    for record in records:
        for name, entry in sorted((record.get("stages") or {}).items()):
            if not isinstance(entry, dict):
                continue
            rows.append("|".join([
                str(record.get("run_id") or ""),
                str(name),
                str(entry.get("status") or ""),
                str(entry.get("started_at") or ""),
                str(entry.get("error") or ""),
            ]))
    return rows


def failed_keys(records: list[dict[str, Any]]) -> set[str]:
    keys: set[str] = set()
    for record in records:
        for name, entry in sorted((record.get("stages") or {}).items()):
            if not isinstance(entry, dict):
                continue
            if str(entry.get("status") or "") != "failed":
                continue
            keys.add("|".join([
                str(record.get("run_id") or ""),
                str(name),
                str(entry.get("started_at") or ""),
            ]))
    return keys


def signature(rows: list[str]) -> str:
    payload = "\n".join(sorted(rows))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def read_marker(report: Path | None) -> dict[str, Any]:
    """读取巡检记录末尾最后一次标记；没有则返回空。"""

    if report is None or not report.is_file():
        return {}
    try:
        text = report.read_text(encoding="utf-8")
    except OSError:
        return {}
    matches = STATE_RE.findall(text)
    if not matches:
        return {}
    try:
        data = json.loads(matches[-1])
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def check(
    root: Path,
    *,
    window_minutes: int = 30,
    report: Path | None = None,
) -> dict[str, Any]:
    """返回本轮是否唤醒及原因；不修改任何文件。"""

    records = read_stage_states(root)
    now = datetime.now().astimezone()
    heartbeat_age = None
    if records:
        latest = max(record["mtime"] for record in records)
        heartbeat_age = (now - latest).total_seconds() / 60
    heartbeat_recent = heartbeat_age is not None and heartbeat_age <= window_minutes

    rows = stage_rows(records)
    current_signature = signature(rows)
    current_failed = failed_keys(records)
    report = report or latest_report(root)
    previous = read_marker(report)
    previous_failed = {
        str(item) for item in (previous.get("failed") or []) if str(item)
    }
    new_failed = sorted(current_failed - previous_failed)
    unchanged = bool(previous) and current_signature == str(
        previous.get("signature") or "")

    reasons: list[str] = []
    if heartbeat_recent:
        reasons.append(f"stage-state 最近 {heartbeat_age:.1f} 分钟内有写入")
    if new_failed:
        reasons.append(f"新增 failed 阶段 {len(new_failed)} 个")
    if not reasons:
        reasons.append("无近期 stage-state 写入且无新增 failed 阶段")

    return {
        "wake": heartbeat_recent or bool(new_failed),
        "reasons": reasons,
        "heartbeat_age_minutes": (
            round(heartbeat_age, 1) if heartbeat_age is not None else None
        ),
        "heartbeat_recent": heartbeat_recent,
        "failed_stages": sorted(current_failed),
        "new_failed_stages": new_failed,
        "signature": current_signature,
        "signature_unchanged": unchanged,
        "report": str(report) if report else "",
    }


def commit_marker(report: Path, result: dict[str, Any]) -> Path:
    """把本轮指纹写入巡检记录末尾；不追加业务段落。"""

    report.parent.mkdir(parents=True, exist_ok=True)
    text = report.read_text(encoding="utf-8") if report.is_file() else ""
    text = STATE_RE.sub("", text).rstrip()
    marker = "<!-- benchmark-monitor-state: " + json.dumps(
        {
            "signature": str(result.get("signature") or ""),
            "failed": list(result.get("failed_stages") or []),
            "checked_at": _iso_now(),
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ) + " -->"
    if text:
        text += "\n\n"
    report.write_text(text + marker + "\n", encoding="utf-8")
    return report
