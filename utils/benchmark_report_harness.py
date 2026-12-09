"""报告阶段 harness：工具白名单、剩余预算注入、逐轮 trace 与草稿快照。

对应"报告阶段按 harness 思路工程化"：
- 报告阶段只允许写入型工具（写分章/改章节/任务收口）；search / fetch /
  read_file / crawl 等取数调用在 ``on_acting`` 直接拒绝并记录拒绝事件；
- 每次模型调用前把剩余秒数/剩余轮次注入 system prompt，要求模型收口；
- 每轮记录草稿 hash、增量、耗时与 token 到 JSONL，可回放；
- 预算触顶/停滞/结构不合格时取当前最佳草稿落版本快照，并标注未完成章节。

只负责报告阶段的工程化约束，不生成章节；确定性分章仍走
``utils.benchmark_report_builder.build_split_report_parts`` 的既有接口。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from agentscope.message import TextBlock, ToolResultState
from agentscope.middleware import MiddlewareBase
from agentscope.tool import ToolResponse

# 报告阶段允许的写入型工具：写分章、改章节、任务收口。
# 不包含任何取数/执行工具：search/fetch/read_file/crawl/workspace_list/
# skill_package_inspect/skill_run_script 一律拒绝，避免反复校验空转。
ALLOWED_REPORT_TOOLS = frozenset({
    "workspace_write_text",
    "workspace_append_text",
    "skill_update_task",
    "skill_checkpoint",
    "skill_plan_tasks",
    "skill_copy_asset",
})

# 终止原因（固定枚举，报告 metrics 与快照只用这四个值）。
BUDGET_STEP = "BUDGET_STEP"
BUDGET_TIME = "BUDGET_TIME"
STALL_DETECTED = "STALL_DETECTED"
SCHEMA_FAIL = "SCHEMA_FAIL"
# 报告阶段取数调用被拒绝：独立事件码，不计入任何进度。
BLOCKED_IN_REPORT_PHASE = "BLOCKED_IN_REPORT_PHASE"

# 结构门禁：残留占位符与最少正文字数。
PLACEHOLDER_PATTERN = re.compile(r"\[待补充\]|\bTODO\b|\bN/A\b")
MIN_REPORT_CHARS = 1200

_GUARD_REASON_MAP = {
    "report_timeout": BUDGET_TIME,
    "draft_stall": STALL_DETECTED,
    "no_progress_rounds": STALL_DETECTED,
    "parts_deadline_ratio": STALL_DETECTED,
    "SCHEMA_FAIL": SCHEMA_FAIL,
}


def is_allowed_report_tool(name: str) -> bool:
    """判断工具是否允许在报告阶段执行；兼容带命名空间前缀的写法。"""

    base = str(name or "").strip()
    return any(base == item or base.endswith(item) for item in ALLOWED_REPORT_TOOLS)


def termination_reason_for(guard_reason: str) -> str:
    """把守卫内部原因映射成固定的终止原因枚举。"""

    return _GUARD_REASON_MAP.get(str(guard_reason or ""), STALL_DETECTED)


class ReportBudgetMiddleware(MiddlewareBase):
    """报告阶段中间件：预算注入 + 取数工具拒绝。"""

    def __init__(
        self,
        *,
        deadline: float,
        max_steps: int,
        on_reject: Callable[[str, str], None] | None = None,
    ) -> None:
        self.deadline = float(deadline)
        self.max_steps = max(1, int(max_steps))
        self.on_reject = on_reject or (lambda _name, _reason: None)
        self.steps = 0

    async def on_system_prompt(self, agent: Any, current_prompt: str) -> str:
        remaining_seconds = max(0, int(self.deadline - time.monotonic()))
        remaining_turns = max(0, self.max_steps - self.steps)
        hint = (
            "\n\n<report-stage>\n"
            "当前处于报告阶段：只允许写分章 / 改章节 / 结束报告（写入型工具）；"
            "search、fetch、read_file、crawl 等取数调用会被拒绝执行。\n"
            f"剩余报告预算：{remaining_seconds} 秒；剩余轮次：{remaining_turns}。"
            "请优先把七段报告写完并按结束报告收口。\n"
            "</report-stage>"
        )
        return f"{current_prompt}{hint}"

    async def on_reasoning(
        self,
        agent: Any,
        input_kwargs: dict,
        next_handler: Callable[..., Any],
    ):
        self.steps += 1
        async for event in next_handler(**input_kwargs):
            yield event

    async def on_acting(
        self,
        agent: Any,
        input_kwargs: dict,
        next_handler: Callable[..., Any],
    ):
        tool_call = input_kwargs.get("tool_call")
        name = str(getattr(tool_call, "name", ""))
        if not is_allowed_report_tool(name):
            reason = f"{BLOCKED_IN_REPORT_PHASE}：报告阶段禁止取数调用：{name}"
            try:
                self.on_reject(name, reason)
            except Exception:  # noqa: BLE001 - 拒绝回调失败不得放行取数
                pass
            yield ToolResponse(
                content=[TextBlock(
                    text=(
                        f"<rejected>{reason}。报告阶段只允许写分章/改章节/结束报告，"
                        "请直接用已有证据写报告正文，不要再次调用取数工具。</rejected>"
                    ),
                )],
                state=ToolResultState.DENIED,
            )
            return
        async for item in next_handler(**input_kwargs):
            yield item


def evaluate_report_draft(
    report: str,
    matrix: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """程序化判定草稿：章节齐全、结论有证据指针、无占位符、字数达标。"""

    from utils.benchmark_validation import check_report_conclusions, check_report_sections

    text = str(report or "")
    sections = check_report_sections(text)
    conclusions = check_report_conclusions(text, matrix if isinstance(matrix, dict) else None)
    placeholders = sorted(set(PLACEHOLDER_PATTERN.findall(text)))
    chars = len(re.sub(r"\s+", "", text))
    failed_conclusions = [
        item for item in (conclusions.get("items") or []) if not item.get("passed")
    ]
    problems: list[str] = []
    if not text.strip():
        problems.append("报告正文为空")
    if not sections.get("passed"):
        detail = "、".join(list(sections.get("missing") or []) + list(sections.get("empty") or []))
        problems.append(f"七段结构不齐：{detail}")
    if int(conclusions.get("checked") or 0) <= 0:
        problems.append("未识别到结论条目，无法核对证据指针")
    elif failed_conclusions:
        problems.append(f"{len(failed_conclusions)} 条结论未通过证据/判断校验")
    if placeholders:
        problems.append("残留占位符：" + "、".join(placeholders[:6]))
    if chars < MIN_REPORT_CHARS:
        problems.append(f"正文过短：{chars} 字（要求 ≥{MIN_REPORT_CHARS}）")
    return {
        "passed": not problems,
        "problems": problems,
        "sections": sections,
        "conclusions": conclusions,
        "placeholders": placeholders,
        "chars": chars,
        "missing_sections": list(sections.get("missing") or []),
        "empty_sections": list(sections.get("empty") or []),
    }


def snapshot_report_draft(
    outputs_dir: Path | str,
    text: str,
    *,
    reason: str,
    round_no: int = 0,
    schema: dict[str, Any] | None = None,
) -> Path:
    """把当前最佳草稿落版本快照，并标注未完成章节。"""

    versions = Path(outputs_dir) / "report-versions"
    versions.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    safe_reason = re.sub(r"[^A-Za-z0-9_-]+", "_", str(reason or "draft")).lower()
    path = versions / f"{stamp}-r{int(round_no):03d}-{safe_reason}.md"
    missing = list((schema or {}).get("missing_sections") or [])
    lines = [
        (
            "<!-- report_draft_snapshot: "
            f"reason={reason} round={int(round_no)} "
            f"at={datetime.now().isoformat(timespec='seconds')} -->"
        ),
        "",
        f"> 草稿版本快照（终止原因：{reason}；第 {int(round_no)} 轮）。",
    ]
    if missing:
        lines.append(
            "> 未完成章节：" + "、".join(
                f"{item}（未完成，因预算终止）" for item in missing
            )
        )
    lines.extend(["", str(text or "").strip(), ""])
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


class ReportTrace:
    """逐轮报告 trace：草稿 hash、增量、耗时、token 与工具调用分布。"""

    def __init__(self, path: Path | str, *, max_steps: int) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.max_steps = max(1, int(max_steps))
        self.rounds = 0
        self.tool_counts: dict[str, int] = {}
        self.rejected_counts: dict[str, int] = {}
        self._prev_at: float | None = None
        self._prev_chars = 0
        self.summary: dict[str, Any] = {}

    def _append(self, payload: dict[str, Any]) -> None:
        try:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def record(
        self,
        *,
        round_no: int,
        attempt: int = 1,
        text: str = "",
        tokens_in: int = 0,
        tokens_out: int = 0,
        tools: list[str] | None = None,
        rejected: list[str] | None = None,
        remaining_seconds: int = 0,
    ) -> dict[str, Any]:
        now = time.monotonic()
        elapsed_ms = 0 if self._prev_at is None else int((now - self._prev_at) * 1000)
        self._prev_at = now
        draft = str(text or "")
        chars = len(draft)
        delta = chars - self._prev_chars
        self._prev_chars = chars
        if int(round_no) > self.rounds:
            self.rounds = int(round_no)
        counts: dict[str, int] = {}
        for name in tools or []:
            key = str(name or "")
            if not key:
                continue
            counts[key] = counts.get(key, 0) + 1
            self.tool_counts[key] = self.tool_counts.get(key, 0) + 1
        for name in rejected or []:
            key = str(name or "")
            if key:
                self.rejected_counts[key] = self.rejected_counts.get(key, 0) + 1
        payload = {
            "type": "round",
            "at": datetime.now().isoformat(timespec="seconds"),
            "attempt": int(attempt),
            "round": int(round_no),
            "remaining_seconds": int(remaining_seconds),
            "remaining_turns": max(0, self.max_steps - int(round_no)),
            "draft_sha256": hashlib.sha256(draft.encode("utf-8")).hexdigest()[:16],
            "draft_chars": chars,
            "delta_chars": delta,
            "elapsed_ms": elapsed_ms,
            "input_tokens": int(tokens_in or 0),
            "output_tokens": int(tokens_out or 0),
            "tool_calls": counts,
            "rejected_calls": [str(item) for item in (rejected or [])],
        }
        self._append(payload)
        return payload

    def finalize(
        self,
        *,
        reason: str,
        snapshot_path: Path | str = "",
        schema: dict[str, Any] | None = None,
        rounds: int | None = None,
    ) -> dict[str, Any]:
        payload = {
            "type": "final",
            "at": datetime.now().isoformat(timespec="seconds"),
            "termination_reason": str(reason or ""),
            "snapshot": str(snapshot_path or ""),
            "rounds": int(rounds if rounds is not None else self.rounds),
            "tool_call_counts": dict(self.tool_counts),
            "rejected_tool_counts": dict(self.rejected_counts),
            "schema_passed": bool((schema or {}).get("passed")),
            "schema_problems": list((schema or {}).get("problems") or []),
        }
        self._append(payload)
        self.summary = payload
        return payload
