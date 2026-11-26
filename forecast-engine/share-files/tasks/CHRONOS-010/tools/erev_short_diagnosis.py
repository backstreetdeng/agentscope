# -*- coding: utf-8 -*-
"""增程 h1/h3/h6 可用率塌陷诊断（判据 erev-short-1，跑前冻结）。

冻结件：outputs/erev_ab/erev_short_protocol.md
只读回测，不改生产默认。

配置：
  prod   生产（h≤6 share 路由，58 月窗口）
  W24    增程 h≤6 窗口改 24 月
  S      增程 h≤6 改用省实测族内拆分（Beta-Binomial，m0=24000）
  W24_S  两者叠加
诊断：
  门槛归因（avg24 / n_eff / WAPE）、误差分解（族总量 vs 拆分）、oracle 上界。

用法：python share-files/tasks/CHRONOS-010/tools/erev_short_diagnosis.py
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
HORIZONS = [1, 3, 6]


def predict(cell, h, mode):
    """生产五类预测 + 增程短期改造；返回未归位 dict。"""
    small = cell["small"]
    out = {}
    for pt in PTS:
        w = window_of(pt, h, small)
        if pt == "erev" and h in HORIZONS and mode in ("W24", "W24_S"):
            w = 24
        c = cell["contrib"][w]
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
    if h in HORIZONS and mode in ("S", "W24_S"):
        we = cell["contrib"][window_of("erev", h, small)]
        fam = out["phev"] + out["erev"]
        out["erev"] = fam * we["p_prov"]
        out["phev"] = fam * (1.0 - we["p_prov"])
    return out


def evaluate(cache, provinces, wide, mode):
    acc = {(pt, p, h): [0.0, 0.0, 0] for pt in PTS for p in provinces for h in HORIZONS}
    for item in cache:
        for ph in item["per_h"]:
            h = ph["h"]
            if h not in HORIZONS:
                continue
            for p in provinces:
                cell = ph["cells"][p]
                pred = predict(cell, h, mode)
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
            for h in HORIZONS:
                ae, act, ne = acc[(pt, p, h)]
                wape = 100.0 * ae / act if act > 0 else None
                avg24 = statistics.mean(wide[pt][p][-24:])
                ok = bool(wape is not None and avg24 >= base.MIN_MONTHLY
                          and ne >= base.MIN_SAMPLE[h] and wape <= base.WAPE_LIMIT[h])
                rows.append({"powertrain": pt, "province": p, "horizon": h,
                             "n_eff": ne, "wape": wape, "usable": ok})
    return pd.DataFrame(rows)


def decompose(cache, provinces, wide):
    """生产预测下：族总量项 vs 拆分层项的中位绝对对数误差。"""
    rec = []
    for item in cache:
        for ph in item["per_h"]:
            h = ph["h"]
            if h not in HORIZONS:
                continue
            for p in provinces:
                cell = ph["cells"][p]
                pred = predict(cell, h, "prod")
                whole = sum(pred.values())
                f = cell["target"] / whole if whole > 0 else 1.0
                fam_pred = (pred["phev"] + pred["erev"]) * f
                split_pred = (pred["erev"] / (pred["phev"] + pred["erev"])
                              if pred["phev"] + pred["erev"] > 0 else 0.0)
                fam_act = wide["phev"][p][item["i"] + h] + wide["erev"][p][item["i"] + h]
                erev_act = wide["erev"][p][item["i"] + h]
                if fam_pred <= 0 or fam_act <= 0 or erev_act <= 0 or split_pred <= 0:
                    continue
                split_act = erev_act / fam_act
                rec.append({"horizon": h, "province": p,
                            "e_fam": abs(math.log(fam_pred / fam_act)),
                            "e_split": abs(math.log(split_pred / split_act))})
    d = pd.DataFrame(rec)
    out = {}
    for h in HORIZONS:
        x = d[d.horizon == h]
        out["h%d" % h] = {
            "n_cells": int(len(x)),
            "median_abs_log_family": round(float(x["e_fam"].median()), 4),
            "median_abs_log_split": round(float(x["e_split"].median()), 4),
            "share_split_larger": round(float((x["e_split"] > x["e_fam"]).mean()), 3),
        }
    out["overall"] = {
        "median_abs_log_family": round(float(d["e_fam"].median()), 4),
        "median_abs_log_split": round(float(d["e_split"].median()), 4),
        "share_split_larger": round(float((d["e_split"] > d["e_fam"]).mean()), 3),
    }
    return out


def oracle(cache, provinces, wide):
    """O_split：拆分用实际值；O_family：族总量用实际值。只诊断 EREV 格。"""
    res = {"O_split": {}, "O_family": {}}
    for name in res:
        acc = {(p, h): [0.0, 0.0, 0] for p in provinces for h in HORIZONS}
        for item in cache:
            for ph in item["per_h"]:
                h = ph["h"]
                if h not in HORIZONS:
                    continue
                for p in provinces:
                    cell = ph["cells"][p]
                    pred = predict(cell, h, "prod")
                    whole = sum(pred.values())
                    f = cell["target"] / whole if whole > 0 else 1.0
                    fam_pred = (pred["phev"] + pred["erev"]) * f
                    fam_act = wide["phev"][p][item["i"] + h] + wide["erev"][p][item["i"] + h]
                    erev_act = wide["erev"][p][item["i"] + h]
                    if erev_act <= 0 or fam_pred <= 0 or fam_act <= 0:
                        continue
                    split_pred = pred["erev"] / (pred["phev"] + pred["erev"])
                    split_act = erev_act / fam_act
                    if name == "O_split":
                        pe = fam_pred * split_act
                    else:
                        pe = fam_act * split_pred
                    s = acc[(p, h)]
                    s[0] += abs(pe - erev_act)
                    s[1] += erev_act
                    s[2] += 1
        cnt = {}
        for h in HORIZONS:
            n_ok = 0
            for p in provinces:
                ae, act, ne = acc[(p, h)]
                if act <= 0:
                    continue
                wape = 100.0 * ae / act
                avg24 = statistics.mean(wide["erev"][p][-24:])
                if avg24 >= base.MIN_MONTHLY and ne >= base.MIN_SAMPLE[h] and wape <= base.WAPE_LIMIT[h]:
                    n_ok += 1
            cnt["h%d" % h] = n_ok
        cnt["sum"] = sum(cnt.values())
        res[name] = cnt
    return res


def main():
    months, provinces, wide, nat, total = base.load_panel(base.PANEL)
    cache, origins, _ = base.build_cache(months, provinces, wide, nat, total)
    print("cache origins:", len(origins))

    results = {m: evaluate(cache, provinces, wide, m) for m in ("prod", "W24", "S", "W24_S")}
    dec = decompose(cache, provinces, wide)
    orc = oracle(cache, provinces, wide)

    def counts(df, pt=None):
        d = df if pt is None else df[df.powertrain == pt]
        return {**{"h%d" % h: int(d[d.horizon == h]["usable"].sum()) for h in HORIZONS},
                "sum": int(d["usable"].sum())}

    summary = {"origins": len(origins), "by_mode": {}, "decomposition": dec, "oracle": orc}

    base_res = results["prod"]
    e_base = counts(base_res, "erev")
    for m in ("prod", "W24", "S", "W24_S"):
        e = counts(results[m], "erev")
        b, x = base_res, results[m]
        mm = b.merge(x, on=["powertrain", "province", "horizon"], suffixes=("_b", "_x"))
        bad = mm[(mm.powertrain != "erev") & (mm.usable_b) & mm.wape_x.notna()
                 & mm.wape_b.notna() & (mm.wape_x - mm.wape_b > 1.0)]
        # L3：新变可用格的余量
        gained = mm[(mm.powertrain == "erev") & (~mm.usable_b) & (mm.usable_x)]
        margins = [float(base.WAPE_LIMIT[h] - w) for h, w in zip(gained.horizon, gained.wape_x)]
        l1 = (e["sum"] >= 12 and e["h1"] >= e_base["h1"] and
              e["h3"] >= e_base["h3"] and e["h6"] >= e_base["h6"])
        l2 = len(bad) <= 2
        l3 = bool(all(x >= 1.0 for x in margins)) if len(margins) else False
        summary["by_mode"][m] = {
            "erev": e, "all": counts(results[m]),
            "L1_count": bool(l1), "L2_guard": int(len(bad)), "L2_pass": bool(l2),
            "gained_cells": gathered(gained), "L3_margin_min": round(min(margins), 2) if margins else None,
            "L3_pass": l3,
            "liftable": bool(m != "prod" and l1 and l2 and l3),
        }

    # 门槛归因：按生产表
    av = pd.read_csv(TASK_DIR / "outputs" / "availability_production_five_class_fc.csv")
    e = av[av.powertrain == "erev"]
    gate = {}
    for h in HORIZONS:
        tot = len(e)
        vol = int((e["avg_monthly_24m"] < base.MIN_MONTHLY).sum())
        nlow = int((e["n_eff_h%d" % h] < base.MIN_SAMPLE[h]).sum())
        wape_bad = int(((e["avg_monthly_24m"] >= base.MIN_MONTHLY)
                        & (e["n_eff_h%d" % h] >= base.MIN_SAMPLE[h])
                        & (e["wape_h%d" % h] > base.WAPE_LIMIT[h])).sum())
        gate["h%d" % h] = {"total": tot, "fail_volume": vol, "fail_n_eff": nlow,
                           "fail_wape": wape_bad,
                           "median_wape": round(float(e["wape_h%d" % h].median()), 2)}
    summary["gate_attribution"] = gate

    gained_all = pd.concat([pd.DataFrame(v["gained_cells"]) for v in summary["by_mode"].values()
                            if v["gained_cells"]], ignore_index=True)
    if len(gained_all):
        gained_all.to_csv(OUT / "erev_short_gained_cells.csv", index=False, encoding="utf-8-sig")

    (OUT / "erev_short_diagnosis.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print("门槛归因:", json.dumps(gate, ensure_ascii=False))
    print("误差分解:", json.dumps(dec, ensure_ascii=False))
    print("oracle:", json.dumps(orc, ensure_ascii=False))
    for m in ("prod", "W24", "S", "W24_S"):
        v = summary["by_mode"][m]
        print("%-6s erev=%s all=%s L1=%s L2=%d L3=%s lift=%s" % (
            m, v["erev"], v["all"], v["L1_count"], v["L2_guard"], v["L3_margin_min"],
            v["liftable"]))


def gathered(df):
    if df is None or len(df) == 0:
        return []
    return df[["powertrain", "province", "horizon", "wape_b", "wape_x"]].round(2).to_dict("records")


if __name__ == "__main__":
    main()
