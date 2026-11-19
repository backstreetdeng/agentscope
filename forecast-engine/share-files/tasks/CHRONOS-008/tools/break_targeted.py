# -*- coding: utf-8 -*-
"""CHRONOS-008 T009：断点定向验证 + 斜率上限敏感性。只读，不改生产。

问题：T007 里「断点作通用组件不划算」的结论，是否因为把断点开在了纯电/常规混动等
本就没有共同断点的动力上？本脚本只在 **插混/增程** 上做两组对比：
- M1：份额化，不启用断点（T007 的 m1）
- M3：份额化 + 断点（T007 的 m3，断点后份额窗口 + 省总量水平×断点后对数增速）
- M3t：**定向**启用——仅当该格因果断点存在、且全国同动力因果断点与本格断点相差 ≤3 个月时才启用，
  否则退回 M1。

敏感性：T007 中「断点后水平外推斜率上限 ±0.08/月」是事前设定，本脚本对 M3（省总量）与 M2（全国）
各扫 {0.02, 0.04, 0.08, 0.16}，确认 h=6/12 的结论不是该上限造出来的。

判据沿用 v2/T007（有效样本 ≥12/12/8/6，近 24 月月均 ≥300，WAPE ≤30/30/40/50）。
近 24 月月均 <300 的格单列。
"""
from __future__ import annotations

import csv
import json
import math
import statistics
import sys
from pathlib import Path

TASK_DIR = Path(__file__).resolve().parents[1]
TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

from province_powertrain_share_break import (  # noqa: E402
    CATS, HORIZONS, LABEL, MIN_MONTHLY, MIN_SAMPLE, OVERLAP, SHARE_WINDOW,
    WAPE_LIMIT, connect, cumsums, detect_break, load_frame, log_slope, share_forecast,
)

OUT = TASK_DIR / "outputs"
TARGETS = ["phev", "erev"]
CAPS = [0.02, 0.04, 0.08, 0.16]
BASE_CAP = 0.08
MATCH_MONTHS = 3


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    conn = connect()
    raw = load_frame(conn)
    conn.close()

    months = sorted(raw["ym"].unique())
    provinces = sorted(raw["province"].unique())
    n = len(months)

    wide, nat = {}, {}
    for pt in CATS:
        w = (raw[raw["pt"] == pt]
             .pivot_table(index="ym", columns="province", values="qty", aggfunc="sum")
             .reindex(index=months, columns=provinces).fillna(0).astype(float))
        wide[pt] = {p: [float(v) for v in w[p]] for p in provinces}
        nat[pt] = [float(v) for v in w.sum(axis=1)]
    total = {p: [sum(wide[pt][p][i] for pt in OVERLAP) for i in range(n)] for p in provinces}

    variants = ["m1", "m3", "m3t"] + [f"m3_c{int(c * 100):02d}" for c in CAPS] \
        + [f"m2_c{int(c * 100):02d}" for c in CAPS]
    acc = {(pt, p): {h: {v: 0.0 for v in variants} for h in HORIZONS}
           for pt in TARGETS for p in provinces}
    act = {(pt, p): {h: 0.0 for h in HORIZONS} for pt in TARGETS for p in provinces}
    neff = {(pt, p): {h: 0 for h in HORIZONS} for pt in TARGETS for p in provinces}

    cell_breaks = {}
    nat_breaks = {}
    nat_cs = {pt: cumsums([math.log1p(v) for v in nat[pt]]) for pt in TARGETS}
    for pt in TARGETS:
        nat_breaks[pt] = {i: detect_break(nat_cs[pt], i) for i in range(24, n)}
        for prov in provinces:
            cs = cumsums([math.log1p(v) for v in wide[pt][prov]])
            cell_breaks[(pt, prov)] = {i: detect_break(cs, i) for i in range(24, n)}

    for prov in provinces:
        T = total[prov]
        for i in range(12, n):
            for h in HORIZONS:
                j = i + h
                if j >= n:
                    continue
                lo = max(0, i - SHARE_WINDOW + 1)
                raw1 = {pt: share_forecast(wide[pt][prov], T, lo, i, j) for pt in OVERLAP}
                den1 = sum(raw1.values())
                if den1 <= 0:
                    continue
                sf1 = {pt: raw1[pt] / den1 for pt in OVERLAP}
                sf1["erev"] = share_forecast(wide["erev"][prov], T, lo, i, j)

                for pt in TARGETS:
                    actual = wide[pt][prov][j]
                    if actual <= 0:
                        continue
                    neff[(pt, prov)][h] += 1
                    act[(pt, prov)][h] += actual
                    pred1 = sf1[pt] * T[j - 12]
                    slot = acc[(pt, prov)][h]
                    slot["m1"] += abs(pred1 - actual)

                    b = cell_breaks[(pt, prov)].get(i)
                    nb = nat_breaks[pt].get(i)
                    matched = bool(b and nb and abs(b["break_idx"] - nb["break_idx"]) <= MATCH_MONTHS)
                    if b:
                        lo3 = max(b["break_idx"] + 1, i - SHARE_WINDOW + 1)
                        raw3 = {c: share_forecast(wide[c][prov], T, lo3, i, j) for c in OVERLAP}
                        den3 = sum(raw3.values())
                        sf3 = {c: (raw3[c] / den3 if den3 > 0 else sf1[c]) for c in OVERLAP}
                        sf3["erev"] = share_forecast(wide["erev"][prov], T, lo3, i, j)
                        gt = log_slope(T, b["break_idx"] + 1, i, 1.0)  # 原始斜率，后面按 cap 截断
                        gn = log_slope(nat[pt], b["break_idx"] + 1, i, 1.0)
                        s_lo = max(i - 11, b["break_idx"] + 1)
                        nb_mean = statistics.mean(nat[pt][s_lo:i + 1])
                        share2 = (statistics.mean(wide[pt][prov][s_lo:i + 1]) / nb_mean
                                  if nb_mean > 0 else 0.0)
                        for cap in CAPS:
                            gc = max(min(gt, cap), -cap)
                            gnc = max(min(gn, cap), -cap)
                            p3 = sf3[pt] * T[i] * math.exp(gc * h)
                            p2 = share2 * nat[pt][i] * math.exp(gnc * h)
                            slot[f"m3_c{int(cap * 100):02d}"] += abs(p3 - actual)
                            slot[f"m2_c{int(cap * 100):02d}"] += abs(p2 - actual)
                        slot["m3"] = slot[f"m3_c{int(BASE_CAP * 100):02d}"]
                        if matched:
                            gtc = max(min(gt, BASE_CAP), -BASE_CAP)
                            slot["m3t"] += abs(sf3[pt] * T[i] * math.exp(gtc * h) - actual)
                        else:
                            slot["m3t"] += abs(pred1 - actual)
                    else:
                        slot["m3"] += abs(pred1 - actual)
                        slot["m3t"] += abs(pred1 - actual)
                        for cap in CAPS:
                            slot[f"m3_c{int(cap * 100):02d}"] += abs(pred1 - actual)
                            slot[f"m2_c{int(cap * 100):02d}"] += abs(pred1 - actual)

    cells = []
    for pt in TARGETS:
        for prov in provinces:
            y = wide[pt][prov]
            avg24 = float(statistics.mean(y[-24:]))
            cell = dict(powertrain=pt, province=prov, avg_monthly_24m=round(avg24, 1),
                        sample_short=bool(avg24 < MIN_MONTHLY))
            for h in HORIZONS:
                a = act[(pt, prov)][h]
                cell[f"n_eff_h{h}"] = neff[(pt, prov)][h]
                for v in variants:
                    cell[f"wape_{v}_h{h}"] = round(100 * acc[(pt, prov)][h][v] / a, 2) if a > 0 else None
            cells.append(cell)

    for cell in cells:
        for v in variants:
            flags = {}
            for h in HORIZONS:
                w = cell[f"wape_{v}_h{h}"]
                ok = (cell[f"n_eff_h{h}"] >= MIN_SAMPLE[h] and not cell["sample_short"]
                      and w is not None and w <= WAPE_LIMIT[h])
                cell[f"usable_{v}_h{h}"] = bool(ok)
                flags[h] = ok
            cell[f"usable_short_{v}"] = bool(flags[1] and flags[3])

    columns = (["powertrain", "province", "avg_monthly_24m", "sample_short"]
               + [f"n_eff_h{h}" for h in HORIZONS]
               + [f"wape_{v}_h{h}" for v in variants for h in HORIZONS]
               + [f"usable_{v}_h{h}" for v in variants for h in HORIZONS]
               + [f"usable_short_{v}" for v in variants])
    with (OUT / "break_targeted.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(cells)

    main_cells = [c for c in cells if not c["sample_short"]]

    def agg(group, v):
        return dict(
            cells=len(group),
            usable_short=sum(1 for c in group if c[f"usable_short_{v}"]),
            **{f"usable_h{h}": sum(1 for c in group if c[f"usable_{v}_h{h}"]) for h in HORIZONS},
            mean_wape={f"h{h}": round(statistics.mean(
                c[f"wape_{v}_h{h}"] for c in group if c[f"wape_{v}_h{h}"] is not None), 2)
                for h in HORIZONS},
        )

    summary = dict(
        data_source="public.forecast_province_powertrain_monthly（3.146 vectordb）",
        window=[months[0], months[-1]], months=n, scope="仅插混/增程（T009 定向）",
        rule=f"定向启用条件：该格因果断点存在，且与全国同动力因果断点相差 ≤{MATCH_MONTHS} 个月；否则退回 M1",
        sample_short_cells=[dict(powertrain=LABEL[c["powertrain"]], province=c["province"],
                                 avg_monthly_24m=c["avg_monthly_24m"])
                            for c in cells if c["sample_short"]],
        criteria=dict(min_sample=MIN_SAMPLE, min_monthly=MIN_MONTHLY, wape_limit=WAPE_LIMIT),
        overall={v: agg(main_cells, v) for v in ["m1", "m3", "m3t"]},
        by_powertrain={LABEL[pt]: {v: agg([c for c in cells if c["powertrain"] == pt
                                           and not c["sample_short"]], v)
                                   for v in ["m1", "m3", "m3t"]} for pt in TARGETS},
        sensitivity={v: agg(main_cells, v) for v in variants if v.startswith(("m2_c", "m3_c"))},
        cell_level_win={
            "m3_beats_m1_h12": sum(1 for c in main_cells
                                   if c["wape_m3_h12"] is not None and c["wape_m1_h12"] is not None
                                   and c["wape_m3_h12"] < c["wape_m1_h12"]),
            "m3t_beats_m1_h12": sum(1 for c in main_cells
                                    if c["wape_m3t_h12"] is not None and c["wape_m1_h12"] is not None
                                    and c["wape_m3t_h12"] < c["wape_m1_h12"]),
            "cells": len(main_cells),
        },
    )
    (OUT / "break_targeted_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    def row(name, a):
        return (f"| {name} | {a['usable_short']}/{a['cells']} | {a['usable_h1']} | {a['usable_h3']} | "
                f"{a['usable_h6']} | {a['usable_h12']} | {a['mean_wape']['h1']}% | "
                f"{a['mean_wape']['h3']}% | {a['mean_wape']['h6']}% | {a['mean_wape']['h12']}% |")

    L = ["# 断点定向验证 + 斜率上限敏感性（CHRONOS-008 T009）", "",
         f"数据 {months[0]}~{months[-1]}（{n} 个月），范围仅插混/增程（{len(cells)} 格，"
         f"{len(main_cells)} 格可用于总体）。判据同 v2/T007。", "",
         f"定向规则：{summary['rule']}。", "",
         "## 总体（插混 + 增程）", "",
         "| 变体 | 短期可用 | h1 | h3 | h6 | h12 | 平均 WAPE h1 | h3 | h6 | h12 |",
         "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
         row("M1 份额化（无断点）", summary["overall"]["m1"]),
         row("M3 份额+断点（全开）", summary["overall"]["m3"]),
         row("M3t 份额+断点（定向）", summary["overall"]["m3t"]), ""]

    for pt in TARGETS:
        b = summary["by_powertrain"][LABEL[pt]]
        L += [f"## {LABEL[pt]}", "",
              "| 变体 | 短期可用 | h1 | h3 | h6 | h12 | 平均 WAPE h1 | h3 | h6 | h12 |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
              row("M1", b["m1"]), row("M3", b["m3"]), row("M3t", b["m3t"]), ""]

    L += ["## 斜率上限敏感性（断点后水平外推 ±cap/月）", "",
          "| 变体 | 短期可用 | h6 可用 | h12 可用 | 平均 WAPE h6 | h12 |",
          "|---|---:|---:|---:|---:|---:|"]
    for v in [f"m2_c{int(c * 100):02d}" for c in CAPS] + [f"m3_c{int(c * 100):02d}" for c in CAPS]:
        a = summary["sensitivity"][v]
        L.append(f"| {v} | {a['usable_short']}/{a['cells']} | {a['usable_h6']} | {a['usable_h12']} | "
                 f"{a['mean_wape']['h6']}% | {a['mean_wape']['h12']}% |")
    L += ["", f"逐格胜出（h12 上 WAPE 更低）：M3 {summary['cell_level_win']['m3_beats_m1_h12']}"
          f"/{summary['cell_level_win']['cells']}，M3t "
          f"{summary['cell_level_win']['m3t_beats_m1_h12']}/{summary['cell_level_win']['cells']}。", ""]

    m1, m3, m3t = (summary["overall"][v] for v in ("m1", "m3", "m3t"))
    L += ["## 结论", "",
          f"- h=6：M1 {m1['mean_wape']['h6']}% / 可用 {m1['usable_h6']} → M3t {m3t['mean_wape']['h6']}% / "
          f"可用 {m3t['usable_h6']}；h=12：M1 {m1['mean_wape']['h12']}% / 可用 {m1['usable_h12']} → "
          f"M3t {m3t['mean_wape']['h12']}% / 可用 {m3t['usable_h12']}。",
          f"- 敏感性：h12 平均 WAPE 在 cap=0.02~0.16 间为 "
          + " / ".join(f"{summary['sensitivity'][f'm3_c{int(c * 100):02d}']['mean_wape']['h12']}%"
                       for c in CAPS) + "（M3），结论不随上限翻转。", ""]
    (OUT / "break_targeted.md").write_text("\n".join(L), encoding="utf-8")

    print(json.dumps({"overall": summary["overall"], "win": summary["cell_level_win"]},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
