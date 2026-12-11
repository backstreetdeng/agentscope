"""深度调研 DAG 执行器（MKT-002，2026-12-06 重构）。

真实依赖图，而不是线性数组换名：
- 节点带显式依赖（deps）与可选执行条件（condition）；
- 条件为假 → 节点记 `skipped`，下游可据此跳过整层（如 DB 已覆盖全部槽位则跳过 KB/Web）；
- 支持运行中动态插入补证节点（insert_before），插入后重算 ready；
- 支持按单个/一组节点重跑（only + rerun），重跑追加 attempt 并写 trace；
- 每个节点写一条 trace（起止时间、耗时、回执、缺口、指标），可还原执行过程；
- 节点契约：可声明 `requires`（运行前必须存在的 ctx 键）与 `outputs`（完成后必须产出的
  ctx 键），缺输入转 blocked、缺输出转 failed，不得带着空 ctx 假装完成；
- 失败传播：普通异常记 failed，其下游一律 blocked（不执行、不读空 ctx），
  blocked 继续向下游传递；仅 FatalError 中止整图。

纯编排逻辑，不含业务，可单测。
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Awaitable, Callable


class FatalError(RuntimeError):
    """不可恢复错误：中止整个 DAG（如取证完全失败、红线不允许编造时）。"""


NodeRunner = Callable[[dict[str, Any]], Awaitable[tuple[str, str]]]
NodeCondition = Callable[[dict[str, Any]], bool]
# run(ctx) -> (status, summary)；ctx 为共享状态 dict，节点间通过 ctx 传递数据。
# 节点如需上报回执/缺口/指标，可写 ctx["node_meta"][node_id] = {...}。
_TERMINAL_OK = frozenset({"completed", "skipped"})


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class ResearchDAG:
    """依赖图：注册节点 → 循环取 ready 节点执行 → 条件分支/动态插入/单节点重跑。"""

    def __init__(self) -> None:
        self._nodes: dict[str, dict[str, Any]] = {}
        self.results: dict[str, dict[str, Any]] = {}
        self.trace: list[dict[str, Any]] = []

    def add(
        self,
        node_id: str,
        title: str,
        deps: list[str],
        run: NodeRunner,
        condition: NodeCondition | None = None,
        skip_reason: str = "",
        requires: list[str] | None = None,
        outputs: list[str] | None = None,
    ) -> None:
        if node_id in self._nodes:
            raise ValueError(f"节点重复注册：{node_id}")
        self._nodes[node_id] = {
            "id": node_id, "title": title, "deps": list(deps), "run": run,
            "condition": condition, "skip_reason": skip_reason,
            "requires": list(requires or []), "outputs": list(outputs or []),
        }
        self._check_acyclic()

    def insert_before(
        self,
        before_id: str,
        node_id: str,
        title: str,
        run: NodeRunner,
        condition: NodeCondition | None = None,
        skip_reason: str = "",
        deps: list[str] | None = None,
        requires: list[str] | None = None,
        outputs: list[str] | None = None,
    ) -> None:
        """动态补证语义：新节点默认继承 before 的现有 deps；显式 deps 可让多个补证节点并行。

        target 始终保留原有 deps，并追加对新节点的依赖；因此 before 会在所有
        新插入的补证节点完成后才执行。
        """
        target = self._nodes.get(before_id)
        if target is None:
            raise ValueError(f"insert_before 目标不存在：{before_id}")
        if node_id in self._nodes:
            raise ValueError(f"节点重复注册：{node_id}")
        target_deps = list(target["deps"])
        new_deps = list(deps) if deps is not None else target_deps
        missing = [d for d in new_deps if d not in self._nodes and d != node_id]
        if missing:
            raise ValueError(f"补证节点依赖不存在：{missing}")
        self._nodes[node_id] = {
            "id": node_id, "title": title, "deps": new_deps, "run": run,
            "condition": condition, "skip_reason": skip_reason,
            "requires": list(requires or []), "outputs": list(outputs or []),
        }
        target["deps"] = target_deps + [node_id]
        self._check_acyclic()

    def _check_acyclic(self) -> None:
        state: dict[str, int] = {}

        def visit(node_id: str) -> None:
            if state.get(node_id) == 1:
                raise ValueError(f"依赖成环：{node_id}")
            if state.get(node_id) == 2:
                return
            state[node_id] = 1
            for dep in self._nodes[node_id]["deps"]:
                if dep in self._nodes:
                    visit(dep)
            state[node_id] = 2

        for node_id in self._nodes:
            visit(node_id)

    def ready(self) -> list[str]:
        """依赖已全部成功到终态（completed/skipped）且自身未执行的节点。

        失败/阻断的依赖不会让下游就绪，避免下游读空 ctx 继续执行。
        """
        out = []
        for node_id, node in self._nodes.items():
            if node_id in self.results:
                continue
            deps = [d for d in node["deps"] if d in self._nodes]
            if all(d in self.results and self.results[d]["status"] in _TERMINAL_OK
                   for d in deps):
                out.append(node_id)
        return out

    def failed_deps(self, node_id: str) -> list[str]:
        return [d for d in self._nodes[node_id]["deps"]
                if d in self.results and self.results[d]["status"] == "failed"]

    def _block_unresolvable(self) -> None:
        """把「任一依赖 failed/blocked」且自身未跑过的节点标记 blocked，并传递下去。"""
        changed = True
        while changed:
            changed = False
            dead = {nid for nid, row in self.results.items()
                    if row["status"] in {"failed", "blocked"}}
            for node_id, node in self._nodes.items():
                if node_id in self.results:
                    continue
                bad = [d for d in node["deps"] if d in self._nodes and d in dead]
                if bad:
                    started = _now()
                    self._finish(node_id, node, "blocked",
                                 f"上游未成功：{bad}", 0, started,
                                 asyncio.get_event_loop().time(), None, {})
                    changed = True

    def _closure(self, only: list[str]) -> set[str]:
        """只跑指定节点及其未完成上游；下游不自动包含，避免级联烧 token。"""
        wanted: set[str] = set()

        def visit(node_id: str) -> None:
            if node_id in wanted or node_id not in self._nodes:
                return
            wanted.add(node_id)
            for dep in self._nodes[node_id]["deps"]:
                visit(dep)

        for node_id in only:
            visit(node_id)
        return wanted

    async def run(
        self,
        ctx: dict[str, Any],
        on_node_start: Callable[[str, str], None] | None = None,
        on_node_end: Callable[[str, str, str], None] | None = None,
        only: list[str] | None = None,
        rerun: bool = False,
    ) -> dict[str, dict[str, Any]]:
        """执行到无 ready 节点。

        only: 仅执行这些节点及其未完成上游（调试/单节点重跑）。
        rerun: 忽略已有结果，覆盖执行；attempt+1，trace 记 rerun_of。
        """
        allowed = self._closure(only) if only else None
        rerun_done: set[str] = set()
        while True:
            # 全图运行时先把「依赖已失败」的节点统一标 blocked，避免它们永远卡在
            # 未就绪状态；单节点重跑（only）时不阻断，保持调试可用。
            if allowed is None:
                self._block_unresolvable()
            batch = self.ready()
            if allowed is not None:
                batch = [n for n in batch if n in allowed]
            # 重跑模式：已完成的 only 节点不会出现在 ready()，需显式加回本轮批次。
            if rerun and only:
                for nid in only:
                    node = self._nodes.get(nid)
                    if not node or nid in rerun_done or nid in batch:
                        continue
                    if all(d in self.results for d in node["deps"] if d in self._nodes):
                        batch.append(nid)
            if not batch:
                break
            node_id = batch[0]
            rerun_done.add(node_id)
            node = self._nodes[node_id]
            previous = self.results.get(node_id)
            if previous and not (rerun and (allowed is None or node_id in (only or []))):
                continue
            attempt = int((previous or {}).get("attempt") or 0) + 1
            started = _now()
            started_mono = asyncio.get_event_loop().time()
            if on_node_start:
                on_node_start(node_id, node["title"])

            condition = node.get("condition")
            if condition is not None and not condition(ctx):
                summary = node.get("skip_reason") or "条件不满足，跳过"
                meta = (ctx.get("node_meta") or {}).get(node_id) or {}
                self._finish(node_id, node, "skipped", summary, attempt, started,
                             started_mono, previous, meta)
                if on_node_end:
                    on_node_end(node_id, "skipped", summary)
                continue

            # 入节点前契约校验：声明了 requires 但 ctx 缺键 → blocked，不执行。
            missing = [key for key in (node.get("requires") or []) if key not in ctx]
            if missing:
                summary = f"缺少必需输入：{missing}"
                self._finish(node_id, node, "blocked", summary, attempt, started,
                             started_mono, previous, {})
                if on_node_end:
                    on_node_end(node_id, "blocked", summary)
                continue

            try:
                status, summary = await node["run"](ctx)
            except FatalError:
                self._finish(node_id, node, "failed", "FatalError 中止", attempt, started,
                             started_mono, previous, {})
                if on_node_end:
                    on_node_end(node_id, "failed", "FatalError 中止")
                raise
            except Exception as exc:  # 单节点失败记 failed，下游由 blocked 传播阻断
                self._finish(node_id, node, "failed", str(exc)[:200], attempt, started,
                             started_mono, previous, {})
                if on_node_end:
                    on_node_end(node_id, "failed", str(exc)[:200])
                continue
            # 出节点契约校验：声明了 outputs 却未产出 → failed，不得静默完成。
            missing_out = [key for key in (node.get("outputs") or []) if key not in ctx]
            if status == "completed" and missing_out:
                status = "failed"
                summary = f"缺少输出键：{missing_out}"
            meta = (ctx.get("node_meta") or {}).get(node_id) or {}
            self._finish(node_id, node, status, summary, attempt, started,
                         started_mono, previous, meta)
            if on_node_end:
                on_node_end(node_id, status, summary)
        return self.results

    def _finish(self, node_id: str, node: dict[str, Any], status: str, summary: str,
                attempt: int, started: str, started_mono: float,
                previous: dict[str, Any] | None, meta: dict[str, Any]) -> None:
        finished = _now()
        duration_ms = int((asyncio.get_event_loop().time() - started_mono) * 1000)
        result = {
            "status": status,
            "summary": summary[:2000],
            "attempt": attempt,
            "started_at": started,
            "finished_at": finished,
            "duration_ms": duration_ms,
            "deps": list(node["deps"]),
            "rerun_of": (previous or {}).get("finished_at"),
            "condition": node.get("condition") is not None,
            "receipts": list(meta.get("receipts") or []),
            "misses": list(meta.get("misses") or []),
            "metrics": dict(meta.get("metrics") or {}),
        }
        self.results[node_id] = result
        self.trace.append({"node_id": node_id, "title": node["title"], **result})

    def summary(self) -> dict[str, dict[str, str]]:
        return {
            node_id: {
                "status": r["status"],
                "summary": r["summary"],
                "attempt": r.get("attempt", 1),
                "duration_ms": r.get("duration_ms", 0),
            }
            for node_id, r in self.results.items()
        }

    def trace_payload(self) -> list[dict[str, Any]]:
        return list(self.trace)
