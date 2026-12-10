"""竞品对标后台任务（durable benchmark jobs）。

设计目标：HTTP 请求只负责提交，执行在独立 worker 线程里完成，浏览器关闭或
连接断开都不会终止任务。每个 job 落盘到 ``runtime/benchmark-jobs/<job_id>.json``，
事件流另外追加到 ``<job_id>.events.jsonl``，``GET /api/benchmark/jobs/<id>/events?after=<seq>``
可以按序号断点续拉。

状态机（status）：
    queued -> running -> completed | blocked | failed | cancelled | needs_repair
``needs_repair`` 表示阶段超时/异常但检查点保留，可调用 resume 凭 run_id 续跑；
``blocked`` 表示报告门禁未通过，按既有产品语义不算交付；``cancelled`` 只来自
显式取消，且不会伪造 final 事件。
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
import queue
import re
from threading import Event, Lock, Thread
import time
import traceback
from typing import Any, Callable
from uuid import uuid4

from skill_runtime.harness_state import transition_state

JOB_ID_RE = re.compile(r"^bm-\d{8}-\d{6}-[a-f0-9]{8}$")

# 事件量大且前端不渲染的类型：仍然落 events.jsonl，但合并写 job.json。
_COALESCED_EVENTS = {"reasoning_delta", "heartbeat"}


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class BenchmarkJobCancelled(RuntimeError):
    """任务被显式取消；与失败区分，不产生交付物。"""


class BenchmarkJobManager:
    TERMINAL_STATUSES = {
        "completed", "blocked", "failed", "cancelled", "needs_repair",
    }

    def __init__(
        self,
        root: Path | str,
        executor: Callable[..., Any],
        *,
        concurrency: int | None = None,
        on_terminal: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.executor = executor
        self.on_terminal = on_terminal
        env_value = os.getenv("BENCHMARK_JOB_CONCURRENCY", "")
        if concurrency is None:
            try:
                concurrency = int(env_value) if env_value else 1
            except ValueError:
                concurrency = 1
        self.concurrency = max(1, int(concurrency))
        self._lock = Lock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._threads: dict[str, Thread] = {}
        self._active_runs: set[str] = set()
        self._cancel_events: dict[str, Event] = {}
        self._futures: dict[str, Any] = {}
        self._last_write: dict[str, float] = {}
        self._write_failed: set[str] = set()
        self._terminal_notified: set[str] = set()
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._workers: list[Thread] = []
        self._load_existing()

    # ------------------------------------------------------------------ 持久化
    def _job_path(self, run_id: str) -> Path:
        return self.root / f"{run_id}.json"

    def _events_path(self, run_id: str) -> Path:
        return self.root / f"{run_id}.events.jsonl"

    def _load_existing(self) -> None:
        for path in self.root.glob("bm-*.json"):
            run_id = path.stem
            if not JOB_ID_RE.fullmatch(run_id):
                continue
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(state, dict) or state.get("job_id") != run_id:
                continue
            events = self._read_events_file(run_id)
            if events:
                state["events"] = events
                state["seq"] = max(int(item.get("seq", 0)) for item in events)
            state.setdefault("events", [])
            state.setdefault("seq", 0)
            state["created_ts"] = time.monotonic()
            self._jobs[run_id] = state

    def _read_events_file(self, run_id: str) -> list[dict[str, Any]]:
        path = self._events_path(run_id)
        if not path.is_file():
            return []
        events: list[dict[str, Any]] = []
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        item = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(item, dict):
                        events.append(item)
        except OSError:
            return []
        return events

    # job.json 只保留最近这段事件，完整历史以 events.jsonl 为准（避免长报告
    # 每秒重写数 MB 的增量思考事件）。
    _JSON_EVENT_TAIL = 200
    # 快照硬上限：超过就继续砍事件，绝不让 job.json 长到 os.replace 失败。
    _MAX_SNAPSHOT_BYTES = 1_500_000
    _MAX_EVENT_TEXT = 4000
    # result 里的调试大对象不进快照：DAG/tool_events 已落 outputs，检索链可从运行目录读。
    _RESULT_HEAVY_KEYS = {"dag", "tool_events", "retrieval_chain", "report_check"}

    def _write(self, state: dict[str, Any]) -> bool:
        """原子写快照；失败必须收口为 failed 并尽力落最小快照，绝不静默。"""

        run_id = state["job_id"]
        if run_id in self._write_failed:
            return False
        try:
            self._write_snapshot(self._snapshot(state))
            self._last_write[run_id] = time.monotonic()
            return True
        except BaseException as exc:  # noqa: BLE001 - 快照失败不能留在 running
            self._handle_write_failure(state, exc)
            return False

    def _compact(self, value: Any, depth: int = 0) -> Any:
        """截断事件里的大字段，磁盘快照只保恢复所需，完整历史在 events.jsonl。"""

        if isinstance(value, str):
            if len(value) <= self._MAX_EVENT_TEXT:
                return value
            return value[: self._MAX_EVENT_TEXT] + "…(截断)"
        if depth >= 6:
            return "…(层级过深)"
        if isinstance(value, dict):
            return {
                str(key): self._compact(item, depth + 1)
                for key, item in value.items()
                if key not in ("events", "dag")
            }
        if isinstance(value, (list, tuple)):
            return [self._compact(item, depth + 1) for item in list(value)[:100]]
        return value

    def _snapshot(self, state: dict[str, Any]) -> dict[str, Any]:
        snapshot = {key: value for key, value in state.items() if key != "events"}
        events = state.get("events") or []
        snapshot["events"] = [
            self._compact(item) for item in events[-self._JSON_EVENT_TAIL:]
        ]
        snapshot["event_count"] = len(events)
        result = state.get("result")
        if isinstance(result, dict):
            compact = {
                key: self._compact(value)
                for key, value in result.items()
                if key not in self._RESULT_HEAVY_KEYS
            }
            dag = result.get("dag")
            if isinstance(dag, dict):
                compact["dag_summary"] = {
                    "status": dag.get("status"),
                    "nodes": len(dag.get("nodes") or []),
                    "coverage_missing": dag.get("coverage_missing") or [],
                    "artifact": "outputs/benchmark-dag.json",
                }
            snapshot["result"] = compact
        else:
            snapshot["result"] = self._compact(result)
        # 硬上限：事件从最旧的开始砍，直到快照回到可控体积。
        while snapshot["events"]:
            payload = json.dumps(snapshot, ensure_ascii=False, default=str)
            if len(payload.encode("utf-8")) <= self._MAX_SNAPSHOT_BYTES:
                break
            snapshot["events"] = snapshot["events"][max(1, len(snapshot["events"]) // 2):]
        return snapshot

    def _write_snapshot(self, snapshot: dict[str, Any]) -> None:
        path = self._job_path(snapshot["job_id"])
        temporary = path.with_suffix(".json.tmp")
        try:
            temporary.write_text(
                json.dumps(snapshot, ensure_ascii=False, default=str, indent=2),
                encoding="utf-8",
            )
            # Windows 上监控端/读端短暂读文件会让 os.replace 报 WinError 5；
            # 这是共享冲突而非磁盘错误，短暂退避重试，不能把运行中的 job 直接判死。
            for attempt in range(6):
                try:
                    temporary.replace(path)
                    break
                except PermissionError:
                    if attempt == 5:
                        raise
                    time.sleep(0.05 * (2 ** attempt))
        except BaseException:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def _handle_write_failure(
        self, state: dict[str, Any], error: BaseException,
    ) -> None:
        run_id = state["job_id"]
        self._write_failed.add(run_id)
        message = f"快照写入失败：{type(error).__name__}: {error}"
        state["error"] = {
            "type": "snapshot_write_failed",
            "message": message[:1000],
            "stage": "persist",
        }
        if state.get("status") not in self.TERMINAL_STATUSES:
            self._transition(
                state, "failed", who="BenchmarkJobManager._write",
                why=message[:300], evidence=[{"stage": "persist"}],
            )
            state["phase"] = "failed"
        state["updated_at"] = _now()
        persisted = self._append_locked(state, {
            "type": "error",
            "stage": "persist",
            "failed": True,
            "message": message[:500],
            "traceback": "".join(
                traceback.format_exception(type(error), error, error.__traceback__)
            )[-4000:],
        })
        # 最小快照：去掉 events/result，只留任务状态与这条错误，保证磁盘不再是 running。
        minimal = {
            key: value for key, value in state.items() if key not in ("events", "result")
        }
        minimal["events"] = [self._compact(persisted)]
        minimal["event_count"] = len(state.get("events") or [])
        try:
            self._write_snapshot(minimal)
        except BaseException:  # noqa: BLE001 - 最小快照也失败时至少保留内存态与堆栈
            traceback.print_exc()
        self._notify_terminal(run_id)

    def _append_jsonl(self, run_id: str, event: dict[str, Any]) -> None:
        try:
            with self._events_path(run_id).open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
        except OSError:
            # 事件落盘失败不影响任务本身；内存态仍然可用。
            pass

    # ------------------------------------------------------------------ 事件
    @staticmethod
    def _normalize(event: dict[str, Any]) -> dict[str, Any]:
        return json.loads(json.dumps(event, ensure_ascii=False, default=str))

    def _append_locked(self, state: dict[str, Any], event: dict[str, Any]) -> dict[str, Any]:
        seq = int(state.get("seq", 0)) + 1
        enriched = self._normalize(event)
        enriched["seq"] = seq
        enriched["at"] = _now()
        started = float(state.get("created_ts") or time.monotonic())
        enriched["duration_ms"] = max(0, int((time.monotonic() - started) * 1000))
        state["seq"] = seq
        state.setdefault("events", []).append(enriched)
        state["updated_at"] = enriched["at"]
        self._apply_progress(state, enriched)
        self._append_jsonl(state["job_id"], enriched)
        return enriched

    @staticmethod
    def _transition(
        state: dict[str, Any],
        to_state: str,
        *,
        who: str,
        why: str,
        evidence: list[Any] | None = None,
    ) -> None:
        transition_state(
            state, to_state, scope="job", who=who, why=why,
            evidence=evidence, job_id=str(state.get("job_id") or ""),
        )

    @staticmethod
    def _apply_progress(state: dict[str, Any], event: dict[str, Any]) -> None:
        kind = str(event.get("type") or "")
        progress = int(state.get("progress") or 0)
        if kind == "start":
            state["phase"] = "dag"
            state["skill_run_id"] = event.get("run_id") or state.get("skill_run_id")
            state["progress"] = max(progress, 5)
        elif kind == "dag_progress":
            state["phase"] = "dag"
            state["progress"] = min(45, max(progress, 5) + 1)
        elif kind == "dag_node":
            state["phase"] = "dag"
            state["progress"] = min(45, max(progress, 5) + 1)
        elif kind == "dag_summary":
            state["phase"] = "report"
            state["progress"] = max(progress, 45)
        elif kind in {"round", "reasoning_start", "reasoning_delta",
                      "reasoning_end", "tool_start", "tool_result", "task_update"}:
            state["phase"] = "report"
            state["progress"] = max(progress, 55)
        elif kind == "final":
            state["phase"] = "final"
            state["progress"] = 100
        elif kind == "error":
            state["phase"] = str(event.get("stage") or state.get("phase") or "error")
            state["progress"] = max(progress, 1)

    def _should_flush(self, state: dict[str, Any], event: dict[str, Any]) -> bool:
        kind = str(event.get("type") or "")
        if kind in _COALESCED_EVENTS:
            last = self._last_write.get(state["job_id"], 0.0)
            return (time.monotonic() - last) >= 5.0
        return True

    def emit(self, run_id: str, event: dict[str, Any]) -> None:
        """线程安全的追加入口；写盘失败也不能打断执行。"""
        try:
            with self._lock:
                state = self._jobs.get(run_id)
                if not state:
                    return
                enriched = self._append_locked(state, event)
                if self._should_flush(state, enriched):
                    self._write(state)
        except Exception:  # noqa: BLE001 - emit 失败不能退出整轮任务
            pass

    def _make_emit(self, run_id: str) -> Callable[[dict[str, Any]], None]:
        def _emit(event: dict[str, Any]) -> None:
            self.emit(run_id, event)

        return _emit

    # ------------------------------------------------------------------ 查询
    def _public(self, state: dict[str, Any]) -> dict[str, Any]:
        payload = deepcopy(state)
        payload.pop("events", None)
        payload["event_count"] = len(state.get("events") or [])
        payload["terminal"] = state.get("status") in self.TERMINAL_STATUSES
        return payload

    def get(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            state = self._jobs.get(run_id)
            if state is None and JOB_ID_RE.fullmatch(run_id or ""):
                path = self._job_path(run_id)
                if path.is_file():
                    try:
                        state = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        state = None
                    if state is not None:
                        state.setdefault("events", self._read_events_file(run_id))
                        self._jobs[run_id] = state
            return self._public(state) if state else None

    def set_meta(self, run_id: str, **fields: Any) -> None:
        """记录任务级元数据（如脱敏后的模型 key 标识），随 job 快照持久化。"""

        with self._lock:
            state = self._jobs.get(run_id)
            if state is None:
                return
            meta = state.setdefault("meta", {})
            if isinstance(meta, dict):
                meta.update(fields)
            state["updated_at"] = _now()
            self._write(state)

    def events_payload(
        self, run_id: str, after: int = 0, limit: int | None = None,
    ) -> dict[str, Any] | None:
        """单一 seq 游标：``after`` 之后的事件，可用 ``limit`` 分页翻历史。"""

        with self._lock:
            state = self._jobs.get(run_id)
            if state is None:
                return None
            after = max(0, int(after or 0))
            pending = [item for item in (state.get("events") or [])
                       if int(item.get("seq", 0)) > after]
            has_more = False
            if limit is not None and int(limit) > 0 and len(pending) > int(limit):
                pending = pending[: int(limit)]
                has_more = True
            last_seq = int(pending[-1]["seq"]) if pending else after
            return {
                "job_id": run_id,
                "run_id": state.get("skill_run_id") or "",
                "status": state.get("status"),
                "phase": state.get("phase"),
                "progress": int(state.get("progress") or 0),
                "seq": int(state.get("seq") or 0),
                "last_seq": last_seq,
                "has_more": has_more,
                "updated_at": state.get("updated_at"),
                "terminal": state.get("status") in self.TERMINAL_STATUSES,
                "events": deepcopy(pending),
            }

    def session_payload(self, run_id: str) -> dict[str, Any] | None:
        """重进页面的快照：任务状态 + 全量事件 + 产物，先快照再续流。"""

        with self._lock:
            state = self._jobs.get(run_id)
            if state is None:
                return None
            public = self._public(state)
            public["events"] = deepcopy(state.get("events") or [])
            public["last_seq"] = int(state.get("seq") or 0)
            public["artifacts"] = deepcopy(state.get("artifacts") or {})
            return public

    # ------------------------------------------------------------------ 生命周期
    def start(self, payload: dict[str, Any]) -> dict[str, Any]:
        question = str(payload.get("question") or "").strip()
        if not question:
            raise ValueError("问题不能为空。")
        sources = payload.get("sources")
        if sources is not None and (
            not isinstance(sources, list)
            or any(not isinstance(item, str) for item in sources)
        ):
            raise ValueError("数据源开关格式不正确。")
        resume_run_id = str(
            payload.get("resume_run_id") or payload.get("run_id") or ""
        ).strip()
        run_id = f"bm-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:8]}"
        now = _now()
        state = {
            "version": 1,
            "job_id": run_id,
            "kind": "competitor_benchmark",
            "status": "queued",
            "phase": "queued",
            "progress": 0,
            "seq": 0,
            "events": [],
            "result": None,
            "artifacts": {},
            "cancel_requested": False,
            "created_at": now,
            "updated_at": now,
            "created_ts": time.monotonic(),
            "skill_run_id": resume_run_id or "",
            "payload": {
                "question": question,
                "sources": list(sources) if isinstance(sources, list) else None,
                "resume_run_id": resume_run_id,
                # 显式强制重跑：跳过报告级缓存，必须重新分析。
                "force_refresh": bool(
                    payload.get("force_refresh") or payload.get("force")
                ),
            },
            "error": None,
        }
        with self._lock:
            self._jobs[run_id] = state
            self._cancel_events[run_id] = Event()
            self._append_locked(state, {
                "type": "job_status",
                "job_id": run_id,
                "status": "queued",
                "message": "竞品对标任务已入队，等待后台执行。",
            })
            self._write(state)
            write_failed = run_id in self._write_failed
        if write_failed:
            # 快照写不下去时任务已收口为 failed，不能再入队伪装运行。
            return self._public(self._jobs[run_id])
        self._ensure_workers()
        self._queue.put(run_id)
        return self._public(self._jobs[run_id])

    def _ensure_workers(self) -> None:
        with self._lock:
            if self._workers:
                return
            for index in range(self.concurrency):
                thread = Thread(
                    target=self._worker_loop,
                    name=f"benchmark-job-worker-{index + 1}",
                    daemon=True,
                )
                self._workers.append(thread)
                thread.start()

    def _worker_loop(self) -> None:
        while True:
            run_id = self._queue.get()
            try:
                self._execute(run_id)
            except BaseException as exc:  # noqa: BLE001 - 兜底后仍要收口为 failed
                try:
                    self._fail(run_id, exc, stage="worker")
                except BaseException:
                    traceback.print_exc()
            finally:
                self._queue.task_done()

    def _fail(self, run_id: str, error: BaseException, *, stage: str) -> None:
        """把任意阶段异常落盘为 ``failed``：error 类型、堆栈、阶段俱全。"""

        trace = "".join(
            traceback.format_exception(type(error), error, error.__traceback__)
        )
        message = f"{type(error).__name__}: {error}"
        with self._lock:
            state = self._jobs.get(run_id)
            if state is None or state.get("status") in self.TERMINAL_STATUSES:
                return
            self._append_locked(state, {
                "type": "error",
                "stage": stage,
                "message": message[:500],
                "traceback": trace[-4000:],
            })
            state["phase"] = "failed"
            state["updated_at"] = _now()
            state["error"] = {
                "type": type(error).__name__,
                "message": str(error),
                "stage": stage,
                "traceback": trace[-4000:],
            }
            self._transition(
                state, "failed", who="BenchmarkJobManager._fail",
                why=f"{stage} 阶段异常：{type(error).__name__}",
                evidence=[{"stage": stage, "error": message[:300]}],
            )
            try:
                self._write(state)
            except BaseException:
                # 终态写盘失败不能再吞掉：至少留下堆栈，内存态仍是 failed。
                traceback.print_exc()
        self._notify_terminal(run_id)

    def _execute(self, run_id: str) -> None:
        with self._lock:
            state = self._jobs.get(run_id)
            if state is None:
                return
            if state.get("status") in self.TERMINAL_STATUSES:
                return
            cancelled_before_start = bool(state.get("cancel_requested"))
        if cancelled_before_start:
            self._finalize_cancelled(run_id, "排队任务已取消，未开始执行。")
            return

        # 心跳必须先于任何启动落盘：启动段异常时 monitor 也能看到任务活动。
        stop = Event()
        heartbeat = Thread(
            target=self._heartbeat, args=(run_id, stop),
            name=f"benchmark-job-heartbeat-{run_id[-8:]}", daemon=True,
        )
        heartbeat.start()

        error: BaseException | None = None
        stage = "startup"
        try:
            with self._lock:
                state = self._jobs.get(run_id)
                if state is None:
                    return
                if state.get("status") in self.TERMINAL_STATUSES:
                    return
                cancelled_before_start = bool(state.get("cancel_requested"))
                if not cancelled_before_start:
                    self._active_runs.add(run_id)
                    self._transition(
                        state, "running", who="BenchmarkJobManager._execute",
                        why="后台 worker 开始执行",
                    )
                    state["phase"] = "starting"
                    state["updated_at"] = _now()
                    self._append_locked(state, {
                        "type": "job_status",
                        "status": "running",
                        "message": "后台任务已开始执行。",
                    })
                    self._write(state)
            if cancelled_before_start:
                self._finalize_cancelled(run_id, "排队任务已取消，未开始执行。")
                return

            stage = "execute"
            payload = deepcopy((self._jobs.get(run_id) or {}).get("payload") or {})
            self.executor(self, run_id, payload, self._make_emit(run_id))
        except BenchmarkJobCancelled:
            error = None
        except BaseException as exc:  # noqa: BLE001 - 任务失败必须落状态
            error = exc
        finally:
            stop.set()
            with self._lock:
                self._active_runs.discard(run_id)

        if error is not None:
            self._fail(run_id, error, stage=stage)
            return
        if (
            (self._jobs.get(run_id) or {}).get("cancel_requested")
            and self._last_event(run_id, "final") is None
        ):
            self._finalize_cancelled(run_id, "任务已按请求取消，未交付半成品。")
            return
        self._finalize_from_events(run_id)

    def _heartbeat(self, run_id: str, stop: Event) -> None:
        while not stop.wait(20):
            self.emit(run_id, {
                "type": "heartbeat",
                "message": "任务仍在后台执行，断线不影响进度。",
            })

    def _last_event(self, run_id: str, kind: str) -> dict[str, Any] | None:
        for item in reversed((self._jobs.get(run_id) or {}).get("events") or []):
            if item.get("type") == kind:
                return item
        return None

    def _finalize_from_events(self, run_id: str) -> None:
        with self._lock:
            state = self._jobs.get(run_id)
            if not state or state.get("status") in self.TERMINAL_STATUSES:
                return
            events = state.get("events") or []
            final = next((item for item in reversed(events) if item.get("type") == "final"), None)
            last_error = next((item for item in reversed(events) if item.get("type") == "error"), None)
            if final is not None:
                blocked = bool(final.get("blocked"))
                validation = final.get("validation")
                has_validation = isinstance(validation, dict) and bool(validation)
                validated = (
                    str((validation or {}).get("status") or "") == "passed"
                    if has_validation else False
                )
                delivery = str(final.get("delivery") or "")
                can_deliver = final.get("can_deliver")
                if can_deliver is not None:
                    deliverable = bool(can_deliver)
                elif has_validation:
                    # 有验收结果时，delivered/timeout_assembled 必须同时 validation=passed。
                    deliverable = delivery in {"delivered", "timeout_assembled"} and validated
                else:
                    # 旧事件不含 validation：沿用 blocked 口径，避免误伤历史任务。
                    deliverable = not blocked
                started = float(state.get("created_ts") or time.monotonic())
                final["duration_ms"] = max(0, int((time.monotonic() - started) * 1000))
                # final 已带门禁判定时不再凭 blocked=false 直接 completed：
                # validation 未通过或 can_deliver=false 一律按 blocked 收口。
                target = "completed" if (deliverable and not blocked) else "blocked"
                self._transition(
                    state, target, who="BenchmarkJobManager._finalize_from_events",
                    why="final 事件收口",
                    evidence=[{
                        "blocked": blocked,
                        "delivery": delivery,
                        "can_deliver": can_deliver,
                        "validation": (validation or {}).get("status") if has_validation else None,
                    }],
                )
                state["phase"] = "final"
                state["progress"] = 100
                state["result"] = final
                state["artifacts"] = self._collect_artifacts(final)
                state["error"] = None
            else:
                message = (
                    (last_error or {}).get("message")
                    or "任务结束但未产生 final 事件（可能阶段超时），检查点已保留，可凭 run_id 续跑。"
                )
                state["phase"] = str((last_error or {}).get("stage") or "needs_repair")
                state["error"] = {"type": "needs_repair", "message": message}
                self._transition(
                    state, "needs_repair", who="BenchmarkJobManager._finalize_from_events",
                    why=message, evidence=[{"last_error": last_error}],
                )
            state["updated_at"] = _now()
            self._write(state)
        self._notify_terminal(run_id)

    def _notify_terminal(self, run_id: str) -> None:
        """终态回调：让历史登记失败/取消/被拦也不会丢记录。"""
        if not self.on_terminal or run_id in self._terminal_notified:
            return
        try:
            state = self._jobs.get(run_id)
            if state is None:
                return
            self._terminal_notified.add(run_id)
            # 只传终态摘要，避免为了一次历史登记深拷贝整条事件流。
            snapshot = {key: value for key, value in state.items() if key != "events"}
            self.on_terminal(snapshot)
        except Exception:  # noqa: BLE001 - 历史回调失败不影响任务状态
            pass

    @staticmethod
    def _collect_artifacts(final: dict[str, Any]) -> dict[str, str]:
        artifacts: dict[str, str] = {}
        workspace = str(final.get("workspace") or "")
        if workspace:
            root = Path(workspace)
            for key, relative in (
                ("report", "outputs/benchmark-report.md"),
                ("matrix", "outputs/benchmark-matrix.json"),
                ("dag", "outputs/benchmark-dag.json"),
            ):
                path = root / relative
                artifacts[key] = str(path) if path.is_file() else ""
            artifacts["workspace"] = workspace
        artifacts["run_id"] = str(final.get("run_id") or "")
        artifacts["history_id"] = str(final.get("history_id") or "")
        return artifacts

    def _finalize_cancelled(self, run_id: str, message: str) -> None:
        with self._lock:
            state = self._jobs.get(run_id)
            if not state or state.get("status") in self.TERMINAL_STATUSES:
                return
            state["cancel_requested"] = True
            self._append_locked(state, {
                "type": "error",
                "stage": "cancelled",
                "cancelled": True,
                "message": message,
            })
            self._transition(
                state, "cancelled", who="BenchmarkJobManager._finalize_cancelled",
                why=message, evidence=[{"cancel_requested": True}],
            )
            state.update(phase="cancelled", updated_at=_now(),
                         error={"type": "cancelled", "message": message})
            self._write(state)
        self._notify_terminal(run_id)

    def cancel(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            state = self._jobs.get(run_id)
            if state is None:
                return None
            if state.get("status") in self.TERMINAL_STATUSES:
                return self._public(state)
            state["cancel_requested"] = True
            state["updated_at"] = _now()
            cancel_event = self._cancel_events.setdefault(run_id, Event())
            cancel_event.set()
            future = self._futures.get(run_id)
            was_queued = state.get("status") == "queued"
            # 已无存活的执行体（worker 已退出或 future 已结束）时，必须当场收口。
            alive = run_id in self._active_runs or (
                future is not None and not future.done()
            )
            self._write(state)
        if future is not None:
            # run_coroutine_threadsafe 返回的 Future 会把取消传播到 asyncio Task。
            try:
                future.cancel()
            except Exception:  # noqa: BLE001 - 已结束/不可取消时忽略
                pass
        if was_queued or not alive:
            self._finalize_cancelled(
                run_id,
                "排队任务已取消，未开始执行。" if was_queued
                else "任务已按请求取消，未交付半成品。",
            )
        return self.get(run_id)

    def attach_future(self, run_id: str, future: Any) -> None:
        with self._lock:
            if future is None:
                self._futures.pop(run_id, None)
            else:
                self._futures[run_id] = future
                if (self._jobs.get(run_id) or {}).get("cancel_requested"):
                    # 取消请求先于 Future 注册到达时，立即补一次取消。
                    try:
                        future.cancel()
                    except Exception:  # noqa: BLE001 - 已结束/不可取消
                        pass

    def resume(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            state = self._jobs.get(run_id)
            if state is None:
                return None
            if state.get("status") in {"completed", "blocked", "queued", "running"}:
                return self._public(state)
            payload = state.setdefault("payload", {})
            payload["resume_run_id"] = (
                state.get("skill_run_id") or payload.get("resume_run_id") or ""
            )
            self._transition(
                state, "queued", who="BenchmarkJobManager.resume",
                why="按原 run_id 重新入队续跑",
                evidence=[{"resume_run_id": payload.get("resume_run_id")}],
            )
            state.update(phase="queued", cancel_requested=False,
                         error=None, updated_at=_now())
            self._cancel_events[run_id] = Event()
            self._write_failed.discard(run_id)
            self._terminal_notified.discard(run_id)
            self._append_locked(state, {
                "type": "job_status",
                "status": "queued",
                "message": "已按原 run_id 重新入队，从检查点续跑。",
            })
            self._write(state)
            write_failed = run_id in self._write_failed
        if write_failed:
            return self.get(run_id)
        self._ensure_workers()
        self._queue.put(run_id)
        return self.get(run_id)

    def recover_pending(self) -> None:
        """服务重启后把未完成任务重新入队；检查点与事件历史保留。"""
        with self._lock:
            pending = [
                run_id for run_id, state in self._jobs.items()
                if state.get("status") in {"queued", "running"}
            ]
            for run_id in pending:
                state = self._jobs[run_id]
                payload = state.setdefault("payload", {})
                payload["resume_run_id"] = (
                    state.get("skill_run_id") or payload.get("resume_run_id") or ""
                )
                self._transition(
                    state, "queued", who="BenchmarkJobManager.recover_pending",
                    why="服务重启后自动恢复未完成任务",
                    evidence=[{"resume_run_id": payload.get("resume_run_id")}],
                )
                state.update(phase="queued",
                             cancel_requested=False, updated_at=_now())
                self._cancel_events[run_id] = Event()
                self._append_locked(state, {
                    "type": "job_status",
                    "status": "queued",
                    "message": "服务重启后自动恢复未完成任务。",
                })
                self._write(state)
        if not pending:
            return
        self._ensure_workers()
        for run_id in pending:
            self._queue.put(run_id)
