# -*- coding: utf-8 -*-
"""增程 h12 诊断：换生产 M2 锚后掉出的 27 格，是锚筛掉了不合格格，还是格本身不行。

只诊断，不改任何配置。产出：
  outputs/erev_h12/erev_h12_anchor_decomp.csv   逐起点的锚误差分解
  outputs/erev_h12/erev_h12_cells.csv           27 格逐格指标
  outputs/erev_h12/erev_h12_diagnosis.md        结论
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

import numpy as np
import pandas as pd

TASK = Path(__file__).resolve().parents[1]
FE = TASK.parents[2]
sys.path.insert(0, str(FE))
sys.path.insert(0, str(TASK.parent / "CHRONOS-008" / "tools"))

from ingest.ingest import load_wide  # noqa: E402
from models.m2_lgbm_quantile import M2Quantile  # noqa: E402
from province.routing import share_extrapolate  # noqa: E402

OUT = TASK / "outputs" / "erev_h12"
PANEL = FE / "data" / "province_monthly_five_class.csv"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    d = pd.read_csv(PANEL)
    months = sorted(d["ym"].astype(str).unique())
    n = len(months)
    nat = (d.groupby("ym")[["erev", "phev"]].sum()
           .reindex(months).fillna(0.0))
    nat["phev_total"] = nat["phev"] + nat["erev"]
    nat_wide = load_wide()

    rows = []
    for i in range(12, n - 12):
        cutoff = months[i]
        hist = nat_wide.loc[:cutoff]
        y, m = int(cutoff[:4]), int(cutoff[5:7])
        hz = []
        for _ in range(12):
            m += 1
            if m > 12:
                y, m = y + 1, 1
            hz.append("%04d-%02d" % (y, m))
        fc = M2Quantile().fit(hist).predict(hist, hz)
        target = months[i + 12]

        # 口径 A：季节 naive（= 去年同月 / 即起点月）
        naive = nat["erev"].iloc[i]
        # 口径 B：M2 合并插混 P50 × 外推增程份额（生产）
        lo_e = max(0, i - 57)
        se = min(max(share_extrapolate(nat["erev"].tolist(),
                                       nat["phev_total"].tolist(), lo_e, i, i + 12), 0.0), 0.95)
        phev_fc = float(fc.loc[hz[11], ("phev", 0.5)])
        m2 = phev_fc * se
        # 口径 C：M2 合并插混 P50 × 目标月真实份额（口径上限，只用来看拆分误差）
        actual_total = nat["phev_total"].iloc[i + 12]
        true_share = nat["erev"].iloc[i + 12] / actual_total if actual_total > 0 else 0.0
        m2_oracle = phev_fc * true_share
        # 合并插混本身的预测误差
        phev_actual = float(nat["phev_total"].iloc[i + 12])

        actual = float(nat["erev"].iloc[i + 12])
        rows.append({"origin": cutoff, "target": target, "actual": actual,
                     "naive": round(naive, 0), "m2_split": round(m2, 0),
                     "m2_oracle_split": round(m2_oracle, 0),
                     "phev_total_pred": round(phev_fc, 0), "phev_total_actual": round(phev_actual, 0),
                     "share_used": round(se, 4), "share_true": round(true_share, 4)})

    a = pd.DataFrame(rows)
    for c in ("naive", "m2_split", "m2_oracle_split"):
        a["ape_" + c] = (a[c] - a.actual).abs() / a.actual * 100
    a["ape_phev_total"] = (a.phev_total_pred - a.phev_total_actual).abs() / a.phev_total_actual * 100
    a.to_csv(OUT / "erev_h12_anchor_decomp.csv", index=False, encoding="utf-8-sig")

    mape = {c: round(float(a["ape_" + c].mean()), 2) for c in
            ("naive", "m2_split", "m2_oracle_split")}
    mape["phev_total"] = round(float(a.ape_phev_total.mean()), 2)
    bias = {c: round(float((a[c] / a.actual - 1).mean() * 100), 2) for c in
            ("naive", "m2_split", "m2_oracle_split")}

    # 27 格
    led = pd.read_csv(TASK / "outputs" / "availability_419_vs_441.csv")
    lost = led[(led.powertrain == "erev") & (led.horizon == 12)
               & (led.usable_naive) & (~led.usable_m2)].copy()
    wide = d.pivot_table(index="ym", columns="province", values="erev", aggfunc="sum").fillna(0.0)
    tot = d.pivot_table(index="ym", columns="province", values=["ice", "bev", "phev", "hev", "erev"],
                        aggfunc="sum").fillna(0.0)
    prov_tot = tot["ice"] + tot["bev"] + tot["phev"] + tot["hev"] + tot["erev"]
    share = wide / prov_tot.replace(0, np.nan)
    cells = []
    for _, r in lost.iterrows():
        s = share[r.province].dropna().iloc[-24:]
        cells.append({"province": r.province, "wape_naive": r.wape_naive,
                      "wape_m2": r.wape_m2, "diff": r.diff_pp,
                      "erev_share_mean_24m": round(float(s.mean()) * 100, 2),
                      "erev_share_cv_24m": round(float(s.std() / s.mean()), 3) if s.mean() > 0 else None,
                      "avg_monthly_24m": round(float(prov_tot[r.province].iloc[-24:].mean()), 0)})
    c = pd.DataFrame(cells).sort_values("wape_m2", ascending=False)
    c.to_csv(OUT / "erev_h12_cells.csv", index=False, encoding="utf-8-sig")

    summary = {"origins": len(a), "anchor_mape": mape, "anchor_bias_pct": bias,
               "lost_cells": len(c),
               "lost_wape_naive_mean": round(float(c.wape_naive.mean()), 2),
               "lost_wape_m2_mean": round(float(c.wape_m2.mean()), 2),
               "lost_share_cv_median": round(float(c.erev_share_cv_24m.median()), 3),
               "lost_erev_share_median": round(float(c.erev_share_mean_24m.median()), 2)}
    (OUT / "erev_h12_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(c.head(8).to_string(index=False))


if __name__ == "__main__":
    main()
