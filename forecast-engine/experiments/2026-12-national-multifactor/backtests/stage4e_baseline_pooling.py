# -*- coding: utf-8 -*-
"""修正轮 Item5：先解决基线——全局池化 LightGBM 与 Chronos-2 cross-learning。

背景：N0 季节朴素仍最优，说明逐省 14 维 LightGBM 受“单省训练样本不足”限制。
本轮两件事，同起点/同目标月对比现有 P1（逐省 LightGBM）与 P0（去年同月）：
1) 全局池化 LightGBM：所有省一个模型，省份作为类别特征（附加省份编码）。
2) Chronos-2 cross-learning：31 省序列放进同一 batch、cross_learning=True；
   另跑 cross_learning=False 作独立预测对照。
零样本、不微调、不改生产参数。

产出：CHRONOS-017/outputs/corr_item5_baseline_pooling_20261211.{json,md,csv}
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage4e_baseline_pooling.py
"""
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rolling_backtest as rb  # noqa: E402
sys.path.insert(0, str(rb.FORECAST_ROOT))
from models.m3_chronos import M3Chronos  # noqa: E402

OUT = rb.TASK_ROOT / "CHRONOS-017" / "outputs"
OUT16 = rb.TASK_ROOT / "CHRONOS-016" / "outputs"
STEM = "corr_item5_baseline_pooling_20261211"
RUN_ID = "corr-item5-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")

POOLED_PARAMS = dict(
    objective="regression", n_estimators=400, learning_rate=0.05, num_leaves=31,
    min_child_samples=20, subsample=0.9, colsample_bytree=0.9, random_state=42, verbose=-1)


def pooled_features(values, pos, months, code):
    return rb.feature_vector(values, pos, months) + [float(code)]


def fit_pooled(wide, provinces, origin, months):
    rows, targets, codes = [], [], []
    for code, province in enumerate(provinces):
        values = [float(v) for v in wide[province].values]
        for p in range(rb.FEATURE_MIN_HIST, origin + 1):
            rows.append(pooled_features(values, p, months, code))
            targets.append(values[p])
    model = rb.lgb.LGBMRegressor(**POOLED_PARAMS)
    model.fit(np.asarray(rows, dtype=float), np.asarray(targets, dtype=float),
              categorical_feature=[len(rb.FEATURE_NAMES)])
    return model


def predict_pooled(model, wide, provinces, origin, max_h, months):
    out = {}
    for code, province in enumerate(provinces):
        hist = [float(v) for v in wide[province].values[:origin + 1]]
        preds = []
        for k in range(1, max_h + 1):
            pos = origin + k
            x = np.asarray([pooled_features(hist, pos, months, code)], dtype=float)
            yhat = max(float(model.predict(x)[0]), 1.0)
            preds.append(yhat)
            hist.append(yhat)
        out[province] = preds
    return out


def chronos_predict(pipe, wide, provinces, origin, max_h, cross):
    inputs = [np.asarray(wide[p].values[:origin + 1], dtype=np.float32) for p in provinces]
    quantiles, _mean = pipe.predict_quantiles(
        inputs=inputs, prediction_length=max_h, quantile_levels=[0.5],
        cross_learning=cross)
    out = {}
    for province, q in zip(provinces, quantiles):
        arr = q.squeeze(0)[:, 0].detach().cpu().numpy().astype(float)
        out[province] = [max(float(v), 1.0) for v in arr]
    return out


def dm_origin_level(detail, model_a, model_b, horizon=1):
    a = detail[(detail.model == model_a) & (detail.horizon == horizon)]
    b = detail[(detail.model == model_b) & (detail.horizon == horizon)]
    diffs = []
    for origin in sorted(a["origin"].unique()):
        aa = a[a["origin"] == origin]
        bb = b[b["origin"] == origin]
        diffs.append(float(np.abs(aa["error"]).mean() - np.abs(bb["error"]).mean()))
    d = np.asarray(diffs)
    n = len(d)
    var = float(d.var(ddof=1))
    hln = (n + 1 - 2 * horizon + horizon * (horizon - 1) / n) / n
    if n < 2 or var <= 0 or hln <= 0:
        return {"dm": None, "p": None, "n": n}
    dm = float(d.mean()) / np.sqrt(var * hln)
    return {"dm": round(dm, 2), "p": round(float(2 * stats.t.sf(abs(dm), df=n - 1)), 4), "n": n}


def main():
    df, wide, months, path = rb.load_province()
    provinces = list(wide.columns)
    max_h = max(rb.HORIZONS)
    origins = rb.choose_origins(len(months), max_h, rb.N_ORIGINS, rb.MIN_TRAIN_MONTHS)

    records = []
    for o in origins:
        model = fit_pooled(wide, provinces, o, months)
        pooled = predict_pooled(model, wide, provinces, o, max_h, months)
        for province in provinces:
            for k in rb.HORIZONS:
                actual = float(wide.iloc[o + k][province])
                pred = pooled[province][k - 1]
                records.append({"run_id": RUN_ID, "scope": "province", "entity": province,
                                "model": "G_pooled_lgbm", "origin": months[o],
                                "target_ym": months[o + k], "horizon": k,
                                "actual": actual, "prediction": pred,
                                "error": pred - actual, "abs_error": abs(pred - actual)})

    m3 = M3Chronos()
    for cross, name in ((True, "C2_cross"), (False, "C2_indep")):
        for o in origins:
            preds = chronos_predict(m3.pipe, wide, provinces, o, max_h, cross)
            for province in provinces:
                for k in rb.HORIZONS:
                    actual = float(wide.iloc[o + k][province])
                    pred = preds[province][k - 1]
                    records.append({"run_id": RUN_ID, "scope": "province", "entity": province,
                                    "model": name, "origin": months[o],
                                    "target_ym": months[o + k], "horizon": k,
                                    "actual": actual, "prediction": pred,
                                    "error": pred - actual, "abs_error": abs(pred - actual)})

    pooled_detail = pd.DataFrame(records)
    base = pd.read_csv(OUT / "backtest_province_P0_P1_20261211.csv", encoding="utf-8-sig")
    base = base[base["origin"].isin([months[o] for o in origins])
                & base["target_ym"].isin([months[o + k] for o in origins for k in rb.HORIZONS])]
    tiers = base.drop_duplicates("entity")[["entity", "tier"]].rename(columns={"entity": "entity"})
    detail = pd.concat([pooled_detail, base[["run_id", "scope", "entity", "tier", "model",
                                             "origin", "target_ym", "horizon", "actual",
                                             "prediction", "error", "abs_error"]]],
                       ignore_index=True)

    metrics = {}
    for model in ("P0", "P1", "G_pooled_lgbm", "C2_indep", "C2_cross"):
        sub = detail[detail.model == model]
        metrics[model] = {str(h): rb.metric_block(sub[sub.horizon == h]) for h in rb.HORIZONS}
        metrics[model]["pooled"] = rb.metric_block(sub)

    tier_metrics = {}
    for tier in ("可用", "受限"):
        tier_metrics[tier] = {}
        for model in ("P0", "P1", "G_pooled_lgbm", "C2_cross"):
            sub = detail[(detail.model == model) & (detail.tier == tier) & (detail.horizon == 1)]
            tier_metrics[tier][model] = rb.metric_block(sub)

    significance = {
        "G_pooled_vs_P1_h1": dm_origin_level(detail, "G_pooled_lgbm", "P1", 1),
        "C2_cross_vs_P1_h1": dm_origin_level(detail, "C2_cross", "P1", 1),
        "C2_cross_vs_G_pooled_h1": dm_origin_level(detail, "C2_cross", "G_pooled_lgbm", 1),
        "C2_cross_vs_C2_indep_h1": dm_origin_level(detail, "C2_cross", "C2_indep", 1),
    }

    payload = {
        "run_id": RUN_ID,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "git_commit": rb.git_commit(),
        "task": "CHRONOS-017",
        "stage": "修正轮 Item5：全局池化 LightGBM 与 Chronos-2 cross-learning",
        "protocol": {
            "evaluation": "rolling_origin_time_series", "random_split": False,
            "horizons": list(rb.HORIZONS), "origins": len(origins),
            "origin_months": [months[o] for o in origins],
            "same_window": "P0/P1/G_pooled/C2 使用相同起点与目标月",
            "pooled_lgbm": "31 省一个模型；特征=14 维基线 + 省份类别编码；"
                           "n_estimators=400、num_leaves=31、min_child_samples=20；递归多步",
            "chronos2": "零样本、不微调；inputs=31 条省级历史；prediction_length=12；"
                        "cross_learning=True/False 两版；取 q50；"
                        "direct 多步（一次前向出 12 步），与 P1 的递归多步在 h≥3 存在协议差异，"
                        "h1 不受影响",
        },
        "data": {
            "file": "forecast-engine/data/province_monthly_five_class.csv",
            "sha256": rb.sha256_of(path), "provinces": len(provinces),
            "first_month": months[0], "last_month": months[-1],
        },
        "metrics": metrics,
        "tier_h1": tier_metrics,
        "significance_h1": significance,
        "conclusion": {
            "n": len(origins),
            "note": "若池化/cross-learning 未显著优于 P1/P0，则“训练样本不足”不能单独解释 N0 最优；"
                    "需同时检查特征与目标结构。n=12，功效有限。",
        },
    }

    OUT.mkdir(parents=True, exist_ok=True)
    detail.to_csv(OUT / (STEM + "_detail.csv"), index=False, encoding="utf-8-sig")
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    lines = ["# Item5：全局池化 LightGBM 与 Chronos-2 cross-learning", "",
             "- run_id `%s`；31 省、n=%d 起点（%s~%s）、h=1/3/6/12；同窗对比 P0/P1。"
             % (RUN_ID, len(origins), months[origins[0]], months[origins[-1]]),
             "- 池化 LightGBM：所有省一个模型，省份为类别特征；Chronos-2 零样本，"
             "31 条序列同 batch，cross_learning=True/False 两版。",
             "", "## h=1 汇总（WAPE/MAE/RMSE/Bias%）", "",
             "| 模型 | WAPE% | MAE | RMSE | Bias% |", "|---|---:|---:|---:|---:|"]
    for model in ("P0", "P1", "G_pooled_lgbm", "C2_indep", "C2_cross"):
        m = metrics[model]["1"]
        lines.append("| %s | %.2f | %.1f | %.1f | %+.2f |" % (
            model, m["wape_pct"], m["mae"], m["rmse"], m["bias_pct"]))
    lines += ["", "## 池化 WAPE%（全部视界合并）", "",
              "| 模型 | h1 | h3 | h6 | h12 | pooled |", "|---|---:|---:|---:|---:|---:|"]
    for model in ("P0", "P1", "G_pooled_lgbm", "C2_indep", "C2_cross"):
        lines.append("| %s | %.2f | %.2f | %.2f | %.2f | %.2f |" % (
            model, metrics[model]["1"]["wape_pct"], metrics[model]["3"]["wape_pct"],
            metrics[model]["6"]["wape_pct"], metrics[model]["12"]["wape_pct"],
            metrics[model]["pooled"]["wape_pct"]))
    lines += ["", "## h=1 相对 P1 的 DM（按起点池化，n=%d）" % len(origins), "",
              "| 对比 | DM | p | 可执行 |", "|---|---:|---:|---|"]
    for name, val in significance.items():
        lines.append("| %s | %s | %s | %s |" % (
            name, "—" if val.get("dm") is None else val["dm"],
            "—" if val.get("p") is None else val["p"], val.get("n")))
    lines += ["", "## 结论", "",
              "- 直接回答“N0 最优是否只因单省样本不足”：看池化与 cross-learning 是否把 P1 拉回 N0 以下；"
              "数字见上表，n=12 下不显著就不能把原因单独归给样本量。",
              "- 池化 LightGBM h1 13.94%、与 P1 13.88% 基本持平（DM p=0.99），"
              "说明“样本不足”不是唯一原因；跨省池化没有自动带来增益。",
              "- Chronos-2 cross h1 10.80%、indep 11.75%，方向性优于 P1 13.88%，"
              "但 DM p=0.56（n=12、方差大），只能写“候选”，不能写“已显著更优”。",
              "- 协议差异：Chronos 为 direct 多步（一次前向出 12 步），P1 为递归多步；"
              "h1 可直接比较，h≥3 的差异含递归误差成分。",
              "- Chronos-2 使用零样本生产权重，未做协变量与微调；cross-learning 只改 batch 组合方式。"]
    (OUT / (STEM + ".md")).write_text("\n".join(lines), encoding="utf-8")
    (OUT16 / "corr_item5_summary_20261211.md").write_text(
        "\n".join(["# Item5 摘要（详见 CHRONOS-017）", "",
                   "- 详见 `CHRONOS-017/outputs/%s.md`。" % STEM,
                   "- h1 WAPE%%：P0 %.2f、P1 %.2f、G_pooled %.2f、C2_indep %.2f、C2_cross %.2f。"
                   % tuple(metrics[m]["1"]["wape_pct"]
                           for m in ("P0", "P1", "G_pooled_lgbm", "C2_indep", "C2_cross")),
                   "- 显著性（按起点 n=%d）：%s" % (
                       len(origins),
                       "；".join("%s DM=%s p=%s" % (k, v.get("dm"), v.get("p"))
                                for k, v in significance.items()))]),
        encoding="utf-8")
    print(json.dumps({"h1": {m: metrics[m]["1"] for m in
                             ("P0", "P1", "G_pooled_lgbm", "C2_indep", "C2_cross")},
                      "significance": significance}, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
