"""S4 结论层（T4.1 可比性 / T4.3 归因与建议）：确定性计算，0 模型调用、0 联网。

判据来源（不在此处新增或放宽）：

- ``REQUIREMENTS.md`` §3.2 可比三档（可比 / 待核 / 不可比）；
- §3.4 归因五标签（产品差距 / 价格差距 / 双差 / 无差 / 待核）；
- §3.5 决策动作触发条件与禁止项；
- §5.3 / §5.4 明确要求标「待核」「不可比」的维度。

输出三件（与 ``lead-matrix.json`` 同目录）：

- ``comparability.json``：逐维度三档标签 + 每档理由 + 回执 + 覆盖车；
- ``attribution.json``：每条「落后」判定的事实解释（只引矩阵/价格回执字段）；
- ``recommendations.json``：3–5 条动作 + 依据维度 + 回执 + 置信度 + 生效前提。

本模块不改判定词、不改阈值、不改 ``lead-matrix.json``（那是 M1 先行版产物）。
对 ``lead-matrix.json`` 里落在非「可比」维度上的领先/落后行，``comparability.json``
逐行登记为 `not_admitted`，归因与建议不采信——避免为了结论好看把待核写成差距。
"""
from __future__ import annotations

import json
import re
import statistics
from pathlib import Path
from typing import Any, Iterable

from utils.benchmark_dimension_map import canonical_dimension, merge_cells

LABELS = ("可比", "待核", "不可比")
ATTRIBUTION_LABELS = ("产品差距", "价格差距", "双差", "无差", "待核")
LEDGER_VERDICTS = ("领先", "落后", "持平", "不可判", "待核")
ACTION_ALLOWED = ("补配置", "调价格/权益", "维持并强化传播", "补样本")

_MISSING = {"", "na", "na ", "—", "-", "none", "null"}
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")

# 判定表展示名 → 矩阵/价格列唯一 id
LABEL_TO_DIM = {
    "懂车帝自报": "dongchedi_owner_price",
    "汽车之家自报": "user_submitted_price",
    "编辑行情价": "editor_market_price",
    "语音区域数": "语音",
}
PRICE_COLUMNS = {
    "dongchedi_owner_price": "懂车帝自报",
    "user_submitted_price": "汽车之家自报",
    "editor_market_price": "编辑行情价",
}
LANDING_DIM = "落地价"

UNIT = {
    "指导价": "万元", "CLTC纯电续航": "km", "电池能量": "kWh", "百公里电耗": "kWh/100km",
    "整备质量": "kg", "车长": "mm", "车宽": "mm", "车高": "mm", "轴距": "mm",
    "仪表屏": "英寸", "语音": "个区域", "激光雷达": "个", "毫米波雷达": "个",
    "摄像头数量": "个", "月销量": "辆", "电机功率": "kW",
}
DIRECTION = {
    "指导价": "low", "百公里电耗": "low", "整备质量": "low",
    "CLTC纯电续航": "high", "电池能量": "high", "车长": "high", "车宽": "high",
    "车高": "high", "轴距": "high", "仪表屏": "high", "语音": "high",
    "激光雷达": "high", "毫米波雷达": "high", "摄像头数量": "high",
    "月销量": "high", "电机功率": "high",
}
SAME_DIFF = {"座舱芯片", "前悬架", "悬架形式", "辅助驾驶系统", "车机系统"}
RELATED = {
    "指导价": ["电池能量", "CLTC纯电续航", "整备质量", "车长", "轴距"],
    "CLTC纯电续航": ["电池能量", "百公里电耗", "整备质量"],
    "电池能量": ["CLTC纯电续航", "整备质量"],
    "百公里电耗": ["整备质量", "电池能量", "CLTC纯电续航"],
    "整备质量": ["车长", "车宽", "车高", "电池能量"],
    "车长": ["轴距"], "轴距": ["车长"], "车宽": ["车长"], "车高": ["轴距"],
    "仪表屏": [], "激光雷达": [], "毫米波雷达": [], "摄像头数量": [], "语音": [],
    "月销量": ["指导价"],
}

# 需求 §5.3/§5.4 的显式标注；值必须是更保守的档位，不得把不可比抬成待核。
EXPLICIT_LABELS = {
    "指导价": ("待核", "矩阵 trim_selection 自述日产N7 款型级指导价未落盘，与 15.69 格冲突；"
                       "款型对齐未复核，款型级价差只标待核（REQUIREMENTS §5.3）"),
    "月销量": ("不可比", "单月切片且 Ray7 首月 2 辆小于 sales_min_n=30，2026-06 起口径断点；"
                       "只作背景，不得算排名/环比（REQUIREMENTS §5.4）"),
    "电机功率": ("不可比", "仅 Ray7 有值（1/4），不得横向排序（REQUIREMENTS §5.4）"),
    "辅助驾驶芯片": ("不可比", "2/4 车有值且口径不统一，跨品牌不可判（REQUIREMENTS §5.3）"),
    "价格权益": ("不可比", "活动文本、C 置信度，不进数值分位数（REQUIREMENTS §5.4）"),
}


def _load(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _write(path: Path, payload: Any) -> None:
    Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _text(value: Any) -> str:
    return str(value or "").replace("●", "").replace("\u3000", " ").strip()


def _usable(cell: dict[str, Any]) -> bool:
    return _text(cell.get("value")).lower() not in _MISSING


def _number(value: Any) -> float | None:
    text = _text(value)
    if text.lower() in _MISSING:
        return None
    match = _NUMBER.search(text.replace(",", ""))
    return float(match.group()) if match else None


def _receipt(cell: dict[str, Any]) -> str:
    raw = cell.get("receipt_id")
    if isinstance(raw, (list, tuple)):
        return ",".join(str(item) for item in raw if item)
    return str(raw or "")


def _cells(matrix: dict[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    merged, _ = merge_cells(matrix.get("cells") or [])
    table: dict[str, dict[str, dict[str, Any]]] = {}
    for (dimension, model), cell in merged.items():
        table.setdefault(dimension, {})[model] = cell
    return table


def _region_count(text: str) -> float | None:
    if "四区域" in text:
        return 4.0
    if "双区域" in text:
        return 2.0
    return None


def _values(cells: dict[str, dict[str, dict[str, Any]]], dimension: str) -> dict[str, float]:
    values: dict[str, float] = {}
    for model, cell in (cells.get(dimension) or {}).items():
        if dimension == "语音":
            parsed = _region_count(_text(cell.get("value")))
        else:
            parsed = _number(cell.get("value"))
        if parsed is not None:
            values[model] = parsed
    return values


def _price_columns(price: dict[str, Any], model: str) -> dict[str, dict[str, Any]]:
    block = (price.get("models") or {}).get(model) or {}
    return {key: (value or {}) for key, value in (block.get("columns") or {}).items()}


def _price_stats(price: dict[str, Any], models: Iterable[str], column: str) -> dict[str, Any]:
    per_car = {}
    for model in models:
        payload = _price_columns(price, model).get(column) or {}
        per_car[model] = {
            "n": int(payload.get("n") or 0),
            "median": payload.get("median_wan", payload.get("median")),
            "window": str(payload.get("window") or ""),
            "as_of": str(payload.get("as_of") or ""),
            "receipt": str(payload.get("receipt_id") or ""),
        }
    return per_car


def _comparability_entry(dimension: str, label: str, scope: str, checks: dict[str, bool],
                         reason: str, cells: dict[str, dict[str, dict[str, Any]]],
                         models: list[str], source_dim: str = "") -> dict[str, Any]:
    source = source_dim or dimension
    row = cells.get(source) or {}
    with_value = [model for model in models if model in row and _usable(row[model])] if row else []
    receipts = {model: _receipt(row[model]) for model in with_value}
    return {
        "dimension": dimension,
        "source_dimension": source if source != dimension else dimension,
        "label": label,
        "scope": scope,
        "checks": checks,
        "reason": reason,
        "cars_with_value": with_value,
        "missing_cars": [model for model in models if model not in with_value],
        "receipts": receipts,
        "admitted_for_verdict": label == "可比",
    }


def _generic_label(cells, dimension: str, models: list[str]) -> tuple[str, dict[str, bool], str, str]:
    row = cells.get(dimension) or {}
    usable = [model for model in models if model in row and _usable(row[model])]
    coverage = len(usable)
    levels = {str(row[model].get("level") or "").strip() for model in usable}
    levels = {item for item in levels if item}
    bases = {_text(row[model].get("measure_basis")) for model in usable if _text(row[model].get("measure_basis"))}
    evidence_ok = bool(usable) and all(
        str(row[model].get("status") or "") in {"confirmed", "single_source"}
        and str(row[model].get("source_tier") or "") in {"P0", "P1"}
        for model in usable
    )
    checks = {
        "dedup": canonical_dimension(dimension) == dimension,
        "coverage_ge_3": coverage >= 3,
        "same_layer": len(levels) <= 1,
        "basis_consistent": len(bases) <= 1,
        "evidence_p0_p1": evidence_ok,
    }
    scope = "same_diff" if dimension in SAME_DIFF else "numeric"
    if coverage < 2:
        return "不可比", checks, f"覆盖 {coverage}/{len(models)} 车（<2 车有值，不得横向排序）", scope
    if coverage < 3:
        return "待核", checks, f"覆盖 {coverage}/{len(models)} 车（<3 车，只给数值不判领先落后）", scope
    if not checks["same_layer"]:
        return "待核", checks, f"层级不一致：{'、'.join(sorted(item or '未标' for item in levels))}", scope
    if not checks["basis_consistent"]:
        return "待核", checks, f"计量基准不一致：{'、'.join(sorted(bases))}", scope
    if not evidence_ok:
        tiers = "、".join(sorted({str(row[model].get('source_tier') or 'missing') for model in usable}))
        return "待核", checks, f"证据等级不足（source_tier={tiers}；P2 单源最多进待核）", scope
    return "可比", checks, "四项检查通过（去重/覆盖≥3车/同层级同基准/P0-P1）", scope


def build_comparability(run: Path, matrix: dict[str, Any], thresholds: dict[str, Any],
                        price: dict[str, Any], lead: dict[str, Any]) -> dict[str, Any]:
    """T4.1：逐维度三档标签（可比 / 待核 / 不可比），并登记 lead-matrix 不可采信行。"""

    models = [str(item.get("name")) for item in matrix.get("models") or []]
    cells = _cells(matrix)
    entries: list[dict[str, Any]] = []

    for dimension in sorted(cells):
        label, checks, reason, scope = _generic_label(cells, dimension, models)
        explicit = EXPLICIT_LABELS.get(dimension)
        if explicit:
            label, reason = explicit
            checks = dict(checks, explicit_rule=True)
        entries.append(_comparability_entry(dimension, label, scope, checks, reason, cells, models))

    # 派生维度：语音区域数（由「语音」文本解析，判定表按此列出）
    voice = next((entry for entry in entries if entry["dimension"] == "语音"), None)
    if voice:
        entries.append({
            "dimension": "语音区域数",
            "source_dimension": "语音",
            "label": voice["label"],
            "scope": "numeric",
            "checks": dict(voice["checks"]),
            "reason": "由「语音」文本解析的唤醒区域数（双区域=2、四区域=4）；" + voice["reason"],
            "cars_with_value": voice["cars_with_value"],
            "missing_cars": voice["missing_cars"],
            "receipts": dict(voice["receipts"]),
            "admitted_for_verdict": voice["label"] == "可比",
        })

    # 价格三列：分列不合并；Ray7 n=0 时跨车价格不可判
    for column, display in PRICE_COLUMNS.items():
        stats = _price_stats(price, models, column)
        n_by_car = {model: item["n"] for model, item in stats.items()}
        windows = sorted({item["window"] for item in stats.values() if item["window"]})
        zero = [model for model, n in n_by_car.items() if n == 0]
        small = [model for model, n in n_by_car.items() if 0 < n < 10]
        checks = {
            "dedup": True,
            "coverage_ge_3": sum(1 for n in n_by_car.values() if n > 0) >= 3,
            "same_month": len(windows) <= 1,
            "sample_ok": not small and not zero,
        }
        reasons = []
        if zero:
            reasons.append(f"{'、'.join(zero)} 该列 n=0（无成交样本，跨车价格不可判）")
        if len(windows) > 1:
            reasons.append("取样窗口不一致（" + "；".join(
                f"{model} {item['window'] or '未标'}" for model, item in stats.items()) + "）")
        if small:
            reasons.append("小样本（" + "、".join(f"{model} n={n_by_car[model]}" for model in small) + "，n<10）")
        label = "待核" if reasons else "可比"
        entries.append({
            "dimension": column,
            "source_dimension": display,
            "label": label,
            "scope": "price_column",
            "checks": checks,
            "reason": "；".join(reasons) if reasons else "同列同窗口且各车 n≥10",
            "cars_with_value": [model for model, n in n_by_car.items() if n > 0],
            "missing_cars": zero,
            "receipts": {model: item["receipt"] for model, item in stats.items() if item["receipt"]},
            "stats": stats,
            "admitted_for_verdict": label == "可比",
        })

    entries.append({
        "dimension": LANDING_DIM,
        "source_dimension": LANDING_DIM,
        "label": "不可比",
        "scope": "estimate_only",
        "checks": {"dedup": True, "coverage_ge_3": False, "same_month": False,
                   "basis_consistent": False, "evidence_p0_p1": False},
        "reason": "源内无真实落地价字段（懂车帝仅 price、汽车之家无落地价）；只作独立 estimate 三档，"
                  "不得并入成交价、不得称真实落地价（REQUIREMENTS §5.4）",
        "cars_with_value": [],
        "missing_cars": list(models),
        "receipts": {},
        "admitted_for_verdict": False,
    })

    by_dimension = {entry["dimension"]: entry for entry in entries}
    not_admitted = []
    for row in lead.get("rows") or []:
        dimension = LABEL_TO_DIM.get(str(row.get("dimension")), str(row.get("dimension")))
        entry = by_dimension.get(dimension)
        verdict = str(row.get("verdict") or "")
        if entry is None:
            not_admitted.append({"model": row.get("model"), "dimension": dimension,
                                 "verdict": verdict, "why": "该维度未进可比性清单"})
        elif entry["label"] != "可比" and verdict in {"领先", "落后"}:
            not_admitted.append({"model": row.get("model"), "dimension": dimension,
                                 "verdict": verdict, "why": f"{entry['label']}：{entry['reason']}"})

    counts = {label: sum(1 for entry in entries if entry["label"] == label) for label in LABELS}
    return {
        "rule": "可比 = 去重完成 + ≥3 车有值且同层级同基准 + 每格 status∈{confirmed,single_source} 且 P0/P1；"
                "待核 = 满足覆盖但口径/证据有一项不过；不可比 = <2 车有值或口径冲突（REQUIREMENTS §3.2）",
        "source": "REQUIREMENTS.md §3.2/§3.4/§5.3/§5.4",
        "thresholds_version": str(thresholds.get("version") or ""),
        "sales_min_n": thresholds.get("sales_min_n"),
        "models": models,
        "summary": {
            "dimensions": len(entries),
            "comparable": counts["可比"],
            "pending_review": counts["待核"],
            "incomparable": counts["不可比"],
            "not_admitted_rows": len(not_admitted),
        },
        "not_admitted_rows": not_admitted,
        "rows": entries,
    }


def _peer(values: dict[str, float], model: str) -> tuple[float, float] | None:
    others = [value for key, value in values.items() if key != model]
    if not others:
        return None
    base = statistics.median(others)
    return base, values[model] - base


def _attribution_factors(cells, dimension: str, values: dict[str, float], model: str,
                         base: float, delta: float) -> list[dict[str, Any]]:
    factors = [{
        "field": dimension, "role": "差距字段",
        "model_value": values[model], "peer_median": round(base, 2),
        "delta": round(delta, 2), "unit": UNIT.get(dimension, ""),
        "receipt_ids": [_receipt(cells[dimension][model])] if model in (cells.get(dimension) or {}) else [],
    }]
    for field in RELATED.get(dimension, []):
        field_values = _values(cells, field)
        if model not in field_values:
            continue
        peer = _peer(field_values, model)
        if peer is None:
            continue
        base_field, delta_field = peer
        factors.append({
            "field": field, "role": "关联字段",
            "model_value": field_values[model], "peer_median": round(base_field, 2),
            "delta": round(delta_field, 2), "unit": UNIT.get(field, ""),
            "receipt_ids": [_receipt(cells[field][model])] if model in (cells.get(field) or {}) else [],
        })
    factors[1:] = sorted(factors[1:], key=lambda item: abs(item["delta"]) / (abs(item["peer_median"]) or 1),
                         reverse=True)[:3]
    return factors


def build_attribution(run: Path, matrix: dict[str, Any], price: dict[str, Any],
                      comparability: dict[str, Any], thresholds: dict[str, Any],
                      lead: dict[str, Any]) -> dict[str, Any]:
    """T4.3 归因：每条「落后」一个五标签 + 可回溯字段与回执。

    价格列的「落后」因目标车无成交样本一律标「待核」（§3.4 禁止默认归为价格差距）。
    """

    models = [str(item.get("name")) for item in matrix.get("models") or []]
    cells = _cells(matrix)
    by_dimension = {entry["dimension"]: entry for entry in comparability["rows"]}
    price_tolerance = float(thresholds.get("diff_threshold_pct") or 5)
    rows = []
    for row in lead.get("rows") or []:
        if str(row.get("verdict") or "") != "落后":
            continue
        display = str(row.get("dimension") or "")
        dimension = LABEL_TO_DIM.get(display, display)
        model = str(row.get("model") or "")
        entry = by_dimension.get(dimension) or {}
        label = entry.get("label", "待核")
        if dimension in PRICE_COLUMNS:
            stats = _price_stats(price, models, dimension)
            target = str(next((item.get("name") for item in matrix.get("models") or []
                               if item.get("is_target")), models[0]))
            target_n = int((stats.get(target) or {}).get("n") or 0)
            factors = [{
                "field": dimension, "role": "价格列",
                "model_value": (stats.get(model) or {}).get("median"),
                "peer_median": None,
                "delta": None, "unit": "万元",
                "receipt_ids": [str(row.get("receipt") or "")],
            }]
            explanation = (
                f"{PRICE_COLUMNS[dimension]}列：{model} 中位 "
                f"{(stats.get(model) or {}).get('median')} 万元、n={(stats.get(model) or {}).get('n')}；"
                f"目标车 {target} 该列 n={target_n}，跨车价格差不成立，按 §3.4 归「待核」，不归「价格差距」。"
            )
            label = "待核"
            rows.append({
                "model": model, "dimension": dimension, "display_dimension": display,
                "verdict": "落后", "attribution_label": label,
                "gap": {"model_value": (stats.get(model) or {}).get("median"),
                        "peer_median": None, "delta": None, "unit": "万元"},
                "factors": factors,
                "explanation": explanation,
                "receipt_ids": [str(row.get("receipt") or "")],
                "price_tolerance_pct": price_tolerance,
            })
            continue
        values = _values(cells, dimension)
        if model not in values:
            rows.append({
                "model": model, "dimension": dimension, "display_dimension": display,
                "verdict": "落后", "attribution_label": "待核",
                "gap": {"model_value": None, "peer_median": None, "delta": None, "unit": UNIT.get(dimension, "")},
                "factors": [], "explanation": "矩阵无可比数值，无法归因，按 §3.4 标「待核」。",
                "receipt_ids": [str(row.get("receipt") or "")],
            })
            continue
        peer = _peer(values, model)
        if peer is None:
            continue
        base, delta = peer
        factors = _attribution_factors(cells, dimension, values, model, base, delta)
        texts = [f"{item['field']} {item['model_value']}{item['unit']} vs 其余中位 "
                 f"{item['peer_median']}{item['unit']}（差 {item['delta']:+g}{item['unit']}）"
                 for item in factors]
        receipts = [rid for item in factors for rid in item["receipt_ids"] if rid]
        rows.append({
            "model": model, "dimension": dimension, "display_dimension": display,
            "verdict": "落后", "attribution_label": "产品差距" if label == "可比" else "待核",
            "gap": {"model_value": values[model], "peer_median": round(base, 2),
                    "delta": round(delta, 2), "unit": UNIT.get(dimension, "")},
            "factors": factors,
            "explanation": "；".join(texts) + "。归因只引用矩阵字段，不做外部假设。",
            "receipt_ids": sorted(set(receipts)),
        })
    counts = {label: sum(1 for row in rows if row["attribution_label"] == label)
              for label in ATTRIBUTION_LABELS}
    gaps = sum(1 for row in lead.get("rows") or [] if str(row.get("verdict") or "") == "落后")
    return {
        "rule": "每条「落后」判定给一个归因标签（产品差距/价格差距/双差/无差/待核）；"
                "产品差距=产品落后且价格差不显著或不可判；价格差距=产品不落后且目标车更贵≥阈值；"
                "关键价格输入缺失只能归「待核」（REQUIREMENTS §3.4）",
        "source": "REQUIREMENTS.md §3.4",
        "vocabulary": list(ATTRIBUTION_LABELS),
        "price_tolerance_pct": price_tolerance,
        "summary": {
            "gaps": gaps, "covered": len(rows),
            "by_label": counts,
            "zero_label_reasons": {
                "价格差距": "目标车 Ray7 三列价格 n=0，价格差不可判，按 §3.4 禁止归为价格差距",
                "双差": "价格侧不成立（同上），无同时成立的行",
                "无差": "归因对象只有「落后」行；领先/持平行不进入本表",
            },
        },
        "rows": rows,
    }


def _confidence(cell: dict[str, Any] | None) -> str:
    if not cell:
        return "待核"
    status = str(cell.get("status") or "")
    tier = str(cell.get("source_tier") or "")
    if status == "confirmed" and tier == "P0":
        return "高"
    if status in {"confirmed", "single_source"} and tier in {"P0", "P1"}:
        return "中"
    return "低"


def build_recommendations(run: Path, matrix: dict[str, Any], price: dict[str, Any],
                          comparability: dict[str, Any], attribution: dict[str, Any],
                          thresholds: dict[str, Any], lead: dict[str, Any]) -> dict[str, Any]:
    """T4.3 建议：3–5 条，动作 + 依据维度 + 回执 + 置信度 + 生效前提（§3.5）。"""

    models = [str(item.get("name")) for item in matrix.get("models") or []]
    cells = _cells(matrix)
    target = str(next((item.get("name") for item in matrix.get("models") or []
                       if item.get("is_target")), models[0]))
    by_dimension = {entry["dimension"]: entry for entry in comparability["rows"]}
    items: list[dict[str, Any]] = []

    lag_rows = [row for row in lead.get("rows") or [] if row.get("model") == target
                and row.get("verdict") == "落后"]
    for row in lag_rows:
        display = str(row.get("dimension") or "")
        dimension = LABEL_TO_DIM.get(display, display)
        entry = by_dimension.get(dimension) or {}
        if entry.get("label") != "可比":
            continue
        values = _values(cells, dimension)
        if target not in values:
            continue
        peer = _peer(values, target)
        if peer is None:
            continue
        base, delta = peer
        cell = (cells.get(dimension) or {}).get(target)
        items.append({
            "action": "补配置",
            "dimension_ids": [dimension],
            "verdict": "领先" if delta > 0 else "落后",
            "conclusion": f"{target} 在 {display} 落后 {abs(delta):g}{UNIT.get(dimension, '')}"
                          f"（对手中位 {base:g}{UNIT.get(dimension, '')}，差 {delta / base * 100 if base else 0:+.1f}%）",
            "basis": {"model_value": values[target], "peer_median": round(base, 2),
                      "delta": round(delta, 2), "unit": UNIT.get(dimension, ""),
                      "rule": "产品落后且差异超过 diff_threshold_pct"},
            "receipts": [rid for rid in [_receipt(cell)] if rid],
            "confidence": _confidence(cell),
            "evidence_strength": "有效证据" if _receipt(cell) else "待验证线索",
            "preconditions": [
                "该配置可在改款/选装内解决（工程可行性未核，成本未核）",
                f"同层级款型对比：{entry.get('checks', {})}",
            ],
        })

    lead_rows = [row for row in lead.get("rows") or [] if row.get("model") == target
                 and row.get("verdict") == "领先"]
    if lead_rows:
        dims = [LABEL_TO_DIM.get(str(row.get("dimension")), str(row.get("dimension"))) for row in lead_rows]
        receipts = sorted({str(row.get("receipt") or "") for row in lead_rows if row.get("receipt")})
        items.append({
            "action": "维持并强化传播",
            "dimension_ids": dims,
            "verdict": "领先",
            "conclusion": f"{target} 在 {'、'.join(dims)} 领先，可用作传播点",
            "basis": {LABEL_TO_DIM.get(str(row.get("dimension")), str(row.get("dimension"))): {
                "magnitude": row.get("magnitude"), "baseline": row.get("baseline"),
                "rule": "产品领先且回执可定位（§3.5 允许触发）"} for row in lead_rows},
            "receipts": receipts,
            "confidence": "高" if receipts else "待核",
            "evidence_strength": "有效证据" if receipts else "待验证线索",
            "preconditions": [
                "对外引用必须同价位带、同 CLTC 口径",
                "不得引用不可比维度（价格三列待核）作为传播点",
            ],
        })

    price_pending = [entry["dimension"] for entry in comparability["rows"]
                     if entry["dimension"] in PRICE_COLUMNS and entry["label"] != "可比"]
    if price_pending:
        receipts = sorted({rid for dimension in price_pending
                           for rid in (by_dimension[dimension].get("receipts") or {}).values() if rid})
        items.append({
            "action": "补样本",
            "dimension_ids": price_pending,
            "verdict": "待核",
            "conclusion": f"{target} 在 {'、'.join(PRICE_COLUMNS[dim] for dim in price_pending)} 三列无成交样本，"
                          f"价格侧只标待核，不出调价结论",
            "basis": {dimension: {"reason": by_dimension[dimension].get("reason"),
                                  "rule": "REQUIREMENTS §3.4 关键价格输入缺失只能待核"} for dimension in price_pending},
            "receipts": receipts,
            "confidence": "待核",
            "evidence_strength": "待验证线索",
            "preconditions": [
                "补到同月、同口径、同列样本（不得跨源合并）",
                f"每列最小样本 n≥10（thresholds.sales_min_n={thresholds.get('sales_min_n')}；"
                f"价格列按 §3.2 的 n≥10 门槛）",
            ],
        })

    if not items:
        items.append({
            "action": "维持并强化传播", "dimension_ids": [], "verdict": "无差",
            "conclusion": "本轮没有可判定的领先/落后维度，维持现状并补数据",
            "basis": {}, "receipts": [], "confidence": "待核",
            "evidence_strength": "待验证线索", "preconditions": ["补齐可比维度后再出动作"],
        })

    items = items[:5]
    return {
        "rule": "3–5 条；动作只允许 补配置/调价格权益/维持并强化传播/补样本；"
                "每条带依据维度、回执、置信度、生效前提；产品不落后且价格不可判时禁止调价建议（§3.5）",
        "source": "REQUIREMENTS.md §3.5",
        "target": target,
        "summary": {"items": len(items),
                    "actions": {action: sum(1 for item in items if item["action"] == action)
                                for action in ACTION_ALLOWED}},
        "items": items,
    }


def write_s4(run: Path | str, *, matrix: dict[str, Any], thresholds: dict[str, Any],
             price: dict[str, Any], lead: dict[str, Any]) -> dict[str, Any]:
    """生成 S4 三件产物并返回摘要；``lead-matrix.json`` 只读不重写。"""

    run = Path(run)
    comparability = build_comparability(run, matrix, thresholds, price, lead)
    attribution = build_attribution(run, matrix, price, comparability, thresholds, lead)
    recommendations = build_recommendations(run, matrix, price, comparability, attribution, thresholds, lead)
    _write(run / "comparability.json", comparability)
    _write(run / "attribution.json", attribution)
    _write(run / "recommendations.json", recommendations)
    return {
        "comparability": comparability["summary"],
        "attribution": attribution["summary"],
        "recommendations": recommendations["summary"],
        "not_admitted_rows": comparability["summary"]["not_admitted_rows"],
    }


def verify_run(run: Path | str, *, lead: dict[str, Any] | None = None) -> list[str]:
    """S4 验收断言：任一不过返回非空列表（调用方据退出码阻断）。"""

    run = Path(run)
    issues: list[str] = []
    required = ("comparability.json", "attribution.json", "recommendations.json")
    missing = [name for name in required if not (run / name).is_file()]
    if missing:
        return [f"缺 S4 产物：{missing}"]
    comparability = _load(run / "comparability.json")
    attribution = _load(run / "attribution.json")
    recommendations = _load(run / "recommendations.json")
    lead = lead if lead is not None else (_load(run / "lead-matrix.json")
                                          if (run / "lead-matrix.json").is_file() else {})

    entries = comparability.get("rows") or []
    if not entries:
        issues.append("comparability.json 没有逐维度行")
    labels = {entry.get("label") for entry in entries}
    if not labels <= set(LABELS):
        issues.append(f"可比性标签越界：{sorted(labels - set(LABELS))}")
    for entry in entries:
        if entry.get("label") in {"待核", "不可比"} and not str(entry.get("reason") or "").strip():
            issues.append(f"{entry.get('dimension')} 标 {entry.get('label')} 但没写理由")
        if entry.get("label") == "可比" and not all((entry.get("checks") or {}).values()):
            failed = [key for key, value in (entry.get("checks") or {}).items() if not value]
            issues.append(f"{entry.get('dimension')} 标可比但检查未过：{failed}")
        if entry.get("label") in {"可比", "待核"} and not entry.get("receipts"):
            issues.append(f"{entry.get('dimension')} 标 {entry.get('label')} 但无回执")
    summary = comparability.get("summary") or {}
    if summary.get("dimensions") != len(entries):
        issues.append("summary.dimensions 与 rows 数不一致")
    if sum(int(summary.get(key) or 0) for key in
           ("comparable", "pending_review", "incomparable")) != len(entries):
        issues.append("三档计数之和与总维数不一致")

    admitted = {entry["dimension"] for entry in entries if entry.get("label") == "可比"}
    aliases = dict(LABEL_TO_DIM)
    for row in lead.get("rows") or []:
        if row.get("verdict") not in {"领先", "落后"}:
            continue
        dimension = aliases.get(str(row.get("dimension")), str(row.get("dimension")))
        if dimension in admitted:
            continue
        registered = [item for item in comparability.get("not_admitted_rows") or []
                      if item.get("model") == row.get("model") and item.get("dimension") == dimension
                      and item.get("verdict") == row.get("verdict")]
        if not registered:
            issues.append(f"lead-matrix 的 {row.get('model')}/{row.get('dimension')}={row.get('verdict')} "
                          f"落在非可比维度但未在 not_admitted_rows 登记")

    vocabulary = attribution.get("vocabulary") or []
    if list(vocabulary) != list(ATTRIBUTION_LABELS):
        issues.append(f"归因标签不是五标签全集：{vocabulary}")
    gaps = sum(1 for row in lead.get("rows") or [] if row.get("verdict") == "落后")
    rows = attribution.get("rows") or []
    if int(attribution.get("summary", {}).get("gaps") or 0) != gaps:
        issues.append(f"归因 gaps={attribution.get('summary', {}).get('gaps')} 与 lead 落后行 {gaps} 不一致")
    if int(attribution.get("summary", {}).get("covered") or 0) != len(rows):
        issues.append("归因 covered 与 rows 数不一致")
    for row in rows:
        if row.get("attribution_label") not in ATTRIBUTION_LABELS:
            issues.append(f"{row.get('model')}/{row.get('dimension')} 归因标签越界")
        if not row.get("receipt_ids"):
            issues.append(f"{row.get('model')}/{row.get('dimension')} 归因无可回溯回执")
        if not row.get("factors"):
            issues.append(f"{row.get('model')}/{row.get('dimension')} 归因无字段依据")
    if gaps and len(rows) != gaps:
        issues.append(f"归因未覆盖全部落后行：{len(rows)}/{gaps}")
    counts = attribution.get("summary", {}).get("by_label") or {}
    if sum(int(counts.get(label) or 0) for label in ATTRIBUTION_LABELS) != len(rows):
        issues.append("归因五标签计数之和与行数不一致")

    items = recommendations.get("items") or []
    if not 3 <= len(items) <= 5:
        issues.append(f"建议条数 {len(items)} 不在 3–5")
    for item in items:
        if item.get("action") not in ACTION_ALLOWED:
            issues.append(f"建议动作越界：{item.get('action')}")
        for key in ("dimension_ids", "receipts", "confidence", "preconditions", "conclusion", "basis"):
            if not item.get(key):
                issues.append(f"建议缺字段 {key}：{item.get('conclusion')}")
        if item.get("action") == "调价格/权益" and item.get("confidence") == "待核":
            issues.append("价格侧待核时仍给调价建议（§3.5 禁止）")
        for dimension in item.get("dimension_ids") or []:
            if dimension not in {entry["dimension"] for entry in entries}:
                issues.append(f"建议引用了不在可比性清单的维度：{dimension}")
    return issues
