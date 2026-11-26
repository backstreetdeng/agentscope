# -*- coding: utf-8 -*-
"""分层调和（MinT/OLS）替换按比例归位：620 格回测（判据 recon-1，跑前冻结）。

冻结件：outputs/erev_ab/recon_protocol.md
基础预测沿用生产 F_C，只替换最后一步归位：
  b = [ice, bev, phev, hev, erev, 省总量 target]
  ỹ = S (SᵀW⁻¹S)⁻¹ SᵀW⁻¹ b，S=[I₅;1ᵀ]，截断到 0。
变体：R_OLS（W=I）、R_WLS（对角相对误差方差）、R_MinT（6×6 池化协方差）。
W 只用同视界、此前起点的误差（因果），此前起点 <6 时回退 OLS。

用法：python share-files/tasks/CHRONOS-010/tools/recon_min_t.py
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

import numpy as np
import pandas as pd

TASK_DIR = Path(__file__).resolve().parents[1]
FE = TASK_DIR.parents[2]
sys.path.insert(0, str(FE))
sys.path.insert(0, str(TASK_DIR / "tools"))

import erev_ab_backtest as base  # noqa: E402
import phev_floor_backtest as floor  # noqa: E402

OUT = TASK_DIR / "outputs" / "erev_ab"
PTS = base.PTS
EVAL_H = base.EVAL_H
MIN_HIST = 6
S = np.zeros((6, 5))
S[:5, :5] = np.eye(5)
S[5, :] = 1.0


def base6(cell, h):
    p = floor.predictions(cell, h, 0.5, True, "P")
    return np.array([p[pt] for pt in PTS] + [cell["target"]], dtype=float)


def reconcile(b6, W):
    Winv = np.linalg.pinv(W)
    A = S.T @ Winv @ S
    y = S @ np.linalg.pinv(A) @ S.T @ Winv @ b6
    return np.maximum(y, 0.0)


def build_W(variant, Z, level):
    if variant == "R_OLS" or len(Z) < MIN_HIST:
        return np.eye(6)
    Z = np.asarray(Z, dtype=float)
    if variant == "R_WLS":
        var = np.var(Z, axis=0, ddof=1)
        W = np.diag(var * level ** 2)
    else:
        cov = np.cov(Z, rowvar=False)
        W = cov * np.outer(level, level)
    W = np.atleast_2d(W)
    scale = max(np.trace(W) / 6.0, 1e-12)
    W = W + np.eye(6) * (1e-8 * scale + 1e-12)
    return W


def main():
    months, provinces, wide, nat, total = base.load_panel(base.PANEL)
    cache, origins, _ = base.build_cache(months, provinces, wide, nat, total)
    nat_comb = [nat["phev"][k] + nat["erev"][k] for k in range(len(months))]
    for item in cache:
        item["naive_comb"] = nat_comb[item["i"]]
        for ph in item["per_h"]:
            for c in ph["cells"].values():
                c["naive_comb"] = nat_comb[item["i"]]

    # 记录每个起点的基础预测、实际（供因果 W 与评估）
    recs = []
    for item in cache:
        i = item["i"]
        per_h = {}
        for ph in item["per_h"]:
            h = ph["h"]
            rows = {}
            for p in provinces:
                cell = ph["cells"][p]
                b = base6(cell, h)
                a = np.array([wide[pt][p][i + h] for pt in PTS], dtype=float)
                rows[p] = {"b": b, "a": a, "at": float(a.sum())}
            per_h[h] = rows
        recs.append(per_h)

    def rel_errors(rows):
        zs = []
        for p, r in rows.items():
            a, b, at = r["a"], r["b"], r["at"]
            if at <= 0 or (a <= 0).any():
                continue
            zs.append(np.append((b[:5] - a) / a, (b[5] - at) / at))
        return zs

    variants = ["R_OLS", "R_WLS", "R_MinT"]
    acc = {(m, pt, p, h): [0.0, 0.0, 0] for m in ["prod"] + variants
           for pt in PTS for p in provinces for h in EVAL_H}
    clipped = {m: 0 for m in variants}

    for k, per_h in enumerate(recs):
        for h, rows in per_h.items():
            # 生产基线：按比例归位
            for p, r in rows.items():
                b, a = r["b"], r["a"]
                whole = b[:5].sum()
                f = b[5] / whole if whole > 0 else 1.0
                pred = b[:5] * f
                for j, pt in enumerate(PTS):
                    if a[j] <= 0:
                        continue
                    s = acc[("prod", pt, p, h)]
                    s[0] += abs(pred[j] - a[j])
                    s[1] += a[j]
                    s[2] += 1

            hist = []
            for j in range(k):
                hist += rel_errors(recs[j][h])
            for m in variants:
                for p, r in rows.items():
                    b, a = r["b"], r["a"]
                    level = np.maximum(np.abs(b), 1.0)
                    W = build_W(m, hist, level)
                    y = reconcile(b, W)
                    if np.any(y <= 0) or np.any(y < 0):
                        clipped[m] += int(np.any(y <= 0))
                    for j, pt in enumerate(PTS):
                        if a[j] <= 0:
                            continue
                        s = acc[(m, pt, p, h)]
                        s[0] += abs(y[j] - a[j])
                        s[1] += a[j]
                        s[2] += 1

    def to_df(m):
        rows = []
        for pt in PTS:
            for p in provinces:
                for h in EVAL_H:
                    ae, act, ne = acc[(m, pt, p, h)]
                    wape = 100.0 * ae / act if act > 0 else None
                    avg24 = statistics.mean(wide[pt][p][-24:])
                    ok = bool(wape is not None and avg24 >= base.MIN_MONTHLY
                              and ne >= base.MIN_SAMPLE[h] and wape <= base.WAPE_LIMIT[h])
                    rows.append({"powertrain": pt, "province": p, "horizon": h,
                                 "n_eff": ne, "wape": wape, "usable": ok})
        return pd.DataFrame(rows)

    dfs = {m: to_df(m) for m in ["prod"] + variants}

    def counts(df, pt=None):
        d = df if pt is None else df[df.powertrain == pt]
        return {**{"h%d" % h: int(d[d.horizon == h]["usable"].sum()) for h in EVAL_H},
                "sum": int(d["usable"].sum())}

    base_df = dfs["prod"]
    summary = {"origins": len(origins), "baseline": {"erev": counts(base_df, "erev"),
                                                     "all": counts(base_df)},
               "clipped_cells": clipped, "by_mode": {}}
    for m in variants:
        x = dfs[m]
        mm = base_df.merge(x, on=["powertrain", "province", "horizon"], suffixes=("_b", "_x"))
        bad = mm[mm.usable_b & mm.wape_x.notna() & mm.wape_b.notna()
                 & (mm.wape_x - mm.wape_b > 1.0)]
        e = counts(x, "erev")
        h1 = counts(x)["sum"] >= 444
        h2 = len(bad) == 0
        h3 = (e["h1"] + e["h3"] + e["h6"] >= 12 and e["h12"] >= 24)
        summary["by_mode"][m] = {
            "erev": e, "all": counts(x), "H1": bool(h1), "H2_bad": int(len(bad)),
            "H2": bool(h2), "H3": bool(h3), "pass": bool(h1 and h2 and h3),
            "bad_cells": bad[["powertrain", "province", "horizon", "wape_b", "wape_x"]]
            .round(2).to_dict("records")}
        print("%-7s erev=%s all=%s H1=%s H2_bad=%d H3=%s pass=%s" % (
            m, e, counts(x)["sum"], h1, len(bad), h3, summary["by_mode"][m]["pass"]))

    cells = base_df[["powertrain", "province", "horizon", "n_eff"]].copy()
    cells["wape_prod"] = base_df["wape"].round(2)
    cells["usable_prod"] = base_df["usable"]
    for m in variants:
        cells["wape_" + m] = dfs[m]["wape"].round(2)
        cells["usable_" + m] = dfs[m]["usable"]
    cells.to_csv(OUT / "recon_min_t_cells.csv", index=False, encoding="utf-8-sig")
    (OUT / "recon_min_t.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("基线:", summary["baseline"], "截断计数:", clipped)


if __name__ == "__main__":
    main()
