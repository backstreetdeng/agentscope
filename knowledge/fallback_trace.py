"""知识库空结果与联网补证的留痕、复核工具。

每次知识库检索 0 命中并触发联网补证时，写两份记录：
- 任务产物：Skill 运行目录下的 ``knowledge-web-fallback.json``（若调用方传入路径）；
- 运行记录：``runtime/knowledge-fallback/events.jsonl``（所有运行共用，追加写）。
"""
from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TRACE_FILENAME = "knowledge-web-fallback.json"
RUN_RECORD = PROJECT_ROOT / "runtime" / "knowledge-fallback" / "events.jsonl"
_LOCK = Lock()
_REPLACE_ATTEMPTS = 6
_REPLACE_BASE_DELAY = 0.05


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def load_trace_events(path: str | Path | None) -> list[dict[str, Any]]:
    """读取单次运行的知识库降级轨迹；文件缺失或损坏时返回空列表。"""

    if not path:
        return []
    target = Path(path)
    if not target.is_file():
        return []
    try:
        payload = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    if isinstance(payload, dict):
        events = payload.get("events")
        return [item for item in events if isinstance(item, dict)] if isinstance(events, list) else []
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    return []


def _resolve_trace_target(path: str | Path) -> Path:
    """把调用方传入的路径收敛到落盘文件。

    历史调用方可能把运行目录 ``outputs/`` 直接当 trace 路径传进来，
    此时 ``with_suffix(".tmp")`` 会得到 ``outputs.tmp``，再替换到已存在的
    ``outputs`` 目录上会触发 ``PermissionError [WinError 5]``。目录一律
    补上约定的文件名。
    """

    target = Path(path)
    if target.is_dir():
        return target / TRACE_FILENAME
    return target


def _write_atomic(target: Path, text: str) -> None:
    """每进程/每次写入独立临时文件，再原子替换；被占用时退避重试。"""

    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.parent / f".{target.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        temp.write_text(text, encoding="utf-8")
        delay = _REPLACE_BASE_DELAY
        for attempt in range(_REPLACE_ATTEMPTS):
            try:
                os.replace(temp, target)
                return
            except PermissionError:
                if attempt == _REPLACE_ATTEMPTS - 1:
                    raise
                time.sleep(delay)
                delay *= 2
    finally:
        if temp.exists():
            try:
                temp.unlink()
            except OSError:
                pass


def append_trace_event(path: str | Path | None, event: dict[str, Any]) -> dict[str, Any]:
    """追加一条降级轨迹，并同步写入全局运行记录。"""

    record = dict(event)
    record.setdefault("created_at", _now())
    if path:
        target = _resolve_trace_target(path)
        record["trace_path"] = str(target)
        with _LOCK:
            events = load_trace_events(target)
            events.append(record)
            _write_atomic(
                target,
                json.dumps({"schema_version": 1, "events": events}, ensure_ascii=False, indent=2),
            )
    with _LOCK:
        RUN_RECORD.parent.mkdir(parents=True, exist_ok=True)
        with RUN_RECORD.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def fallback_citation_failures(
    events: list[dict[str, Any]] | None,
    matrix: dict[str, Any] | None = None,
    answer: str = "",
) -> list[str]:
    """复核联网补证是否被真正使用，返回交付门禁失败项。

    - 有补证证据：矩阵或报告至少引用一个补证回执号或来源 URL；
    - 补证无结果：报告必须写出约定的缺口声明，不能用 na 静默交差。
    """

    failures: list[str] = []
    text = str(answer or "") + "\n" + json.dumps(matrix or {}, ensure_ascii=False)
    found_events = [
        event for event in (events or [])
        if isinstance(event, dict)
        and event.get("status") == "web_evidence_found"
        and any(isinstance(item, dict) for item in event.get("evidence") or [])
    ]
    if found_events:
        receipt_ids = [
            str(item.get("receipt_id") or "")
            for event in found_events
            for item in event.get("evidence") or []
            if isinstance(item, dict)
        ]
        urls = [
            str(item.get("url") or "")
            for event in found_events
            for item in event.get("evidence") or []
            if isinstance(item, dict)
        ]
        cited = any(rid and rid in text for rid in receipt_ids) or any(
            url and url in text for url in urls
        )
        if not cited:
            failures.append(
                "知识库 0 命中后已执行联网补证，但矩阵/报告未引用任何补证回执或来源 URL"
            )
        return failures
    empty_events = [
        event for event in (events or [])
        if isinstance(event, dict) and event.get("status") == "knowledge_empty"
    ]
    if empty_events:
        gap = str(empty_events[0].get("gap_statement") or "")
        if gap and gap not in text:
            failures.append(f"知识库 0 命中且联网补证无结果，报告未写明缺口：{gap}")
    return failures
