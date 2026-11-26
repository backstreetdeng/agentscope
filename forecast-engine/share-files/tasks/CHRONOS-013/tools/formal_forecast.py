# -*- coding: utf-8 -*-
"""CHRONOS-013 正式版：排量段份额预测（3 档：1.0-1.6L / 1.6-2.0L / 2.0-2.5L）。

判据、窗口、基线全部见 outputs/formal_protocol.md（跑前冻结）。
  - 主窗 recent28（2024-07~2026-10）：h1/h3/h6，视界封顶 h6（h12 起点不足，不输出）。
  - 对照窗 full58（2022-01~2026-10）：h12（季节）作为参考上限，显式标注非当前结构窗。
  - 基线固定：h1=naive；h3/h6/h12=seasonal(lag12)。
  - 2.0-2.5L 的 6 个薄省（avg24<300）走全国同档份额 fallback，标记 in_scope=False。

只读 CSV，不写库。输出：
  outputs/province_forecast_displacement_share.csv
  outputs/formal_summary.json
"""
import json
import warnings

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

DATA = (r"E:\AI\data\envs\helloagent\myproject\forecast-engine\share-files\tasks"
        r"\CHRONOS-012\data\displacement_2022_2026_long.csv")
OUT = (r"E:\AI\data\envs\helloagent\myproject\forecast-engine\share-files\tasks"
       r"\CHRONOS-013\outputs")

BINS_ALL = ["<=1.0L", "1.0-1.6L", "1.6-2.0L", "2.0-2.5L", "2.5-3.0L", "3.0-4.0L", ">=4.0L"]
BINS = ["1.0-1.6L", "1.6-2.0L", "2.0-2.5L"]          # 冻结纳入档
MIN_SAMPLE = {1: 12, 3: 12, 6: 8, 12: 6}             # 620 口径
MIN_MONTHLY = 300
WAPE_LIMIT = {1: 30.0, 3: 30.0, 6: 40.0, 12: 50.0}
FROZEN_BASE = {1: "naive", 3: "seasonal", 6: "seasonal", 12: "seasonal"}
H_MAIN = [1, 3, 6]     # recent28 主窗
H_REF = [12]           # full58 参考窗

# ---------- 载入 & 份额 ----------
df = pd.read_csv(DATA, encoding="utf-8-sig")
df["ym"] = df["ym"].astype(str)
d = df[(df["in_denom"] == True) & (df["bin"].isin(BINS_ALL))].copy()
tot = d.groupby(["province", "ym"])["sales"].sum().rename("tot")
d = d.merge(tot, on=["province", "ym"])
d["share"] = 100.0 * d["sales"] / d["tot"]

months_all = sorted(d["ym"].unique())
provs = sorted(d["province"].unique())
M = len(months_all)
iym = {m: i for i, m in enumerate(months_all)}
print("months", M, months_all[0], months_all[-1], "provinces", len(provs))
chk = d.groupby(["province", "ym"])["share"].sum()
print("share-sum per prov-month: min %.4f max %.4f" % (chk.min(), chk.max()))

# 逐省逐档的份额/销量时间序列（对齐 months_all）
share = {p: {} for p in provs}
sales = {p: {} for p in provs}
for p in provs:
    sub = d[d["province"] == p]
    piv_s = sub.pivot_table(index="ym", columns="bin", values="share", aggfunc="sum").reindex(months_all).fillna(0.0)
    piv_q = sub.pivot_table(index="ym", columns="bin", values="sales", aggfunc="sum").reindex(months_all).fillna(0.0)
    for b in BINS_ALL:
        share[p][b] = piv_s[b].to_numpy(float) if b in piv_s else np.zeros(M)
        sales[p][b] = piv_q[b].to_numpy(float) if b in piv_q else np.zeros(M)

# 全国分档份额（fallback 用）
nat_sales = {b: np.zeros(M) for b in BINS_ALL}
for p in provs:
    for b in BINS_ALL:
        nat_sales[b] += sales[p][b]
nat_tot = np.sum([nat_sales[b] for b in BINS_ALL], axis=0)
nat_share = {b: np.where(nat_tot > 0, 100.0 * nat_sales[b] / np.maximum(nat_tot, 1e-9), 0.0)
             for b in BINS_ALL}

# ---------- 回测认证：逐格门槛（复刻可行性口径） ----------
def cell_backtest(y, h, base):
    n = len(y)
    err = act = 0.0
    n_eff = 0
    for i in range(12, n - h):
        a = y[i + h]
        if a <= 0:
            continue
        if base == "naive":
            pred = y[i]
        else:  # seasonal
            j = i + h - 12
            if j < 0:
                continue
            pred = y[j]
        if not np.isfinite(pred):
            continue
        n_eff += 1
        act += a
        err += abs(pred - a)
    wape = 100.0 * err / act if act > 0 else None
    return wape, n_eff

def window_slice(wname):
    if wname == "recent28":
        return months_all[-28:]
    return months_all

cert_detail = {}   # (window, h, prov, bin) -> dict
def certify(wname, horizons):
    wmonths = window_slice(wname)
    idxs = [iym[m] for m in wmonths]
    for h in horizons:
        base = FROZEN_BASE[h]
        for p in provs:
            for b in BINS:
                y = share[p][b][idxs]
                q = sales[p][b][idxs]
                avg24 = float(np.mean(q[-24:]))
                sample_short = avg24 < MIN_MONTHLY
                wape, n_eff = cell_backtest(y, h, base)
                usable = bool((not sample_short) and n_eff >= MIN_SAMPLE[h]
                              and wape is not None and wape <= WAPE_LIMIT[h])
                cert_detail[(wname, h, p, b)] = {
                    "wape": wape, "n_eff": n_eff, "avg24": round(avg24, 1),
                    "sample_short": sample_short, "usable": usable, "baseline": base}
    cnt = {}
    for h in horizons:
        cnt[h] = int(sum(1 for p in provs for b in BINS if cert_detail[(wname, h, p, b)]["usable"]))
    return cnt

cert = {"recent28": certify("recent28", H_MAIN + H_REF),
        "full58": certify("full58", H_MAIN + H_REF)}

# 预期（来自可行性，冻结）
EXPECTED = {
    "recent28": {1: 87, 3: 87, 6: 87, 12: 0},
    "full58":   {1: 87, 3: 86, 6: 87, 12: 87},
}
match = all(cert[w][h] == EXPECTED[w][h] for w in EXPECTED for h in EXPECTED[w])

print("\n==== 回测认证（可用格 / 3档合计）====")
for w in ["recent28", "full58"]:
    print(f"{w:9s} " + "  ".join(f"h{h}:{cert[w][h]}(exp{EXPECTED[w][h]})" for h in [1, 3, 6, 12]))
print("MATCH feasibility:", match)

# ---------- 前向预测（起点 = 最后观测月） ----------
origin_idx = M - 1
origin_ym = months_all[origin_idx]

def add_months(ym, h):
    y, m = map(int, ym.split("-"))
    m2 = (m - 1) + h
    return "%04d-%02d" % (y + m2 // 12, m2 % 12 + 1)

# 各省各档 avg24（全历史最后 24 月，与可行性一致）
avg24_full = {(p, b): float(np.mean(sales[p][b][-24:])) for p in provs for b in BINS}

# 先算原始独立预测（每档各自基线外推）
raw = {}   # (prov, bin, h) -> dict
def raw_pred(prov, b, h, window_used, series, in_scope, fallback, bt_usable):
    base = FROZEN_BASE[h]
    target_idx = origin_idx + h
    pred = series[origin_idx] if base == "naive" else series[target_idx - 12]
    pred = float(np.clip(pred, 0.0, 100.0))
    raw[(prov, b, h)] = {
        "province": prov, "bin": b, "origin_ym": origin_ym, "h": h,
        "target_ym": add_months(origin_ym, h), "share_forecast_raw": round(pred, 4),
        "baseline_used": base, "window_used": window_used,
        "in_scope": bool(in_scope), "fallback_flag": bool(fallback),
        "backtest_usable": bool(bt_usable),
    }

for p in provs:
    for b in BINS:
        in_scope = avg24_full[(p, b)] >= MIN_MONTHLY
        fallback = not in_scope
        series = nat_share[b] if fallback else share[p][b]
        for h in H_MAIN:
            raw_pred(p, b, h, "recent28", series, in_scope, fallback,
                     cert_detail[("recent28", h, p, b)]["usable"])
        for h in H_REF:
            raw_pred(p, b, h, "full58", series, in_scope, fallback,
                     cert_detail[("full58", h, p, b)]["usable"])

# 全国聚合行（参考）——全国三档份额为实测同月份额，恒 ≤100，无需投影
for b in BINS:
    for h in H_MAIN:
        raw_pred("NATIONAL", b, h, "recent28", nat_share[b], True, False, True)
    for h in H_REF:
        raw_pred("NATIONAL", b, h, "full58", nat_share[b], True, False, True)

# 一致性投影：逐省逐视界，若 3 档原始预测和 > 100，按比例下压到 100（留痕）
TOL = 1e-6
adj_groups = []
raw_sum = {}
for (prov, h) in sorted({(p, h) for (p, b, h) in raw}):
    s = sum(raw[(prov, b, h)]["share_forecast_raw"] for b in BINS)
    raw_sum[(prov, h)] = s
    factor = (100.0 / s) if s > 100.0 + TOL else 1.0
    adjusted = bool(factor < 1.0)
    if adjusted:
        adj_groups.append({"province": prov, "h": h, "raw_sum3": round(s, 4),
                           "factor": round(factor, 6)})
    for b in BINS:
        rec = raw[(prov, b, h)]
        rec["share_forecast"] = round(rec["share_forecast_raw"] * factor, 4)
        rec["coherent_adjusted"] = adjusted
    # 4dp 舍入后若仍有 >100 的极小残余，从最大档扣回，保证 Σ≤100 严格成立
    s_round = sum(rec["share_forecast"] for rec in
                  (raw[(prov, b, h)] for b in BINS))
    if s_round > 100.0:
        bmax = max(BINS, key=lambda b: raw[(prov, b, h)]["share_forecast"])
        rec = raw[(prov, bmax, h)]
        rec["share_forecast"] = round(rec["share_forecast"] - (s_round - 100.0), 4)

fc = pd.DataFrame(list(raw.values()))
fc = fc[["province", "bin", "origin_ym", "h", "target_ym", "share_forecast",
         "share_forecast_raw", "baseline_used", "window_used", "in_scope",
         "fallback_flag", "backtest_usable", "coherent_adjusted"]]
fc = fc.sort_values(["province", "bin", "h"]).reset_index(drop=True)
fc.to_csv(OUT + r"\province_forecast_displacement_share.csv", index=False, encoding="utf-8-sig")
print("\nforecast rows:", len(fc))
print("coherence projection applied to %d prov×h groups (non-NATIONAL)" % len(adj_groups))

# ---------- 自洽复核（投影后）：同省同视界 3 档份额之和 ≤ 100，残差 ≥ 0 ----------
resid = []
for (prov, h), g in fc[fc.province != "NATIONAL"].groupby(["province", "h"]):
    s = float(g["share_forecast"].sum())
    resid.append({"province": prov, "h": h, "sum3": round(s, 4),
                  "residual_4bins": round(100.0 - s, 4),
                  "raw_sum3": round(raw_sum[(prov, h)], 4)})
resid = pd.DataFrame(resid)
resid.to_csv(OUT + r"\forward_share_residual.csv", index=False, encoding="utf-8-sig")
res_min = float(resid["residual_4bins"].min())
res_max = float(resid["residual_4bins"].max())
n_neg_raw = int(sum(1 for v in raw_sum.values() if v > 100.0 + TOL))
n_neg_after = int((resid["residual_4bins"] < -1e-6).sum())
print("raw Σ3>100 groups: %d ; after projection negative residual rows: %d" % (n_neg_raw, n_neg_after))
print("residual(100-Σ3) range after projection: %.3f .. %.3f" % (res_min, res_max))

# ---------- 汇总 JSON ----------
by_bin_h = {}
for b in BINS:
    by_bin_h[b] = {}
    for h in H_MAIN:
        sub = fc[(fc.bin == b) & (fc.h == h) & (fc.province != "NATIONAL")]
        by_bin_h[b][f"h{h}"] = {
            "n_forecast": int(len(sub)),
            "n_in_scope": int(sub["in_scope"].sum()),
            "n_fallback": int(sub["fallback_flag"].sum()),
            "n_backtest_usable": int(sub["backtest_usable"].sum()),
            "national_share": round(float(fc[(fc.province == "NATIONAL") & (fc.bin == b) & (fc.h == h)]["share_forecast"].iloc[0]), 4),
        }
    for h in H_REF:
        sub = fc[(fc.bin == b) & (fc.h == h) & (fc.province != "NATIONAL")]
        by_bin_h[b][f"h{h}_full58"] = {
            "n_forecast": int(len(sub)),
            "n_in_scope": int(sub["in_scope"].sum()),
            "n_fallback": int(sub["fallback_flag"].sum()),
            "n_backtest_usable": int(sub["backtest_usable"].sum()),
            "national_share": round(float(fc[(fc.province == "NATIONAL") & (fc.bin == b) & (fc.h == h)]["share_forecast"].iloc[0]), 4),
        }

summary = {
    "task": "CHRONOS-013 排量段份额预测（正式版）",
    "frozen_protocol": "outputs/formal_protocol.md",
    "origin_ym": origin_ym,
    "bins": BINS,
    "excluded_bins": [b for b in BINS_ALL if b not in BINS],
    "baseline_by_h": FROZEN_BASE,
    "horizon_cap": {
        "recent28": "h1/h3/h6（h12 起点约4<6，不可用，不输出）",
        "full58": "h1/h3/h6/h12（h12 仅作参考，非当前结构窗）",
    },
    "gates": {"MIN_SAMPLE": MIN_SAMPLE, "MIN_MONTHLY": MIN_MONTHLY, "WAPE_LIMIT": WAPE_LIMIT},
    "certification": {
        "recent28": cert["recent28"], "full58": cert["full58"],
        "expected": EXPECTED, "match_feasibility": bool(match),
    },
    "forward_by_bin_h": by_bin_h,
    "coherence_projection": {
        "n_groups_adjusted": len(adj_groups),
        "n_groups_total_non_national": int(len(raw_sum)),
        "detail": adj_groups,
        "note": "逐省逐视界独立外推可能使 3 档和 >100；仅当 >100 时按比例下压到 100（factor<1），"
                "保留 share_forecast_raw 与 coherent_adjusted 供审计；未改动任何基线定义。",
    },
    "residual_check": {"min": res_min, "max": res_max,
                       "n_negative": int((resid["residual_4bins"] < -1e-6).sum()),
                       "note": "残差 = 100 − 三档预测份额和 = 未建模的 4 档合计（投影后恒非负）"},
    "outputs": ["province_forecast_displacement_share.csv", "forward_share_residual.csv"],
}
with open(OUT + r"\formal_summary.json", "w", encoding="utf-8") as f:
    json.dump(summary, f, ensure_ascii=False, indent=2)
print("\nsaved formal_summary.json / province_forecast_displacement_share.csv / forward_share_residual.csv")
print("\n==== 前向预测（全国份额，%）====")
hdr = "bin          " + "  ".join(f"h{h}" for h in [1, 3, 6, 12]) + "  (h12=full58参考)"
print(hdr)
for b in BINS:
    vals = []
    for h in [1, 3, 6, 12]:
        v = fc[(fc.province == "NATIONAL") & (fc.bin == b) & (fc.h == h)]["share_forecast"]
        vals.append("%.2f" % float(v.iloc[0]) if len(v) else "NA")
    print(f"{b:<11} " + "  ".join(f"{x:>5}" for x in vals))
