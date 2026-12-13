# -*- coding: utf-8 -*-
"""S4：领先矩阵补全 + 可比性判定 + 确定性归因 + 建议（不调模型、不联网）。

输入都是既有产物：benchmark-matrix.json / judgments.json / price-receipts-wave3.json。
输出写到同一个 run 目录：
- lead-matrix.json：车型 × 维度 × 判定，每条挂回执 id 与时点
- comparability.json：同月/同级别/同动力/样本量四项检查，不可比一律 pending_review
- attribution.json：每条领先/落后差距归因到矩阵字段（带数值差与回执）
- recommendations.json：结论 + 建议，标注证据强度与依赖回执

判定词白名单：领先 / 落后 / 持平 / 待核；出现其他词直接失败。
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

VERDICTS = {"领先", "落后", "持平", "待核"}
DIRECTION = {
    "指导价": "low", "百公里电耗": "low", "整备质量": "low",
    "CLTC纯电续航": "high", "电池能量": "high", "车长": "high", "车宽": "high",
    "车高": "high", "轴距": "high", "仪表屏": "high", "语音区域数": "high",
    "激光雷达": "high", "毫米波雷达": "high", "摄像头数量": "high",
    "月销量": "high", "电机功率": "high",
}
UNIT = {
    "指导价": "万元", "CLTC纯电续航": "km", "电池能量": "kWh", "百公里电耗": "kWh/100km",
    "整备质量": "kg", "车长": "mm", "车宽": "mm", "车高": "mm", "轴距": "mm",
    "仪表屏": "英寸", "语音区域数": "个区域", "激光雷达": "个", "毫米波雷达": "个",
    "摄像头数量": "个", "月销量": "辆", "电机功率": "kW",
}
# 判定表里的展示名 → 矩阵维度名
LABEL_TO_DIM = {
    "懂车帝自报": "dongchedi_owner_price",
    "汽车之家自报": "user_submitted_price",
    "编辑行情价": "editor_market_price",
}
PRICE_DIMS = {"dongchedi_owner_price", "user_submitted_price", "editor_market_price"}

# 归因可引用的相关字段：只列矩阵里真实存在、可数值比较的维度
RELATED = {
    "指导价": ["电池能量", "CLTC纯电续航", "整备质量", "车长", "轴距"],
    "CLTC纯电续航": ["电池能量", "百公里电耗", "整备质量"],
    "电池能量": ["CLTC纯电续航", "整备质量"],
    "百公里电耗": ["整备质量", "电池能量", "CLTC纯电续航"],
    "整备质量": ["车长", "车宽", "车高", "电池能量"],
    "车长": ["轴距"], "轴距": ["车长"], "车宽": ["车长"], "车高": ["轴距"],
    "仪表屏": [], "激光雷达": [], "毫米波雷达": [], "摄像头数量": [], "语音区域数": [],
    "月销量": ["指导价"], "电机功率": ["整备质量"],
}


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _num(value: Any) -> float | None:
    text = str(value or "").strip()
    if not text or text == "na":
        return None
    import re
    match = re.search(r"\d+(?:\.\d+)?", text)
    return float(match.group()) if match else None


def _cells(matrix: dict[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    from utils.benchmark_dimension_map import merge_cells

    merged, _ = merge_cells(matrix.get("cells") or [])
    table: dict[str, dict[str, dict[str, Any]]] = {}
    for (dimension, model), cell in merged.items():
        table.setdefault(dimension, {})[model] = cell
    return table


def _values(cells, dimension: str) -> dict[str, float]:
    source = "语音" if dimension == "语音区域数" else dimension
    values: dict[str, float] = {}
    for model, cell in (cells.get(source) or {}).items():
        if dimension == "语音区域数":
            text = str(cell.get("value") or "")
            if "四区域" in text:
                values[model] = 4.0
            elif "双区域" in text:
                values[model] = 2.0
            continue
        value = _num(cell.get("value"))
        if value is not None:
            values[model] = value
    return values


def _verdict(values: dict[str, float], model: str, dimension: str, tol: float) -> tuple[str, float, float]:
    mine = values[model]
    others = [value for key, value in values.items() if key != model]
    base = statistics.median(others)
    delta = mine - base
    pct = delta / base * 100 if base else 0.0
    if abs(pct) <= tol:
        return "持平", base, delta
    direction = DIRECTION.get(dimension, "high")
    better = delta < 0 if direction == "low" else delta > 0
    return ("领先" if better else "落后"), base, delta


def _resolvers(run: Path, matrix: dict[str, Any], price: dict[str, Any]) -> dict[str, str]:
    resolved: dict[str, str] = {}
    for item in matrix.get("evidence") or []:
        if item.get("id"):
            resolved[str(item["id"])] = "benchmark-matrix.json#evidence"
    index = run / "source-index.json"
    if index.is_file():
        for row in _load(index).get("rows") or []:
            key = str(row.get("receipt_or_url") or "")
            if key:
                resolved.setdefault(key, "source-index.json")
    for model, block in (price.get("models") or {}).items():
        for column, payload in (block.get("columns") or {}).items():
            receipt = str((payload or {}).get("receipt_id") or "")
            if receipt:
                resolved[receipt] = f"price-receipts-wave3.json#{model}/{column}"
    return resolved


def _comparability(model: str, dimension: str, row: dict[str, Any], price: dict[str, Any],
                   classes: dict[str, str], needs: dict[str, float],
                   month_ok: bool) -> dict[str, Any]:
    if dimension in PRICE_DIMS:
        payload = ((price.get("models", {}).get(model) or {}).get("columns", {})
                   .get(dimension) or {})
        comp = payload.get("comparability") or {}
        ok = bool(comp.get("comparable"))
        checks = {
            "same_month": len(comp.get("months") or []) <= 1,
            "same_class": len(set(classes.values())) == 1,
            "same_powertrain": needs["powertrain"],
            "sample_ok": int(comp.get("min_n") or 0) >= 10,
        }
        reason = "" if ok else (comp.get("reason") or "可比性元数据缺失")
        return {"comparable": ok, "checks": checks, "reason": reason,
                "status": "comparable" if ok else "pending_review"}
    checks = {
        "same_month": month_ok,
        "same_class": len(set(classes.values())) == 1,
        "same_powertrain": needs["powertrain"],
        "sample_ok": needs["spec_ok"],
    }
    ok = all(checks.values())
    reasons = []
    if not checks["same_month"]:
        reasons.append("跨月（as_of 不同月）")
    if not checks["same_class"]:
        reasons.append("级别不同")
    if not checks["same_powertrain"]:
        reasons.append("动力形式不同")
    if not checks["sample_ok"]:
        reasons.append("样本量不足")
    return {"comparable": ok, "checks": checks, "reason": "；".join(reasons) or "四项检查通过",
            "status": "comparable" if ok else "pending_review"}


def _attribution_row(model: str, dimension: str, verdict: str, cells, values: dict[str, float],
                     peer_base: float, delta: float, receipts: list[str]) -> dict[str, Any]:
    source = "语音" if dimension == "语音区域数" else dimension
    factors = [{
        "field": dimension, "role": "差距字段",
        "model_value": values[model], "peer_median": round(peer_base, 2),
        "delta": round(delta, 2), "unit": UNIT.get(dimension, ""),
        "receipt_ids": [str(cells[source][model].get("receipt_id") or "")],
    }]
    for field in RELATED.get(dimension, []):
        field_values = _values(cells, field)
        if model not in field_values:
            continue
        peers = [value for key, value in field_values.items() if key != model]
        if not peers:
            continue
        base = statistics.median(peers)
        factors.append({
            "field": field, "role": "关联字段",
            "model_value": field_values[model], "peer_median": round(base, 2),
            "delta": round(field_values[model] - base, 2), "unit": UNIT.get(field, ""),
            "receipt_ids": [str(cells[field][model].get("receipt_id") or "")],
        })
    factors[1:] = sorted(factors[1:], key=lambda item: abs(item["delta"]) / (item["peer_median"] or 1),
                         reverse=True)[:3]
    texts = [f"{item['field']} {item['model_value']}{item['unit']} vs 其余中位 "
             f"{item['peer_median']}{item['unit']}（差 {item['delta']:+g}{item['unit']}）"
             for item in factors]
    return {
        "model": model, "dimension": dimension, "verdict": verdict,
        "gap": {"model_value": values[model], "peer_median": round(peer_base, 2),
                "delta": round(delta, 2), "unit": UNIT.get(dimension, "")},
        "factors": factors,
        "explanation": "；".join(texts) + "。归因只引用矩阵字段，不做外部假设。",
        "receipt_ids": receipts,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", default=str(
        ROOT / "outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/run-20261213-wave3"))
    parser.add_argument("--matrix", default="")
    parser.add_argument("--judgments", default="")
    parser.add_argument("--price-receipts", default="")
    parser.add_argument("--thresholds", default="")
    args = parser.parse_args()

    run = Path(args.run)
    matrix = _load(Path(args.matrix) if args.matrix else run / "benchmark-matrix.json")
    judgments = _load(Path(args.judgments) if args.judgments else run / "judgments.json")
    price = _load(Path(args.price_receipts) if args.price_receipts else run / "price-receipts-wave3.json")
    thresholds = _load(Path(args.thresholds) if args.thresholds else run / "thresholds.json")
    tol = float(thresholds.get("diff_threshold_pct") or 5)

    models = [item["name"] for item in matrix.get("models") or []]
    cells = _cells(matrix)
    resolved = _resolvers(run, matrix, price)
    classes = {model: str(((price.get("models", {}).get(model) or {}).get("mapping") or {})
                          .get("vehicle_class") or "未知") for model in models}
    needs = {
        "spec_ok": all(_num((cells.get("CLTC纯电续航") or {}).get(model, {}).get("value")) is not None
                       for model in models),
        "powertrain": all(_num((cells.get("CLTC纯电续航") or {}).get(model, {}).get("value")) is not None
                          for model in models),
    }

    rows: list[dict[str, Any]] = []
    for row in judgments.get("rows") or []:
        dimension = LABEL_TO_DIM.get(str(row.get("维度")), str(row.get("维度")))
        verdict = str(row.get("判定词") or "")
        rows.append({
            "model": row.get("对象"), "dimension": dimension,
            "verdict": verdict, "baseline": row.get("基准"),
            "magnitude": row.get("幅度"), "receipt": row.get("回执") or "",
            "as_of": row.get("时点") or "", "source_tier": row.get("_source_tier") or "",
        })

    # 月销量：矩阵有数值、四车齐全，按同月口径补进领先矩阵
    sales_values = _values(cells, "月销量")
    for model in models:
        if model not in sales_values:
            continue
        verdict, base, delta = _verdict(sales_values, model, "月销量", tol)
        cell = cells["月销量"][model]
        rows.append({
            "model": model, "dimension": "月销量", "verdict": verdict,
            "baseline": f"其余在库车型中位 {base:g} 辆（同月口径）",
            "magnitude": f"{delta:+g} 辆（{delta / base * 100 if base else 0:+.1f}%）",
            "receipt": str(cell.get("receipt_id") or ""), "as_of": str(cell.get("as_of") or ""),
            "source_tier": str(cell.get("source_tier") or ""),
        })

    comparability_rows = []
    months_by_dim: dict[str, set[str]] = {}
    for row in rows:
        months_by_dim.setdefault(str(row["dimension"]), set()).add(str(row.get("as_of") or "")[:7])
    for row in rows:
        dim = str(row["dimension"])
        comp = _comparability(str(row["model"]), dim, row, price, classes, needs,
                              month_ok=len(months_by_dim.get(dim) or {""}) <= 1)
        if not str(row["receipt"]):
            comp = {"comparable": False, "checks": comp["checks"],
                    "reason": "缺回执", "status": "pending_review"}
        if comp["status"] != "comparable":
            row["verdict"] = "待核"
        row["comparability"] = comp["status"]
        row["receipt_resolved_to"] = resolved.get(str(row["receipt"]), "")
        comparability_rows.append({
            "model": row["model"], "dimension": row["dimension"], **comp,
            "receipt": row["receipt"],
        })

    bad = sorted({row["verdict"] for row in rows} - VERDICTS)
    if bad:
        raise SystemExit(f"判定词越界：{bad}")

    counts = {verdict: sum(1 for row in rows if row["verdict"] == verdict) for verdict in VERDICTS}
    comparability = {
        "rule": "同月 + 同级别 + 同动力形式 + 样本量达阈值（价格 n≥10）才可比；否则 pending_review，不给领先/落后",
        "checks": ["same_month", "same_class", "same_powertrain", "sample_ok"],
        "classes": classes,
        "summary": {
            "rows": len(rows),
            "comparable": sum(1 for row in comparability_rows if row["comparable"]),
            "pending_review": sum(1 for row in comparability_rows if not row["comparable"]),
            "reasons": {
                reason: sum(1 for row in comparability_rows
                            if not row["comparable"] and row["reason"] == reason)
                for reason in sorted({row["reason"] for row in comparability_rows if not row["comparable"]})
            },
        },
        "rows": comparability_rows,
    }

    lead = {
        "rule": "判定来自生产判定表 + 矩阵数值；不可比一律待核；回执可在矩阵证据/来源索引/价格回执定位",
        "verdict_vocabulary": sorted(VERDICTS),
        "count": len(rows),
        "judged": len(rows) - counts["待核"],
        "counts": counts,
        "traceable_lead_or_lag": sum(
            1 for row in rows if row["verdict"] in {"领先", "落后"} and row["receipt_resolved_to"]),
        "rows": rows,
    }

    attributions = []
    for row in rows:
        if row["verdict"] not in {"领先", "落后"}:
            continue
        dimension = row["dimension"]
        if dimension in PRICE_DIMS:
            continue
        values = _values(cells, dimension)
        if row["model"] not in values:
            continue
        verdict, base, delta = _verdict(values, row["model"], dimension, tol)
        receipt = [str(row["receipt"])] if row["receipt"] else []
        attributions.append(_attribution_row(row["model"], dimension, verdict, cells, values,
                                             base, delta, receipt))
    attribution = {
        "rule": "每条领先/落后差距至少归因到 1 个矩阵字段；关联字段按相对差排序取前 3；不写空泛描述",
        "covered": len(attributions),
        "gaps": sum(1 for row in rows if row["verdict"] in {"领先", "落后"}),
        "rows": attributions,
    }

    target = next((item["name"] for item in matrix.get("models") or [] if item.get("is_target")), models[0])
    items = []
    for entry in attributions:
        if entry["model"] != target:
            continue
        strongest = entry["factors"][1] if len(entry["factors"]) > 1 else entry["factors"][0]
        receipts = [rid for rid in entry["receipt_ids"] if rid]
        strength = ("有效证据" if receipts and all(rid in resolved for rid in receipts)
                    else "辅助证据" if receipts else "待验证线索")
        if entry["verdict"] == "落后":
            conclusion = f"{target} 在 {entry['dimension']} 落后 {abs(entry['gap']['delta']):g}{entry['gap']['unit']}"
            suggestion = (f"优先补 {entry['dimension']}：当前 {entry['gap']['model_value']:g}"
                          f"{entry['gap']['unit']}，其余中位 {entry['gap']['peer_median']:g}"
                          f"{entry['gap']['unit']}；最相关字段为 {strongest['field']}"
                          f"（差 {strongest['delta']:+g}{strongest['unit']}）。")
        else:
            conclusion = f"{target} 在 {entry['dimension']} 领先 {abs(entry['gap']['delta']):g}{entry['gap']['unit']}"
            suggestion = (f"保持 {entry['dimension']} 优势（{entry['gap']['model_value']:g}"
                          f"{entry['gap']['unit']} vs 中位 {entry['gap']['peer_median']:g}"
                          f"{entry['gap']['unit']}）；对外只引用可回溯字段：{strongest['field']} "
                          f"{strongest['model_value']:g}{strongest['unit']}（差 "
                          f"{strongest['delta']:+g}{strongest['unit']}）。")
        items.append({
            "dimension": entry["dimension"], "verdict": entry["verdict"],
            "conclusion": conclusion, "suggestion": suggestion,
            "evidence_strength": strength, "receipts": receipts,
            "factors": entry["factors"],
        })
    pending_items = [{
        "model": row["model"],
        "dimension": row["dimension"], "verdict": "待核",
        "conclusion": f"{row['model']} 的 {row['dimension']} 暂不可判定",
        "suggestion": f"先补可比性：{row.get('reason') or ''}",
        "evidence_strength": "待验证线索", "receipts": [row["receipt"]] if row["receipt"] else [],
    } for row in comparability_rows if not row["comparable"]]
    recommendations = {
        "rule": "结论/建议只基于可比行的矩阵数值；证据强度=有效证据|辅助证据|待验证线索，逐条挂回执",
        "target": target,
        "summary": {"judged": lead["judged"], "pending": counts["待核"],
                    "lead": sum(1 for row in rows if row["model"] == target and row["verdict"] == "领先"),
                    "lag": sum(1 for row in rows if row["model"] == target and row["verdict"] == "落后")},
        "items": items,
        "pending_review": pending_items,
    }

    for name, payload in (("comparability.json", comparability), ("lead-matrix.json", lead),
                          ("attribution.json", attribution), ("recommendations.json", recommendations)):
        (run / name).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"lead": {"count": lead["count"], "judged": lead["judged"],
                               "counts": counts},
                      "comparability": comparability["summary"],
                      "attribution": {"covered": attribution["covered"], "gaps": attribution["gaps"]},
                      "recommendations": len(items)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
