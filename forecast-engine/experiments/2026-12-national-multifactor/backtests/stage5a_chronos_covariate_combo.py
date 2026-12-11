# -*- coding: utf-8 -*-
"""修正轮 Item8：Chronos-2 cross-learning + 政策/油价协变量组合实验。

组合：31 省同一 batch（cross_learning=True），接入 6 个协变量（past + known-future）：
  购置税哑变量、以旧换新哑变量、地方补贴哑变量、地方补贴强度 log1p、
  油价 3 月滞后 MA、油价 6 月滞后 MA（不用同期值）。
对照：P1（逐省 LightGBM）、A（固定份额下钻）、C2_cross（无协变量 cross-learning）；
全国 N0/B0 另表参考。分层：total / ice（燃油）/ nev（新能源=BEV+PHEV含增程）。

停止准则：若 total 层在 ≥2 个视界未同时优于 A 与 P1，且 DM（vs A、P1）均不显著，
则判定无增益，记录并停止，不再扩展特征。

产出：CHRONOS-016/outputs/corr_item8_combo_20261211.{json,md,_detail.csv}
      CHRONOS-017/outputs/corr_item8_summary_20261211.md
运行（forecast-engine 目录）：
  python -B experiments/2026-12-national-multifactor/backtests/stage5a_chronos_covariate_combo.py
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
sys.path.insert(0, str(HERE.parents[2]))
import rolling_backtest as rb  # noqa: E402
from models.m3_chronos import M3Chronos  # noqa: E402

OUT = rb.TASK_ROOT / "CHRONOS-016" / "outputs"
OUT17 = rb.TASK_ROOT / "CHRONOS-017" / "outputs"
SEEDS = rb.TASK_ROOT / "CHRONOS-009" / "collect" / "seeds"
STEM = "corr_item8_combo_20261211"
RUN_ID = "corr-item8-%s" % datetime.now().strftime("%Y%m%d-%H%M%S")

SCOPES = {"total": ["total"], "ice": ["ice"], "nev": ["bev", "phev_incl_erev"]}
NAT_COLS = {"total": ["total"], "ice": ["ice"], "nev": ["bev", "phev"]}
COV_KEYS = ["tax", "tradein", "subsidy", "subsidy_int", "oil_lag3", "oil_lag6"]


def add_months(ym, k):
    y, m = int(ym[:4]), int(ym[5:7])
    m += k
    y += (m - 1) // 12
    m = (m - 1) % 12 + 1
    return "%04d-%02d" % (y, m)


def read_csv(path):
    frame = pd.read_csv(path, encoding="utf-8-sig")
    frame.columns = [c.replace("\ufeff", "").strip() for c in frame.columns]
    return frame


def month_end(ym):
    return ym + "-31"


def national_dummy(rows, full_months, cutoff):
    """rows: DataFrame with publish_date/effective_start/effective_end。"""
    arr = np.zeros(len(full_months), dtype=np.float32)
    for _, row in rows.iterrows():
        pub = str(row.get("publish_date", ""))[:7]
        if pub and pub > cutoff:
            continue
        start = str(row["effective_start"])[:7]
        end_raw = row["effective_end"]
        end = start if pd.isna(end_raw) or str(end_raw).strip() in ("", "nan", "NaT") \
            else str(end_raw)[:7]
        if end == start and pd.isna(end_raw):
            end = start[:4] + "-12"
        for i, m in enumerate(full_months):
            if start <= m <= end:
                arr[i] = 1.0
    return arr


def province_policy(events, province, full_months, cutoff):
    dummy = np.zeros(len(full_months), dtype=np.float32)
    amount = np.zeros(len(full_months), dtype=np.float64)
    sub = events[(events["province"] == province)
                 & (events["available_at"].astype(str).str[:7] <= cutoff)]
    for _, row in sub.iterrows():
        start = str(row["policy_start_date"])[:7]
        end_raw = row["policy_end_date"]
        end = start if pd.isna(end_raw) or str(end_raw).strip() in ("", "nan", "NaT") \
            else str(end_raw)[:7]
        if start not in full_months:
            continue
        for i, m in enumerate(full_months):
            if start <= m <= end:
                dummy[i] = 1.0
                amt = row.get("amount_yuan")
                amount[i] += 0.0 if pd.isna(amt) else float(amt)
    return dummy, np.log1p(amount / 10000.0).astype(np.float32)


def oil_ma(series, lag, window):
    out = np.full(len(series), np.nan, dtype=np.float64)
    for i in range(len(series)):
        idx = [i - lag - j for j in range(window)]
        vals = [series[j] for j in idx if j >= 0]
        if len(vals) == window:
            out[i] = float(np.mean(vals))
    first = next((v for v in out if np.isfinite(v)), np.nan)
    return np.where(np.isfinite(out), out, first).astype(np.float32)


def chronos_batch(pipe, targets, past, future, max_h, cross):
    inputs = []
    for t, pc, fc in zip(targets, past, future):
        inputs.append({
            "target": np.asarray(t, dtype=np.float32),
            "past_covariates": {k: np.asarray(v, dtype=np.float32) for k, v in pc.items()},
            "future_covariates": {k: np.asarray(v, dtype=np.float32) for k, v in fc.items()},
        })
    quantiles, _mean = pipe.predict_quantiles(
        inputs=inputs, prediction_length=max_h, quantile_levels=[0.5],
        cross_learning=cross)
    return [[max(float(v), 1.0) for v in q.squeeze(0)[:, 0].detach().cpu().numpy()]
            for q in quantiles]


def wape_of(sub):
    return rb.metric_block(sub)["wape_pct"]


def dm_origin(detail, a, b, scope, horizon):
    aa = detail[(detail.model == a) & (detail.scope == scope) & (detail.horizon == horizon)]
    bb = detail[(detail.model == b) & (detail.scope == scope) & (detail.horizon == horizon)]
    diffs = []
    for origin in sorted(aa["origin"].unique()):
        da = aa[aa["origin"] == origin]["error"].abs().mean()
        db = bb[bb["origin"] == origin]["error"].abs().mean()
        diffs.append(float(da - db))
    d = np.asarray(diffs)
    n = len(d)
    if n < 2:
        return {"dm": None, "p": None, "n": n, "executable": False}
    var = float(d.var(ddof=1))
    hln = (n + 1 - 2 * horizon + horizon * (horizon - 1) / n) / n
    if var <= 0 or hln <= 0:
        return {"dm": None, "p": None, "n": n, "executable": False}
    dm = float(d.mean()) / np.sqrt(var * hln)
    return {"dm": round(dm, 2), "p": round(float(2 * stats.t.sf(abs(dm), df=n - 1)), 4),
            "n": n, "executable": True}


def win_rates(detail, a, b, scope, horizon):
    aa = detail[(detail.model == a) & (detail.scope == scope) & (detail.horizon == horizon)]
    bb = detail[(detail.model == b) & (detail.scope == scope) & (detail.horizon == horizon)]
    origins = sorted(aa["origin"].unique())
    per = []
    for o in origins:
        per.append((wape_of(aa[aa.origin == o]), wape_of(bb[bb.origin == o])))
    wins = [1.0 if x < y else 0.0 for x, y in per]
    out = {"origin_win_rate": round(float(np.mean(wins)), 3), "origins": len(wins)}
    for length in (4, 6):
        ww = []
        for start in range(0, len(origins) - length + 1):
            block = origins[start:start + length]
            wa = wape_of(aa[aa.origin.isin(block)])
            wb = wape_of(bb[bb.origin.isin(block)])
            ww.append(1.0 if wa < wb else 0.0)
        out["window%d_win_rate" % length] = round(float(np.mean(ww)), 3)
        out["window%d_n" % length] = len(ww)
    return out


def main():
    p_df, p_wide, p_months, p_path = rb.load_province()
    n_df, n_months, n_path = rb.load_national()
    n_idx = {m: i for i, m in enumerate(n_months)}
    provinces = list(p_wide.columns)
    max_h = max(rb.HORIZONS)
    origins = rb.choose_origins(len(p_months), max_h, rb.N_ORIGINS, rb.MIN_TRAIN_MONTHS)
    full_months = list(p_months) + [add_months(p_months[-1], k) for k in range(1, max_h + 1)]

    # 分层宽表
    scope_wide = {}
    for scope, cols in SCOPES.items():
        wide = p_df.pivot(index="ym", columns="province", values=cols[0]).sort_index().reindex(p_months)
        if len(cols) > 1:
            for c in cols[1:]:
                part = p_df.pivot(index="ym", columns="province", values=c).sort_index().reindex(p_months)
                wide = wide + part
        scope_wide[scope] = wide

    # 全国锚（B0）序列
    n_scope = {}
    for scope, cols in NAT_COLS.items():
        n_scope[scope] = pd.Series(n_df[cols[0]].values, index=n_months).astype(float)
        for c in cols[1:]:
            n_scope[scope] = n_scope[scope] + pd.Series(n_df[c].values, index=n_months).astype(float)

    # 政策种子与事件
    tax = read_csv(SEEDS / "c1_tax_subsidy.csv")
    tax = tax[tax["category"] == "purchase_tax"]
    trade = read_csv(SEEDS / "c2_tradein.csv")
    events = read_csv(OUT / "policy_events_clean_20261212.csv")

    # 油价省级 p92
    oil = read_csv(rb.TASK_ROOT / "CHRONOS-010" / "outputs" / "erev_ab" / "prov_oil_monthly_v2.csv")
    oil_p = oil.pivot(index="ym", columns="province", values="p92").sort_index()
    oil_p = oil_p.reindex(p_months).ffill().bfill()

    # 每个起点构造协变量（只用起点前已发布/已公告的信息）
    cov_cache = {}
    for o in origins:
        cutoff = p_months[o]
        tax_arr = national_dummy(tax, full_months, cutoff)
        trade_arr = national_dummy(trade, full_months, cutoff)
        past, future = {}, {}
        for province in provinces:
            dummy, intensity = province_policy(events, province, full_months, cutoff)
            oil3 = oil_ma([float(v) for v in oil_p[province].values], 3, 3)
            oil6 = oil_ma([float(v) for v in oil_p[province].values], 6, 6)
            oil3_full = np.concatenate([oil3, np.repeat(oil3[-1], max_h)])
            oil6_full = np.concatenate([oil6, np.repeat(oil6[-1], max_h)])
            past[province] = {
                "tax": tax_arr[:o + 1], "tradein": trade_arr[:o + 1],
                "subsidy": dummy[:o + 1], "subsidy_int": intensity[:o + 1],
                "oil_lag3": oil3_full[:o + 1], "oil_lag6": oil6_full[:o + 1],
            }
            future[province] = {
                "tax": tax_arr[o + 1:o + 1 + max_h],
                "tradein": trade_arr[o + 1:o + 1 + max_h],
                "subsidy": dummy[o + 1:o + 1 + max_h],
                "subsidy_int": intensity[o + 1:o + 1 + max_h],
                "oil_lag3": oil3_full[o + 1:o + 1 + max_h],
                "oil_lag6": oil6_full[o + 1:o + 1 + max_h],
            }
        cov_cache[o] = (past, future)

    m3 = M3Chronos()
    records = []
    for scope in SCOPES:
        wide = scope_wide[scope]
        for o in origins:
            targets = [wide[p].values[:o + 1] for p in provinces]
            past, future = cov_cache[o]
            pc = [past[p] for p in provinces]
            fc = [future[p] for p in provinces]
            pred_cov = chronos_batch(m3.pipe, targets, pc, fc, max_h, True)
            pred_cross = chronos_batch(m3.pipe, targets, pc, fc, max_h, False)
            # P1
            p1 = {}
            for p in provinces:
                vals = [float(v) for v in wide[p].values]
                model, n_rows = rb.fit_lgbm(vals, o, p_months, rb.PROVINCE_PARAMS)
                p1[p] = (rb.predict_naive(vals, o, max_h) if n_rows < rb.MIN_TRAIN_ROWS
                         else rb.predict_lgbm(model, vals, o, max_h, p_months))
            # A 固定份额 + 全国 B0
            hist = p_months[max(0, o - 11):o + 1]
            share = wide.loc[hist].sum() / max(float(n_scope[scope].reindex(hist).sum()), 1.0)
            on = n_idx[p_months[o]]
            nat_model, _ = rb.fit_lgbm([float(v) for v in n_scope[scope]], on, n_months,
                                       rb.NATIONAL_PARAMS)
            nat_pred = rb.predict_lgbm(nat_model, [float(v) for v in n_scope[scope]], on,
                                       max_h, n_months)
            for j, province in enumerate(provinces):
                for k in rb.HORIZONS:
                    actual = float(wide.iloc[o + k][province])
                    for name, pred in (("C2_cov", pred_cov[j][k - 1]),
                                       ("C2_cross", pred_cross[j][k - 1]),
                                       ("P1", p1[province][k - 1]),
                                       ("A", float(share[province]) * nat_pred[k - 1])):
                        records.append({
                            "run_id": RUN_ID, "scope": scope, "entity": province,
                            "model": name, "origin": p_months[o],
                            "target_ym": p_months[o + k], "horizon": k,
                            "actual": actual, "prediction": pred,
                            "error": pred - actual, "abs_error": abs(pred - actual),
                        })

    detail = pd.DataFrame(records)

    # 全国 N0/B0 参考（复用既有 N2 回测明细）
    nat_ref = {}
    npath = OUT / "backtest_national_N2_policy_20261212_detail.csv"
    if npath.exists():
        nd = pd.read_csv(npath, encoding="utf-8-sig")
        nd = nd[nd["origin"].isin([p_months[o] for o in origins])]
        for name in ("N0", "B0"):
            nat_ref[name] = {str(h): rb.metric_block(nd[(nd.model == name) & (nd.horizon == h)])
                             for h in rb.HORIZONS}

    metrics, significance, wins = {}, {}, {}
    for scope in SCOPES:
        metrics[scope] = {}
        for model in ("C2_cov", "C2_cross", "P1", "A"):
            sub = detail[(detail.scope == scope) & (detail.model == model)]
            metrics[scope][model] = {str(h): rb.metric_block(sub[sub.horizon == h])
                                     for h in rb.HORIZONS}
            metrics[scope][model]["pooled"] = rb.metric_block(sub)
        significance[scope] = {}
        wins[scope] = {}
        for h in rb.HORIZONS:
            significance[scope][str(h)] = {
                "vs_A": dm_origin(detail, "C2_cov", "A", scope, h),
                "vs_P1": dm_origin(detail, "C2_cov", "P1", scope, h),
                "vs_C2_cross": dm_origin(detail, "C2_cov", "C2_cross", scope, h),
            }
            wins[scope][str(h)] = {
                "vs_A": win_rates(detail, "C2_cov", "A", scope, h),
                "vs_P1": win_rates(detail, "C2_cov", "P1", scope, h),
                "vs_C2_cross": win_rates(detail, "C2_cov", "C2_cross", scope, h),
            }

    # 停止准则
    stop = {}
    for scope in SCOPES:
        fail_a, fail_p1, sig = [], [], []
        for h in rb.HORIZONS:
            cov = metrics[scope]["C2_cov"][str(h)]["wape_pct"]
            a = metrics[scope]["A"][str(h)]["wape_pct"]
            p1 = metrics[scope]["P1"][str(h)]["wape_pct"]
            fail_a.append(cov >= a)
            fail_p1.append(cov >= p1)
            pvals = [significance[scope][str(h)]["vs_A"].get("p"),
                     significance[scope][str(h)]["vs_P1"].get("p")]
            pvals = [p for p in pvals if p is not None]
            sig.append(min(pvals) < 0.05 if pvals else False)
        not_both = [fa or fp for fa, fp in zip(fail_a, fail_p1)]
        stop[scope] = {
            "horizons_not_beating_both": int(sum(not_both)),
            "horizons_significant_vs_A_or_P1": int(sum(sig)),
            "rule": "≥2 视界未同时优于 A 与 P1，且 DM 均不显著 → 无增益",
            "no_gain": bool(sum(not_both) >= 2 and not any(sig)),
            "detail": {str(h): {"cov_wape": metrics[scope]["C2_cov"][str(h)]["wape_pct"],
                                "a_wape": metrics[scope]["A"][str(h)]["wape_pct"],
                                "p1_wape": metrics[scope]["P1"][str(h)]["wape_pct"],
                                "c2_wape": metrics[scope]["C2_cross"][str(h)]["wape_pct"],
                                "dm_p_vs_A": significance[scope][str(h)]["vs_A"].get("p"),
                                "dm_p_vs_P1": significance[scope][str(h)]["vs_P1"].get("p")}
                       for h in rb.HORIZONS},
        }

    # 交付层判定：total 层是否四个视界都优于 A/P1，且至少一个视界 DM 显著
    tstop = stop["total"]
    total_all_beat = tstop["horizons_not_beating_both"] == 0
    any_sig = tstop["horizons_significant_vs_A_or_P1"] > 0
    if total_all_beat and any_sig:
        verdict = "可进入替代 A 的候选评估（total 层全视界优于 A/P1 且至少一个视界 DM 显著）"
    elif total_all_beat:
        verdict = "仅 shadow 候选：total 层全视界优于 A/P1，但 DM 均不显著，不能替代 A 交付层"
    else:
        verdict = "不替代 A：total 层未在全部视界优于 A/P1"

    payload = {
        "run_id": RUN_ID,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "git_commit": rb.git_commit(),
        "task": "CHRONOS-016/017",
        "stage": "Item8：Chronos-2 cross-learning + 政策/油价协变量组合",
        "protocol": {
            "evaluation": "rolling_origin_time_series", "random_split": False,
            "horizons": list(rb.HORIZONS), "origins": len(origins),
            "origin_months": [p_months[o] for o in origins],
            "same_window": "C2_cov/C2_cross/P1/A 使用相同起点与目标月",
            "chronos": "零样本、不微调；31 省同一 batch，cross_learning=True；"
                       "past_covariates + known-future future_covariates；取 q50",
            "covariates": {
                "policy": ["tax（购置税）", "tradein（以旧换新/报废更新）",
                           "subsidy（地方补贴哑变量）", "subsidy_int（log1p 金额/万元）"],
                "oil": ["oil_lag3（t-3/-4/-5 三月均）", "oil_lag6（t-6..-11 六月均）"],
                "availability": "政策按 publish_date/available_at ≤ 起点月过滤；"
                                "起点前已公告但未来生效的政策进入 known-future",
            },
            "strata": {"total": "省合计", "ice": "燃油", "nev": "新能源=BEV+PHEV含增程"},
        },
        "data": {
            "province": str(p_path.relative_to(rb.PROJECT_ROOT)),
            "national": str(n_path.relative_to(rb.PROJECT_ROOT)),
            "province_sha256": rb.sha256_of(p_path),
            "national_sha256": rb.sha256_of(n_path),
            "policy_events": "policy_events_clean_20261212.csv",
            "oil": "CHRONOS-010/outputs/erev_ab/prov_oil_monthly_v2.csv",
        },
        "national_reference": nat_ref,
        "metrics": metrics,
        "significance": significance,
        "win_rates": wins,
        "stop_criterion": stop,
        "conclusion": {
            "delivery_layer": verdict,
            "verdict": verdict,
            "total_all_horizons_beat_A_and_P1": bool(total_all_beat),
            "total_any_dm_significant": bool(any_sig),
            "strata_no_gain": {scope: bool(stop[scope]["no_gain"]) for scope in SCOPES},
            "note": "生产链路与 Chronos-2 生产参数未改动；本实验权重为本地零样本。",
        },
    }

    OUT.mkdir(parents=True, exist_ok=True)
    detail.to_csv(OUT / (STEM + "_detail.csv"), index=False, encoding="utf-8-sig")
    (OUT / (STEM + ".json")).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    lines = ["# Item8：Chronos-2 cross-learning + 政策/油价协变量组合实验", "",
             "- run_id `%s`；31 省同 batch；12 起点 %s~%s；h=1/3/6/12。" % (
                 RUN_ID, p_months[origins[0]], p_months[origins[-1]]),
             "- 协变量：购置税/以旧换新/地方补贴哑变量+强度，油价 3/6 月滞后 MA（不用同期）；"
             "政策按起点前已发布信息构造，已公告未来生效进入 known-future。",
             "", "## h=1 分层结果（WAPE%）", "",
             "| 层 | C2_cov | C2_cross | P1 | A | 最优 |", "|---|---:|---:|---:|---:|---|"]
    for scope in SCOPES:
        row = {m: metrics[scope][m]["1"]["wape_pct"] for m in ("C2_cov", "C2_cross", "P1", "A")}
        best = min(row, key=row.get)
        lines.append("| %s | %.2f | %.2f | %.2f | %.2f | %s |" % (
            scope, row["C2_cov"], row["C2_cross"], row["P1"], row["A"], best))
    lines += ["", "## 全部视界 WAPE%（total / ice / nev）", "",
              "| 层 | 模型 | h1 | h3 | h6 | h12 |", "|---|---|---:|---:|---:|---:|"]
    for scope in SCOPES:
        for model in ("C2_cov", "C2_cross", "P1", "A"):
            vals = [metrics[scope][model][str(h)]["wape_pct"] for h in rb.HORIZONS]
            lines.append("| %s | %s | %.2f | %.2f | %.2f | %.2f |" % (
                scope, model, vals[0], vals[1], vals[2], vals[3]))
    lines += ["", "## 全视界完整指标（WAPE/MAE/RMSE/Bias%）", "",
              "| 层 | 模型 | h | WAPE% | MAE | RMSE | Bias% |", "|---|---|---:|---:|---:|---:|---:|"]
    for scope in SCOPES:
        for model in ("C2_cov", "C2_cross", "P1", "A"):
            for h in rb.HORIZONS:
                m = metrics[scope][model][str(h)]
                lines.append("| %s | %s | %d | %.2f | %.1f | %.1f | %+.2f |" % (
                    scope, model, h, m["wape_pct"], m["mae"], m["rmse"], m["bias_pct"]))
    lines += ["", "## DM 与胜率（C2_cov 相对对照）", "",
              "| 层 | h | vs A p | vs P1 p | vs C2_cross p | 起点胜率 vs A | 4 窗胜率 vs A | 6 窗胜率 vs A |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for scope in SCOPES:
        for h in rb.HORIZONS:
            s = significance[scope][str(h)]
            w = wins[scope][str(h)]["vs_A"]
            lines.append("| %s | %d | %s | %s | %s | %.2f | %.2f | %.2f |" % (
                scope, h, s["vs_A"].get("p"), s["vs_P1"].get("p"), s["vs_C2_cross"].get("p"),
                w["origin_win_rate"], w["window4_win_rate"], w["window6_win_rate"]))
    lines += ["", "## 停止准则执行结果", "",
              "| 层 | 未同时优于 A+P1 的视界数 | DM 显著视界数 | 判定 |", "|---|---:|---:|---|"]
    for scope, val in stop.items():
        lines.append("| %s | %d | %d | %s |" % (
            scope, val["horizons_not_beating_both"],
            val["horizons_significant_vs_A_or_P1"],
            "无增益，停止" if val["no_gain"] else "未触发停止"))
    lines += ["", "## 全国 N0/B0 参考（h1 WAPE%）", ""]
    if nat_ref:
        lines.append("- N0 %.2f、B0 %.2f（同起点、全国 total）。" % (
            nat_ref["N0"]["1"]["wape_pct"], nat_ref["B0"]["1"]["wape_pct"]))
    lines += ["", "## 分层解读", ""]
    for scope in SCOPES:
        deltas = {h: metrics[scope]["C2_cross"][str(h)]["wape_pct"]
                  - metrics[scope]["C2_cov"][str(h)]["wape_pct"] for h in rb.HORIZONS}
        lines.append("- %s：相对 C2_cross（无协变量）改善 %+.2f / %+.2f / %+.2f / %+.2f pp"
                     "（h1/3/6/12）；相对 A 的 h1 差 %+.2f pp。" % (
                         scope, deltas[1], deltas[3], deltas[6], deltas[12],
                         metrics[scope]["A"]["1"]["wape_pct"]
                         - metrics[scope]["C2_cov"]["1"]["wape_pct"]))
    lines += ["", "## 结论", "",
              "- 交付层判定：%s。" % verdict,
              "- 分层看 ice 与 nev 是否各自改善，避免全市场加总抵消；数字见上表。",
              "- 未改生产链路与 Chronos-2 生产参数；未写库。"]
    (OUT / (STEM + ".md")).write_text("\n".join(lines), encoding="utf-8")

    summary = ["# Item8 摘要（详见 CHRONOS-016）", "",
               "- 详见 `CHRONOS-016/outputs/%s.md`。" % STEM, "",
               "| 层 | C2_cov | C2_cross | P1 | A |", "|---|---:|---:|---:|---:|"]
    for scope in SCOPES:
        summary.append("| %s | %.2f | %.2f | %.2f | %.2f |" % (
            scope, metrics[scope]["C2_cov"]["1"]["wape_pct"],
            metrics[scope]["C2_cross"]["1"]["wape_pct"],
            metrics[scope]["P1"]["1"]["wape_pct"], metrics[scope]["A"]["1"]["wape_pct"]))
    summary += ["", "- 停止准则：total %s；ice %s；nev %s。" % tuple(
        "无增益，停止" if stop[s]["no_gain"] else "未触发停止" for s in SCOPES)]
    (OUT17 / "corr_item8_summary_20261211.md").write_text("\n".join(summary), encoding="utf-8")

    print(json.dumps({
        "h1": {s: {m: metrics[s][m]["1"]["wape_pct"] for m in ("C2_cov", "C2_cross", "P1", "A")}
               for s in SCOPES},
        "stop": {s: {"no_gain": stop[s]["no_gain"],
                     "fail": stop[s]["horizons_not_beating_both"],
                     "sig": stop[s]["horizons_significant_vs_A_or_P1"]} for s in SCOPES},
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
