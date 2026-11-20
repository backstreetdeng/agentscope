# -*- coding: utf-8 -*-
"""CHRONOS-008 T021：31 省对照结果压成按省结论。

只读既有 cells CSV，不改生产、不重跑模型。
输出 outputs/province_routing_conclusion.md。
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

OUT = Path(__file__).resolve().parents[1] / "outputs"
H = [1, 3, 6, 12]

# 按动力统一路由（来自 ROUTING_SUGGESTION.md 的绝对量建议）
ROUTE = {}
for h in H:
    ROUTE[("ice", h)] = "chronos"
for h in [1, 3, 6]:
    ROUTE[("bev", h)] = "chronos"
ROUTE[("bev", 12)] = "mixed"
ROUTE[("phev", 1)] = "mixed"
for h in [3, 6, 12]:
    ROUTE[("phev", h)] = "lightgbm"
ROUTE[("hev", 1)] = "mixed"
ROUTE[("hev", 3)] = "chronos"
ROUTE[("hev", 6)] = "chronos"
ROUTE[("hev", 12)] = "mixed"
for h in [1, 3, 6]:
    ROUTE[("erev", h)] = "lightgbm"
ROUTE[("erev", 12)] = "mixed"


def main():
    df = pd.read_csv(OUT / "chronos_vs_lgbm_all31_cells.csv")

    recs = []
    for prov, g in df.groupby("province"):
        scale = float(g["avg_monthly_24m"].sum())
        diffs, wins, comp = [], 0, 0
        regret = []
        bad_cells = []
        for _, r in g.iterrows():
            for h in H:
                if not (bool(r["usable_chr_h%d" % h]) and bool(r["usable_lgb_h%d" % h])):
                    continue
                cc = float(r["wape_chr_h%d" % h])
                ll = float(r["wape_lgb_h%d" % h])
                d = cc - ll
                comp += 1
                if d < 0:
                    wins += 1
                diffs.append(d)
                choice = ROUTE[(r["powertrain"], h)]
                if choice == "mixed":
                    continue
                chosen = cc if choice == "chronos" else ll
                gap = chosen - min(cc, ll)
                regret.append(gap)
                if gap >= 3.0:
                    bad_cells.append((r["label"], h, choice, gap, d))
        recs.append({
            "province": prov, "scale": scale, "comp": comp, "wins": wins,
            "win_rate": wins / comp if comp else np.nan,
            "mean_diff": float(np.mean(diffs)) if diffs else np.nan,
            "wrong": len(bad_cells),
            "mean_regret": float(np.mean(regret)) if regret else 0.0,
            "bad": sorted(bad_cells, key=lambda x: -x[3]),
        })

    rec = pd.DataFrame(recs).sort_values("mean_diff")
    rec["verdict"] = np.where(rec["mean_diff"] <= -3, "明显受益",
                              np.where(rec["mean_diff"] >= 3, "明显受损", "中性"))

    # 规模规律
    x = np.log(rec["scale"].values)
    y = rec["mean_diff"].values
    pear = float(np.corrcoef(x, y)[0, 1])
    spear = float(pd.Series(x).corr(pd.Series(y), method="spearman"))
    regret_r = float(np.corrcoef(x, rec["mean_regret"].values)[0, 1])

    terc = rec.copy()
    terc["tier"] = pd.qcut(terc["scale"], 3, labels=["小省", "中省", "大省"])
    tier = terc.groupby("tier", observed=True).agg(
        n=("province", "size"), scale=("scale", "median"),
        mean_diff=("mean_diff", "mean"), win_rate=("win_rate", "mean"),
        regret=("mean_regret", "mean"))

    # 分动力 × 规模档（只统计双可用格）
    loose = []
    for _, r in df.iterrows():
        tr = terc.set_index("province").loc[r["province"], "tier"]
        for h in H:
            if bool(r["usable_chr_h%d" % h]) and bool(r["usable_lgb_h%d" % h]):
                loose.append((r["label"], str(tr), h,
                              float(r["wape_chr_h%d" % h]) - float(r["wape_lgb_h%d" % h])))
    lt = pd.DataFrame(loose, columns=["label", "tier", "h", "d"])
    pt_tier = lt.groupby(["label", "tier"], observed=True)["d"].agg(
        n="size", mean="mean", win=lambda s: float((s < 0).mean())).reset_index()

    # 例外：统一路由下存在单格误配 >= 3pp
    exc = rec[rec["wrong"] > 0].sort_values("mean_diff")
    exc = exc.assign(max_gap=exc["bad"].apply(lambda b: b[0][3] if b else 0)) \
             .sort_values("max_gap", ascending=False)

    def md_table(rows, cols):
        head = "| " + " | ".join(cols) + " |\n|" + "|".join(["---"] * len(cols)) + "|\n"
        body = "".join("| " + " | ".join(str(r[c]) for c in cols) + " |\n" for r in rows)
        return head + body

    prov_rows = [{
        "省": r["province"],
        "规模(辆/月)": "%d" % round(r["scale"]),
        "可比格": int(r["comp"]), "胜": int(r["wins"]),
        "胜率": "%.0f%%" % (100 * r["win_rate"]),
        "平均WAPE差(pp)": "%+.1f" % r["mean_diff"],
        "统一路由后悔(pp)": "%.1f" % r["mean_regret"],
        "判定": r["verdict"],
    } for _, r in rec.iterrows()]

    tier_rows = [{
        "档位": str(t), "省数": int(row["n"]),
        "规模中位数(辆/月)": "%d" % round(row["scale"]),
        "平均WAPE差(pp)": "%+.1f" % row["mean_diff"],
        "平均胜率": "%.0f%%" % (100 * row["win_rate"]),
        "统一路由后悔(pp)": "%.2f" % row["regret"],
    } for t, row in tier.iterrows()]

    key_pt = ["传统燃料", "纯电", "油电混动"]
    pt_rows = []
    for lab in key_pt:
        row = {"动力": lab}
        for tr in ["小省", "中省", "大省"]:
            s = pt_tier[(pt_tier["label"] == lab) & (pt_tier["tier"] == tr)]
            row[tr] = ("%+.1f (胜%.0f%%)" % (s["mean"].iloc[0], 100 * s["win"].iloc[0])
                       if len(s) else "—")
        pt_rows.append(row)

    exc_rows = []
    for _, r in exc.iterrows():
        detail = "；".join("%s h%d→%s 差%.1fpp" % (b[0], b[1],
                        "Chronos" if b[2] == "chronos" else "LGB", b[3]) for b in r["bad"])
        exc_rows.append({
            "省": r["province"], "平均WAPE差(pp)": "%+.1f" % r["mean_diff"],
            "误配格数": int(r["wrong"]), "平均后悔(pp)": "%.1f" % r["mean_regret"],
            "误配的格（≥3pp）": detail,
        })

    n_benefit = int((rec["verdict"] == "明显受益").sum())
    n_hurt = int((rec["verdict"] == "明显受损").sum())
    total_comp = int(rec["comp"].sum())
    total_wins = int(rec["wins"].sum())
    max_regret = rec["mean_regret"].max()

    txt = []
    txt.append("# 分省路由结论（31 省全量，未接生产）\n")
    txt.append("数据源：`chronos_vs_lgbm_all31_cells.csv`，155 格（31 省 × 5 类），"
               "双可用格 %d 个，Chronos 胜 %d 个（%.0f%%）。"
               "WAPE 差 = Chronos − LGB，负值代表 Chronos 更好。\n"
               % (total_comp, total_wins, 100 * total_wins / total_comp))

    txt.append("## 结论\n")
    txt.append("1. **路由不按省分，维持按动力分层。** 按动力统一路由后，"
               "各省平均「后悔」仅 %.2fpp、最大 %.1fpp，且与省规模不相关（r = %.2f）；"
               "按省定制拿不到额外收益。" % (rec["mean_regret"].mean(), max_regret, regret_r))
    txt.append("2. **规模确有规律，但不是路由理由。** 全格口径 r = %.2f，小省 Chronos 相对优势更小；"
               "但这条规律几乎全部来自插混/增程——这两类本来就不交给 Chronos。"
               "真正交给 Chronos 的燃油/纯电/油电混动，小省仍然占优（燃油小省平均 −5.5pp、胜率 100%%）。"
               % pear)
    txt.append("3. 明显受益省 %d 个、明显受损省 %d 个；受损省（青海、黑龙江）的劣势集中在插混/增程，"
               "按动力留 LGB 后已抵掉，不需要省级开关。" % (n_benefit, n_hurt))
    txt.append("4. 例外 %d 个省，问题都是**单格误配 ≥3pp**，用「格级回退」处理即可，不新增省级路由层。\n"
               % len(exc))

    txt.append("## 一、每省 Chronos 相对表现（按平均 WAPE 差排序）\n")
    txt.append(md_table(prov_rows, ["省", "规模(辆/月)", "可比格", "胜", "胜率",
                                    "平均WAPE差(pp)", "统一路由后悔(pp)", "判定"]))
    txt.append("\n判定：平均差 ≤ −3pp 记明显受益，≥ +3pp 记明显受损，其余中性。"
               "「统一路由后悔」= 按动力统一路由选中的模型比同格较优者多出的 WAPE，"
               "越低说明该省越适配统一路由。\n")

    txt.append("## 二、规模规律：小省是否系统性更差\n")
    txt.append("log(省规模) 与平均 WAPE 差的 Pearson r = **%.2f**、Spearman ρ = **%.2f**；"
               "但 log(省规模) 与统一路由后悔的 r 仅 **%.2f**。即：小省 Chronos 相对优势确实更小，"
               "可这不会变成路由损失。\n" % (pear, spear, regret_r))
    txt.append(md_table(tier_rows, ["档位", "省数", "规模中位数(辆/月)",
                                    "平均WAPE差(pp)", "平均胜率", "统一路由后悔(pp)"]))
    txt.append("\n拆到真正交给 Chronos 的三类，小省并未掉队：\n")
    txt.append(md_table(pt_rows, ["动力", "小省", "中省", "大省"]))
    txt.append("\n（单元格为平均 WAPE 差与 Chronos 胜率。）结论：规模效应主要发生在插混/增程，"
               "而这两类按动力路由已经留给 LGB；燃油/纯电/油电混动无需因省规模改变策略。\n")

    txt.append("## 三、例外清单：按动力统一路由会吃亏的省\n")
    txt.append("口径：统一路由见上；列出存在**单格误配 ≥3pp** 的省（选中的模型比同格较优者差 3pp 以上）。"
               "除浙江 3 格外，其余都只有 1 个误配格，不是整片失效。\n")
    txt.append(md_table(exc_rows, ["省", "平均WAPE差(pp)", "误配格数",
                                   "平均后悔(pp)", "误配的格（≥3pp）"]))
    txt.append("\n处理建议：只对这些格做「格级回退」，种类只有四组："
               "①纯电 h3/h6 回 LGB（天津 h3、上海 h3、海南 h3、浙江 h3/h6、吉林 h6）；"
               "②油电混动 h6 回 LGB（新疆）；"
               "③增程 h1/h6 改 Chronos（湖北 h1，重庆/河南/浙江 h6）；"
               "④插混 h3/h6 改 Chronos（辽宁 h3、内蒙古 h6）。"
               "一行配置即可，不动路由开关、不建省级层。\n")

    txt.append("## 四、一句话结论\n")
    txt.append("**维持按动力分层，不做按省路由；例外用格级回退兜底。**\n")

    (OUT / "province_routing_conclusion.md").write_text("\n".join(txt), encoding="utf-8")
    rec.to_csv(OUT / "province_routing_summary.csv", index=False, encoding="utf-8-sig")
    print("pearson=%.3f spearman=%.3f regret_r=%.3f max_regret=%.2f"
          % (pear, spear, regret_r, max_regret))
    print("benefit=%d hurt=%d exceptions=%d" % (n_benefit, n_hurt, len(exc)))
    print(exc[["province", "mean_diff", "wrong", "mean_regret"]].to_string(index=False))
    print(pt_tier.to_string(index=False))


if __name__ == "__main__":
    main()
