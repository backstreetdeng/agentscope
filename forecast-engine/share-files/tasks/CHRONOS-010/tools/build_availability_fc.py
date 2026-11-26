# -*- coding: utf-8 -*-
"""落地方案 F_C：把 620 格回测口径写进可用性表与总账。

输入：availability_production_five_class_m2.csv（419 基线）
      outputs/erev_ab/phev_floor_cells.csv（F_C 逐格 wape/usable）
输出：availability_production_five_class_fc.csv（对外新表）
      outputs/erev_ab/prod_ledger_fc.csv（620 格总账：M2 → F_C、翻转、位移）
      outputs/erev_ab/fc_flips.csv（可用性翻转台账）
      outputs/erev_ab/fc_summary.json
"""
import json
from pathlib import Path

import pandas as pd

TASK = Path(__file__).resolve().parents[1]
OUT = TASK / "outputs"
AV = OUT / "erev_ab"
EVAL_H = [1, 3, 6, 12]


def main():
    av = pd.read_csv(OUT / "availability_production_five_class_m2.csv")
    cells = pd.read_csv(AV / "phev_floor_cells.csv")
    assert len(av) == 155 and len(cells) == 620, (len(av), len(cells))

    ledger, flips = [], []
    for _, r in cells.iterrows():
        h = int(r["horizon"])
        m = (av.powertrain == r["powertrain"]) & (av.province == r["province"])
        cur = av.loc[m].iloc[0]
        old_w = float(cur["wape_h%d" % h])
        old_ok = bool(cur["usable_h%d" % h])
        new_w = float(r["wape_F_C"])
        new_ok = bool(r["usable_F_C"])
        av.loc[m, "wape_h%d" % h] = round(new_w, 2)
        av.loc[m, "usable_h%d" % h] = new_ok
        delta = new_w - old_w
        note = ""
        if old_ok and not new_ok:
            note = "掉格→参考值"
        elif not old_ok and new_ok:
            note = "新增可用"
        elif old_ok and new_ok and delta > 1.0:
            note = "位移>1pp(归一化)"
        ledger.append({"powertrain": r["powertrain"], "province": r["province"],
                       "horizon": h, "n_eff": int(r["n_eff"]),
                       "wape_m2": round(old_w, 2), "usable_m2": old_ok,
                       "wape_fc": round(new_w, 2), "usable_fc": new_ok,
                       "delta_pp": round(delta, 2), "note": note})
        if old_ok != new_ok:
            flips.append(ledger[-1])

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

    av.to_csv(OUT / "availability_production_five_class_fc.csv", index=False,
              encoding="utf-8-sig")
    led = pd.DataFrame(ledger).sort_values(["note", "powertrain", "horizon", "province"])
    led.to_csv(AV / "prod_ledger_fc.csv", index=False, encoding="utf-8-sig")
    fl = pd.DataFrame(flips).sort_values(["powertrain", "horizon", "province"])
    fl.to_csv(AV / "fc_flips.csv", index=False, encoding="utf-8-sig")

    tot = {h: int(av["usable_h%d" % h].sum()) for h in EVAL_H}
    summary = {
        "model_version": "routing-v3-floor-fc",
        "usable_total": int(sum(tot.values())),
        "by_h": tot,
        "m2_total": 419,
        "added": int(sum(1 for x in ledger if x["note"] == "新增可用")),
        "lost": int(sum(1 for x in ledger if x["note"] == "掉格→参考值")),
        "displaced_gt_1pp": int(sum(1 for x in ledger if x["note"] == "位移>1pp(归一化)")),
        "lost_cells": [x for x in ledger if x["note"] == "掉格→参考值"],
        "displaced_cells": [x for x in ledger if x["note"] == "位移>1pp(归一化)"],
    }
    (AV / "fc_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items()
                      if k not in ("lost_cells", "displaced_cells")},
                     ensure_ascii=False, indent=2))
    print("lost:", [(x["powertrain"], x["province"], x["horizon"],
                     x["wape_m2"], x["wape_fc"]) for x in summary["lost_cells"]])
    print("displaced:", len(summary["displaced_cells"]),
          "first:", [(x["powertrain"], x["province"], x["delta_pp"])
                     for x in summary["displaced_cells"][:5]])


if __name__ == "__main__":
    main()
