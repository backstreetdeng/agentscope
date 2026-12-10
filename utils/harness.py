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

import contextlib
import contextvars
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

# 竞品对标九段成本归因（顺序即流程顺序）；报告装配/校验/未归因单列，不摊派。
BENCHMARK_STAGES: tuple[str, ...] = (
    "入口与运行态",
    "题面解析",
    "板块裁剪",
    "DAG建图冻结",
    "知识库强制gate",
    "三级检索",
    "节点内ReAct",
    "板块复盘reflection",
    "证据治理",
    "报告装配",
    "校验",
    "未归因",
)
COST_CNY_PER_MILLION = 25.0

# 并发 run 隔离：trace_id 用 ContextVar，避免两个并发 run 互相覆盖。
# 旧入口未建立上下文时退回模块默认值（空串），行为不变。
_ACTIVE_TRACE_ID: contextvars.ContextVar[str] = contextvars.ContextVar(
    "active_trace_id", default=""
)
_ACTIVE_STAGE: contextvars.ContextVar[str] = contextvars.ContextVar(
    "active_benchmark_stage", default=""
)
_ACTIVE_HARNESS: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "active_harness", default=None
)
# 线程间兜底：DAG/报告可能跑在常驻事件循环线程，ContextVar 不一定跨线程继承。
_DEFAULT_HARNESS: Any = None


def set_active_trace(trace_id: str) -> None:
    _ACTIVE_TRACE_ID.set(str(trace_id or ""))


def get_active_trace_id() -> str:
    return _ACTIVE_TRACE_ID.get()


def set_active_harness(harness: Any) -> None:
    global _DEFAULT_HARNESS
    _DEFAULT_HARNESS = harness
    _ACTIVE_HARNESS.set(harness)


def get_active_harness() -> Any:
    return _ACTIVE_HARNESS.get() or _DEFAULT_HARNESS


def get_active_stage() -> str:
    return _ACTIVE_STAGE.get()


@contextlib.contextmanager
def stage_scope(name: str):
    """标记后续模型/工具调用归属的阶段，退出后恢复。"""

    token = _ACTIVE_STAGE.set(str(name or ""))
    try:
        yield
    finally:
        _ACTIVE_STAGE.reset(token)


def touch_stage(name: str) -> None:
    """记录阶段触碰（无模型/工具调用但需要计耗时的确定性阶段）。"""

    harness = get_active_harness()
    if harness is not None:
        harness.touch_stage(name)


def record_agent_usage(reply: Any, stage: str) -> None:
    """把一次 Agent 回复的 usage 记到指定阶段；无 usage 时只记调用次数。"""

    harness = get_active_harness()
    if harness is None:
        return
    usage = getattr(reply, "usage", None)
    harness.add_model_call(
        input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
        output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
        stage=stage,
    )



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
        self.stage_stats: dict[str, dict[str, Any]] = {
            name: self._blank_stage() for name in BENCHMARK_STAGES
        }

    @staticmethod
    def _blank_stage() -> dict[str, Any]:
        return {
            "model_calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "tool_calls": 0,
            "elapsed_ms": 0,
            "_started": 0.0,
        }

    def touch_stage(self, stage: str) -> None:
        name = str(stage or "未归因")
        bucket = self.stage_stats.setdefault(name, self._blank_stage())
        now = time.monotonic()
        if not bucket["_started"]:
            bucket["_started"] = now
        bucket["elapsed_ms"] = int((now - bucket["_started"]) * 1000)

    def add_model_call(
        self,
        *,
        provider: str = "",
        model: str = "",
        input_tokens: int = 0,
        output_tokens: int = 0,
        stage: str = "",
    ) -> None:
        self.model_calls += 1
        self.input_tokens += max(0, int(input_tokens or 0))
        self.output_tokens += max(0, int(output_tokens or 0))
        key = f"{provider or 'unknown'}/{model or 'unknown'}"
        bucket = self.model_breakdown.setdefault(key, {"calls": 0, "input_tokens": 0, "output_tokens": 0})
        bucket["calls"] += 1
        bucket["input_tokens"] += max(0, int(input_tokens or 0))
        bucket["output_tokens"] += max(0, int(output_tokens or 0))
        stage_name = str(stage or get_active_stage() or "未归因")
        self.touch_stage(stage_name)
        item = self.stage_stats[stage_name]
        item["model_calls"] += 1
        item["input_tokens"] += max(0, int(input_tokens or 0))
        item["output_tokens"] += max(0, int(output_tokens or 0))
        item["total_tokens"] = item["input_tokens"] + item["output_tokens"]

    @staticmethod
    def stage_for_tool(name: str) -> str:
        """工具名→九段归属；无法确定时返回未归因，不做摊派。"""

        tool = str(name or "")
        if tool == "board_react":
            return "节点内ReAct"
        if tool.startswith(("benchmark_matrix_", "benchmark_evidence", "benchmark_dag")):
            return "证据治理"
        if tool.startswith(("benchmark_report_", "workspace_")):
            return "报告装配"
        if tool.startswith("data_source_"):
            return "入口与运行态"
        if tool.startswith(("miit_", "knowledge_", "unified_", "any_", "searxng_",
                            "tavily_", "agent_reach_", "web_fetch")) \
                or tool in ("benchmark_policy_documents", "benchmark_monthly_sales"):
            return "三级检索"
        return "未归因"

    def summary(self, tool_events: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        events = tool_events or []
        by_name: dict[str, int] = {}
        for item in events:
            name = str(item.get("name") or "?")
            by_name[name] = by_name.get(name, 0) + 1
            stage = str(item.get("stage") or self.stage_for_tool(name))
            bucket = self.stage_stats.setdefault(stage, self._blank_stage())
            bucket["tool_calls"] += 1
            self.touch_stage(stage)
        stages: dict[str, dict[str, Any]] = {}
        for name, bucket in self.stage_stats.items():
            total = bucket["input_tokens"] + bucket["output_tokens"]
            stages[name] = {
                "model_calls": bucket["model_calls"],
                "input_tokens": bucket["input_tokens"],
                "output_tokens": bucket["output_tokens"],
                "total_tokens": total,
                "cost_cny": round(total * COST_CNY_PER_MILLION / 1_000_000, 4),
                "tool_calls": bucket["tool_calls"],
                "elapsed_ms": bucket["elapsed_ms"],
            }
        return {
            "trace_id": self.trace_id,
            "kind": self.kind,
            "started_at": self.started_at,
            "elapsed_ms": int((time.monotonic() - self.started_monotonic) * 1000),
            "model_calls": self.model_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.input_tokens + self.output_tokens,
            "cost_cny": round(
                (self.input_tokens + self.output_tokens) * COST_CNY_PER_MILLION / 1_000_000, 4
            ),
            "models": self.model_breakdown,
            "stage_costs": stages,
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
