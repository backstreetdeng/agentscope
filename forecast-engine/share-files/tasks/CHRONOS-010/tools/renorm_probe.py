# -*- coding: utf-8 -*-
"""归位缩放口径对照（只读探针，CHRONOS-010 方案轮）。

只跑不切：不改生产代码、不改 window_route_table、不覆盖既有产物。
产物落 outputs/renorm_plan/。

六种口径（同一锚/省总量/判据，只换归位方式）：
  P 现状        f = 省总量 / Σ五类预测，五类同乘 f
  A 组内归一化   abs 不缩放；share 组内归一化份额，吃残差（省总量 − Σabs）
  B 残差给 abs  share 沿用现状公式；abs 组等比例缩到残差
  C 不缩放      只作对照（破坏闭合），用于说明归位不可省
  E 冻结水平     abs = 自身 raw × 生产基准 f0（= 现状值）；share 组等比例吸残差
  F E + ICE 锚定 ICE 也取生产值，仅 phev/erev 吸残差
窗口场景：prod（生产窗口）/ sw9（T2 通过复验的 9 项同时启用）。
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

import numpy as np
import pandas as pd

FE = Path(__file__).resolve().parents[4]
TASK = FE / "share-files" / "tasks" / "CHRONOS-010"
sys.path.insert(0, str(FE))
sys.path.insert(0, str(FE / "share-files" / "tasks" / "CHRONOS-008" / "tools"))

from province_powertrain_share_break import MIN_MONTHLY, MIN_SAMPLE, WAPE_LIMIT  # noqa: E402
from ingest.ingest import load_wide  # noqa: E402
from models.m2_lgbm_quantile import M2Quantile  # noqa: E402
from province.routing import route_of, share_extrapolate, window_of  # noqa: E402
from province.share_method import estimate_shares  # noqa: E402

OUT = TASK / "outputs" / "renorm_plan"
PANEL = FE / "data" / "province_monthly_five_class.csv"
PTS = ["ice", "bev", "phev", "hev", "erev"]
EVAL_H = [1, 3, 6, 12]
SMALL_SHARE = 0.02
WINDOWS = [58, 36, 24, 12]
OV9 = {("bev", 1): 12, ("bev", 3): 12, ("bev", 6): 12,
       ("phev", 1): 24, ("phev", 3): 12, ("phev", 6): 12,
       ("erev", 1): 12, ("erev", 3): 12, ("erev", 6): 12}
SCHEMES = ["P", "A", "B", "C", "E", "F"]
KEY = ["powertrain", "province", "horizon"]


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
    total = {p: [sum(wide[pt][p][k] for pt in PTS) for k in range(len(months))]
             for p in provinces}
    return months, provinces, wide, nat, total


def national_anchors(nat_wide, cutoff):
    hist = nat_wide.loc[:cutoff]
    y, m = int(cutoff[:4]), int(cutoff[5:7])
    hz = []
    for _ in range(12):
        m += 1
        if m > 12:
            y, m = y + 1, 1
        hz.append("%04d-%02d" % (y, m))
    fc = M2Quantile().fit(hist).predict(hist, hz)
    return hz, {pt: [float(fc.loc[ym, (pt, 0.5)]) for ym in hz]
                for pt in ("total", "bev", "phev", "hev", "ice")}


def build_cache():
    months, provinces, wide, nat, total = load_panel(PANEL)
    nat_wide = load_wide()
    n = len(months)
    origins = list(range(12, n - 12))
    prov_total = pd.DataFrame({p: total[p] for p in provinces}, index=months)
    nat_total = pd.Series({m: sum(total[p][k] for p in provinces)
                           for k, m in enumerate(months)})
    sh = prov_total.div(nat_total, axis=0)
    nat_phev_total = [nat["phev"][k] + nat["erev"][k] for k in range(n)]

    cache = []
    for i in origins:
        hz, nat_fc = national_anchors(nat_wide, months[i])
        recent = {p: sum(total[p][i - 11:i + 1]) for p in provinces}
        rn = sum(recent.values())
        small = {p: (recent[p] / rn) < SMALL_SHARE if rn > 0 else False for p in provinces}
        per_h = []
        for h in EVAL_H:
            lo_e = max(0, i - window_of("erev", h, False) + 1)
            se = min(max(share_extrapolate(nat["erev"], nat_phev_total, lo_e, i, i + h), 0.0), 0.95)
            anchor = {"ice": nat_fc["ice"][h - 1], "bev": nat_fc["bev"][h - 1],
                      "hev": nat_fc["hev"][h - 1],
                      "phev": nat_fc["phev"][h - 1] * (1 - se),
                      "erev": nat_fc["phev"][h - 1] * se}
            prov_share = estimate_shares(sh, hz[h - 1])
            cells = {}
            for p in provinces:
                contrib = {}
                for w in WINDOWS:
                    lo = max(0, i - w + 1)
                    shares = {pt: share_extrapolate(wide[pt][p], total[p], lo, i, i + h)
                              for pt in PTS}
                    absr = {}
                    for pt in PTS:
                        hist = nat["erev"] if pt == "erev" else (
                            nat["phev"] if pt == "phev" else nat[pt])
                        base = sum(hist[lo:i + 1]) / (i + 1 - lo) if i + 1 - lo > 0 else 0.0
                        absr[pt] = ((sum(wide[pt][p][lo:i + 1]) / (i + 1 - lo)) / base
                                    if base > 0 else 0.0)
                    contrib[w] = {"shares": shares, "den": sum(shares.values()),
                                  "absr": absr}
                cells[p] = {"target": nat_fc["total"][h - 1] * float(prov_share.get(p, 0.0)),
                            "small": small[p], "contrib": contrib}
            per_h.append({"h": h, "anchor": anchor, "cells": cells})
        cache.append({"i": i, "ym": months[i], "per_h": per_h})
    return cache, months, provinces, wide, total


def _raw(c, w, pt, h, anchor, target):
    cc = c[w]
    if route_of(pt, h) == "share":
        return (cc["shares"][pt] / cc["den"] if cc["den"] > 0 else 0.0) * target
    return cc["absr"][pt] * anchor[pt]


def predict(cell, h, mode, scheme, exc=(), prov=None):
    """返回 (pred dict, f0/flag)；flag=-1 表示残差为负、已退回现状口径。"""
    target, c = cell["target"], cell["contrib"]
    w = {pt: (OV9.get((pt, h), window_of(pt, h, cell["small"])) if mode == "sw9"
              else window_of(pt, h, cell["small"])) for pt in PTS}
    if prov is not None:
        for pt in PTS:
            if (pt, prov, h) in exc:
                w[pt] = 58
    raw = {pt: _raw(c, w[pt], pt, h, cell["anchor"], target) for pt in PTS}
    w0 = {pt: window_of(pt, h, cell["small"]) for pt in PTS}
    raw0 = {pt: _raw(c, w0[pt], pt, h, cell["anchor"], target) for pt in PTS}
    whole0 = sum(raw0.values())
    f0 = target / whole0 if whole0 > 0 else 1.0
    abs_pts = [pt for pt in PTS if route_of(pt, h) == "abs"]
    shr_pts = [pt for pt in PTS if route_of(pt, h) == "share"]

    if scheme == "P":
        whole = sum(raw.values())
        f = target / whole if whole > 0 else 1.0
        return {pt: raw[pt] * f for pt in PTS}, f
    if scheme == "C":
        return dict(raw), 1.0
    if scheme == "A":
        pred = {pt: raw[pt] for pt in abs_pts}
        rest = target - sum(pred.values())
        if rest <= 0:
            whole = sum(raw.values())
            f = target / whole if whole > 0 else 1.0
            return {pt: raw[pt] * f for pt in PTS}, -1.0
        den_s = sum(c[w[pt]]["shares"][pt] for pt in shr_pts)
        for pt in shr_pts:
            pred[pt] = (c[w[pt]]["shares"][pt] / den_s if den_s > 0 else 0.0) * rest
        return pred, 1.0
    if scheme == "B":
        pred = dict(raw)
        rest = target - sum(raw[pt] for pt in shr_pts)
        abs_sum = sum(raw[pt] for pt in abs_pts)
        g = rest / abs_sum if abs_sum > 0 else 0.0
        for pt in abs_pts:
            pred[pt] = raw[pt] * g
        return pred, g
    if scheme in ("E", "F"):
        pred = {pt: raw[pt] * f0 for pt in abs_pts}
        fixed = {"ice": raw0["ice"] * f0} if scheme == "F" else {}
        pred.update(fixed)
        rest = target - sum(pred.values())
        movers = [pt for pt in shr_pts if pt not in fixed]
        den_m = sum(raw[pt] for pt in movers)
        g = rest / den_m if den_m > 0 else 0.0
        for pt in movers:
            pred[pt] = raw[pt] * g
        return pred, f0
    raise ValueError(scheme)


def run(cache, provinces, wide, mode, scheme, exc=()):
    acc = {(pt, p, h): [0.0, 0.0, 0] for pt in PTS for p in provinces for h in EVAL_H}
    neg, levels = 0, []
    for item in cache:
        for ph in item["per_h"]:
            h = ph["h"]
            for p in provinces:
                cell = dict(ph["cells"][p])
                cell["anchor"] = ph["anchor"]
                pred, flag = predict(cell, h, mode, scheme, exc, prov=p)
                if flag == -1.0:
                    neg += 1
                levels.append({"origin": item["ym"], "province": p, "horizon": h,
                               "target": cell["target"], "flag": flag,
                               **{"pred_" + pt: pred[pt] for pt in PTS}})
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
                rows.append({"powertrain": pt, "province": p, "horizon": h, "n_eff": ne,
                             "wape": None if wape is None else round(wape, 4),
                             "usable": bool(wape is not None and avg24 >= MIN_MONTHLY
                                            and ne >= MIN_SAMPLE[h] and wape <= WAPE_LIMIT[h])})
    return pd.DataFrame(rows), neg, pd.DataFrame(levels)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    cache, months, provinces, wide, total = build_cache()
    print("cache done: %d origins" % len(cache), flush=True)

    ref = pd.read_csv(FE / "share-files" / "tasks" / "CHRONOS-010" / "outputs"
                      / "shadow_9switch_v3" / "shadow_v3_cells.csv").set_index(KEY)
    ref_prod, base_u = ref["wape_prod"], ref["usable_prod"]
    own = {(pt, h) for (pt, h) in OV9}

    cells, levels, negs = {}, {}, {}
    for s in SCHEMES:
        for mode in ("prod", "sw9"):
            df, neg, lv = run(cache, provinces, wide, mode, s)
            cells[(s, mode)], levels[(s, mode)], negs[(s, mode)] = df, lv, neg
            if (s, mode) == ("P", "prod"):
                d = (df.set_index(KEY)["wape"] - ref_prod).abs().max()
                print("prod 复现 vs shadow_v3_cells: max|dWAPE| = %.4f" % float(d), flush=True)

    # 归位因子构成（生产口径）
    lp = levels[("P", "prod")]
    fac = []
    for _, r in lp.iterrows():
        if r.target <= 0:
            continue
        f = r.flag if "flag" in r else None
        abs_sum = sum(r["pred_" + pt] for pt in PTS
                      if route_of(pt, int(r.horizon)) == "abs")
        fac.append({"horizon": int(r.horizon), "factor": f,
                    "abs_ratio": abs_sum / r.target})
    fdf = pd.DataFrame(fac)
    factor_structure = {
        str(h): {"min": round(float(g.factor.min()), 3),
                 "p10": round(float(g.factor.quantile(.1)), 3),
                 "median": round(float(g.factor.median()), 3),
                 "p90": round(float(g.factor.quantile(.9)), 3),
                 "max": round(float(g.factor.max()), 3),
                 "beyond_5pct": round(float((g.factor - 1).abs().gt(.05).mean()) * 100, 1)}
        for h, g in fdf.groupby("horizon")}
    abs_share = {"median": round(float(fdf.abs_ratio.median()), 3),
                 "p90": round(float(fdf.abs_ratio.quantile(.9)), 3),
                 "max": round(float(fdf.abs_ratio.max()), 3)}

    def vs_base(df):
        j = df.set_index(KEY)["wape"].reindex(base_u.index)
        d = j - ref_prod.reindex(base_u.index)
        mask = base_u & j.notna() & ref_prod.reindex(base_u.index).notna()
        return d[mask], j, mask

    summary = {"meta": {"origins": len(cache), "month_range": [months[0], months[-1]],
                        "cells": 620, "baseline": "shadow_v3_cells.csv usable_prod=419"},
               "factor_structure": factor_structure,
               "abs_share_of_total": abs_share,
               "scheme": {}}
    for s in SCHEMES:
        u = cells[(s, "prod")]["usable"].sum(), cells[(s, "sw9")]["usable"].sum()
        dprod, _, _ = vs_base(cells[(s, "prod")])
        v9, j9, m9 = vs_base(cells[(s, "sw9")])
        wk = [(pt, p, h) for (pt, p, h) in v9[v9 > 1.0].index]
        ownw = [x for x in wk if (x[0], x[2]) in own]
        exc0 = set(wk)
        dfp, _, _ = run(cache, provinces, wide, "sw9", s, exc=exc0)
        vp, _, _ = vs_base(dfp)
        exc1 = set(exc0) | {(q, p, h) for (pt, p, h) in vp[vp > 1.0].index for q in PTS}
        dfg, _, _ = run(cache, provinces, wide, "sw9", s, exc=exc1)
        vg, _, _ = vs_base(dfg)
        uj = (cells[(s, "sw9")].set_index(KEY)["usable"]
              .reindex(base_u.index).astype("boolean").fillna(False).astype(bool))
        added = int((uj & ~base_u).sum())
        lost = int((~uj & base_u).sum())
        # 逐格层级变化（9 项窗口 vs 生产口径生产窗口）
        b = levels[("P", "prod")].set_index(["origin", "province", "horizon"])
        e = levels[(s, "sw9")].set_index(["origin", "province", "horizon"])
        lv = {}
        for pt in PTS:
            r = (e["pred_" + pt] / b["pred_" + pt].replace(0, np.nan) - 1.0)
            v = (r[np.isfinite(r)].abs() * 100)
            lv[pt] = {"median": round(float(v.median()), 2),
                      "p90": round(float(v.quantile(.9)), 2),
                      "max": round(float(v.max()), 2),
                      "gt5_share": round(float((v > 5).mean()) * 100, 1),
                      "unchanged": int((v <= 0.01).sum())}
        close = (levels[(s, "sw9")][["pred_" + pt for pt in PTS]].sum(axis=1)
                 - levels[(s, "sw9")]["target"]).abs()
        summary["scheme"][s] = {
            "usable_prod": int(u[0]), "usable_sw9": int(u[1]),
            "added_sw9": added, "lost_sw9": lost,
            "scheme_alone_worse_gt1pp": int((dprod > 1).sum()),
            "scheme_alone_better_gt1pp": int((dprod < -1).sum()),
            "sw9_violation": {"total": len(wk), "window_unchanged": len(wk) - len(ownw),
                              "own_switch": len(ownw),
                              "by_pt": {pt: int(sum(1 for x in wk if x[0] == pt)) for pt in PTS},
                              "max_pp": None if not len(wk) else round(float(v9[v9 > 1.0].max()), 2)},
            "pin_cell": {"violations_left": int((vp > 1).sum()),
                         "usable": int(dfp["usable"].sum())},
            "pin_group": {"violations_left": int((vg > 1).sum()),
                          "usable": int(dfg["usable"].sum()),
                          "exceptions": len(exc1)},
            "level_change_sw9": lv,
            "closure_max_abs": float(close.max()),
            "neg_residual_cells": negs[(s, "sw9")],
        }

    # 逐格证据（E 方案 9 项窗口的层级变化 + 闭合）
    b = levels[("P", "prod")].set_index(["origin", "province", "horizon"])
    e9 = levels[("E", "sw9")].set_index(["origin", "province", "horizon"])
    ev = b[["target"] + ["pred_" + pt for pt in PTS]].copy()
    for pt in PTS:
        ev["e_" + pt] = e9["pred_" + pt]
        ev["chg_" + pt + "_pct"] = ((e9["pred_" + pt] / b["pred_" + pt] - 1.0) * 100).round(2)
    ev["closure_E9"] = e9[["pred_" + pt for pt in PTS]].sum(axis=1) - e9["target"]
    ev.reset_index().to_csv(OUT / "level_E_sw9_vs_prod.csv", index=False, encoding="utf-8-sig")

    # 逐格 WAPE 台账
    rows = []
    for (s, mode), df in cells.items():
        t = df.copy()
        t["scheme"], t["mode"] = s, mode
        t["wape_prod_baseline"] = t.set_index(KEY).index.map(ref_prod)
        rows.append(t)
    pd.concat(rows).to_csv(OUT / "cells_all_schemes.csv", index=False, encoding="utf-8-sig")

    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
