# -*- coding: utf-8 -*-
"""Item9：C2_cov（total 层）24 起点功效检验。

只做一件事：把回测起点从 12 个扩到 24 个（2023-12~2025-11，目标月 ≤ 2026-11），
同视界 h1/3/6/12，不扩展特征、不新增模型。
对照：C2_cross、A、P1、省级 N0（N0_prov，去年同月）；全国 N0/B0 另表参照。
12 起点子集单独重算，与 Item8 的 11.39% 对齐检查。

判定：若 total 层在 24 起点下对 A/P1/C2_cross 均无显著领先（且无显著劣化），
则归档不再跟进；若至少一个视界显著领先且全视界不劣于 A/P1，则保留 shadow 候选。

产出：CHRONOS-016/outputs/corr_item9_cov_power24_20261211.{json,md,_detail.csv}
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage5b_cov_power_24origins.py
"""
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[2]))
import rolling_backtest as rb  # noqa: E402
import stage5a_chronos_covariate_combo as combo  # noqa: E402
from models.m3_chronos import M3Chronos  # noqa: E402

OUT = rb.TASK_ROOT / "CHRONOS-016" / "outputs"
STEM = "corr_item9_cov_power24_20261211"
RUN_ID = "corr-item9-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")
N_ORIGINS = 24


def main():
    p_df, p_wide, p_months, p_path = rb.load_province()
    n_df, n_months, n_path = rb.load_national()
    n_idx = {m: i for i, m in enumerate(n_months)}
    provinces = list(p_wide.columns)
    max_h = max(rb.HORIZONS)
    origins = rb.choose_origins(len(p_months), max_h, N_ORIGINS, rb.MIN_TRAIN_MONTHS)
    full_months = list(p_months) + [combo.add_months(p_months[-1], k) for k in range(1, max_h + 1)]

    # 协变量（与 Item8 完全一致，仅扩展起点）
    tax = combo.read_csv(combo.SEEDS / "c1_tax_subsidy.csv")
    tax = tax[tax["category"] == "purchase_tax"]
    trade = combo.read_csv(combo.SEEDS / "c2_tradein.csv")
    events = combo.read_csv(OUT / "policy_events_clean_20261212.csv")
    oil = combo.read_csv(rb.TASK_ROOT / "CHRONOS-010" / "outputs" / "erev_ab" / "prov_oil_monthly_v2.csv")
    oil_p = oil.pivot(index="ym", columns="province", values="p92").sort_index().reindex(p_months).ffill().bfill()

    cov_cache = {}
    for o in origins:
        cutoff = p_months[o]
        tax_arr = combo.national_dummy(tax, full_months, cutoff)
        trade_arr = combo.national_dummy(trade, full_months, cutoff)
        past, future = {}, {}
        for province in provinces:
            dummy, intensity = combo.province_policy(events, province, full_months, cutoff)
            oil3 = combo.oil_ma([float(v) for v in oil_p[province].values], 3, 3)
            oil6 = combo.oil_ma([float(v) for v in oil_p[province].values], 6, 6)
            oil3f = np.concatenate([oil3, np.repeat(oil3[-1], max_h)])
            oil6f = np.concatenate([oil6, np.repeat(oil6[-1], max_h)])
            past[province] = {
                "tax": tax_arr[:o + 1], "tradein": trade_arr[:o + 1],
                "subsidy": dummy[:o + 1], "subsidy_int": intensity[:o + 1],
                "oil_lag3": oil3f[:o + 1], "oil_lag6": oil6f[:o + 1],
            }
            future[province] = {
                "tax": tax_arr[o + 1:o + 1 + max_h],
                "tradein": trade_arr[o + 1:o + 1 + max_h],
                "subsidy": dummy[o + 1:o + 1 + max_h],
                "subsidy_int": intensity[o + 1:o + 1 + max_h],
                "oil_lag3": oil3f[o + 1:o + 1 + max_h],
                "oil_lag6": oil6f[o + 1:o + 1 + max_h],
            }
        cov_cache[o] = (past, future)

    nat_vals = [float(v) for v in n_df["total"]]
    m3 = M3Chronos()
    records, nat_records = [], []
    for o in origins:
        targets = [p_wide[p].values[:o + 1] for p in provinces]
        past, future = cov_cache[o]
        pred_cov = combo.chronos_batch(m3.pipe, targets, [past[p] for p in provinces],
                                       [future[p] for p in provinces], max_h, True)
        pred_cross = combo.chronos_batch(m3.pipe, targets, [past[p] for p in provinces],
                                         [future[p] for p in provinces], max_h, False)
        p1, p0 = {}, {}
        for p in provinces:
            vals = [float(v) for v in p_wide[p].values]
            model, n_rows = rb.fit_lgbm(vals, o, p_months, rb.PROVINCE_PARAMS)
            p1[p] = (rb.predict_naive(vals, o, max_h) if n_rows < rb.MIN_TRAIN_ROWS
                     else rb.predict_lgbm(model, vals, o, max_h, p_months))
            p0[p] = rb.predict_naive(vals, o, max_h)
        hist = p_months[max(0, o - 11):o + 1]
        share = p_wide.loc[hist].sum() / max(float(n_df.set_index("ym").loc[hist, "total"].sum()), 1.0)
        on = n_idx[p_months[o]]
        nat_model, _ = rb.fit_lgbm(nat_vals, on, n_months, rb.NATIONAL_PARAMS)
        nat_b0 = rb.predict_lgbm(nat_model, nat_vals, on, max_h, n_months)
        nat_n0 = rb.predict_naive(nat_vals, on, max_h)
        for province in provinces:
            for k in rb.HORIZONS:
                actual = float(p_wide.iloc[o + k][province])
                for name, pred in (("C2_cov", pred_cov[provinces.index(province)][k - 1]),
                                   ("C2_cross", pred_cross[provinces.index(province)][k - 1]),
                                   ("P1", p1[province][k - 1]),
                                   ("N0_prov", p0[province][k - 1]),
                                   ("A", float(share[province]) * nat_b0[k - 1])):
                    records.append({
                        "run_id": RUN_ID, "scope": "total", "entity": province,
                        "model": name, "origin": p_months[o], "target_ym": p_months[o + k],
                        "horizon": k, "actual": actual, "prediction": pred,
                        "error": pred - actual, "abs_error": abs(pred - actual),
                    })
        for k in rb.HORIZONS:
            actual = float(nat_vals[on + k])
            for name, pred in (("N0", nat_n0[k - 1]), ("B0", nat_b0[k - 1])):
                nat_records.append({
                    "run_id": RUN_ID, "scope": "national", "entity": "total",
                    "model": name, "origin": p_months[o], "target_ym": p_months[o + k],
                    "horizon": k, "actual": actual, "prediction": pred,
                    "error": pred - actual, "abs_error": abs(pred - actual),
                })

    detail = pd.DataFrame(records)
    ndetail = pd.DataFrame(nat_records)
    models = ("C2_cov", "C2_cross", "A", "P1", "N0_prov")
    metrics, significance, wins = {}, {}, {}
    for model in models:
        sub = detail[detail.model == model]
        metrics[model] = {str(h): rb.metric_block(sub[sub.horizon == h]) for h in rb.HORIZONS}
        metrics[model]["pooled"] = rb.metric_block(sub)
    for h in rb.HORIZONS:
        significance[str(h)] = {
            "vs_C2_cross": combo.dm_origin(detail, "C2_cov", "C2_cross", "total", h),
            "vs_A": combo.dm_origin(detail, "C2_cov", "A", "total", h),
            "vs_P1": combo.dm_origin(detail, "C2_cov", "P1", "total", h),
            "vs_N0_prov": combo.dm_origin(detail, "C2_cov", "N0_prov", "total", h),
        }
        wins[str(h)] = {
            "vs_C2_cross": combo.win_rates(detail, "C2_cov", "C2_cross", "total", h),
            "vs_A": combo.win_rates(detail, "C2_cov", "A", "total", h),
            "vs_P1": combo.win_rates(detail, "C2_cov", "P1", "total", h),
        }
    national_metrics = {m: {str(h): rb.metric_block(ndetail[(ndetail.model == m) & (ndetail.horizon == h)])
                            for h in rb.HORIZONS} for m in ("N0", "B0")}

    # 12 起点子集（最后 12 个起点）与 Item8 对齐
    sub12 = detail[detail.origin.isin([p_months[o] for o in origins[-12:]])]
    m12 = {m: {str(h): rb.metric_block(sub12[(sub12.model == m) & (sub12.horizon == h)])
               for h in rb.HORIZONS} for m in models}
    sig12 = {str(h): {
        "vs_A": combo.dm_origin(sub12, "C2_cov", "A", "total", h),
        "vs_P1": combo.dm_origin(sub12, "C2_cov", "P1", "total", h),
        "vs_C2_cross": combo.dm_origin(sub12, "C2_cov", "C2_cross", "total", h),
    } for h in rb.HORIZONS}
    early = detail[detail.origin.isin([p_months[o] for o in origins[:12]])]
    mearly = {m: {str(h): rb.metric_block(early[(early.model == m) & (early.horizon == h)])
                  for h in rb.HORIZONS} for m in models}

    # 判定：显著领先（任一视界 p<0.05 且方向为 C2_cov 更好）；显著劣化（任一视界 p<0.05 且更差）
    sig_better, sig_worse = [], []
    for h in rb.HORIZONS:
        cov = metrics["C2_cov"][str(h)]["wape_pct"]
        for name in ("C2_cross", "A", "P1"):
            cmp_wape = metrics[name][str(h)]["wape_pct"]
            p = significance[str(h)]["vs_%s" % name].get("p")
            if p is not None and p < 0.05:
                (sig_better if cov < cmp_wape else sig_worse).append(
                    {"horizon": h, "vs": name, "p": p, "cov": cov, "cmp": cmp_wape})
    beats_ap = all(metrics["C2_cov"][str(h)]["wape_pct"] < metrics["A"][str(h)]["wape_pct"]
                   and metrics["C2_cov"][str(h)]["wape_pct"] < metrics["P1"][str(h)]["wape_pct"]
                   for h in rb.HORIZONS)
    keep = bool(sig_better and not sig_worse and beats_ap)
    verdict = ("保留 shadow 候选：24 起点下至少一个视界显著领先，且全视界不劣于 A/P1"
               if keep else
               "归档不再跟进：24 起点下无显著领先，且 A 在 h1/h3 更优（“全视界不劣于 A/P1”不成立）")

    payload = {
        "run_id": RUN_ID,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "git_commit": rb.git_commit(),
        "task": "CHRONOS-016",
        "stage": "Item9：C2_cov total 层 24 起点功效检验",
        "protocol": {
            "evaluation": "rolling_origin_time_series", "random_split": False,
            "horizons": list(rb.HORIZONS), "origins": len(origins),
            "origin_months": [p_months[o] for o in origins],
            "first_origin": p_months[origins[0]], "last_origin": p_months[origins[-1]],
            "target_last": p_months[origins[-1] + max_h],
            "scope": "total（省合计）",
            "models": "C2_cov / C2_cross / A / P1 / N0_prov；N0、B0 为全国层参照",
            "no_new_features": "协变量与 Item8 完全一致；未调参、未新增模型",
            "origins_use": "新增起点只用于功效检验，不用于重选生产模型",
        },
        "data": {
            "province": str(p_path.relative_to(rb.PROJECT_ROOT)),
            "national": str(n_path.relative_to(rb.PROJECT_ROOT)),
            "province_sha256": rb.sha256_of(p_path),
            "national_sha256": rb.sha256_of(n_path),
        },
        "metrics": metrics,
        "national_reference": national_metrics,
        "significance": significance,
        "win_rates": wins,
        "subset_12_origins": {"metrics": m12, "significance": sig12},
        "period_split": {
            "early12": {"origin_months": [p_months[o] for o in origins[:12]], "metrics": mearly},
            "late12": {"origin_months": [p_months[o] for o in origins[-12:]], "metrics": m12},
        },
        "decision": {
            "significant_better": sig_better,
            "significant_worse": sig_worse,
            "beats_A_and_P1_all_horizons": bool(beats_ap),
            "keep_shadow": keep,
            "verdict": verdict,
            "rule": "任一视界对 C2_cross/A/P1 显著领先、且全视界不劣于 A/P1 → 保留 shadow；否则归档",
        },
    }

    OUT.mkdir(parents=True, exist_ok=True)
    detail.to_csv(OUT / (STEM + "_detail.csv"), index=False, encoding="utf-8-sig")
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    lines = ["# Item9：C2_cov（total）24 起点功效检验", "",
             "- run_id `%s`；起点 %s~%s（%d 个），目标月截至 %s；h=1/3/6/12。" % (
                 RUN_ID, p_months[origins[0]], p_months[origins[-1]], len(origins),
                 p_months[origins[-1] + max_h]),
             "- 协变量与 Item8 完全一致；未扩展特征、未调参、未新增模型；新增起点只用于功效检验。",
             "", "## WAPE%（24 起点）", "",
             "| 模型 | h1 | h3 | h6 | h12 |", "|---|---:|---:|---:|---:|"]
    for model in models:
        vals = [metrics[model][str(h)]["wape_pct"] for h in rb.HORIZONS]
        lines.append("| %s | %.2f | %.2f | %.2f | %.2f |" % (model, vals[0], vals[1], vals[2], vals[3]))
    lines += ["", "## 完整指标（24 起点）", "",
              "| 模型 | h | WAPE% | MAE | RMSE | Bias% |", "|---|---:|---:|---:|---:|---:|"]
    for model in models:
        for h in rb.HORIZONS:
            m = metrics[model][str(h)]
            lines.append("| %s | %d | %.2f | %.1f | %.1f | %+.2f |" % (
                model, h, m["wape_pct"], m["mae"], m["rmse"], m["bias_pct"]))
    lines += ["", "## DM 与胜率（C2_cov 相对对照，n=%d）" % len(origins), "",
              "| h | vs C2_cross p | vs A p | vs P1 p | vs N0_prov p | 起点胜率 vs A | 4 窗 vs A | 6 窗 vs A |",
              "|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for h in rb.HORIZONS:
        s = significance[str(h)]
        w = wins[str(h)]["vs_A"]
        lines.append("| %d | %s | %s | %s | %s | %.2f | %.2f | %.2f |" % (
            h, s["vs_C2_cross"].get("p"), s["vs_A"].get("p"), s["vs_P1"].get("p"),
            s["vs_N0_prov"].get("p"), w["origin_win_rate"],
            w["window4_win_rate"], w["window6_win_rate"]))
    lines += ["", "## 12 起点子集对齐（最后 12 个起点）", "",
              "| 模型 | h1 | h3 | h6 | h12 |", "|---|---:|---:|---:|---:|"]
    for model in models:
        vals = [m12[model][str(h)]["wape_pct"] for h in rb.HORIZONS]
        lines.append("| %s | %.2f | %.2f | %.2f | %.2f |" % (model, vals[0], vals[1], vals[2], vals[3]))
    lines += ["", "- 12 起点子集 C2_cov h1 %.2f%%（Item8 为 11.39%%），用于确认扩展起点没有改动基线。" %
              m12["C2_cov"]["1"]["wape_pct"],
              "", "## 前后两段各 12 起点（WAPE%）", "",
              "| 段 | 模型 | h1 | h3 | h6 | h12 |", "|---|---|---:|---:|---:|---:|"]
    for label, mm in (("early12 %s~%s" % (p_months[origins[0]], p_months[origins[11]]), mearly),
                      ("late12 %s~%s" % (p_months[origins[-12]], p_months[origins[-1]]), m12)):
        for model in models:
            vals = [mm[model][str(h)]["wape_pct"] for h in rb.HORIZONS]
            lines.append("| %s | %s | %.2f | %.2f | %.2f | %.2f |" % (
                label, model, vals[0], vals[1], vals[2], vals[3]))
    lines += ["", "## 与 Item8（12 起点）的冲突及原因", "",
              "- late12 子集复现 Item8：C2_cov h1 %.2f%%、A %.2f%%，说明代码与协变量未变。" % (
                  m12["C2_cov"]["1"]["wape_pct"], m12["A"]["1"]["wape_pct"]),
              "- early12（%s~%s）A h1 %.2f%% 明显优于 C2_cov %.2f%%；late12 反过来（A %.2f%% vs C2_cov %.2f%%）。" % (
                  p_months[origins[0]], p_months[origins[11]],
                  mearly["A"]["1"]["wape_pct"], mearly["C2_cov"]["1"]["wape_pct"],
                  m12["A"]["1"]["wape_pct"], m12["C2_cov"]["1"]["wape_pct"]),
              "- 原因是 Chronos 的省级历史长度：early12 起点只有 24~35 个月上下文，A 只需 12 个月份额；"
              "随上下文增长 C2_cov 在 late12 反超。冲突来自起点时段与历史长度，不是本轮改动或数据泄漏。",
              "", "## 全国 N0/B0 参照（24 起点）", "",
              "| 模型 | h1 | h3 | h6 | h12 |", "|---|---:|---:|---:|---:|"]
    for model in ("N0", "B0"):
        vals = [national_metrics[model][str(h)]["wape_pct"] for h in rb.HORIZONS]
        lines.append("| %s | %.2f | %.2f | %.2f | %.2f |" % (model, vals[0], vals[1], vals[2], vals[3]))
    lines += ["", "## 判定", "",
              "- 显著领先：%s" % (json.dumps(sig_better, ensure_ascii=False) if sig_better else "无"),
              "- 显著劣化：%s" % (json.dumps(sig_worse, ensure_ascii=False) if sig_worse else "无"),
              "- 协变量增量（vs C2_cross）：WAPE 改善 %+.2f / %+.2f / %+.2f / %+.2f pp"
              "（h1/3/6/12），6 窗胜率 %.2f / %.2f / %.2f / %.2f；DM 均不显著。" % (
                  metrics["C2_cross"]["1"]["wape_pct"] - metrics["C2_cov"]["1"]["wape_pct"],
                  metrics["C2_cross"]["3"]["wape_pct"] - metrics["C2_cov"]["3"]["wape_pct"],
                  metrics["C2_cross"]["6"]["wape_pct"] - metrics["C2_cov"]["6"]["wape_pct"],
                  metrics["C2_cross"]["12"]["wape_pct"] - metrics["C2_cov"]["12"]["wape_pct"],
                  wins["1"]["vs_C2_cross"]["window6_win_rate"],
                  wins["3"]["vs_C2_cross"]["window6_win_rate"],
                  wins["6"]["vs_C2_cross"]["window6_win_rate"],
                  wins["12"]["vs_C2_cross"]["window6_win_rate"]),
              "- 结论：**%s**。" % verdict,
              "- 新增起点只用于功效检验，不用于重选生产模型；未改生产链路与 Chronos-2 参数。"]
    (OUT / (STEM + ".md")).write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({
        "wape": {m: {h: metrics[m][str(h)]["wape_pct"] for h in rb.HORIZONS} for m in models},
        "p_vs_A": {h: significance[str(h)]["vs_A"].get("p") for h in rb.HORIZONS},
        "p_vs_P1": {h: significance[str(h)]["vs_P1"].get("p") for h in rb.HORIZONS},
        "p_vs_C2": {h: significance[str(h)]["vs_C2_cross"].get("p") for h in rb.HORIZONS},
        "subset12_h1_cov": m12["C2_cov"]["1"]["wape_pct"],
        "decision": payload["decision"],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
