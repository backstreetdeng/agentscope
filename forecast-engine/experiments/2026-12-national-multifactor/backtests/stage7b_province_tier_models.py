# -*- coding: utf-8 -*-
"""CHRONOS-017 省级分层提准确率实验（只读，不接生产）。

在 stage7a 的 24 起点同窗基线上追加：
1) 小/中/大省分档全局池化 LightGBM（省份为类别特征 + 四类能源份额特征）；
2) 大省 A 份额时变：近 3/6 月与 6 月线性加权（A 固定 12 月为基线）；
3) Chronos-2 cross-learning 多省同 group 对照：
   C2_cross_all（31 省同 batch）、C2_cross_tier（按规模档分批）、
   C2_cross_usable（仅可用 27 省）、C2_indep_all（不跨学习，对照）。
所有模型与 stage7a 同起点、同目标月；报 WAPE/MAE/RMSE/Bias、起点 DM 与胜率。

运行（forecast-engine 目录）：
  ../Scripts/python.exe -B experiments/2026-12-national-multifactor/backtests/stage7b_province_tier_models.py
"""
import json
import math
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

SCRIPT = Path(__file__).resolve()
sys.path.insert(0, str(SCRIPT.parent))
import rolling_backtest as rb  # noqa: E402
sys.path.insert(0, str(rb.FORECAST_ROOT))
from models.m3_chronos import M3Chronos  # noqa: E402

import lightgbm as lgb  # noqa: E402

OUT = rb.TASK_ROOT / "CHRONOS-017" / "outputs"
TIER_STEM = "province_tier_20261213"
BASE_STEM = "province_tier_baseline_20261213"
STEM = "province_tier_accuracy_20261213"
RUN_ID = "bt-prov-tier-models-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")

HORIZONS = list(rb.HORIZONS)
MAX_H = max(HORIZONS)
N_ORIGINS = 24

TIER_PARAMS = dict(
    objective="regression", n_estimators=300, learning_rate=0.05, num_leaves=15,
    min_child_samples=8, subsample=0.9, colsample_bytree=0.9, random_state=42, verbose=-1)
EXTRA_NAMES = ["share_ice", "share_bev", "share_hev", "share_phev",
               "nev_share", "nev_delta6"]
MODELS = ["P0", "P1", "A_share", "A_tv3", "A_tv6", "A_lin6", "A_oracle",
          "G_pool_tier", "C2_cross_all", "C2_cross_tier", "C2_cross_usable", "C2_indep_all"]
TIER_MODELS = ["P0", "P1", "A_share", "A_tv3", "A_tv6", "A_lin6", "A_oracle",
               "G_pool_tier", "C2_cross_all", "C2_cross_tier", "C2_indep_all"]


def share_arrays(class_wide, wide):
    provinces = list(wide.columns)
    total = wide.to_numpy(dtype=float)
    total_cum = np.concatenate([[0.0], np.cumsum(total.sum(axis=1))])
    out = {}
    for column, _ in [("ice", ""), ("bev", ""), ("hev", ""), ("phev_incl_erev", "")]:
        out[column] = {}
        for p in provinces:
            arr = class_wide[column][p].to_numpy(dtype=float)
            out[column][p] = np.concatenate([[0.0], np.cumsum(arr)])
    return out, total_cum


def shares_at(cum_class, cum_total, province, end, window=12):
    """截至 end（含）的最近 window 个月四类份额 + NEV 份额。"""
    lo = max(0, end - window + 1)
    total = float(cum_total[end + 1] - cum_total[lo])
    if total <= 0:
        return [0.0] * 5
    shares = []
    for column in ("ice", "bev", "hev", "phev_incl_erev"):
        shares.append(float(cum_class[column][province][end + 1]
                            - cum_class[column][province][lo]) / total)
    nev = shares[1] + shares[2] + shares[3]
    return shares + [nev]


def extras_from_shares(share5, nev_prev6):
    return share5 + [float(share5[4] - nev_prev6)]


def pooled_features(values, pos, months, code, extras):
    return rb.feature_vector(values, pos, months) + [float(code)] + [float(x) for x in extras]


def fit_pooled_tier(wide, cum_class, cum_total, members, origin, months):
    rows, targets = [], []
    for code, province in enumerate(members):
        values = [float(v) for v in wide[province].to_numpy()]
        for p in range(rb.FEATURE_MIN_HIST, origin + 1):
            end = p - 1
            share5 = shares_at(cum_class, cum_total, province, end)
            nev_prev = shares_at(cum_class, cum_total, province, max(0, end - 6))[4] if end >= 0 else 0.0
            extras = extras_from_shares(share5, nev_prev)
            rows.append(pooled_features(values, p, months, code, extras))
            targets.append(values[p])
    model = lgb.LGBMRegressor(**TIER_PARAMS)
    model.fit(np.asarray(rows, dtype=float), np.asarray(targets, dtype=float),
              categorical_feature=[len(rb.FEATURE_NAMES)])
    return model


def predict_pooled_tier(model, wide, cum_class, cum_total, province, code,
                        origin, months):
    hist = [float(v) for v in wide[province].to_numpy()[:origin + 1]]
    share5 = shares_at(cum_class, cum_total, province, origin)
    nev_prev = shares_at(cum_class, cum_total, province, max(0, origin - 6))[4]
    extras = extras_from_shares(share5, nev_prev)
    preds = []
    for k in range(1, MAX_H + 1):
        pos = origin + k
        x = np.asarray([pooled_features(hist, pos, months, code, extras)], dtype=float)
        yhat = max(float(model.predict(x)[0]), 1.0)
        preds.append(yhat)
        hist.append(yhat)
    return preds


def chronos_batch(pipe, wide, provinces, origin, cross):
    inputs = [np.asarray(wide[p].to_numpy(dtype=float)[:origin + 1], dtype=np.float32)
              for p in provinces]
    quantiles, _mean = pipe.predict_quantiles(
        inputs=inputs, prediction_length=MAX_H, quantile_levels=[0.5],
        cross_learning=cross)
    out = {}
    for province, q in zip(provinces, quantiles):
        arr = q.squeeze(0)[:, 0].detach().cpu().numpy().astype(float)
        out[province] = [max(float(v), 1.0) for v in arr]
    return out


def add_records(records, model, origin_ym, target_ym, horizon, actual, pred,
                province, tier, scale):
    pred = max(float(pred), 1.0)
    records.append({
        "run_id": RUN_ID, "scope": "province", "entity": province,
        "tier": tier, "scale_group": scale, "model": model,
        "origin": origin_ym, "target_ym": target_ym, "horizon": horizon,
        "actual": actual, "prediction": pred, "error": pred - actual,
        "abs_error": abs(pred - actual), "sq_error": (pred - actual) ** 2,
    })


def summarize(detail, provinces, models):
    out = {}
    for model in models:
        out[model] = {}
        for h in HORIZONS:
            sub = detail[(detail.model == model) & (detail.horizon == h)
                         & (detail.entity.isin(provinces))]
            out[model][str(h)] = rb.metric_block(sub) if len(sub) else None
    return out


def origin_abs(detail, provinces, model, horizon):
    sub = detail[(detail.model == model) & (detail.horizon == horizon)
                 & (detail.entity.isin(provinces))]
    return {origin: float(g["abs_error"].mean()) for origin, g in sub.groupby("origin")}


def origin_wape(detail, provinces, model, horizon):
    sub = detail[(detail.model == model) & (detail.horizon == horizon)
                 & (detail.entity.isin(provinces))]
    out = {}
    for origin, g in sub.groupby("origin"):
        denom = float(g["actual"].abs().sum())
        out[origin] = 100.0 * float(g["abs_error"].sum()) / denom if denom > 0 else None
    return out


def dm_origin(detail, provinces, model_a, model_b, horizon):
    a = origin_abs(detail, provinces, model_a, horizon)
    b = origin_abs(detail, provinces, model_b, horizon)
    origins = sorted(set(a) & set(b))
    diffs = np.asarray([a[o] - b[o] for o in origins], dtype=float)
    n = len(diffs)
    var = float(diffs.var(ddof=1)) if n >= 2 else 0.0
    hln = (n + 1 - 2 * horizon + horizon * (horizon - 1) / n) / n if n > 0 else 0.0
    if n < 2 or var <= 0 or hln <= 0:
        return {"dm": None, "p": None, "n": n}
    dm = float(diffs.mean()) / math.sqrt(var * hln)
    return {"dm": round(dm, 2), "p": round(float(2 * stats.t.sf(abs(dm), df=n - 1)), 4),
            "n": n, "mean_diff": round(float(diffs.mean()), 1)}


def win_stats(detail, provinces, model_a, model_b, horizon, window=6):
    wa = origin_wape(detail, provinces, model_a, horizon)
    wb = origin_wape(detail, provinces, model_b, horizon)
    origins = [o for o in sorted(set(wa) & set(wb)) if wa[o] is not None and wb[o] is not None]
    wins = sum(1 for o in origins if wa[o] < wb[o])
    windows = [origins[i:i + window] for i in range(0, max(0, len(origins) - window + 1))]
    win_windows = sum(1 for w in windows
                      if sum(wa[o] for o in w) / len(w) < sum(wb[o] for o in w) / len(w))
    return {
        "n_origins": len(origins),
        "win_rate": round(wins / len(origins), 3) if origins else None,
        "window_win_rate": round(win_windows / len(windows), 3) if windows else None,
        "windows": len(windows),
    }


def acceptance(value):
    return round(math.ceil(value * 2.0) / 2.0, 1)


def main():
    df, wide, months, path = rb.load_province()
    class_wide = {}
    for column in ("ice", "bev", "hev", "phev_incl_erev"):
        class_wide[column] = (df.pivot(index="ym", columns="province", values=column)
                              .sort_index().reindex(months))
    tier_table = pd.read_csv(OUT / (TIER_STEM + ".csv"), encoding="utf-8-sig")
    tier_map = {str(r["省份"]): r for _, r in tier_table.iterrows()}
    provinces = list(wide.columns)
    usable = [p for p in provinces if tier_map[p]["数据判定"] == "可用"]
    restricted = [p for p in provinces if tier_map[p]["数据判定"] == "受限"]
    groups = {g: [p for p in usable if tier_map[p]["规模档"] == g] for g in ("大", "中", "小")}
    origins = rb.choose_origins(len(months), MAX_H, N_ORIGINS, rb.MIN_TRAIN_MONTHS)

    base = pd.read_csv(OUT / (BASE_STEM + "_detail.csv"), encoding="utf-8-sig")
    base = base[base["model"].isin(["P0", "P1", "A_share", "A_tv3", "A_tv6", "A_lin6", "A_oracle"])]
    records = []

    # 1) 分档池化 LightGBM
    cum_class, cum_total = share_arrays(class_wide, wide)
    pooled_preds = {g: {} for g in groups}
    for group, members in groups.items():
        for o in origins:
            model = fit_pooled_tier(wide, cum_class, cum_total, members, o, months)
            for code, province in enumerate(members):
                pooled_preds[group][(province, months[o])] = predict_pooled_tier(
                    model, wide, cum_class, cum_total, province, code, o, months)
    for group, members in groups.items():
        for province in members:
            for o in origins:
                for k in HORIZONS:
                    add_records(records, "G_pool_tier", months[o], months[o + k], k,
                                float(wide.iloc[o + k][province]),
                                pooled_preds[group][(province, months[o])][k - 1],
                                province, tier_map[province]["数据判定"], group)

    # 2) Chronos-2 cross-learning 对照
    pipe = M3Chronos().pipe
    chronos = {"C2_cross_all": {}, "C2_cross_tier": {}, "C2_cross_usable": {},
               "C2_indep_all": {}}
    for o in origins:
        chronos["C2_cross_all"][months[o]] = chronos_batch(pipe, wide, provinces, o, True)
        chronos["C2_indep_all"][months[o]] = chronos_batch(pipe, wide, provinces, o, False)
        chronos["C2_cross_usable"][months[o]] = chronos_batch(pipe, wide, usable, o, True)
        tier_preds = {}
        for group, members in groups.items():
            tier_preds.update(chronos_batch(pipe, wide, members, o, True))
        # 受限省不参与分组交叉学习，用全量 cross 结果补位，仅作对照
        for province in restricted:
            tier_preds[province] = chronos["C2_cross_all"][months[o]][province]
        chronos["C2_cross_tier"][months[o]] = tier_preds
    for name in chronos:
        for o in origins:
            for province in chronos[name][months[o]]:
                for k in HORIZONS:
                    add_records(records, name, months[o], months[o + k], k,
                                float(wide.iloc[o + k][province]),
                                chronos[name][months[o]][province][k - 1], province,
                                tier_map[province]["数据判定"], tier_map[province]["规模档"])

    new_detail = pd.DataFrame(records)
    detail = pd.concat([base, new_detail], ignore_index=True)

    metrics = {
        "overall_usable": summarize(detail[detail.entity.isin(usable)], usable, MODELS),
        "scale": {g: summarize(detail, members, TIER_MODELS) for g, members in groups.items()},
        "restricted": summarize(detail, restricted, TIER_MODELS),
    }

    # 3) 显著性：起点 DM + 胜率
    pairs = []
    for g in ("大", "中", "小"):
        members = groups[g]
        pairs += [("G_pool_tier", "P1", g, members),
                  ("G_pool_tier", "A_share", g, members),
                  ("C2_cross_tier", "A_share", g, members),
                  ("C2_cross_tier", "P1", g, members),
                  ("C2_cross_all", "A_share", g, members)]
    pairs += [("A_tv3", "A_share", "大", groups["大"]),
              ("A_tv6", "A_share", "大", groups["大"]),
              ("A_lin6", "A_share", "大", groups["大"]),
              ("C2_cross_all", "C2_cross_tier", "大", groups["大"]),
              ("C2_cross_usable", "C2_cross_all", "可用27", usable)]
    significance = []
    for a, b, label, members in pairs:
        for h in HORIZONS:
            entry = {"group": label, "model_a": a, "model_b": b, "horizon": h}
            entry.update(dm_origin(detail, members, a, b, h))
            entry.update(win_stats(detail, members, a, b, h))
            significance.append(entry)

    # 4) 每层最优部署模型与 10% 可达性
    deployable = ["P0", "P1", "A_share", "A_tv3", "A_tv6", "A_lin6",
                  "G_pool_tier", "C2_cross_all", "C2_cross_tier"]

    def reach_label(value, oracle):
        if value <= 10.0:
            return "已进入"
        if oracle <= 10.0:
            return "仅 oracle 可达"
        if oracle > value:
            return "未进入；oracle 反而更差（%.2f%%），全国锚噪声为主" % oracle
        return "不可达（oracle 下界 %.2f%%）" % oracle

    best = {}
    for g, members in groups.items():
        best[g] = {}
        for h in HORIZONS:
            candidates = [(m, metrics["scale"][g][m][str(h)]["wape_pct"])
                          for m in deployable if metrics["scale"][g][m][str(h)]]
            model_name, value = min(candidates, key=lambda x: x[1])
            oracle = metrics["scale"][g]["A_oracle"][str(h)]["wape_pct"]
            best[g][str(h)] = {
                "model": model_name, "wape_pct": value,
                "acceptance_line_pct": acceptance(value),
                "oracle_lower_bound_pct": oracle,
                "reach_10pct": reach_label(value, oracle),
            }
    best["受限"] = {}
    for h in HORIZONS:
        candidates = [(m, metrics["restricted"][m][str(h)]["wape_pct"])
                      for m in deployable if metrics["restricted"][m][str(h)]]
        model_name, value = min(candidates, key=lambda x: x[1])
        oracle = metrics["restricted"]["A_oracle"][str(h)]["wape_pct"]
        best["受限"][str(h)] = {
            "model": model_name, "wape_pct": value,
            "acceptance_line_pct": acceptance(value),
            "oracle_lower_bound_pct": oracle,
            "reach_10pct": reach_label(value, oracle),
        }

    payload = {
        "run_id": RUN_ID,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "git_commit": rb.git_commit(),
        "task": "CHRONOS-017",
        "stage": "省级分层提准确率：分档池化 / 份额时变 / Chronos 同 group（只读）",
        "protocol": {
            "evaluation": "rolling_origin_time_series", "random_split": False,
            "horizons": HORIZONS, "origins": len(origins),
            "origin_months": [months[o] for o in origins],
            "same_window": "全部模型同起点、同目标月",
            "pooled_tier": "每个规模档一个全局 LightGBM；省编码为类别特征，另加四类份额、NEV 份额与 6 月变化；"
                           "训练时份额截至目标月前一月，预测时冻结在起点；递归多步",
            "chronos": "Chronos-2 零样本、取 q50、direct 多步；cross_learning=True/False；"
                       "C2_cross_tier 按规模档分批，受限省用全量 cross 补位（仅对照）；"
                       "h>=3 与递归模型存在协议差异",
            "dm": "起点级 DM（HLN 修正），n=24；同时报逐起点胜率与 6 起点窗胜率",
        },
        "data": {
            "province_file": "forecast-engine/data/province_monthly_five_class.csv",
            "sha256": rb.sha256_of(path), "provinces": len(provinces),
            "first_month": months[0], "last_month": months[-1],
        },
        "tier_counts": {g: len(m) for g, m in groups.items()},
        "metrics": metrics,
        "significance": significance,
        "best_per_tier": best,
        "files": {
            "detail_csv": str(OUT / (STEM + "_detail.csv")),
            "metrics_csv": str(OUT / (STEM + "_metrics.csv")),
            "json": str(OUT / (STEM + ".json")),
            "md": str(OUT / (STEM + ".md")),
        },
    }

    OUT.mkdir(parents=True, exist_ok=True)
    detail.to_csv(OUT / (STEM + "_detail.csv"), index=False, encoding="utf-8-sig")
    rows = []
    for subset, table in [("可用27", metrics["overall_usable"])] + [
            (g, metrics["scale"][g]) for g in ("大", "中", "小")] + [
            ("受限", metrics["restricted"])]:
        for model, horizons in table.items():
            for h, value in horizons.items():
                if value is None:
                    continue
                rows.append({"subset": subset, "model": model, "horizon": int(h), **value})
    pd.DataFrame(rows).to_csv(OUT / (STEM + "_metrics.csv"), index=False, encoding="utf-8-sig")
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    # 报告
    lines = [
        "# 省级分层提准确率实验（CHRONOS-017）", "",
        "- run_id `%s`；%d 省、%d 起点（%s~%s）、h=%s；全部模型同窗。"
        % (RUN_ID, len(provinces), len(origins), months[origins[0]], months[origins[-1]],
           "/".join(str(h) for h in HORIZONS)),
        "- 新增：分档池化 LightGBM（省编码+能源份额）、A 份额 3/6/12 月时变、"
        "Chronos-2 cross-learning（全量/分档/可用 27）与独立对照。", "",
        "## 结论先行", "",
    ]
    for g in ("大", "中", "小"):
        b = best[g]
        lines.append("- %s：h1 最优 %s %.2f%%（验收线 %.1f%%，10%% %s）；"
                     "h3 %s %.2f%%；h6 %s %.2f%%；h12 %s %.2f%%。" % (
                         g, b["1"]["model"], b["1"]["wape_pct"], b["1"]["acceptance_line_pct"],
                         b["1"]["reach_10pct"], b["3"]["model"], b["3"]["wape_pct"],
                         b["6"]["model"], b["6"]["wape_pct"], b["12"]["model"], b["12"]["wape_pct"]))
    b = best["受限"]
    lines.append("- 受限 4 省：h1 最优 %s %.2f%%（仅参考，不承诺）；10%% %s；"
                 "不可部署/口径风险未消除前不进入交付。" % (
                     b["1"]["model"], b["1"]["wape_pct"], b["1"]["reach_10pct"]))
    def wape_cells(table, model):
        cells = []
        for h in HORIZONS:
            value = table[model][str(h)]
            cells.append("—" if value is None else "%.2f" % value["wape_pct"])
        return " | ".join(cells)

    lines += ["", "## 分档 WAPE%（h1/3/6/12）", ""]
    for g in ("大", "中", "小"):
        lines += ["### %s省（可用 %d 省）" % (g, len(groups[g])), "",
                  "| 模型 | h1 | h3 | h6 | h12 |", "|---|---:|---:|---:|---:|"]
        for model in TIER_MODELS:
            lines.append("| %s | %s |" % (model, wape_cells(metrics["scale"][g], model)))
        lines.append("")
    lines += ["## 受限 4 省", "",
              "| 模型 | h1 | h3 | h6 | h12 |", "|---|---:|---:|---:|---:|"]
    for model in TIER_MODELS:
        lines.append("| %s | %s |" % (model, wape_cells(metrics["restricted"], model)))
    lines += ["", "## 关键显著性（起点 DM，n=24）", "",
              "| 组 | 对比 | 视界 | 均值差(辆) | DM | p | 起点胜率 | 6窗胜率 |",
              "|---|---|---:|---:|---:|---:|---:|---:|"]
    for row in significance:
        if row["horizon"] not in (1, 3, 6, 12):
            continue
        if row["group"] not in ("大", "中", "小", "可用27"):
            continue
        lines.append("| %s | %s−%s | h%d | %s | %s | %s | %s | %s |" % (
            row["group"], row["model_a"], row["model_b"], row["horizon"],
            row.get("mean_diff"), row.get("dm"), row.get("p"),
            row.get("win_rate"), row.get("window_win_rate")))
    lines += ["", "## 10% 可达性判断", "",
              "| 层 | h1 | h3 | h6 | h12 |", "|---|---:|---:|---:|---:|"]
    for g in ("大", "中", "小", "受限"):
        vals = []
        for h in HORIZONS:
            item = best[g][str(h)]
            vals.append("%s %.2f%% / %s" % (item["model"], item["wape_pct"], item["reach_10pct"]))
        lines.append("| %s | %s | %s | %s | %s |" % (g, vals[0], vals[1], vals[2], vals[3]))
    lines += ["", "- 10% 判断同时看部署最优与 A_oracle 下界：oracle 用目标月全国实际值，"
              "只剥离全国锚误差，保留份额误差；oracle 仍 >10% 的层/视界，部署模型不可能稳定进入 10%。",
              "- DM 不显著时只写方向性，不写成已证实改进。",
              "- 全指标（WAPE/MAE/RMSE/Bias/Bias%）逐项见 `province_tier_accuracy_20261213_metrics.csv`"
              "（4 层 × 12 模型 × 4 视界）。", ""]

    (OUT / (STEM + ".md")).write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("run_id", RUN_ID)
    for g in ("大", "中", "小", "受限"):
        print(g, {m: metrics["scale"][g][m]["1"]["wape_pct"]
                  for m in TIER_MODELS if metrics["scale"][g][m]["1"]}
              if g != "受限" else
              {m: metrics["restricted"][m]["1"]["wape_pct"]
               for m in TIER_MODELS if metrics["restricted"][m]["1"]})
    print("best", json.dumps(best, ensure_ascii=False))


if __name__ == "__main__":
    main()
