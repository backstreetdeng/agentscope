# -*- coding: utf-8 -*-
"""CHRONOS-010 影子跑：9 项窗口切换（只跑 ①②，不执行 ③）。

① 影子跑：把 T2 复验通过的 9 个组合同时启用，按新窗口单独跑一遍，出 532 格预测与 WAPE。
   生产配置不改、window_route_table.csv 不动，产物写入新目录 outputs/shadow_9switch/。
② 逐格对照：原 419 个可用格逐格比 WAPE；门槛=变差 >1pp 的格必须为 0。
   若超门槛，只回退涉及的那个 (动力×视界) 组合，列出格与差值。

锚、省总量、五类路由、归位缩放、判据全部沿用 closure_window_reverify.py，未做调整。
"""
from __future__ import annotations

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

OUT = TASK_DIR / "outputs" / "shadow_9switch"
PANEL = FE / "data" / "province_monthly_five_class.csv"
PTS = ["ice", "bev", "phev", "hev", "erev"]
LABEL = {"ice": "传统燃料", "bev": "纯电", "phev": "插混(不含增程)",
         "hev": "油电混动", "erev": "增程"}
EVAL_H = [1, 3, 6, 12]
SMALL_SHARE = 0.02
WINDOWS = [58, 36, 24, 12]

# 9 个通过复验的组合（phev h12、hev h3 两个不通过项不启用）
PASS9 = [("bev", 1, 12), ("bev", 3, 12), ("bev", 6, 12),
         ("phev", 1, 24), ("phev", 3, 12), ("phev", 6, 12),
         ("erev", 1, 12), ("erev", 3, 12), ("erev", 6, 12)]
OVERRIDE_ALL = {(pt, h): w for pt, h, w in PASS9}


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


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    months, provinces, wide, nat, total = load_panel(PANEL)
    nat_wide = load_wide()
    n = len(months)
    origins = list(range(12, n - 12))

    prov_total = pd.DataFrame({p: total[p] for p in provinces}, index=months)
    nat_total = pd.Series({m: sum(total[p][k] for p in provinces)
                           for k, m in enumerate(months)})
    sh = prov_total.div(nat_total, axis=0)

    slots = [(pt, p, h) for pt in PTS for p in provinces for h in EVAL_H]
    acc = {m: {k: [0.0, 0.0, 0] for k in slots} for m in ("prod", "shadow")}
    pred_rows = []

    for i in origins:
        cutoff = months[i]
        hz, nat_fc = national_anchors(nat_wide, cutoff)
        nat_phev_total = [nat["phev"][k] + nat["erev"][k] for k in range(n)]
        for h in EVAL_H:
            lo_e = max(0, i - window_of("erev", h, False) + 1)
            share_e = min(max(share_extrapolate(nat["erev"], nat_phev_total,
                                                lo_e, i, i + h), 0.0), 0.95)
            anchor_fc = {
                "ice": nat_fc["ice"][h - 1], "bev": nat_fc["bev"][h - 1],
                "hev": nat_fc["hev"][h - 1],
                "phev": nat_fc["phev"][h - 1] * (1 - share_e),
                "erev": nat_fc["phev"][h - 1] * share_e,
            }
            ym = hz[h - 1]
            prov_share = estimate_shares(sh, ym)
            recent = {p: sum(total[p][i - 11:i + 1]) for p in provinces}
            recent_nat = sum(recent.values())
            small = {p: (recent[p] / recent_nat) < SMALL_SHARE if recent_nat > 0 else False
                     for p in provinces}

            for prov in provinces:
                target = nat_fc["total"][h - 1] * float(prov_share.get(prov, 0.0))
                contrib = {}
                for w in WINDOWS:
                    lo = max(0, i - w + 1)
                    shares = {pt: share_extrapolate(wide[pt][prov], total[prov], lo, i, i + h)
                              for pt in PTS}
                    den = sum(shares.values())
                    absr = {}
                    for pt in PTS:
                        anchor_hist = nat["erev"] if pt == "erev" else (
                            nat["phev"] if pt == "phev" else nat[pt])
                        base = (sum(anchor_hist[lo:i + 1]) / (i + 1 - lo)
                                if i + 1 - lo > 0 else 0.0)
                        absr[pt] = ((sum(wide[pt][prov][lo:i + 1]) / (i + 1 - lo)) / base
                                    if base > 0 else 0.0)
                    contrib[w] = (shares, den, absr)

                for mode, override in (("prod", {}), ("shadow", OVERRIDE_ALL)):
                    pred = {}
                    for pt in PTS:
                        w = override.get((pt, h), window_of(pt, h, small[prov]))
                        shares, den, absr = contrib[w]
                        if route_of(pt, h) == "share":
                            s = shares[pt] / den if den > 0 else 0.0
                            pred[pt] = s * target
                        else:
                            pred[pt] = absr[pt] * anchor_fc[pt]
                    whole = sum(pred.values())
                    factor = target / whole if whole > 0 else 1.0
                    for pt in PTS:
                        actual = wide[pt][prov][i + h]
                        if actual <= 0:
                            continue
                        slot = acc[mode][(pt, prov, h)]
                        slot[0] += abs(pred[pt] * factor - actual)
                        slot[1] += actual
                        slot[2] += 1
                        pred_rows.append({"origin": cutoff, "target": ym,
                                          "powertrain": pt, "province": prov,
                                          "horizon": h, "actual": actual,
                                          "pred_" + mode: round(pred[pt] * factor, 2)})

    pl = pd.DataFrame(pred_rows)
    pl.to_csv(OUT / "shadow_window_predictions.csv", index=False, encoding="utf-8-sig")

    def cell(pt, prov, h, mode):
        a, act, ne = acc[mode][(pt, prov, h)]
        return (100.0 * a / act if act > 0 else None), ne

    def usable(pt, prov, h, mode):
        wape, ne = cell(pt, prov, h, mode)
        avg24 = statistics.mean(wide[pt][prov][-24:])
        return bool(avg24 >= MIN_MONTHLY and ne >= MIN_SAMPLE[h]
                    and wape is not None and wape <= WAPE_LIMIT[h])

    def shadow_cell(pt, prov, h, overrides):
        if (pt, h) not in overrides:
            return cell(pt, prov, h, "prod")[0]
        a, act, ne = acc["shadow"][(pt, prov, h)]
        return (100.0 * a / act if act > 0 else None)

    tot24 = sum(sum(total[q][-24:]) for q in provinces)
    small_prov = {p: (sum(total[p][-24:]) / tot24) < SMALL_SHARE for p in provinces}

    def build(overrides, tag):
        rows = []
        for pt in PTS:
            for h in EVAL_H:
                for p in provinces:
                    pw, ne = cell(pt, p, h, "prod")
                    sw = shadow_cell(pt, p, h, overrides)
                    u0 = usable(pt, p, h, "prod")
                    u1 = bool(statistics.mean(wide[pt][p][-24:]) >= MIN_MONTHLY
                              and ne >= MIN_SAMPLE[h] and sw is not None
                              and sw <= WAPE_LIMIT[h])
                    wp = window_of(pt, h, small_prov[p])
                    rows.append({"powertrain": pt, "powertrain_label": LABEL[pt],
                                 "province": p, "horizon": h, "n_eff": ne,
                                 "window_prod": wp,
                                 "window_shadow": overrides.get((pt, h), wp),
                                 "wape_prod": None if pw is None else round(pw, 2),
                                 "wape_shadow": None if sw is None else round(sw, 2),
                                 "delta_pp": (None if pw is None or sw is None
                                              else round(sw - pw, 2)),
                                 "usable_prod": u0, "usable_shadow": u1,
                                 "new": bool(u1 and not u0), "lost": bool(u0 and not u1),
                                 "violate_1pp": bool(u0 and sw is not None and pw is not None
                                                     and sw - pw > 1.0),
                                 "mode": tag})
        return pd.DataFrame(rows)

    df = build(OVERRIDE_ALL, "all9")
    df.to_csv(OUT / "shadow_switch_cells_all9.csv", index=False, encoding="utf-8-sig")

    prod_u = int(df["usable_prod"].sum())
    shadow_u = int(df["usable_shadow"].sum())
    viol = df[df["violate_1pp"]].copy()
    viol_combos = sorted({(r["powertrain"], r["horizon"]) for _, r in viol.iterrows()})

    # ② 门槛：变差 >1pp 的格必须为 0；否则只回退涉及的组合
    final = df.copy()
    rollback = []
    if viol_combos:
        active = {k: v for k, v in OVERRIDE_ALL.items() if k not in viol_combos}
        rollback = sorted(viol_combos)
        # 回退后其余组合保持；受影响组合回到生产窗口
        final = df.copy()
        for (pt, h) in rollback:
            m = (final["powertrain"] == pt) & (final["horizon"] == h)
            final.loc[m, "window_shadow"] = final.loc[m, "window_prod"]
            final.loc[m, "wape_shadow"] = final.loc[m, "wape_prod"]
            final.loc[m, "delta_pp"] = 0.0
            final.loc[m, "usable_shadow"] = final.loc[m, "usable_prod"]
            final.loc[m, "new"] = False
            final.loc[m, "lost"] = False
            final.loc[m, "violate_1pp"] = False
        final["mode"] = "rollback"
    final.to_csv(OUT / "shadow_switch_cells_final.csv", index=False, encoding="utf-8-sig")

    # 新增 113 格的 WAPE 分布
    newc = final[final["new"]]
    dist = {}
    if len(newc):
        v = newc["wape_shadow"].dropna()
        dist = {"n": int(len(v)), "min": round(float(v.min()), 2),
                "p25": round(float(v.quantile(.25)), 2),
                "median": round(float(v.median()), 2),
                "p75": round(float(v.quantile(.75)), 2),
                "p90": round(float(v.quantile(.90)), 2),
                "max": round(float(v.max()), 2),
                "mean": round(float(v.mean()), 2)}

    summary = {
        "origins": len(origins), "month_range": [months[0], months[-1]],
        "cells_total": 620, "usable_prod": prod_u, "usable_shadow": shadow_u,
        "added": int(final["new"].sum()), "lost": int(final["lost"].sum()),
        "violate_gt_1pp_before_rollback": int(len(viol)),
        "rollback_combos": ["%s_h%d" % k for k in rollback],
        "violations": viol[["powertrain_label", "province", "horizon",
                            "wape_prod", "wape_shadow", "delta_pp"]].to_dict("records"),
        "new_cells_wape_dist": dist,
        "final_usable": int(final["usable_shadow"].sum()),
    }
    import json
    (OUT / "shadow_switch_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({k: v for k, v in summary.items()
                      if k not in ("violations",)}, ensure_ascii=False, indent=2))
    print("\n变差>1pp 的格：%d" % len(viol))
    if len(viol):
        print(viol[["powertrain_label", "province", "horizon", "wape_prod",
                    "wape_shadow", "delta_pp"]].to_string(index=False))


if __name__ == "__main__":
    main()
