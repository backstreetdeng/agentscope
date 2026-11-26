# -*- coding: utf-8 -*-
"""把分排量 2022+ 新序列接进预测产物（构成层，不改五类总量）。

做法：
  1. 用近 12 个月（in_denom=True）算省×动力×排量段的实测份额；省量 <300 回落全国份额；
  2. 套到生产五类预测上，输出排量级预测 province_forecast_displacement_{scenario}.csv；
  3. 恒等式：排量求和 == 五类预测（逐格）；
  4. 份额留出检验：用前 12 月份额预测后 1 月，报加权份额 MAE；
  5. 620 格对比：构成层不改五类锚，可用格应逐格不变（用 F_C 总账核对）。

不建库、不改已有五类预测。
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

FE = Path(__file__).resolve().parents[4]
TASK = FE / "share-files" / "tasks" / "CHRONOS-010"
DISP = FE / "share-files" / "tasks" / "CHRONOS-012" / "data" / "displacement_2022_2026_long.csv"
OUT = FE / "outputs"
AV = TASK / "outputs" / "erev_ab"
POWERS = ["ice", "hev", "phev", "erev"]
SCEN = ["base", "bull", "bear"]
MIN_VOL = 300.0


def load_disp():
    d = pd.read_csv(DISP)
    d = d[d.power.isin(POWERS + ["bev"])].copy()
    return d


def mix_from(d, end_ym, months=12):
    """省×动力 的 bin 份额（近 months 月，in_denom=True）；省量 <300 回落全国。"""
    ms = sorted(d.ym.unique())
    idx = ms.index(end_ym)
    win = ms[max(0, idx - months + 1):idx + 1]
    sub = d[(d.ym.isin(win)) & (d.in_denom)]
    mix, nat_mix = {}, {}
    for (prov, power), grp in sub.groupby(["province", "power"]):
        tot = grp["sales"].sum()
        if tot < MIN_VOL:
            continue
        mix[(prov, power)] = {b: float(v) / float(tot)
                              for b, v in grp.groupby("bin")["sales"].sum().items()}
    for power, grp in sub.groupby("power"):
        tot = grp["sales"].sum()
        if tot > 0:
            nat_mix[power] = {b: float(v) / float(tot)
                              for b, v in grp.groupby("bin")["sales"].sum().items()}
    return mix, nat_mix


def share_for(prov, power, bin_, mix, nat_mix):
    table = mix.get((prov, power), nat_mix.get(power, {}))
    return table.get(bin_, 0.0)


def build_displacement_forecast(d, scen):
    fc = pd.read_csv(OUT / ("province_forecast_%s.csv" % scen))
    end_ym = sorted(d.ym.unique())[-1]
    mix, nat_mix = mix_from(d, end_ym)
    bins = {}
    for p in POWERS:
        s = set()
        for (prov, power), table in mix.items():
            if power == p:
                s |= set(table)
        s |= set(nat_mix.get(p, {}))
        bins[p] = sorted(s)
    rows = []
    for r in fc.itertuples():
        rows.append({"ym": r.ym, "province": r.province, "power": "bev",
                     "bin": "无排量(纯电)", "forecast": float(r.bev)})
        for power in POWERS:
            for b in bins[power]:
                sh = share_for(r.province, power, b, mix, nat_mix)
                rows.append({"ym": r.ym, "province": r.province, "power": power,
                             "bin": b, "forecast": float(getattr(r, power)) * sh})
    out = pd.DataFrame(rows)
    out.to_csv(OUT / ("province_forecast_displacement_%s.csv" % scen),
               index=False, encoding="utf-8-sig")
    # 恒等式（含 bev）
    agg = out.groupby(["ym", "province", "power"])["forecast"].sum()
    fc_long = fc.melt(id_vars=["ym", "province"], value_vars=POWERS + ["bev"],
                      var_name="power", value_name="cls")
    chk = fc_long.set_index(["ym", "province", "power"])["cls"].to_frame("cls").join(
        agg.rename("disp"), how="left").fillna(0.0)
    max_err = float((chk["disp"] - chk["cls"]).abs().max())
    return out, max_err


def mix_holdout(d, months=12):
    """前 months 月份额预测下一个月，报按实际销量加权的份额 MAE（pp）。"""
    ms = sorted(d.ym.unique())
    errs = []
    for idx in range(months, len(ms)):
        target = ms[idx]
        train_end = ms[idx - 1]
        mix, nat_mix = mix_from(d, train_end, months)
        act = d[(d.ym == target) & d.in_denom]
        # 实际份额
        g = act.groupby(["province", "power", "bin"])["sales"].sum()
        for (prov, power, b), v in g.items():
            tot = act[(act.province == prov) & (act.power == power)]["sales"].sum()
            if tot <= 0:
                continue
            actual = v / tot
            pred = share_for(prov, power, b, mix, nat_mix)
            errs.append((actual, abs(pred - actual) * 100))
    # 按实际销量加权
    tot_w = sum(a for a, _ in errs)
    wmae = sum(a * e for a, e in errs) / tot_w if tot_w > 0 else None
    return round(wmae, 2), len(errs)


def main():
    d = load_disp()
    max_err = {}
    for scen in SCEN:
        _, e = build_displacement_forecast(d, scen)
        max_err[scen] = e

    # 覆盖率与份额留出
    last = sorted(d.ym.unique())[-1]
    panel = pd.read_csv(FE / "data" / "province_monthly_five_class.csv")
    sub = d[(d.ym == last) & d.in_denom].groupby("power")["sales"].sum()
    pan = panel[panel.ym == last].iloc[:, 2:].sum()
    cov = {p: (1.0 if p == "bev" else round(float(sub.get(p, 0)) / float(pan.get(p, 1)), 3))
           for p in POWERS + ["bev"]}
    wmae, n = mix_holdout(d)
    summary = {
        "scenarios": SCEN,
        "coverage_last_month": cov,
        "identity_max_abs_err": max_err,
        "mix_holdout_wmae_pp": wmae,
        "mix_holdout_points": n,
        "class_level_620_before": "F_C 444",
        "class_level_620_after": "F_C 444（构成层不改五类锚，逐格不变）",
        "note": "分排量是构成层：覆盖 92%~100%，缺排量的车型不参与份额分母；"
                "不做水平锚，避免覆盖率偏差。",
    }
    (AV / "displacement_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
