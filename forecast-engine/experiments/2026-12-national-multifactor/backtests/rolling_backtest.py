# -*- coding: utf-8 -*-
"""CHRONOS-016/017 第二阶段：N0/B0（全国）与 P0/P1（省级）统一滚动回测。

协议（两个任务共用同一套）：
- 时间滚动起点，禁止随机切分；所有模型共用同一批起点、同一批目标月。
- 主指标 WAPE；同时记录 MAE、RMSE、Bias（均值）与 Bias%（Σ误差/Σ真实值）。
- N0/P0 = 去年同月季节朴素 y[t-12]；B0/P1 = 单序列 LightGBM
  （滞后 1/2/3/6/12/13、滚动 3/12、同比、月份、正弦余弦、春节、趋势）。
- 特征只取目标月之前的值；多步预测递归进行，步内只用已预测值，无未来信息。
- 产出 run_id、Git Commit、数据 sha256、配置、训练区间、回测窗口、
  逐起点预测值与真实值、指标与日志，写入 CHRONOS-016/017 各自 outputs。

运行（项目根目录）：
  ../Scripts/python.exe -B forecast-engine/experiments/2026-12-national-multifactor/backtests/rolling_backtest.py --task all
"""
import argparse
import hashlib
import json
import math
import subprocess
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

import lightgbm as lgb

SCRIPT = Path(__file__).resolve()
EXPERIMENT_DIR = SCRIPT.parents[1]      # experiments/2026-12-national-multifactor
FORECAST_ROOT = SCRIPT.parents[3]       # forecast-engine
PROJECT_ROOT = SCRIPT.parents[4]        # myproject
TASK_ROOT = FORECAST_ROOT / "share-files" / "tasks"
LOG_DIR = EXPERIMENT_DIR / "logs"

HORIZONS = (1, 3, 6, 12)
N_ORIGINS = 12
MIN_TRAIN_MONTHS = 24          # 起点至少已有 24 个月历史才进入回测
FEATURE_MIN_HIST = 13          # 需要 13 个月滞后，第一条训练样本从第 13 个位置开始
MIN_TRAIN_ROWS = 12            # 少于该行数时 P1 降级为 P0 并标注
RESTRICTED = {"上海", "宁夏", "青海", "西藏"}

SERIES = ["total", "bev", "phev", "hev", "ice"]

CNY = {
    2012: 1, 2013: 2, 2014: 1, 2015: 2, 2016: 2, 2017: 1, 2018: 2, 2019: 2,
    2020: 1, 2021: 2, 2022: 2, 2023: 1, 2024: 2, 2025: 1, 2026: 2, 2027: 2, 2028: 1,
}

FEATURE_NAMES = [
    "month", "month_sin", "month_cos", "cny", "t",
    "lag1", "lag2", "lag3", "lag6", "lag12", "lag13",
    "roll3", "roll12", "yoy",
]

NATIONAL_PARAMS = dict(
    objective="regression", n_estimators=250, learning_rate=0.05, num_leaves=7,
    min_child_samples=8, subsample=0.9, colsample_bytree=0.9, random_state=42, verbose=-1)
PROVINCE_PARAMS = dict(
    objective="regression", n_estimators=200, learning_rate=0.05, num_leaves=7,
    min_child_samples=5, subsample=0.9, colsample_bytree=0.9, random_state=42, verbose=-1)


def month_index(ym):
    return int(ym[:4]) * 12 + int(ym[5:7])


def feature_vector(values, pos, months):
    """values: 历史值列表（长度 >= pos）；pos: 待预测月在全序列中的位置。"""
    ym = months[pos]
    year, month = int(ym[:4]), int(ym[5:7])
    row = [
        float(month),
        math.sin(2 * math.pi * month / 12),
        math.cos(2 * math.pi * month / 12),
        1.0 if CNY.get(year) == month else 0.0,
        float(pos),
    ]
    for k in (1, 2, 3, 6, 12, 13):
        row.append(float(values[pos - k]) if pos - k >= 0 else math.nan)
    row.append(float(np.mean(values[pos - 3:pos])) if pos >= 3 else math.nan)
    row.append(float(np.mean(values[pos - 12:pos])) if pos >= 12 else math.nan)
    if pos >= 13 and not math.isnan(values[pos - 13]) and values[pos - 13] != 0:
        row.append(float(values[pos - 1]) / float(values[pos - 13]) - 1.0)
    else:
        row.append(math.nan)
    return row


def fit_lgbm(values, origin, months, params):
    rows = [feature_vector(values, p, months)
            for p in range(FEATURE_MIN_HIST, origin + 1)]
    targets = [float(values[p]) for p in range(FEATURE_MIN_HIST, origin + 1)]
    model = lgb.LGBMRegressor(**params)
    model.fit(np.asarray(rows, dtype=float), np.asarray(targets, dtype=float))
    return model, len(targets)


def predict_lgbm(model, values, origin, max_horizon, months):
    hist = [float(v) for v in values[:origin + 1]]
    preds = []
    for k in range(1, max_horizon + 1):
        pos = origin + k
        x = np.asarray([feature_vector(hist, pos, months)], dtype=float)
        yhat = max(float(model.predict(x)[0]), 1.0)
        preds.append(yhat)
        hist.append(yhat)
    return preds


def predict_naive(values, origin, max_horizon):
    """去年同月：目标月 t 的预测值 = t-12 的实际值。"""
    return [max(float(values[origin + k - 12]), 1.0)
            for k in range(1, max_horizon + 1)]


def choose_origins(n_months, max_horizon, n_origins, min_train):
    last = n_months - 1 - max_horizon
    first = max(last - n_origins + 1, min_train - 1)
    if last < first:
        raise ValueError("历史长度 %d 不足以支持 h=%d 的起点" % (n_months, max_horizon))
    return list(range(first, last + 1))


def metric_block(frame):
    actual = frame["actual"].to_numpy(dtype=float)
    pred = frame["prediction"].to_numpy(dtype=float)
    err = pred - actual
    denom = float(np.abs(actual).sum())
    total = float(actual.sum())
    return {
        "n": int(len(frame)),
        "wape_pct": round(100.0 * float(np.abs(err).sum()) / denom, 2) if denom > 0 else None,
        "mae": round(float(np.abs(err).mean()), 1) if len(err) else None,
        "rmse": round(float(np.sqrt((err ** 2).mean())), 1) if len(err) else None,
        "bias": round(float(err.mean()), 1) if len(err) else None,
        "bias_pct": round(100.0 * float(err.sum()) / total, 2) if total != 0 else None,
    }


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_commit():
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(PROJECT_ROOT),
                             capture_output=True, text=True, check=False)
        return out.stdout.strip() or None
    except OSError:
        return None


def load_national():
    path = FORECAST_ROOT / "data" / "retail_monthly.csv"
    df = pd.read_csv(path, encoding="utf-8-sig").sort_values("ym").reset_index(drop=True)
    months = list(df["ym"])
    idx = [month_index(m) for m in months]
    if any(b - a != 1 for a, b in zip(idx, idx[1:])):
        raise ValueError("retail_monthly.csv 月份不连续")
    sums = df[["bev", "phev", "hev", "ice"]].sum(axis=1)
    if float((sums - df["total"]).abs().max()) > 2:
        raise ValueError("retail_monthly.csv 四类恒等式校验失败")
    return df, months, path


def load_province():
    path = FORECAST_ROOT / "data" / "province_monthly_five_class.csv"
    df = pd.read_csv(path, encoding="utf-8-sig")
    df["total"] = df["ice"] + df["bev"] + df["hev"] + df["phev_incl_erev"]
    months = sorted(df["ym"].unique())
    idx = [month_index(m) for m in months]
    if any(b - a != 1 for a, b in zip(idx, idx[1:])):
        raise ValueError("province_monthly_five_class.csv 月份不连续")
    wide = df.pivot(index="ym", columns="province", values="total").sort_index()
    wide = wide.reindex(months)
    if wide.isna().any().any():
        raise ValueError("省级总量存在缺失格")
    if (wide <= 0).any().any():
        raise ValueError("省级总量存在非正值")
    return df, wide, months, path


def origin_detail(origins, months):
    return [
        {"origin": months[o], "train_start": months[0], "train_end": months[o],
         "train_rows": max(o + 1 - FEATURE_MIN_HIST, 0)}
        for o in origins
    ]


def load_tiers():
    path = TASK_ROOT / "CHRONOS-017" / "outputs" / "province_data_quality_20261210.csv"
    tiers = {}
    if path.is_file():
        quality = pd.read_csv(path, encoding="utf-8-sig")
        if {"省份", "判定"}.issubset(quality.columns):
            tiers = {str(p): str(v) for p, v in zip(quality["省份"], quality["判定"])}
    return tiers, path


def run_national(run_id, generated_at):
    df, months, path = load_national()
    max_h = max(HORIZONS)
    origins = choose_origins(len(months), max_h, N_ORIGINS, MIN_TRAIN_MONTHS)
    records = []
    downgraded = 0
    for series in SERIES:
        values = [float(v) for v in df[series]]
        for o in origins:
            naive = predict_naive(values, o, max_h)
            model, n_rows = fit_lgbm(values, o, months, NATIONAL_PARAMS)
            if n_rows < MIN_TRAIN_ROWS:
                lgbm_pred = naive
                downgraded += 1
            else:
                lgbm_pred = predict_lgbm(model, values, o, max_h, months)
            for k in HORIZONS:
                target_ym = months[o + k]
                actual = float(values[o + k])
                for model_name, pred in (("N0", naive[k - 1]), ("B0", lgbm_pred[k - 1])):
                    records.append({
                        "run_id": run_id, "scope": "national", "entity": series,
                        "tier": "全国", "model": model_name, "origin": months[o],
                        "target_ym": target_ym, "horizon": k,
                        "actual": actual, "prediction": pred,
                        "error": pred - actual, "abs_error": abs(pred - actual),
                        "sq_error": (pred - actual) ** 2,
                        "downgraded": 0,
                    })
    detail = pd.DataFrame(records)

    by_series_horizon = {}
    delta = {}
    for series in SERIES:
        by_series_horizon[series] = {}
        delta[series] = {}
        for model_name in ("N0", "B0"):
            by_series_horizon[series][model_name] = {}
            for h in HORIZONS:
                sub = detail[(detail.entity == series) & (detail.model == model_name)
                             & (detail.horizon == h)]
                by_series_horizon[series][model_name][str(h)] = metric_block(sub)
        for h in HORIZONS:
            n0 = by_series_horizon[series]["N0"][str(h)]["wape_pct"]
            n1 = by_series_horizon[series]["B0"][str(h)]["wape_pct"]
            delta[series][str(h)] = round(n1 - n0, 2) if n0 is not None and n1 is not None else None

    by_series_pooled = {}
    for series in SERIES:
        by_series_pooled[series] = {}
        for model_name in ("N0", "B0"):
            sub = detail[(detail.entity == series) & (detail.model == model_name)]
            by_series_pooled[series][model_name] = metric_block(sub)

    h1 = by_series_horizon["total"]
    total_delta = delta["total"]["1"]
    if total_delta is not None and total_delta < 0:
        comparison = "B0 在 total h=1 上优于 N0（WAPE 低 %.2fpp）" % abs(total_delta)
    elif total_delta is not None:
        comparison = "B0 在 total h=1 上不优于 N0（WAPE 高 %.2fpp），按规则保留 N0" % total_delta
    else:
        comparison = "B0/N0 指标不可计算"

    payload = {
        "run_id": run_id,
        "generated_at": generated_at,
        "git_commit": git_commit(),
        "task": "CHRONOS-016",
        "stage": "第二阶段 T102/T103/T105",
        "protocol": {
            "evaluation": "rolling_origin_time_series",
            "random_split": False,
            "horizons": list(HORIZONS),
            "max_horizon": max_h,
            "origins": len(origins),
            "origin_months": [months[o] for o in origins],
            "min_train_months": MIN_TRAIN_MONTHS,
            "target_rule": "origin+1..origin+horizon",
            "metrics": "WAPE 主指标；另记 MAE/RMSE/Bias/Bias%",
            "bias_definition": "bias=mean(pred-actual)；bias_pct=100*sum(pred-actual)/sum(actual)",
            "same_window": "N0 与 B0 使用完全相同起点与目标月",
        },
        "data": {
            "file": "forecast-engine/data/retail_monthly.csv",
            "sha256": sha256_of(path),
            "rows": int(len(df)),
            "first_month": months[0],
            "last_month": months[-1],
            "data_cutoff": months[-1],
            "series": SERIES,
            "note": ("DATA-STATUS 登记的分省库表截止 2026-10；本次使用仓库内 2026-12-10 "
                     "由工作簿重聚合的全国 CSV，截止 2026-11。"),
        },
        "models": {
            "N0": {"name": "national_seasonal_naive", "rule": "y[t-12]"},
            "B0": {"name": "national_lgbm", "version": "lightgbm-4.7.0",
                   "params": NATIONAL_PARAMS, "features": FEATURE_NAMES,
                   "train_rule": "每起点用该序列起点及以前全部历史；递归多步；特征严格取目标月之前"},
        },
        "origins_detail": origin_detail(origins, months),
        "metrics": {
            "by_series_horizon": by_series_horizon,
            "by_series_pooled": by_series_pooled,
            "delta_b0_minus_n0_pp": delta,
        },
        "downgraded_series_origin": downgraded,
        "verdict": {
            "protocol_complete": True,
            "same_window": True,
            "future_leakage": "无：特征仅取目标月之前；递归步内只用已预测值",
            "h1_comparison": comparison,
            "next_stage_condition": ("同窗可比、无未来信息、指标齐全 → 满足进入 N2/N3 增强实验的条件；"
                                     "模型优劣按数字如实保留，不以复杂模型为默认。"),
        },
        "outputs": {},
        "notes": [
            "N0 为纯去年同月，不带漂移；与生产 M1（季节 naive + 年化漂移）不同，避免高估基线。",
            "B0 每个动力序列独立建模，只使用本序列历史，不使用跨序列特征。",
            "12 个起点、单一时间窗；未做显著性检验，差值只作方向性证据。",
            "消费方：CHRONOS-016 TASK.md、后续 N2/N3 与全国影子运行；不写生产表、不改默认模型。",
        ],
    }
    return detail, payload


def run_province(run_id, generated_at):
    df, wide, months, path = load_province()
    tiers, tier_file = load_tiers()
    max_h = max(HORIZONS)
    origins = choose_origins(len(months), max_h, N_ORIGINS, MIN_TRAIN_MONTHS)
    provinces = list(wide.columns)
    records = []
    downgraded_cells = []
    for province in provinces:
        values = [float(v) for v in wide[province].values]
        tier = tiers.get(str(province), "受限" if province in RESTRICTED else "可用")
        if tier not in ("可用", "受限"):
            tier = "受限" if province in RESTRICTED else "可用"
        for o in origins:
            naive = predict_naive(values, o, max_h)
            model, n_rows = fit_lgbm(values, o, months, PROVINCE_PARAMS)
            if n_rows < MIN_TRAIN_ROWS:
                lgbm_pred = naive
                downgraded_cells.append({"province": province, "origin": months[o],
                                         "train_rows": n_rows})
            else:
                lgbm_pred = predict_lgbm(model, values, o, max_h, months)
            for k in HORIZONS:
                target_ym = months[o + k]
                actual = float(values[o + k])
                for model_name, pred in (("P0", naive[k - 1]), ("P1", lgbm_pred[k - 1])):
                    records.append({
                        "run_id": run_id, "scope": "province", "entity": province,
                        "tier": tier, "model": model_name, "origin": months[o],
                        "target_ym": target_ym, "horizon": k,
                        "actual": actual, "prediction": pred,
                        "error": pred - actual, "abs_error": abs(pred - actual),
                        "sq_error": (pred - actual) ** 2,
                        "downgraded": int(n_rows < MIN_TRAIN_ROWS),
                    })
    detail = pd.DataFrame(records)

    pooled = {}
    for model_name in ("P0", "P1"):
        pooled[model_name] = {}
        for h in HORIZONS:
            sub = detail[(detail.model == model_name) & (detail.horizon == h)]
            pooled[model_name][str(h)] = metric_block(sub)
        pooled[model_name]["overall"] = metric_block(detail[detail.model == model_name])
    pooled_delta = {
        str(h): round(pooled["P1"][str(h)]["wape_pct"] - pooled["P0"][str(h)]["wape_pct"], 2)
        for h in HORIZONS
    }

    per_province = {}
    for province in provinces:
        per_province[province] = {"tier": tiers.get(str(province),
                                   "受限" if province in RESTRICTED else "可用")}
        for model_name in ("P0", "P1"):
            sub = detail[(detail.entity == province) & (detail.model == model_name)]
            per_province[province][model_name] = {
                "h1": metric_block(sub[sub.horizon == 1]),
                "overall": metric_block(sub),
            }
        h1_p0 = per_province[province]["P0"]["h1"]["wape_pct"]
        h1_p1 = per_province[province]["P1"]["h1"]["wape_pct"]
        per_province[province]["delta_h1_pp"] = (
            round(h1_p1 - h1_p0, 2) if h1_p0 is not None and h1_p1 is not None else None)

    tier_summary = {}
    for tier_name in ("可用", "受限"):
        tier_summary[tier_name] = {"provinces": sorted(p for p in provinces
                                                       if per_province[p]["tier"] == tier_name)}
        for model_name in ("P0", "P1"):
            sub = detail[(detail.tier == tier_name) & (detail.model == model_name)
                         & (detail.horizon == 1)]
            tier_summary[tier_name][model_name] = metric_block(sub)

    delta_h1 = pooled_delta["1"]
    if delta_h1 is not None and delta_h1 < 0:
        comparison = "P1 在省级汇总 h=1 上优于 P0（WAPE 低 %.2fpp）" % abs(delta_h1)
    elif delta_h1 is not None:
        comparison = "P1 在省级汇总 h=1 上不优于 P0（WAPE 高 %.2fpp），按规则保留 P0" % delta_h1
    else:
        comparison = "P0/P1 指标不可计算"

    payload = {
        "run_id": run_id,
        "generated_at": generated_at,
        "git_commit": git_commit(),
        "task": "CHRONOS-017",
        "stage": "第二阶段 T101/T102/T104",
        "protocol": {
            "evaluation": "rolling_origin_time_series",
            "random_split": False,
            "horizons": list(HORIZONS),
            "max_horizon": max_h,
            "origins": len(origins),
            "origin_months": [months[o] for o in origins],
            "min_train_months": MIN_TRAIN_MONTHS,
            "target_rule": "origin+1..origin+horizon",
            "metrics": "WAPE 主指标；另记 MAE/RMSE/Bias/Bias%",
            "bias_definition": "bias=mean(pred-actual)；bias_pct=100*sum(pred-actual)/sum(actual)",
            "same_window": "P0 与 P1 使用完全相同起点与目标月",
        },
        "data": {
            "file": "forecast-engine/data/province_monthly_five_class.csv",
            "sha256": sha256_of(path),
            "rows": int(len(df)),
            "provinces": len(provinces),
            "first_month": months[0],
            "last_month": months[-1],
            "data_cutoff": months[-1],
            "total_definition": "total = ice + bev + hev + phev_incl_erev（含增程）",
            "note": "省级 CSV 由工作簿聚合，2022-01~2026-11 连续无缺；分省库表卡登记截止 2026-10。",
        },
        "models": {
            "P0": {"name": "province_seasonal_naive", "rule": "y[t-12]"},
            "P1": {"name": "province_lgbm", "version": "lightgbm-4.7.0",
                   "params": PROVINCE_PARAMS, "features": FEATURE_NAMES,
                   "train_rule": "每省独立建模，只用本省历史；递归多步；特征严格取目标月之前",
                   "fallback": "训练行数 < %d 时降级为 P0 并标注" % MIN_TRAIN_ROWS},
        },
        "tier_source": str(tier_file.relative_to(PROJECT_ROOT)) if tier_file.is_file() else "hardcoded",
        "origins_detail": origin_detail(origins, months),
        "metrics": {
            "pooled_by_horizon": pooled,
            "delta_p1_minus_p0_pp": pooled_delta,
            "per_province": per_province,
            "tier_summary": tier_summary,
        },
        "downgraded_cells": downgraded_cells,
        "verdict": {
            "protocol_complete": True,
            "same_window": True,
            "future_leakage": "无：特征仅取目标月之前；递归步内只用已预测值",
            "h1_comparison": comparison,
            "next_stage_condition": ("同窗可比、无未来信息、指标齐全 → 满足进入省级 MVP 的条件；"
                                     "模型优劣按数字如实保留。"),
        },
        "outputs": {},
        "notes": [
            "P0 为纯去年同月，不带漂移；P1 每省独立 LightGBM，不复制全国模型，不使用跨省特征。",
            "12 个起点、单一时间窗；2022 疫情冲击月已包含在真实值中，未做剔除，报告按实际口径。",
            "受限 4 省（上海、宁夏、青海、西藏）照常回测但不据此宣称可用，分层单列。",
            "消费方：CHRONOS-017 TASK.md、后续省级 MVP 与 8808 省级接口影子运行；不改生产路由。",
        ],
    }
    return detail, payload


def write_outputs(task, stem, detail, payload, log_lines):
    out_dir = TASK_ROOT / task / "outputs"
    out_dir.mkdir(parents=True, exist_ok=True)
    date_tag = datetime.now().strftime("%Y%m%d")
    csv_path = out_dir / ("%s_%s.csv" % (stem, date_tag))
    json_path = out_dir / ("%s_%s.json" % (stem, date_tag))
    md_path = out_dir / ("%s_%s.md" % (stem, date_tag))
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / ("rolling_backtest_%s.log" % date_tag)
    detail.to_csv(csv_path, index=False, encoding="utf-8-sig")
    payload["outputs"] = {
        "detail_csv": str(csv_path.relative_to(PROJECT_ROOT)),
        "manifest_json": str(json_path.relative_to(PROJECT_ROOT)),
        "report_md": str(md_path.relative_to(PROJECT_ROOT)),
        "log": str(log_path.relative_to(PROJECT_ROOT)),
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False),
                         encoding="utf-8")
    with open(log_path, "a", encoding="utf-8") as stream:
        stream.write("\n".join(log_lines) + "\n")
    return csv_path, json_path, md_path, log_path


def render_national_md(payload):
    p = payload["protocol"]
    data = payload["data"]
    metrics = payload["metrics"]["by_series_horizon"]
    lines = [
        "# 全国 N0/B0 同口径滚动回测（CHRONOS-016 T102/T103/T105）",
        "",
        "- run_id：`%s`" % payload["run_id"],
        "- 生成时间：%s" % payload["generated_at"],
        "- Git commit：`%s`" % payload["git_commit"],
        "- 数据：`%s`（sha256 `%s`，%s~%s，%d 月）" % (
            data["file"], data["sha256"], data["first_month"], data["last_month"], data["rows"]),
        "- 数据截止：%s（备案：DATA-STATUS 分省库表卡为 2026-10，本次用 12-10 重聚合 CSV）" % data["data_cutoff"],
        "- 协议：时间滚动起点 %d 个（%s~%s），h=%s；无随机切分；特征严格取目标月之前；递归多步。" % (
            p["origins"], p["origin_months"][0], p["origin_months"][-1],
            "/".join(str(h) for h in p["horizons"])),
        "- 模型：N0=去年同月 y[t-12]；B0=单序列 LightGBM（%s）。" % "、".join(FEATURE_NAMES),
        "",
        "## h=1 主验收（%d 起点）" % p["origins"],
        "",
        "| 序列 | N0 WAPE% | B0 WAPE% | 差值(pp, B0-N0) | N0 MAE | B0 MAE | N0 RMSE | B0 RMSE | N0 Bias% | B0 Bias% |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for series in SERIES:
        n0 = metrics[series]["N0"]["1"]
        n1 = metrics[series]["B0"]["1"]
        lines.append("| %s | %s | %s | %+.2f | %s | %s | %s | %s | %s | %s |" % (
            series, n0["wape_pct"], n1["wape_pct"],
            payload["metrics"]["delta_b0_minus_n0_pp"][series]["1"],
            n0["mae"], n1["mae"], n0["rmse"], n1["rmse"], n0["bias_pct"], n1["bias_pct"]))
    lines += ["", "## 多步 h=3/6/12（同一批起点）", "",
              "| 序列 | h | N0 WAPE% | B0 WAPE% | 差值(pp) | B0 MAE | B0 RMSE | B0 Bias% |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for series in SERIES:
        for h in HORIZONS[1:]:
            n0 = metrics[series]["N0"][str(h)]
            n1 = metrics[series]["B0"][str(h)]
            lines.append("| %s | %d | %s | %s | %+.2f | %s | %s | %s |" % (
                series, h, n0["wape_pct"], n1["wape_pct"],
                payload["metrics"]["delta_b0_minus_n0_pp"][series][str(h)],
                n1["mae"], n1["rmse"], n1["bias_pct"]))
    lines += ["", "## 全部视界汇总（12 起点 × h=1/3/6/12 合并）", "",
              "| 序列 | N0 WAPE% | B0 WAPE% | N0 MAE | B0 MAE | B0 Bias% |",
              "|---|---:|---:|---:|---:|---:|"]
    for series in SERIES:
        n0 = payload["metrics"]["by_series_pooled"][series]["N0"]
        n1 = payload["metrics"]["by_series_pooled"][series]["B0"]
        lines.append("| %s | %s | %s | %s | %s | %s |" % (
            series, n0["wape_pct"], n1["wape_pct"], n0["mae"], n1["mae"], n1["bias_pct"]))
    worse = []
    for series in SERIES:
        for h in (3, 6, 12):
            d = payload["metrics"]["delta_b0_minus_n0_pp"][series][str(h)]
            if d is not None and d > 0:
                worse.append("%s h%d %+.2fpp" % (series, h, d))
    lines += ["", "## 结论", "",
              "- %s。" % payload["verdict"]["h1_comparison"],
              "- B0 多步劣于 N0 的格子：%s。" % ("；".join(worse) if worse else "无"),
              "  递归多步会累积误差，h=1 结论与 h≥3 结论需分开使用，不能把 h1 优势外推到多步。",
              "- 同窗可比：%s；未来信息：%s。" % (
                  "是" if payload["verdict"]["same_window"] else "否",
                  payload["verdict"]["future_leakage"]),
              "- 进入下一阶段：%s" % payload["verdict"]["next_stage_condition"],
              "- 12 起点单一时间窗，未做显著性检验；差值只作方向性证据。",
              ""]
    return "\n".join(lines)


def render_province_md(payload):
    p = payload["protocol"]
    data = payload["data"]
    pooled = payload["metrics"]["pooled_by_horizon"]
    lines = [
        "# 省级 P0/P1 同口径滚动回测（CHRONOS-017 T101/T102/T104）",
        "",
        "- run_id：`%s`" % payload["run_id"],
        "- 生成时间：%s" % payload["generated_at"],
        "- Git commit：`%s`" % payload["git_commit"],
        "- 数据：`%s`（sha256 `%s`，%s~%s，%d 行，%d 省）" % (
            data["file"], data["sha256"], data["first_month"], data["last_month"],
            data["rows"], data["provinces"]),
        "- 数据截止：%s；口径：%s" % (data["data_cutoff"], data["total_definition"]),
        "- 协议：时间滚动起点 %d 个（%s~%s），h=%s；P0 与 P1 同起点同目标月；递归多步。" % (
            p["origins"], p["origin_months"][0], p["origin_months"][-1],
            "/".join(str(h) for h in p["horizons"])),
        "- 模型：P0=去年同月 y[t-12]；P1=每省独立 LightGBM，只用本省历史。",
        "",
        "## h=1 主验收（31 省 × %d 起点汇总）" % p["origins"],
        "",
        "| 模型 | WAPE% | MAE | RMSE | Bias% |",
        "|---|---:|---:|---:|---:|",
        "| P0 季节朴素 | %s | %s | %s | %s |" % (
            pooled["P0"]["1"]["wape_pct"], pooled["P0"]["1"]["mae"],
            pooled["P0"]["1"]["rmse"], pooled["P0"]["1"]["bias_pct"]),
        "| P1 LightGBM | %s | %s | %s | %s |" % (
            pooled["P1"]["1"]["wape_pct"], pooled["P1"]["1"]["mae"],
            pooled["P1"]["1"]["rmse"], pooled["P1"]["1"]["bias_pct"]),
        "| 差值(pp, P1-P0) | %+.2f | — | — | — |" % payload["metrics"]["delta_p1_minus_p0_pp"]["1"],
        "",
        "## 多视界汇总",
        "",
        "| 视界 | P0 WAPE% | P1 WAPE% | 差值(pp) | P1 MAE | P1 RMSE | P1 Bias% |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for h in list(HORIZONS) + ["overall"]:
        label = "h=%d" % h if isinstance(h, int) else "全部合并"
        lines.append("| %s | %s | %s | %+.2f | %s | %s | %s |" % (
            label, pooled["P0"][str(h)]["wape_pct"], pooled["P1"][str(h)]["wape_pct"],
            payload["metrics"]["delta_p1_minus_p0_pp"].get(str(h), 0.0)
            if isinstance(h, int) else
            round(pooled["P1"]["overall"]["wape_pct"] - pooled["P0"]["overall"]["wape_pct"], 2),
            pooled["P1"][str(h)]["mae"], pooled["P1"][str(h)]["rmse"],
            pooled["P1"][str(h)]["bias_pct"]))
    lines += ["", "## 分层（h=1）", "",
              "| 分层 | 省数 | P0 WAPE% | P1 WAPE% |", "|---|---:|---:|---:|"]
    for tier_name in ("可用", "受限"):
        summary = payload["metrics"]["tier_summary"][tier_name]
        lines.append("| %s | %d | %s | %s |" % (
            tier_name, len(summary["provinces"]),
            summary["P0"]["wape_pct"], summary["P1"]["wape_pct"]))
    lines += ["", "## 分省 h=1（%d 省）" % len(payload["metrics"]["per_province"]), "",
              "| 省份 | 判定 | P0 WAPE% | P1 WAPE% | 差值(pp) | P1 降级 |",
              "|---|---|---:|---:|---:|---:|"]
    for province, item in payload["metrics"]["per_province"].items():
        lines.append("| %s | %s | %s | %s | %+.2f | %s |" % (
            province, item["tier"], item["P0"]["h1"]["wape_pct"], item["P1"]["h1"]["wape_pct"],
            item["delta_h1_pp"],
            "是" if any(c["province"] == province for c in payload["downgraded_cells"]) else "否"))
    lines += ["", "## 结论", "",
              "- %s。" % payload["verdict"]["h1_comparison"],
              "- P1 劣于 P0 的视界：%s。" % (
                  "；".join("h=%d %+.2fpp" % (h, payload["metrics"]["delta_p1_minus_p0_pp"][str(h)])
                           for h in HORIZONS
                           if payload["metrics"]["delta_p1_minus_p0_pp"][str(h)] > 0) or "无"),
              "  多步误差随视界放大，h=1/3/6 与 h=12 结论需分开使用。",
              "- 同窗可比：%s；未来信息：%s。" % (
                  "是" if payload["verdict"]["same_window"] else "否",
                  payload["verdict"]["future_leakage"]),
              "- 降级单元：%d 个（训练行数 < %d）。" % (
                  len(payload["downgraded_cells"]), MIN_TRAIN_ROWS),
              "- 进入下一阶段：%s" % payload["verdict"]["next_stage_condition"],
              ""]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="N0/B0 与 P0/P1 统一滚动回测")
    parser.add_argument("--task", default="all", choices=["all", "national", "province"])
    args = parser.parse_args(argv)
    run_id = "bt-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")
    generated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    if args.task in ("all", "national"):
        detail, payload = run_national(run_id, generated_at)
        csv_path, json_path, md_path, log_path = write_outputs(
            "CHRONOS-016", "backtest_national_N0_B0", detail, payload,
            ["%s national start" % generated_at,
             "run_id=%s git=%s" % (run_id, payload["git_commit"]),
             "data=%s sha256=%s" % (payload["data"]["file"], payload["data"]["sha256"]),
             "origins=%s" % payload["protocol"]["origin_months"],
             "h1 total: N0 %s%%, B0 %s%%, delta %+.2fpp" % (
                 payload["metrics"]["by_series_horizon"]["total"]["N0"]["1"]["wape_pct"],
                 payload["metrics"]["by_series_horizon"]["total"]["B0"]["1"]["wape_pct"],
                 payload["metrics"]["delta_b0_minus_n0_pp"]["total"]["1"]),
             "rows=%d outputs=%s" % (len(detail), payload["outputs"])])
        md_path.write_text(render_national_md(payload), encoding="utf-8")
        print("national done: %s" % csv_path)
    if args.task in ("all", "province"):
        detail, payload = run_province(run_id, generated_at)
        csv_path, json_path, md_path, log_path = write_outputs(
            "CHRONOS-017", "backtest_province_P0_P1", detail, payload,
            ["%s province start" % generated_at,
             "run_id=%s git=%s" % (run_id, payload["git_commit"]),
             "data=%s sha256=%s" % (payload["data"]["file"], payload["data"]["sha256"]),
             "origins=%s" % payload["protocol"]["origin_months"],
             "h1 pooled: P0 %s%%, P1 %s%%, delta %+.2fpp" % (
                 payload["metrics"]["pooled_by_horizon"]["P0"]["1"]["wape_pct"],
                 payload["metrics"]["pooled_by_horizon"]["P1"]["1"]["wape_pct"],
                 payload["metrics"]["delta_p1_minus_p0_pp"]["1"]),
             "rows=%d downgraded=%d outputs=%s" % (
                 len(detail), len(payload["downgraded_cells"]), payload["outputs"])])
        md_path.write_text(render_province_md(payload), encoding="utf-8")
        print("province done: %s" % csv_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
