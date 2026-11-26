# -*- coding: utf-8 -*-
"""CHRONOS-010 T003：4 个 h12 不达标格复核（五类口径重算 + 标注）。

四个格子：纯电-吉林、插混-上海、插混-江西、插混-海南。

关键：插混-上海 的 97.59% 是「四类口径、插混含增程」下的份额路由数。五类拆分后
插混 = 原插混 − 增程，上海增程占比高，必须用新口径重算，不能沿用旧值。

数据来源：
  CHRONOS-008/outputs/annual_routing_five_class.csv   五类、生产路由的逐月 h12 与年度可用
  CHRONOS-010/outputs/availability_production_five_class.csv  本次重算（用于一致性校验）
四类旧值来自 CHRONOS-008 T012 四类口径产物，作为对照常量写死（该 CSV 未归档进仓库）。

输出：
  outputs/h12_recheck.csv
  outputs/h12_recheck.md
"""
from __future__ import annotations

import pandas as pd

from pathlib import Path

TASK_DIR = Path(__file__).resolve().parents[1]
OUT = TASK_DIR / "outputs"
ANNUAL = TASK_DIR.parent / "CHRONOS-008" / "outputs" / "annual_routing_five_class.csv"
AVAIL = OUT / "availability_production_five_class.csv"

LABEL = {"bev": "纯电", "phev": "插混(不含增程)"}
H12_LIMIT = 50.0

# 四类口径（插混含增程）逐月 h12 WAPE，来自 CHRONOS-008 T012 四类产物
OLD_FOUR = {
    ("bev", "吉林"): 63.68,
    ("phev", "上海"): 97.59,
    ("phev", "江西"): 54.85,
    ("phev", "海南"): 51.26,
}

NOTE = {
    ("phev", "上海"):
        "四类口径的 97.59% 把增程计入插混；五类拆分后插混被削薄，58 月窗口绝对量外推"
        "对上海插混的结构性下滑明显滞后，WAPE 反而恶化。",
    ("bev", "吉林"):
        "纯电不受增程拆分影响，与四类基本同值（差异来自插混/增程拆开后逐省归位系数的变化）；"
        "小省纯电波动大，24 月窗口在高视界仍不足。",
    ("phev", "江西"):
        "剔除增程后本省插混序列更薄，长窗口绝对量外推高估。",
    ("phev", "海南"):
        "同上，且海南插混基数小、年度内月度波动大。",
}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    an = pd.read_csv(ANNUAL)
    av = pd.read_csv(AVAIL)

    rows = []
    for (pt, prov), old in OLD_FOUR.items():
        a = an[(an["pt"] == pt) & (an["province"] == prov)].iloc[0]
        v = av[(av["powertrain"] == pt) & (av["province"] == prov)].iloc[0]
        new = round(float(a["wape_month_h12"]), 2)
        rebuild = float(v["wape_h12"])
        rows.append({
            "powertrain": pt,
            "powertrain_label": LABEL[pt],
            "province": prov,
            "avg_monthly_24m": round(float(v["avg_monthly_24m"]), 1),
            "sample_ok": bool(v["sample_ok"]),
            "n_eff_h12": int(v["n_eff_h12"]),
            "old_four_pct": old,
            "new_five_pct": new,
            "delta_pp": round(new - old, 2),
            "limit_pct": H12_LIMIT,
            "rebuild_five_pct": round(rebuild, 2),
            "rebuild_matches": abs(rebuild - new) < 0.005,
            "annual_usable": bool(a["usable_annual"]),
            "wape_annual": round(float(a["wape_annual"]), 2),
            "h12_usable": bool(new <= H12_LIMIT),
            "mark": "参考值" if new > H12_LIMIT else "可用",
            "note": NOTE[(pt, prov)],
        })

    df = pd.DataFrame(rows)
    df.to_csv(OUT / "h12_recheck.csv", index=False, encoding="utf-8-sig")

    lines = [
        "# CHRONOS-010 4 格 h12 不达标复核（五类口径重算）",
        "",
        "判据不变：单月 h=12 WAPE ≤ 50%、有效样本 ≥ 6、近 24 月月均 ≥ 300 辆。",
        "四类旧值取自 CHRONOS-008 T012 四类口径；五类新值取自 annual_routing_five_class，"
        "并与本次独立重算逐格比对（`rebuild_matches` 全为 True 才可信）。",
        "",
        "| 动力 | 省份 | 近24月均值 | 四类h12 | 五类h12 | 变化 | 阈值 | 重算校验 | 结论 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append("| %s | %s | %.1f | %.2f%% | %.2f%% | %+.2fpp | ≤%.0f%% | %s | %s |" % (
            r["powertrain_label"], r["province"], r["avg_monthly_24m"], r["old_four_pct"],
            r["new_five_pct"], r["delta_pp"], r["limit_pct"],
            "一致" if r["rebuild_matches"] else "不一致", r["mark"]))
    lines += [
        "",
        "## 逐格说明",
        "",
    ]
    for r in rows:
        lines.append("- **%s·%s**：四类 %.2f%% → 五类 %.2f%%（%+.2fpp），仍超 50%%，"
                     "标注为参考值。%s" % (
                         r["powertrain_label"], r["province"], r["old_four_pct"],
                         r["new_five_pct"], r["delta_pp"], r["note"]))
    lines += [
        "",
        "## 结论",
        "",
        "1. 四格在五类口径下全部仍不达标，均标注为「参考值」，不进入可信区间。",
        "2. 插混-上海必须使用新值 **%.2f%%**（旧 97.59%% 已作废）：剔除增程后插混序列"
        "被削薄，且 58 月窗口跟不上结构性下滑，是四格中恶化最大的一格。" % rows[1]["new_five_pct"],
        "3. 纯电-吉林与四类基本同值（%.2f%% vs %.2f%%），说明增程拆分对它无实质影响，"
        "不达标原因是小省纯电自身波动。" % (rows[0]["new_five_pct"], rows[0]["old_four_pct"]),
        "4. 插混-江西、插混-海南小幅恶化（+%.2fpp、+%.2fpp），性质相同：拆薄后高估。" % (
            rows[2]["delta_pp"], rows[3]["delta_pp"]),
        "5. 四格的年度加总可用性：上海插混年度也不可用；其余三格年度可用但逐月 h12 不可用，"
        "对外只能给年度参考，逐月 h12 必须标参考值。",
        "",
        "完整数据见 `h12_recheck.csv`；接口输出中这四格 `reference_value=true`。",
        "",
    ]
    (OUT / "h12_recheck.md").write_text("\n".join(lines), encoding="utf-8")

    print(df[["powertrain", "province", "old_four_pct", "new_five_pct",
              "rebuild_five_pct", "rebuild_matches", "mark"]].to_string(index=False))


if __name__ == "__main__":
    main()
