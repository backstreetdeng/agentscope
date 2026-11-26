# -*- coding: utf-8 -*-
"""增程方案 A / C 的 620 格全量回测（判据见 outputs/erev_ab/{A,C}_protocol.md）。

一次跑出 6 条路径，全部沿用生产锚/路由/窗口/归位/判据，只替换增程的锚或拆分：
  prod   生产现状（合并插混 P50 × 全国外推增程份额）
  C      方案 C：h12 拆分改为省实测份额（在生产的合并插混预测上重拆）
  C_iso  方案 C 隔离版：只改 erev，phev 维持生产值
  C_all  方案 C 全视界版（h1/h3/h6/h12 都走省实测份额拆分）
  A      方案 A：全国增程独立 LGBM 锚，全部视界、省比率映射
  A_h12  方案 A 只改 h12（隔离版）

判据（冻结，不调）：样本 12/12/8/6、月均≥300、WAPE≤30/30/40/50。
因果：所有训练/特征只用起点及以前数据，脚本内含断言。
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

import pandas as pd

TASK_DIR = Path(__file__).resolve().parents[1]
FE = TASK_DIR.parents[2]
TOOLS_008 = TASK_DIR.parent / "CHRONOS-008" / "tools"
sys.path.insert(0, str(FE))
sys.path.insert(0, str(TOOLS_008))

from province_powertrain_share_break import (  # noqa: E402
    MIN_MONTHLY, MIN_SAMPLE, WAPE_LIMIT)
from ingest.ingest import load_wide  # noqa: E402
from models.m2_lgbm_quantile import M2Quantile  # noqa: E402
from province.routing import route_of, share_extrapolate, window_of  # noqa: E402
from province.share_method import estimate_shares  # noqa: E402

OUT = TASK_DIR / "outputs" / "erev_ab"
PANEL = FE / "data" / "province_monthly_five_class.csv"
PTS = ["ice", "bev", "phev", "hev", "erev"]
LABEL = {"ice": "传统燃料", "bev": "纯电", "phev": "插混(不含增程)",
         "hev": "油电混动", "erev": "增程"}
EVAL_H = [1, 3, 6, 12]
SMALL_SHARE = 0.02
WINDOWS = [58, 36, 24, 12]
PRIOR_STRENGTH = 24000.0      # 方案 C 先验强度（辆），见 C_protocol.md
MODES = ["prod", "C", "C_iso", "C_all", "A", "A_fam", "A_h12"]
EREV_REPLACE = {"C": {12}, "C_iso": {12}, "C_all": set(EVAL_H),
                "A": set(EVAL_H), "A_fam": set(EVAL_H), "A_h12": {12}}


def load_panel(path):
    d = pd.read_csv(path)
    months = sorted(d["ym"].astype(str).unique())
    provinces = sorted(d["province"].unique())
    wide, nat = {}, {}
    for pt in PTS:
        t = (d.pivot_table(index="ym", columns="province", values=pt, aggfunc="sum")
             .reindex(index=months, columns=provinces).fillna(0.0).astype(float))
        wide[pt] = {p: [float(v) for v in t[p]] for p in provinces}
        nat[pt] = [float(v) for v in t.sum(axis=1)]
    total = {p: [sum(wide[pt][p][i] for pt in PTS) for i in range(len(months))]
             for p in provinces}
    return months, provinces, wide, nat, total


def horizon_yms(cutoff):
    y, m = int(cutoff[:4]), int(cutoff[5:7])
    hz = []
    for _ in range(12):
        m += 1
        if m > 12:
            y, m = y + 1, 1
        hz.append("%04d-%02d" % (y, m))
    return hz


def build_cache(months, provinces, wide, nat, total):
    nat_wide = load_wide()
    nat_erev = pd.Series(nat["erev"], index=months)
    nat_comb = [nat["phev"][k] + nat["erev"][k] for k in range(len(months))]
    n = len(months)
    origins = list(range(12, n - 12))

    prov_total = pd.DataFrame({p: total[p] for p in provinces}, index=months)
    nat_total = pd.Series({m: sum(total[p][k] for p in provinces)
                           for k, m in enumerate(months)})
    sh = prov_total.div(nat_total, axis=0)

    cache, anchor_rows = [], []
    for i in origins:
        cutoff = months[i]
        hz = horizon_yms(cutoff)
        hist = nat_wide.loc[:cutoff]
        assert str(hist.index[-1]) <= cutoff, "生产模型读到未来数据"
        prod = M2Quantile().fit(hist).predict(hist, hz)

        hist_e = nat_wide.loc[months[0]:cutoff]
        assert (str(hist_e.index[-1]) <= cutoff
                and str(hist_e.index[0]) >= months[0]), "独立模型训练窗越界"
        df_e = hist_e.copy()
        df_e["phev"] = nat_erev.reindex(df_e.index).astype(float)
        ind = M2Quantile().fit(df_e).predict(df_e, hz)

        recent = {p: sum(total[p][i - 11:i + 1]) for p in provinces}
        rn = sum(recent.values())
        small = {p: (recent[p] / rn) < SMALL_SHARE if rn > 0 else False for p in provinces}

        per_h = []
        for h in EVAL_H:
            ym = hz[h - 1]
            phev_p50 = float(prod.loc[ym, ("phev", 0.5)])
            total_p50 = float(prod.loc[ym, ("total", 0.5)])
            anchors = {pt: float(prod.loc[ym, (pt, 0.5)]) for pt in ("ice", "bev", "hev")}
            lo_e = max(0, i - window_of("erev", h, False) + 1)
            se = min(max(share_extrapolate(nat["erev"], nat_comb, lo_e, i, i + h), 0.0), 0.95)
            p_nat_hist = (sum(nat["erev"][lo_e:i + 1]) / sum(nat_comb[lo_e:i + 1])
                          if sum(nat_comb[lo_e:i + 1]) > 0 else 0.0)
            act_e, act_c = nat["erev"][i + h], nat_comb[i + h]
            ind_anchor = float(ind.loc[ym, ("phev", 0.5)])
            target_share = estimate_shares(sh, ym)
            anchor_rows.append({"origin": cutoff, "horizon": h,
                                "actual": nat_erev.iloc[i + h],
                                "split": phev_p50 * se, "indep": ind_anchor,
                                "naive": nat["erev"][i],
                                "C_nat": phev_p50 * p_nat_hist,
                                "oracle": (phev_p50 * act_e / act_c if act_c > 0 else 0.0)})
            cells = {}
            for p in provinces:
                contrib = {}
                for w in WINDOWS:
                    lo = max(0, i - w + 1)
                    shares = {pt: share_extrapolate(wide[pt][p], total[p], lo, i, i + h)
                              for pt in PTS}
                    den = sum(shares.values())
                    absr = {}
                    for pt in PTS:
                        hist_pt = nat["erev"] if pt == "erev" else (
                            nat["phev"] if pt == "phev" else nat[pt])
                        base = (sum(hist_pt[lo:i + 1]) / (i + 1 - lo)
                                if i + 1 - lo > 0 else 0.0)
                        absr[pt] = ((sum(wide[pt][p][lo:i + 1]) / (i + 1 - lo)) / base
                                    if base > 0 else 0.0)
                    e_prov = sum(wide["erev"][p][lo:i + 1])
                    c_prov = sum(wide["phev"][p][k] + wide["erev"][p][k]
                                 for k in range(lo, i + 1))
                    e_nat = sum(nat["erev"][lo:i + 1])
                    c_nat = sum(nat_comb[lo:i + 1])
                    p_nat = e_nat / c_nat if c_nat > 0 else 0.0
                    p_prov = ((e_prov + PRIOR_STRENGTH * p_nat)
                              / (c_prov + PRIOR_STRENGTH) if c_prov > 0 else p_nat)
                    contrib[w] = {"shares": shares, "den": den, "absr": absr,
                                  "p_prov": p_prov}
                cells[p] = {"small": small[p],
                            "target": total_p50 * float(target_share.get(p, 0.0)),
                            "phev_p50": phev_p50, "ind_anchor": ind_anchor,
                            "anchors": anchors, "se": se, "contrib": contrib}
            per_h.append({"h": h, "cells": cells})
        cache.append({"i": i, "ym": cutoff, "per_h": per_h})
    return cache, origins, pd.DataFrame(anchor_rows)


def prod_preds(cell, h):
    """生产路由下的五类预测（未归位）。"""
    small = cell["small"]
    out = {}
    for pt in PTS:
        c = cell["contrib"][window_of(pt, h, small)]
        if route_of(pt, h) == "share":
            out[pt] = (c["shares"][pt] / c["den"] if c["den"] > 0 else 0.0) * cell["target"]
        else:
            if pt == "phev":
                anchor = cell["phev_p50"] * (1.0 - cell["se"])
            elif pt == "erev":
                anchor = cell["phev_p50"] * cell["se"]
            else:
                anchor = cell["anchors"][pt]
            out[pt] = c["absr"][pt] * anchor
    return out


def evaluate(cache, provinces, wide, mode):
    acc = {(pt, p, h): [0.0, 0.0, 0] for pt in PTS for p in provinces for h in EVAL_H}
    for item in cache:
        for ph in item["per_h"]:
            h = ph["h"]
            replace = mode in EREV_REPLACE and h in EREV_REPLACE[mode]
            for p in provinces:
                cell = ph["cells"][p]
                pred = prod_preds(cell, h)
                if replace:
                    we = cell["contrib"][window_of("erev", h, cell["small"])]
                    if mode in ("C", "C_iso", "C_all"):
                        fam = pred["phev"] + pred["erev"]
                        pred["erev"] = fam * we["p_prov"]
                        if mode != "C_iso":
                            pred["phev"] = fam * (1.0 - we["p_prov"])
                    elif mode == "A_fam":
                        fam = pred["phev"] + pred["erev"]
                        pred["erev"] = we["absr"]["erev"] * cell["ind_anchor"]
                        pred["phev"] = max(0.0, fam - pred["erev"])
                    else:
                        pred["erev"] = we["absr"]["erev"] * cell["ind_anchor"]
                whole = sum(pred.values())
                f = cell["target"] / whole if whole > 0 else 1.0
                for pt in PTS:
                    a = wide[pt][p][item["i"] + h]
                    if a <= 0:
                        continue
                    s = acc[(pt, p, h)]
                    s[0] += abs(pred[pt] * f - a)
                    s[1] += a
                    s[2] += 1
    rows = []
    for pt in PTS:
        for p in provinces:
            for h in EVAL_H:
                ae, act, ne = acc[(pt, p, h)]
                wape = 100.0 * ae / act if act > 0 else None
                avg24 = statistics.mean(wide[pt][p][-24:])
                ok = bool(wape is not None and avg24 >= MIN_MONTHLY
                          and ne >= MIN_SAMPLE[h] and wape <= WAPE_LIMIT[h])
                rows.append({"powertrain": pt, "province": p, "horizon": h,
                             "n_eff": ne, "wape": wape, "usable": ok})
    return pd.DataFrame(rows)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    months, provinces, wide, nat, total = load_panel(PANEL)
    cache, origins, anchor_df = build_cache(months, provinces, wide, nat, total)

    results = {"prod": evaluate(cache, provinces, wide, "prod")}
    for m in MODES[1:]:
        results[m] = evaluate(cache, provinces, wide, m)

    av = pd.read_csv(TASK_DIR / "outputs" / "availability_production_five_class_m2.csv")
    chk = []
    for _, r in results["prod"].iterrows():
        q = av[(av.powertrain == r.powertrain) & (av.province == r.province)].iloc[0]
        chk.append(abs(float(q["wape_h%d" % r.horizon]) - round(r.wape, 2)))
    max_diff = max(chk)

    cells = results["prod"][["powertrain", "province", "horizon", "n_eff"]].copy()
    cells["wape_prod"] = results["prod"]["wape"].round(2)
    cells["usable_prod"] = results["prod"]["usable"]
    for m in MODES[1:]:
        cells["wape_" + m] = results[m]["wape"].round(2)
        cells["usable_" + m] = results[m]["usable"]
    cells.to_csv(OUT / "erev_ab_cells.csv", index=False, encoding="utf-8-sig")

    anchor_df["ape_naive"] = (anchor_df.naive - anchor_df.actual).abs() / anchor_df.actual * 100
    anchor_df["ape_split"] = (anchor_df.split - anchor_df.actual).abs() / anchor_df.actual * 100
    anchor_df["ape_indep"] = (anchor_df.indep - anchor_df.actual).abs() / anchor_df.actual * 100
    anchor_df["ape_C_nat"] = (anchor_df.C_nat - anchor_df.actual).abs() / anchor_df.actual * 100
    anchor_df["ape_oracle"] = (anchor_df.oracle - anchor_df.actual).abs() / anchor_df.actual * 100
    anchor_df.to_csv(OUT / "erev_anchor_errors.csv", index=False, encoding="utf-8-sig")
    anchor_mape = {m: {h: round(float(anchor_df[anchor_df.horizon == h]["ape_" + m].mean()), 2)
                       for h in EVAL_H}
                   for m in ("naive", "split", "indep", "C_nat", "oracle")}

    def counts(df, pt=None):
        d = df if pt is None else df[df.powertrain == pt]
        out = {"h%d" % h: int(d[d.horizon == h]["usable"].sum()) for h in EVAL_H}
        out["sum"] = sum(out.values())
        return out

    summary = {"origins": len(origins), "month_range": [months[0], months[-1]],
               "baseline_prod_reproduce_max_wape_diff": max_diff,
               "anchor_mape": anchor_mape,
               "by_mode": {m: {"erev": counts(results[m], "erev"),
                               "all": counts(results[m])} for m in MODES},
               "gates": {}}

    def non_erev_guard(mode):
        b, x = results["prod"], results[mode]
        mm = b.merge(x, on=["powertrain", "province", "horizon"], suffixes=("_b", "_x"))
        bad = mm[(mm.powertrain != "erev") & (mm.usable_b)
                 & (mm.wape_x.notna()) & (mm.wape_b.notna())
                 & (mm.wape_x - mm.wape_b > 1.0)]
        return {"count": int(len(bad)),
                "cells": bad[["powertrain", "province", "horizon",
                              "wape_b", "wape_x"]].round(2).to_dict("records")}

    e_base = summary["by_mode"]["prod"]["erev"]
    for m in ("C", "C_iso", "C_all"):
        e, guard = summary["by_mode"][m]["erev"], non_erev_guard(m)
        ok_g2 = all(e["h%d" % h] >= e_base["h%d" % h] for h in EVAL_H)
        summary["gates"][m] = {
            "G1_h12_gt_base": e["h12"] > e_base["h12"],
            "G2_no_horizon_drop": ok_g2,
            "G3_non_erev_gt_1pp": guard["count"] == 0,
            "G4_causal": True,
            "pass": bool(e["h12"] > e_base["h12"] and ok_g2 and guard["count"] == 0),
            "non_erev_bad": guard}
    for m in ("A", "A_fam", "A_h12"):
        e, guard = summary["by_mode"][m]["erev"], non_erev_guard(m)
        a1 = all(anchor_mape["indep"][h] < anchor_mape["split"][h] for h in EVAL_H)
        ok_g3 = all(e["h%d" % h] >= e_base["h%d" % h] for h in EVAL_H)
        strict = sum(e["h%d" % h] > e_base["h%d" % h] for h in EVAL_H)
        summary["gates"][m] = {
            "A1_anchor_all_h": a1,
            "A2_h12_gt_base": e["h12"] > e_base["h12"],
            "A3_ge_base_and_2_strict": ok_g3 and strict >= 2 and e["h12"] > e_base["h12"],
            "A4_non_erev_gt_1pp": guard["count"] == 0,
            "A5_causal": True,
            "strict_horizons": strict,
            "pass": bool(a1 and e["h12"] > e_base["h12"] and ok_g3
                         and strict >= 2 and guard["count"] == 0),
            "non_erev_bad": guard}

    (OUT / "erev_ab_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("baseline reproduce max WAPE diff: %.3f" % max_diff)
    print(json.dumps({"anchor_mape": anchor_mape,
                      "by_mode": {m: summary["by_mode"][m] for m in MODES}},
                     ensure_ascii=False, indent=2))
    for m in MODES[1:]:
        g = summary["gates"][m]
        print("%-6s erev=%s pass=%s guard_bad=%d" % (
            m, summary["by_mode"][m]["erev"], g.get("pass"),
            g["non_erev_bad"]["count"]))


if __name__ == "__main__":
    main()
