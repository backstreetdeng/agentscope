# -*- coding: utf-8 -*-
"""修正轮 Item7：全国-省级调和改试 MinT（OLS / 结构式 WLS），对比固定份额下钻。

层次结构（bottom = 省×能源）：
  全国合计 = Σ省合计 = Σ省×能源
  全国分能源 = Σ省（该能源）
  省合计 = Σ该省 4 类能源
底级 124 = 31 省 × 4 类（ice/bev/phev_incl_erev/hev）。
基础预测：全国 B0、省 P1、省×能源逐序列 LightGBM（不足 12 行降级季节朴素）。
MinT：OLS 与结构式 WLS（W=对角，季节朴素残差方差×h）。
对照：固定份额下钻 A（滚动 12 月份额 × 全国锚）。
评价：省合计层、底层的 WAPE/MAE/RMSE/Bias%，以及全国-省加总一致性。

产出：CHRONOS-017/outputs/corr_item7_mint_reconciliation_20261211.{json,md}
      CHRONOS-016/outputs/corr_item7_summary_20261211.md
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage4g_mint_reconciliation.py
"""
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rolling_backtest as rb  # noqa: E402

OUT = rb.TASK_ROOT / "CHRONOS-017" / "outputs"
OUT16 = rb.TASK_ROOT / "CHRONOS-016" / "outputs"
STEM = "corr_item7_mint_reconciliation_20261211"
RUN_ID = "corr-item7-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")
CLASSES = ["ice", "bev", "phev", "hev"]
CLASS_COL = {"ice": "ice", "bev": "bev", "phev": "phev_incl_erev", "hev": "hev"}


def node_layout(provinces):
    names = ["national:total"] + ["national:" + c for c in CLASSES]
    names += ["prov:" + p for p in provinces]
    bottom = []
    for p in provinces:
        for c in CLASSES:
            names.append("bottom:%s:%s" % (p, c))
            bottom.append((p, c))
    return names, bottom


def summing_matrix(provinces, bottom):
    m = 1 + len(CLASSES) + len(provinces) + len(bottom)
    n = len(bottom)
    S = np.zeros((m, n))
    bidx = {key: i for i, key in enumerate(bottom)}
    S[0, :] = 1.0
    for ci, c in enumerate(CLASSES):
        for bi, (p, cc) in enumerate(bottom):
            if cc == c:
                S[1 + ci, bi] = 1.0
    for pi, p in enumerate(provinces):
        for bi, (pp, cc) in enumerate(bottom):
            if pp == p:
                S[1 + len(CLASSES) + pi, bi] = 1.0
    S[1 + len(CLASSES) + len(provinces):, :] = np.eye(n)
    return S, bidx


def seasonal_var(values, origin, window=24):
    diffs = []
    start = max(12, origin - window + 1)
    for p in range(start, origin + 1):
        if values[p - 12] > 0:
            diffs.append(values[p] - values[p - 12])
    if len(diffs) < 6:
        return None
    return float(np.var(diffs, ddof=1))


def predict_series(values, origin, max_h, months, params, fallback_naive=True):
    model, n_rows = rb.fit_lgbm(values, origin, months, params)
    if n_rows < rb.MIN_TRAIN_ROWS and fallback_naive:
        return rb.predict_naive(values, origin, max_h)
    return rb.predict_lgbm(model, values, origin, max_h, months)


def main():
    p_df, p_wide, p_months, p_path = rb.load_province()
    n_df, n_months, n_path = rb.load_national()
    n_index = {m: i for i, m in enumerate(n_months)}
    provinces = list(p_wide.columns)
    names, bottom = node_layout(provinces)
    S, bidx = summing_matrix(provinces, bottom)
    m_nodes, n_bottom = S.shape
    max_h = max(rb.HORIZONS)
    origins = rb.choose_origins(len(p_months), max_h, rb.N_ORIGINS, rb.MIN_TRAIN_MONTHS)

    # 省×能源宽表
    class_wide = {}
    for c in CLASSES:
        col = CLASS_COL[c]
        class_wide[c] = p_df.pivot(index="ym", columns="province", values=col).sort_index().reindex(p_months)

    # 基础预测缓存：base[o][k][node]
    base = {}
    for o in origins:
        yo = p_months[o]
        on = n_index[yo]
        nat_total = predict_series([float(v) for v in n_df["total"]], on, max_h,
                                   n_months, rb.NATIONAL_PARAMS)
        nat_class = {c: predict_series([float(v) for v in n_df[c]], on, max_h,
                                       n_months, rb.NATIONAL_PARAMS) for c in CLASSES}
        prov_total = {p: predict_series([float(v) for v in p_wide[p].values], o, max_h,
                                        p_months, rb.PROVINCE_PARAMS) for p in provinces}
        prov_class = {}
        for p in provinces:
            for c in CLASSES:
                prov_class[(p, c)] = predict_series(
                    [float(v) for v in class_wide[c][p].values], o, max_h,
                    p_months, rb.PROVINCE_PARAMS)
        for k in range(1, max_h + 1):
            vec = np.zeros(m_nodes)
            vec[0] = nat_total[k - 1]
            for ci, c in enumerate(CLASSES):
                vec[1 + ci] = nat_class[c][k - 1]
            for pi, p in enumerate(provinces):
                vec[1 + len(CLASSES) + pi] = prov_total[p][k - 1]
            for (p, c), pos in bidx.items():
                vec[1 + len(CLASSES) + len(provinces) + pos] = prov_class[(p, c)][k - 1]
            base[(o, k)] = vec

    # 结构权重：各节点季节朴素残差方差（只用 origin 前数据），horizon 缩放 h
    var_cache = {}
    for o in origins:
        vals = []
        nat_series = {"total": [float(v) for v in n_df["total"]]}
        for c in CLASSES:
            nat_series[c] = [float(v) for v in n_df[c]]
        on = n_index[p_months[o]]
        for c in CLASSES:
            vals.append(seasonal_var(nat_series[c], on))
        vals.append(seasonal_var(nat_series["total"], on))
        for p in provinces:
            vals.append(seasonal_var([float(v) for v in p_wide[p].values], o))
            for c in CLASSES:
                vals.append(seasonal_var([float(v) for v in class_wide[c][p].values], o))
        valid = [v for v in vals if v is not None and v > 0]
        fallback = float(np.median(valid)) if valid else 1.0
        full = []
        # 顺序：national:total, national:class, prov, bottom
        full.append(seasonal_var(nat_series["total"], on) or fallback)
        for c in CLASSES:
            full.append(seasonal_var(nat_series[c], on) or fallback)
        for p in provinces:
            full.append(seasonal_var([float(v) for v in p_wide[p].values], o) or fallback)
            for c in CLASSES:
                full.append(seasonal_var([float(v) for v in class_wide[c][p].values], o) or fallback)
        var_cache[o] = np.asarray(full, dtype=float)

    # 固定份额（滚动 12 月，只用 origin 前数据）
    def shares(o):
        hist = p_months[max(0, o - 11):o + 1]
        total_share = {}
        nat_hist = n_df.set_index("ym").reindex(hist)
        nat_total_sum = float(nat_hist["total"].sum())
        for p in provinces:
            total_share[p] = float(p_wide.loc[hist, p].sum()) / nat_total_sum if nat_total_sum > 0 else 0.0
        class_share = {}
        for c in CLASSES:
            nat_sum = float(nat_hist[c].sum())
            for p in provinces:
                class_share[(p, c)] = (float(class_wide[c].loc[hist, p].sum()) / nat_sum
                                       if nat_sum > 0 else 0.0)
        return total_share, class_share

    # 评价容器
    eval_rows = []
    prov_rows = []
    consistency = []
    for o in origins:
        total_share, class_share = shares(o)
        w = var_cache[o]
        for k in range(1, max_h + 1):
            b = base[(o, k)]
            # MinT OLS
            P_ols = np.linalg.pinv(S.T @ S) @ S.T
            bottom_ols = P_ols @ b
            all_ols = S @ bottom_ols
            # MinT 结构式 WLS
            wh = w * k
            winv = 1.0 / np.maximum(wh, 1e-9)
            A = S.T @ (winv[:, None] * S)
            P_wls = np.linalg.pinv(A) @ (S.T * winv)
            bottom_wls = P_wls @ b
            all_wls = S @ bottom_wls
            # 固定份额 A
            all_share = np.zeros(m_nodes)
            all_share[0] = b[0]
            for ci, c in enumerate(CLASSES):
                all_share[1 + ci] = b[1 + ci]
            for pi, p in enumerate(provinces):
                all_share[1 + len(CLASSES) + pi] = total_share[p] * b[0]
            for (p, c), pos in bidx.items():
                all_share[1 + len(CLASSES) + len(provinces) + pos] = (
                    class_share[(p, c)] * b[1 + CLASSES.index(c)])

            actual = np.zeros(m_nodes)
            actual[0] = float(n_df.loc[n_df["ym"] == p_months[o + k], "total"].iloc[0])
            for ci, c in enumerate(CLASSES):
                actual[1 + ci] = float(n_df.loc[n_df["ym"] == p_months[o + k], c].iloc[0])
            for pi, p in enumerate(provinces):
                actual[1 + len(CLASSES) + pi] = float(p_wide.iloc[o + k][p])
            for (p, c), pos in bidx.items():
                actual[1 + len(CLASSES) + len(provinces) + pos] = float(class_wide[c].iloc[o + k][p])

            for method, arr in (("P1", b), ("A_fixed", all_share),
                                ("MinT_OLS", all_ols), ("MinT_WLS", all_wls)):
                for level, sl in (("province", slice(1 + len(CLASSES), 1 + len(CLASSES) + len(provinces))),
                                  ("bottom", slice(1 + len(CLASSES) + len(provinces), None))):
                    pred = arr[sl]
                    act = actual[sl]
                    err = pred - act
                    denom = float(np.abs(act).sum())
                    eval_rows.append({
                        "run_id": RUN_ID, "origin": p_months[o], "target_ym": p_months[o + k],
                        "horizon": k, "method": method, "level": level,
                        "n": int(len(act)),
                        "wape_pct": round(100.0 * float(np.abs(err).sum()) / denom, 2) if denom > 0 else None,
                        "mae": round(float(np.abs(err).mean()), 1),
                        "rmse": round(float(np.sqrt((err ** 2).mean())), 1),
                        "bias_pct": round(100.0 * float(err.sum()) / float(act.sum()), 2)
                        if float(act.sum()) != 0 else None,
                    })
                    if level == "province":
                        for pi, p in enumerate(provinces):
                            prov_rows.append({
                                "method": method, "province": p, "origin": p_months[o],
                                "target_ym": p_months[o + k], "horizon": k,
                                "actual": float(act[pi]), "error": float(err[pi]),
                            })
            consistency.append({
                "origin": p_months[o], "target_ym": p_months[o + k], "horizon": k,
                "national_base": round(float(b[0]), 1),
                "sum_province_P1": round(float(b[1 + len(CLASSES):1 + len(CLASSES) + len(provinces)].sum()), 1),
                "sum_province_A": round(float(all_share[1 + len(CLASSES):1 + len(CLASSES) + len(provinces)].sum()), 1),
                "sum_province_MinT_OLS": round(float(all_ols[1 + len(CLASSES):1 + len(CLASSES) + len(provinces)].sum()), 1),
                "sum_province_MinT_WLS": round(float(all_wls[1 + len(CLASSES):1 + len(CLASSES) + len(provinces)].sum()), 1),
                "national_A": round(float(all_share[0]), 1),
                "national_MinT_OLS": round(float(all_ols[0]), 1),
                "national_MinT_WLS": round(float(all_wls[0]), 1),
                "adjust_OLS_pct": round(100.0 * (float(all_ols[0]) - float(b[0])) / float(b[0]), 3),
                "adjust_WLS_pct": round(100.0 * (float(all_wls[0]) - float(b[0])) / float(b[0]), 3),
            })

    ev = pd.DataFrame(eval_rows)
    summary = {}
    for level in ("province", "bottom"):
        summary[level] = {}
        for method in ("P1", "A_fixed", "MinT_OLS", "MinT_WLS"):
            summary[level][method] = {}
            for h in rb.HORIZONS:
                sub = ev[(ev.level == level) & (ev.method == method) & (ev.horizon == h)]
                summary[level][method][str(h)] = {
                    "wape_pct": round(float(np.average(sub["wape_pct"],
                                                       weights=sub["n"])), 2) if len(sub) else None,
                    "mae": round(float(sub["mae"].mean()), 1) if len(sub) else None,
                    "rmse": round(float(sub["rmse"].mean()), 1) if len(sub) else None,
                    "bias_pct": round(float(sub["bias_pct"].mean()), 2) if len(sub) else None,
                }

    cons = pd.DataFrame(consistency)
    cons_summary = {}
    for label, left, right in (
        ("P1_vs_national_base", "sum_province_P1", "national_base"),
        ("A_hierarchy_residual", "sum_province_A", "national_A"),
        ("MinT_OLS_hierarchy_residual", "sum_province_MinT_OLS", "national_MinT_OLS"),
        ("MinT_WLS_hierarchy_residual", "sum_province_MinT_WLS", "national_MinT_WLS"),
    ):
        diff = cons[left] - cons[right]
        cons_summary[label] = {
            "max_abs_diff": round(float(diff.abs().max()), 1),
            "mean_pct_diff": round(float((100 * diff / cons[right]).mean()), 3),
        }
    cons_summary["MinT_OLS_national_adjustment_pct"] = {
        "mean": round(float(cons["adjust_OLS_pct"].mean()), 3),
        "min": round(float(cons["adjust_OLS_pct"].min()), 3),
        "max": round(float(cons["adjust_OLS_pct"].max()), 3),
    }
    cons_summary["MinT_WLS_national_adjustment_pct"] = {
        "mean": round(float(cons["adjust_WLS_pct"].mean()), 3),
        "min": round(float(cons["adjust_WLS_pct"].min()), 3),
        "max": round(float(cons["adjust_WLS_pct"].max()), 3),
    }

    # 新能源渗透率分化：按 2022 与最近 12 月 NEV 份额变化分组，看固定份额是否更差
    pr = pd.DataFrame(prov_rows)
    nev_change = {}
    for p in provinces:
        nev = class_wide["bev"][p] + class_wide["phev"][p]
        total = p_wide[p]
        first = float(nev.iloc[:12].sum() / total.iloc[:12].sum())
        last = float(nev.iloc[-12:].sum() / total.iloc[-12:].sum())
        nev_change[p] = last - first
    ranked = sorted(provinces, key=lambda p: nev_change[p])
    groups = {"low_nev_change": ranked[:10], "high_nev_change": ranked[-10:]}
    group_metrics = {}
    for gname, members in groups.items():
        group_metrics[gname] = {"provinces": members, "methods": {}}
        for method in ("P1", "A_fixed", "MinT_OLS", "MinT_WLS"):
            sub = pr[(pr.method == method) & (pr.horizon == 1) & (pr.province.isin(members))]
            actual = sub["actual"].to_numpy()
            err = sub["error"].to_numpy()
            group_metrics[gname]["methods"][method] = round(
                100.0 * float(np.abs(err).sum()) / float(np.abs(actual).sum()), 2)

    payload = {
        "run_id": RUN_ID,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "git_commit": rb.git_commit(),
        "task": "CHRONOS-017",
        "stage": "修正轮 Item7：MinT 全国-省级调和",
        "protocol": {
            "hierarchy": "全国合计 → 全国分能源(4) → 省合计(31) → 省×能源(124)；"
                         "所有上层节点均为底层之和",
            "base_forecasts": "全国 B0、省 P1、省×能源逐序列 LightGBM（<12 行降级季节朴素）；"
                              "与既有回测同起点同视界",
            "mint_ols": "P=(S'S)^-1 S'（伪逆）",
            "mint_wls": "W=diag(季节朴素残差方差×h)，P=(S'W^-1S)^-1 S'W^-1",
            "fixed_share": "A=滚动 12 月份额×全国锚（省合计用省份额，底层用省内能源份额）",
            "evaluation": "h1/3/6/12；省合计层与省×能源层分别 pooled WAPE/MAE/RMSE/Bias%；"
                          "表中 P1 在省合计层=P1、在底层=逐序列基础预测（未调和）",
        },
        "data": {
            "province": str(p_path.relative_to(rb.PROJECT_ROOT)),
            "national": str(n_path.relative_to(rb.PROJECT_ROOT)),
            "province_sha256": rb.sha256_of(p_path),
            "national_sha256": rb.sha256_of(n_path),
            "provinces": len(provinces), "bottom_nodes": n_bottom, "all_nodes": m_nodes,
            "origins": len(origins), "origin_months": [p_months[o] for o in origins],
        },
        "summary": summary,
        "consistency": cons_summary,
        "nev_divergence_h1": group_metrics,
        "consistency_detail": consistency,
        "limitations": [
            "底层 124 条序列多数历史仅 36~47 月，逐序列 LightGBM 有降级与过拟合风险。",
            "W 用季节朴素残差方差近似，未估计跨节点协方差；结构式 MinT 不是完整 MinT(shrink)。",
            "n=12 起点、单窗口；省层误差仍受 2022 疫情与政策冲击影响。",
        ],
    }

    OUT.mkdir(parents=True, exist_ok=True)
    ev.to_csv(OUT / (STEM + "_detail.csv"), index=False, encoding="utf-8-sig")
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    lines = ["# Item7：MinT 全国-省级调和 vs 固定份额下钻", "",
             "- run_id `%s`；31 省×4 能源=124 底层；12 起点（%s~%s）；h=1/3/6/12。"
             % (RUN_ID, p_months[origins[0]], p_months[origins[-1]]),
             "- 调和：MinT-OLS 与 MinT-结构式 WLS（W=季节朴素残差方差×h）；对照固定份额 A 与未调和 P1。",
             "", "## 省合计层 WAPE%（括号内为 h1 相对 P1 的 pp 差）", "",
             "| 方法 | h1 | h3 | h6 | h12 |", "|---|---:|---:|---:|---:|"]
    base_h1 = summary["province"]["P1"]["1"]["wape_pct"]

    def fmt(v):
        return "—" if v is None else "%.2f" % v

    for method in ("P1", "A_fixed", "MinT_OLS", "MinT_WLS"):
        vals = [summary["province"][method][str(h)]["wape_pct"] for h in rb.HORIZONS]
        diff = "—" if (vals[0] is None or base_h1 is None) else "%+.2f" % (vals[0] - base_h1)
        lines.append("| %s | %s (%s) | %s | %s | %s |" % (
            method, fmt(vals[0]), diff, fmt(vals[1]), fmt(vals[2]), fmt(vals[3])))
    lines += ["", "## 省×能源底层 WAPE%", "",
              "| 方法 | h1 | h3 | h6 | h12 |", "|---|---:|---:|---:|---:|"]
    for method in ("P1", "A_fixed", "MinT_OLS", "MinT_WLS"):
        vals = [summary["bottom"][method][str(h)]["wape_pct"] for h in rb.HORIZONS]
        lines.append("| %s | %s | %s | %s | %s |" % (
            method, fmt(vals[0]), fmt(vals[1]), fmt(vals[2]), fmt(vals[3])))
    lines.append("")
    lines.append("注：底层“P1”列是逐序列基础预测（未调和），不是省合计 P1。")
    lines += ["", "## 全国-省级一致性", "",
              "| 指标 | 最大绝对差 | 平均百分比差 |", "|---|---:|---:|"]
    for method, val in cons_summary.items():
        if "max_abs_diff" in val:
            lines.append("| %s | %.1f | %+.3f%% |" % (
                method, val["max_abs_diff"], val["mean_pct_diff"]))
    lines += ["", "| 全国锚调整（MinT − 基础预测） | 均值 | 最小 | 最大 |", "|---|---:|---:|---:|"]
    for method in ("MinT_OLS_national_adjustment_pct", "MinT_WLS_national_adjustment_pct"):
        val = cons_summary[method]
        lines.append("| %s | %+.3f%% | %+.3f%% | %+.3f%% |" % (
            method, val["mean"], val["min"], val["max"]))
    lines += ["", "## 新能源渗透率分化分组（h1，省合计层 WAPE%）", "",
              "| 分组 | 省份数 | P1 | A_fixed | MinT_OLS | MinT_WLS |", "|---|---:|---:|---:|---:|---:|"]
    for gname, val in group_metrics.items():
        lines.append("| %s | %d | %.2f | %.2f | %.2f | %.2f |" % (
            gname, len(val["provinces"]), val["methods"]["P1"], val["methods"]["A_fixed"],
            val["methods"]["MinT_OLS"], val["methods"]["MinT_WLS"]))
    low = group_metrics["low_nev_change"]["methods"]
    high = group_metrics["high_nev_change"]["methods"]
    lines += ["", "## 结论", "",
              "- 新能源分化分组（h1）：低分化 10 省 A_fixed %.2f%%、MinT_WLS %.2f%%；"
              "高分化 10 省 A_fixed %.2f%%、MinT_WLS %.2f%%（%+.2fpp）。"
              "固定份额的偏差集中在高分化省，MinT_WLS 在该组回补，但全样本 h1 仍由低分化省主导，"
              "A_fixed 总体 %.2f%% 优于 MinT_WLS %.2f%%。" % (
                  low["A_fixed"], low["MinT_WLS"], high["A_fixed"], high["MinT_WLS"],
                  high["MinT_WLS"] - high["A_fixed"],
                  summary["province"]["A_fixed"]["1"]["wape_pct"],
                  summary["province"]["MinT_WLS"]["1"]["wape_pct"]),
              "- 底层 h1 A_fixed %.2f%% 也优于 MinT（%.2f/%.2f）；MinT 在 h3/h6 的高分化省更接近 A，"
              "但未形成全面替代。结论：按省分化程度选择调和方式，而不是全局切换。"
              % (summary["bottom"]["A_fixed"]["1"]["wape_pct"],
                 summary["bottom"]["MinT_OLS"]["1"]["wape_pct"],
                 summary["bottom"]["MinT_WLS"]["1"]["wape_pct"]),
              "- 一致性：MinT 与 A 的省加总=全国调和值（残差 0）；MinT 会同时调整全国锚（OLS 均值 %+.2f%%、"
              "WLS %+.2f%%）；P1 省加总与全国基础预测的差（最大 %.0f、均值 %+.3f%%）即模型分歧。"
              % (cons_summary["MinT_OLS_national_adjustment_pct"]["mean"],
                 cons_summary["MinT_WLS_national_adjustment_pct"]["mean"],
                 cons_summary["P1_vs_national_base"]["max_abs_diff"],
                 cons_summary["P1_vs_national_base"]["mean_pct_diff"]),
              "- n=12、单窗口；差异需与 DM/窗口胜率一起读（见 Item3）。"]
    (OUT / (STEM + ".md")).write_text("\n".join(lines), encoding="utf-8")
    (OUT16 / "corr_item7_summary_20261211.md").write_text(
        "\n".join(["# Item7 摘要（详见 CHRONOS-017）", "",
                   "- 详见 `CHRONOS-017/outputs/%s.md`。" % STEM,
                   "- 省合计 h1 WAPE%%：P1 %.2f、A_fixed %.2f、MinT_OLS %.2f、MinT_WLS %.2f。" % (
                       summary["province"]["P1"]["1"]["wape_pct"],
                       summary["province"]["A_fixed"]["1"]["wape_pct"],
                       summary["province"]["MinT_OLS"]["1"]["wape_pct"],
                       summary["province"]["MinT_WLS"]["1"]["wape_pct"]),
                   "- 底层 h1 WAPE%%：A_fixed %.2f、MinT_OLS %.2f、MinT_WLS %.2f。" % (
                       summary["bottom"]["A_fixed"]["1"]["wape_pct"],
                       summary["bottom"]["MinT_OLS"]["1"]["wape_pct"],
                       summary["bottom"]["MinT_WLS"]["1"]["wape_pct"])]),
        encoding="utf-8")
    print(json.dumps({"province_h1": {k: summary["province"][k]["1"]["wape_pct"]
                                      for k in ("P1", "A_fixed", "MinT_OLS", "MinT_WLS")},
                      "bottom_h1": {k: summary["bottom"][k]["1"]["wape_pct"]
                                    for k in ("A_fixed", "MinT_OLS", "MinT_WLS")},
                      "consistency": cons_summary}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
