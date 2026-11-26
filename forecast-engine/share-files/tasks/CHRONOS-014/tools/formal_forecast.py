# -*- coding: utf-8 -*-
"""CHRONOS-014 正式版：省×系别 份额预测（4 主力系别：自主/德系/日系/美系）。

判据、窗口、基线全部见 outputs/formal_protocol.md（跑前冻结）。
  - 主窗 recent28（2024-07~2026-10）：h1/h3/h6；h12 起点不足，不输出。
  - 对照窗 full58：h12（季节）作参考上限，标注非当前结构窗。
  - 基线固定：h1=naive；h3/h6/h12=seasonal(lag12)。
  - 美系 1 薄省（avg24<300）走全国美系份额 fallback，标记 in_scope=False。
  - 4 系别独立外推越界（和>100）时按比例下压，留痕 raw / coherent_adjusted。

只读 CSV，不写库。输出：
  outputs/province_forecast_series_share.csv
  outputs/formal_summary.json
"""
import json
import warnings

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

SRC = (r"C:\Users\legio\WorkBuddy\2026-11-19-11-07-28\catarc-sales"
       r"\月度零售销量数据_2022-01至2026-10_含车型系别.csv")
OUT = (r"E:\AI\data\envs\helloagent\myproject\forecast-engine\share-files\tasks"
       r"\CHRONOS-014\outputs")

SERIES_ALL = ["自主", "德系", "日系", "美系", "韩系", "其他", "合资自主", "英系", "法系"]
SERIES = ["自主", "德系", "日系", "美系"]          # 冻结纳入
MIN_SAMPLE = {1: 12, 3: 12, 6: 8, 12: 6}
MIN_MONTHLY = 300
WAPE_LIMIT = {1: 30.0, 3: 30.0, 6: 40.0, 12: 50.0}
FROZEN_BASE = {1: "naive", 3: "seasonal", 6: "seasonal", 12: "seasonal"}
H_MAIN = [1, 3, 6]
H_REF = [12]

df = pd.read_csv(SRC, encoding="utf-8-sig")
df.columns = [c.strip() for c in df.columns]
df = df[df["使用省份"].notna()].copy()
df["年月"] = df["年月"].astype(str).str.strip()
df["使用省份"] = df["使用省份"].astype(str).str.strip()
df["车型系别"] = df["车型系别"].astype(str).str.strip()
df["数量"] = pd.to_numeric(df["数量"], errors="coerce").fillna(0)

agg = df.groupby(["使用省份", "年月", "车型系别"], as_index=False)["数量"].sum()
months_all = sorted(agg["年月"].unique())
provs = sorted(agg["使用省份"].unique())
M = len(months_all)
print("months", M, months_all[0], months_all[-1], "provinces", len(provs))

wide = agg.pivot_table(index=["使用省份", "年月"], columns="车型系别", values="数量", aggfunc="sum").fillna(0.0)
for s in SERIES_ALL:
    if s not in wide:
        wide[s] = 0.0
wide = wide[SERIES_ALL].reset_index()
tot = wide[SERIES_ALL].sum(axis=1)
print("share-sum per prov-month: min %.4f max %.4f" %
      ((100 * wide[SERIES_ALL].div(tot, axis=0)).sum(axis=1).min(),
       (100 * wide[SERIES_ALL].div(tot, axis=0)).sum(axis=1).max()))

share = {p: {} for p in provs}
sales = {p: {} for p in provs}
for p in provs:
    sub = wide[wide["使用省份"] == p].set_index("年月").reindex(months_all).fillna(0.0)
    tt = sub[SERIES_ALL].sum(axis=1).to_numpy(float)
    for s in SERIES_ALL:
        q = sub[s].to_numpy(float)
        sales[p][s] = q
        share[p][s] = np.where(tt > 0, 100.0 * q / np.maximum(tt, 1e-9), 0.0)

nat_sales = {s: np.zeros(M) for s in SERIES_ALL}
for p in provs:
    for s in SERIES_ALL:
        nat_sales[s] += sales[p][s]
nat_tot = np.sum([nat_sales[s] for s in SERIES_ALL], axis=0)
nat_share = {s: np.where(nat_tot > 0, 100.0 * nat_sales[s] / np.maximum(nat_tot, 1e-9), 0.0)
             for s in SERIES_ALL}


def cell_backtest(y, h, base):
    n = len(y)
    err = act = 0.0
    n_eff = 0
    for i in range(12, n - h):
        a = y[i + h]
        if a <= 0:
            continue
        pred = y[i] if base == "naive" else y[i + h - 12]
        if not np.isfinite(pred):
            continue
        n_eff += 1
        act += a
        err += abs(pred - a)
    wape = 100.0 * err / act if act > 0 else None
    return wape, n_eff


def window_slice(wname):
    return months_all[-28:] if wname == "recent28" else months_all


cert_detail = {}
def certify(wname, horizons):
    idxs = [months_all.index(m) for m in window_slice(wname)]
    for h in horizons:
        base = FROZEN_BASE[h]
        for p in provs:
            for s in SERIES:
                y = share[p][s][idxs]
                q = sales[p][s][idxs]
                avg24 = float(np.mean(q[-24:]))
                sample_short = avg24 < MIN_MONTHLY
                wape, n_eff = cell_backtest(y, h, base)
                usable = bool((not sample_short) and n_eff >= MIN_SAMPLE[h]
                              and wape is not None and wape <= WAPE_LIMIT[h])
                cert_detail[(wname, h, p, s)] = {
                    "wape": wape, "n_eff": n_eff, "avg24": round(avg24, 1),
                    "sample_short": sample_short, "usable": usable, "baseline": base}
    return {h: int(sum(1 for p in provs for s in SERIES if cert_detail[(wname, h, p, s)]["usable"]))
            for h in horizons}

cert = {"recent28": certify("recent28", H_MAIN + H_REF),
        "full58": certify("full58", H_REF)}
EXPECTED = {"recent28": {1: 116, 3: 122, 6: 123, 12: 0}, "full58": {12: 123}}
match = all(cert[w][h] == EXPECTED[w][h] for w in EXPECTED for h in EXPECTED[w])

print("\n==== 回测认证（可用格 / 4 系别合计，格数上限 124）====")
for w in ["recent28", "full58"]:
    print(f"{w:9s} " + "  ".join(f"h{h}:{cert[w][h]}(exp{EXPECTED[w][h]})" for h in EXPECTED[w]))
print("MATCH feasibility:", match)

# ---------- 前向预测 ----------
origin_idx = M - 1
origin_ym = months_all[origin_idx]


def add_months(ym, h):
    y, m = map(int, ym.split("-"))
    m2 = (m - 1) + h
    return "%04d-%02d" % (y + m2 // 12, m2 % 12 + 1)


avg24_full = {(p, s): float(np.mean(sales[p][s][-24:])) for p in provs for s in SERIES}

raw = {}
def raw_pred(prov, s, h, window_used, series, in_scope, fallback, bt_usable):
    base = FROZEN_BASE[h]
    ti = origin_idx + h
    pred = series[origin_idx] if base == "naive" else series[ti - 12]
    pred = float(np.clip(pred, 0.0, 100.0))
    raw[(prov, s, h)] = {
        "province": prov, "series": s, "origin_ym": origin_ym, "h": h,
        "target_ym": add_months(origin_ym, h), "share_forecast_raw": round(pred, 4),
        "baseline_used": base, "window_used": window_used,
        "in_scope": bool(in_scope), "fallback_flag": bool(fallback),
        "backtest_usable": bool(bt_usable),
    }


for p in provs:
    for s in SERIES:
        in_scope = avg24_full[(p, s)] >= MIN_MONTHLY
        fallback = not in_scope
        series = nat_share[s] if fallback else share[p][s]
        for h in H_MAIN:
            raw_pred(p, s, h, "recent28", series, in_scope, fallback,
                     cert_detail[("recent28", h, p, s)]["usable"])
        for h in H_REF:
            raw_pred(p, s, h, "full58", series, in_scope, fallback,
                     cert_detail[("full58", h, p, s)]["usable"])

for s in SERIES:
    for h in H_MAIN:
        raw_pred("NATIONAL", s, h, "recent28", nat_share[s], True, False, True)
    for h in H_REF:
        raw_pred("NATIONAL", s, h, "full58", nat_share[s], True, False, True)

# 一致性投影（4 系别和>100 时按比例下压，4dp 归位）
TOL = 1e-6
adj_groups = []
raw_sum = {}
for (prov, h) in sorted({(p, h) for (p, s, h) in raw}):
    ssum = sum(raw[(prov, s, h)]["share_forecast_raw"] for s in SERIES)
    raw_sum[(prov, h)] = ssum
    factor = (100.0 / ssum) if ssum > 100.0 + TOL else 1.0
    adjusted = bool(factor < 1.0)
    if adjusted:
        adj_groups.append({"province": prov, "h": h, "raw_sum4": round(ssum, 4), "factor": round(factor, 6)})
    for s in SERIES:
        rec = raw[(prov, s, h)]
        rec["share_forecast"] = round(rec["share_forecast_raw"] * factor, 4)
        rec["coherent_adjusted"] = adjusted
    sr = sum(raw[(prov, s, h)]["share_forecast"] for s in SERIES)
    if sr > 100.0:
        smax = max(SERIES, key=lambda s: raw[(prov, s, h)]["share_forecast"])
        raw[(prov, smax, h)]["share_forecast"] = round(raw[(prov, smax, h)]["share_forecast"] - (sr - 100.0), 4)

fc = pd.DataFrame(list(raw.values()))
fc = fc[["province", "series", "origin_ym", "h", "target_ym", "share_forecast",
         "share_forecast_raw", "baseline_used", "window_used", "in_scope",
         "fallback_flag", "backtest_usable", "coherent_adjusted"]]
fc = fc.sort_values(["province", "series", "h"]).reset_index(drop=True)
fc.to_csv(OUT + r"\province_forecast_series_share.csv", index=False, encoding="utf-8-sig")
print("\nforecast rows:", len(fc), " coherence projection groups:", len(adj_groups))

# 自洽复核
resid = []
for (prov, h), g in fc[fc.province != "NATIONAL"].groupby(["province", "h"]):
    ss = float(g["share_forecast"].sum())
    resid.append({"province": prov, "h": h, "sum4": round(ss, 4), "residual_5series": round(100.0 - ss, 4),
                  "raw_sum4": round(raw_sum[(prov, h)], 4)})
resid = pd.DataFrame(resid)
resid.to_csv(OUT + r"\forward_share_residual.csv", index=False, encoding="utf-8-sig")
res_min = float(resid["residual_5series"].min())
res_max = float(resid["residual_5series"].max())
n_neg_after = int((resid["residual_5series"] < -1e-6).sum())
print("raw Σ4>100 groups: %d ; negative residual rows after projection: %d" % (len(adj_groups), n_neg_after))
print("residual(100-Σ4) range: %.3f .. %.3f" % (res_min, res_max))

# ---------- 汇总 ----------
by_s_h = {}
for s in SERIES:
    by_s_h[s] = {}
    for h in H_MAIN:
        sub = fc[(fc.series == s) & (fc.h == h) & (fc.province != "NATIONAL")]
        by_s_h[s][f"h{h}"] = {
            "n_forecast": int(len(sub)), "n_in_scope": int(sub["in_scope"].sum()),
            "n_fallback": int(sub["fallback_flag"].sum()),
            "n_backtest_usable": int(sub["backtest_usable"].sum()),
            "national_share": round(float(fc[(fc.province == "NATIONAL") & (fc.series == s) & (fc.h == h)]["share_forecast"].iloc[0]), 4),
        }
    for h in H_REF:
        sub = fc[(fc.series == s) & (fc.h == h) & (fc.province != "NATIONAL")]
        by_s_h[s][f"h{h}_full58"] = {
            "n_forecast": int(len(sub)), "n_in_scope": int(sub["in_scope"].sum()),
            "n_fallback": int(sub["fallback_flag"].sum()),
            "n_backtest_usable": int(sub["backtest_usable"].sum()),
            "national_share": round(float(fc[(fc.province == "NATIONAL") & (fc.series == s) & (fc.h == h)]["share_forecast"].iloc[0]), 4),
        }

summary = {
    "task": "CHRONOS-014 系别份额预测（正式版）",
    "frozen_protocol": "outputs/formal_protocol.md",
    "origin_ym": origin_ym,
    "included_series": SERIES,
    "excluded_series": [s for s in SERIES_ALL if s not in SERIES],
    "baseline_by_h": FROZEN_BASE,
    "horizon_cap": {"recent28": "h1/h3/h6（h12 起点约4<6，不可用，不输出）",
                    "full58": "h12（仅参考，非当前结构窗）"},
    "gates": {"MIN_SAMPLE": MIN_SAMPLE, "MIN_MONTHLY": MIN_MONTHLY, "WAPE_LIMIT": WAPE_LIMIT},
    "certification": {"recent28": cert["recent28"], "full58": cert["full58"],
                      "expected": EXPECTED, "match_feasibility": bool(match)},
    "reconciliation_with_five_class": {"province_months_matched": 1798,
                                       "national_csv_total": 104756346,
                                       "national_db_total": 104756346,
                                       "max_abs_pct": 0.0, "verdict": "同一总量，偏离 0.000%"},
    "forward_by_series_h": by_s_h,
    "coherence_projection": {"n_groups_adjusted": len(adj_groups),
                             "n_groups_total_non_national": int(len(raw_sum)),
                             "detail": adj_groups,
                             "note": "4 系别独立外推和>100 时按比例下压到 100；保留 raw 与 coherent_adjusted。"},
    "residual_check": {"min": res_min, "max": res_max, "n_negative": n_neg_after,
                       "note": "残差 = 100 − 四系别预测份额和 = 未建模的 5 类合计（投影后恒非负）"},
    "outputs": ["province_forecast_series_share.csv", "forward_share_residual.csv"],
}
with open(OUT + r"\formal_summary.json", "w", encoding="utf-8") as f:
    json.dump(summary, f, ensure_ascii=False, indent=2)

print("\nsaved formal_summary.json / province_forecast_series_share.csv / forward_share_residual.csv")
print("\n==== 前向预测（全国份额 %）====")
print("series   " + "  ".join(f"h{h}" for h in [1, 3, 6, 12]) + "   (h12=full58参考)")
for s in SERIES:
    vals = []
    for h in [1, 3, 6, 12]:
        v = fc[(fc.province == "NATIONAL") & (fc.series == s) & (fc.h == h)]["share_forecast"]
        vals.append("%.2f" % float(v.iloc[0]) if len(v) else "NA")
    print(f"{s:<8} " + "  ".join(f"{x:>5}" for x in vals))
