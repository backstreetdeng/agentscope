"""运行 Harness：统一 trace_id + 成本计量（token / 调用次数 / 耗时）。

为什么需要：竞品对标一轮会跑 DAG 取证 + ReAct 撰写 + 验收，调用散落在多个模块，
没有统一 trace 时无法回答"这一轮花了多少 token、调了多少次工具、卡在哪一段"。
本模块只做计量与落盘，不改变任何业务判断：

- trace_id 统一使用 Skill run_id，`record_tool_call` 自动带上；
- 模型调用从 Agent 事件的 `model_call_end`（input_tokens/output_tokens）累计；
- 工具调用次数与失败数直接从工具审计日志汇总；
- 耗时用单调时钟计算墙钟时长；
- 结果写 outputs/harness-trace.json，供页面/后续自动化读取。
"""
from __future__ import annotations

import contextvars
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

# 并发 run 隔离：trace_id 用 ContextVar，避免两个并发 run 互相覆盖。
# 旧入口未建立上下文时退回模块默认值（空串），行为不变。
_ACTIVE_TRACE_ID: contextvars.ContextVar[str] = contextvars.ContextVar(
    "active_trace_id", default=""
)


def set_active_trace(trace_id: str) -> None:
    _ACTIVE_TRACE_ID.set(str(trace_id or ""))


def get_active_trace_id() -> str:
    return _ACTIVE_TRACE_ID.get()


class RunHarness:
    """单轮运行的计量器；一个 run_id 一个实例。"""

    def __init__(self, trace_id: str, kind: str) -> None:
        self.trace_id = str(trace_id or "")
        self.kind = str(kind or "")
        self.started_monotonic = time.monotonic()
        self.started_at = datetime.now().astimezone().isoformat(timespec="seconds")
        self.model_calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.model_breakdown: dict[str, dict[str, int]] = {}

    def add_model_call(
        self,
        *,
        provider: str = "",
        model: str = "",
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        self.model_calls += 1
        self.input_tokens += max(0, int(input_tokens or 0))
        self.output_tokens += max(0, int(output_tokens or 0))
        key = f"{provider or 'unknown'}/{model or 'unknown'}"
        bucket = self.model_breakdown.setdefault(key, {"calls": 0, "input_tokens": 0, "output_tokens": 0})
        bucket["calls"] += 1
        bucket["input_tokens"] += max(0, int(input_tokens or 0))
        bucket["output_tokens"] += max(0, int(output_tokens or 0))

    def summary(self, tool_events: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        events = tool_events or []
        by_name: dict[str, int] = {}
        for item in events:
            name = str(item.get("name") or "?")
            by_name[name] = by_name.get(name, 0) + 1
        return {
            "trace_id": self.trace_id,
            "kind": self.kind,
            "started_at": self.started_at,
            "elapsed_ms": int((time.monotonic() - self.started_monotonic) * 1000),
            "model_calls": self.model_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.input_tokens + self.output_tokens,
            "models": self.model_breakdown,
            "tool_calls": len(events),
            "tool_calls_by_name": by_name,
            "tool_errors": sum(1 for item in events if item.get("status") == "error"),
        }

    def write(self, path: Path, tool_events: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        path = Path(path)
        payload = self.summary(tool_events)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return payload
