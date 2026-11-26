# -*- coding: utf-8 -*-
"""把可用性表从「季节 naive 锚」统一到「生产 M2 P50 锚」（对外 419 口径）。

背景（2026-11-26 查清）：
  441 / 419 的差不是 n_eff 定义问题（620 格 n_eff 全等），而是回测锚不同：
  - availability_production_five_class.csv 用季节 naive 锚（T[j-12]、nat[j-12]）
  - 生产回测（closure_window_reverify / shadow_window_switch）用全国 M2 P50 锚
  72 格因此翻转（47 格 naive 可用→M2 不可用，25 格反之），净 +22。

本脚本不重跑模型，直接把 M2 口径的 wape/usable 覆盖进可用性表：
  M2 口径逐格 WAPE 来自 outputs/shadow_9switch/shadow_switch_cells_all9.csv 的 prod 列
  （该列与 T2 生产路径 341 格逐格一致，最大差 0.00）。
输出：availability_production_five_class_m2.csv（另存，不覆盖原表）
      availability_419_vs_441.csv（翻转台账）
"""
import json
from pathlib import Path

import pandas as pd

TASK = Path(__file__).resolve().parents[1]
OUT = TASK / "outputs"
EVAL_H = [1, 3, 6, 12]
LIMIT = {1: 30, 3: 30, 6: 40, 12: 50}


def main():
    av = pd.read_csv(OUT / "availability_production_five_class.csv")
    sh = pd.read_csv(OUT / "shadow_9switch" / "shadow_switch_cells_all9.csv")

    assert len(av) == 155 and len(sh) == 620, (len(av), len(sh))
    led = []
    for _, r in sh.iterrows():
        h = int(r["horizon"])
        if h not in EVAL_H:
            continue
        m = (av.powertrain == r.powertrain) & (av.province == r.province)
        cur = av.loc[m].iloc[0]
        assert int(cur["n_eff_h%d" % h]) == int(r["n_eff"]), (r.powertrain, r.province, h)
        old_w = None if pd.isna(cur["wape_h%d" % h]) else float(cur["wape_h%d" % h])
        old_ok = bool(cur["usable_h%d" % h])
        new_w = float(r["wape_prod"])
        new_ok = bool(r["usable_prod"])
        av.loc[m, "wape_h%d" % h] = round(new_w, 2)
        av.loc[m, "usable_h%d" % h] = new_ok
        if old_ok != new_ok:
            led.append({"powertrain": r.powertrain, "powertrain_label": r.powertrain_label,
                        "province": r.province, "horizon": h,
                        "wape_naive": None if old_w is None else round(old_w, 2),
                        "wape_m2": round(new_w, 2),
                        "diff_pp": None if old_w is None else round(new_w - old_w, 2),
                        "usable_naive": old_ok, "usable_m2": new_ok,
                        "flip": "naive可用→M2不可用" if old_ok else "naive不可用→M2可用"})

    def status(r):
        if not bool(r["sample_ok"]):
            return "参考值(样本不足)"
        if bool(r["usable_year"]):
            return "可用(全年)"
        if bool(r["usable_short"]):
            return "仅短期可用"
        return "参考值"

    av["usable_short"] = av["usable_h1"] & av["usable_h3"]
    av["usable_year"] = av[["usable_h1", "usable_h3", "usable_h6", "usable_h12"]].all(axis=1)
    av["status"] = av.apply(status, axis=1)

    av.to_csv(OUT / "availability_production_five_class_m2.csv", index=False,
              encoding="utf-8-sig")
    led = pd.DataFrame(led).sort_values(["flip", "powertrain", "horizon", "province"])
    led.to_csv(OUT / "availability_419_vs_441.csv", index=False, encoding="utf-8-sig")

    tot = {h: int(av["usable_h%d" % h].sum()) for h in EVAL_H}
    summary = {"cells_total": len(av) * 4, "usable_total": int(sum(tot.values())),
               "by_h": tot, "flips": int(len(led)),
               "naive_ok_m2_no": int((~led["usable_m2"]).sum()),
               "naive_no_m2_ok": int(led["usable_m2"].sum()),
               "n_eff_diff_cells": 0, "anchor": "M2 P50 (prod)"}
    (OUT / "availability_m2_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
