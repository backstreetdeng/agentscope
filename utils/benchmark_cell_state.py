"""竞品对标格级状态机与三层预算（2026-12-06）。

一个「格」= 一个车型 × 一个板块维度 × 一道研究题。格独立推进，状态只允许单向：

    empty → collecting → settled
                       ↘ insufficient

历史 run 的 ``board::model`` 聚合格仍可读（``aggregate_view``），不迁移、不重写。

硬约束（判据冻结，不得在业务代码里另设门槛）：
- 单格调用上限 3 次：库内（db）、知识库（kb）、联网（web）各 1 次；
- 前一层命中即停，不再向下一层发请求；
- 单格重试上限 2 次；触顶后冻结当前格并写缺口台账，禁止静默续烧；
- 所有截断/拒绝都必须进 skip 台账，不允许「少扫了但没人知道」；
- 缺口必须带原因：no_source / over_budget / caliber_conflict。

本模块只做记账与判定，不调用任何模型或工具；DAG 只调用它的
``allow / record / settle / gate_board`` 五个入口。
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Iterable

CELL_STAGES = ("empty", "collecting", "settled", "insufficient")
LAYERS = ("db", "kb", "web")
LAYER_ORDER = ("db", "kb", "web")
GAP_REASONS = ("no_source", "over_budget", "caliber_conflict")
INSUFFICIENT_KINDS = ("no_data", "budget_or_tier_exhausted")
_GAP_REASON_KIND = {
    "no_source": "no_data",
    "caliber_conflict": "no_data",
    "over_budget": "budget_or_tier_exhausted",
}
DEFAULT_MAX_CALLS = 3
DEFAULT_LAYER_LIMIT = 1
DEFAULT_MAX_RETRIES = 2

# 工具 → 取证层。未列出的工具按联网处理：它必须精读原文且不能保证结构化。
_LAYER_BY_TOOL = {
    "miit_search_models": "db",
    "miit_get_model_detail": "db",
    "benchmark_monthly_sales": "db",
    "benchmark_policy_documents": "db",
    "knowledge_search": "kb",
    "knowledge_web_fallback": "kb",
    "policy_search": "kb",
    "policy_search_documents": "kb",
}
_WEB_PREFIXES = ("web_", "playwright_", "firecrawl_", "searxng_", "tavily_",
                 "any_search", "unified_search", "agent_reach_search", "browser_")


def tool_layer(tool: str) -> str:
    """把工具名归到 db / kb / web 三层；未知工具按联网计。"""

    name = str(tool or "").split("__")[-1]
    if name in _LAYER_BY_TOOL:
        return _LAYER_BY_TOOL[name]
    if any(name.startswith(prefix) or name == prefix.rstrip("_") for prefix in _WEB_PREFIXES):
        return "web"
    return "web"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class CellStateMachine:
    """格级状态与预算记账，纯内存；外层负责持久化到 run-state。"""

    def __init__(
        self,
        cells: dict[str, dict[str, Any]] | None = None,
        *,
        max_calls: int = DEFAULT_MAX_CALLS,
        layer_limit: int = DEFAULT_LAYER_LIMIT,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> None:
        self.cells: dict[str, dict[str, Any]] = {
            str(key): dict(value) for key, value in (cells or {}).items()
            if isinstance(value, dict)
        }
        self.max_calls = int(max_calls)
        self.layer_limit = int(layer_limit)
        self.max_retries = int(max_retries)
        self.rejected: list[dict[str, Any]] = []

    @staticmethod
    def key(model: str, board: str, question_id: str = "",
            metric_id: str = "") -> str:
        """格键：``board::model::question::metric``；旧聚合键仍可读。"""

        base = f"{str(board or '').strip()}::{str(model or '').strip()}"
        qid = str(question_id or "").strip()
        mid = str(metric_id or "").strip()
        if qid and mid:
            return f"{base}::{qid}::{mid}"
        return f"{base}::{qid}" if qid else base

    def _cell(self, model: str, board: str, question_id: str = "",
              metric_id: str = "") -> dict[str, Any]:
        key = self.key(model, board, question_id, metric_id)
        cell = self.cells.get(key)
        qid = str(question_id or "").strip()
        mid = str(metric_id or "").strip()
        if cell is None:
            cell = {
                "board": str(board or ""), "model": str(model or ""),
                "question_id": qid, "metric_id": mid,
                "cell_granularity": "metric" if mid else ("question" if qid else "board"),
                "stage": "empty", "calls": {layer: 0 for layer in LAYERS},
                "total_calls": 0, "retries": 0, "receipts": [],
                "gap_reason": "", "note": "", "updated_at": _now(),
            }
            self.cells[key] = cell
        cell.setdefault("calls", {layer: 0 for layer in LAYERS})
        for layer in LAYERS:
            cell["calls"].setdefault(layer, 0)
        return cell

    def stage(self, model: str, board: str, question_id: str = "",
              metric_id: str = "") -> str:
        return str(self._cell(model, board, question_id, metric_id).get("stage") or "empty")

    def terminal(self, model: str, board: str, question_id: str = "",
                 metric_id: str = "") -> bool:
        """只有 settled 与真无数据（no_data）是终态；预算/层数耗尽可续跑。"""

        cell = self._cell(model, board, question_id, metric_id)
        stage = str(cell.get("stage") or "empty")
        if stage == "settled":
            return True
        if stage == "insufficient":
            kind = str(cell.get("insufficient_kind") or "no_data")
            return kind != "budget_or_tier_exhausted"
        return False

    def allow(self, model: str, board: str, layer: str,
              question_id: str = "", metric_id: str = "") -> tuple[bool, str]:
        """是否允许该层再发一次请求；拒绝时返回原因并记入 rejected 台账。"""

        layer = str(layer or "").lower()
        if layer not in LAYERS:
            layer = "web"
        cell = self._cell(model, board, question_id, metric_id)
        stage = str(cell.get("stage") or "empty")
        if stage == "settled":
            return False, "cell_terminal"
        if stage == "insufficient":
            kind = str(cell.get("insufficient_kind") or "no_data")
            if kind != "budget_or_tier_exhausted":
                return False, "cell_terminal"
            if int(cell.get("total_calls") or 0) >= self.max_calls:
                reason = "budget_exhausted_resumable"
                self._reject(cell, layer, reason)
                return False, reason
            # 预算/层数耗尽不是终态：恢复为 collecting，允许在剩余预算内继续。
            cell["stage"] = "collecting"
            cell["insufficient_kind"] = ""
            cell["note"] = "预算恢复：继续取证"[:300]
            cell["updated_at"] = _now()
            stage = "collecting"
        if int(cell["calls"].get(layer) or 0) >= self.layer_limit:
            reason = f"budget_cell_{layer}"
            self._reject(cell, layer, reason)
            return False, reason
        if int(cell.get("total_calls") or 0) >= self.max_calls:
            self.mark_insufficient(model, board, "over_budget",
                                   question_id=question_id, metric_id=metric_id)
            reason = "budget_cell_total"
            self._reject(cell, layer, reason)
            return False, reason
        if cell["stage"] == "empty":
            cell["stage"] = "collecting"
            cell["updated_at"] = _now()
        return True, ""

    def record(self, model: str, board: str, layer: str, status: str,
               receipt: str = "", matched_metrics: Iterable[str] | None = None,
               question_id: str = "", target_metrics: Iterable[str] | None = None,
               metric_id: str = "") -> None:
        """记录一次真实调用；命中哪个指标就只收口哪个指标格。

        ``target_metrics`` 非空时按指标逐格记账：本次调用覆盖到的指标各自
        settle，未命中的指标只记 attempted，继续在其它层/ReAct 中查。
        不传时保持旧的按题/按板块单格行为。
        """

        matched = {str(item) for item in (matched_metrics or []) if str(item)}
        targets = [str(item) for item in (target_metrics or []) if str(item)]
        if targets:
            for metric in dict.fromkeys(targets):
                self._record_one(
                    model, board, layer, status, receipt, question_id,
                    metric_id=metric, matched=metric in matched)
            return
        self._record_one(
            model, board, layer, status, receipt, question_id,
            metric_id=metric_id, matched=sorted(matched))

    def _record_one(self, model: str, board: str, layer: str, status: str,
                    receipt: str, question_id: str, *, metric_id: str,
                    matched: Any) -> None:
        layer = str(layer or "").lower()
        if layer not in LAYERS:
            layer = "web"
        cell = self._cell(model, board, question_id, metric_id)
        if cell["stage"] in ("settled", "insufficient"):
            return
        cell["calls"][layer] = int(cell["calls"].get(layer) or 0) + 1
        cell["total_calls"] = int(cell.get("total_calls") or 0) + 1
        cell["updated_at"] = _now()
        if str(status or "").lower() in ("hit", "completed", "ok", "success") and receipt:
            if matched:
                self.settle(model, board, receipt, question_id=question_id,
                            metric_id=metric_id)
                cell["matched_metrics"] = ([metric_id] if metric_id
                                           else list(matched))
                return
            cell.setdefault("attempted", []).append({
                "layer": layer, "receipt": receipt, "at": _now(),
                "reason": "命中但未覆盖目标指标",
            })
            cell["note"] = f"命中未覆盖目标指标（{layer}），继续下一层"[:300]
        if int(cell["total_calls"]) >= self.max_calls:
            kind = "budget_or_tier_exhausted"
            note = "多次命中均未覆盖目标指标" if cell.get("attempted") else ""
            self.mark_insufficient(
                model, board, "over_budget", note, question_id=question_id,
                metric_id=metric_id, kind=kind)

    def settle(self, model: str, board: str, receipt: str = "",
               question_id: str = "", metric_id: str = "") -> None:
        cell = self._cell(model, board, question_id, metric_id)
        cell["stage"] = "settled"
        cell["gap_reason"] = ""
        cell["updated_at"] = _now()
        if receipt and receipt not in cell["receipts"]:
            cell["receipts"].append(receipt)

    def mark_insufficient(self, model: str, board: str, reason: str,
                          note: str = "", question_id: str = "",
                          kind: str | None = None, metric_id: str = "") -> None:
        if reason not in GAP_REASONS:
            raise ValueError(f"缺口原因必须属于 {GAP_REASONS}，收到 {reason!r}")
        kind = str(kind or _GAP_REASON_KIND.get(reason) or "no_data")
        if kind not in INSUFFICIENT_KINDS:
            raise ValueError(
                f"insufficient kind 必须属于 {INSUFFICIENT_KINDS}，收到 {kind!r}")
        cell = self._cell(model, board, question_id, metric_id)
        if cell["stage"] == "settled":
            return
        cell["stage"] = "insufficient"
        cell["gap_reason"] = reason
        cell["insufficient_kind"] = kind
        cell["resumable"] = kind == "budget_or_tier_exhausted"
        if note:
            cell["note"] = str(note)[:300]
        cell["updated_at"] = _now()

    def prepare_resume(self) -> int:
        """新预算下恢复“预算/层数耗尽”的格；真无数据（no_data）保持终态。"""

        resumed = 0
        for cell in self.cells.values():
            if str(cell.get("stage") or "") != "insufficient":
                continue
            if str(cell.get("insufficient_kind") or "") != "budget_or_tier_exhausted":
                continue
            cell["stage"] = "collecting"
            cell["insufficient_kind"] = ""
            cell["resumable"] = False
            cell["calls"] = {layer: 0 for layer in LAYERS}
            cell["total_calls"] = 0
            cell["retries"] = 0
            cell["resumed_count"] = int(cell.get("resumed_count") or 0) + 1
            cell["note"] = "预算恢复：新预算下继续取证"[:300]
            cell["updated_at"] = _now()
            resumed += 1
        return resumed

    def retry(self, model: str, board: str, question_id: str = "") -> bool:
        """单格重试计数；超过上限冻结为 insufficient(over_budget)。"""

        cell = self._cell(model, board, question_id)
        if cell["stage"] in ("settled", "insufficient"):
            return False
        cell["retries"] = int(cell.get("retries") or 0) + 1
        cell["updated_at"] = _now()
        if cell["retries"] > self.max_retries:
            self.mark_insufficient(
                model, board, "over_budget", "单格重试超上限",
                question_id=question_id, kind="budget_or_tier_exhausted")
            return False
        return True

    def _reject(self, cell: dict[str, Any], layer: str, reason: str) -> None:
        self.rejected.append({
            "board": cell.get("board"), "model": cell.get("model"),
            "layer": layer, "reason": reason, "time": _now(),
        })
        # 截断必须可见：同时写进格自身的 note，便于页面直接展示。
        cell["note"] = f"截断：{reason}"[:300]

    def gate_board(self, board: str, rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
        """板块级中间门禁：逐题收口，只校验本题指标，不封死同车型其它题。

        判定项：证据能否绑到该车型该维度、等级能否算出、值是否有出处。
        坏题只影响本题，不扩散成整篇或同车型其它题失败。
        """

        failures: list[str] = []
        evidence_cells = 0
        models: set[str] = set()
        for row in rows or []:
            model = str(row.get("object") or "")
            if not model:
                continue
            question_id = str(row.get("question_id") or "")
            label = f"{board}/{model}" + (f"/{question_id}" if question_id else "")
            models.add(model)
            slots = row.get("slots") or []
            slot_detail = row.get("slot_detail") or {}
            metric_results = row.get("metric_results") or {}
            if metric_results:
                for metric, covered in metric_results.items():
                    metric = str(metric or "")
                    if not metric:
                        continue
                    if covered:
                        self.settle(model, board, question_id=question_id,
                                    metric_id=metric)
                    else:
                        kind = str(row.get("insufficient_kind") or "")
                        if not kind:
                            kind = ("budget_or_tier_exhausted"
                                    if row.get("failed_nodes") else "no_data")
                        self.mark_insufficient(
                            model, board, "no_source", "该指标无可用证据",
                            question_id=question_id, metric_id=metric, kind=kind)
            elif slots:
                for slot in slots:
                    metric = str(slot.get("label") or slot.get("slot") or "")
                    if not metric:
                        continue
                    item = slot_detail.get(str(slot.get("slot") or "")) or {}
                    if item.get("level") == "effective":
                        self.settle(model, board, question_id=question_id,
                                    metric_id=metric)
                    else:
                        kind = str(row.get("insufficient_kind") or "")
                        if not kind:
                            kind = ("budget_or_tier_exhausted"
                                    if row.get("failed_nodes") else "no_data")
                        self.mark_insufficient(
                            model, board, "no_source", "该指标无可用证据",
                            question_id=question_id, metric_id=metric, kind=kind)
            evidence_nodes = sorted({
                str(node) for node in (row.get("evidence_nodes") or [])
            })
            if row.get("covered"):
                self.settle(model, board, question_id=question_id)
                for node in evidence_nodes:
                    receipts = self._cell(model, board, question_id)["receipts"]
                    if node not in receipts:
                        receipts.append(node)
                evidence_cells += 1
            elif row.get("conflicts"):
                self.mark_insufficient(
                    model, board, "caliber_conflict", "多源数值冲突，双边呈现",
                    question_id=question_id)
            else:
                kind = str(row.get("insufficient_kind") or "")
                if not kind:
                    kind = ("budget_or_tier_exhausted"
                            if row.get("failed_nodes") else "no_data")
                self.mark_insufficient(
                    model, board, "no_source", "题目内无可用证据",
                    question_id=question_id, kind=kind)
            # 引用与比较必须区分：covered 却没有证据节点，说明值绑错了实体。
            if row.get("covered") and not row.get("evidence_nodes"):
                failures.append(
                    f"{label}: covered 但无证据节点，值未绑定到实体"
                )
            for gap in row.get("slot_gaps") or []:
                for empty in gap.get("empty") or []:
                    missing_text = str(empty.get("label") or empty.get("slot") or "")
                    # 空槽必须有来源分类，否则说明缺口无原因。
                    if missing_text and not (empty.get("source") or empty.get("tools")):
                        failures.append(
                            f"{label}: 空槽 {missing_text} 无来源分类"
                        )
        return {
            "board": board,
            "passed": not failures,
            "failures": failures,
            "evidence_cells": evidence_cells,
            "models": sorted(models),
        }

    def aggregate_view(self) -> dict[str, dict[str, Any]]:
        """旧 ``board::model`` 聚合只读视图；不写回、不迁移历史 run。"""

        view: dict[str, dict[str, Any]] = {}
        for key, cell in self.cells.items():
            model = str(cell.get("model") or "")
            board = str(cell.get("board") or "")
            if not model or not board:
                continue
            aggregate_key = self.key(model, board)
            aggregate = view.setdefault(aggregate_key, {
                "board": board, "model": model,
                "cell_granularity": "board", "stage": "empty",
                "question_ids": [], "receipts": [],
            })
            if not cell.get("question_id"):
                # 历史聚合格原样保留，避免把旧记录误当新题。
                aggregate.update(dict(cell))
                continue
            aggregate["question_ids"].append(str(cell.get("question_id")))
            aggregate["receipts"] = list(dict.fromkeys(
                aggregate["receipts"] + list(cell.get("receipts") or [])))
            stages = {str(aggregate.get("stage") or "empty"),
                      str(cell.get("stage") or "empty")}
            if "settled" in stages:
                aggregate["stage"] = "settled"
            elif "collecting" in stages:
                aggregate["stage"] = "collecting"
            elif "insufficient" in stages and len(stages) == 1:
                aggregate["stage"] = "insufficient"
        return view

    def snapshot(self) -> dict[str, Any]:
        """落盘用快照：格状态、拒绝台账与度量。"""

        calls = {layer: 0 for layer in LAYERS}
        retries = 0
        hits = 0
        for cell in self.cells.values():
            for layer in LAYERS:
                calls[layer] += int((cell.get("calls") or {}).get(layer) or 0)
            retries += int(cell.get("retries") or 0)
            hits += 1 if cell.get("stage") == "settled" else 0
        return {
            "updated_at": _now(),
            "cell_granularity": "question",
            "legacy_cells": sum(
                1 for cell in self.cells.values()
                if not cell.get("question_id")),
            "stage_counts": {
                stage: sum(1 for cell in self.cells.values()
                           if cell.get("stage") == stage)
                for stage in CELL_STAGES
            },
            "calls_by_layer": calls,
            "total_calls": sum(calls.values()),
            "retries": retries,
            "settled": hits,
            "resumable_insufficient": sum(
                1 for cell in self.cells.values()
                if cell.get("stage") == "insufficient"
                and cell.get("insufficient_kind") == "budget_or_tier_exhausted"),
            "rejected": list(self.rejected),
            "cells": self.cells,
        }


def board_gap_ledger(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """从快照里取缺口台账：每个 insufficient 格必须带允许的原因。"""

    rows: list[dict[str, Any]] = []
    for key, cell in (snapshot.get("cells") or {}).items():
        if str(cell.get("stage") or "") != "insufficient":
            continue
        rows.append({
            "cell": key, "board": cell.get("board"), "model": cell.get("model"),
            "reason": str(cell.get("gap_reason") or ""),
            "insufficient_kind": str(cell.get("insufficient_kind") or "no_data"),
            "resumable": bool(cell.get("resumable")),
            "note": str(cell.get("note") or ""),
        })
    return rows


def delivery_verdict(
    gates: dict[str, dict[str, Any]],
    gaps: Iterable[dict[str, Any]],
    *,
    hard_boards: Iterable[str] = (),
) -> dict[str, Any]:
    """分层交付判定：只保留两类真正阻断，其余缺口进台账即可 partial。

    阻断：① 硬板块整块无证据；② 证据串绑（covered 但无证据节点）。
    其余缺口只要带原因（no_source / over_budget / caliber_conflict）即可交付 partial。
    """

    hard = {str(item) for item in hard_boards}
    blockers: list[str] = []
    for board, gate in (gates or {}).items():
        for failure in gate.get("failures") or []:
            blockers.append(f"证据串绑：{failure}")
        if board in hard and int(gate.get("evidence_cells") or 0) == 0:
            blockers.append(f"硬板块整块无证据：{board}")
    gap_rows = [dict(item) if isinstance(item, dict) else {"reason": str(item)}
                for item in gaps or []]
    unexplained = [row for row in gap_rows if row.get("reason") not in GAP_REASONS]
    if unexplained:
        blockers.append(
            "缺口未写明原因：" + json.dumps(unexplained[:6], ensure_ascii=False)
        )
    status = "blocked" if blockers else ("partial" if gap_rows else "passed")
    return {
        "status": status,
        "blockers": blockers,
        "gaps": gap_rows,
        "gap_count": len(gap_rows),
    }


def delivery_prediction(
    verdict: dict[str, Any], elapsed_ratio: float, *, threshold: float = 0.6,
) -> dict[str, Any]:
    """六成预算处的交付预判：已注定 blocked 就提前收口，不再烧剩余预算。"""

    ratio = max(0.0, min(1.0, float(elapsed_ratio or 0)))
    blocked = str((verdict or {}).get("status") or "") == "blocked"
    close = ratio >= threshold and blocked
    return {
        "elapsed_ratio": round(ratio, 4),
        "threshold": threshold,
        "verdict": str((verdict or {}).get("status") or ""),
        "should_close_early": close,
        "reason": (
            f"已用预算 {ratio:.0%} ≥ {threshold:.0%} 且当前状态注定 blocked，提前收口出 partial"
            if close else ""
        ),
    }
