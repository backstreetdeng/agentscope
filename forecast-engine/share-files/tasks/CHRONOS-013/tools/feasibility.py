# -*- coding: utf-8 -*-
"""CHRONOS-013 可行性：7 档排量段份额，naive/季节/趋势 三基线，h1/3/6/12。
只读 CSV。判据见 outputs/feasibility_protocol.md（跑前冻结）。"""
import json, warnings
import numpy as np
import pandas as pd
warnings.filterwarnings("ignore")

DATA = r"E:\AI\data\envs\helloagent\myproject\forecast-engine\share-files\tasks\CHRONOS-012\data\displacement_2022_2026_long.csv"
OUT = r"E:\AI\data\envs\helloagent\myproject\forecast-engine\share-files\tasks\CHRONOS-013\outputs"

BINS = ["<=1.0L", "1.0-1.6L", "1.6-2.0L", "2.0-2.5L", "2.5-3.0L", "3.0-4.0L", ">=4.0L"]
HORIZONS = [1, 3, 6, 12]
MIN_SAMPLE = {1: 12, 3: 12, 6: 8, 12: 6}
MIN_MONTHLY = 300
WAPE_LIMIT = {1: 30.0, 3: 30.0, 6: 40.0, 12: 50.0}
BASE = ["naive", "seasonal", "trend"]

# ---------- load & share ----------
df = pd.read_csv(DATA, encoding="utf-8-sig"); df["ym"] = df["ym"].astype(str)
d = df[(df["in_denom"] == True) & (df["bin"].isin(BINS))].copy()
tot = d.groupby(["province", "ym"])["sales"].sum().rename("tot")
d = d.merge(tot, on=["province", "ym"])
d["share"] = 100.0 * d["sales"] / d["tot"]
months_all = sorted(d["ym"].unique())
print("months", len(months_all), months_all[0], months_all[-1], "provinces", d.province.nunique())
chk = d.groupby(["province", "ym"])["share"].sum()
print("share sum per prov-month: min %.4f max %.4f" % (chk.min(), chk.max()))

share_w = d.pivot_table(index=["province", "ym"], columns="bin", values="share", aggfunc="sum").fillna(0.0)
sales_w = d.pivot_table(index=["province", "ym"], columns="bin", values="sales", aggfunc="sum").fillna(0.0)
for b in BINS:
    if b not in share_w: share_w[b] = 0.0
    if b not in sales_w: sales_w[b] = 0.0
share_w = share_w[BINS]; sales_w = sales_w[BINS]
share_w = share_w.reset_index(); sales_w = sales_w.reset_index()

# 2026-11-30 口径更正：主窗 full58（2022-01~2026-10，58个月，近五年实际可用全历史）；
# recent28 仅政策稳定窗对照，不是用户口径。
MAIN_WINDOW = "full58"
STABLE_WINDOW = "recent28"
WINDOWS = {
    "full58": months_all,
    "recent28": months_all[-28:],
}

def trend_pred(y, i, h):
    t = np.arange(i + 1)
    if len(t) < 2:
        return y[i]
    b, a = np.polyfit(t, y[:i + 1], 1)
    return float(np.clip(a + b * (i + h), 0, 100))

records = []
for wname, wmonths in WINDOWS.items():
    sw = share_w[share_w.ym.isin(wmonths)].reset_index(drop=True)
    sa = sales_w[sales_w.ym.isin(wmonths)].reset_index(drop=True)
    provs = sorted(sw.province.unique())
    for p in provs:
        ps = sw[sw.province == p].sort_values("ym")
        pa = sa[sa.province == p].sort_values("ym")
        for b in BINS:
            y = ps[b].to_numpy(float)
            vol = pa[b].to_numpy(float)
            N = len(y)
            avg24 = float(np.mean(vol[-24:])) if N >= 1 else 0.0
            sample_short = avg24 < MIN_MONTHLY
            for h in HORIZONS:
                origins = list(range(12, N - h))
                for base in BASE:
                    err = act = 0.0; n_eff = 0
                    for i in origins:
                        actual = y[i + h]
                        if actual <= 0:
                            continue
                        if base == "naive":
                            pred = y[i]
                        elif base == "seasonal":
                            pred = y[i + h - 12]
                        else:
                            pred = trend_pred(y, i, h)
                        if not np.isfinite(pred):
                            continue
                        n_eff += 1; act += actual; err += abs(pred - actual)
                    wape = 100.0 * err / act if act > 0 else None
                    usable = bool((not sample_short) and n_eff >= MIN_SAMPLE[h]
                                  and wape is not None and wape <= WAPE_LIMIT[h])
                    records.append({"window": wname, "bin": b, "province": p, "horizon": h,
                                    "baseline": base, "wape": wape, "n_eff": n_eff,
                                    "avg24": round(avg24, 1), "sample_short": sample_short,
                                    "usable": usable})
cells = pd.DataFrame(records)
cells.to_csv(OUT + r"\feasibility_cells.csv", index=False, encoding="utf-8-sig")
print("cells saved:", len(cells))

# ---------- summary ----------
summ = {}
for wname in WINDOWS:
    for base in BASE:
        sub = cells[(cells.window == wname) & (cells.baseline == base)]
        s2 = {}
        for b in BINS:
            sb = sub[sub.bin == b]
            row = {"n_prov_vol_ok": int((~sb.groupby("province")["sample_short"].first()).sum())}
            for h in HORIZONS:
                sh = sb[sb.horizon == h]
                row[f"usable_h{h}"] = int(sh["usable"].sum())
                w = sh["wape"].dropna()
                row[f"med_wape_h{h}"] = float(w.median()) if len(w) else None
                row[f"n_wape_h{h}"] = int(len(w))
            s2[b] = row
        summ[f"{wname}|{base}"] = s2

with open(OUT + r"\feasibility_summary.json", "w", encoding="utf-8") as f:
    json.dump(summ, f, ensure_ascii=False, indent=2)

# ---------- national pooled WAPE ----------
def nat_wape(wname, base, b, h):
    sub = cells[(cells.window == wname) & (cells.baseline == base) & (cells.bin == b) & (cells.horizon == h)]
    w = sub["wape"].dropna()
    return float(w.median()) if len(w) else float("nan")

print("\n==== 可读汇总（recent28, naive/季节/趋势）====")
for base in BASE:
    print(f"\n-- baseline={base} --")
    print("bin          vol_ok  " + "  ".join(f"h{h}(use/31,medW)" for h in HORIZONS))
    for b in BINS:
        r = summ[f"recent28|{base}"][b]
        cells_s = []
        for h in HORIZONS:
            mw = r[f"med_wape_h{h}"]
            cells_s.append(f"{r[f'usable_h{h}']:>2}/{r['n_prov_vol_ok'] if False else 31}({('%.0f'%mw) if mw is not None else 'NA'})")
        print(f"{b:<11} {r['n_prov_vol_ok']:>4}   " + "  ".join(cells_s))

print("\n==== full58, naive ====")
for b in BINS:
    r = summ[f"full58|naive"][b]
    line = f"{b:<11} vol_ok={r['n_prov_vol_ok']:>2} " + " ".join(
        f"h{h}:{r[f'usable_h{h}']}/31({('%.0f'%r[f'med_wape_h{h}']) if r[f'med_wape_h{h}'] is not None else 'NA'})"
        for h in HORIZONS)
    print(line)
print("\n==== full58, trend ====")
for b in BINS:
    r = summ[f"full58|trend"][b]
    line = f"{b:<11} vol_ok={r['n_prov_vol_ok']:>2} " + " ".join(
        f"h{h}:{r[f'usable_h{h}']}/31({('%.0f'%r[f'med_wape_h{h}']) if r[f'med_wape_h{h}'] is not None else 'NA'})"
        for h in HORIZONS)
    print(line)
print("\nsaved feasibility_summary.json / feasibility_cells.csv")
