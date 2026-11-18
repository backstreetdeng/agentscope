# -*- coding: utf-8 -*-
"""CHRONOS-006 T008：年度区间 B 方案三层实验（只出数字，不动生产口径）。

第一层：点预测时变偏差项（近期残差加权 + 趋势外推），验收年度 WAPE 与 h=1/3/6/12 分段偏差。
第二层：conformal 校准改加权/分块，比较覆盖率与宽度。
第三层：阈值判定（覆盖率 70~90% 且宽度 <= P50 的 40%）。

口径：M2 全国零售 total，48 个连续滚动起点 x 12 个月，数据截止 2026-10。
所有校准只用“已完全观测”的历史：起点 j 的 h 月残差只有在 j+h <= i 时才对起点 i 可用。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

import numpy as np

TASK_DIR = Path(__file__).resolve().parents[1]
OUT_DIR = TASK_DIR / "outputs"
CACHE = Path(tempfile.gettempdir()) / "chronos006_annual_records_48x12.json"
HORIZON = 12
MIN_HIST = 6


def load_matrix():
    records = json.loads(CACHE.read_text(encoding="utf-8"))
    rows = [r for r in records if r["model"] == "m2" and r["powertrain"] == "total"]
    origins = sorted({r["origin"] for r in rows})
    position = {origin: index for index, origin in enumerate(origins)}
    matrix = [[None] * (HORIZON + 1) for _ in origins]
    for row in rows:
        matrix[position[row["origin"]]][row["horizon"]] = (
            row["actual"], row["p50"], row["p10"], row["p90"])
    return origins, matrix


def bias_estimate(matrix, origin_index, horizon, window, decay, damping):
    """只用 j + horizon <= origin_index 的残差；返回 (偏差估计, 可用样本数)。"""
    usable_end = origin_index - horizon
    if usable_end < 0:
        return 0.0, 0
    start = max(0, usable_end - window + 1)
    pairs = [(usable_end - j, matrix[j][horizon][0] - matrix[j][horizon][1])
             for j in range(start, usable_end + 1)]
    if len(pairs) < MIN_HIST:
        return 0.0, len(pairs)
    ages = np.array([age for age, _ in pairs], dtype=float)
    residuals = np.array([value for _, value in pairs], dtype=float)
    weights = np.power(decay, ages)
    level = float(np.sum(weights * residuals) / np.sum(weights))
    mean_age = ages.mean()
    denominator = float(np.sum((ages - mean_age) ** 2))
    slope = float(np.sum((ages - mean_age) * (residuals - residuals.mean())) / denominator) \
        if denominator else 0.0
    drift = -slope * horizon  # 可用数据比当前起点早 horizon 个月
    return level + damping * drift, len(pairs)


def corrected_forecast(matrix, config):
    """返回每个起点的年度实际、原始年度点预测、修正后年度点预测。"""
    rows = []
    for index in range(len(matrix)):
        actual = sum(matrix[index][h][0] for h in range(1, HORIZON + 1))
        raw = sum(matrix[index][h][1] for h in range(1, HORIZON + 1))
        corrected, usable = raw, 0
        for h in range(1, HORIZON + 1):
            estimate, count = bias_estimate(matrix, index, h, config["window"],
                                            config["decay"], config["damping"])
            corrected += estimate
            usable += count
        rows.append({"origin": index, "actual": actual, "raw": raw,
                     "corrected": corrected, "usable_points": usable})
    return rows


def wape(rows, key):
    error = sum(abs(row["actual"] - row[key]) for row in rows)
    actual = sum(row["actual"] for row in rows)
    return round(100.0 * error / actual, 2) if actual else None


def horizon_bias(matrix, config, horizons=(1, 3, 6, 12), min_origin=12):
    """同一批起点上比较原始/修正后的分段平均相对偏差（%）。"""
    out = {}
    for h in horizons:
        raw_values, corrected_values = [], []
        for index in range(min_origin, len(matrix)):
            actual, raw = matrix[index][h]
            estimate, count = bias_estimate(matrix, index, h, config["window"],
                                            config["decay"], config["damping"])
            raw_values.append((actual - raw) / actual * 100.0)
            corrected_values.append((actual - (raw + estimate)) / actual * 100.0)
        out["h%d" % h] = {
            "origins": len(raw_values),
            "raw_bias_pct": round(float(np.mean(raw_values)), 2),
            "corrected_bias_pct": round(float(np.mean(corrected_values)), 2),
            "raw_abs_bias_pct": round(float(np.mean(np.abs(raw_values))), 2),
            "corrected_abs_bias_pct": round(float(np.mean(np.abs(corrected_values))), 2),
        }
    return out


def annual_level_rows(matrix, window, decay):
    """年度层面直接修正：只用 j+12<=i 的完整年度残差。"""
    annual_actual = [sum(matrix[i][h][0] for h in range(1, HORIZON + 1))
                     for i in range(len(matrix))]
    annual_raw = [sum(matrix[i][h][1] for h in range(1, HORIZON + 1))
                  for i in range(len(matrix))]
    rows = []
    for index in range(len(matrix)):
        usable_end = index - HORIZON
        start = max(0, usable_end - window + 1)
        pairs = [(usable_end - j, annual_actual[j] - annual_raw[j])
                 for j in range(start, usable_end + 1)] if usable_end >= 0 else []
        estimate = 0.0
        if len(pairs) >= MIN_HIST:
            ages = np.array([age for age, _ in pairs], dtype=float)
            values = np.array([value for _, value in pairs], dtype=float)
            weights = np.power(decay, ages)
            estimate = float(np.sum(weights * values) / np.sum(weights))
        rows.append({"origin": index, "actual": annual_actual[index],
                     "raw": annual_raw[index], "corrected": annual_raw[index] + estimate,
                     "usable_points": len(pairs)})
    return rows


def run_layer1():
    origins, matrix = load_matrix()
    grid = []
    for window in (6, 12, 24):
        for decay in (0.7, 0.85, 1.0):
            for damping in (0.0, 0.5, 1.0):
                config = {"window": window, "decay": decay, "damping": damping}
                rows = corrected_forecast(matrix, config)
                covered = [row for row in rows if row["usable_points"] > 0]
                grid.append(dict(
                    config,
                    annual_wape_raw_pct=wape(rows, "raw"),
                    annual_wape_corrected_pct=wape(rows, "corrected"),
                    annual_wape_corrected_only_pct=wape(covered, "corrected"),
                    corrected_origins=len(covered),
                ))
    best = min(grid, key=lambda item: item["annual_wape_corrected_pct"])
    annual_grid = []
    for window in (6, 12, 24):
        for decay in (0.85, 1.0):
            rows_level = annual_level_rows(matrix, window, decay)
            covered = [row for row in rows_level if row["usable_points"] > 0]
            annual_grid.append({
                "window": window, "decay": decay,
                "annual_wape_raw_pct": wape(rows_level, "raw"),
                "annual_wape_corrected_pct": wape(rows_level, "corrected"),
                "annual_wape_corrected_only_pct": wape(covered, "corrected"),
                "corrected_origins": len(covered),
            })
    annual_best = min(annual_grid, key=lambda item: item["annual_wape_corrected_pct"])
    config = {key: best[key] for key in ("window", "decay", "damping")}
    rows = corrected_forecast(matrix, config)
    raw_bias = horizon_bias(matrix, {"window": 9999, "decay": 1.0, "damping": 0.0})
    corrected_bias = horizon_bias(matrix, config)
    raw_abs = [raw_bias[key]["raw_abs_bias_pct"] for key in ("h1", "h3", "h6", "h12")]
    corrected_abs = [corrected_bias[key]["corrected_abs_bias_pct"] for key in ("h1", "h3", "h6", "h12")]
    report = {
        "layer": 1,
        "protocol": {
            "origins": len(matrix), "first_origin": origins[0], "last_origin": origins[-1],
            "horizon_months": HORIZON,
            "bias_rule": "月度分位偏差项（近期残差加权 + 趋势外推）与年度层面残差修正分开评",
            "leakage_note": "上一轮 6.14% 用了尚未走完 12 个月的起点残差，含前视；本节为重算的干净口径",
        },
        "monthly_horizon_correction": {
            "grid": sorted(grid, key=lambda item: item["annual_wape_corrected_pct"]),
            "best": best,
            "horizon_bias_raw": raw_bias,
            "horizon_bias_corrected": corrected_bias,
            "abs_bias_raw": raw_abs,
            "abs_bias_corrected": corrected_abs,
            "bias_not_monotonic": not all(
                corrected_abs[i] < corrected_abs[i + 1] for i in range(len(corrected_abs) - 1)),
        },
        "annual_level_correction": {
            "grid": sorted(annual_grid, key=lambda item: item["annual_wape_corrected_pct"]),
            "best": annual_best,
        },
        "chosen": min(
            [dict(best, method="monthly_horizon"),
             dict(annual_best, method="annual_level")],
            key=lambda item: item["annual_wape_corrected_pct"]),
        "origins_detail": rows,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "annual_interval_b_layer1.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: report[key] for key in
                      ("protocol", "monthly_horizon_correction",
                       "annual_level_correction", "chosen")},
                     ensure_ascii=False, indent=2))
    print("输出：%s" % (OUT_DIR / "annual_interval_b_layer1.json"))
    return report


def annual_values(matrix):
    actual = [sum(matrix[i][h][0] for h in range(1, HORIZON + 1)) for i in range(len(matrix))]
    raw = [sum(matrix[i][h][1] for h in range(1, HORIZON + 1)) for i in range(len(matrix))]
    return actual, raw


def conformal_quantiles(values):
    """无权重时的有限样本顺序统计量（分裂 conformal，alpha=0.2）。"""
    ordered = np.sort(np.asarray(values, dtype=float))
    n = len(ordered)
    lower_k = min(max(int(np.floor((n + 1) * 0.1)), 1), n)
    upper_k = min(max(int(np.ceil((n + 1) * 0.9)), 1), n)
    return float(ordered[lower_k - 1]), float(ordered[upper_k - 1])


def weighted_quantiles(values, weights):
    """加权经验分位数；无有限样本修正，标注为近似。"""
    order = np.argsort(values)
    ordered = np.asarray(values, dtype=float)[order]
    ordered_weights = np.asarray(weights, dtype=float)[order]
    cumulative = np.cumsum(ordered_weights) / np.sum(ordered_weights)
    lower = float(ordered[np.searchsorted(cumulative, 0.1, side="left")])
    upper = float(ordered[min(np.searchsorted(cumulative, 0.9, side="left"),
                              len(ordered) - 1)])
    return lower, upper


def calibration_bounds(actual, raw, index, variant, min_calib=8):
    """只用 j+12<=index 的完整年度残差；返回 (下界, 上界, 是否已校准, 样本数)。"""
    usable_end = index - HORIZON
    if usable_end < 0:
        return None, None, False, 0
    candidates = list(range(usable_end + 1))
    residuals = [actual[j] - raw[j] for j in candidates]
    if len(residuals) < min_calib:
        return None, None, False, len(residuals)
    if variant == "expanding":
        lower, upper = conformal_quantiles(residuals)
    elif variant == "rolling12":
        lower, upper = conformal_quantiles(residuals[-12:])
    elif variant == "rolling24":
        lower, upper = conformal_quantiles(residuals[-24:])
    elif variant == "ewma":
        ages = np.array([usable_end - j for j in candidates], dtype=float)
        lower, upper = weighted_quantiles(residuals, np.power(0.85, ages))
    elif variant in ("block24", "block36"):
        span, parts = (24, 2) if variant == "block24" else (36, 3)
        blocks = [part for part in np.array_split(np.asarray(residuals[-span:]), parts)
                  if len(part)]
        values = np.concatenate(blocks)
        weights = np.concatenate([np.full(len(part), 1.0 / len(part)) for part in blocks])
        lower, upper = weighted_quantiles(values, weights)
    else:
        raise ValueError(variant)
    return lower, upper, True, len(residuals)


def interval_metrics(rows, width_limit=40.0):
    if not rows:
        return None
    hits = sum(bool(row["p10"] <= row["actual"] <= row["p90"]) for row in rows)
    relative = [(row["p90"] - row["p10"]) / row["p50"] * 100.0 for row in rows if row["p50"]]
    return {
        "origins": len(rows), "hits": int(hits),
        "coverage_pct": round(100.0 * hits / len(rows), 1),
        "mean_width_pct_of_p50": round(float(np.mean(relative)), 1),
        "width_over_limit_share": round(100.0 * sum(v > width_limit for v in relative)
                                        / len(relative), 1),
    }


def build_interval_rows(matrix, variant):
    actual, raw = annual_values(matrix)
    rows = []
    for index in range(len(matrix)):
        lower, upper, calibrated, count = calibration_bounds(actual, raw, index, variant)
        if calibrated:
            p10, p90 = raw[index] + lower, raw[index] + upper
        else:
            p10 = sum(matrix[index][h][2] for h in range(1, HORIZON + 1))
            p90 = sum(matrix[index][h][3] for h in range(1, HORIZON + 1))
        rows.append({"origin": index, "actual": actual[index], "p50": raw[index],
                     "p10": p10, "p90": p90, "calibrated": calibrated,
                     "calibration_points": count})
    return rows


def run_layer2():
    origins, matrix = load_matrix()
    variants = ("expanding", "rolling12", "rolling24", "ewma", "block24", "block36")
    results = {}
    for variant in variants:
        rows = build_interval_rows(matrix, variant)
        calibrated = [row for row in rows if row["calibrated"]]
        last12 = [row for row in rows if row["origin"] >= len(rows) - 12]
        results[variant] = {
            "all_origins": interval_metrics(rows),
            "calibrated_only": interval_metrics(calibrated),
            "last_12_calibrated": interval_metrics([row for row in last12 if row["calibrated"]]),
        }
    report = {
        "layer": 2,
        "protocol": {
            "origins": len(matrix), "first_origin": origins[0], "last_origin": origins[-1],
            "center": "M2 原始年度 P50（第一层偏差修正未通过，不采用）",
            "residual_availability": "起点 j 的年度残差在 j+12 后才能用于起点 i，校准信息至少滞后 12 个月",
            "min_calibration": 8, "nominal_coverage": 0.8, "width_limit_pct": 40.0,
        },
        "variants": results,
        "calibrated_origin_count": sum(1 for row in build_interval_rows(matrix, "expanding")
                                       if row["calibrated"]),
    }
    (OUT_DIR / "annual_interval_b_layer2.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print("输出：%s" % (OUT_DIR / "annual_interval_b_layer2.json"))
    return report


def gate(metrics, lower=70.0, upper=90.0, width_limit=40.0):
    return {
        "coverage_ok": bool(metrics and lower <= metrics["coverage_pct"] <= upper),
        "width_ok": bool(metrics and metrics["mean_width_pct_of_p50"] <= width_limit),
        "passed": bool(metrics and lower <= metrics["coverage_pct"] <= upper
                       and metrics["mean_width_pct_of_p50"] <= width_limit),
    }


def run_layer3():
    origins, matrix = load_matrix()
    actual, raw = annual_values(matrix)
    rows = build_interval_rows(matrix, "expanding")
    scopes = {
        "all_48": rows,
        "calibrated_only": [row for row in rows if row["calibrated"]],
        "last_12": [row for row in rows if row["origin"] >= len(rows) - 12],
        "last_origin": rows[-1:],
    }
    evaluation = {}
    for name, subset in scopes.items():
        metrics = interval_metrics(subset)
        evaluation[name] = {
            "metrics": metrics,
            "below_p10": sum(row["actual"] < row["p10"] for row in subset),
            "above_p90": sum(row["actual"] > row["p90"] for row in subset),
            "gate": gate(metrics),
        }
    # 参照：用同一批实际值算“事后最优”残差分位，判断 40% 宽度上限本身是否可行
    oracle = {}
    for name, indices in {"all_48": range(len(rows)),
                          "last_12": range(len(rows) - 12, len(rows))}.items():
        subset = [rows[i] for i in indices]
        residuals = [row["actual"] - row["p50"] for row in subset]
        lower, upper = conformal_quantiles(residuals)
        relative = [((row["p50"] + upper) - (row["p50"] + lower)) / row["p50"] * 100 for row in subset]
        oracle[name] = {"in_sample_width_pct_of_p50": round(float(np.mean(relative)), 1),
                        "sample": len(subset)}
    evaluation["all_48"]["fail_reason"] = _fail_reason(evaluation["all_48"])
    evaluation["calibrated_only"]["fail_reason"] = _fail_reason(evaluation["calibrated_only"])
    evaluation["last_12"]["fail_reason"] = _fail_reason(evaluation["last_12"])
    report = {
        "layer": 3,
        "protocol": {
            "origins": len(matrix), "first_origin": origins[0], "last_origin": origins[-1],
            "interval": "第二层 expanding conformal，中心为 M2 原始年度 P50",
            "gate": "覆盖率 70~90% 且 平均宽度 <= P50 的 40%",
        },
        "evaluation": evaluation,
        "oracle_reference": oracle,
        "conclusion": {
            "passed_any_scope": any(item["gate"]["passed"] for key, item in evaluation.items()
                                    if key != "last_origin"),
            "blocked_at": "第一层（偏差修正使 WAPE 6.88->7.07/7.52）与第二层（校准后覆盖 58.6~62.1%）",
            "binding_constraint": "年度残差至少滞后 12 个月，且 2024-10 后为单边偏差；宽度不是瓶颈",
        },
    }
    (OUT_DIR / "annual_interval_b_layer3.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print("输出：%s" % (OUT_DIR / "annual_interval_b_layer3.json"))
    return report


def _fail_reason(item):
    if item["gate"]["passed"]:
        return None
    reasons = []
    if not item["gate"]["coverage_ok"]:
        reasons.append("覆盖率 %s%% 不在 70~90%%" % item["metrics"]["coverage_pct"])
    if not item["gate"]["width_ok"]:
        reasons.append("宽度 %s%% 超过 P50 的 40%%" % item["metrics"]["mean_width_pct_of_p50"])
    return "；".join(reasons)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--layer", type=int, required=True, choices=(1, 2, 3))
    args = parser.parse_args()
    if args.layer == 1:
        run_layer1()
    elif args.layer == 2:
        run_layer2()
    else:
        run_layer3()


if __name__ == "__main__":
    main()
