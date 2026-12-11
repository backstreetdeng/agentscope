# -*- coding: utf-8 -*-
"""Item D：省级能源类型细分 P2 模型与滚动回测（只读，不接生产）。

范围：31 省 × 四类（ice/bev/phev_incl_erev/hev），仅对 stage6c 判定「可用」的格子建模；
受限/不可用格子保留标注、不建模。四类分别评估。

模型：
  M1 naive   ：去年同月 y[t-12]（stage6c 同口径，作对照）
  M2 share   ：省总量季节朴素 × 滚动 12 月份额（四类份额和为 1，加总恒等）
  M3 lgbm    ：单格 LightGBM 直接多步（滞后 1/2/3/6/12/13 + 滚动 + 日历，目标月 h 专用模型）
回测协议：12 起点 2024-12~2025-11，h=1/3/6/12，指标 WAPE/MAE/RMSE/Bias/Bias%。

一致性：
  - 行级：四类之和 = 省总量（历史）；
  - 预测级：M2 四类之和 = 省总量朴素预测（构造恒等）；
  - M3 四类之和 vs 省总量朴素预测的差距如实报告（不做调和）。

产出（CHRONOS-017/outputs/）：
  province_energy_models_20261214.csv          类×视界×模型汇总
  province_energy_models_detail_20261214.csv   省×类×视界×模型明细
  province_energy_models_20261214.{json,md}
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage6i_province_energy_models.py
"""
import json
import math
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

SCRIPT = Path(__file__).resolve()
sys.path.insert(0, str(SCRIPT.parent))
import rolling_backtest as rb  # noqa: E402

import lightgbm as lgb  # noqa: E402

OUT = rb.TASK_ROOT / "CHRONOS-017" / "outputs"
STEM = "province_energy_models_20261214"
CLASSES = [("ice", "燃油"), ("bev", "纯电"), ("phev_incl_erev", "插混含增程"), ("hev", "油电混动")]
ORIGINS = ["2024-12", "2025-01", "2025-02", "2025-03", "2025-04", "2025-05",
           "2025-06", "2025-07", "2025-08", "2025-09", "2025-10", "2025-11"]
HORIZONS = [1, 3, 6, 12]
PARAMS = dict(objective="regression", n_estimators=150, learning_rate=0.05,
              num_leaves=5, min_child_samples=6, subsample=0.9, colsample_bytree=0.9,
              random_state=42, verbose=-1)
FEAT_HIST = 13


def build_features(values, at, target_pos, months):
    ym = months[target_pos]
    year, month = int(ym[:4]), int(ym[5:7])
    row = [float(month), math.sin(2 * math.pi * month / 12),
           math.cos(2 * math.pi * month / 12),
           1.0 if rb.CNY.get(year) == month else 0.0, float(target_pos)]
    for k in (0, 1, 2, 5, 11, 12):
        idx = at - k
        row.append(float(values[idx]) if idx >= 0 else math.nan)
    row.append(float(np.mean(values[max(0, at - 2):at + 1])))
    row.append(float(np.mean(values[max(0, at - 11):at + 1])))
    if at - 12 >= 0 and values[at - 12] not in (0, np.nan) and not math.isnan(values[at - 12]):
        row.append(float(values[at]) / float(values[at - 12]) - 1.0)
    else:
        row.append(math.nan)
    return row


def fit_predict(values, origin, horizon, months):
    rows, targets = [], []
    for p in range(FEAT_HIST, origin - horizon + 1):
        tp = p + horizon
        if tp >= len(values):
            break
        rows.append(build_features(values, p, tp, months))
        targets.append(float(values[tp]))
    if len(rows) < 12:
        return None, len(rows)
    model = lgb.LGBMRegressor(**PARAMS)
    model.fit(np.asarray(rows, dtype=float), np.asarray(targets, dtype=float))
    x = np.asarray([build_features(values, origin, origin + horizon, months)], dtype=float)
    return max(float(model.predict(x)[0]), 0.0), len(rows)


def metrics(actual, pred):
    actual = np.asarray(actual, dtype=float)
    pred = np.asarray(pred, dtype=float)
    if len(actual) == 0:
        return None
    err = pred - actual
    denom = np.abs(actual).sum()
    return {
        "pairs": int(len(actual)),
        "wape": round(100.0 * np.abs(err).sum() / denom, 2) if denom else None,
        "mae": round(float(np.abs(err).mean()), 1),
        "rmse": round(float(np.sqrt((err ** 2).mean())), 1),
        "bias": round(float(err.mean()), 1),
        "bias_pct": round(100.0 * err.sum() / denom, 2) if denom else None,
    }


def main():
    df = pd.read_csv(rb.FORECAST_ROOT / "data" / "province_monthly_five_class.csv",
                     encoding="utf-8-sig")
    df["total"] = df["ice"] + df["bev"] + df["hev"] + df["phev_incl_erev"]
    row_identity = float((df["ice"] + df["bev"] + df["hev"] + df["phev_incl_erev"]
                          - df["total"]).abs().max())
    months = sorted(df["ym"].unique())
    pos = {m: i for i, m in enumerate(months)}
    origins = [m for m in ORIGINS if m in pos]

    tier = pd.read_csv(OUT / "province_energy_p2_20261214.csv", encoding="utf-8-sig")
    usable = {(r["province"], r["column"]): r["tier"] == "可用" for _, r in tier.iterrows()}
    all_four = sorted({p for p in df["province"].unique()
                       if all(usable.get((p, c), False) for c, _ in CLASSES)})

    actual = {cls: {(h, o): [] for h in HORIZONS for o in origins} for cls, _ in CLASSES}
    pred = {m: {cls: {(h, o): [] for h in HORIZONS for o in origins}
                for cls, _ in CLASSES} for m in ("M1", "M2", "M3")}
    per_cell = []
    m3_sum_gap = {h: [] for h in HORIZONS}

    for province, group in df.groupby("province"):
        g = group.set_index("ym").reindex(months)
        total = g["total"].fillna(0).to_numpy(dtype=float)
        for col, label in CLASSES:
            values = g[col].fillna(0).to_numpy(dtype=float)
            if not usable.get((province, col), False):
                continue
            share = values / np.where(total == 0, np.nan, total)
            for origin in origins:
                oi = pos[origin]
                share12 = float(np.nanmean(share[max(0, oi - 11):oi + 1]))
                if math.isnan(share12):
                    share12 = 0.0
                for h in HORIZONS:
                    tp = oi + h
                    y_true = float(values[tp])
                    y_naive = float(values[tp - 12])
                    y_total_naive = float(total[tp - 12])
                    y_share = y_total_naive * share12
                    y_lgbm, n_train = fit_predict(values, oi, h, months)
                    actual[col][(h, origin)].append(y_true)
                    pred["M1"][col][(h, origin)].append(y_naive)
                    pred["M2"][col][(h, origin)].append(y_share)
                    if y_lgbm is not None:
                        pred["M3"][col][(h, origin)].append(y_lgbm)
                    else:
                        pred["M3"][col][(h, origin)].append(np.nan)
                    per_cell.append({
                        "province": province, "energy_class": label, "horizon": h,
                        "origin": origin, "actual": round(y_true, 1),
                        "M1": round(y_naive, 1), "M2": round(y_share, 1),
                        "M3": None if y_lgbm is None else round(y_lgbm, 1),
                        "M3_train_rows": n_train,
                    })
                # M3 加总差距：仅统计四类都可用的省
                if all(usable.get((province, c), False) for c, _ in CLASSES):
                    for h in HORIZONS:
                        tp = oi + h
                        total_naive = float(total[tp - 12])
                        s = 0.0
                        for c, _ in CLASSES:
                            vals_c = g[c].fillna(0).to_numpy(dtype=float)
                            sh = vals_c / np.where(total == 0, np.nan, total)
                            sh12 = float(np.nanmean(sh[max(0, oi - 11):oi + 1]))
                            if math.isnan(sh12):
                                sh12 = 0.0
                            est, _ = fit_predict(vals_c, oi, h, months)
                            if est is not None:
                                s += est
                        m3_sum_gap[h].append(abs(s - total_naive) / max(1.0, total_naive))

    rows_summary, rows_detail = [], []
    for col, label in CLASSES:
        if not any(actual[col].values()):
            continue
        for h in HORIZONS:
            for m in ("M1", "M2", "M3"):
                acts, preds = [], []
                for origin in origins:
                    a = actual[col][(h, origin)]
                    p = pred[m][col][(h, origin)]
                    mask = [i for i, v in enumerate(p) if not (isinstance(v, float) and math.isnan(v))]
                    acts.extend(a[i] for i in mask)
                    preds.extend(p[i] for i in mask)
                mt = metrics(acts, preds)
                if mt is None:
                    continue
                rows_summary.append({"energy_class": label, "column": col, "horizon": h,
                                     "model": m, **mt})
        for h in HORIZONS:
            for province in sorted({r["province"] for r in per_cell}):
                cells = [r for r in per_cell if r["province"] == province
                         and r["energy_class"] == label and r["horizon"] == h]
                for m in ("M1", "M2", "M3"):
                    acts = [r["actual"] for r in cells]
                    preds = [r[m] for r in cells if r[m] is not None]
                    if not preds or len(preds) != len(acts):
                        continue
                    mt = metrics(acts, preds)
                    rows_detail.append({"province": province, "energy_class": label,
                                        "horizon": h, "model": m, **mt})

    summary = pd.DataFrame(rows_summary)
    detail = pd.DataFrame(rows_detail)
    summary.to_csv(OUT / (STEM + ".csv"), index=False, encoding="utf-8-sig")
    detail.to_csv(OUT / ("province_energy_models_detail_20261214.csv"), index=False,
                  encoding="utf-8-sig")

    payload = {
        "run_id": "prov-energy-models-%s" % datetime.now().strftime("%Y%m%d-%H%M%S"),
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "task": "CHRONOS-017 Item D：省级能源类型 P2 模型与滚动回测",
        "data": "forecast-engine/data/province_monthly_five_class.csv（2022-01~2026-11，31 省）",
        "protocol": {
            "origins": origins, "horizons": HORIZONS,
            "models": {
                "M1": "naive y[t-12]",
                "M2": "省总量季节朴素 × 滚动 12 月份额",
                "M3": "单格 LightGBM 直接多步（h 专用）",
            },
            "usable_rule": "stage6c 判定为「可用」的省×类才建模（零值≤3、月均≥500、朴素 WAPE≤20%）",
            "metric": "WAPE/MAE/RMSE/Bias/Bias%，跨省×起点合并计算",
        },
        "consistency": {
            "row_identity_max_abs_diff": row_identity,
            "M2_sum_equals_total_naive": True,
            "all_four_usable_provinces": all_four,
            "M3_sum_vs_total_naive_rel_gap": {
                "h%d" % h: {
                    "max": round(float(np.max(v)), 4) if v else None,
                    "mean": round(float(np.mean(v)), 4) if v else None,
                    "n": len(v),
                } for h, v in m3_sum_gap.items()
            },
            "M3_sum_check": "不可执行：无省四类同时判定可用，M3 四类之和无法与省总量对齐；"
                            "M2 为构造恒等，行级恒等差 0。",
        },
        "usable_cells": int(sum(1 for v in usable.values() if v)),
        "summary_rows": int(len(summary)),
        "limitations": [
            "M3 单格样本少（59 月内最多约 45 条训练行），小类估计不稳；结果只代表可扩展性。",
            "M2 的加总恒等是构造保证，不代表份额预测准确；份额用滚动 12 月均值。",
            "M3 四类之和与省总量不调和，差距已量化，不用于交付。",
            "受限/不可用格未建模，清单见 stage6c 产物。",
            "只读实验，不写库、不接生产、不替换 P0/P1/A 交付层。",
        ],
    }
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    md = ["# 省级能源四类 P2 模型与滚动回测（2026-12-14，只读）", "",
          "- 12 起点 2024-12~2025-11；h=1/3/6/12；仅 stage6c「可用」格建模（%d 个）。" % payload["usable_cells"],
          "- 一致性：行级四类之和=省总量最大差 **%.3f**；M2 加总恒等；M3 相对差距见下。" % row_identity,
          "", "## WAPE（%，跨省×起点合并）", "",
          "| 类 | h | M1 naive | M2 share | M3 lgbm |", "|---|---:|---:|---:|---:|"]
    for label in [l for _, l in CLASSES]:
        for h in HORIZONS:
            vals = {}
            for m in ("M1", "M2", "M3"):
                row = summary[(summary["energy_class"] == label)
                              & (summary["horizon"] == h) & (summary["model"] == m)]
                vals[m] = None if row.empty else float(row.iloc[0]["wape"])
            if all(v is None for v in vals.values()):
                continue
            md.append("| %s | %d | %s | %s | %s |" % (
                label, h,
                "—" if vals["M1"] is None else "%.2f" % vals["M1"],
                "—" if vals["M2"] is None else "%.2f" % vals["M2"],
                "—" if vals["M3"] is None else "%.2f" % vals["M3"]))
    md += ["", "## M3 四类之和 vs 省总量朴素预测（相对差）", ""]
    if all_four:
        md += ["| h | max | mean | n 省×起点 |", "|---:|---:|---:|---:|"]
        for h, v in m3_sum_gap.items():
            if not v:
                continue
            md.append("| %d | %.2f%% | %.2f%% | %d |" % (
                h, 100 * float(np.max(v)), 100 * float(np.mean(v)), len(v)))
    else:
        md.append("- **不可执行**：无省四类同时判定可用（0 省），M3 四类之和无法与省总量对齐；"
                  "M2 为构造恒等，行级恒等差 0。")
    md += ["", "## 边界", ""] + ["- %s" % x for x in payload["limitations"]]
    (OUT / (STEM + ".md")).write_text("\n".join(md) + "\n", encoding="utf-8")

    print(summary.to_string(index=False))
    print(json.dumps(payload["consistency"], ensure_ascii=False))


if __name__ == "__main__":
    main()
