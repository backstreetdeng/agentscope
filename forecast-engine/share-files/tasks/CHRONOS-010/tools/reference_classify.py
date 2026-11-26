# -*- coding: utf-8 -*-
"""176 个参考值格「为什么不可用」分类（判据 ref-class-1，定义先冻结）。

冻结件：outputs/erev_ab/reference_cell_classification_protocol.md
只读回测，不改生产默认。

四类（互斥、按优先级）：样本不足 → 归一化位移 → 锚误差 → 精度不达标。

用法：python share-files/tasks/CHRONOS-010/tools/reference_classify.py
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

OUT = TASK_DIR / "outputs" / "erev_ab"
PTS = base.PTS
EVAL_H = base.EVAL_H


def main():
    months, provinces, wide, nat, total = base.load_panel(base.PANEL)
    cache, origins, _ = base.build_cache(months, provinces, wide, nat, total)
    nat_comb = [nat["phev"][k] + nat["erev"][k] for k in range(len(months))]
    for item in cache:
        item["naive_comb"] = nat_comb[item["i"]]
        for ph in item["per_h"]:
            for c in ph["cells"].values():
                c["naive_comb"] = nat_comb[item["i"]]

    acc = {(pt, p, h): [0.0, 0.0, 0.0, 0.0, 0] for pt in PTS for p in provinces for h in EVAL_H}
    for item in cache:
        for ph in item["per_h"]:
            h = ph["h"]
            for p in provinces:
                cell = ph["cells"][p]
                raw = floor.predictions(cell, h, 0.5, True, "P")
                whole = sum(raw.values())
                f_prod = cell["target"] / whole if whole > 0 else 1.0
                i = item["i"]
                act_total = sum(wide[pt][p][i + h] for pt in PTS)
                f_ora = act_total / whole if whole > 0 else 1.0
                for pt in PTS:
                    a = wide[pt][p][i + h]
                    if a <= 0:
                        continue
                    s = acc[(pt, p, h)]
                    s[0] += abs(raw[pt] - a)
                    s[1] += abs(raw[pt] * f_prod - a)
                    s[2] += abs(raw[pt] * f_ora - a)
                    s[3] += a
                    s[4] += 1

    rows = []
    for pt in PTS:
        for p in provinces:
            for h in EVAL_H:
                ae_raw, ae_prod, ae_ora, act, ne = acc[(pt, p, h)]
                if act <= 0:
                    continue
                avg24 = statistics.mean(wide[pt][p][-24:])
                limit = base.WAPE_LIMIT[h]
                w_raw = 100.0 * ae_raw / act
                w_prod = 100.0 * ae_prod / act
                w_ora = 100.0 * ae_ora / act
                sample_ok = (avg24 >= base.MIN_MONTHLY and ne >= base.MIN_SAMPLE[h])
                usable = bool(sample_ok and w_prod <= limit)
                rows.append({"powertrain": pt, "province": p, "horizon": h,
                             "avg24": round(float(avg24), 1), "n_eff": int(ne),
                             "wape_raw": round(w_raw, 2), "wape_prod": round(w_prod, 2),
                             "wape_oracle_level": round(w_ora, 2),
                             "limit": limit, "usable": usable})
    df = pd.DataFrame(rows)

    def classify(r):
        if r["usable"]:
            return "可用"
        if r["avg24"] < base.MIN_MONTHLY or r["n_eff"] < base.MIN_SAMPLE[r["horizon"]]:
            return "样本不足"
        if r["wape_raw"] <= r["limit"] < r["wape_prod"]:
            return "归一化位移"
        if r["wape_raw"] > r["limit"] and r["wape_oracle_level"] <= r["limit"]:
            return "锚误差"
        return "精度不达标"

    df["category"] = df.apply(classify, axis=1)
    ref = df[~df.usable].copy()
    ref.to_csv(OUT / "reference_cells.csv", index=False, encoding="utf-8-sig")

    cat_order = ["样本不足", "归一化位移", "锚误差", "精度不达标"]
    summary = {"total_cells": int(len(df)), "usable": int(df.usable.sum()),
               "reference": int(len(ref)),
               "by_category": {c: int((ref.category == c).sum()) for c in cat_order}}

    by_ph = {}
    for pt in PTS:
        by_ph[pt] = {}
        for h in EVAL_H:
            x = ref[(ref.powertrain == pt) & (ref.horizon == h)]
            by_ph[pt]["h%d" % h] = {c: int((x.category == c).sum()) for c in cat_order}
            by_ph[pt]["h%d" % h]["total"] = int(len(x))
    summary["by_powertrain_horizon"] = by_ph

    prov = []
    for p, g in ref.groupby("province"):
        row = {"province": p, "total": int(len(g))}
        for c in cat_order:
            row[c] = int((g.category == c).sum())
        prov.append(row)
    prov = sorted(prov, key=lambda r: -r["total"])
    summary["by_province"] = prov

    # 每类的集中度
    focus = {}
    for c in cat_order:
        x = ref[ref.category == c]
        focus[c] = {
            "count": int(len(x)),
            "top_powertrain": x.powertrain.value_counts().to_dict(),
            "top_horizon": {f"h{k}": int(v) for k, v in x.horizon.value_counts().sort_index().items()},
            "top_provinces": x.province.value_counts().head(8).to_dict(),
        }
    summary["focus"] = focus

    (OUT / "reference_cell_classification.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print("总格", summary["total_cells"], "可用", summary["usable"], "参考", summary["reference"])
    print("四类:", summary["by_category"])
    for pt in PTS:
        print(pt, json.dumps(by_ph[pt], ensure_ascii=False))
    print("Top 省:", prov[:8])


if __name__ == "__main__":
    main()
