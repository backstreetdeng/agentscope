# -*- coding: utf-8 -*-
"""CHRONOS-006 T007：年度区间可行化实验（只出数字，不拍口径、不接生产）。

统一协议：M2 全国零售总量，最近 N 个滚动起点（12/36/48），每起点未来 12 个月；
年度值 = 12 个月 total 序列的 P10/P50/P90 分别加总。

A 基线：月度分位直接加总（只扩大起点数）。
B 时间序列分裂 conformal：点预测同 A，年度残差经验分位（含有限样本修正）构造区间，
  只用前序起点残差，前 MIN_CALIB 个起点不足时回退 A 的原始区间。
C 年度累计总量直接建模：以“未来 12 个月合计”为标签、LightGBM 分位数直接训练，
  再用与 B 相同的 conformal 口径校准；另报未校准的原始模型分位。

失败案例：未覆盖，或区间宽度超过 P50 的 100%（宽度失控）。
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parents[4]
PROJECT = BASE.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(PROJECT))

from eval import backtest  # noqa: E402
from ingest.ingest import data_version, load_wide  # noqa: E402

ORIGIN_COUNTS = (12, 36, 48)
MAX_ORIGINS = 48
HORIZON = 12
MIN_CALIB = 8
WIDTH_FAIL_PCT = 100.0
TASK_DIR = Path(__file__).resolve().parents[1]
OUT = TASK_DIR / "outputs" / "annual_interval_feasibility.json"
CACHE = Path(tempfile.gettempdir()) / ("chronos006_annual_records_%dx%d.json" % (MAX_ORIGINS, HORIZON))


def load_records():
    """48 起点一次回测；12/36 起点直接取尾部子集，保证三档协议完全一致。"""
    if CACHE.exists():
        return json.loads(CACHE.read_text(encoding="utf-8"))
    records = []
    backtest.evaluate(verbose=False, include_m3=False, horizon=HORIZON,
                      origins=MAX_ORIGINS, records=records)
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
    return records


def annual_rows(records):
    rows = {}
    for row in records:
        if row["model"] != "m2" or row["powertrain"] != "total":
            continue
        item = rows.setdefault(row["origin"], {"origin": row["origin"], "actual": 0.0,
                                               "p10": 0.0, "p50": 0.0, "p90": 0.0, "points": 0})
        item["actual"] += row["actual"]
        item["p10"] += row["p10"]
        item["p50"] += row["p50"]
        item["p90"] += row["p90"]
        item["points"] += 1
    return [rows[key] for key in sorted(rows)]


def conformal_bounds(residuals, alpha=0.2):
    """分裂 conformal 的有限样本顺序统计量：下限 floor((n+1)a/2)，上限 ceil((n+1)(1-a/2))。"""
    ordered = np.sort(np.asarray(residuals, dtype=float))
    n = len(ordered)
    lower_k = min(max(int(np.floor((n + 1) * alpha / 2.0)), 1), n)
    upper_k = min(max(int(np.ceil((n + 1) * (1 - alpha / 2.0))), 1), n)
    return float(ordered[lower_k - 1]), float(ordered[upper_k - 1])


def calibrate_conformal(rows, min_history=MIN_CALIB):
    out = []
    for index, row in enumerate(rows):
        history = rows[:index]
        if len(history) >= min_history:
            lower, upper = conformal_bounds([item["actual"] - item["p50"] for item in history])
            out.append(dict(row, p10=row["p50"] + lower, p90=row["p50"] + upper,
                            calibrated=True))
        else:
            out.append(dict(row, calibrated=False))
    return out


def calibrate_conformal_window(rows, window=12):
    """滚动残差窗口的 conformal：诊断残差漂移对覆盖的影响，不作为正式方案。"""
    out = []
    for index, row in enumerate(rows):
        history = rows[max(0, index - window):index]
        if len(history) >= min(MIN_CALIB, window):
            lower, upper = conformal_bounds([item["actual"] - item["p50"] for item in history])
            out.append(dict(row, p10=row["p50"] + lower, p90=row["p50"] + upper,
                            calibrated=True))
        else:
            out.append(dict(row, calibrated=False))
    return out


def calibrate_conformal_level(rows, window=12):
    """先按滚动窗口残差中位数做水平修正，再 conformal；用于定位“偏差为主”还是“离散度为主”。"""
    out = []
    for index, row in enumerate(rows):
        history = rows[max(0, index - window):index]
        if len(history) >= min(MIN_CALIB, window):
            residuals = [item["actual"] - item["p50"] for item in history]
            shift = float(np.median(residuals))
            lower, upper = conformal_bounds([value - shift for value in residuals])
            out.append(dict(row, p50=row["p50"] + shift, p10=row["p50"] + shift + lower,
                            p90=row["p50"] + shift + upper, calibrated=True))
        else:
            out.append(dict(row, calibrated=False))
    return out


def annual_feature(series, end):
    """end 为已观测到的最后一个月下标（含）；特征只用该月及以前。"""
    hist = series[:end + 1]
    s12, s12_prev = float(hist[-12:].sum()), float(hist[-24:-12].sum())
    return {
        "s12": s12,
        "s12_prev": s12_prev,
        "yoy": (s12 / s12_prev - 1.0) if s12_prev else 0.0,
        "last": float(hist.iloc[-1]),
        "roll3": float(hist[-3:].mean()),
        "month": int(str(hist.index[-1])[5:7]),
        "t": int(end),
    }


def annual_training(series):
    """每个 t 用 t+1..t+12 的合计作标签，特征只用 t 及以前。"""
    rows = []
    for t in range(23, len(series) - HORIZON):
        feature = annual_feature(series, t)
        feature["y"] = float(series.iloc[t + 1:t + 1 + HORIZON].sum())
        rows.append(feature)
    return pd.DataFrame(rows)


def direct_annual_forecast(train):
    """在 train 上直接训练年度累计总量的 P10/P50/P90。"""
    import lightgbm as lgb

    frame = annual_training(train["total"])
    columns = [c for c in frame.columns if c != "y"]
    x = pd.DataFrame([annual_feature(train["total"], len(train) - 1)])[columns]
    values = {}
    for q in (0.1, 0.5, 0.9):
        model = lgb.LGBMRegressor(
            objective="quantile", alpha=q, n_estimators=150, learning_rate=0.05,
            num_leaves=4, min_child_samples=6, subsample=0.9, colsample_bytree=0.9,
            random_state=42, verbose=-1)
        model.fit(frame[columns], frame["y"])
        values[q] = max(float(model.predict(x)[0]), 1.0)
    return {"p10": values[0.1], "p50": values[0.5], "p90": values[0.9],
            "training_years": int(len(frame))}


def metrics(rows, width_fail_pct=WIDTH_FAIL_PCT):
    if not rows:
        return None
    hits = sum(bool(row["p10"] <= row["actual"] <= row["p90"]) for row in rows)
    rel = [(row["p90"] - row["p10"]) / row["p50"] * 100.0 for row in rows if row["p50"]]
    uncovered = 100.0 * (len(rows) - hits) / len(rows)
    wide = 100.0 * sum(value > width_fail_pct for value in rel) / len(rel)
    failed = 100.0 * sum(
        (not (row["p10"] <= row["actual"] <= row["p90"]))
        or ((row["p90"] - row["p10"]) / row["p50"] * 100.0 > width_fail_pct)
        for row in rows) / len(rows)
    error_sum = sum(abs(row["actual"] - row["p50"]) for row in rows)
    actual_sum = sum(row["actual"] for row in rows)
    return {
        "origins": len(rows),
        "hits": int(hits),
        "coverage_pct": round(100.0 * hits / len(rows), 1),
        "uncovered_pct": round(uncovered, 1),
        "mean_width": round(float(np.mean([row["p90"] - row["p10"] for row in rows])), 0),
        "mean_width_pct_of_p50": round(float(np.mean(rel)), 1),
        "width_over_100pct_share": round(wide, 1),
        "failure_share_pct": round(failed, 1),
        "annual_wape_pct": round(100.0 * error_sum / actual_sum, 2) if actual_sum else None,
    }


def subset(rows, count):
    return rows[-count:] if count and len(rows) >= count else list(rows)


def main():
    records = load_records()
    rows = annual_rows(records)
    if any(row["points"] != HORIZON for row in rows):
        raise ValueError("存在不足 %d 个月的起点" % HORIZON)
    df = load_wide()

    # A：不同起点数
    scheme_a = {("origins_%d" % count): metrics(subset(rows, count)) for count in ORIGIN_COUNTS}

    # B：conformal，点预测同 A
    b_rows = calibrate_conformal(rows)
    b_calibrated = [row for row in b_rows if row["calibrated"]]
    b_rolling = calibrate_conformal_window(rows, 12)
    b_level = [row for row in calibrate_conformal_level(rows, 12) if row["calibrated"]]
    scheme_b = {
        "origins_48": metrics(b_rows),
        "calibrated_only": metrics(b_calibrated),
        "last_12": metrics(subset(b_rows, 12)),
        "diagnostic_rolling12_conformal": metrics([row for row in b_rolling if row["calibrated"]]),
        "diagnostic_rolling12_last_12": metrics([row for row in subset(b_rolling, 12)
                                                  if row["calibrated"]]),
        "diagnostic_rolling12_level_conformal": metrics(b_level),
        "diagnostic_rolling12_level_last_12": metrics(subset(b_level, 12)),
    }

    # C：年度累计直接建模（逐起点只用该起点之前的数据重训）
    c_rows = []
    for row in rows:
        train = df.iloc[:df.index.get_loc(row["origin"]) + 1]
        forecast = direct_annual_forecast(train)
        c_rows.append(dict(row, p10=forecast["p10"], p50=forecast["p50"],
                           p90=forecast["p90"], training_years=forecast["training_years"]))
    c_calibrated = calibrate_conformal(c_rows)
    c_calibrated_only = [row for row in c_calibrated if row["calibrated"]]
    c_rolling = calibrate_conformal_window(c_rows, 12)
    c_level = [row for row in calibrate_conformal_level(c_rows, 12) if row["calibrated"]]
    scheme_c = {
        "raw_model": metrics(c_rows),
        "conformal_48": metrics(c_calibrated),
        "conformal_calibrated_only": metrics(c_calibrated_only),
        "conformal_last_12": metrics(subset(c_calibrated, 12)),
        "diagnostic_rolling12_conformal": metrics([row for row in c_rolling if row["calibrated"]]),
        "diagnostic_rolling12_level_conformal": metrics(c_level),
        "training_years_median": int(np.median([row["training_years"] for row in c_rows])),
    }

    version = data_version()
    report = {
        "protocol": {
            "model": "M2 LightGBM 分位数（全国零售总量）",
            "data_months": len(df), "data_start": df.index[0], "data_cutoff": version["data_cutoff"],
            "origins_requested": list(ORIGIN_COUNTS), "origins_used_max": len(rows),
            "horizon_months": HORIZON,
            "annual_definition": "每个起点未来 12 个月 total P10/P50/P90 分别加总",
            "conformal": "时间序列分裂 conformal，alpha=0.2，仅用前序起点残差，MIN_CALIB=%d" % MIN_CALIB,
            "direct_model": "LightGBM quantile，标签=未来 12 个月合计，特征=s12/s12_prev/yoy/last/roll3/month/t",
            "failure_definition": "未覆盖，或 (P90-P10)/P50 > %d%%" % int(WIDTH_FAIL_PCT),
            "nominal_coverage": 0.8,
            "source": version["source"], "source_sha256": version["source_sha256"],
        },
        "A_sum_monthly_quantiles": scheme_a,
        "B_conformal_residual": scheme_b,
        "C_direct_annual_model": scheme_c,
        "A_origins_detail": rows,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2,
                              default=lambda value: value.item() if hasattr(value, "item") else str(value)),
                   encoding="utf-8")
    summary = {key: report[key] for key in
               ("protocol", "A_sum_monthly_quantiles", "B_conformal_residual", "C_direct_annual_model")}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("输出：%s" % OUT)
    return report


if __name__ == "__main__":
    main()
