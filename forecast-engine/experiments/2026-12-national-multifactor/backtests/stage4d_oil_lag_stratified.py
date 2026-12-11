# -*- coding: utf-8 -*-
"""修正轮 Item4：油价分层 + 滞后移动平均重跑。

问题：上一版把油价加在全国合计上，燃油与新能源响应方向相反会互相抵消；
且同期油价含未来信息/即时响应假设过强。
本轮：
- 按能源类型分层（total/ice/bev/phev/hev）各自建模；
- 油价三版喂法：同期（预测期按起点值持平）、滞后 3 月 MA、滞后 6 月 MA；
- 所有版本同起点、同训练起点（2022-01，油价可得区间）、同递归规则，报 WAPE/MAE/RMSE/Bias%。
油价来源：CHRONOS-010 prov_oil_monthly_v2.csv 的 31 省 92# 月均价按省简单平均（2021-01~2026-11，无缺失）。

产出：CHRONOS-016/outputs/corr_item4_oil_lag_stratified_20261211.{json,md}
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage4d_oil_lag_stratified.py
"""
import json
import math
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rolling_backtest as rb  # noqa: E402

OUT = rb.TASK_ROOT / "CHRONOS-016" / "outputs"
OIL = rb.TASK_ROOT / "CHRONOS-010" / "outputs" / "erev_ab" / "prov_oil_monthly_v2.csv"
STEM = "corr_item4_oil_lag_stratified_20261211"
RUN_ID = "corr-item4-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")
FIT_START = "2022-01"
VARIANTS = ["B0_no_oil", "oil_same", "oil_lag3", "oil_lag6"]


def load_oil(months):
    frame = pd.read_csv(OIL, encoding="utf-8-sig")
    national = frame.groupby("ym")["p92"].mean().reindex(months)
    return [float(v) if pd.notna(v) else math.nan for v in national.values]


def oil_feature(oil, pos, origin, mode):
    mode = mode.replace("oil_", "")
    if mode == "same":
        return oil[min(pos, origin)]
    if mode == "lag3":
        idxs = list(range(pos - 5, pos - 2))
    elif mode == "lag6":
        idxs = list(range(pos - 11, pos - 5))
    else:
        return None
    vals = [oil[min(i, origin)] for i in idxs if 0 <= i < len(oil)]
    vals = [v for v in vals if not math.isnan(v)]
    return float(np.mean(vals)) if vals else math.nan


def feature_row(values, pos, months, oil, origin, mode):
    row = rb.feature_vector(values, pos, months)
    if mode != "B0_no_oil":
        row = row + [oil_feature(oil, pos, origin, mode)]
    return row


def fit_model(values, origin, months, oil, mode, fit_start):
    rows, targets = [], []
    for p in range(max(rb.FEATURE_MIN_HIST, fit_start), origin + 1):
        rows.append(feature_row(values, p, months, oil, origin, mode))
        targets.append(float(values[p]))
    model = rb.lgb.LGBMRegressor(**rb.NATIONAL_PARAMS)
    model.fit(np.asarray(rows, dtype=float), np.asarray(targets, dtype=float))
    return model, len(targets)


def predict_model(model, values, origin, max_h, months, oil, mode):
    hist = [float(v) for v in values[:origin + 1]]
    preds = []
    for k in range(1, max_h + 1):
        pos = origin + k
        x = np.asarray([feature_row(hist, pos, months, oil, origin, mode)], dtype=float)
        yhat = max(float(model.predict(x)[0]), 1.0)
        preds.append(yhat)
        hist.append(yhat)
    return preds


def dm_pair(detail, series, mode, horizon=1):
    a = detail[(detail.entity == series) & (detail.model == mode) & (detail.horizon == horizon)]
    b = detail[(detail.entity == series) & (detail.model == "B0_no_oil") & (detail.horizon == horizon)]
    a = a.sort_values("origin")
    b = b.sort_values("origin")
    d = (np.abs(a["error"].to_numpy()) - np.abs(b["error"].to_numpy()))
    n = len(d)
    var = float(d.var(ddof=1))
    hln = (n + 1 - 2 * horizon + horizon * (horizon - 1) / n) / n
    if n < 2 or var <= 0 or hln <= 0:
        return {"dm": None, "p": None, "executable": False}
    dm = float(d.mean()) / np.sqrt(var * hln)
    return {"dm": round(dm, 2), "p": round(float(2 * stats.t.sf(abs(dm), df=n - 1)), 4),
            "executable": True, "n": n}


def yoy_corr(values, months, oil, lag):
    pairs = []
    start = months.index("2022-01")
    for p in range(start, len(months)):
        base = values[p - 12]
        o_idx = p - lag
        if base <= 0 or o_idx - 12 < 0:
            continue
        y = values[p] / base - 1.0
        o = oil[o_idx] / oil[o_idx - 12] - 1.0 if oil[o_idx] > 0 and oil[o_idx - 12] > 0 else None
        if o is not None and not math.isnan(o):
            pairs.append((y, o))
    if len(pairs) < 6:
        return None
    arr = np.asarray(pairs, dtype=float)
    return {"n": int(len(arr)), "r": round(float(np.corrcoef(arr[:, 0], arr[:, 1])[0, 1]), 3)}


def main():
    df, months, path = rb.load_national()
    oil = load_oil(months)
    max_h = max(rb.HORIZONS)
    origins = rb.choose_origins(len(months), max_h, rb.N_ORIGINS, rb.MIN_TRAIN_MONTHS)
    fit_start = months.index(FIT_START)

    records = []
    for series in rb.SERIES:
        values = [float(v) for v in df[series]]
        for mode in VARIANTS:
            for o in origins:
                model, n_rows = fit_model(values, o, months, oil, mode, fit_start)
                preds = predict_model(model, values, o, max_h, months, oil, mode)
                for k in rb.HORIZONS:
                    actual = float(values[o + k])
                    pred = preds[k - 1]
                    records.append({
                        "run_id": RUN_ID, "scope": "national", "entity": series,
                        "model": mode, "origin": months[o], "target_ym": months[o + k],
                        "horizon": k, "actual": actual, "prediction": pred,
                        "error": pred - actual, "abs_error": abs(pred - actual),
                        "sq_error": (pred - actual) ** 2, "train_rows": n_rows,
                    })
    detail = pd.DataFrame(records)

    metrics = {}
    for series in rb.SERIES:
        metrics[series] = {}
        for mode in VARIANTS:
            metrics[series][mode] = {}
            sub = detail[(detail.entity == series) & (detail.model == mode)]
            for h in rb.HORIZONS:
                metrics[series][mode][str(h)] = rb.metric_block(sub[sub.horizon == h])
            metrics[series][mode]["pooled"] = rb.metric_block(sub)

    correlations = {}
    for series in rb.SERIES:
        values = [float(v) for v in df[series]]
        correlations[series] = {str(lag): yoy_corr(values, months, oil, lag) for lag in (0, 3, 6)}

    significance = {s: {m: dm_pair(detail, s, m, 1) for m in VARIANTS[1:]} for s in rb.SERIES}

    def best(series, h):
        rows = [(m, metrics[series][m][h]["wape_pct"]) for m in VARIANTS]
        return min(rows, key=lambda x: x[1])

    payload = {
        "run_id": RUN_ID,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "git_commit": rb.git_commit(),
        "task": "CHRONOS-016",
        "stage": "修正轮 Item4：油价分层与滞后移动平均",
        "protocol": {
            "evaluation": "rolling_origin_time_series", "random_split": False,
            "horizons": list(rb.HORIZONS), "origins": len(origins),
            "origin_months": [months[o] for o in origins],
            "train_start": FIT_START,
            "train_rule": "每起点从 %s 起到起点止；所有版本同一训练区间" % FIT_START,
            "oil_alignment": "同期=目标月油价（超过起点按起点值持平，无未来信息）；"
                             "lag3=目标月前 3~5 月 MA；lag6=目标月前 6~11 月 MA；"
                             "所有索引超过起点的截断到起点",
            "recursive": "h>1 递归，步内只用已预测值与起点已知油价",
        },
        "data": {
            "sales": "forecast-engine/data/retail_monthly.csv（179 月）",
            "oil": str(OIL.relative_to(rb.PROJECT_ROOT)),
            "oil_definition": "31 省 92# 月均价按省简单平均（元/升），2021-01~2026-11，无缺失",
            "oil_sha256": rb.sha256_of(OIL),
            "sales_sha256": rb.sha256_of(path),
        },
        "features": {"base": rb.FEATURE_NAMES,
                     "oil_variants": {"oil_same": "oil[t]（超过起点取起点值）",
                                      "oil_lag3": "mean(oil[t-5..t-3])",
                                      "oil_lag6": "mean(oil[t-11..t-6])"}},
        "metrics": metrics,
        "significance_h1_vs_B0": significance,
        "descriptive_correlation": correlations,
        "best_variant_by_series_h1": {s: best(s, "1") for s in rb.SERIES},
    }

    OUT.mkdir(parents=True, exist_ok=True)
    detail.to_csv(OUT / (STEM + "_detail.csv"), index=False, encoding="utf-8-sig")
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    lines = ["# Item4：油价分层与滞后移动平均（同期 / lag3 / lag6）", "",
             "- run_id `%s`；n=%d 起点（%s~%s），h=1/3/6/12；训练起点 %s；油价=31 省 92# 均价。"
             % (RUN_ID, len(origins), months[origins[0]], months[origins[-1]], FIT_START),
             "- 同期版超过起点的油价按起点值持平，lag3/lag6 索引截断到起点，均无未来信息。",
             "", "## h=1 分层结果（WAPE%，括号为相对 B0 的 pp 差）", "",
             "| 序列 | B0 无油 | 同期 | lag3 | lag6 |", "|---|---:|---:|---:|---:|"]
    for series in rb.SERIES:
        base = metrics[series]["B0_no_oil"]["1"]["wape_pct"]
        cells = []
        for mode in VARIANTS[1:]:
            v = metrics[series][mode]["1"]["wape_pct"]
            cells.append("%.2f (%+.2f)" % (v, v - base))
        lines.append("| %s | %.2f | %s |" % (series, base, " | ".join(cells)))
    lines += ["", "## 池化结果（h1/3/6/12 合并，WAPE%）", "",
              "| 序列 | B0 无油 | 同期 | lag3 | lag6 |", "|---|---:|---:|---:|---:|"]
    for series in rb.SERIES:
        base = metrics[series]["B0_no_oil"]["pooled"]["wape_pct"]
        cells = ["%.2f (%+.2f)" % (metrics[series][m]["pooled"]["wape_pct"],
                                   metrics[series][m]["pooled"]["wape_pct"] - base)
                 for m in VARIANTS[1:]]
        lines.append("| %s | %.2f | %s |" % (series, base, " | ".join(cells)))
    lines += ["", "## 描述性方向（销量同比 vs 油价同比，2022-01 起）", "",
              "| 序列 | lag0 r | lag3 r | lag6 r |", "|---|---:|---:|---:|"]
    for series in rb.SERIES:
        c = correlations[series]
        lines.append("| %s | %s | %s | %s |" % (
            series, c["0"]["r"] if c["0"] else "—",
            c["3"]["r"] if c["3"] else "—", c["6"]["r"] if c["6"] else "—"))
    lines += ["", "## h=1 相对 B0 的 DM 检验（d=|err_oil|-|err_B0|）", "",
              "| 序列 | 同期 DM/p | lag3 DM/p | lag6 DM/p |", "|---|---:|---:|---:|"]
    for series in rb.SERIES:
        cells = []
        for mode in VARIANTS[1:]:
            v = significance[series][mode]
            cells.append("—" if v.get("dm") is None else "%.2f / %s" % (v["dm"], v["p"]))
        lines.append("| %s | %s |" % (series, " | ".join(cells)))
    lines += ["", "## 结论", "",
              "- 油价按能源类型分层后，不再被全国合计掩盖；各序列最优喂法见上表，"
              "若三版都未稳定优于 B0，则油价仍只作解释变量。",
              "- lag3/lag6 比同期更符合“滞后响应”假设，且不引入预测期未来油价；"
              "同期版本质是上限参照。",
              "- 相关性符号只作方向检查，不是因果证据。"]
    (OUT / (STEM + ".md")).write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({"best_h1": payload["best_variant_by_series_h1"],
                      "h1": {s: {m: metrics[s][m]["1"]["wape_pct"] for m in VARIANTS}
                             for s in rb.SERIES}}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
