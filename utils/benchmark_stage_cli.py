"""竞品对标阶段入口：按阶段读取断点产物，缺上游直接报错，不隐式重算。

用法示例：
    python -m utils.benchmark_stage_cli status --run <run_id>
    python -m utils.benchmark_stage_cli run --run <run_id> --stage report:02-结论先行 --then assemble,validate
    python -m utils.benchmark_stage_cli run --run <run_id> --stage board:price
    python -m utils.benchmark_stage_cli run --run <run_id> --from s5
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

RUNS_DIR = ROOT / "runtime" / "skill-runs"
STAGE_ORDER = ("s1", "s2", "s3", "s4", "s5", "s6", "s7", "s8", "s9")
BOARD_KEYS = ("price", "size", "powertrain", "adas", "chassis", "cockpit")
# 成本口径与 harness 一致：¥25/M token。
COST_PER_TOKEN = 25.0 / 1_000_000

# 板块 → 该板块负责的矩阵维度及证据字段关键词（长词在前）。
# 单板块复跑后按这张表整组重写该板块格子；不在表内的维度一律不动。
BOARD_CELL_DIMENSIONS: dict[str, dict[str, tuple[str, ...]]] = {
    "price": {
        "指导价": ("厂商指导价", "指导价"),
        "先享价": ("先享价",),
        "限时价": ("限时价",),
        "经销商价": ("经销商价", "终端价", "成交价"),
        "价格权益": ("价格权益", "权益", "优惠"),
    },
    "size": {
        "车长": ("长度(mm)", "车长", "长度"),
        "车宽": ("宽度(mm)", "车宽", "宽度"),
        "车高": ("高度(mm)", "车高", "高度"),
        "轴距": ("轴距",),
        "整备质量": ("整备质量",),
    },
    "powertrain": {
        "CLTC续航": ("CLTC纯电续航里程", "CLTC续航", "CLTC纯电续航"),
        "CLTC纯电续航": ("CLTC纯电续航里程", "CLTC纯电续航"),
        "电池能量": ("电池能量",),
        "电耗": ("百公里耗电量", "百公里电耗", "电耗"),
        "百公里电耗": ("百公里耗电量", "百公里电耗"),
        "电机功率": ("电机功率", "电动机最大功率"),
        "驱动形式": ("驱动方式", "驱动形式"),
    },
    "adas": {
        "激光雷达": ("激光雷达",),
        "毫米波雷达": ("毫米波雷达",),
        "摄像头数量": ("摄像头数量",),
        "辅助驾驶系统": ("辅助驾驶系统",),
        "辅助驾驶芯片": ("辅助驾驶芯片", "智驾芯片"),
        "芯片总算力": ("芯片总算力", "算力"),
    },
    "cockpit": {
        "智能座舱": ("智能座舱",),
        "座舱芯片": ("座舱芯片", "车机智能芯片"),
        "车机系统": ("车机系统",),
        "中控屏分辨率": ("中控屏分辨率", "中控屏幕分辨率"),
        "中控屏幕尺寸": ("中控屏幕尺寸", "中控屏尺寸"),
    },
    "chassis": {
        "前悬架": ("前悬架类型", "前悬架"),
        "后悬架": ("后悬架类型", "后悬架"),
        "悬架形式": ("悬架形式",),
    },
}

_EMPTY_VALUES = {"", "-", "—", "未标注", "无", "无记录", "字段为空", "null", "none"}
_PRICE_DIMENSIONS = {"指导价", "先享价", "限时价", "经销商价"}
_CHIP_MARKERS = (
    "高通", "骁龙", "龍鹰", "龙鹰", "MTK", "联发科", "芯片", "Orin", "Thor",
    "征程", "地平线", "JOURNEY", "J6M", "J5", "J3", "8295", "8155", "8255",
    "8775", "8676", "NVIDIA", "Intel",
)
_OS_MARKERS = (
    "OS", "系统", "Flyme", "DiLink", "Harmony", "Banyan", "Xmart", "SkyOS",
    "ZEEKR", "Coffee", "NIO", "AITO", "鸿蒙", "银河N", "澎湃", "ColorOS",
)
_SIZE_MARKERS = ("英寸", "寸", "mm", "MM")
_RESOLUTION_MARKERS = ("K", "P", "像素", "×", "x", "X", "1080", "2.5K", "4K")


def _dimension_value_ok(dimension: str, value: str) -> bool:
    """格子值语义校验：车机系统必须是系统名，芯片/屏幕维度不能串值。"""

    text = str(value or "").strip()
    if not text:
        return False
    low = text.lower()
    is_chip = any(marker.lower() in low for marker in _CHIP_MARKERS)
    is_os = any(marker.lower() in low for marker in _OS_MARKERS)
    if dimension == "车机系统":
        return is_os and not is_chip
    if dimension in ("座舱芯片", "辅助驾驶芯片"):
        return is_chip and not is_os
    if dimension == "芯片总算力":
        return bool(re.search(r"\d", text))
    if dimension == "中控屏幕尺寸":
        if is_chip or is_os:
            return False
        return any(marker.lower() in low for marker in _SIZE_MARKERS) and bool(re.search(r"\d", text))
    if dimension == "中控屏分辨率":
        if is_chip or is_os:
            return False
        return any(marker.lower() in low for marker in _RESOLUTION_MARKERS) and bool(re.search(r"\d", text))
    return True


def _semantic_reject_note(
    evidence: list[dict[str, Any]], key: str, model: str, dimension: str,
) -> str:
    """找出因语义不符被拒的候选值，供 missing_reason 写清原因。"""

    tokens = (BOARD_CELL_DIMENSIONS.get(key) or {}).get(dimension) or (dimension,)
    for ev in evidence:
        if not isinstance(ev, dict) or str(ev.get("board") or "") != key:
            continue
        text = f"{ev.get('summary') or ''} {ev.get('quote') or ''}"
        if not any(token in text for token in tokens):
            continue
        entities = [str(item) for item in (ev.get("entities") or [])]
        if model and not (model in entities or model in text):
            continue
        value, _, _ = _evidence_value(ev, tokens)
        if value and not _dimension_value_ok(dimension, value):
            return f"候选值「{value}」与「{dimension}」语义不符（疑似芯片/系统串值），已拒绝"
    return ""


def _clean_metric_tail(raw: str) -> tuple[str, str]:
    """从「(单位) 值」尾巴里拆出 (值, 单位)，剥掉「数量/类型」等字段修饰。"""
    unit = ""
    text = str(raw or "").strip()
    match = re.match(r"[（(]([^）)]*)[）)]", text)
    if match:
        unit = match.group(1).strip()
        text = text[match.end():]
    text = text.split("｜")[0].split("\n")[0].strip()
    text = re.sub(r"^(?:数量|类型|尺寸|参数|值)\s*", "", text)
    text = text.lstrip("：:●○ ").strip(" ；;，,")
    if text.strip().lower() in _EMPTY_VALUES:
        return "", ""
    return text, unit


def _evidence_value(ev: dict[str, Any], tokens: tuple[str, ...]) -> tuple[str, str, bool]:
    """按字段关键词从证据摘要/引文里取值；返回 (值, 单位, 是否来自摘要)。"""
    summary = str(ev.get("summary") or "")
    for token in tokens:
        index = summary.find(token)
        if index >= 0:
            value, unit = _clean_metric_tail(summary[index + len(token):])
            if value:
                return value, unit, True
    quote = str(ev.get("quote") or "")
    for token in tokens:
        if token in quote:
            match = re.search(r'pz_value"\s*:\s*"([^"]*)"', quote)
            if match:
                value, unit = _clean_metric_tail(match.group(1))
                if value:
                    return value, unit, False
    return "", "", False


def _pick_board_evidence(
    evidence: list[dict[str, Any]], key: str, model: str, dimension: str,
) -> dict[str, Any] | None:
    """为某车型某维度挑一条本板块证据：实体匹配 + 维度关键词命中，摘要优先。"""
    from utils.benchmark_contract import receipt_is_usable

    tokens = (BOARD_CELL_DIMENSIONS.get(key) or {}).get(dimension) or (dimension,)
    best: dict[str, Any] | None = None
    best_score = 0
    for ev in evidence:
        if not isinstance(ev, dict) or str(ev.get("board") or "") != key:
            continue
        if not receipt_is_usable(ev):
            continue
        text = f"{ev.get('summary') or ''} {ev.get('quote') or ''}"
        if not any(token in text for token in tokens):
            continue
        entities = [str(item) for item in (ev.get("entities") or [])]
        if model and not (model in entities or model in text):
            continue
        value, unit, from_summary = _evidence_value(ev, tokens)
        if not value:
            continue
        if not _dimension_value_ok(dimension, value):
            continue
        if dimension in _PRICE_DIMENSIONS and unit == "元":
            try:
                value = f"{float(value) / 10000:g}"
                unit = "万元"
            except ValueError:
                pass
        score = (2 if from_summary else 1) + (1 if str(ev.get("source_type")) == "structured" else 0)
        if score > best_score:
            best = {**ev, "_value": value, "_unit": unit}
            best_score = score
    return best


def _tool_tier(tool: str) -> str:
    name = str(tool or "")
    if name.startswith("miit"):
        return "P0"
    if name.startswith("knowledge"):
        return "P1"
    return "P2"


def _attempt_result(status: str, count: int) -> str:
    status = str(status or "")
    if status == "failed":
        return "failed"
    if status == "skipped":
        return "skipped"
    return "hit" if int(count or 0) > 0 else "empty"


def _board_attempts(
    board_dag: dict[str, Any], key: str, model: str,
) -> list[dict[str, Any]]:
    """本板块针对该车型实际尝试过的取源轨迹，供缺失格写清「已试哪些源」。"""
    nodes = [node for node in (board_dag.get("nodes") or [])
             if isinstance(node, dict) and str(node.get("board")) == key]
    targeted = [node for node in nodes if model and model in str(node.get("question") or "")]
    traces = board_dag.get("react_traces") or {}
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for node in targeted or nodes:
        steps = traces.get(str(node.get("id"))) or []
        if steps:
            for step in steps:
                if not isinstance(step, dict):
                    continue
                tool = str(step.get("tool") or "")
                args = step.get("args") or {}
                query = str(args.get("query") or args.get("model") or args.get("keyword")
                            or node.get("question") or "")
                row = {"tier": _tool_tier(tool), "source": tool, "query": query[:120],
                       "result": _attempt_result(str(step.get("status")), int(step.get("count") or 0))}
                marker = (row["source"], row["query"])
                if marker not in seen:
                    seen.add(marker)
                    rows.append(row)
        else:
            tool = str(node.get("tool") or "")
            row = {"tier": _tool_tier(tool), "source": tool,
                   "query": str(node.get("question") or "")[:120],
                   "result": _attempt_result(str(node.get("status")), int(node.get("hits") or 0))}
            marker = (row["source"], row["query"])
            if marker not in seen:
                seen.add(marker)
                rows.append(row)
    return rows[:6]


def _merge_attempts(
    old: Any, new: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """合并历史与新取源轨迹，按（源, 查询）去重，保留历史在前。"""

    merged = [row for row in (old or []) if isinstance(row, dict)]
    seen = {(str(row.get("source")), str(row.get("query"))) for row in merged}
    for row in new or []:
        if not isinstance(row, dict):
            continue
        marker = (str(row.get("source")), str(row.get("query")))
        if marker in seen:
            continue
        seen.add(marker)
        merged.append(row)
    return merged[:12]


def _values_equal(left: str, right: str) -> bool:
    """值比较：去空白、忽略大小写，数字按数值比较。"""

    def _norm(text: str) -> str:
        return re.sub(r"\s+", "", str(text or "")).upper()

    first, second = _norm(left), _norm(right)
    if not first or not second:
        return False
    if first == second:
        return True
    try:
        return float(first) == float(second)
    except ValueError:
        return False


def _rewrite_board_matrix(
    matrix: dict[str, Any], key: str, board_dag: dict[str, Any],
) -> dict[str, Any]:
    """单板块复跑后保守合并该板块格子，并替换该板块的证据台账。

    板块 DAG 的 DAG-EV 编号从 001 重新开始，直接合并会与其它板块撞号被去重丢弃；
    这里先按主台账最大编号顺延改号，再逐格合并：
    - 新证据明确给出值（或等级不低于原值来源的冲突值）才覆盖；
    - 未覆盖的格保留原值、原回执与状态，只补取源轨迹；
    - 覆盖时旧值/旧回执写入 ``superseded`` 审计字段，可回滚。
    其它板块格子逐字节不动。
    """
    from utils.benchmark_contract import (
        evidence_tier,
        receipt_date,
        receipt_source_type,
    )

    dimensions = BOARD_CELL_DIMENSIONS.get(key) or {}
    nodes = [node for node in (board_dag.get("nodes") or [])
             if isinstance(node, dict) and str(node.get("board")) == key]
    matrix_evidence = matrix.setdefault("evidence", [])
    existing_ids = {str(ev.get("id")) for ev in matrix_evidence if isinstance(ev, dict)}
    numbers = [int(match.group(1)) for rid in existing_ids
               if (match := re.fullmatch(r"DAG-EV-(\d+)", rid))]
    next_number = max(numbers or [0]) + 1
    board_evidence: list[dict[str, Any]] = []
    for raw in board_dag.get("evidence") or []:
        if not isinstance(raw, dict) or str(raw.get("board") or "") != key:
            continue
        entry = dict(raw)
        entry["id"] = f"DAG-EV-{next_number}"
        next_number += 1
        board_evidence.append(entry)

    # 只替换本板块证据；但若其它板块的格子还引用着本板块旧证据（例如被
    # 升级路径误挂过来的），保留这些回执，避免其它板块因证据被删而验收回归。
    from utils.benchmark_contract import receipt_ids as _receipt_ids

    own_dimensions = set(dimensions)
    foreign_receipts: set[str] = set()
    for cell in matrix.get("cells") or []:
        if not isinstance(cell, dict) or str(cell.get("dimension")) in own_dimensions:
            continue
        foreign_receipts.update(
            str(rid) for rid in _receipt_ids(cell.get("receipt_id")))
    kept = [
        ev for ev in matrix_evidence
        if not (isinstance(ev, dict) and str(ev.get("board")) == key)
        or str(ev.get("id")) in foreign_receipts
    ]
    pruned = len(matrix_evidence) - len(kept)
    kept_ids = {str(ev.get("id")) for ev in kept if isinstance(ev, dict)}
    added = 0
    for entry in board_evidence:
        if entry["id"] in kept_ids:
            continue
        kept.append(entry)
        kept_ids.add(entry["id"])
        added += 1
    matrix["evidence"] = kept

    changed = 0
    missing = 0
    kept_count = 0
    filled = 0
    conflicts = 0
    semantic_mismatches = 0
    examples: list[dict[str, Any]] = []
    from utils.benchmark_contract import TIER_ORDER, receipt_ids as _receipt_ids

    for cell in matrix.get("cells") or []:
        if not isinstance(cell, dict):
            continue
        dimension = str(cell.get("dimension") or "")
        if dimension not in dimensions:
            continue
        model = str(cell.get("model") or "")
        before = {field: cell.get(field) for field in (
            "value", "unit", "status", "receipt_id", "source_tier", "source_type",
            "as_of", "missing_reason", "source_attempts")}
        if str(cell.get("status") or "") == "na":
            continue  # 不适用的格子不是缺失，不因复跑改成 missing
        picked = _pick_board_evidence(board_evidence, key, model, dimension)
        attempts = _board_attempts(board_dag, key, model)
        merged_attempts = _merge_attempts(cell.get("source_attempts"), attempts)
        old_value = str(cell.get("value") or "").strip()
        old_receipts = _receipt_ids(cell.get("receipt_id"))
        if old_value and not _dimension_value_ok(dimension, old_value):
            # 旧值本身就串了语义（如车机系统填芯片型号）：清为空并留审计，不静默保留。
            cell.setdefault("superseded", []).append({
                "value": old_value,
                "unit": str(cell.get("unit") or ""),
                "status": str(cell.get("status") or ""),
                "receipt_id": old_receipts,
                "source_tier": str(cell.get("source_tier") or ""),
                "source_type": str(cell.get("source_type") or ""),
                "as_of": str(cell.get("as_of") or ""),
                "missing_reason": "semantic_mismatch",
                "reason": "值语义与指标不符",
                "replaced_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            })
            cell.update({
                "status": "missing", "value": "", "receipt_id": [],
                "source_tier": "missing", "source_type": "missing",
                "missing_reason": (
                    f"原值「{old_value}」与「{dimension}」语义不符，已清空待重查"),
                "source_attempts": merged_attempts,
            })
            semantic_mismatches += 1
            missing += 1
            changed += 1
            examples.append({
                "model": model, "dimension": dimension,
                "before": {"value": old_value, "receipt_id": old_receipts,
                           "source_tier": str(before.get("source_tier") or "")},
                "after": {"value": "", "receipt_id": [], "source_tier": "missing"},
            })
            continue
        has_old = bool(old_value or old_receipts)
        adopt = False
        reason = ""
        if picked is not None:
            new_value = str(picked.get("_value") or "").strip()
            new_tier = evidence_tier(picked)
            old_tier = str(cell.get("source_tier") or "")
            if not has_old:
                adopt, reason = True, "filled"
            elif _values_equal(new_value, old_value):
                adopt, reason = True, "refreshed"
            elif TIER_ORDER.get(new_tier, 0) >= TIER_ORDER.get(old_tier, 0):
                adopt, reason = True, "conflict_stronger"
            else:
                # 新证据更弱且值不同：保守保留旧值与旧回执，只记录冲突。
                conflicts += 1
                cell["conflict_evidence"] = {
                    "receipt_id": str(picked.get("id")),
                    "value": new_value,
                    "unit": picked.get("_unit") or "",
                    "source_tier": new_tier,
                    "note": "新证据等级弱于原值来源，保留原值人工复核",
                }
        if adopt:
            if has_old:
                cell.setdefault("superseded", []).append({
                    "value": old_value,
                    "unit": str(cell.get("unit") or ""),
                    "status": str(cell.get("status") or ""),
                    "receipt_id": old_receipts,
                    "source_tier": str(cell.get("source_tier") or ""),
                    "source_type": str(cell.get("source_type") or ""),
                    "as_of": str(cell.get("as_of") or ""),
                    "missing_reason": str(cell.get("missing_reason") or ""),
                    "reason": reason,
                    "replaced_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                })
            tier = evidence_tier(picked)
            source_type = receipt_source_type(picked)
            cell.update({
                "value": picked.get("_value") or "",
                "unit": picked.get("_unit") or cell.get("unit") or "",
                "status": "confirmed" if tier == "P0" else "single_source",
                "receipt_id": [str(picked.get("id"))],
                "as_of": receipt_date(picked) or str(cell.get("as_of") or ""),
                "source_tier": tier,
                "source_type": source_type,
                "missing_reason": "",
                "evidence_origin": "miit" if source_type == "structured" else "p2_fallback",
                "source_attempts": merged_attempts,
                "note": f"板块复算｜{picked.get('source_name') or ''}｜{picked.get('summary') or ''}",
            })
            cell.pop("partial_missing", None)
            cell.pop("downgraded", None)
            cell.pop("downgrade_reason", None)
            cell.pop("conflict_evidence", None)
            filled += 1
        elif has_old:
            # 本轮没有覆盖到这一格：值和回执原样保留，只补取源轨迹。
            if merged_attempts != (cell.get("source_attempts") or []):
                cell["source_attempts"] = merged_attempts
            kept_count += 1
        else:
            semantic_note = _semantic_reject_note(board_evidence, key, model, dimension)
            cell.update({
                "status": "missing",
                "value": "",
                "receipt_id": [],
                "source_tier": "missing",
                "source_type": "missing",
                "missing_reason": semantic_note or (
                    f"本轮 {key} 板块 {len(nodes)} 个节点未取得「{dimension}」证据"
                ),
                "source_attempts": merged_attempts,
            })
            missing += 1
        after = {field: cell.get(field) for field in before}
        if before != after:
            changed += 1
            examples.append({
                "model": model,
                "dimension": dimension,
                "before": {field: before.get(field) for field in ("value", "receipt_id", "source_tier")},
                "after": {field: after.get(field) for field in ("value", "receipt_id", "source_tier")},
            })
    return {
        "board": key,
        "cells_changed": changed,
        "cells_missing": missing,
        "cells_kept": kept_count,
        "cells_filled": filled,
        "cells_conflicts": conflicts,
        "cells_semantic_mismatch": semantic_mismatches,
        "evidence_added": added,
        "evidence_pruned": pruned,
        "examples": examples[:8],
    }


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16] if path.is_file() else ""


class StageRun:
    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir
        self.outputs = run_dir / "outputs"
        self.working = run_dir / "working"
        self.state_path = run_dir / "stage-state.json"
        self.state = _load_json(self.state_path) if self.state_path.is_file() else {"stages": {}}
        self.state.setdefault("stages", {})

    def record(self, stage: str, *, status: str, started: float, artifacts: list[Path],
               tokens_in: int = 0, tokens_out: int = 0, tool_calls: int = 0,
               model_calls: int | None = None, key: str = "", error: str = "",
               token_source: str = "", guard_reserved_tokens: int = 0,
               actual_tokens: int = 0, failure_class: str = "",
               recovery_action: str = "") -> dict[str, Any]:
        entries = [str(item.relative_to(self.run_dir)) for item in artifacts if item.exists()]
        stage_id = contract_version = ""
        try:
            from utils.benchmark_stage_contract import CONTRACT_VERSION, contract_for

            stage_id = contract_for(stage).stage_id
            contract_version = CONTRACT_VERSION
        except (ValueError, TypeError):
            pass
        entry = {
            "status": status,
            "stage_id": stage_id,
            "contract_version": contract_version,
            "failure_class": failure_class,
            "recovery_action": recovery_action,
            "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "model_calls": (model_calls if model_calls is not None
                            else (1 if tokens_in or tokens_out else 0)),
            "input_tokens": tokens_in,
            "output_tokens": tokens_out,
            "total_tokens": tokens_in + tokens_out,
            "cost_cny": round((tokens_in + tokens_out) * COST_PER_TOKEN, 4),
            "tool_calls": tool_calls,
            "token_source": token_source,
            "guard_reserved_tokens": int(guard_reserved_tokens or 0),
            "actual_tokens": int(actual_tokens or tokens_in + tokens_out),
            "artifacts": entries,
            "key": key,
            "error": error,
        }
        self.state["stages"][stage] = entry
        _write_json(self.state_path, self.state)
        # job manifest 同步阶段成本，供 job-final 直接查询。
        manifest = self.run_dir / "state.json"
        if manifest.is_file():
            try:
                data = _load_json(manifest)
                data["stages"] = self.state["stages"]
                _write_json(manifest, data)
            except (OSError, ValueError, TypeError):
                pass
        return entry

    def require(self, *relatives: str) -> None:
        missing = [rel for rel in relatives if not (self.run_dir / rel).is_file()]
        if missing:
            raise SystemExit(
                f"缺上游产物：{'、'.join(missing)}。请先跑对应阶段；本命令不会隐式重算上游。"
            )


def _config() -> dict[str, Any]:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env", override=True)
    return _load_json(ROOT / "model_config" / "config.json")


def _request_data(run: StageRun) -> dict[str, Any]:
    for name in ("request.json", "state.json",
                 "inputs/request.json", "inputs/state.json"):
        path = run.run_dir / name
        if not path.is_file():
            continue
        try:
            return _load_json(path)
        except (OSError, ValueError):
            continue
    return {}


def _question(run: StageRun) -> str:
    data = _request_data(run)
    text = str(data.get("question") or (data.get("request") or {}).get("question") or "")
    if text:
        return text
    raise SystemExit("缺题面：run 目录下 request.json/state.json 没有 question。")


def _parse_stage(run: StageRun, _: dict[str, Any]) -> list[Path]:
    data = _request_data(run)
    target = str(data.get("target") or "").strip()
    competitors = [str(item).strip() for item in (data.get("competitors") or [])
                   if str(item).strip()]
    out = run.outputs / "scope.json"
    if target:
        # 回放：request.json 已带解析结果，直接复用，不再调用模型重算。
        _write_json(out, {"target": target, "competitors": competitors,
                          "scope_notes": [], "source": "request.json"})
        return [out]
    from utils.benchmark_evidence import extract_scope

    target, competitors, notes = asyncio.run(extract_scope(_config(), _question(run)))
    _write_json(out, {"target": target, "competitors": competitors, "scope_notes": notes})
    return [out]


def _plan_stage(run: StageRun, _: dict[str, Any]) -> list[Path]:
    from utils.benchmark_board_plan import infer_board_applicability

    applicability = infer_board_applicability(_question(run))
    out = run.outputs / "boards.json"
    _write_json(out, applicability)
    return [out]


def _freeze_stage(run: StageRun, _: dict[str, Any]) -> list[Path]:
    plan = run.outputs / "benchmark-plan-frozen.json"
    run.require("outputs/benchmark-plan-frozen.json")
    data = _load_json(plan)
    if not (data.get("audit") or {}).get("passed", True):
        raise SystemExit("冻结计划未通过审核，拒绝继续。")
    return [plan]


def _board_stage(run: StageRun, key: str, config: dict[str, Any] | None = None) -> list[Path]:
    """单板块真实执行：只装配该板块的规划、工具、ReAct 决策与复盘。

    产物写 outputs/board-runs/<key>/，再按板块替换回主 dag，其它板块节点保持不变。
    """
    run.require("outputs/benchmark-dag.json")
    from agents.benchmark_agent import build_benchmark_dag_tools
    from utils.benchmark_evidence import run_benchmark_evidence
    from utils.harness import RunHarness, set_active_harness

    config = config if config is not None else _config()
    question = _question(run)
    budget = int((config.get("benchmark_board") or {}).get("token_budget") or 150_000)
    board_dir = run.outputs / "board-runs" / key
    board_dir.mkdir(parents=True, exist_ok=True)
    from knowledge.fallback_trace import TRACE_FILENAME

    # trace 必须落到文件；直接传 outputs 目录会退化成 outputs.tmp -> outputs 的
    # 目录替换，在 Windows 上抛 PermissionError。
    tools = build_benchmark_dag_tools(
        knowledge_trace_path=str(run.outputs / TRACE_FILENAME)
    )
    harness = RunHarness(f"{run.run_dir.name}-board-{key}", "competitor_benchmark")
    set_active_harness(harness)
    failure = ""
    try:
        result = asyncio.run(run_benchmark_evidence(
            config=config, question=question, tools=tools, run_id=run.run_dir.name,
            path=board_dir / "benchmark-dag.json",
            max_seconds=240, max_nodes=16, max_waves=3,
            react_boards={key}, board_filter={key}, token_budget=budget,
        ))
    except RuntimeError as exc:
        if "token budget" not in str(exc):
            raise
        # 预算在节点执行中触发：保留主 dag 与矩阵原样，只记录本板块失败原因。
        failure = str(exc)
        result = {"evidence": [], "evidence_gaps": [failure]}
    summary = harness.summary([])
    usage = result.get("token_usage") or {}
    # 记账口径留痕：guard=守卫回传的用量快照，harness=外层 harness 兜底汇总。
    # 守卫拒绝时的真实消耗只出现在 gap 文本里，不能与这里的数字直接对比。
    token_source = "guard" if usage else "harness"

    def _pick(name: str) -> int:
        return int(usage.get(name) or summary.get(name) or 0)
    input_tokens = _pick("input_tokens")
    output_tokens = _pick("output_tokens")
    tokens_total = _pick("total_tokens")
    model_calls = _pick("model_calls")
    guard_reserved_tokens = int(usage.get("guard_reserved_tokens") or 0)
    actual_tokens = int(usage.get("actual_tokens") or tokens_total)
    dag_path = board_dir / "benchmark-dag.json"
    board_dag = _load_json(dag_path) if dag_path.is_file() else {"nodes": []}
    board_nodes = [node for node in board_dag.get("nodes") or []
                   if isinstance(node, dict) and str(node.get("board")) == key]
    tool_calls = sum(
        len(node.get("calls") or []) if isinstance(node.get("calls"), list)
        else int(node.get("calls") or 0)
        for node in board_nodes
    )
    gaps = [str(item) for item in (result.get("evidence_gaps") or [])]
    # 只看本轮 budget_gaps：evidence_gaps 里会回放历史反思文本，
    # 旧轮次的「token budget would be exceeded」不能把本轮误判成超预算。
    budget_stopped = bool(result.get("budget_gaps"))
    matrix_stats: dict[str, Any] = {}
    if not failure and actual_tokens <= budget:
        main_dag = _load_json(run.outputs / "benchmark-dag.json")
        kept = [node for node in main_dag.get("nodes") or []
                if isinstance(node, dict) and str(node.get("board")) != key]
        main_dag["nodes"] = kept + board_nodes
        _write_json(run.outputs / "benchmark-dag.json", main_dag)
        matrix_path = run.outputs / "benchmark-matrix.json"
        if matrix_path.is_file():
            matrix = _load_json(matrix_path)
            matrix_stats = _rewrite_board_matrix(matrix, key, board_dag)
            _write_json(matrix_path, matrix)
    budget_exceeded = bool(failure) or actual_tokens > budget or budget_stopped
    out = run.outputs / f"stage-board-{key}.json"
    _write_json(out, {
        "board": key,
        "mode": "live",
        "nodes": len(board_nodes),
        "failed": sum(1 for node in board_nodes if str(node.get("status")) == "failed"),
        "elapsed_ms": int(summary.get("elapsed_ms") or 0),
        "model_calls": model_calls,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": tokens_total,
        "actual_tokens": actual_tokens,
        "guard_reserved_tokens": guard_reserved_tokens,
        "cost_cny": round(actual_tokens * COST_PER_TOKEN, 4),
        "token_source": token_source,
        "tool_calls": tool_calls,
        "token_budget": budget,
        "budget_exceeded": budget_exceeded,
        "other_boards_touched": [],
        "evidence": len(result.get("evidence") or []),
        "gaps": (result.get("evidence_gaps") or [])[:10],
        "error": failure,
        "dag_path": str(dag_path.relative_to(run.run_dir)),
        "matrix": matrix_stats,
    })
    run.state.setdefault("_tokens", {})[key] = {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "model_calls": model_calls,
        "tool_calls": tool_calls,
        "token_source": token_source,
        "guard_reserved_tokens": guard_reserved_tokens,
        "actual_tokens": actual_tokens,
    }
    _write_json(run.state_path, run.state)
    if budget_exceeded:
        raise SystemExit(
            f"板块 {key} 触发 token 上限（actual={actual_tokens}, "
            f"guard_reserved={guard_reserved_tokens}, budget={budget}）。"
            + (f"原因：{failure}" if failure else ""))
    return [out]


def _evidence_stage(run: StageRun, _: dict[str, Any]) -> list[Path]:
    run.require("outputs/benchmark-dag.json", "outputs/benchmark-matrix.json")
    from utils.benchmark_validation import _merge_dag_evidence

    matrix = _load_json(run.outputs / "benchmark-matrix.json")
    _merge_dag_evidence(matrix, run.outputs)
    out = run.outputs / "benchmark-matrix.json"
    _write_json(out, matrix)
    return [out]


def _matrix_stage(run: StageRun, _: dict[str, Any]) -> list[Path]:
    run.require("outputs/benchmark-matrix.json")
    import app

    matrix = _load_json(run.outputs / "benchmark-matrix.json")
    dag = _load_json(run.outputs / "benchmark-dag.json") if (run.outputs / "benchmark-dag.json").is_file() else {}
    failed = {str(node.get("id")) for node in dag.get("nodes") or []
              if isinstance(node, dict) and str(node.get("status")) == "failed"}
    app._normalize_matrix_cells(matrix, failed)
    app._backfill_missing_contract_fields(matrix)
    errors = app._prewrite_matrix_errors(matrix)
    out = run.outputs / "benchmark-matrix.json"
    _write_json(out, matrix)
    if errors:
        raise SystemExit("矩阵写入前校验失败：" + "；".join(errors[:6]))
    return [out]


async def _write_chapter(run: StageRun, part: str, config: dict[str, Any]) -> Path:
    from utils import benchmark_chapter_writer as writer

    run.require("outputs/benchmark-matrix.json", "outputs/benchmark-dag.json")
    spec = next((item for item in writer.CHAPTER_SPECS if item["part"] == part), None)
    if spec is None:
        raise SystemExit(f"未知章节：{part}；可选：{'、'.join(item['part'] for item in writer.CHAPTER_SPECS)}")
    matrix = _load_json(run.outputs / "benchmark-matrix.json")
    dag = _load_json(run.outputs / "benchmark-dag.json")
    from utils.harness import RunHarness, set_active_harness

    harness = RunHarness(f"{run.run_dir.name}-{part}", "competitor_benchmark")
    set_active_harness(harness)
    shared = writer.build_shared_digest(matrix, dag, _question(run))
    result = await writer._write_one(
        spec, config=config, shared=shared, matrix=matrix,
        parts_dir=run.working / "report-parts",
        deadline=time.monotonic() + 150,
    )
    body = result.get("text") if result.get("ok") else writer._fallback_part(
        spec, matrix, str(result.get("reason") or "失败"))
    out = run.working / "report-parts" / f"{part}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(str(body).strip() + "\n", encoding="utf-8")
    run.state.setdefault("_tokens", {})[part] = {
        "input_tokens": result.get("input_tokens", 0),
        "output_tokens": result.get("output_tokens", 0),
        "attempts": result.get("attempts", 0),
    }
    _write_json(run.state_path, run.state)
    if not result.get("ok"):
        raise SystemExit(f"章节 {part} 失败：{result.get('reason')}")
    return out


def _assemble_stage(run: StageRun, _: dict[str, Any]) -> list[Path]:
    from utils.report_parts import assemble_parts

    parts = run.working / "report-parts"
    if not parts.is_dir() or not list(parts.glob("*.md")):
        raise SystemExit("缺分章稿：working/report-parts 为空。")
    result = assemble_parts(run.run_dir, "outputs/benchmark-report.md")
    if not result.get("passed"):
        raise SystemExit("装配失败：" + "；".join(result.get("failures") or []))
    html_path = run.outputs / "benchmark-report.html"
    if html_path.is_file():
        from utils.same_source_report import SameSourceError, assert_same_source

        try:
            assert_same_source(
                (run.outputs / "benchmark-report.md").read_text(encoding="utf-8"),
                html_path.read_text(encoding="utf-8"),
            )
        except SameSourceError as exc:
            raise SystemExit("装配失败（MD/HTML 不同源）：" + str(exc)) from exc
    return [run.outputs / "benchmark-report.md"]


def _required_boards(run: StageRun) -> dict[str, tuple[str, ...]]:
    """从板块适用性产物读出必选板块，用于验收时检查板块覆盖。"""

    for name in ("outputs/boards.json", "outputs/benchmark-plan-frozen.json"):
        path = run.run_dir / name
        if not path.is_file():
            continue
        try:
            data = _load_json(path)
        except (OSError, ValueError):
            continue
        applicability = data.get("board_applicability") or {}
        return {
            str(board): BOARD_CELL_DIMENSIONS[str(board)]
            for board, status in applicability.items()
            if status == "required" and str(board) in BOARD_CELL_DIMENSIONS
        }
    return {}


def _validate_stage(run: StageRun, _: dict[str, Any]) -> list[Path]:
    from utils.benchmark_report_harness import evaluate_report_draft
    from utils.benchmark_validation import check_report_judgment_gates, validate_matrix

    run.require("outputs/benchmark-report.md", "outputs/benchmark-matrix.json")
    matrix = _load_json(run.outputs / "benchmark-matrix.json")
    text = (run.outputs / "benchmark-report.md").read_text(encoding="utf-8")
    draft = evaluate_report_draft(text, matrix)
    matrix_issues = validate_matrix(matrix, required_boards=_required_boards(run))
    judgment_gates = check_report_judgment_gates(text, matrix)
    out = run.outputs / "stage-validation.json"
    _write_json(out, {
        "report_passed": draft.get("passed"),
        "report_problems": draft.get("problems"),
        "conclusions_checked": (draft.get("conclusions") or {}).get("checked"),
        "matrix_issues": matrix_issues[:20],
        "judgment_gates": judgment_gates[:20],
    })
    if not draft.get("passed") or matrix_issues or judgment_gates:
        raise SystemExit("验收未通过，详见 outputs/stage-validation.json")
    return [out]


def execute(run: StageRun, stage: str, config: dict[str, Any]) -> list[Path]:
    if stage == "parse":
        return _parse_stage(run, config)
    if stage == "plan":
        return _plan_stage(run, config)
    if stage == "freeze":
        return _freeze_stage(run, config)
    if stage.startswith("board:"):
        return _board_stage(run, stage.split(":", 1)[1], config)
    if stage == "evidence":
        return _evidence_stage(run, config)
    if stage == "matrix":
        return _matrix_stage(run, config)
    if stage == "assemble":
        return _assemble_stage(run, config)
    if stage == "validate":
        return _validate_stage(run, config)
    if stage.startswith("report:"):
        part = stage.split(":", 1)[1]
        return [asyncio.run(_write_chapter(run, part, config))]
    raise SystemExit(f"未知阶段：{stage}")


def _stage_id(stage: str) -> str:
    """阶段标签 → 阶段编号；未知标签沿用旧的 s0 兜底。"""
    try:
        from utils.benchmark_stage_contract import contract_for

        return contract_for(stage).stage_id
    except (ValueError, TypeError):
        return "s0"


def _record_stage_failure(run: StageRun, stage: str, exc: BaseException) -> dict[str, Any]:
    """阶段失败收口：分类 + 恢复动作 + 追加 recovery.jsonl，返回恢复计划。"""
    from utils.benchmark_recovery import classify_failure, plan_recovery, record_recovery
    from utils.benchmark_stage_contract import contract_for

    error = str(exc) or exc.__class__.__name__
    contract = None
    try:
        contract = contract_for(stage)
    except (ValueError, TypeError):
        pass
    failure_class = classify_failure(error=error)
    plan = plan_recovery(failure_class, contract=contract)
    record_recovery(
        run.run_dir / "recovery.jsonl", run_id=run.run_dir.name, stage=stage,
        failure_class=failure_class, reason=error, contract=contract, outcome="failed",
    )
    return plan


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="竞品对标阶段入口")
    sub = parser.add_subparsers(dest="command", required=True)
    status = sub.add_parser("status")
    status.add_argument("--run", required=True)
    run_p = sub.add_parser("run")
    run_p.add_argument("--run", required=True)
    run_p.add_argument("--stage", default="")
    run_p.add_argument("--from", dest="from_stage", default="")
    run_p.add_argument("--then", default="")
    run_p.add_argument("--token-budget", type=int, default=0)
    contract_p = sub.add_parser("contract", help="打印阶段契约注册表（离线，不执行阶段）")
    contract_p.add_argument("--json", action="store_true", help="输出 JSON")
    baseline_p = sub.add_parser("baseline", help="采集并落盘运行基线（离线）")
    baseline_p.add_argument("--run", required=True)
    baseline_p.add_argument("--compare", default="", help="叠加另一个 run 的版本差异")
    budget_p = sub.add_parser("budget", help="聚合预算/超时/重试并落盘（离线）")
    budget_p.add_argument("--run", required=True)
    repair_p = sub.add_parser("repair", help="生成局部重跑计划并创建 repair 子运行（离线）")
    repair_p.add_argument("--run", required=True)
    repair_p.add_argument("--stage", default="")
    repair_p.add_argument("--reason", default="")
    args = parser.parse_args(argv)

    if args.command == "repair":
        from utils.benchmark_repair import create_repair_run

        run_dir = RUNS_DIR / args.run
        if not run_dir.is_dir():
            raise SystemExit(f"run 不存在：{run_dir}")
        child_dir, plan = create_repair_run(run_dir, stage=args.stage, reason=args.reason)
        print(json.dumps(
            {"run_dir": str(child_dir), "plan": plan}, ensure_ascii=False, indent=2))
        return 0

    if args.command == "budget":
        from utils.benchmark_budget import build_run_budget, summarize_budget

        run_dir = RUNS_DIR / args.run
        if not run_dir.is_dir():
            raise SystemExit(f"run 不存在：{run_dir}")
        budget = build_run_budget(run_dir, run_id=args.run)
        print(json.dumps(
            {"budget": budget, "summary": summarize_budget(budget)},
            ensure_ascii=False, indent=2))
        return 0

    if args.command == "baseline":
        from utils.benchmark_baseline import (
            collect_baseline,
            diff_baseline,
            write_baseline,
        )

        run_dir = RUNS_DIR / args.run
        if not run_dir.is_dir():
            raise SystemExit(f"run 不存在：{run_dir}")
        baseline = collect_baseline(ROOT, run_dir)
        write_baseline(run_dir, baseline)
        if args.compare:
            other_dir = RUNS_DIR / args.compare
            if not other_dir.is_dir():
                raise SystemExit(f"对比 run 不存在：{other_dir}")
            other = collect_baseline(ROOT, other_dir)
            print(json.dumps(
                {"baseline": baseline, "compare": other, "diff": diff_baseline(other, baseline)},
                ensure_ascii=False, indent=2))
            return 0
        print(json.dumps(baseline, ensure_ascii=False, indent=2))
        return 0

    if args.command == "contract":
        from utils.benchmark_stage_contract import contracts_document

        document = contracts_document()
        if args.json:
            print(json.dumps(document, ensure_ascii=False, indent=2))
            return 0
        print(f"{document['version']}  阶段顺序：{' → '.join(document['stage_order'])}")
        for item in document["contracts"]:
            budget = item["token_budget"] or "无独立硬预算"
            print(
                f"{item['stage_id']} {item['name']}（{item['label']}）"
                f"失败={item['failure_policy']} 重试≤{item['retry_limit']} "
                f"预算={budget} 超时={item['timeout_seconds']}s "
                f"人工介入={'是' if item['human_intervention'] else '否'}"
            )
        return 0

    run = StageRun(RUNS_DIR / args.run)
    if not run.run_dir.is_dir():
        raise SystemExit(f"run 不存在：{run.run_dir}")
    if args.command == "status":
        print(json.dumps(run.state.get("stages") or {}, ensure_ascii=False, indent=2))
        return 0

    config = _config()
    if args.token_budget > 0:
        config.setdefault("benchmark_board", {})["token_budget"] = args.token_budget
    stages: list[str] = []
    if args.from_stage:
        start = args.from_stage if args.from_stage.startswith("s") else f"s{args.from_stage}"
        if start not in STAGE_ORDER:
            raise SystemExit(f"未知阶段编号：{args.from_stage}")
        for code in STAGE_ORDER[STAGE_ORDER.index(start):]:
            stages.extend({
                "s1": ["parse"], "s2": ["plan"], "s3": ["freeze"],
                "s4": [f"board:{key}" for key in BOARD_KEYS],
                "s5": ["evidence"], "s6": ["matrix"],
                "s7": ["report:02-结论先行", "report:07-核心判定矩阵", "report:05-分维度判读",
                       "report:09-证据索引", "report:01-摘要", "report:10-数据缺口",
                       "report:04-数据与口径", "report:03-目标与竞品池", "report:06-档位判断"],
                "s8": ["assemble"], "s9": ["validate"],
            }[code])
    elif args.stage:
        stages = [args.stage]
        if args.then:
            stages.extend(item.strip() for item in args.then.split(",") if item.strip())
    else:
        raise SystemExit("需要 --stage 或 --from")

    for stage in stages:
        started = time.monotonic()
        stage_id = _stage_id(stage)
        try:
            artifacts = execute(run, stage, config)
        except SystemExit as exc:
            failed_tokens = (run.state.get("_tokens") or {}).get(stage.split(":", 1)[-1], {})
            plan = _record_stage_failure(run, stage, exc)
            run.record(stage, status="failed", started=started, artifacts=[],
                       token_source=str(failed_tokens.get("token_source") or ""),
                       error=str(exc) or "缺上游或校验失败",
                       failure_class=plan["failure_class"],
                       recovery_action=plan["action"])
            raise
        from utils.benchmark_stage_contract import check_outputs

        missing_outputs = check_outputs(stage, run.run_dir)
        if missing_outputs:
            message = f"契约产物缺失：{'、'.join(missing_outputs)}"
            plan = _record_stage_failure(run, stage, SystemExit(message))
            run.record(stage, status="failed", started=started, artifacts=artifacts,
                       error=message, failure_class=plan["failure_class"],
                       recovery_action=plan["action"])
            raise SystemExit(message)
        tokens = (run.state.get("_tokens") or {}).get(stage.split(":", 1)[-1], {})
        entry = run.record(
            stage, status="completed", started=started, artifacts=artifacts,
            tokens_in=int(tokens.get("input_tokens") or 0),
            tokens_out=int(tokens.get("output_tokens") or 0),
            model_calls=tokens.get("model_calls"),
            tool_calls=int(tokens.get("tool_calls") or 0),
            token_source=str(tokens.get("token_source") or ""),
            guard_reserved_tokens=int(tokens.get("guard_reserved_tokens") or 0),
            actual_tokens=int(tokens.get("actual_tokens") or 0),
            key=_sha(artifacts[0]) if artifacts else "",
        )
        print(json.dumps({"stage": stage, "id": stage_id, **entry}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
