# -*- coding: utf-8 -*-
"""S3 波3：把价格三源与落地价估算写成矩阵格，并与 fixtures 基线逐格 diff。

用法：
    ..\\Scripts\\python.exe -B scripts/build_wave3_price.py `
        --out <run>/benchmark-matrix.json --diff <out>/wave3-diff.json

只读库；默认 base 为波2 的 live 矩阵，输出新矩阵到波3 目录，不改波2 产物。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.benchmark_price_live import (  # noqa: E402
    COLUMN_LABELS, COLUMNS, TARGET_MONTH, collect_price_wave3,
)
from utils.pool_spec import load_pool, pool_argument  # noqa: E402

DEFAULT_BASE = ROOT / ("outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/"
                       "run-20261213-wave2/benchmark-matrix.json")
DEFAULT_BASELINE = ROOT / ("outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/"
                           "run-20261212-01/fixtures/price-receipts.json")
DEFAULT_OUT = ROOT / ("outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/"
                      "run-20261213-wave3/benchmark-matrix.json")
DEFAULT_DIFF = ROOT / ("outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/"
                       "wave3-diff.json")

DIMENSIONS = (
    ("dongchedi_owner_price", "懂车帝车主提交价"),
    ("user_submitted_price", "汽车之家用户自报成交价"),
    ("editor_market_price", "车主之家编辑行情价"),
    ("landing_price", "落地价（估算）"),
)


def _fmt(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f}".rstrip("0").rstrip(".")


def _month_note(block: dict[str, Any]) -> str:
    month = block.get("month_used") or "—"
    suffix = "（目标月无样本，回退最近有样本月）" if block.get("fallback") else ""
    return f"{month}{suffix}"


def _price_cell(model: str, column: str, block: dict[str, Any], level: str) -> dict[str, Any]:
    common = {"model": model, "dimension": column, "level": "model", "unit": "万元"}
    if not block.get("n"):
        return {
            **common, "value": "na", "status": "na", "receipt_id": "", "as_of": "",
            "evidence_origin": "miit", "measure_basis": COLUMN_LABELS[column],
            "note": f"缺失分类：{block.get('missing_reason') or ''}｜月份 {TARGET_MONTH}｜级别 {level}",
            "missing_reason": f"{block.get('missing_reason')}：{COLUMN_LABELS[column]} 在 2026-10 及可回退月份无可用样本",
            "source_tier": "missing", "source_type": "missing",
        }
    return {
        **common, "value": float(block["median"]), "status": "single_source",
        "receipt_id": block["receipt_id"], "as_of": block["as_of"],
        "evidence_origin": "miit", "measure_basis": COLUMN_LABELS[column],
        "note": (f"{COLUMN_LABELS[column]}｜月内样本 {block['n']}/{block['denominator']} 行｜"
                 f"P25 {_fmt(block['p25'])} / 中位 {_fmt(block['median'])} / "
                 f"P75 {_fmt(block['p75'])} 万元｜月份 {_month_note(block)}｜级别 {level}｜"
                 f"全窗口 n={block['alltime']['n']} 中位 {_fmt(block['alltime']['median'])}"),
        "missing_reason": "", "source_tier": "P1", "source_type": "structured",
    }


def _landing_cell(model: str, block: dict[str, Any], level: str) -> dict[str, Any]:
    common = {"model": model, "dimension": "landing_price", "level": "model", "unit": "万元"}
    if not block.get("n"):
        return {
            **common, "value": "na", "status": "na", "receipt_id": "", "as_of": "",
            "evidence_origin": "miit", "measure_basis": "落地价估算",
            "note": f"缺失分类：{block.get('missing_reason') or ''}｜未写成交价",
            "missing_reason": f"{block.get('missing_reason')}：无落地价可用样本",
            "source_tier": "missing", "source_type": "missing", "estimate": False,
        }
    return {
        **common, "value": float(block["mid"]), "status": "inferred",
        "receipt_id": block["receipt_id"], "as_of": block["as_of"],
        "evidence_origin": "miit", "measure_basis": "落地价估算（含税/险/上牌）",
        "note": (f"落地价估算｜低 {_fmt(block['low'])} / 中 {_fmt(block['mid'])} / "
                 f"高 {_fmt(block['high'])} 万元｜n={block['n']}/{block['denominator']}｜"
                 f"月份 {_month_note({'month_used': block.get('month_used')})}｜级别 {level}｜"
                 "estimate=true，非票面成交价"),
        "missing_reason": "", "source_tier": "P1", "source_type": "structured",
        "estimate": True, "estimate_params": block.get("params") or {},
    }


def _evidence(model: str, column: str, block: dict[str, Any], cell: dict[str, Any]) -> dict[str, Any]:
    summary = (f"{COLUMN_LABELS.get(column, '落地价估算')} {model} "
               f"{_month_note(block)} n={block.get('n')}/{block.get('denominator')} "
               f"中位 {_fmt(block.get('median') if column != 'landing_price' else block.get('mid'))} 万元")
    return {
        "id": block["receipt_id"],
        "source_type": "structured", "source_kind": "structured", "board": "price",
        "relevance": "有效证据", "source_name": block.get("source_table", "public.terminal_price_4d_landing"),
        "url_or_record_id": f"{block.get('source_table')}|model={model}|month={block.get('month_used')}",
        "published_at": block.get("as_of") or "", "entities": [model], "grade": "B",
        "provenance_verified": True, "verdict": "supported", "summary": summary,
        "quote": f"n={block.get('n')}/{block.get('denominator')}",
        "receipt_ids": [block["receipt_id"]], "fingerprint": "",
    }


def _change_type(baseline: dict[str, Any], live: dict[str, Any], column: str) -> tuple[str, str]:
    base_n = int(baseline.get("n") or 0)
    live_n = int(live.get("n") or 0)
    if column == "landing_price":
        return ("新增格" if live_n else "仍缺",
                "fixtures 无落地价维度，波3 首次产出（estimate）")
    if base_n and live_n:
        base_mid, live_mid = baseline.get("median_wan"), live.get("median")
        if base_mid is not None and live_mid is not None and abs(float(base_mid) - float(live_mid)) <= 0.005:
            return "值相同", f"中位数一致；口径 {baseline.get('window') or '全窗口'}→{live.get('month_used')}"
        return "值变化", f"口径 {baseline.get('window') or '全窗口'}→{live.get('month_used')} 月内，中位数变化"
    if base_n and not live_n:
        return "由有转缺", f"基线 n={base_n}；真源 {live.get('month_used') or TARGET_MONTH} 无样本"
    if not base_n and live_n:
        return "由缺转有", f"基线 n=0；真源 {live.get('month_used')} 有 {live_n} 条"
    return "仍缺", "基线与真源均无样本"


def build_diff(payload: dict[str, Any], baseline: dict[str, Any], models: list[str]) -> dict[str, Any]:
    base_models = baseline.get("models") or {}
    per_column_coverage: dict[str, Any] = {}
    cells: list[dict[str, Any]] = []
    missing: dict[str, list[str]] = {}
    for column in COLUMNS + ("landing_price",):
        covered = 0
        samples = 0
        denominators = 0
        for model in models:
            live_block = payload["models"][model]
            if column == "landing_price":
                live = live_block.get("landing") or {}
                base = {}
            else:
                live = (live_block.get("columns") or {}).get(column) or {}
                base = ((base_models.get(model) or {}).get("columns") or {}).get(column) or {}
            change, reason = _change_type(base, live, column)
            if live.get("n"):
                covered += 1
                samples += int(live["n"])
                denominators += int(live.get("denominator") or 0)
            elif live.get("missing_reason"):
                missing.setdefault(live["missing_reason"], []).append(f"{model}/{column}")
            cells.append({
                "model": model, "column": column,
                "level": live_block["mapping"].get("vehicle_class") or "",
                "baseline": {"n": base.get("n") or 0, "median": base.get("median_wan"),
                             "window": base.get("window") or ""},
                "live": {"n": live.get("n") or 0, "median": live.get("median") if column != "landing_price"
                         else live.get("mid"), "month_used": live.get("month_used") or "",
                         "fallback": bool(live.get("fallback")), "denominator": live.get("denominator") or 0,
                         "alltime_n": (live.get("alltime") or {}).get("n"),
                         "alltime_median": (live.get("alltime") or {}).get("median"),
                         "low": live.get("low"), "high": live.get("high")},
                "change": change, "reason": reason,
            })
        per_column_coverage[column] = {
            "cars": covered, "of": len(models), "samples": samples, "denominator": denominators,
            "rate": round(covered / len(models), 4) if models else 0.0,
        }

    summary = {"added": 0, "value_changed": 0, "na_to_value": 0,
               "value_to_na": 0, "still_missing": 0, "unchanged": 0}
    for cell in cells:
        mapping = {"新增格": "added", "值变化": "value_changed", "由缺转有": "na_to_value",
                   "由有转缺": "value_to_na", "仍缺": "still_missing", "值相同": "unchanged"}
        summary[mapping[cell["change"]]] += 1

    return {
        "generated_at": date.today().isoformat(),
        "target_month": payload.get("target_month"),
        "baseline": "fixtures/price-receipts.json（全窗口，2026-12-12 生成）",
        "live": "146 库只读：dongchedi/autohome 口碑表 + terminal_price_4d_landing（月内取值，必要时回退）",
        "coverage": per_column_coverage,
        "summary": summary,
        "missing_reasons": {key: sorted(value) for key, value in sorted(missing.items())},
        "cells": cells,
    }


def _quality_issues(payload: dict[str, Any]) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    for model, block in payload["models"].items():
        editor = block["columns"]["editor_market_price"]
        if editor.get("missing_reason") == "表无此车型":
            issues.append({"kind": "series_absent", "model": model,
                           "detail": "terminal_price_4d_landing.series 无此车系，编辑行情与落地价无法产出"})
        if editor.get("fallback"):
            issues.append({"kind": "month_fallback", "model": model,
                           "detail": f"2026-10 无行情样本，回退 {editor.get('month_used')}（可能是当月未完结）"})
        dirty = (block.get("quality") or {}).get("city_prefixed_series_rows") or 0
        if dirty:
            issues.append({"kind": "dirty_series_values", "model": model,
                           "detail": f"series 字段混入「城市+车系」脏值 {dirty} 行，已按精确匹配剔除"})
        for column in ("dongchedi_owner_price", "user_submitted_price"):
            block_col = block["columns"][column]
            if block_col.get("fallback"):
                issues.append({"kind": "thin_month", "model": model, "column": column,
                               "detail": f"2026-10 无样本，回退 {block_col.get('month_used')}；"
                                         f"全窗口 n={block_col['alltime']['n']}"})
    return issues


def _comparability(payload: dict[str, Any], models: list[str]) -> dict[str, Any]:
    """跨车可比性：同列必须同月且最小样本 ≥10，否则判定降为待核。"""

    result: dict[str, Any] = {}
    for column in COLUMNS:
        blocks = [(payload["models"][model]["columns"][column]) for model in models]
        used = [block for block in blocks if block.get("n")]
        months = sorted({block.get("month_used") or "" for block in used})
        min_n = min((int(block["n"]) for block in used), default=0)
        if not used:
            ok, reason = False, "无样本"
        elif len(months) > 1:
            ok, reason = False, f"月份不一致（{'/'.join(months)}）"
        elif min_n < 10:
            ok, reason = False, f"样本量不足（最小 n={min_n}）"
        else:
            ok, reason = True, "同月、样本充足"
        result[column] = {"comparable": ok, "months": months, "min_n": min_n, "reason": reason}
        for model in models:
            payload["models"][model]["columns"][column]["comparability"] = result[column]
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--diff", default=str(DEFAULT_DIFF))
    parser.add_argument("--base", default=str(DEFAULT_BASE))
    parser.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    parser.add_argument("--month", default=TARGET_MONTH)
    parser.add_argument("--price-receipts", default="", help="另存波3 价格明细 JSON")
    pool_argument(parser)
    args = parser.parse_args()

    pool = load_pool(args.pool)
    models = list(pool.models)
    payload = collect_price_wave3(pool, args.month)

    matrix = json.loads(Path(args.base).read_text(encoding="utf-8-sig"))
    existing_dims = {item["name"] for item in matrix.get("dimensions") or []}
    for name, _label in DIMENSIONS:
        if name not in existing_dims:
            matrix["dimensions"].append({"name": name, "category": "market", "anchor": "P1",
                                         "level": "model"})

    cells = matrix["cells"]
    index = {(cell.get("model"), cell.get("dimension")): pos for pos, cell in enumerate(cells)}
    evidence_ids = {item.get("id") for item in matrix.get("evidence") or []}
    for model, block in payload["models"].items():
        level = block["mapping"].get("vehicle_class") or ""
        new_cells = [_price_cell(model, column, block["columns"][column], level) for column in COLUMNS]
        new_cells.append(_landing_cell(model, block["landing"], level))
        for cell in new_cells:
            key = (model, cell["dimension"])
            if key in index:  # 波3 重复执行时原位替换，不新增重复维度
                cells[index[key]] = cell
            else:
                index[key] = len(cells)
                cells.append(cell)
            receipt = cell.get("receipt_id")
            if receipt and receipt not in evidence_ids:
                source = (block["landing"] if cell["dimension"] == "landing_price"
                          else block["columns"][cell["dimension"]])
                matrix["evidence"].append(_evidence(model, cell["dimension"], source, cell))
                evidence_ids.add(receipt)

    diff = build_diff(payload, json.loads(Path(args.baseline).read_text(encoding="utf-8-sig")), models)
    diff["quality_issues"] = _quality_issues(payload)
    payload["comparability"] = _comparability(payload, models)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(matrix, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    Path(args.diff).write_text(json.dumps(diff, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.price_receipts:
        Path(args.price_receipts).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(out_path), "diff": args.diff,
                      "coverage": diff["coverage"], "summary": diff["summary"]},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

