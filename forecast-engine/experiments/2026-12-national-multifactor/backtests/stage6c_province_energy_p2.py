# -*- coding: utf-8 -*-
"""Item3：省级能源类型细分（P2）可行性与最小基线（只读，不接生产）。

对 31 省 × 四类（ice/bev/phev_incl_erev/hev）逐格评估：
- 样本：59 个月中的零值月数、月均、CV、占本省总量份额；
- 效果：季节朴素 h1（去年同月）在 12 起点（2024-12~2025-11）的 WAPE/MAE；
- 判定：样本达标且 WAPE≤20% → 可用；WAPE≤35% → 受限；其余不可用；
- 一致性：四类之和=省总量（行级），四类朴素预测之和=省总量朴素预测（预测级）。
- 对可用格输出 2026-12 最小 P2 基线预测（季节朴素，不是生产模型）。

产出（CHRONOS-017/outputs/）：
  province_energy_p2_20261214.csv/json/md
  province_energy_p2_forecast_20261214.csv
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage6c_province_energy_p2.py
"""
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

SCRIPT = Path(__file__).resolve()
sys.path.insert(0, str(SCRIPT.parent))
import rolling_backtest as rb  # noqa: E402

OUT = rb.TASK_ROOT / "CHRONOS-017" / "outputs"
STEM = "province_energy_p2_20261214"
CLASSES = [("ice", "燃油"), ("bev", "纯电"), ("phev_incl_erev", "插混含增程"), ("hev", "油电混动")]
ORIGINS = ["2024-12", "2025-01", "2025-02", "2025-03", "2025-04", "2025-05",
           "2025-06", "2025-07", "2025-08", "2025-09", "2025-10", "2025-11"]
TARGET_MONTH = "2026-12"


def wape(actual, pred):
    actual = np.asarray(actual, dtype=float)
    pred = np.asarray(pred, dtype=float)
    denom = np.abs(actual).sum()
    return round(100.0 * np.abs(pred - actual).sum() / denom, 2) if denom else None


def main():
    df = pd.read_csv(rb.FORECAST_ROOT / "data" / "province_monthly_five_class.csv",
                     encoding="utf-8-sig")
    df["total"] = df["ice"] + df["bev"] + df["hev"] + df["phev_incl_erev"]
    months = sorted(df["ym"].unique())
    pos = {m: i for i, m in enumerate(months)}
    origins = [m for m in ORIGINS if m in pos]

    row_identity = float((df["ice"] + df["bev"] + df["hev"] + df["phev_incl_erev"]
                          - df["total"]).abs().max())
    records, forecasts = [], []
    forecast_sum_diff = 0.0
    for province, group in df.groupby("province"):
        group = group.set_index("ym").reindex(months)
        total = group["total"].to_numpy(dtype=float)
        class_pred_sum = np.zeros(len(origins), dtype=float)
        for col, label in CLASSES:
            values = group[col].fillna(0).to_numpy(dtype=float)
            total_sum = float(total.sum())
            stats = {
                "province": province, "energy_class": label, "column": col,
                "months": int(len(values)),
                "zero_months": int((values <= 0).sum()),
                "mean": round(float(values.mean()), 1),
                "median": round(float(np.median(values)), 1),
                "cv": round(float(values.std() / values.mean()), 3) if values.mean() else None,
                "share_of_total": round(float(values.sum() / total_sum), 4) if total_sum else None,
            }
            actual, pred = [], []
            for origin in origins:
                i = pos[origin]
                if i + 1 - 12 < 0:
                    continue
                actual.append(float(values[i + 1]))
                pred.append(float(values[i + 1 - 12]))
            stats["naive_wape_h1"] = wape(actual, pred) if actual else None
            stats["naive_mae_h1"] = round(float(np.abs(np.asarray(pred) - np.asarray(actual)).mean()), 1) if actual else None
            sample_ok = stats["zero_months"] <= 3 and stats["mean"] >= 500
            w = stats["naive_wape_h1"]
            if sample_ok and w is not None and w <= 20:
                tier, reason = "可用", "样本达标且朴素 WAPE≤20%"
            elif w is not None and w <= 35 and stats["mean"] >= 200:
                tier, reason = "受限", "样本偏薄或误差 20%~35%，仅参考"
            else:
                tier, reason = "不可用", "零值多/规模过小/误差>35%，不生成预测"
            stats["sample_ok"] = bool(sample_ok)
            stats["tier"] = tier
            stats["tier_reason"] = reason
            records.append(stats)

            if tier == "可用":
                cutoff_i = pos[months[-1]]
                pred_2026_12 = float(values[cutoff_i - 11])  # 2025-12 实际值
                forecasts.append({
                    "forecast_month": TARGET_MONTH, "province": province,
                    "energy_class": label, "forecast_value": round(pred_2026_12, 1),
                    "model": "P2-naive-seasonal", "model_version": "province-energy-naive-v0",
                    "data_cutoff": months[-1], "experiment_id": "CHRONOS-017-P2",
                    "backtest_wape_h1": stats["naive_wape_h1"],
                    "backtest_mae_h1": stats["naive_mae_h1"],
                    "generation_method": "y[t-12]", "tier": tier,
                })
            # 预测级一致性：四类朴素预测之和 vs 省总量朴素预测
            for k, origin in enumerate(origins):
                i = pos[origin]
                if i + 1 - 12 < 0:
                    continue
                if k < len(class_pred_sum):
                    class_pred_sum[k] += float(values[i + 1 - 12])
        total_pred = []
        for origin in origins:
            i = pos[origin]
            total_pred.append(float(total[i + 1 - 12]))
        if len(total_pred) == len(class_pred_sum):
            forecast_sum_diff = max(forecast_sum_diff, float(np.abs(class_pred_sum - np.asarray(total_pred)).max()))

    table = pd.DataFrame(records)
    table.to_csv(OUT / (STEM + ".csv"), index=False, encoding="utf-8-sig")
    forecast_df = pd.DataFrame(forecasts)
    if len(forecast_df):
        forecast_df.to_csv(OUT / ("province_energy_p2_forecast_20261214.csv"),
                           index=False, encoding="utf-8-sig")

    summary = {}
    for col, label in CLASSES:
        sub = table[table["energy_class"] == label]
        summary[label] = {
            "cells": int(len(sub)),
            "usable": int((sub["tier"] == "可用").sum()),
            "limited": int((sub["tier"] == "受限").sum()),
            "unusable": int((sub["tier"] == "不可用").sum()),
            "median_wape": round(float(sub["naive_wape_h1"].dropna().median()), 2)
            if sub["naive_wape_h1"].notna().any() else None,
            "usable_provinces": sorted(sub.loc[sub["tier"] == "可用", "province"].tolist()),
        }

    payload = {
        "run_id": "prov-energy-p2-%s" % datetime.now().strftime("%Y%m%d-%H%M%S"),
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "task": "CHRONOS-017 Item3：省级能源类型 P2",
        "data": "forecast-engine/data/province_monthly_five_class.csv（2022-01~2026-11，31 省）",
        "protocol": {
            "origins": origins,
            "horizon": 1,
            "baseline": "季节朴素 y[t-12]",
            "tier_rule": "可用=零值≤3 且月均≥500 且 WAPE≤20%；受限=WAPE≤35% 且月均≥200；其余不可用",
        },
        "consistency": {
            "row_identity_max_abs_diff": row_identity,
            "forecast_sum_vs_total_max_abs_diff": round(forecast_sum_diff, 3),
        },
        "summary": summary,
        "forecast_rows": int(len(forecast_df)),
        "limitations": [
            "P2 仅为季节朴素最小基线，不是生产模型；可用格才给 2026-12 预测。",
            "省级历史仅 59 个月，四类拆分后小类噪声大；零值月多或规模小的格不生成预测。",
            "WAPE 为 h1 单步、12 起点；未做显著性检验，不据此宣称优于省总量模型。",
        ],
    }
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    md = [
        "# 省级能源类型 P2 可行性与最小基线", "",
        "- run_id `%s`；数据截止 2026-11；只读，不接生产。" % payload["run_id"],
        "- 一致性：四类之和=省总量，行级最大差 **%.3f**；四类朴素预测之和 vs 省总量朴素预测最大差 **%.3f**。" % (
            row_identity, forecast_sum_diff),
        "",
        "## 分类型汇总（31 省）", "",
        "| 类型 | 格子 | 可用 | 受限 | 不可用 | 朴素 WAPE 中位 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for label, item in summary.items():
        md.append("| %s | %d | %d | %d | %d | %s |" % (
            label, item["cells"], item["usable"], item["limited"], item["unusable"],
            "—" if item["median_wape"] is None else "%.2f%%" % item["median_wape"]))
    md += ["", "## 可用省清单（按类型）", ""]
    for label, item in summary.items():
        md.append("- **%s**（%d 省）：%s" % (
            label, len(item["usable_provinces"]),
            "、".join(item["usable_provinces"]) if item["usable_provinces"] else "无"))
    md += ["", "## 判定与边界", "",
           "- 可用格已输出 2026-12 季节朴素预测（`province_energy_p2_forecast_20261214.csv`），"
           "标 `CHRONOS-017-P2`、`P2-naive-seasonal`，不进入生产/页面默认展示。",
           "- 受限/不可用格不生成预测；省总量 P0/P1 不受影响。",
           "- 结论只说明「可扩展范围」，不宣称四类细分优于省总量模型。"]
    (OUT / (STEM + ".md")).write_text("\n".join(md), encoding="utf-8")

    print(json.dumps({"summary": {k: {kk: vv for kk, vv in v.items() if kk != "usable_provinces"}
                                  for k, v in summary.items()},
                      "consistency": payload["consistency"],
                      "forecast_rows": len(forecast_df)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
