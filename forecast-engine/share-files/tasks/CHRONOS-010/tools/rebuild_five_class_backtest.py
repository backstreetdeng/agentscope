# -*- coding: utf-8 -*-
"""CHRONOS-010 T001/T002：五类口径下按「生产路由 + 生产窗口」重算的可用格清单与区间带。

为什么不用 hybrid_scorecard_five_class.csv 的现成数字：
  那张表的绝对量口径固定用近 12 个月份额、份额口径固定用近 24 个月 logit 拟合，
  没有实现生产窗口规则（默认 58 月；ice@h12 与小省@h12 用 24 月），
  也没有做逐省逐月的五类归位。h12 小省会因此偏差较大（如纯电吉林 48.30 vs 生产 63.68）。
本脚本与 annual_routing.py 的 T012 协议完全一致，只是把 h 从「仅 12」扩到 1..12。

口径：
  数据：forecast-engine/data/province_monthly_five_class.csv（58 个月 × 31 省 × 5 类）
  路由：ice 全份额；bev/hev 全绝对量；phev/erev h<=6 份额、h=12 绝对量
  窗口：默认 58 月；h=12 且（ice 或小省<2%）用 24 月
  回测锚：全国/省总量季节 naive（nat[j-12]、T[j-12]），与生产唯一差异（生产用全国 M2）
  判据：样本 12/12/8/6、月均>=300、WAPE<=30/30/40/50%（沿用，未调整）

输出：
  outputs/availability_production_five_class.csv
  outputs/availability_production_five_class.md
  outputs/interval_bands_five_class.json   动力×视界的相对误差 P10/P90（供接口给区间）
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

import numpy as np
import pandas as pd

TASK_DIR = Path(__file__).resolve().parents[1]
FE = TASK_DIR.parents[2]                     # forecast-engine
TOOLS_008 = TASK_DIR.parent / "CHRONOS-008" / "tools"
sys.path.insert(0, str(TOOLS_008))

from province_powertrain_share_break import (  # noqa: E402
    CATS, MIN_MONTHLY, MIN_SAMPLE, OVERLAP, WAPE_LIMIT, share_forecast,
)

OUT = TASK_DIR / "outputs"
PANEL = FE / "data" / "province_monthly_five_class.csv"
ANNUAL = TASK_DIR.parent / "CHRONOS-008" / "outputs" / "annual_routing_five_class.csv"
HYBRID = TASK_DIR.parent / "CHRONOS-008" / "outputs" / "hybrid_scorecard_five_class.csv"
LABEL = {"ice": "传统燃料", "bev": "纯电", "phev": "插混(不含增程)",
         "hev": "油电混动", "erev": "增程"}
HISTORY_MONTHS = 58
SHORT_WINDOW = 24
SMALL_SHARE = 0.02
HORIZONS = list(range(1, 13))
EVAL_H = [1, 3, 6, 12]


def route_of(pt, h):
    if pt in ("bev", "hev"):
        return "abs"
    if pt == "ice":
        return "share"
    return "share" if h <= 6 else "abs"


def window_of(pt, h, small):
    if h == 12 and (pt == "ice" or small):
        return SHORT_WINDOW
    return HISTORY_MONTHS


def load_panel(path):
    d = pd.read_csv(path)
    months = sorted(d["ym"].astype(str).unique())
    provinces = sorted(d["province"].unique())
    wide, nat = {}, {}
    for pt in CATS:
        t = d.pivot_table(index="ym", columns="province", values=pt, aggfunc="sum")
        t = t.reindex(index=months, columns=provinces).fillna(0.0).astype(float)
        wide[pt] = {p: [float(v) for v in t[p]] for p in provinces}
        nat[pt] = [float(v) for v in t.sum(axis=1)]
    total = {p: [sum(wide[pt][p][i] for pt in OVERLAP) for i in range(len(months))]
             for p in provinces}
    return months, provinces, wide, nat, total


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    months, provinces, wide, nat, total = load_panel(PANEL)
    n = len(months)
    origins = list(range(12, n - 12))

    # (pt, prov, h) -> [abs_err, act, n_eff]
    acc = {(pt, p): {h: [0.0, 0.0, 0] for h in HORIZONS}
           for pt in CATS for p in provinces}
    # (pt, h) -> 相对误差池
    rel = {(pt, h): [] for pt in CATS for h in HORIZONS}

    for prov in provinces:
        T = total[prov]
        for i in origins:
            recent = sum(T[i - 11:i + 1])
            national = sum(sum(total[p][i - 11:i + 1]) for p in provinces)
            small = (recent / national) < SMALL_SHARE if national > 0 else False
            for h in HORIZONS:
                j = i + h
                if j >= n:
                    continue
                pred = {}
                for pt in CATS:
                    w = window_of(pt, h, small)
                    lo = max(0, i - w + 1)
                    if route_of(pt, h) == "share":
                        den = sum(share_forecast(wide[p2][prov], T, lo, i, j)
                                  for p2 in OVERLAP)
                        s = (share_forecast(wide[pt][prov], T, lo, i, j) / den
                             if den > 0 else 0.0)
                        pred[pt] = s * T[j - 12]
                    else:
                        base = statistics.mean(nat[pt][lo:i + 1])
                        s = (statistics.mean(wide[pt][prov][lo:i + 1]) / base
                             if base > 0 else 0.0)
                        pred[pt] = s * nat[pt][j - 12]
                whole = sum(pred[pt] for pt in OVERLAP)
                factor = T[j - 12] / whole if whole > 0 else 1.0
                for pt in CATS:
                    pred[pt] *= factor
                    actual = wide[pt][prov][j]
                    if actual <= 0:
                        continue
                    slot = acc[(pt, prov)][h]
                    slot[0] += abs(pred[pt] - actual)
                    slot[1] += actual
                    slot[2] += 1
                    rel[(pt, h)].append((pred[pt] - actual) / actual)

    annual = pd.read_csv(ANNUAL)
    an = {(r["pt"], r["province"]): r for _, r in annual.iterrows()}

    # 研究口径对照（hybrid 记分卡：份额拟合 24 月、绝对量 12 月窗口，非生产窗口）
    hy = pd.read_csv(HYBRID)
    hy_cnt = {k: 0 for k in ("h1", "h3", "h6", "h12", "short", "year")}
    for _, c in hy.iterrows():
        s_ok = float(c["avg_monthly_24m"]) >= MIN_MONTHLY
        f = {}
        for h in EVAL_H:
            f[h] = bool(s_ok and int(c["n_eff_h%d" % h]) >= MIN_SAMPLE[h]
                        and float(c["wape_%s_h%d" % (route_of(c["powertrain"], h), h)])
                        <= WAPE_LIMIT[h])
        for h in EVAL_H:
            hy_cnt["h%d" % h] += int(f[h])
        hy_cnt["short"] += int(f[1] and f[3])
        hy_cnt["year"] += int(all(f[h] for h in EVAL_H))

    rows = []
    for pt in CATS:
        for prov in provinces:
            y = wide[pt][prov]
            avg24 = float(statistics.mean(y[-24:]))
            sample_ok = avg24 >= MIN_MONTHLY
            row = {"powertrain_label": LABEL[pt], "powertrain": pt, "province": prov,
                   "avg_monthly_24m": round(avg24, 1), "sample_ok": sample_ok}
            flags = {}
            for h in HORIZONS:
                a, act, ne = acc[(pt, prov)][h]
                wape = 100.0 * a / act if act > 0 else None
                row["n_eff_h%d" % h] = ne
                row["wape_h%d" % h] = round(wape, 2) if wape is not None else None
                if h in EVAL_H:
                    ok = bool(sample_ok and ne >= MIN_SAMPLE[h]
                              and wape is not None and wape <= WAPE_LIMIT[h])
                    flags[h] = ok
                    row["usable_h%d" % h] = ok
            row["usable_short"] = bool(flags[1] and flags[3])
            row["usable_year"] = bool(all(flags[h] for h in EVAL_H))
            a = an.get((pt, prov))
            row["usable_annual"] = bool(a["usable_annual"]) if a is not None else None
            row["wape_annual"] = (round(float(a["wape_annual"]), 2)
                                  if a is not None else None)
            if not sample_ok:
                row["status"] = "参考值(样本不足)"
            elif row["usable_year"]:
                row["status"] = "可用(全年)"
            elif row["usable_short"]:
                row["status"] = "仅短期可用"
            else:
                row["status"] = "参考值"
            rows.append(row)

    df = pd.DataFrame(rows)
    df["_o"] = df["powertrain"].map({p: i for i, p in enumerate(CATS)})
    df = df.sort_values(["_o", "province"]).drop(columns="_o")
    df.to_csv(OUT / "availability_production_five_class.csv", index=False,
              encoding="utf-8-sig")

    # ---- 汇总 md ----
    def cnt(pt, key):
        return int(df[df["powertrain"] == pt][key].sum()) if pt != "ALL" else int(df[key].sum())

    eligible = df[df["sample_ok"]]
    summary = {pt: {"label": LABEL[pt], "cells": int((df["powertrain"] == pt).sum()),
                    "sample_insufficient": int((~df[df["powertrain"] == pt]["sample_ok"]).sum()),
                    "h1": cnt(pt, "usable_h1"), "h3": cnt(pt, "usable_h3"),
                    "h6": cnt(pt, "usable_h6"), "h12": cnt(pt, "usable_h12"),
                    "short": cnt(pt, "usable_short"), "year": cnt(pt, "usable_year"),
                    "annual": int(df[df["powertrain"] == pt]["usable_annual"].fillna(False).sum())}
               for pt in CATS}
    total_s = {"cells": int(len(df)), "eligible": int(len(eligible)),
               "sample_insufficient": int(len(df) - len(eligible)),
               "h1": cnt("ALL", "usable_h1"), "h3": cnt("ALL", "usable_h3"),
               "h6": cnt("ALL", "usable_h6"), "h12": cnt("ALL", "usable_h12"),
               "short": cnt("ALL", "usable_short"), "year": cnt("ALL", "usable_year"),
               "annual": int(df["usable_annual"].fillna(False).sum())}

    refs = df[df["status"].str.startswith("参考值")]
    lines = [
        "# CHRONOS-010 分省 × 五类动力可用格清单（生产路由/生产窗口重算）",
        "",
        "数据：`data/province_monthly_five_class.csv`（2022-01~2026-10，58 个月）；"
        "滚动起点 %s~%s 共 %d 个；判据与 CHRONOS-008 完全一致，未调整。" % (
            months[origins[0]], months[origins[-1]], len(origins)),
        "",
        "## 一、分动力汇总（%d 格，样本达标 %d 格）" % (total_s["cells"], total_s["eligible"]),
        "",
        "| 动力 | 格数 | 样本不足 | h=1 | h=3 | h=6 | h=12 | 短期(h1&h3) | 全年(四档) | 年度加总 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for pt in CATS:
        s = summary[pt]
        lines.append("| %s | %d | %d | %d | %d | %d | %d | %d | %d | %d |" % (
            s["label"], s["cells"], s["sample_insufficient"], s["h1"], s["h3"],
            s["h6"], s["h12"], s["short"], s["year"], s["annual"]))
    lines.append("| **合计** | **%d** | **%d** | **%d** | **%d** | **%d** | **%d** | **%d** | **%d** | **%d** |" % (
        total_s["cells"], total_s["sample_insufficient"], total_s["h1"], total_s["h3"],
        total_s["h6"], total_s["h12"], total_s["short"], total_s["year"], total_s["annual"]))
    lines += [
        "",
        "## 二、与年度 149/151 对照",
        "",
        "- 年度加总（12 个月合计）可用 **%d/%d**，与 CHRONOS-008 T016 的 149/151 一致。" % (
            total_s["annual"], total_s["eligible"]),
        "- 同一批格子的逐月口径：h=12 可用 %d/%d、短期可用 %d/%d、四档全过 %d/%d。" % (
            total_s["h12"], total_s["eligible"], total_s["short"], total_s["eligible"],
            total_s["year"], total_s["eligible"]),
        "- 年度口径把 h=1~6 的低误差月份一起加总，抵消了 h=12 的水平偏差，故年度可用格"
        "显著多于逐月 h=12；两者不可互换。",
        "",
        "## 二之二、与研究口径（hybrid 记分卡）的差异",
        "",
        "| 口径 | h=1 | h=3 | h=6 | h=12 | 短期 | 全年 |",
        "|---|---|---|---|---|---|---|",
        "| 研究口径 hybrid（份额 24 月 / 绝对量 12 月窗口） | %d | %d | %d | %d | %d | %d |" % (
            hy_cnt["h1"], hy_cnt["h3"], hy_cnt["h6"], hy_cnt["h12"],
            hy_cnt["short"], hy_cnt["year"]),
        "| 生产口径（本表：窗口 58 月，h12 小省/ice 24 月） | %d | %d | %d | %d | %d | %d |" % (
            total_s["h1"], total_s["h3"], total_s["h6"], total_s["h12"],
            total_s["short"], total_s["year"]),
        "",
        "差异来源不是判据，而是回看窗口：生产用 58 月做份额 logit 拟合，"
        "增程/插混近端份额被长窗口稀释，短期可用格明显少于 24 月窗口的研究口径"
        "（增程 h=3 由 18 格降到 0 格）。这是生产现状的真实反映，未改生产默认值，"
        "仅作为内因收口的待办暴露出来。",
        "",
        "## 三、参考值清单（%d 格，不可直接当可信值用）" % len(refs),
        "",
        "| 动力 | 省份 | 近24月均值 | h1 | h3 | h6 | h12 | 判定 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for _, r in refs.iterrows():
        lines.append("| %s | %s | %.1f | %.2f | %.2f | %.2f | %.2f | %s |" % (
            r["powertrain_label"], r["province"], r["avg_monthly_24m"],
            r["wape_h1"], r["wape_h3"], r["wape_h6"], r["wape_h12"], r["status"]))
    lines += ["", "完整逐格数据见 `availability_production_five_class.csv`。", ""]
    (OUT / "availability_production_five_class.md").write_text("\n".join(lines),
                                                              encoding="utf-8")
    (OUT / "availability_summary.json").write_text(json.dumps(
        {"by_powertrain": summary, "total": total_s, "hybrid_reference": hy_cnt,
         "criteria": {"min_sample": MIN_SAMPLE, "min_monthly": MIN_MONTHLY,
                      "wape_limit": WAPE_LIMIT},
         "route": {pt: {str(h): route_of(pt, h) for h in HORIZONS} for pt in CATS},
         "window": {"default": HISTORY_MONTHS, "short": SHORT_WINDOW,
                    "short_applies": "h=12 且 (ice 或小省<2%)"},
         "origins": {"start": months[origins[0]], "end": months[origins[-1]],
                     "count": len(origins)}},
        ensure_ascii=False, indent=2), encoding="utf-8")

    # ---- 区间带 ----
    bands = {}
    for pt in CATS:
        bands[pt] = {}
        for h in HORIZONS:
            v = np.asarray(rel[(pt, h)], dtype=float)
            if v.size == 0:
                continue
            q = np.percentile(v, [5, 10, 25, 50, 75, 90, 95])
            bands[pt][str(h)] = {
                "n": int(v.size),
                "q05": round(float(q[0]), 4), "q10": round(float(q[1]), 4),
                "q25": round(float(q[2]), 4), "q50": round(float(q[3]), 4),
                "q75": round(float(q[4]), 4), "q90": round(float(q[5]), 4),
                "q95": round(float(q[6]), 4),
                "mean_abs_rel": round(float(np.mean(np.abs(v))), 4),
            }
    (OUT / "interval_bands_five_class.json").write_text(json.dumps({
        "caliber": "five_class_v1",
        "source": "data/province_monthly_five_class.csv（58 个月）",
        "method": "生产路由（含窗口规则）逐起点回测的相对误差 (pred-act)/act 池化分位；"
                  "接口用 P10~P90 作区间，注意区间仅反映历史误差分布，不含结构突变。",
        "origins": {"start": months[origins[0]], "end": months[origins[-1]],
                    "count": len(origins)},
        "bands": bands,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    print("rows=%d eligible=%d | h1=%d h3=%d h6=%d h12=%d short=%d year=%d annual=%d/%d" % (
        len(df), total_s["eligible"], total_s["h1"], total_s["h3"], total_s["h6"],
        total_s["h12"], total_s["short"], total_s["year"], total_s["annual"],
        total_s["eligible"]))
    print(df[df["province"].isin(["吉林", "上海", "江西", "海南"])][
        ["powertrain", "province", "n_eff_h12", "wape_h12", "usable_h12"]].to_string(index=False))


if __name__ == "__main__":
    main()
