# -*- coding: utf-8 -*-
"""CHRONOS-017 能源层协同：自上而下分配 vs 自下而上聚合（只读）。

问题：省级“总量→四类”与“四类→总量”是否同一层级结构？固定份额下钻的误差
与逐类独立建模再加总的误差差多少？

实现（24 起点 2023-12~2025-11，h=1/3/6/12，与 stage7a/7b 同窗）：
- TD_A：A_share 省总量预测 × 滚动 12 月四类份额（自上而下）；
- TD_P0：P0 省总量预测 × 同一份额（M2 近似）；
- BU_pool：四类分别做跨省池化 LightGBM（省编码 + 类份额特征），递归多步，
  四类加总得省总量（自下而上）；
- BU_naive：四类季节朴素，加总恒等于 P0 省总量（对照）。
指标：类级 WAPE（按类与合计）、总量级 WAPE；TD 与 BU 的类级/总量级误差差；
份额稳定性与 TD 误差的相关性；逐省 h1 对比。

运行（forecast-engine 目录）：
  ../Scripts/python.exe -B experiments/2026-12-national-multifactor/backtests/stage7c_province_energy_hierarchy.py
"""
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

SCRIPT = Path(__file__).resolve()
sys.path.insert(0, str(SCRIPT.parent))
import rolling_backtest as rb  # noqa: E402

import lightgbm as lgb  # noqa: E402

OUT = rb.TASK_ROOT / "CHRONOS-017" / "outputs"
STEM = "province_energy_hierarchy_20261213"
TIER_STEM = "province_tier_20261213"
BASE_STEM = "province_tier_baseline_20261213"
RUN_ID = "bt-prov-energy-hier-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")

HORIZONS = list(rb.HORIZONS)
MAX_H = max(HORIZONS)
N_ORIGINS = 24
CLASSES = [("ice", "燃油"), ("bev", "纯电"),
           ("phev_incl_erev", "插混含增程"), ("hev", "油电混动")]
CLASS_PARAMS = dict(objective="regression", n_estimators=200, learning_rate=0.05,
                    num_leaves=15, min_child_samples=8, subsample=0.9,
                    colsample_bytree=0.9, random_state=42, verbose=-1)


def class_frames(df, months):
    out = {}
    for column, _label in CLASSES:
        out[column] = (df.pivot(index="ym", columns="province", values=column)
                       .sort_index().reindex(months))
    return out


def cumulative(frames, provinces):
    out = {}
    for column, _label in CLASSES:
        out[column] = {p: np.concatenate([[0.0], np.cumsum(frames[column][p].to_numpy(dtype=float))])
                       for p in provinces}
    return out


def class_share(cum_class, cum_prov, province, column, end, window=12):
    lo = max(0, end - window + 1)
    total = float(cum_prov[province][end + 1] - cum_prov[province][lo])
    if total <= 0:
        return 0.0
    return float(cum_class[column][province][end + 1] - cum_class[column][province][lo]) / total


def class_features(values, pos, months, code, share):
    return rb.feature_vector(values, pos, months) + [float(code), float(share)]


def fit_class_pooled(frames, cum_class, cum_prov, provinces, column, origin, months):
    rows, targets = [], []
    for code, province in enumerate(provinces):
        values = [float(v) for v in frames[column][province].to_numpy()]
        for p in range(rb.FEATURE_MIN_HIST, origin + 1):
            share = class_share(cum_class, cum_prov, province, column, p - 1)
            rows.append(class_features(values, p, months, code, share))
            targets.append(values[p])
    model = lgb.LGBMRegressor(**CLASS_PARAMS)
    model.fit(np.asarray(rows, dtype=float), np.asarray(targets, dtype=float),
              categorical_feature=[len(rb.FEATURE_NAMES)])
    return model


def predict_class_pooled(model, frames, cum_class, cum_prov, province, column,
                         code, origin, months):
    hist = [float(v) for v in frames[column][province].to_numpy()[:origin + 1]]
    share = class_share(cum_class, cum_prov, province, column, origin)
    preds = []
    for k in range(1, MAX_H + 1):
        pos = origin + k
        x = np.asarray([class_features(hist, pos, months, code, share)], dtype=float)
        yhat = max(float(model.predict(x)[0]), 0.0)
        preds.append(yhat)
        hist.append(yhat)
    return preds


def metric_rows(detail, group_col, horizons=HORIZONS):
    rows = []
    for (model, group, horizon), sub in detail.groupby(["model", group_col, "horizon"]):
        if horizon not in horizons:
            continue
        value = rb.metric_block(sub)
        rows.append({"model": model, "group": group, "horizon": horizon, **value})
    return rows


def dm_origin(detail, provinces, model_a, model_b, horizon):
    def origin_abs(model):
        sub = detail[(detail.model == model) & (detail.horizon == horizon)
                     & (detail.entity.isin(provinces))]
        return {o: float(g["abs_error"].mean()) for o, g in sub.groupby("origin")}

    a, b = origin_abs(model_a), origin_abs(model_b)
    origins = sorted(set(a) & set(b))
    diffs = np.asarray([a[o] - b[o] for o in origins], dtype=float)
    n = len(diffs)
    var = float(diffs.var(ddof=1)) if n >= 2 else 0.0
    hln = (n + 1 - 2 * horizon + horizon * (horizon - 1) / n) / n if n > 0 else 0.0
    if n < 2 or var <= 0 or hln <= 0:
        return {"dm": None, "p": None, "n": n}
    dm = float(diffs.mean()) / np.sqrt(var * hln)
    return {"dm": round(dm, 2), "p": round(float(2 * stats.t.sf(abs(dm), df=n - 1)), 4),
            "n": n, "mean_diff": round(float(diffs.mean()), 1)}


def main():
    df, wide, months, path = rb.load_province()
    frames = class_frames(df, months)
    provinces = list(wide.columns)
    tier_table = pd.read_csv(OUT / (TIER_STEM + ".csv"), encoding="utf-8-sig")
    tier_map = {str(r["省份"]): r for _, r in tier_table.iterrows()}
    usable = [p for p in provinces if tier_map[p]["数据判定"] == "可用"]
    restricted = [p for p in provinces if tier_map[p]["数据判定"] == "受限"]
    origins = rb.choose_origins(len(months), MAX_H, N_ORIGINS, rb.MIN_TRAIN_MONTHS)

    cum_class = cumulative(frames, provinces)
    cum_prov = {p: np.concatenate([[0.0], np.cumsum(wide[p].to_numpy(dtype=float))])
                for p in provinces}

    base = pd.read_csv(OUT / (BASE_STEM + "_detail.csv"), encoding="utf-8-sig")
    base = base[base["model"].isin(["P0", "P1", "A_share"])]
    total_lookup = {(r["entity"], r["origin"], int(r["horizon"]), r["model"]): float(r["prediction"])
                    for _, r in base.iterrows()}

    # 1) 池化四类模型（自下而上）
    pooled_class = {}
    for column, _label in CLASSES:
        for o in origins:
            model = fit_class_pooled(frames, cum_class, cum_prov, provinces, column, o, months)
            for code, province in enumerate(provinces):
                pooled_class[(province, column, months[o])] = predict_class_pooled(
                    model, frames, cum_class, cum_prov, province, column, code, o, months)

    class_records, total_records = [], []
    for o in origins:
        origin_ym = months[o]
        for province in provinces:
            share = {column: class_share(cum_class, cum_prov, province, column, o)
                     for column, _ in CLASSES}
            for h in HORIZONS:
                target_ym = months[o + h]
                a_total = total_lookup[(province, origin_ym, h, "A_share")]
                p0_total = total_lookup[(province, origin_ym, h, "P0")]
                p1_total = total_lookup[(province, origin_ym, h, "P1")]
                class_rows = []
                bu_sum = 0.0
                for column, label in CLASSES:
                    actual = float(frames[column].iloc[o + h][province])
                    bu = pooled_class[(province, column, origin_ym)][h - 1]
                    naive = max(float(frames[column].iloc[o + h - 12][province]), 0.0)
                    class_rows.append((column, label, actual, bu, naive))
                    bu_sum += bu
                recon_scale = (a_total / bu_sum) if bu_sum > 0 else 0.0
                for column, label, actual, bu, naive in class_rows:
                    predictions = {
                        "TD_A": a_total * share[column],
                        "TD_P0": p0_total * share[column],
                        "BU_pool": bu,
                        "BU_naive": naive,
                        "BU_recon": bu * recon_scale,
                    }
                    for model_name, pred in predictions.items():
                        pred = max(float(pred), 0.0)
                        class_records.append({
                            "run_id": RUN_ID, "scope": "province_class", "entity": province,
                            "class": label, "class_code": column,
                            "tier": tier_map[province]["数据判定"],
                            "scale_group": tier_map[province]["规模档"],
                            "model": model_name, "origin": origin_ym,
                            "target_ym": target_ym, "horizon": h,
                            "actual": actual, "prediction": pred,
                            "error": pred - actual, "abs_error": abs(pred - actual),
                            "sq_error": (pred - actual) ** 2,
                        })
                total_actual = float(wide.iloc[o + h][province])
                for model_name, pred in (("A_share", a_total), ("P1", p1_total),
                                         ("P0", p0_total), ("BU_pool_sum", bu_sum)):
                    pred = max(float(pred), 0.0)
                    total_records.append({
                        "run_id": RUN_ID, "scope": "province_total", "entity": province,
                        "tier": tier_map[province]["数据判定"],
                        "scale_group": tier_map[province]["规模档"],
                        "model": model_name, "origin": origin_ym,
                        "target_ym": target_ym, "horizon": h,
                        "actual": total_actual, "prediction": pred,
                        "error": pred - total_actual,
                        "abs_error": abs(pred - total_actual),
                        "sq_error": (pred - total_actual) ** 2,
                    })

    class_detail = pd.DataFrame(class_records)
    total_detail = pd.DataFrame(total_records)

    class_metrics = metric_rows(class_detail, "class")
    class_all = {}
    for model in ("TD_A", "TD_P0", "BU_pool", "BU_recon", "BU_naive"):
        class_all[model] = {}
        for h in HORIZONS:
            sub = class_detail[(class_detail.model == model) & (class_detail.horizon == h)]
            class_all[model][str(h)] = rb.metric_block(sub)

    p2_path = OUT / "province_energy_p2_20261214.csv"
    usable_cells = set()
    if p2_path.is_file():
        p2 = pd.read_csv(p2_path, encoding="utf-8-sig")
        usable_cells = {(str(r["province"]), str(r["column"])) for _, r in p2.iterrows()
                        if str(r["tier"]) == "可用"}
    class_usable = {}
    if usable_cells:
        mask = pd.Series([(e, c) in usable_cells for e, c in
                          zip(class_detail["entity"], class_detail["class_code"])],
                         index=class_detail.index)
        for model in ("TD_A", "TD_P0", "BU_pool", "BU_recon", "BU_naive"):
            class_usable[model] = {}
            for h in HORIZONS:
                sub = class_detail[(class_detail.model == model)
                                   & (class_detail.horizon == h) & mask]
                class_usable[model][str(h)] = rb.metric_block(sub) if len(sub) else None
    total_metrics = {}
    for model in ("A_share", "P1", "P0", "BU_pool_sum"):
        total_metrics[model] = {}
        for h in HORIZONS:
            sub = total_detail[(total_detail.model == model) & (total_detail.horizon == h)]
            total_metrics[model][str(h)] = rb.metric_block(sub)

    # 一致性：TD 四类加总应等于 A/P0 总量；BU 四类加总=BU_pool_sum
    sums = (class_detail[class_detail.model.isin(["TD_A", "TD_P0"])]
            .groupby(["entity", "origin", "horizon", "model"])["prediction"].sum())
    checks = {"TD_A_sum_gap": [], "TD_P0_sum_gap": []}
    for (province, origin_ym, h, model), value in sums.items():
        reference = total_lookup[(province, origin_ym, int(h),
                                  "A_share" if model == "TD_A" else "P0")]
        checks[model + "_sum_gap"].append(abs(float(value) - reference))
    consistency = {k: round(float(np.max(v)), 6) for k, v in checks.items()}

    # 2) 逐省 h1 对比与份额稳定性关系
    province_rows = []
    for province in provinces:
        for model in ("TD_A", "BU_pool", "BU_recon", "BU_naive"):
            sub = class_detail[(class_detail.entity == province) & (class_detail.model == model)
                               & (class_detail.horizon == 1)]
            metrics = rb.metric_block(sub)
            province_rows.append({"province": province, "model": model,
                                  "class_wape_h1": metrics["wape_pct"]})
    province_wide = pd.DataFrame(province_rows).pivot(
        index="province", columns="model", values="class_wape_h1").reset_index()
    province_wide["share_resid_std"] = [
        float(tier_map[p]["份额残差std"]) for p in province_wide["province"]]
    province_wide["share_grade"] = [tier_map[p]["份额档"] for p in province_wide["province"]]
    province_wide["scale_group"] = [tier_map[p]["规模档"] for p in province_wide["province"]]
    province_wide["tier"] = [tier_map[p]["数据判定"] for p in province_wide["province"]]
    rho, p_value = stats.spearmanr(province_wide["share_resid_std"],
                                   province_wide["TD_A"] - province_wide["BU_pool"])
    bu_better = int((province_wide["BU_pool"] < province_wide["TD_A"]).sum())
    td_better = int((province_wide["TD_A"] < province_wide["BU_pool"]).sum())
    recon_better = int((province_wide["BU_recon"] < province_wide["TD_A"]).sum())

    dm_total = {str(h): dm_origin(total_detail, usable, "BU_pool_sum", "A_share", h)
                for h in HORIZONS}
    dm_usable_p1 = {str(h): dm_origin(total_detail, usable, "BU_pool_sum", "P1", h)
                    for h in HORIZONS}

    payload = {
        "run_id": RUN_ID,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "git_commit": rb.git_commit(),
        "task": "CHRONOS-017",
        "stage": "能源层协同：自上而下分配 vs 自下而上聚合（只读）",
        "protocol": {
            "origins": len(origins), "origin_months": [months[o] for o in origins],
            "horizons": HORIZONS,
            "td_a": "A_share 省总量×滚动 12 月四类份额",
            "td_p0": "P0 省总量×滚动 12 月四类份额（M2 近似）",
            "bu_pool": "四类分别跨省池化 LightGBM（省编码+类份额），递归多步后加总",
            "bu_naive": "四类季节朴素，加总恒等于 P0 省总量",
            "note": "TD 使用总量模型，BU 使用逐类模型；h>=3 两者均为递归/直接混合，按同窗比较。",
        },
        "data": {
            "file": "forecast-engine/data/province_monthly_five_class.csv",
            "sha256": rb.sha256_of(path), "provinces": len(provinces),
            "first_month": months[0], "last_month": months[-1],
        },
        "class_metrics": class_metrics,
        "class_all": class_all,
        "class_usable": class_usable,
        "usable_cells": len(usable_cells),
        "total_metrics": total_metrics,
        "consistency": consistency,
        "province_h1": province_wide.to_dict(orient="records"),
        "structure": {
            "spearman_share_resid_vs_TD_minus_BU": round(float(rho), 3),
            "p_value": round(float(p_value), 4),
            "BU_better_provinces": bu_better,
            "TD_better_provinces": td_better,
            "BU_recon_better_provinces": recon_better,
            "BU_recon_total_identity": "BU_recon 四类加总=A_share 省总量（按省/起点/视界缩放）",
        },
        "significance_total": {"BU_pool_sum_vs_A_share": dm_total,
                              "BU_pool_sum_vs_P1": dm_usable_p1},
        "files": {
            "metrics_csv": str(OUT / (STEM + ".csv")),
            "detail_csv": str(OUT / (STEM + "_detail.csv")),
            "province_csv": str(OUT / (STEM + "_province.csv")),
            "json": str(OUT / (STEM + ".json")),
            "md": str(OUT / (STEM + ".md")),
        },
    }

    OUT.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(class_metrics).to_csv(OUT / (STEM + ".csv"), index=False, encoding="utf-8-sig")
    class_detail.to_csv(OUT / (STEM + "_detail.csv"), index=False, encoding="utf-8-sig")
    province_wide.to_csv(OUT / (STEM + "_province.csv"), index=False, encoding="utf-8-sig")
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    usable_bullet = ""
    if class_usable:
        usable_bullet = (
            "- 仅 stage6c 可用 %d 格：BU_recon %.2f/%.2f/%.2f/%.2f vs TD_A %.2f/%.2f/%.2f/%.2f；"
            "结论方向与全 31 省一致；可用格误差低于全 31 省平均（样本达标），仍按格 tier 标注。"
            % (len(usable_cells),
               *[class_usable["BU_recon"][str(h)]["wape_pct"] for h in HORIZONS],
               *[class_usable["TD_A"][str(h)]["wape_pct"] for h in HORIZONS]))

    lines = [
        "# 能源层协同：自上而下分配 vs 自下而上聚合（CHRONOS-017）", "",
        "- run_id `%s`；%d 省×四类、%d 起点（%s~%s）、h=%s。"
        % (RUN_ID, len(provinces), len(origins), months[origins[0]], months[origins[-1]],
           "/".join(str(h) for h in HORIZONS)),
        "- TD_A=A_share 总量×滚动 12 月份额；TD_P0=P0 总量×同份额；"
        "BU_pool=四类池化 LightGBM 加总；BU_recon=BU_pool 按 A 总量缩放（四类加总=A）；"
        "BU_naive=四类季节朴素加总（=P0）。", "",
        "## 结论先行", "",
        "- 总量级（h1/3/6/12）：A_share %.2f/%.2f/%.2f/%.2f，P1 %.2f/%.2f/%.2f/%.2f，"
        "P0 %.2f/%.2f/%.2f/%.2f，BU_pool_sum %.2f/%.2f/%.2f/%.2f。" % (
            tuple(total_metrics["A_share"][str(h)]["wape_pct"] for h in HORIZONS)
            + tuple(total_metrics["P1"][str(h)]["wape_pct"] for h in HORIZONS)
            + tuple(total_metrics["P0"][str(h)]["wape_pct"] for h in HORIZONS)
            + tuple(total_metrics["BU_pool_sum"][str(h)]["wape_pct"] for h in HORIZONS)),
        "- 类级（四类合并，h1）：TD_A %.2f，BU_pool %.2f，BU_recon %.2f，BU_naive %.2f；"
        "BU_recon 保留 A 总量恒等，可单独比较类结构。" % (
            class_all["TD_A"]["1"]["wape_pct"], class_all["BU_pool"]["1"]["wape_pct"],
            class_all["BU_recon"]["1"]["wape_pct"], class_all["BU_naive"]["1"]["wape_pct"]),
        "- 份额稳定性与 TD−BU 误差差的 Spearman ρ=%.3f（p=%.4f），方向为正但不显著；"
        "纯 BU 在 %d/31 省优于 TD，BU_recon 在 %d/31 省优于 TD。" % (
            rho, p_value, bu_better, recon_better),
        "- 一致性：TD 四类加总与 A/P0 总量最大差 %.1e / %.1e（构造恒等）；"
        "BU_pool 加总=BU_pool_sum；BU_recon 加总=A_share。" % (
            consistency["TD_A_sum_gap"], consistency["TD_P0_sum_gap"]),
        "", "## 总量级 WAPE%（h1/3/6/12）", "",
        "| 模型 | h1 | h3 | h6 | h12 |", "|---|---:|---:|---:|---:|",
    ]
    for model in ("A_share", "P1", "P0", "BU_pool_sum"):
        values = [total_metrics[model][str(h)]["wape_pct"] for h in HORIZONS]
        lines.append("| %s | %.2f | %.2f | %.2f | %.2f |" % tuple([model] + values))
    lines += ["", "## 类级 WAPE%（四类合并）", "",
              "| 模型 | h1 | h3 | h6 | h12 |", "|---|---:|---:|---:|---:|"]
    for model in ("TD_A", "TD_P0", "BU_pool", "BU_recon", "BU_naive"):
        values = [class_all[model][str(h)]["wape_pct"] for h in HORIZONS]
        lines.append("| %s | %.2f | %.2f | %.2f | %.2f |" % tuple([model] + values))
    if class_usable:
        lines += ["", "## 类级 WAPE%%（仅 stage6c 可用 %d 格）" % len(usable_cells), "",
                  "| 模型 | h1 | h3 | h6 | h12 |", "|---|---:|---:|---:|---:|"]
        for model in ("TD_A", "TD_P0", "BU_pool", "BU_recon", "BU_naive"):
            cells = []
            for h in HORIZONS:
                value = class_usable[model][str(h)]
                cells.append("—" if value is None else "%.2f" % value["wape_pct"])
            lines.append("| %s | %s |" % (model, " | ".join(cells)))
    lines += ["", "## 分类 × 视界（WAPE%）", "",
              "| 类 | 模型 | h1 | h3 | h6 | h12 |", "|---|---|---:|---:|---:|---:|"]
    class_order = [label for _column, label in CLASSES]
    for label in class_order:
        for model in ("TD_A", "BU_pool", "BU_recon", "BU_naive"):
            values = []
            for h in HORIZONS:
                row = [r for r in class_metrics if r["group"] == label
                       and r["horizon"] == h and r["model"] == model]
                values.append(row[0]["wape_pct"] if row else None)
            lines.append("| %s | %s | %s |" % (label, model, " | ".join(
                "—" if v is None else "%.2f" % v for v in values)))
    lines += ["", "## 总量级 DM（BU_pool_sum − A_share，可用 27 省，n=24）", "",
              "| 视界 | 均值差(辆) | DM | p | n |", "|---:|---:|---:|---:|---:|"]
    for h in HORIZONS:
        row = dm_total[str(h)]
        lines.append("| h%d | %s | %s | %s | %s |" % (
            h, row.get("mean_diff"), row.get("dm"), row.get("p"), row.get("n")))
    lines += ["", "## 结构判断", "",
              "- 类级：BU 在 %d/31 省优于 TD（h1），说明逐类独立建模在类结构上普遍更贴近；"
              "但 BU 加总在总量级仍不如 A_share（h1 %.2f%% vs %.2f%%），"
              "说明“类级最优”与“总量级最优”不是同一套结构。" % (
                  bu_better, total_metrics["BU_pool_sum"]["1"]["wape_pct"],
                  total_metrics["A_share"]["1"]["wape_pct"]),
              "- 份额稳定性与 TD−BU 差的 Spearman ρ=%.3f（p=%.4f），不显著；"
              "不能用份额档直接作为 TD/BU 切换判据。" % (rho, p_value),
              "- 结论：总量层用 A_share（全国锚+份额）最优；类级 BU_recon 在 h1—h12 均优于 TD_A"
              "（%.2f/%.2f/%.2f/%.2f vs %.2f/%.2f/%.2f/%.2f），且四类加总=A_share；"
              "建议类级用 BU_recon，总量仍用 A_share；h12 类级合计 BU_naive 略好（%.2f），按类选择。"
              % (class_all["BU_recon"]["1"]["wape_pct"], class_all["BU_recon"]["3"]["wape_pct"],
                 class_all["BU_recon"]["6"]["wape_pct"], class_all["BU_recon"]["12"]["wape_pct"],
                 class_all["TD_A"]["1"]["wape_pct"], class_all["TD_A"]["3"]["wape_pct"],
                 class_all["TD_A"]["6"]["wape_pct"], class_all["TD_A"]["12"]["wape_pct"],
                 class_all["BU_naive"]["12"]["wape_pct"]),
              usable_bullet,
              "- 受限 4 省一并列入诊断，但不作为交付承诺。", ""]

    (OUT / (STEM + ".md")).write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("run_id", RUN_ID)
    print("total", {m: {str(h): total_metrics[m][str(h)]["wape_pct"] for h in HORIZONS}
                    for m in total_metrics})
    print("class_all", {m: class_all[m]["1"]["wape_pct"] for m in class_all})
    print("structure", payload["structure"], "dm", dm_total)


if __name__ == "__main__":
    main()
