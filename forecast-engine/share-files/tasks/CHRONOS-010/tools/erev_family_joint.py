# -*- coding: utf-8 -*-
"""族总量短视界模型 + E（归位口径统一）联合测试（判据 erev-family-1，跑前冻结）。

冻结件：outputs/erev_ab/erev_family_joint_protocol.md
基线 = 生产 F_C（444 格）。只读回测，不改生产默认。

用法：python share-files/tasks/CHRONOS-010/tools/erev_family_joint.py
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

import pandas as pd

TASK_DIR = Path(__file__).resolve().parents[1]
FE = TASK_DIR.parents[2]
sys.path.insert(0, str(FE))
sys.path.insert(0, str(TASK_DIR / "tools"))

import erev_ab_backtest as base  # noqa: E402
import phev_floor_backtest as floor  # noqa: E402
from province.routing import window_of  # noqa: E402

OUT = TASK_DIR / "outputs" / "erev_ab"
PTS = base.PTS
EVAL_H = base.EVAL_H
SHORT = [1, 3, 6]
MODES = ["prod", "J1", "J2", "J1_Eall", "J2_Eall"]


def prod_preds(cell, h):
    """生产 F_C 预测（基线）。"""
    return floor.predictions(cell, h, 0.5, True, "P")


def router_preds(cell, h, split_mode):
    """短视界族总量模型（h<=6）；h12 返回生产 F_C。"""
    if h not in SHORT:
        return prod_preds(cell, h)
    out = prod_preds(cell, h)
    fam = cell["phev_p50"] * cell["fam_ratio"]
    c = cell["contrib"][window_of("erev", h, cell["small"])]
    if split_mode == "C":
        s = c["p_prov"]
    else:
        sp, se = c["shares"]["phev"], c["shares"]["erev"]
        s = se / (sp + se) if sp + se > 0 else cell["se"]
    out["erev"] = fam * s
    out["phev"] = fam * (1.0 - s)
    return out


def predict(cell, h, mode):
    target = cell["target"]
    if mode == "prod":
        out = prod_preds(cell, h)
        whole = sum(out.values())
        f = target / whole if whole > 0 else 1.0
        return {pt: v * f for pt, v in out.items()}
    split_mode = "C" if mode.startswith("J2") else "P"
    out = router_preds(cell, h, split_mode)
    f0 = cell["f0_prod"]
    e_scope_all = mode.endswith("_Eall")
    use_e = h in SHORT or e_scope_all
    if use_e:
        abs_pts = ["bev", "hev", "phev", "erev"]
        scaled = {pt: out[pt] * f0 for pt in abs_pts}
        ice = target - sum(scaled.values())
        return {**scaled, "ice": ice}
    whole = sum(out.values())
    f = target / whole if whole > 0 else 1.0
    return {pt: v * f for pt, v in out.items()}


def evaluate(cache, provinces, wide):
    res = {}
    for mode in MODES:
        acc = {(pt, p, h): [0.0, 0.0, 0] for pt in PTS for p in provinces for h in EVAL_H}
        for item in cache:
            for ph in item["per_h"]:
                h = ph["h"]
                for p in provinces:
                    cell = ph["cells"][p]
                    pred = predict(cell, h, mode)
                    for pt in PTS:
                        a = wide[pt][p][item["i"] + h]
                        if a <= 0:
                            continue
                        s = acc[(pt, p, h)]
                        s[0] += abs(pred[pt] - a)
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
        res[mode] = pd.DataFrame(rows)
    return res


def counts(df, pt=None):
    d = df if pt is None else df[df.powertrain == pt]
    out = {"h%d" % h: int(d[d.horizon == h]["usable"].sum()) for h in EVAL_H}
    out["sum"] = sum(out.values())
    return out


def main():
    months, provinces, wide, nat, total = base.load_panel(base.PANEL)
    cache, origins, _ = base.build_cache(months, provinces, wide, nat, total)
    n = len(months)
    nat_fam = [nat["phev"][k] + nat["erev"][k] for k in range(n)]
    for item in cache:
        item["naive_comb"] = nat_fam[item["i"]]
        for ph in item["per_h"]:
            for c in ph["cells"].values():
                c["naive_comb"] = nat_fam[item["i"]]

    # 族比率 + 生产基线归位因子 f0
    for item in cache:
        i = item["i"]
        lo = max(0, i - 57)
        nf = sum(nat_fam[lo:i + 1])
        for ph in item["per_h"]:
            h = ph["h"]
            for p, cell in ph["cells"].items():
                pf = sum(wide["phev"][p][lo:i + 1]) + sum(wide["erev"][p][lo:i + 1])
                cell["fam_ratio"] = (pf / nf) if nf > 0 else 0.0
                whole0 = sum(prod_preds(cell, h).values())
                cell["f0_prod"] = cell["target"] / whole0 if whole0 > 0 else 1.0

    results = evaluate(cache, provinces, wide)

    # 族模型诊断：新族锚 vs 生产族水平 vs 实际的相对偏差（对数）
    import math
    diag = {h: [] for h in SHORT}
    for item in cache:
        i = item["i"]
        for ph in item["per_h"]:
            h = ph["h"]
            if h not in SHORT:
                continue
            for p in provinces:
                cell = ph["cells"][p]
                prod = prod_preds(cell, h)
                whole = sum(prod.values())
                f_prod = cell["target"] / whole if whole > 0 else 1.0
                fam_prod = (prod["phev"] + prod["erev"]) * f_prod
                fam_new = cell["phev_p50"] * cell["fam_ratio"] * cell["f0_prod"]
                fam_act = wide["phev"][p][i + h] + wide["erev"][p][i + h]
                if min(fam_prod, fam_new, fam_act) > 0:
                    diag[h].append((math.log(fam_new / fam_act),
                                    math.log(fam_prod / fam_act),
                                    math.log(fam_new / fam_prod)))
    family_diag = {
        "h%d" % h: {
            "n": len(v),
            "median_abs_log_new_vs_act": round(statistics.median(abs(a) for a, _, _ in v), 4),
            "median_abs_log_prod_vs_act": round(statistics.median(abs(b) for _, b, _ in v), 4),
            "mean_signed_log_new_vs_prod": round(statistics.mean(c for _, _, c in v), 4),
        } for h, v in diag.items()}


    base_df = results["prod"]
    e_base = counts(base_df, "erev")
    summary = {"origins": len(origins), "by_mode": {}, "family_diag": family_diag}
    guard_pts = (["ice", "bev", "hev"])

    def guard(mode):
        b, x = base_df, results[mode]
        mm = b.merge(x, on=["powertrain", "province", "horizon"], suffixes=("_b", "_x"))
        is_guard = mm["powertrain"].isin(guard_pts) | (
            mm["powertrain"].isin(["phev", "erev"]) & (mm["horizon"] == 12))
        bad = mm[is_guard & mm.usable_b & mm.wape_x.notna() & mm.wape_b.notna()
                 & (mm.wape_x - mm.wape_b > 1.0)]
        return bad

    for m in MODES:
        e = counts(results[m], "erev")
        if m == "prod":
            g = pd.DataFrame(columns=["powertrain", "province", "horizon", "wape_b", "wape_x"])
        else:
            g = guard(m)
        b, x = base_df, results[m]
        mm = b.merge(x, on=["powertrain", "province", "horizon"], suffixes=("_b", "_x"))
        gained = mm[(mm.powertrain == "erev") & (mm.horizon.isin(SHORT))
                    & (~mm.usable_b) & mm.usable_x]
        margins = [float(base.WAPE_LIMIT[h] - w) for h, w in zip(gained.horizon, gained.wape_x)]
        g1 = (e["h1"] + e["h3"] + e["h6"] >= 12 and e["h1"] >= e_base["h1"]
              and e["h3"] >= e_base["h3"] and e["h6"] >= e_base["h6"])
        g2 = counts(results[m])["sum"] >= 444
        g3 = len(g) <= 2
        g4 = e["h12"] >= e_base["h12"]
        g5 = bool(all(x >= 1.0 for x in margins)) if len(margins) else False
        summary["by_mode"][m] = {
            "erev": e, "all": counts(results[m]),
            "G1": bool(g1), "G2": bool(g2), "G3_guard": int(len(g)), "G3": bool(g3),
            "G4": bool(g4), "G5_margin_min": round(min(margins), 2) if margins else None,
            "G5": g5,
            "pass": bool(m != "prod" and g1 and g2 and g3 and g4 and g5),
            "gained": gained[["province", "horizon", "wape_b", "wape_x"]].round(2).to_dict("records"),
            "guard_cells": g[["powertrain", "province", "horizon", "wape_b", "wape_x"]]
            .round(2).to_dict("records"),
        }

    cells = base_df[["powertrain", "province", "horizon", "n_eff"]].copy()
    for m in MODES:
        cells["wape_" + m] = results[m]["wape"].round(2)
        cells["usable_" + m] = results[m]["usable"]
    cells.to_csv(OUT / "erev_family_joint_cells.csv", index=False, encoding="utf-8-sig")
    (OUT / "erev_family_joint.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print("基线（F_C）:", summary["by_mode"]["prod"]["erev"], summary["by_mode"]["prod"]["all"])
    print("族模型诊断:", json.dumps(family_diag, ensure_ascii=False))
    for m in MODES[1:]:
        v = summary["by_mode"][m]
        print("%-9s erev=%s all=%s G1=%s G2=%s G3=%d G4=%s G5=%s pass=%s" % (
            m, v["erev"], v["all"]["sum"], v["G1"], v["G2"], v["G3_guard"], v["G4"],
            v["G5_margin_min"], v["pass"]))


if __name__ == "__main__":
    main()
