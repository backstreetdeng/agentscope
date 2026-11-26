# -*- coding: utf-8 -*-
"""由影子跑产物生成报告（不重跑模型）。"""
import json
from pathlib import Path

import pandas as pd

TASK = Path(__file__).resolve().parents[1]
OUT = TASK / "outputs" / "shadow_9switch"
ALL = pd.read_csv(OUT / "shadow_switch_cells_all9.csv")
FIN = pd.read_csv(OUT / "shadow_switch_cells_final.csv")
T2 = TASK / "outputs" / "closure_window_reverify_cells.csv"
LIMIT = {1: 30, 3: 30, 6: 40, 12: 50}
PASS9 = [("bev", 1), ("bev", 3), ("bev", 6), ("phev", 1), ("phev", 3),
         ("phev", 6), ("erev", 1), ("erev", 3), ("erev", 6)]

prod_u = int(ALL.usable_prod.sum())
sh_u = int(ALL.usable_shadow.sum())
new = ALL[ALL["new"]]
lost = ALL[ALL["lost"]]
viol = ALL[ALL.violate_1pp].copy()
combos = sorted({(r.powertrain, r.horizon) for _, r in viol.iterrows()})

t2 = pd.read_csv(T2)
mm = viol.merge(t2, on=["powertrain", "province", "horizon"], suffixes=("", "_t2"))
mm["delta_isolated"] = (mm.cand_wape - mm.wape_prod).round(2)

v = new.wape_shadow.dropna()
dist = {"n": int(len(v)), "min": round(float(v.min()), 2),
        "p25": round(float(v.quantile(.25)), 2),
        "median": round(float(v.median()), 2),
        "p75": round(float(v.quantile(.75)), 2),
        "p90": round(float(v.quantile(.90)), 2),
        "max": round(float(v.max()), 2), "mean": round(float(v.mean()), 2)}

g = ALL.groupby(["powertrain_label", "horizon"]).agg(
    prod_usable=("usable_prod", "sum"), shadow_usable=("usable_shadow", "sum"),
    new=("new", "sum"), lost=("lost", "sum"),
    wape_prod=("wape_prod", "mean"), wape_shadow=("wape_shadow", "mean"),
    max_delta=("delta_pp", "max")).reset_index()
g["net"] = g.shadow_usable - g.prod_usable
g["viol"] = [int(((viol.powertrain_label == r.powertrain_label) &
                  (viol.horizon == r.horizon)).sum()) for _, r in g.iterrows()]
g["decision"] = ["回退" if (r.powertrain_label, r.horizon) in combos else "保留"
                 for _, r in g.iterrows()]

L = ["# 9 项窗口切换：影子跑与逐格对照（只做 ①②，不执行 ③）", "",
     "- 日期：2026-11-25｜面板：`data/province_monthly_five_class.csv`，2022-01~2026-10（58 月），"
     "滚动起点 34 个（2022-01~2025-10）。",
     "- 生产配置未改，`window_route_table.csv` 未动；产物全部在新目录 `outputs/shadow_9switch/`。",
     "- 锚、省总量、五类路由、归位缩放、判据沿用 `closure_window_reverify.py`。",
     "- 与 T2 的唯一差别：**9 个组合同时启用**（T2 是逐个单独启用），归位归一化会互相耦合。", "",
     "## ① 影子跑", "",
     f"生产窗口可用 **{prod_u}/620**；9 项同时启用后 **{sh_u}/620**；"
     f"新增 **{len(new)}** 格、掉出 **{len(lost)}** 格、净增 **{sh_u - prod_u}**。",
     "（T2 单独启用口径的净增是 +113；同时启用为 +111，差 2 格来自归位缩放耦合。）", "",
     "| 动力 | 视界 | 生产可用 | 影子可用 | 净增 | 新增 | 掉出 | 生产均WAPE | 影子均WAPE | 最大单格变差 | 判定 |",
     "|---|---|---|---|---|---|---|---|---|---|---|"]
for _, r in g.iterrows():
    L.append("| %s | h=%d | %d | %d | %+d | %d | %d | %.2f | %.2f | %+.2f | %s |" % (
        r.powertrain_label, r.horizon, r.prod_usable, r.shadow_usable, r.net,
        r.new, r.lost, r.wape_prod, r.wape_shadow, r.max_delta, r.decision))

L += ["", "## ② 逐格对照（原 419 个可用格）", "",
      f"变差 >1pp 的格：**{len(viol)} 个**（门槛要求 0）。", ""]
if len(viol):
    L += ["| 动力 | 省 | 视界 | 生产WAPE | 影子WAPE | 变差 | 单独切换时变差 |",
          "|---|---|---|---|---|---|---|"]
    for _, r in mm.sort_values("delta_pp", ascending=False).iterrows():
        L.append("| %s | %s | h=%d | %.2f | %.2f | %+.2f | %+.2f |" % (
            r.powertrain_label, r.province, r.horizon, r.wape_prod,
            r.wape_shadow, r.delta_pp, r.delta_isolated))

L += ["", f"其中 **{int((mm.delta_isolated > 1).sum())}/{len(mm)}** 格在「单独切换」时也已 >1pp，"
      f"其余 {int((mm.delta_isolated <= 1).sum())} 格是同时启用后由归一化耦合新增的。", "",
      "## 回退决定", "",
      "违反格覆盖了全部 9 个组合，按「只回退涉及的组合」规则，**9 项全部回退**：",
      "`" + "`、`".join("%s h=%d" % k for k in combos) + "`", "",
      f"回退后可用格回到 **{int(FIN.usable_shadow.sum())}/620**，净增 0；"
      "本次切换在当前数据与判据下不可执行。", "",
      "## 新增格的 WAPE 分布（回退前，{n} 格）".format(**dist), "",
      "| n | min | p25 | median | p75 | p90 | max | mean |",
      "|---|---|---|---|---|---|---|---|",
      "| %d | %.2f | %.2f | %.2f | %.2f | %.2f | %.2f | %.2f |" % (
          dist["n"], dist["min"], dist["p25"], dist["median"], dist["p75"],
          dist["p90"], dist["max"], dist["mean"]), "",
      "新增格全部在各自视界的 WAPE 门槛内（否则不会被计入可用）。"
      "它们集中在增程（22/21/26 格）与插混 h3/h6（16/15 格），"
      "对应生产窗口把增程份额稀释到不可用的那批格子。", "",
      "## 复现", "",
      "```bash",
      "cd forecast-engine",
      "python share-files/tasks/CHRONOS-010/tools/shadow_window_switch.py",
      "python share-files/tasks/CHRONOS-010/tools/shadow_switch_report.py",
      "```", ""]
(OUT / "shadow_switch_report.md").write_text("\n".join(L), encoding="utf-8")

summary = json.loads((OUT / "shadow_switch_summary.json").read_text(encoding="utf-8"))
summary.update({"usable_prod": prod_u, "usable_shadow": sh_u,
                "new_cells": int(len(new)), "lost_cells": int(len(lost)),
                "net_delta": int(sh_u - prod_u),
                "violations_gt_1pp": int(len(viol)),
                "violations_also_in_isolated": int((mm.delta_isolated > 1).sum()),
                "rollback_combos": ["%s_h%d" % k for k in combos],
                "final_usable": int(FIN.usable_shadow.sum()),
                "new_cells_wape_dist": dist})
(OUT / "shadow_switch_summary.json").write_text(
    json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({k: summary[k] for k in (
    "usable_prod", "usable_shadow", "new_cells", "lost_cells", "net_delta",
    "violations_gt_1pp", "violations_also_in_isolated", "final_usable",
    "new_cells_wape_dist")}, ensure_ascii=False, indent=2))
