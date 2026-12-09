"""报告阶段进度守卫：模型迟迟不按分章格式交付时，切换到确定性分章。

判据：
1. 草稿（分章稿 + 助手正文）连续 ``draft_stall_rounds``（默认 2）轮字节数与
   hash 均无变化，立即 STALL 收口；
2. 「时间」辅判据：报告预算用掉 ``parts_deadline_ratio``（默认 45%）且仍
   没有 ``working/report-parts``，立即切换；
3. 「连续无写入」辅判据，默认 16 轮（区间 12~16，``DEFAULT_NO_PROGRESS_ROUNDS``）。

进度只认**写入型工具**和**产物文件变化**：``report-parts`` 分章稿、
``working/matrix-part*``、``cells*``、``merge_matrix*``、``so_what*`` 等。
只读调用（``workspace_list``、``skill_package_inspect`` 等）不代表分章推进，
不得计入进度——否则模型反复只读空转时守卫永远不会触发（历史同题 40 轮里
29 次 ``workspace_list``、19 次 ``skill_package_inspect`` 却没写出任何分章）。

写操作在途时必须延后：模型刚发出 ``workspace_write_text`` 等写调用、结果尚未
返回时不能切断，否则会丢掉最后一批分章。调用方通过 ``writes_in_flight`` 告知；
守卫在写操作完成后的下一轮再判，并把延后轮次记入决策。

只负责判定与计时，不生成章节；确定性分章仍走
``utils.benchmark_report_builder.build_split_report_parts`` 的既有接口。
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import asdict, dataclass
from pathlib import Path

# 写入型工具：只有这些调用被视为报告段真实进度。只读调用（列表、包检查、
# 读文件等）一律不计入，避免模型反复只读空转时守卫永不触发。
WRITE_TOOL_NAMES = ("workspace_write_text", "workspace_append_text", "skill_run_script")
# 「连续无写入」阈值：12~16 轮区间；取上界 16，远低于原 96 轮，同时给
# 模型留出先读后写的余量。只读调用不再重置该计数。
DEFAULT_NO_PROGRESS_ROUNDS = 16
# 草稿连续无实质变化轮数：模型在两次长写调用之间可能隔数轮只读思考，
# 2 轮过短（历史事故：第 7 轮、写操作在途时按 draft_stall 切断，丢掉 5 个
# 已写好的分章）。取 4，并要求写操作不在途才允许按草稿停滞切换。
DEFAULT_DRAFT_STALL_ROUNDS = 4
# 时间判据的活跃宽限：模型单轮生成/一次写操作可能持续数十秒，
# 距上次写入或产物变化不足该时长时不得按时间切断。
DEFAULT_PROGRESS_IDLE_SECONDS = 60
# 时间判据还要求「至少一整轮没有进度」，避免在刚产出完的同一轮切断。
DEFAULT_PROGRESS_GRACE_ROUNDS = 1
# 报告段会写入工作区的矩阵分片/合并脚本，均视为真实进度。
PROGRESS_PATTERNS = (
    "matrix*.json",
    "matrix*.txt",
    "cells*.json",
    "cells*.txt",
    "merge_matrix*",
    "so_what*.json",
    "so_what*.txt",
)


def is_write_tool(name: str) -> bool:
    """判断工具名是否写入型；兼容带 MCP/命名空间前缀的写法。"""

    base = str(name or "").strip()
    return any(base == item or base.endswith(item) for item in WRITE_TOOL_NAMES)


@dataclass
class ReportGuardDecision:
    triggered: bool
    reason: str = ""
    message: str = ""
    round: int = 0
    elapsed_ms: int = 0
    budget_seconds: int = 0
    parts_count: int = 0
    writes_in_flight: bool = False
    deferred_from_round: int = 0


class ReportProgressGuard:
    def __init__(
        self,
        *,
        budget_seconds: int,
        parts_dir: Path | str,
        no_progress_rounds: int = DEFAULT_NO_PROGRESS_ROUNDS,
        parts_deadline_ratio: float = 0.45,
        progress_dir: Path | str | None = None,
        watched_files: list[Path | str] | None = None,
        progress_idle_seconds: int = DEFAULT_PROGRESS_IDLE_SECONDS,
        progress_grace_rounds: int = DEFAULT_PROGRESS_GRACE_ROUNDS,
        draft_stall_rounds: int = DEFAULT_DRAFT_STALL_ROUNDS,
        clock=None,
    ) -> None:
        self.budget_seconds = max(1, int(budget_seconds))
        self.parts_dir = Path(parts_dir)
        # 工作区矩阵分片目录：与分章目录分开观测，避免把中间产物当成交付物。
        self.progress_dir = Path(progress_dir) if progress_dir else None
        self.watched_files = [Path(item) for item in (watched_files or [])]
        self.no_progress_rounds = max(1, int(no_progress_rounds))
        self.parts_deadline_ratio = min(1.0, max(0.05, float(parts_deadline_ratio)))
        self.progress_idle_seconds = max(0, int(progress_idle_seconds))
        self.progress_grace_rounds = max(0, int(progress_grace_rounds))
        # 草稿连续无实质变化轮数：默认 4 轮，且写操作在途时不得触发，
        # 避免把两次长写调用之间的正常思考间隔误判成 STALL。
        self.draft_stall_rounds = max(1, int(draft_stall_rounds))
        self._clock = clock or time.monotonic
        self.started = float(self._clock())
        self.last_progress_round = 0
        self.last_progress_at = self.started
        self.last_write_activity_at = self.started
        self.last_round = 0
        # 与 _progress_signature() 的空值形状一致，避免首轮被误判成「有新进度」。
        self._signature: tuple = ((), ())
        self._draft_signature: tuple | None = None
        self._stall_rounds = 0
        self._deferred_from_round = 0
        self.decision: ReportGuardDecision | None = None

    # ---- 观测 ----

    def _parts_signature(self) -> tuple:
        if not self.parts_dir.is_dir():
            return ()
        rows = []
        for path in sorted(self.parts_dir.glob("*.md")):
            try:
                stat = path.stat()
            except OSError:
                continue
            rows.append((path.name, int(stat.st_size), int(stat.st_mtime_ns)))
        return tuple(rows)

    def _shard_signature(self) -> tuple:
        """工作区矩阵分片、cells 与合并脚本；只取文件元信息，不读内容。"""

        rows: list[tuple[str, int, int]] = []
        if self.progress_dir is not None and self.progress_dir.is_dir():
            for path in sorted(self.progress_dir.iterdir()):
                if not path.is_file():
                    continue
                if not any(path.match(pattern) for pattern in PROGRESS_PATTERNS):
                    continue
                try:
                    stat = path.stat()
                except OSError:
                    continue
                rows.append((path.name, int(stat.st_size), int(stat.st_mtime_ns)))
        for path in self.watched_files:
            try:
                stat = path.stat()
            except OSError:
                continue
            rows.append((str(path), int(stat.st_size), int(stat.st_mtime_ns)))
        return tuple(rows)

    def _progress_signature(self) -> tuple:
        return (self._parts_signature(), self._shard_signature())

    def _parts_count(self) -> int:
        return len(self._parts_signature())

    def observe(
        self,
        round_no: int,
        *,
        writes_in_flight: bool = False,
        write_activity_at: float | None = None,
        draft_text: str | None = None,
        artifact_ready: bool = False,
    ) -> ReportGuardDecision | None:
        """每轮结束调用；命中阈值返回切换决策，否则返回 None。

        ``writes_in_flight=True`` 表示本轮模型已发出写操作但结果未回，
        此时即使命中阈值也只记录延后，不在写操作在途时切断。
        ``write_activity_at`` 是本轮最近一次**写入型**工具调用的单调时钟时间；
        只读调用不得传入，否则会把空转误当成进度。
        ``draft_text`` 是当前报告草稿（分章稿 + 助手正文），按字节数与
        hash 判定是否发生实质变化；连续 ``draft_stall_rounds`` 轮不变即 STALL。
        ``artifact_ready=True`` 表示模型已把可用报告正文落盘到 outputs
        （benchmark-report*.md）；此时后续的 task 更新/校验轮次属于正常收口，
        不得按「无写入」切断，交给报告超时兜底。
        """
        self.last_round = max(self.last_round, int(round_no))
        signature = self._progress_signature()
        now = float(self._clock())
        if signature != self._signature:
            self._signature = signature
            self.last_progress_round = self.last_round
            self.last_progress_at = now
        if write_activity_at is not None and write_activity_at > self.last_progress_at:
            # 只有写入型工具调用才算进度；只读查询不计入。
            self.last_progress_at = write_activity_at
            self.last_progress_round = self.last_round
            self.last_write_activity_at = write_activity_at

        # 草稿变化判据：字节数 + hash；文件签名变化同样算实质进度。
        # 调用方未提供草稿（draft_text=None）时退回旧的轮次/时间判据。
        if draft_text is not None:
            draft = str(draft_text)
            # 只看草稿：分章稿文件签名 + 正文字节/hash。矩阵分片写入不算草稿进度，
            # 否则模型可以用「每轮写一个分片」无限延长报告阶段。
            draft_signature = (
                signature[0],
                len(draft),
                hashlib.sha256(draft.encode("utf-8")).hexdigest()[:16],
            )
            if self._draft_signature is None or draft_signature != self._draft_signature:
                self._draft_signature = draft_signature
                self._stall_rounds = 0
                self.last_progress_round = self.last_round
                self.last_progress_at = now
            else:
                self._stall_rounds += 1

        elapsed_ms = int((now - self.started) * 1000)
        parts_count = len(signature[0])
        idle_seconds = now - self.last_progress_at
        idle_rounds = self.last_round - self.last_progress_round
        # 距上次写入型调用的空闲秒数：草稿停滞判据要求写入已真正安静下来，
        # 模型刚发出写调用（结果未回）不算停滞。
        write_idle_seconds = now - self.last_write_activity_at

        # 主判据：草稿连续无实质变化（字节/章节/hash 均不变），且写操作不在途、
        # 距上次写入型调用已超过进度空闲宽限——两个长写调用之间的正常间隔不得切断。
        draft_stalled = (
            draft_text is not None
            and self._stall_rounds >= self.draft_stall_rounds
            and not writes_in_flight
            and write_idle_seconds >= self.progress_idle_seconds
        )
        # 时间判据：只在尚无分章稿、且已经一段时间没有任何产出/工具调用时启用。
        deadline_hit = (
            parts_count == 0
            and elapsed_ms >= self.budget_seconds * self.parts_deadline_ratio * 1000
            and idle_rounds >= self.progress_grace_rounds
            and idle_seconds >= self.progress_idle_seconds
        )
        # 辅判据：连续无写入型调用或产物变化。
        stalled = idle_rounds >= self.no_progress_rounds

        reason = ""
        message = ""
        if draft_stalled:
            reason = "draft_stall"
            message = (
                f"报告草稿连续 {self._stall_rounds} 轮无实质变化"
                f"（字节数与 hash 均未变，第 {self.last_round} 轮触发）"
            )
        elif deadline_hit:
            reason = "parts_deadline_ratio"
            message = (
                f"报告预算已用 {elapsed_ms / 1000:.0f}s"
                f"（>{int(self.parts_deadline_ratio * 100)}%），"
                f"且已连续 {idle_rounds} 轮 / {idle_seconds:.0f}s 无新增产出"
                f"（report-parts 与矩阵分片均无变化），仍未产出 report-parts"
            )
        elif stalled:
            reason = "no_progress_rounds"
            message = (
                f"连续 {self.no_progress_rounds} 轮没有写入型工具调用或产物变化"
                f"（第 {self.last_round} 轮触发）"
            )

        if not reason:
            self._deferred_from_round = 0
            return None
        if artifact_ready:
            # 已有可交付正文落盘：不再用「分章目录为空/连续无写入」切断。
            # 真实产物优先于中间目录参数；后续由报告超时或模型自然结束收口。
            self._deferred_from_round = 0
            return None

        if writes_in_flight and reason:
            # 写操作在途时一律延后判定：包括草稿停滞在内，任何判据都可能在
            # 模型刚发出写调用、结果尚未返回时误报。延后到写结果回来再判。
            if not self._deferred_from_round:
                self._deferred_from_round = self.last_round
            return None

        self.decision = ReportGuardDecision(
            triggered=True, reason=reason, message=message,
            round=self.last_round, elapsed_ms=elapsed_ms,
            budget_seconds=self.budget_seconds, parts_count=parts_count,
            writes_in_flight=writes_in_flight,
            deferred_from_round=self._deferred_from_round,
        )
        return self.decision

    def as_dict(self) -> dict:
        decision = asdict(self.decision) if self.decision else {}
        return {
            "budget_seconds": self.budget_seconds,
            "no_progress_rounds": self.no_progress_rounds,
            "parts_deadline_ratio": self.parts_deadline_ratio,
            "progress_idle_seconds": self.progress_idle_seconds,
            "progress_grace_rounds": self.progress_grace_rounds,
            "draft_stall_rounds": self.draft_stall_rounds,
            "draft_stall_basis": {
                "rule": "连续 N 轮草稿无变化 + 写操作不在途 + 距上次写入超过空闲宽限",
                "writes_in_flight_blocks": True,
            },
            "draft_unchanged_rounds": self._stall_rounds,
            "no_progress_rounds_basis": {
                "rule": "只统计写入型工具与产物文件变化；只读调用不计入",
                "range": [12, 16],
            },
            "last_progress_round": self.last_progress_round,
            "last_round": self.last_round,
            "decision": decision,
        }
