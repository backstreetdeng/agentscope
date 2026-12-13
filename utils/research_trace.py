"""深度调研运行 trace：逐节点事件、汇总与引用反查（2026-12-13）。

落盘位置（run 目录，与 run-state.json 同级）：
    trace.jsonl         每个节点一行事件：节点/阶段、起止耗时、输入摘要、工具与参数、
                        返回条数与回执、错误与重试、门禁判定、降级原因、证据边界；
    trace_summary.json  各节点调用数/空结果数/重试数/降级项/缺口项 + cite→event_id 索引。

设计约束：
- 事件追加写，长跑中断也保留已发生的事件；
- 报告里的 [cite:N] 能反查到来源命中事件（event_id / 回执号），不依赖重新解析报告；
- 只记结构化摘要，不写密钥、不复制原文全文。
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

TRACE_NAME = "trace.jsonl"
SUMMARY_NAME = "trace_summary.json"
_CITE_RE = re.compile(r"\[cite:(\d+)\]")


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class ResearchTrace:
    """一次深度调研运行的 trace 写入器（追加写 trace.jsonl，收口写 trace_summary.json）。"""

    def __init__(
        self,
        run_dir: str | Path,
        *,
        run_id: str = "",
        question: str = "",
        intent: str = "",
        depth: str = "",
        queries: list[str] | None = None,
    ) -> None:
        self.run_dir = Path(run_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.run_dir / TRACE_NAME
        self.summary_path = self.run_dir / SUMMARY_NAME
        self.path.write_text("", encoding="utf-8")
        self.events: list[dict[str, Any]] = []
        self._seq = 0
        self._started: dict[str, float] = {}
        self.meta = {
            "run_id": str(run_id or self.run_dir.name),
            "question": str(question or ""),
            "intent": str(intent or ""),
            "depth": str(depth or ""),
            "queries": list(queries or []),
        }

    # ---- 事件写入 ----
    def log(
        self,
        node: str,
        kind: str,
        *,
        status: str = "",
        input_summary: str = "",
        tool: str = "",
        arguments: dict[str, Any] | None = None,
        count: int | None = None,
        receipts: list[str] | None = None,
        source_n: int | None = None,
        error: str = "",
        retry: int | None = None,
        duration_ms: int | None = None,
        gate: str = "",
        passed: bool | None = None,
        reason: str = "",
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """追加一条事件并立即落盘；空字段不写，保持文件可读。"""
        self._seq += 1
        event: dict[str, Any] = {
            "event_id": f"evt-{self._seq:05d}",
            "at": _now(),
            "run_id": self.meta["run_id"],
            "node": str(node or ""),
            "kind": str(kind or ""),
        }
        for key, value in (
            ("status", status),
            ("input_summary", input_summary),
            ("tool", tool),
            ("arguments", arguments),
            ("count", count),
            ("receipts", receipts),
            ("source_n", source_n),
            ("error", error),
            ("retry", retry),
            ("duration_ms", duration_ms),
            ("gate", gate),
            ("passed", passed),
            ("reason", reason),
            ("details", details),
        ):
            if value is None or value == "" or value == [] or value == {}:
                continue
            event[key] = value
        self.events.append(event)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        return event

    def node_start(self, node: str, title: str = "", input_summary: str = "") -> dict[str, Any]:
        import time

        self._started[node] = time.monotonic()
        return self.log(node, "node_start", status="running", reason=title,
                        input_summary=input_summary)

    def node_end(self, node: str, status: str, summary: str = "",
                 error: str = "") -> dict[str, Any]:
        import time

        started = self._started.pop(node, None)
        duration_ms = int((time.monotonic() - started) * 1000) if started is not None else None
        return self.log(node, "node_end", status=status, reason=summary, error=error,
                        duration_ms=duration_ms)

    # ---- 汇总 ----
    def build_summary(self, extra: dict[str, Any] | None = None,
                      report: str = "") -> dict[str, Any]:
        nodes: dict[str, dict[str, Any]] = {}
        misses: list[dict[str, Any]] = []
        gaps: list[dict[str, Any]] = []
        degraded: list[dict[str, Any]] = []
        gates: list[dict[str, Any]] = []
        for event in self.events:
            name = str(event.get("node") or "")
            row = nodes.setdefault(name, {
                "node": name, "title": "", "status": "", "duration_ms": None,
                "calls": 0, "empty": 0, "retries": 0, "errors": 0,
                "source_hits": 0, "degraded": [], "gates": [],
            })
            kind = str(event.get("kind") or "")
            if kind == "node_start":
                row["title"] = str(event.get("reason") or row["title"])
                row["status"] = "running"
            elif kind == "node_end":
                row["status"] = str(event.get("status") or row["status"])
                if event.get("duration_ms") is not None:
                    row["duration_ms"] = event["duration_ms"]
            elif kind == "call":
                row["calls"] += 1
            elif kind == "source_hit":
                row["source_hits"] += 1
            elif kind == "empty":
                row["empty"] += 1
                misses.append({
                    "node": name, "tool": event.get("tool") or "",
                    "arguments": event.get("arguments") or {},
                    "reason": event.get("reason") or event.get("error") or "空结果",
                })
            elif kind == "gap":
                gaps.append({"node": name, "reason": event.get("reason") or ""})
            elif kind == "retry":
                row["retries"] += 1
            elif kind == "error":
                row["errors"] += 1
                misses.append({
                    "node": name, "tool": event.get("tool") or "",
                    "arguments": event.get("arguments") or {},
                    "reason": event.get("error") or "调用失败",
                })
            elif kind == "degraded":
                reason = str(event.get("reason") or event.get("error") or "")
                row["degraded"].append(reason)
                degraded.append({"node": name, "reason": reason})
            elif kind == "gate":
                gate_row = {"node": name, "gate": event.get("gate") or "",
                            "passed": event.get("passed"), "reason": event.get("reason") or ""}
                row["gates"].append(gate_row)
                gates.append(gate_row)
        totals = {
            "events": len(self.events),
            "calls": sum(row["calls"] for row in nodes.values()),
            "empty": sum(row["empty"] for row in nodes.values()),
            "retries": sum(row["retries"] for row in nodes.values()),
            "errors": sum(row["errors"] for row in nodes.values()),
            "source_hits": sum(row["source_hits"] for row in nodes.values()),
        }
        summary = {
            **self.meta,
            "generated_at": _now(),
            "totals": totals,
            "nodes": list(nodes.values()),
            "gates": gates,
            "degraded": degraded,
            "gaps": gaps,
            "misses": misses,
            "citation_index": self.citation_index(report),
        }
        summary.update(extra or {})
        return summary

    def citation_index(self, report: str = "") -> dict[str, Any]:
        """报告 [cite:N] → 来源命中事件（event_id/回执号），供重放逐条反查。

        优先使用 t4 的 ``source_final`` 事件（来源表在撰写期可能被合并/重编号），
        ``source_hit`` 只作为早期取证事件的兜底。
        """
        by_n: dict[int, dict[str, Any]] = {}
        for event in self.events:
            kind = event.get("kind")
            if kind not in {"source_hit", "source_final"}:
                continue
            try:
                number = int(event.get("source_n"))
            except (TypeError, ValueError):
                continue
            if kind == "source_final" or number not in by_n:
                by_n[number] = event
        cites = sorted({int(item) for item in _CITE_RE.findall(report or "")})
        resolved = {}
        for number in cites:
            event = by_n.get(number)
            if not event:
                continue
            receipts = event.get("receipts") or []
            resolved[str(number)] = {
                "event_id": event["event_id"],
                "receipt": str((receipts[0] if receipts else event.get("receipt")) or ""),
                "tier": str((event.get("details") or {}).get("tier") or event.get("tier") or ""),
            }
        return {
            "cite_total": len(cites),
            "resolved": resolved,
            "unresolved": [number for number in cites if number not in by_n],
        }

    def write_summary(self, extra: dict[str, Any] | None = None,
                      report: str = "") -> dict[str, Any]:
        summary = self.build_summary(extra=extra, report=report)
        self.summary_path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return summary


def load_trace(trace_path: str | Path) -> list[dict[str, Any]]:
    """读取 trace.jsonl；坏行跳过，不因单行损坏丢掉整份证据。"""
    path = Path(trace_path)
    if not path.is_file():
        return []
    events: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if isinstance(payload, dict):
            events.append(payload)
    return events
