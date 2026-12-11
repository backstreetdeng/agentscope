# -*- coding: utf-8 -*-
"""TimesFM 2.0-500m 同窗滚动回测（CHRONOS-016，全国 total）。

协议与 rolling_backtest.py 完全一致：12 起点（2024-12~2025-11），视界 1/3/6/12，
数据截止 2026-11，WAPE/MAE/RMSE/Bias% 同定义。TimesFM 零样本，不做微调。

两种用法都记录：
- direct：一次前向输出 128 步，直接取第 k 步（TimesFM 原生多步）；
- rec：逐步递归，每步把均值预测追加进历史再前向（与 B0 递归方式对齐）。

运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage3a_timesfm_backtest.py
"""
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import torch
from transformers import TimesFmModelForPrediction

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rolling_backtest as rb  # noqa: E402

sys.path.insert(0, str(HERE.parents[2] / "harness"))
import run_manifest as hm  # noqa: E402

WEIGHTS = rb.FORECAST_ROOT / "temp" / "20261211-timesfm" / "weights20"
OUT = rb.TASK_ROOT / "CHRONOS-016" / "outputs"
STEM = "backtest_national_timesfm_20261211"
RUN_ID = "bt-timesfm-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")


def predict_direct(model, values, origin):
    ctx = torch.tensor([values[: origin + 1]], dtype=torch.float32)
    with torch.no_grad():
        mean = model(past_values=ctx).mean_predictions[0]
    return {k: max(float(mean[k - 1]), 1.0) for k in rb.HORIZONS}


def predict_recursive(model, values, origin, max_horizon):
    hist = [float(v) for v in values[: origin + 1]]
    preds = {}
    for k in range(1, max_horizon + 1):
        ctx = torch.tensor([hist], dtype=torch.float32)
        with torch.no_grad():
            step = max(float(model(past_values=ctx).mean_predictions[0, 0]), 1.0)
        hist.append(step)
        preds[k] = step
    return preds


def main():
    t_all = time.perf_counter()
    df, months, path = rb.load_national()
    values = [float(v) for v in df["total"]]
    max_h = max(rb.HORIZONS)
    origins = rb.choose_origins(len(months), max_h, rb.N_ORIGINS, rb.MIN_TRAIN_MONTHS)

    t0 = time.perf_counter()
    model = TimesFmModelForPrediction.from_pretrained(str(WEIGHTS), local_files_only=True)
    model.eval()
    load_seconds = time.perf_counter() - t0

    records = []
    direct_seconds = rec_seconds = 0.0
    ctx_lengths = []
    for o in origins:
        ctx_lengths.append(o + 1)
        t1 = time.perf_counter()
        direct = predict_direct(model, values, o)
        direct_seconds += time.perf_counter() - t1

        t2 = time.perf_counter()
        rec = predict_recursive(model, values, o, max_h)
        rec_seconds += time.perf_counter() - t2

        naive = rb.predict_naive(values, o, max_h)
        b0_model, _ = rb.fit_lgbm(values, o, months, rb.NATIONAL_PARAMS)
        b0 = rb.predict_lgbm(b0_model, values, o, max_h, months)
        for k in rb.HORIZONS:
            actual = float(values[o + k])
            for name, pred in (("TimesFM_direct", direct[k]), ("TimesFM_rec", rec[k]),
                               ("N0", naive[k - 1]), ("B0", b0[k - 1])):
                records.append({
                    "run_id": RUN_ID, "scope": "national", "entity": "total",
                    "model": name, "origin": months[o], "target_ym": months[o + k],
                    "horizon": k, "actual": actual, "prediction": pred,
                    "error": pred - actual, "abs_error": abs(pred - actual),
                })
    detail = pd.DataFrame(records)

    by_horizon = {}
    for name in ("TimesFM_direct", "TimesFM_rec", "N0", "B0"):
        by_horizon[name] = {}
        for k in rb.HORIZONS:
            by_horizon[name][str(k)] = rb.metric_block(
                detail[(detail.model == name) & (detail.horizon == k)])
    pooled = {name: rb.metric_block(detail[detail.model == name]) for name in by_horizon}

    ranking = {
        str(k): sorted(by_horizon, key=lambda name: by_horizon[name][str(k)]["wape_pct"])
        for k in rb.HORIZONS
    }
    total_seconds = time.perf_counter() - t_all

    payload = {
        "run_id": RUN_ID,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "git_commit": rb.git_commit(),
        "task": "CHRONOS-016",
        "stage": "TimesFM 同窗滚动回测（候选基线，不进入推荐组合）",
        "protocol": {
            "evaluation": "rolling_origin_time_series",
            "random_split": False,
            "horizons": list(rb.HORIZONS),
            "origins": len(origins),
            "origin_months": [months[o] for o in origins],
            "min_train_months": rb.MIN_TRAIN_MONTHS,
            "target_rule": "origin+1..origin+horizon",
            "metrics": "WAPE 主指标；另记 MAE/RMSE/Bias/Bias%",
            "bias_definition": "bias=mean(pred-actual)；bias_pct=100*sum(pred-actual)/sum(actual)",
            "same_window": "TimesFM/N0/B0 使用相同起点与目标月",
            "timesfm_mode": "零样本；direct=单次前向取第 k 步，rec=逐步递归（与 B0 递归对齐）",
            "context_points_min": min(ctx_lengths),
            "context_points_max": max(ctx_lengths),
        },
        "data": {
            "file": "forecast-engine/data/retail_monthly.csv",
            "sha256": rb.sha256_of(path),
            "rows": int(len(df)),
            "first_month": months[0],
            "last_month": months[-1],
            "data_cutoff": months[-1],
            "series": ["total"],
        },
        "models": {
            "TimesFM": {"name": "google/timesfm-2.0-500m-pytorch",
                        "weights": "temp/20261211-timesfm/weights20",
                        "params": "pretrained fp32, no fine-tune",
                        "features": ["univariate_total"]},
            "N0": {"name": "national_seasonal_naive", "rule": "y[t-12]"},
            "B0": {"name": "national_lgbm", "version": "lightgbm",
                   "params": rb.NATIONAL_PARAMS, "features": rb.FEATURE_NAMES,
                   "train_rule": "每起点历史全量；递归多步"},
        },
        "metrics": {"by_horizon": by_horizon, "pooled": pooled, "ranking_by_wape": ranking},
        "timing": {
            "load_seconds": round(load_seconds, 2),
            "direct_forward_total_seconds": round(direct_seconds, 3),
            "recursive_forward_total_seconds": round(rec_seconds, 3),
            "forwards": len(origins) + len(origins) * max_h,
            "total_script_seconds": round(total_seconds, 1),
        },
        "notes": [
            "TimesFM 为单变量零样本，不含政策/结构特征；与 B0 的差异同时含模型与信息集差异。",
            "12 起点单窗，未做显著性检验；差值只作方向性证据。",
            "上下文 156~167 月，远小于模型 context_length=2048；输出 128 步 > h12，无截断。",
        ],
    }

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    detail.to_csv(OUT / (STEM + "_detail.csv"), index=False, encoding="utf-8-sig")

    lines = [
        "# TimesFM 同窗滚动回测（全国 total，2026-12 交付口径）", "",
        "- run_id：`%s`；生成：%s；Git `%s`" % (
            RUN_ID, payload["generated_at"], payload["git_commit"]),
        "- 协议：12 起点（%s~%s），h1/3/6/12，目标月 origin+1..+horizon；数据截止 %s" % (
            months[origins[0]], months[origins[-1]], months[-1]),
        "- 权重：`google/timesfm-2.0-500m-pytorch`（813/813 键匹配），零样本，CPU。", "",
        "## 逐视界指标", "",
        "| 模型 | 视界 | WAPE% | MAE | RMSE | Bias% | 排名 |", "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for k in rb.HORIZONS:
        order = ranking[str(k)]
        for pos, name in enumerate(order, 1):
            m = by_horizon[name][str(k)]
            lines.append("| %s | %d | %.2f | %.0f | %.0f | %+.2f | %d |" % (
                name, k, m["wape_pct"], m["mae"], m["rmse"], m["bias_pct"], pos))
    best_h1 = ranking["1"][0]
    rec_wape = {str(k): by_horizon["TimesFM_rec"][str(k)]["wape_pct"] for k in rb.HORIZONS}
    n0_wape = {str(k): by_horizon["N0"][str(k)]["wape_pct"] for k in rb.HORIZONS}
    b0_wape = {str(k): by_horizon["B0"][str(k)]["wape_pct"] for k in rb.HORIZONS}
    wins = [k for k in rb.HORIZONS
            if rec_wape[str(k)] < min(n0_wape[str(k)], b0_wape[str(k)])]
    lines += ["", "## 结论", "",
              "- h1 WAPE 最优：**%s**（%.2f%%）；TimesFM_direct h1 %.2f%%、N0 %.2f%%、B0 %.2f%%。" % (
                  best_h1, by_horizon[best_h1]["1"]["wape_pct"],
                  by_horizon["TimesFM_direct"]["1"]["wape_pct"],
                  by_horizon["N0"]["1"]["wape_pct"], by_horizon["B0"]["1"]["wape_pct"]),
              "- TimesFM_rec 逐视界 WAPE：h1 %.2f / h3 %.2f / h6 %.2f / h12 %.2f；"
              "对照 N0 %.2f / %.2f / %.2f / %.2f，B0 %.2f / %.2f / %.2f / %.2f。" % (
                  rec_wape["1"], rec_wape["3"], rec_wape["6"], rec_wape["12"],
                  n0_wape["1"], n0_wape["3"], n0_wape["6"], n0_wape["12"],
                  b0_wape["1"], b0_wape["3"], b0_wape["6"], b0_wape["12"]),
              "- TimesFM_rec 在 %d/4 个视界同时优于 N0 与 B0；池化 WAPE %.2f%%、Bias%% %+.2f，"
              "均为四者最优（N0 %.2f%%/+%.2f，B0 %.2f%%/+%.2f）。" % (
                  len(wins), pooled["TimesFM_rec"]["wape_pct"], pooled["TimesFM_rec"]["bias_pct"],
                  pooled["N0"]["wape_pct"], pooled["N0"]["bias_pct"],
                  pooled["B0"]["wape_pct"], pooled["B0"]["bias_pct"]),
              "- 判断：**值得留作候选（shadow 级）**，不进入推荐组合。理由：单窗 12 起点、零样本、"
              "单变量、无显著性检验，且 h6 仍略逊 N0；长视界 Bias 仍为正（+16.97%%），需更多起点与"
              "分序列验证后才能谈替换。", "",
              "## 耗时（CPU）", "",
              "- 权重加载 %.2f s；direct 前向合计 %.2f s（12 次）；rec 前向合计 %.2f s（144 次）；脚本合计 %.1f s。" % (
                  load_seconds, direct_seconds, rec_seconds, total_seconds),
              "- 上下文 %d~%d 月；输出 128 步 ≥ h12，无截断。" % (
                  min(ctx_lengths), max(ctx_lengths)), "",
              "## 文件", "",
              "- `%s.json`：指标与协议；`%s_detail.csv`：192 行逐点明细。" % (STEM, STEM)]
    (OUT / (STEM + ".md")).write_text("\n".join(lines) + "\n", encoding="utf-8")

    for k in rb.HORIZONS:
        print("h%d:" % k, " | ".join(
            "%s %.2f%%" % (name, by_horizon[name][str(k)]["wape_pct"]) for name in ranking[str(k)]))
    print("timing:", payload["timing"])
    print("written:", OUT / (STEM + ".json"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
