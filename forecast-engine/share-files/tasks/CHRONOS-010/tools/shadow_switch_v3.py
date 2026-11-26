# -*- coding: utf-8 -*-
"""窗口切换 v3 影子验证：9 项组合照切 + 格级例外（变差>1pp 的格单独钉回 58 全窗）。

① 变差 >1pp 的已有格必须为 0；② 可用格数接近 530，少于 530 要说明少在哪。
生产配置不改。锚/路由/判据与 shadow_window_switch.py 完全一致。

结构：先缓存每个起点的模型锚与四窗口贡献（重活只做一次），
之后每轮只换窗口选择重算，便于迭代例外集合。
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
sys.path.insert(0, str(TASK_DIR.parent / "CHRONOS-008" / "tools"))

from province_powertrain_share_break import (  # noqa: E402
    MIN_MONTHLY, MIN_SAMPLE, WAPE_LIMIT)
from ingest.ingest import load_wide  # noqa: E402
from models.m2_lgbm_quantile import M2Quantile  # noqa: E402
from province.routing import route_of, share_extrapolate, window_of  # noqa: E402
from province.share_method import estimate_shares  # noqa: E402

OUT = TASK_DIR / "outputs" / "shadow_9switch_v3"
PANEL = FE / "data" / "province_monthly_five_class.csv"
PTS = ["ice", "bev", "phev", "hev", "erev"]
LABEL = {"ice": "传统燃料", "bev": "纯电", "phev": "插混(不含增程)",
         "hev": "油电混动", "erev": "增程"}
EVAL_H = [1, 3, 6, 12]
SMALL_SHARE = 0.02
WINDOWS = [58, 36, 24, 12]
FULL = 58
PASS9 = [("bev", 1, 12), ("bev", 3, 12), ("bev", 6, 12),
         ("phev", 1, 24), ("phev", 3, 12), ("phev", 6, 12),
         ("erev", 1, 12), ("erev", 3, 12), ("erev", 6, 12)]
OV = {(pt, h): w for pt, h, w in PASS9}
TARGET_USABLE = 530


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
        cutoff = months[i]
        hz, nat_fc = national_anchors(nat_wide, cutoff)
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
                    den = sum(shares.values())
                    absr = {}
                    for pt in PTS:
                        hist = nat["erev"] if pt == "erev" else (
                            nat["phev"] if pt == "phev" else nat[pt])
                        base = sum(hist[lo:i + 1]) / (i + 1 - lo) if i + 1 - lo > 0 else 0.0
                        absr[pt] = ((sum(wide[pt][p][lo:i + 1]) / (i + 1 - lo)) / base
                                    if base > 0 else 0.0)
                    contrib[w] = (shares, den, absr)
                cells[p] = {"target": nat_fc["total"][h - 1] * float(prov_share.get(p, 0.0)),
                            "small": small[p], "contrib": contrib}
            per_h.append({"h": h, "anchor": anchor, "cells": cells})
        cache.append({"i": i, "ym": cutoff, "per_h": per_h})
    return cache, months, provinces, wide, total


def evaluate(cache, provinces, wide, total, exceptions, switched=True):
    """exceptions: set of (pt, prov, h) → 强制 58。switched=False 表示生产原样。"""
    acc = {(pt, p, h): [0.0, 0.0, 0] for pt in PTS for p in provinces for h in EVAL_H}
    for item in cache:
        for ph in item["per_h"]:
            h = ph["h"]
            for p in provinces:
                c = ph["cells"][p]
                pred, used = {}, {}
                for pt in PTS:
                    base_w = window_of(pt, h, c["small"])
                    if (pt, p, h) in exceptions:
                        w = FULL
                    elif switched:
                        w = OV.get((pt, h), base_w)
                    else:
                        w = base_w
                    used[pt] = w
                    shares, den, absr = c["contrib"][w]
                    if route_of(pt, h) == "share":
                        pred[pt] = (shares[pt] / den if den > 0 else 0.0) * c["target"]
                    else:
                        pred[pt] = absr[pt] * ph["anchor"][pt]
                whole = sum(pred.values())
                f = c["target"] / whole if whole > 0 else 1.0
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
                ok = bool(wape is not None and avg24 >= MIN_MONTHLY and ne >= MIN_SAMPLE[h]
                          and wape <= WAPE_LIMIT[h])
                rows.append({"powertrain": pt, "powertrain_label": LABEL[pt],
                             "province": p, "horizon": h, "n_eff": ne,
                             "wape": None if wape is None else round(wape, 2),
                             "usable": ok})
    return pd.DataFrame(rows)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    cache, months, provinces, wide, total = build_cache()
    prod = evaluate(cache, provinces, wide, total, set(), switched=False)
    prod["usable_prod"] = prod["usable"]
    prod["wape_prod"] = prod["wape"]

    exc = set()
    rounds = []
    # 第 0 轮：先按原始 9 项同时切换，复现 31 个越线格
    cur = evaluate(cache, provinces, wide, total, exc)
    m = prod.merge(cur[["powertrain", "province", "horizon", "wape", "usable"]],
                   on=["powertrain", "province", "horizon"], suffixes=("", "_v3"))
    viol = m[(m.usable_prod) & (m.wape_v3.notna()) & (m.wape_prod.notna())
             & (m.wape_v3 - m.wape_prod > 1.0)]
    rounds.append({"round": 0, "exceptions": 0, "violations": len(viol),
                   "usable": int(m.usable_v3.sum())})
    m[["powertrain", "province", "horizon", "wape_prod" if "wape_prod" in m else "wape",
       "wape_v3", "usable_prod", "usable_v3"]].to_csv(
        OUT / "shadow_v3_round0.csv", index=False, encoding="utf-8-sig")
    exc |= {(r.powertrain, r.province, r.horizon) for _, r in viol.iterrows()}

    escalated = set()
    for rd in range(1, 6):
        cur = evaluate(cache, provinces, wide, total, exc)
        m = prod.merge(cur[["powertrain", "province", "horizon", "wape", "usable"]],
                       on=["powertrain", "province", "horizon"], suffixes=("", "_v3"))
        viol = m[(m.usable_prod) & (m.wape_v3.notna()) & (m.wape_prod.notna())
                 & (m.wape_v3 - m.wape_prod > 1.0)]
        rounds.append({"round": rd, "exceptions": len(exc), "violations": len(viol),
                       "usable": int(m.usable_v3.sum())})
        if len(viol) == 0:
            break
        new = {(r.powertrain, r.province, r.horizon) for _, r in viol.iterrows()}
        # 钉回 58 仍越线 → 说明同格其余动力换了窗导致归一化变化，整组回退
        stuck = new & exc
        if stuck:
            for (pt, p, h) in stuck:
                for q in PTS:
                    escalated.add((q, p, h))
                    exc.add((q, p, h))
        else:
            exc |= new

    cur = evaluate(cache, provinces, wide, total, esc := exc)
    m = prod.merge(cur[["powertrain", "province", "horizon", "wape", "usable"]],
                   on=["powertrain", "province", "horizon"], suffixes=("", "_v3"))
    m["delta_pp"] = (m.wape_v3 - m.wape_prod).round(2)
    m["exception"] = [(r.powertrain, r.province, r.horizon) in exc for _, r in m.iterrows()]
    def base_window(r):
        small = (sum(total[r.province][-24:])
                 / sum(sum(total[q][-24:]) for q in provinces)) < SMALL_SHARE
        return window_of(r.powertrain, r.horizon, small)

    m["window_prod"] = [base_window(r) for _, r in m.iterrows()]
    m["window_v3"] = [FULL if ex else (OV.get((r.powertrain, r.horizon)) or base_window(r))
                      for ex, (_, r) in zip(m.exception, m.iterrows())]
    m["exception"] = m["exception"].astype(bool)
    m.to_csv(OUT / "shadow_v3_cells.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(rounds).to_csv(OUT / "shadow_v3_rounds.csv", index=False,
                                encoding="utf-8-sig")

    excdf = m[m.exception][["powertrain_label", "province", "horizon", "window_prod",
                            "window_v3", "wape_prod", "wape_v3", "delta_pp"]]
    excdf.to_csv(OUT / "shadow_v3_exceptions.csv", index=False, encoding="utf-8-sig")

    usable = int(m.usable_v3.sum())
    added = int((m.usable_v3 & ~m.usable_prod).sum())
    lost = int((~m.usable_v3 & m.usable_prod).sum())
    summary = {
        "origins": len(cache), "month_range": [months[0], months[-1]],
        "usable_prod": int(m.usable_prod.sum()), "usable_v3": usable,
        "target_530": TARGET_USABLE, "gap_vs_530": usable - TARGET_USABLE,
        "added": added, "lost": lost,
        "violations_final": int(((m.usable_prod) & (m.wape_v3.notna())
                                 & (m.wape_prod.notna())
                                 & (m.wape_v3 - m.wape_prod > 1.0)).sum()),
        "exceptions": len(exc),
        "escalated_groups": len({(p, h) for (_, p, h) in escalated}),
        "rounds": rounds,
        "gate_1_zero_violation": None, "gate_2_usable": None,
    }
    summary["gate_1_zero_violation"] = summary["violations_final"] == 0
    summary["gate_2_usable"] = usable >= TARGET_USABLE - 5
    (OUT / "shadow_v3_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "rounds"},
                     ensure_ascii=False, indent=2))
    print(pd.DataFrame(rounds).to_string(index=False))


if __name__ == "__main__":
    main()
