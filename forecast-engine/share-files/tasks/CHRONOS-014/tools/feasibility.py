# -*- coding: utf-8 -*-
"""CHRONOS-014 可行性：省×系别 份额，naive/季节/趋势 三基线，h1/3/6/12。
只读 CSV。判据见 outputs/feasibility_protocol.md（跑前冻结）。"""
import json
import warnings

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

SRC = (r"C:\Users\legio\WorkBuddy\2026-11-19-11-07-28\catarc-sales"
       r"\月度零售销量数据_2022-01至2026-10_含车型系别.csv")
OUT = (r"E:\AI\data\envs\helloagent\myproject\forecast-engine\share-files\tasks"
       r"\CHRONOS-014\outputs")

SERIES = ["自主", "德系", "日系", "美系", "韩系", "其他", "合资自主", "英系", "法系"]
HORIZONS = [1, 3, 6, 12]
MIN_SAMPLE = {1: 12, 3: 12, 6: 8, 12: 6}
MIN_MONTHLY = 300
WAPE_LIMIT = {1: 30.0, 3: 30.0, 6: 40.0, 12: 50.0}
BASE = ["naive", "seasonal", "trend"]

df = pd.read_csv(SRC, encoding="utf-8-sig")
df.columns = [c.strip() for c in df.columns]
df = df[df["使用省份"].notna()].copy()
df["年月"] = df["年月"].astype(str).str.strip()
df["使用省份"] = df["使用省份"].astype(str).str.strip()
df["车型系别"] = df["车型系别"].astype(str).str.strip()
df["数量"] = pd.to_numeric(df["数量"], errors="coerce").fillna(0)

# 省×月×系别 汇总（缺失补 0）
agg = df.groupby(["使用省份", "年月", "车型系别"], as_index=False)["数量"].sum()
months_all = sorted(agg["年月"].unique())
provs = sorted(agg["使用省份"].unique())
print("months", len(months_all), months_all[0], months_all[-1], "provinces", len(provs))

cell = agg.pivot_table(index=["使用省份", "年月"], columns="车型系别", values="数量",
                       aggfunc="sum").fillna(0.0)
for s in SERIES:
    if s not in cell:
        cell[s] = 0.0
cell = cell[SERIES].reset_index()
tot = cell[SERIES].sum(axis=1)
print("share-sum per prov-month: min %.4f max %.4f" % ((100 * cell[SERIES].div(tot, axis=0)).sum(axis=1).min(),
                                                         (100 * cell[SERIES].div(tot, axis=0)).sum(axis=1).max()))

# 2026-11-30 口径更正：主窗 full58（2022-01~2026-10，58个月，近五年实际可用全历史）；
# recent28 仅政策稳定窗对照，不是用户口径。
MAIN_WINDOW = "full58"
STABLE_WINDOW = "recent28"
WINDOWS = {"full58": months_all, "recent28": months_all[-28:]}


def trend_pred(y, i, h):
    t = np.arange(i + 1)
    if len(t) < 2:
        return y[i]
    b, a = np.polyfit(t, y[:i + 1], 1)
    return float(np.clip(a + b * (i + h), 0, 100))


records = []
for wname, wmonths in WINDOWS.items():
    sub = cell[cell["年月"].isin(wmonths)].copy()
    sub["tot"] = sub[SERIES].sum(axis=1)
    for s in SERIES:
        sub[s + "_sh"] = np.where(sub["tot"] > 0, 100.0 * sub[s] / sub["tot"], 0.0)
    for p in provs:
        ps = sub[sub["使用省份"] == p].sort_values("年月")
        for k in SERIES:
            y = ps[k + "_sh"].to_numpy(float)
            vol = ps[k].to_numpy(float)
            N = len(y)
            if N == 0:
                continue
            avg24 = float(np.mean(vol[-24:]))
            sample_short = avg24 < MIN_MONTHLY
            for h in HORIZONS:
                origins = list(range(12, N - h))
                for base in BASE:
                    err = act = 0.0
                    n_eff = 0
                    for i in origins:
                        a = y[i + h]
                        if a <= 0:
                            continue
                        if base == "naive":
                            pred = y[i]
                        elif base == "seasonal":
                            pred = y[i + h - 12]
                        else:
                            pred = trend_pred(y, i, h)
                        if not np.isfinite(pred):
                            continue
                        n_eff += 1
                        act += a
                        err += abs(pred - a)
                    wape = 100.0 * err / act if act > 0 else None
                    usable = bool((not sample_short) and n_eff >= MIN_SAMPLE[h]
                                  and wape is not None and wape <= WAPE_LIMIT[h])
                    records.append({"window": wname, "series": k, "province": p, "horizon": h,
                                    "baseline": base, "wape": wape, "n_eff": n_eff,
                                    "avg24": round(avg24, 1), "sample_short": sample_short,
                                    "usable": usable})
cells = pd.DataFrame(records)
cells.to_csv(OUT + r"\feasibility_cells.csv", index=False, encoding="utf-8-sig")
print("cells saved:", len(cells))

summ = {}
for wname in WINDOWS:
    for base in BASE:
        sb = cells[(cells.window == wname) & (cells.baseline == base)]
        s2 = {}
        for k in SERIES:
            sk = sb[sb.series == k]
            row = {"n_prov_vol_ok": int((~sk.groupby("province")["sample_short"].first()).sum())}
            for h in HORIZONS:
                sh = sk[sk.horizon == h]
                row[f"usable_h{h}"] = int(sh["usable"].sum())
                w = sh["wape"].dropna()
                row[f"med_wape_h{h}"] = float(w.median()) if len(w) else None
                row[f"n_wape_h{h}"] = int(len(w))
                # 池化 WAPE（按 avg24 加权近似：用该系别省均销量权重）
                row[f"poolq_h{h}"] = float((sh["wape"] * sh["avg24"]).sum() / sh["avg24"].sum()) if sh["avg24"].sum() > 0 else None
            s2[k] = row
        summ[f"{wname}|{base}"] = s2

with open(OUT + r"\feasibility_summary.json", "w", encoding="utf-8") as f:
    json.dump(summ, f, ensure_ascii=False, indent=2)

print("\n==== recent28 各系别（usable/31, 中位W）和三基线 ====")
for base in BASE:
    print(f"\n-- {base} --")
    print("series     vol_ok " + "  ".join(f"h{h}" for h in HORIZONS))
    for k in SERIES:
        r = summ[f"recent28|{base}"][k]
        seg = "  ".join(f"{r[f'usable_h{h}']:>2}/31({('%.0f' % r[f'med_wape_h{h}']) if r[f'med_wape_h{h}'] is not None else 'NA'})" for h in HORIZONS)
        print(f"{k:<9} {r['n_prov_vol_ok']:>4}  {seg}")

print("\n==== full58 各系别（naive / trend）usable ====")
for base in ["naive", "trend"]:
    print(f"\n-- {base} --")
    for k in SERIES:
        r = summ[f"full58|{base}"][k]
        seg = " ".join(f"h{h}:{r[f'usable_h{h}']}/31({('%.0f' % r[f'med_wape_h{h}']) if r[f'med_wape_h{h}'] is not None else 'NA'})" for h in HORIZONS)
        print(f"{k:<9} vol_ok={r['n_prov_vol_ok']:>2} {seg}")
print("\nsaved feasibility_summary.json / feasibility_cells.csv")
