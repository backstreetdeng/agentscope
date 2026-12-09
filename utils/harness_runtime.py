"""深研 Harness 执行控制层：节点状态机 + 工具纪律 + JSONL 事件流 + 中间门。

只做执行控制，不改变任何业务判断：

- ``RunStateMachine``：节点 pending/running/succeeded/failed/skipped；收口时把
  未到终态的节点强制写 failed，禁止留 pending；
- ``ToolPolicy`` / ``ToolSpec``：能力白名单、入参 schema 校验、单次超时、
  失败分类与结构化回执；
- ``EventStream``：节点 / 工具 / 门 / 预算每个动作一行 JSONL，前端可直接
  渲染成时间线；
- ``GateRegistry``：注册式中间门，检查函数返回 pass/fail + 理由 + 建议动作；
- ``HarnessRun``：把以上能力串起来，显式预算（工具次数 / 时长 / 无进展 /
  单阶段重试），超限 fail-loud，并落审计摘要（成本、工具分布、缺口、终止原因）。

本模块不依赖具体业务；深研链路的工具 schema 与门禁在
``utils/research_pipeline.py`` 注册。
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

try:  # jsonschema 是项目既有依赖；缺失时在真正调用工具前明确报错
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover - 仅在依赖缺失的环境触发
    Draft202012Validator = None  # type: ignore[assignment]

from tools.capability_contract import ERROR_TYPES, CapabilityError

# ---------------------------------------------------------------------------
# 固定枚举
# ---------------------------------------------------------------------------
NODE_PENDING = "pending"
NODE_RUNNING = "running"
NODE_SUCCEEDED = "succeeded"
NODE_FAILED = "failed"
NODE_SKIPPED = "skipped"
TERMINAL_NODE_STATES = frozenset({NODE_SUCCEEDED, NODE_FAILED, NODE_SKIPPED})

# 终止原因沿用竞品链路已有的四个语义（BUDGET_STEP / BUDGET_TIME /
# STALL_DETECTED / SCHEMA_FAIL），再补充完成、重试耗尽与致命错误。
STOP_COMPLETED = "COMPLETED"
STOP_BUDGET_STEP = "BUDGET_STEP"
STOP_BUDGET_TIME = "BUDGET_TIME"
STOP_STALL = "STALL_DETECTED"
STOP_SCHEMA_FAIL = "SCHEMA_FAIL"
STOP_RETRIES = "RETRY_EXHAUSTED"
STOP_FATAL = "FATAL_ERROR"
STOP_ABORTED = "ABORTED"

# 工具失败分类：与 CapabilityError.error_type 解耦，便于前端聚合。
CLASS_OK = "ok"
CLASS_EMPTY = "empty"
CLASS_INVALID_INPUT = "invalid_input"
CLASS_PERMISSION = "permission_denied"
CLASS_TIMEOUT = "timeout"
CLASS_UPSTREAM = "upstream_error"
CLASS_PARSE = "parse_error"
CLASS_NOT_FOUND = "not_found"
CLASS_UNSUPPORTED = "unsupported"

_RETRYABLE_CLASSES = frozenset({CLASS_TIMEOUT, CLASS_UPSTREAM})
_ERROR_STATUSES = frozenset({"error", "unavailable", "timeout", "data_contract_mismatch",
                             "unsupported", "failed"})
_CLASS_TO_ERROR_TYPE = {
    CLASS_INVALID_INPUT: "invalid_input",
    CLASS_PERMISSION: "unsupported",
    CLASS_TIMEOUT: "timeout",
    CLASS_PARSE: "parse_error",
    CLASS_NOT_FOUND: "not_found",
    CLASS_UNSUPPORTED: "unsupported",
    CLASS_UPSTREAM: "upstream_error",
}


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _clip(text: Any, limit: int = 240) -> str:
    value = str(text or "")
    return value[:limit] + ("…" if len(value) > limit else "")


class HarnessHalt(RuntimeError):
    """预算 / 时长 / 无进展触发的硬中止；调用方应停止继续取证并收口。"""

    def __init__(self, reason: str, message: str = "") -> None:
        self.reason = reason or STOP_ABORTED
        super().__init__(message or self.reason)


class ToolBlocked(RuntimeError):
    """工具无法进入执行：白名单拒绝、缺 schema、入参不合法。"""

    def __init__(self, classification: str, message: str) -> None:
        self.classification = classification
        super().__init__(message)


# ---------------------------------------------------------------------------
# 预算
# ---------------------------------------------------------------------------
@dataclass
class RunBudget:
    """单次 run 的显式预算；默认值在深研入口可被环境变量覆盖。"""

    max_tool_calls: int = 80
    max_runtime_seconds: float = 300.0
    max_stage_retries: int = 1
    retry_backoff_seconds: float = 1.0
    retry_backoff_factor: float = 2.0
    max_retry_backoff_seconds: float = 8.0
    no_progress_limit: int = 3
    tool_timeout_seconds: float = 30.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "max_tool_calls": self.max_tool_calls,
            "max_runtime_seconds": self.max_runtime_seconds,
            "max_stage_retries": self.max_stage_retries,
            "retry_backoff_seconds": self.retry_backoff_seconds,
            "retry_backoff_factor": self.retry_backoff_factor,
            "max_retry_backoff_seconds": self.max_retry_backoff_seconds,
            "no_progress_limit": self.no_progress_limit,
            "tool_timeout_seconds": self.tool_timeout_seconds,
        }


# ---------------------------------------------------------------------------
# 工具 schema / 白名单
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ToolSpec:
    """单个工具的执行约束。``schema`` 必须是 JSON Schema object。"""

    capability: str
    tool: str
    schema: dict[str, Any]
    timeout_seconds: float | None = None
    read_only: bool = True
    max_attempts: int | None = None

    @property
    def key(self) -> tuple[str, str]:
        return (self.capability, self.tool)

    @property
    def label(self) -> str:
        return f"{self.capability}/{self.tool}"


class ToolPolicy:
    """能力白名单 + schema 源。未登记或未授权一律在执行前拒绝。"""

    def __init__(self, specs: Iterable[ToolSpec],
                 allowed: Iterable[tuple[str, str]] | None = None) -> None:
        self.specs: dict[tuple[str, str], ToolSpec] = {spec.key: spec for spec in specs}
        self.allowed: set[tuple[str, str]] = set(allowed) if allowed is not None else set(self.specs)

    def resolve(self, capability: str, tool: str | None) -> ToolSpec:
        capability = str(capability or "").strip()
        tool_name = str(tool or "").strip()
        if not tool_name:
            matches = [spec for key, spec in self.specs.items() if key[0] == capability]
            if len(matches) == 1:
                tool_name = matches[0].tool
        key = (capability, tool_name)
        if key not in self.allowed:
            raise ToolBlocked(
                CLASS_PERMISSION,
                f"工具不在深研白名单：{capability}/{tool_name or '?'}",
            )
        spec = self.specs.get(key)
        if spec is None:
            raise ToolBlocked(
                CLASS_UNSUPPORTED,
                f"工具缺少 schema 登记：{capability}/{tool_name or '?'}",
            )
        if not isinstance(spec.schema, dict) or not spec.schema:
            raise ToolBlocked(
                CLASS_UNSUPPORTED,
                f"工具 schema 未定义：{spec.label}",
            )
        return spec


def validate_payload(schema: dict[str, Any], payload: dict[str, Any]) -> list[str]:
    """返回入参校验错误；空列表表示通过。"""
    if Draft202012Validator is None:  # pragma: no cover
        raise RuntimeError("jsonschema 未安装，无法执行工具入参校验")
    validator = Draft202012Validator(schema)
    errors: list[str] = []
    for error in sorted(validator.iter_errors(payload), key=lambda item: list(item.path)):
        path = ".".join(str(part) for part in error.path) or "$"
        errors.append(f"{path}: {error.message}")
        if len(errors) >= 3:
            break
    return errors


def classify_capability_error(exc: CapabilityError) -> tuple[str, bool]:
    """CapabilityError.error_type → (分类, 是否可重试)。"""
    error_type = str(getattr(exc, "error_type", "") or "upstream_error")
    mapping = {
        "invalid_input": (CLASS_INVALID_INPUT, False),
        "not_configured": (CLASS_PERMISSION, False),
        "auth": (CLASS_PERMISSION, False),
        "unreachable": (CLASS_UPSTREAM, True),
        "timeout": (CLASS_TIMEOUT, True),
        "http_error": (CLASS_UPSTREAM, True),
        "parse_error": (CLASS_PARSE, False),
        "upstream_error": (CLASS_UPSTREAM, True),
        "not_found": (CLASS_NOT_FOUND, False),
        "unsupported": (CLASS_UNSUPPORTED, False),
    }
    return mapping.get(error_type, (CLASS_UPSTREAM, True))


def _classify_payload(data: Any) -> tuple[str, str, bool]:
    """工具返回体 → (status, classification, ok)。异常返回体不抛，保持原调用语义。"""
    if not isinstance(data, dict):
        return "ok", CLASS_OK, True
    status = str(data.get("status") or "").lower()
    if data.get("success") is False or status in _ERROR_STATUSES:
        classification = {
            "timeout": CLASS_TIMEOUT,
            "unsupported": CLASS_UNSUPPORTED,
            "data_contract_mismatch": CLASS_PARSE,
            "unavailable": CLASS_UPSTREAM,
        }.get(status, CLASS_UPSTREAM)
        return status or "error", classification, False
    if status == "empty":
        return "empty", CLASS_EMPTY, False
    for key in ("items", "rows", "results", "records", "releases", "planned", "calendar"):
        value = data.get(key)
        if isinstance(value, list):
            # 空结果不是成功：标 empty 待复核，由上层决定补检索或记缺口。
            return ("empty", CLASS_EMPTY, False) if not value else ("ok", CLASS_OK, True)
    return ("ok", CLASS_OK, True)


@dataclass
class ToolReceipt:
    """一次逻辑工具调用的结构化回执；``data`` 仅供调用方消费，不写事件流。"""

    capability: str
    tool: str
    status: str
    classification: str
    ok: bool
    elapsed_ms: int
    attempts: int = 1
    started_at: str = ""
    finished_at: str = ""
    request_digest: str = ""
    result_summary: str = ""
    error_type: str = ""
    error: str = ""
    retryable: bool = False
    raised: bool = False
    tokens_in: int = 0
    tokens_out: int = 0
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def needs_review(self) -> bool:
        return self.classification == CLASS_EMPTY

    def as_dict(self) -> dict[str, Any]:
        payload = {
            "capability": self.capability,
            "tool": self.tool,
            "status": self.status,
            "classification": self.classification,
            "ok": self.ok,
            "elapsed_ms": self.elapsed_ms,
            "attempts": self.attempts,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "request_digest": self.request_digest,
            "result_summary": self.result_summary,
            "error_type": self.error_type,
            "error": self.error,
            "retryable": self.retryable,
            "raised": self.raised,
            "needs_review": self.needs_review,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
        }
        return payload


def _request_digest(capability: str, tool: str, payload: dict[str, Any]) -> str:
    raw = json.dumps({"capability": capability, "tool": tool, "payload": payload},
                     ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _result_summary(data: Any) -> str:
    if not isinstance(data, dict):
        return f"type={type(data).__name__}"
    summary: dict[str, Any] = {"status": data.get("status") or ("ok" if data.get("success", True) else "error")}
    for key in ("items", "rows", "results", "records", "releases", "planned", "calendar"):
        value = data.get(key)
        if isinstance(value, list):
            summary["item_count"] = len(value)
            if not value:
                summary["status"] = "empty"
                summary["needs_review"] = True
            break
    if summary["status"] == "empty":
        summary["needs_review"] = True
    if isinstance(data.get("receipt"), dict):
        summary["receipt_id"] = data["receipt"].get("receipt_id")
    if data.get("error"):
        summary["error"] = _clip(data.get("error"), 80)
    return _clip(json.dumps(summary, ensure_ascii=False, default=str), 220)


# ---------------------------------------------------------------------------
# 中间门
# ---------------------------------------------------------------------------
@dataclass
class GateResult:
    passed: bool
    name: str = ""
    reason: str = ""
    suggested_action: str = ""
    metrics: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "passed": self.passed,
            "reason": self.reason,
            "suggested_action": self.suggested_action,
            "metrics": dict(self.metrics),
        }


GateCheck = Callable[[dict[str, Any]], GateResult | bool | tuple | dict]


class GateRegistry:
    """注册式中间验证门；检查函数只读 ctx，不直接改业务流程。"""

    def __init__(self) -> None:
        self._checks: dict[str, GateCheck] = {}

    def register(self, name: str, check: GateCheck) -> None:
        key = str(name or "").strip()
        if not key:
            raise ValueError("门禁名称不能为空")
        if key in self._checks:
            raise ValueError(f"门禁重复注册：{key}")
        self._checks[key] = check

    def evaluate(self, name: str, ctx: dict[str, Any]) -> GateResult:
        check = self._checks.get(name)
        if check is None:
            raise KeyError(f"未注册门禁：{name}")
        return _normalize_gate(name, check(ctx))


def _normalize_gate(name: str, value: Any) -> GateResult:
    if isinstance(value, GateResult):
        if not value.name:
            value.name = name
        return value
    if isinstance(value, bool):
        return GateResult(passed=value, name=name)
    if isinstance(value, dict):
        return GateResult(
            passed=bool(value.get("passed")),
            name=str(value.get("name") or name),
            reason=str(value.get("reason") or ""),
            suggested_action=str(value.get("suggested_action") or ""),
            metrics=dict(value.get("metrics") or {}),
        )
    if isinstance(value, (tuple, list)) and value:
        return GateResult(
            passed=bool(value[0]),
            name=name,
            reason=str(value[1]) if len(value) > 1 else "",
            suggested_action=str(value[2]) if len(value) > 2 else "",
        )
    raise TypeError(f"门禁 {name} 返回类型不支持：{type(value).__name__}")


# ---------------------------------------------------------------------------
# 事件流
# ---------------------------------------------------------------------------
class EventStream:
    """JSONL 事件流；每行一个事件，前端可按 seq/ts 还原时间线。"""

    def __init__(self, path: Path | str | None, run_id: str = "") -> None:
        self.run_id = str(run_id or "")
        self.path = Path(path) if path else None
        self.events: list[dict[str, Any]] = []
        self.error = ""
        self._seq = 0
        self._lock = threading.Lock()
        self._fh = None
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self._fh = self.path.open("a", encoding="utf-8")
            except OSError as exc:  # 事件流不可写不能打断取证
                self.error = f"{type(exc).__name__}: {exc}"
                self._fh = None

    def emit(self, event: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
            self._seq += 1
            payload: dict[str, Any] = {
                "ts": _now_iso(),
                "run_id": self.run_id,
                "seq": self._seq,
                "event": event,
            }
            payload.update({key: value for key, value in fields.items() if value is not None})
            self.events.append(payload)
            if self._fh is not None:
                try:
                    self._fh.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
                    self._fh.flush()
                except OSError as exc:
                    self.error = f"{type(exc).__name__}: {exc}"
            return payload

    def close(self) -> None:
        with self._lock:
            if self._fh is not None:
                try:
                    self._fh.close()
                finally:
                    self._fh = None


# ---------------------------------------------------------------------------
# 节点状态机
# ---------------------------------------------------------------------------
@dataclass
class NodeRecord:
    node_id: str
    title: str = ""
    status: str = NODE_PENDING
    attempts: int = 0
    started_at: str = ""
    finished_at: str = ""
    elapsed_ms: int = 0
    reason: str = ""
    summary: str = ""
    terminal_enforced: bool = False
    _started_mono: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "title": self.title,
            "status": self.status,
            "attempts": self.attempts,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_ms": self.elapsed_ms,
            "reason": self.reason,
            "summary": self.summary,
            "terminal_enforced": self.terminal_enforced,
        }


class RunStateMachine:
    """节点状态机；终态只进不出，收口时强制补终态。"""

    def __init__(self, events: EventStream) -> None:
        self.events = events
        self.nodes: dict[str, NodeRecord] = {}

    def begin(self, node_id: str, title: str = "") -> NodeRecord:
        node_id = str(node_id)
        record = self.nodes.get(node_id)
        if record is None:
            record = NodeRecord(node_id=node_id, title=str(title or ""))
            self.nodes[node_id] = record
        elif record.status in TERMINAL_NODE_STATES:
            raise ValueError(f"节点已到终态，不能再次 begin：{node_id}（{record.status}）")
        elif record.status == NODE_RUNNING:
            raise ValueError(f"节点已在运行：{node_id}")
        record.title = record.title or str(title or "")
        record.status = NODE_RUNNING
        record.attempts += 1
        record.started_at = _now_iso()
        record._started_mono = time.monotonic()
        record.finished_at = ""
        record.reason = ""
        self.events.emit("node_start", step=node_id, title=record.title,
                         status=NODE_RUNNING, attempt=record.attempts)
        return record

    def note_attempt(self, node_id: str, attempt: int) -> None:
        record = self.nodes.get(str(node_id))
        if record is None:
            raise KeyError(f"未登记节点：{node_id}")
        record.attempts = max(record.attempts, int(attempt))

    def end(self, node_id: str, status: str, summary: str = "",
            reason: str = "", terminal_enforced: bool = False) -> NodeRecord:
        node_id = str(node_id)
        record = self.nodes.get(node_id)
        if record is None:
            record = NodeRecord(node_id=node_id)
            self.nodes[node_id] = record
        normalized = {
            "completed": NODE_SUCCEEDED,
            "ok": NODE_SUCCEEDED,
            NODE_SUCCEEDED: NODE_SUCCEEDED,
            NODE_FAILED: NODE_FAILED,
            NODE_SKIPPED: NODE_SKIPPED,
        }.get(str(status), NODE_FAILED)
        if record.status in TERMINAL_NODE_STATES and not terminal_enforced:
            raise ValueError(f"节点已到终态，不能重复 end：{node_id}")
        record.status = normalized
        record.summary = _clip(summary, 600)
        record.reason = _clip(reason, 300)
        record.terminal_enforced = bool(terminal_enforced)
        record.finished_at = _now_iso()
        if record._started_mono:
            record.elapsed_ms = int((time.monotonic() - record._started_mono) * 1000)
        self.events.emit(
            "node_end", step=node_id, title=record.title, status=normalized,
            attempt=record.attempts, elapsed_ms=record.elapsed_ms,
            summary=record.summary, reason=record.reason or None,
            terminal_enforced=True if terminal_enforced else None,
        )
        return record

    def finalize_open(self, reason: str) -> list[str]:
        """所有未到终态的节点统一写 failed，返回被强制的节点 id。"""
        forced: list[str] = []
        for node_id, record in self.nodes.items():
            if record.status in TERMINAL_NODE_STATES:
                continue
            forced.append(node_id)
            self.end(
                node_id, NODE_FAILED,
                summary=f"运行终止（{reason}）时节点未收口",
                reason=f"terminal_enforced:{reason}",
                terminal_enforced=True,
            )
        return forced

    @property
    def has_failures(self) -> bool:
        return any(record.status == NODE_FAILED for record in self.nodes.values())

    def snapshot(self) -> dict[str, dict[str, Any]]:
        return {node_id: record.as_dict() for node_id, record in self.nodes.items()}


# ---------------------------------------------------------------------------
# Harness run
# ---------------------------------------------------------------------------
async def _execute_runner(runner: Callable[..., Any], capability: str, tool: str,
                          payload: dict[str, Any]) -> Any:
    if inspect.iscoroutinefunction(runner):
        return await runner(capability, tool, **payload)
    result = await asyncio.to_thread(runner, capability, tool, **payload)
    if inspect.isawaitable(result):
        return await result
    return result


class HarnessRun:
    """单次深研 run 的执行控制器；一个 run_id 一个实例。"""

    def __init__(
        self,
        run_id: str = "",
        *,
        kind: str = "deep_research",
        budget: RunBudget | None = None,
        tool_policy: ToolPolicy | None = None,
        event_path: Path | str | None = None,
        audit_path: Path | str | None = None,
        tool_runner: Callable[..., Any] | None = None,
        gates: GateRegistry | None = None,
    ) -> None:
        self.run_id = str(run_id or f"harness-{uuid.uuid4().hex[:10]}")
        self.kind = str(kind or "run")
        self.budget = budget or RunBudget()
        self.tool_policy = tool_policy or ToolPolicy([])
        self.gates = gates or GateRegistry()
        self.events = EventStream(event_path, self.run_id)
        self.audit_path = Path(audit_path) if audit_path else (
            self.events.path.with_name(self.events.path.stem + "-audit.json")
            if self.events.path else None
        )
        self.state = RunStateMachine(self.events)
        self.tool_runner = tool_runner or _default_tool_runner
        self.started_at = _now_iso()
        self._started_mono = time.monotonic()
        self.stopped = False
        self.termination_reason = ""
        self.halt_message = ""
        self._counter_lock = threading.RLock()
        self.tool_calls = 0
        self.retry_count = 0
        self.progress_streak = 0
        self.current_step = ""
        self.tokens_in = 0
        self.tokens_out = 0
        self.receipts: list[ToolReceipt] = []
        self.gate_results: list[dict[str, Any]] = []
        self.audit: dict[str, Any] | None = None
        self._finished = False
        self.events.emit("run_start", kind=self.kind, budget=self.budget.as_dict())

    # ---- 生命周期 -------------------------------------------------------
    @property
    def elapsed_seconds(self) -> float:
        return max(0.0, time.monotonic() - self._started_mono)

    @property
    def elapsed_ms(self) -> int:
        return int(self.elapsed_seconds * 1000)

    def begin_node(self, node_id: str, title: str = "") -> NodeRecord:
        self.check_budget()
        self.current_step = str(node_id)
        return self.state.begin(node_id, title)

    def end_node(self, node_id: str, status: str, summary: str = "",
                 reason: str = "") -> NodeRecord:
        record = self.state.end(node_id, status, summary, reason)
        if self.current_step == str(node_id):
            self.current_step = ""
        return record

    def add_model_tokens(self, input_tokens: int = 0, output_tokens: int = 0,
                         *, step: str = "") -> None:
        self.tokens_in += max(0, int(input_tokens or 0))
        self.tokens_out += max(0, int(output_tokens or 0))
        self.events.emit("model_tokens", step=step or self.current_step or "run",
                         tokens_in=int(input_tokens or 0), tokens_out=int(output_tokens or 0))

    # ---- 预算 / 停止条件 ------------------------------------------------
    def check_budget(self) -> None:
        with self._counter_lock:
            if self.stopped:
                raise HarnessHalt(self.termination_reason, self.halt_message)
            if self.tool_calls >= self.budget.max_tool_calls:
                self._halt(STOP_BUDGET_STEP,
                           f"工具调用预算耗尽：{self.tool_calls}/{self.budget.max_tool_calls}")
            if self.elapsed_seconds >= self.budget.max_runtime_seconds:
                self._halt(STOP_BUDGET_TIME,
                           f"运行时长超限：{self.elapsed_seconds:.1f}s/"
                           f"{self.budget.max_runtime_seconds:.0f}s")

    def _reserve_tool_call(self) -> None:
        """原子占用一次工具调用额度；并发 gather / 同步骨架都走这里。

        判定与自增必须在同一个锁临界区内完成，不能先调 ``check_budget()``
        再在锁外自增，否则并发任务会同时通过判定而超预算。
        """
        with self._counter_lock:
            if self.stopped:
                raise HarnessHalt(self.termination_reason, self.halt_message)
            if self.tool_calls >= self.budget.max_tool_calls:
                self._halt(
                    STOP_BUDGET_STEP,
                    f"工具调用预算耗尽：{self.tool_calls}/{self.budget.max_tool_calls}",
                )
            if self.elapsed_seconds >= self.budget.max_runtime_seconds:
                self._halt(
                    STOP_BUDGET_TIME,
                    f"运行时长超限：{self.elapsed_seconds:.1f}s/"
                    f"{self.budget.max_runtime_seconds:.0f}s",
                )
            self.tool_calls += 1

    def _halt(self, reason: str, message: str) -> None:
        if not self.stopped:
            self.stopped = True
            self.termination_reason = reason
            self.halt_message = message
            self.events.emit("budget_exceeded", reason=reason, message=message,
                             usage={"tool_calls": self.tool_calls,
                                    "elapsed_ms": self.elapsed_ms})
        raise HarnessHalt(reason, message)

    def note_stage_progress(self, step: str, progressed: bool, detail: str = "") -> None:
        self.progress_streak = 0 if progressed else self.progress_streak + 1
        self.events.emit("progress", step=step, progressed=bool(progressed),
                         streak=self.progress_streak, detail=_clip(detail, 200))
        if (not self.stopped
                and self.progress_streak >= max(1, int(self.budget.no_progress_limit))):
            self._halt(STOP_STALL,
                       f"连续 {self.progress_streak} 个阶段无新增证据（{step}）")

    # ---- 工具调用 -------------------------------------------------------
    async def call_tool(
        self,
        capability: str,
        tool: str | None = None,
        *,
        runner: Callable[..., Any] | None = None,
        timeout_seconds: float | None = None,
        max_attempts: int | None = None,
        **payload: Any,
    ) -> ToolReceipt:
        """执行一次逻辑工具调用；失败也返回回执，不向业务层抛非预算异常。"""
        if self._finished:
            raise RuntimeError("run 已收口，不能再调用工具")
        self.check_budget()
        started_mono = time.monotonic()
        started_at = _now_iso()
        request_digest = _request_digest(capability, tool or "", payload)
        try:
            spec = self.tool_policy.resolve(capability, tool)
        except ToolBlocked as exc:
            receipt = ToolReceipt(
                capability=capability, tool=tool or "", status="blocked",
                classification=exc.classification, ok=False,
                elapsed_ms=int((time.monotonic() - started_mono) * 1000),
                started_at=started_at, finished_at=_now_iso(),
                request_digest=request_digest,
                result_summary=_clip(str(exc), 200),
                error_type=_CLASS_TO_ERROR_TYPE.get(exc.classification, "unsupported"),
                error=_clip(str(exc), 300), raised=True,
            )
            return self._record_receipt(receipt)

        errors = validate_payload(spec.schema, payload)
        if errors:
            receipt = ToolReceipt(
                capability=capability, tool=spec.tool, status="invalid_input",
                classification=CLASS_INVALID_INPUT, ok=False,
                elapsed_ms=int((time.monotonic() - started_mono) * 1000),
                started_at=started_at, finished_at=_now_iso(),
                request_digest=request_digest,
                result_summary=_clip("schema: " + "; ".join(errors), 220),
                error_type="invalid_input",
                error=_clip("入参校验失败：" + "; ".join(errors), 300), raised=True,
            )
            return self._record_receipt(receipt)

        attempt_limit = max(1, int(
            max_attempts
            or spec.max_attempts
            or (1 + self.budget.max_stage_retries if spec.read_only else 1)
        ))
        timeout = float(timeout_seconds or spec.timeout_seconds or self.budget.tool_timeout_seconds)
        receipt: ToolReceipt | None = None
        attempt = 0
        while attempt < attempt_limit:
            attempt += 1
            self._reserve_tool_call()
            call_started = time.monotonic()
            try:
                data = await asyncio.wait_for(
                    _execute_runner(runner or self.tool_runner, capability, spec.tool, payload),
                    timeout=timeout,
                )
            except asyncio.TimeoutError:
                receipt = self._error_receipt(
                    capability, spec.tool, CLASS_TIMEOUT, "timeout",
                    f"单次调用超时（{timeout:g}s）", started_at, request_digest,
                    call_started, attempt, retryable=True,
                )
            except CapabilityError as exc:
                classification, retryable = classify_capability_error(exc)
                receipt = self._error_receipt(
                    capability, spec.tool, classification, exc.error_type,
                    str(exc), started_at, request_digest, call_started, attempt,
                    retryable=retryable,
                )
            except Exception as exc:  # noqa: BLE001 - 统一归类为上游错误
                receipt = self._error_receipt(
                    capability, spec.tool, CLASS_UPSTREAM, "upstream_error",
                    f"{type(exc).__name__}: {exc}", started_at, request_digest,
                    call_started, attempt, retryable=True,
                )
            else:
                status, classification, ok = _classify_payload(data)
                receipt = ToolReceipt(
                    capability=capability, tool=spec.tool, status=status,
                    classification=classification, ok=ok,
                    elapsed_ms=int((time.monotonic() - call_started) * 1000),
                    attempts=attempt, started_at=started_at, finished_at=_now_iso(),
                    request_digest=request_digest,
                    result_summary=_result_summary(data),
                    error_type=("" if ok or classification == CLASS_EMPTY
                                else _payload_error_type(data)),
                    error=("空结果，待复核" if classification == CLASS_EMPTY
                           else ("" if ok else _clip(
                               data.get("error") or data.get("reason") or "", 300))),
                    retryable=False, raised=False, data=data if isinstance(data, dict) else {},
                )
            if receipt.ok:
                return self._record_receipt(receipt)
            if attempt < attempt_limit and receipt.retryable:
                self.retry_count += 1
                self.events.emit("tool_retry", step=self.current_step or "run",
                                 tool=spec.label, attempt=attempt + 1,
                                 error_class=receipt.classification,
                                 reason=receipt.error)
                await self._backoff(attempt)
                continue
            return self._record_receipt(receipt)
        return self._record_receipt(receipt) if receipt else self._blocked_receipt(
            capability, spec.tool, started_mono, started_at, request_digest)

    def call_tool_sync(self, capability: str, tool: str | None = None,
                       **payload: Any) -> ToolReceipt:
        """同步线程入口（章节骨架 runner 使用）。

        只允许在**没有运行中事件循环**的线程调用；已有 loop 时直接报错，
        避免 ``asyncio.run`` 在 FastAPI 等异步进程里抛 ``RuntimeError`` 或
        创建嵌套事件循环。异步上下文请使用 ``await call_tool(...)``。
        """
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.call_tool(capability, tool, **payload))
        raise RuntimeError(
            "call_tool_sync 不能在运行中的事件循环内调用；"
            "请改用 await call_tool(...)"
        )

    def _record_receipt(self, receipt: ToolReceipt) -> ToolReceipt:
        receipt.finished_at = receipt.finished_at or _now_iso()
        self.receipts.append(receipt)
        self.events.emit(
            "tool_call",
            step=self.current_step or "run",
            tool=receipt.capability + "/" + receipt.tool,
            capability=receipt.capability,
            tool_name=receipt.tool,
            status=receipt.status,
            ok=receipt.ok,
            elapsed_ms=receipt.elapsed_ms,
            attempts=receipt.attempts,
            tokens={"input": receipt.tokens_in, "output": receipt.tokens_out},
            result_summary=receipt.result_summary,
            error_class=None if receipt.ok else receipt.classification,
            error=receipt.error or None,
            retryable=None if not receipt.retryable else True,
            needs_review=True if receipt.needs_review else None,
        )
        return receipt

    def _error_receipt(
        self,
        capability: str,
        tool: str,
        classification: str,
        error_type: str,
        error: str,
        started_at: str,
        request_digest: str,
        call_started: float,
        attempt: int,
        *,
        retryable: bool,
    ) -> ToolReceipt:
        return ToolReceipt(
            capability=capability, tool=tool, status="error",
            classification=classification, ok=False,
            elapsed_ms=int((time.monotonic() - call_started) * 1000),
            attempts=attempt, started_at=started_at, finished_at=_now_iso(),
            request_digest=request_digest,
            result_summary=_clip(f"{classification}: {error}", 220),
            error_type=error_type if error_type in ERROR_TYPES else "upstream_error",
            error=_clip(error, 300), retryable=retryable, raised=True,
        )

    def _blocked_receipt(self, capability: str, tool: str, started_mono: float,
                         started_at: str, request_digest: str) -> ToolReceipt:
        receipt = ToolReceipt(
            capability=capability, tool=tool, status="blocked",
            classification=CLASS_UNSUPPORTED, ok=False,
            elapsed_ms=int((time.monotonic() - started_mono) * 1000),
            started_at=started_at, finished_at=_now_iso(),
            request_digest=request_digest, result_summary="工具未执行",
            error_type="unsupported", error="工具未执行", raised=True,
        )
        return self._record_receipt(receipt)

    async def _backoff(self, attempt: int) -> None:
        base = float(self.budget.retry_backoff_seconds or 0)
        if base <= 0:
            return
        delay = min(base * (float(self.budget.retry_backoff_factor or 1) ** max(0, attempt - 1)),
                    float(self.budget.max_retry_backoff_seconds or base))
        self.events.emit("backoff", seconds=round(delay, 3), attempt=attempt)
        await asyncio.sleep(delay)

    # ---- 中间门 ---------------------------------------------------------
    def evaluate_gate(self, name: str, ctx: dict[str, Any]) -> GateResult:
        result = self.gates.evaluate(name, ctx)
        payload = result.as_dict()
        payload["step"] = self.current_step or "run"
        self.gate_results.append(payload)
        self.events.emit(
            "gate", step=payload["step"], gate=result.name, passed=result.passed,
            reason=result.reason or None,
            suggested_action=result.suggested_action or None,
            metrics=result.metrics or None,
        )
        return result

    async def run_stage(
        self,
        step: str,
        title: str,
        fn: Callable[[int, dict[str, Any]], Any],
        *,
        gate: str | None = None,
        ctx: dict[str, Any] | None = None,
        max_attempts: int | None = None,
        strategy_fn: Callable[[GateResult, dict[str, Any], int], dict[str, Any]] | None = None,
    ) -> tuple[str, str]:
        """带生命周期、重试与门禁的阶段执行器。

        - 阶段失败/门禁失败时按 ``max_stage_retries`` 退避重试；
        - ``strategy_fn`` 在门禁失败时返回新策略，传给下一次 ``fn``；
        - 重试耗尽一定写 failed，不会留 pending。
        """
        self.begin_node(step, title)
        attempt_limit = max(1, int(max_attempts or (1 + self.budget.max_stage_retries)))
        strategy: dict[str, Any] = {}
        last_summary = ""
        attempt = 0
        try:
            while attempt < attempt_limit:
                self.check_budget()
                attempt += 1
                if attempt > 1:
                    self.state.note_attempt(step, attempt)
                try:
                    status, summary = await fn(attempt, dict(strategy))
                except HarnessHalt:
                    raise
                except Exception as exc:  # noqa: BLE001 - 阶段异常按失败处理
                    status, summary = "failed", f"{type(exc).__name__}: {exc}"[:200]
                last_summary = str(summary or "")
                if status == "failed":
                    if attempt < attempt_limit:
                        self.retry_count += 1
                        self.events.emit("stage_retry", step=step, attempt=attempt + 1,
                                         reason=last_summary, error_class="stage_failed")
                        await self._backoff(attempt)
                        continue
                    self.end_node(step, NODE_FAILED, last_summary, reason=STOP_RETRIES)
                    return NODE_FAILED, last_summary
                if gate:
                    gate_result = self.evaluate_gate(gate, ctx or {})
                    if not gate_result.passed:
                        if attempt < attempt_limit and strategy_fn is not None:
                            next_strategy = strategy_fn(gate_result, dict(strategy), attempt)
                            if isinstance(next_strategy, dict):
                                strategy = next_strategy
                            self.retry_count += 1
                            self.events.emit(
                                "gate_retry", step=step, gate=gate_result.name,
                                attempt=attempt + 1, reason=gate_result.reason,
                                suggested_action=gate_result.suggested_action,
                                strategy=strategy,
                            )
                            await self._backoff(attempt)
                            continue
                        final_summary = f"gate_failed:{gate_result.name}:{gate_result.reason}"
                        self.end_node(step, NODE_FAILED, final_summary, reason="gate_failed")
                        return NODE_FAILED, final_summary
                final_status = {
                    "completed": NODE_SUCCEEDED,
                    "ok": NODE_SUCCEEDED,
                    NODE_SUCCEEDED: NODE_SUCCEEDED,
                    NODE_SKIPPED: NODE_SKIPPED,
                }.get(str(status), NODE_FAILED)
                self.end_node(step, final_status, last_summary)
                return final_status, last_summary
        except HarnessHalt as exc:
            if self.state.nodes.get(step) and self.state.nodes[step].status == NODE_RUNNING:
                self.end_node(step, NODE_FAILED, str(exc), reason=exc.reason)
            raise
        return NODE_FAILED, last_summary

    # ---- 收口与审计 -----------------------------------------------------
    def _usage(self) -> dict[str, Any]:
        by_tool: dict[str, int] = {}
        by_status: dict[str, int] = {}
        by_class: dict[str, int] = {}
        for receipt in self.receipts:
            label = receipt.capability + "/" + receipt.tool
            by_tool[label] = by_tool.get(label, 0) + 1
            by_status[receipt.status] = by_status.get(receipt.status, 0) + 1
            if not receipt.ok:
                by_class[receipt.classification] = by_class.get(receipt.classification, 0) + 1
        return {
            "tool_calls": self.tool_calls,
            "logical_tool_calls": len(self.receipts),
            "retries": self.retry_count,
            "blocked": sum(1 for item in self.receipts if item.status == "blocked"),
            "timeouts": sum(1 for item in self.receipts if item.classification == CLASS_TIMEOUT),
            "empty": sum(1 for item in self.receipts if item.classification == CLASS_EMPTY),
            "needs_review": sum(1 for item in self.receipts if item.needs_review),
            "errors": sum(1 for item in self.receipts if not item.ok),
            "tool_calls_by_tool": by_tool,
            "tool_calls_by_status": by_status,
            "error_classes": by_class,
            "tokens": {"input": self.tokens_in, "output": self.tokens_out,
                       "total": self.tokens_in + self.tokens_out},
        }

    def build_audit(self, gaps: list[dict[str, Any]] | None = None,
                    unresolved: list[str] | None = None,
                    degraded_reasons: list[str] | None = None) -> dict[str, Any]:
        usage = self._usage()
        reasons = [str(item) for item in (degraded_reasons or []) if str(item).strip()]
        status = "succeeded"
        if self.termination_reason not in ("", STOP_COMPLETED):
            status = "failed"
        elif reasons:
            status = "degraded"
        elif self.state.has_failures:
            status = "partial"
        audit = {
            "run_id": self.run_id,
            "kind": self.kind,
            "status": status,
            "termination_reason": self.termination_reason or STOP_COMPLETED,
            "message": self.halt_message,
            "started_at": self.started_at,
            "finished_at": _now_iso(),
            "elapsed_ms": self.elapsed_ms,
            "budget": self.budget.as_dict(),
            "cost": {
                "tool_calls": self.tool_calls,
                "logical_tool_calls": len(self.receipts),
                "retries": self.retry_count,
                "tokens": usage["tokens"],
                "elapsed_ms": self.elapsed_ms,
            },
            "usage": usage,
            "tool_distribution": usage["tool_calls_by_tool"],
            "nodes": self.state.snapshot(),
            "gates": list(self.gate_results),
            "gaps": list(gaps or []),
            "unresolved": list(unresolved or []),
            "degraded_reasons": reasons,
            "fail_loud": status != "succeeded",
            "event_path": str(self.events.path) if self.events.path else "",
            "audit_path": str(self.audit_path) if self.audit_path else "",
        }
        return audit

    def finish(self, reason: str = STOP_COMPLETED, message: str = "",
               gaps: list[dict[str, Any]] | None = None,
               unresolved: list[str] | None = None,
               degraded_reasons: list[str] | None = None) -> dict[str, Any]:
        if self._finished and self.audit is not None:
            return self.audit
        self._finished = True
        if reason and reason != STOP_COMPLETED:
            self.termination_reason = reason
        elif not self.termination_reason:
            self.termination_reason = STOP_COMPLETED
        if self.termination_reason != STOP_COMPLETED:
            self.stopped = True
            self.halt_message = self.halt_message or message
        forced = self.state.finalize_open(self.termination_reason)
        if forced:
            self.events.emit("terminal_enforced", reason=self.termination_reason,
                             nodes=forced)
        audit = self.build_audit(gaps=gaps, unresolved=unresolved,
                                 degraded_reasons=degraded_reasons)
        self.events.emit("run_end", status=audit["status"],
                         termination_reason=audit["termination_reason"],
                         degraded_reasons=audit["degraded_reasons"] or None,
                         elapsed_ms=audit["elapsed_ms"], usage=audit["usage"])
        self.audit = audit
        if self.audit_path is not None:
            try:
                self.audit_path.parent.mkdir(parents=True, exist_ok=True)
                self.audit_path.write_text(
                    json.dumps(audit, ensure_ascii=False, indent=2, default=str),
                    encoding="utf-8",
                )
            except OSError as exc:
                self.events.error = f"audit_write_failed:{type(exc).__name__}: {exc}"
        self.events.close()
        return audit


def _payload_error_type(data: dict[str, Any]) -> str:
    error_type = str(data.get("error_type") or "")
    return error_type if error_type in ERROR_TYPES else "upstream_error"


def _default_tool_runner(capability: str, tool: str | None, **payload: Any) -> dict[str, Any]:
    """默认走统一能力注册表；延迟导入避免 harness_runtime 导入时拉起全部工具。"""
    from tools.capability_registry import invoke

    return invoke(capability, tool, **payload)
