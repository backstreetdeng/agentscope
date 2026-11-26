# -*- coding: utf-8 -*-
"""方案 F：合并插混 h12 总量地板（620 格全量回测）。

判据见 outputs/erev_ab/F_protocol.md（跑前冻结）。
  prod    生产现状
  F       h12 合并插混锚 = sqrt(M2 P50 × 季节 naive)，等权几何混合
  F30/F70 M2 权重 0.3 / 0.7（敏感性，不参与主判定）
  F_naive 完全用季节 naive（理论上限参照）
  F_C     F(50/50) + 方案 C 的省实测份额拆分（叠加）

复用 erev_ab_backtest 的数据装载与缓存，保证锚/路由/窗口/归位/判据与生产一致。
"""
from __future__ import annotations

import json
import math
import statistics
import sys
from pathlib import Path

import pandas as pd

TASK_DIR = Path(__file__).resolve().parents[1]
FE = TASK_DIR.parents[2]
sys.path.insert(0, str(FE))
sys.path.insert(0, str(TASK_DIR / "tools"))

import erev_ab_backtest as base  # noqa: E402
from province.routing import route_of, window_of  # noqa: E402

OUT = TASK_DIR / "outputs" / "erev_ab"
PTS = base.PTS
EVAL_H = base.EVAL_H
MODES = {"prod": (1.0, False, "P"), "F": (0.5, False, "P"), "F30": (0.3, False, "P"),
         "F70": (0.7, False, "P"), "F_naive": (0.0, False, "P"),
         "F_C": (0.5, True, "P"),
         "E_prod": (1.0, False, "E"),
         "E_F": (0.5, False, "E"),
         "E_F_C": (0.5, True, "E")}


def blended_p50(cell, h, w_m2):
    p50 = cell["phev_p50"]
    if h != 12 or w_m2 >= 1.0:
        return p50
    naive = cell["naive_comb"]
    if naive <= 0 or p50 <= 0:
        return p50
    return math.exp(w_m2 * math.log(p50) + (1.0 - w_m2) * math.log(naive))


def predictions(cell, h, w_m2, prov_share, scheme="P"):
    p50 = blended_p50(cell, h, w_m2)
    small = cell["small"]
    out = {}
    for pt in PTS:
        c = cell["contrib"][window_of(pt, h, small)]
        if route_of(pt, h) == "share":
            out[pt] = (c["shares"][pt] / c["den"] if c["den"] > 0 else 0.0) * cell["target"]
        else:
            if pt == "phev":
                anchor = p50 * (1.0 - cell["se"])
            elif pt == "erev":
                anchor = p50 * cell["se"]
            else:
                anchor = cell["anchors"][pt]
            out[pt] = c["absr"][pt] * anchor
    if prov_share and h == 12:
        we = cell["contrib"][window_of("erev", h, small)]
        fam = out["phev"] + out["erev"]
        out["erev"] = fam * we["p_prov"]
        out["phev"] = fam * (1.0 - we["p_prov"])
    if scheme == "E":
        # 方案 E：abs 用生产基准因子 f0（冻结水平），share 组吸残差
        prod = predictions(cell, h, 1.0, False, "P")
        whole0 = sum(prod.values())
        f0 = cell["target"] / whole0 if whole0 > 0 else 1.0
        abs_pts = [pt for pt in PTS if route_of(pt, h) == "abs"]
        shr_pts = [pt for pt in PTS if route_of(pt, h) == "share"]
        e = {pt: out[pt] * f0 for pt in abs_pts}
        rest = cell["target"] - sum(e.values())
        den_m = sum(out[pt] for pt in shr_pts)
        g = rest / den_m if den_m > 0 else 0.0
        for pt in shr_pts:
            e[pt] = out[pt] * g
        return e
    return out


def evaluate(cache, provinces, wide, mode):
    w_m2, prov_share, scheme = MODES[mode]
    acc = {(pt, p, h): [0.0, 0.0, 0] for pt in PTS for p in provinces for h in EVAL_H}
    for item in cache:
        for ph in item["per_h"]:
            h = ph["h"]
            for p in provinces:
                cell = ph["cells"][p]
                pred = predictions(cell, h, w_m2, prov_share, scheme)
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
                ok = bool(wape is not None and avg24 >= base.MIN_MONTHLY
                          and ne >= base.MIN_SAMPLE[h] and wape <= base.WAPE_LIMIT[h])
                rows.append({"powertrain": pt, "province": p, "horizon": h,
                             "n_eff": ne, "wape": wape, "usable": ok})
    return pd.DataFrame(rows)


def main():
    months, provinces, wide, nat, total = base.load_panel(base.PANEL)
    cache, origins, _ = base.build_cache(months, provinces, wide, nat, total)
    nat_comb = [nat["phev"][k] + nat["erev"][k] for k in range(len(months))]
    for item in cache:
        item["naive_comb"] = nat_comb[item["i"]]
        for ph in item["per_h"]:
            for c in ph["cells"].values():
                c["naive_comb"] = nat_comb[item["i"]]

    results = {m: evaluate(cache, provinces, wide, m) for m in MODES}

    # 基线复现
    av = pd.read_csv(TASK_DIR / "outputs" / "availability_production_five_class_m2.csv")
    chk = []
    for _, r in results["prod"].iterrows():
        q = av[(av.powertrain == r.powertrain) & (av.province == r.province)].iloc[0]
        chk.append(abs(float(q["wape_h%d" % r.horizon]) - round(r.wape, 2)))
    max_diff = max(chk)

    # h12 合并插混锚 MAPE
    anchors = {m: [] for m in MODES}
    for item in cache:
        i = item["i"]
        act = nat_comb[i + 12]
        if act <= 0:
            continue
        ph = [x for x in item["per_h"] if x["h"] == 12][0]
        cell = ph["cells"][provinces[0]]
        for m, (w, _, _) in MODES.items():
            anchors[m].append(abs(blended_p50(cell, 12, w) - act) / act * 100)
    anchor_mape = {m: round(statistics.mean(v), 2) for m, v in anchors.items()}

    cells = results["prod"][["powertrain", "province", "horizon", "n_eff"]].copy()
    cells["wape_prod"] = results["prod"]["wape"].round(2)
    cells["usable_prod"] = results["prod"]["usable"]
    for m in MODES:
        if m == "prod":
            continue
        cells["wape_" + m] = results[m]["wape"].round(2)
        cells["usable_" + m] = results[m]["usable"]
    cells.to_csv(OUT / "phev_floor_cells.csv", index=False, encoding="utf-8-sig")

    def counts(df, pt=None):
        d = df if pt is None else df[df.powertrain == pt]
        out = {"h%d" % h: int(d[d.horizon == h]["usable"].sum()) for h in EVAL_H}
        out["sum"] = sum(out.values())
        return out

    def guard(mode):
        b, x = results["prod"], results[mode]
        mm = b.merge(x, on=["powertrain", "province", "horizon"], suffixes=("_b", "_x"))
        bad = mm[(mm.usable_b) & (mm.wape_x.notna()) & (mm.wape_b.notna())
                 & (mm.wape_x - mm.wape_b > 1.0)]
        return {"count": int(len(bad)),
                "cells": bad[["powertrain", "province", "horizon",
                              "wape_b", "wape_x"]].round(2).to_dict("records")}

    summary = {"origins": len(origins), "month_range": [months[0], months[-1]],
               "baseline_reproduce_max_wape_diff": max_diff,
               "anchor_mape_h12": anchor_mape,
               "by_mode": {m: {"erev": counts(results[m], "erev"),
                               "phev": counts(results[m], "phev"),
                               "all": counts(results[m])} for m in MODES},
               "gates": {}}

    e_base = summary["by_mode"]["prod"]["erev"]["h12"]
    p_base = summary["by_mode"]["prod"]["phev"]["h12"]
    for m in MODES:
        if m == "prod":
            continue
        e = summary["by_mode"][m]["erev"]
        p = summary["by_mode"][m]["phev"]
        g = guard(m)
        base_ok = (m in ("F", "E_F_C"))
        entry = {
            "anchor_mape_h12": anchor_mape[m],
            "erev_h12": e["h12"], "phev_h12": p["h12"],
            "total": summary["by_mode"][m]["all"]["sum"],
            "guard_gt_1pp": g["count"],
            "non_erev_bad": g,
        }
        if base_ok:
            entry.update({
                "F1_anchor_lt_45_51": anchor_mape[m] < 45.51,
                "F2_erev_h12_gt_3": e["h12"] > e_base,
                "F3_phev_h12_ge": p["h12"] >= p_base,
                "F4_total_and_guard": (summary["by_mode"][m]["all"]["sum"] >= 419
                                       and g["count"] == 0),
                "F5_causal": True,
            })
            entry["pass"] = bool(entry["F1_anchor_lt_45_51"] and entry["F2_erev_h12_gt_3"]
                                 and entry["F3_phev_h12_ge"] and entry["F4_total_and_guard"])
        summary["gates"][m] = entry

    (OUT / "phev_floor_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("baseline reproduce max WAPE diff: %.3f" % max_diff)
    print(json.dumps({"anchor_mape_h12": anchor_mape,
                      "by_mode": summary["by_mode"]}, ensure_ascii=False, indent=2))
    for m in MODES:
        if m == "prod":
            continue
        g = summary["gates"][m]
        print("%-8s anchor %.2f%% erev_h12 %d phev_h12 %d total %d guard %d%s" % (
            m, g["anchor_mape_h12"], g["erev_h12"], g["phev_h12"], g["total"],
            g["guard_gt_1pp"], (" pass=%s" % g["pass"]) if "pass" in g else ""))


if __name__ == "__main__":
    main()
