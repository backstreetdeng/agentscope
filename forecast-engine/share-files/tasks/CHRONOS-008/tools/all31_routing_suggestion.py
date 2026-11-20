# -*- coding: utf-8 -*-
"""CHRONOS-008 T020：由 all31 对照结果生成建议路由表（只建议，不改生产）。"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

TASK_DIR = Path(__file__).resolve().parents[1]
OUT = TASK_DIR / "outputs"
HORIZONS = [1, 3, 6, 12]
LABEL = {"ice": "传统燃料", "bev": "纯电", "phev": "插混(不含增程)",
         "hev": "油电混动", "erev": "增程"}


def table(df, cats):
    rows = []
    for pt in cats:
        sub = df[df["powertrain"] == pt]
        for h in HORIZONS:
            both = sub[sub["usable_chr_h%d" % h] & sub["usable_lgb_h%d" % h]]
            ca = sub["wape_chr_h%d" % h].dropna()
            la = sub["wape_lgb_h%d" % h].dropna()
            wins = int((both["winner_h%d" % h] == "chronos").sum())
            rec = "mixed"
            if len(both) and ca.mean() < la.mean() and wins / len(both) >= 0.6:
                rec = "chronos"
            elif len(both) and la.mean() < ca.mean() and wins / len(both) <= 0.4:
                rec = "lightgbm"
            rows.append({
                "powertrain": pt, "label": LABEL[pt], "h": h,
                "cells": len(sub),
                "usable_chr": int(sub["usable_chr_h%d" % h].sum()),
                "usable_lgb": int(sub["usable_lgb_h%d" % h].sum()),
                "both": len(both),
                "wins_chr": wins,
                "wins_lgb": len(both) - wins,
                "mean_wape_chr": round(float(ca.mean()), 2) if len(ca) else None,
                "mean_wape_lgb": round(float(la.mean()), 2) if len(la) else None,
                "suggest": rec,
            })
    return rows


def md(rows, title):
    lines = ["## " + title, "",
             "| 动力 | h | 格数 | 可用 chr | 可用 lgb | 双可用 | chr 胜 | lgb 胜 | "
             "平均 WAPE chr | lgb | 建议 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for r in rows:
        lines.append("| %s | %d | %d | %d | %d | %d | %d | %d | %s | %s | %s |" % (
            r["label"], r["h"], r["cells"], r["usable_chr"], r["usable_lgb"],
            r["both"], r["wins_chr"], r["wins_lgb"],
            "-" if r["mean_wape_chr"] is None else r["mean_wape_chr"],
            "-" if r["mean_wape_lgb"] is None else r["mean_wape_lgb"],
            r["suggest"]))
    return "\n".join(lines)


def main():
    cells = pd.read_csv(OUT / "chronos_vs_lgbm_all31_cells.csv")
    abs_rows = table(cells, ["ice", "bev", "phev", "hev", "erev"])
    pd.DataFrame(abs_rows).to_csv(OUT / "routing_suggestion_abs.csv", index=False,
                                  encoding="utf-8-sig")

    parts = ["# 分省路由建议（31 省全量，未接生产）", "",
             "判据：样本数与 WAPE 门槛均沿用既有定义；建议只在双可用格上比较，"
             "「chronos」= 平均 WAPE 更低且胜率≥60%，「lightgbm」= 反之，其余记 mixed。", ""]
    parts.append(md(abs_rows, "绝对量口径"))

    share_path = OUT / "chronos_vs_lgbm_all31_share.csv"
    if share_path.exists():
        sh = pd.read_csv(share_path)
        share_rows = table(sh, ["ice", "bev", "hev"])
        pd.DataFrame(share_rows).to_csv(OUT / "routing_suggestion_share.csv",
                                        index=False, encoding="utf-8-sig")
        parts.append("")
        parts.append(md(share_rows, "份额口径（还原辆数后比较）"))

    cmp_path = OUT / "chronos_vs_lgbm_all31_share_vs_abs.csv"
    if cmp_path.exists():
        cmp = pd.read_csv(cmp_path)
        parts.append("")
        parts.append("## 份额 vs 绝对量")
        parts.append("")
        parts.append("- 逐格胜负翻转：**%d** 处" % int(cmp["flip"].sum()))
        for _, r in cmp[cmp["flip"]].iterrows():
            parts.append("  - %s %s h=%d：%s → %s" % (
                r["province"], LABEL.get(r["powertrain"], r["powertrain"]),
                r["h"], r["winner_abs"], r["winner_share"]))
        parts.append("- Chronos 份额减绝对量 平均变化：%.2fpp；LGB：%.2fpp" % (
            cmp["chr_delta_share_minus_abs"].mean(),
            cmp["lgb_delta_share_minus_abs"].mean()))

    (OUT / "ROUTING_SUGGESTION.md").write_text("\n".join(parts) + "\n",
                                               encoding="utf-8")
    print("\n".join(parts))
    (OUT / "routing_suggestion_abs.json").write_text(
        json.dumps(abs_rows, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
