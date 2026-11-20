# -*- coding: utf-8 -*-
"""CHRONOS-008 T008：分周期组合记分卡（h≤3 份额化 + h≥6 绝对量）。只读，不改生产。

协议与 T007 完全一致（同数据、同滚动起点、同判据），只把两组预测按视界拼起来：
- 绝对量（M0）：省近 12 月份额 × 全国同动力季节 naive（T007 的 m0）
- 份额化（M1）：省总量季节 naive × logit S 曲线份额（T007 的 m1）
- 组合（H）：h ≤ cut 用份额化，h > cut 用绝对量；默认 cut=3（即 h=1/3 份额、h≥6 绝对）。

除默认组合外，对每种动力扫描 6 种路由（全绝对 / cut=1 / 3 / 6 / 12=全份额），
用「短期可用 → 全年可用 → 平均 WAPE」排序给出数字依据，不凭感觉。

判据沿用 v2/T007，未调整；近 24 月月均 <300 的格单列，不进总体结论。
年度（12 个月加总）不在本记分卡范围内：它需要先定年度口径（CHRONOS-006）再评估。
"""
from __future__ import annotations

import csv
import json
import statistics
import sys
from pathlib import Path

TASK_DIR = Path(__file__).resolve().parents[1]
TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

from province_powertrain_share_break import (  # noqa: E402
    CATS, HORIZONS, LABEL, MIN_MONTHLY, MIN_SAMPLE, OVERLAP, WAPE_LIMIT,
    connect, load_frame, share_forecast,
)

OUT = TASK_DIR / "outputs"
POLICIES = [("all_abs", 0), ("cut1", 1), ("cut3", 3), ("cut6", 6), ("all_share", 99)]
POLICY_DESC = {"all_abs": "全部绝对量", "cut1": "h=1 份额", "cut3": "h≤3 份额",
               "cut6": "h≤6 份额", "all_share": "全部份额"}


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

    # 累积：(pt, prov) -> {h: [abs_m0, abs_m1, act, n_eff]}
    acc = {(pt, p): {h: [0.0, 0.0, 0.0, 0] for h in HORIZONS} for pt in CATS for p in provinces}
    for prov in provinces:
        T = total[prov]
        for i in range(12, n):
            for h in HORIZONS:
                j = i + h
                if j >= n:
                    continue
                lo = max(0, i - 23)
                raws = {pt: share_forecast(wide[pt][prov], T, lo, i, j) for pt in CATS}
                den = sum(raws[p] for p in OVERLAP)
                if den <= 0:
                    continue
                norm = {p: raws[p] / den for p in OVERLAP}
                for pt in CATS:
                    actual = wide[pt][prov][j]
                    if actual <= 0:
                        continue
                    base = statistics.mean(nat[pt][i - 11:i + 1])
                    share0 = (statistics.mean(wide[pt][prov][i - 11:i + 1]) / base) if base > 0 else 0.0
                    slot = acc[(pt, prov)][h]
                    slot[0] += abs(share0 * nat[pt][j - 12] - actual)
                    slot[1] += abs(norm[pt] * T[j - 12] - actual)
                    slot[2] += actual
                    slot[3] += 1

    cells = []
    for pt in CATS:
        for prov in provinces:
            y = wide[pt][prov]
            avg24 = float(statistics.mean(y[-24:]))
            cell = dict(powertrain=pt, province=prov, avg_monthly_24m=round(avg24, 1),
                        sample_short=bool(avg24 < MIN_MONTHLY))
            for h in HORIZONS:
                a0, a1, act, ne = acc[(pt, prov)][h]
                cell[f"n_eff_h{h}"] = ne
                cell[f"wape_abs_h{h}"] = round(100 * a0 / act, 2) if act > 0 else None
                cell[f"wape_share_h{h}"] = round(100 * a1 / act, 2) if act > 0 else None
                cell[f"wape_hy_h{h}"] = (cell[f"wape_share_h{h}"] if h <= 3
                                         else cell[f"wape_abs_h{h}"])
            cells.append(cell)

    def usable_of(cell, kind, h):
        w = cell[f"wape_{kind}_h{h}"]
        ok = cell["n_eff_h%d" % h] >= MIN_SAMPLE[h] and not cell["sample_short"]
        return bool(ok and w is not None and w <= WAPE_LIMIT[h]), ok

    for cell in cells:
        for kind in ("abs", "share", "hy"):
            flags = {h: usable_of(cell, kind, h)[0] for h in HORIZONS}
            for h in HORIZONS:
                cell[f"usable_{kind}_h{h}"] = flags[h]
            cell[f"usable_short_{kind}"] = bool(flags[1] and flags[3])
            cell[f"usable_year_{kind}"] = bool(all(flags.values()))

    main_cells = [c for c in cells if not c["sample_short"]]

    def agg(group):
        out = {}
        for kind in ("abs", "share", "hy"):
            out[kind] = dict(
                cells=len(group),
                usable_short=sum(1 for c in group if c[f"usable_short_{kind}"]),
                usable_year=sum(1 for c in group if c[f"usable_year_{kind}"]),
                **{f"usable_h{h}": sum(1 for c in group if c[f"usable_{kind}_h{h}"]) for h in HORIZONS},
                mean_wape={f"h{h}": round(statistics.mean(
                    c[f"wape_{kind}_h{h}"] for c in group if c[f"wape_{kind}_h{h}"] is not None), 2)
                    for h in HORIZONS},
            )
        return out

    totals = agg(main_cells)
    by_pt = {LABEL[pt]: agg([c for c in cells if c["powertrain"] == pt and not c["sample_short"]])
             for pt in CATS}

    # 路由扫描：每种动力、每种 cut 的可用格数与平均 WAPE
    routing = {}
    for pt in CATS:
        group = [c for c in cells if c["powertrain"] == pt and not c["sample_short"]]
        routing[LABEL[pt]] = {}
        for name, cut in POLICIES:
            flags = {}
            wape_sum = {h: 0.0 for h in HORIZONS}
            cnt = {h: 0 for h in HORIZONS}
            for c in group:
                flags[c["province"]] = {}
                for h in HORIZONS:
                    wv = c[f"wape_share_h{h}"] if h <= cut else c[f"wape_abs_h{h}"]
                    ok = (c["n_eff_h%d" % h] >= MIN_SAMPLE[h] and wv is not None
                          and wv <= WAPE_LIMIT[h])
                    flags[c["province"]][h] = ok
                    if wv is not None:
                        wape_sum[h] += wv
                        cnt[h] += 1
            routing[LABEL[pt]][name] = dict(
                cut=cut,
                usable_short=sum(1 for p in flags if flags[p][1] and flags[p][3]),
                **{f"usable_h{h}": sum(1 for p in flags if flags[p][h]) for h in HORIZONS},
                mean_wape={f"h{h}": round(wape_sum[h] / cnt[h], 2) if cnt[h] else None
                           for h in HORIZONS},
            )

    def rank(policy):
        return (policy["usable_short"], policy["usable_h12"], policy["usable_h6"],
                -(policy["mean_wape"]["h12"] or 999), -(policy["mean_wape"]["h1"] or 999))

    recommended = {name: max(v.items(), key=lambda kv: rank(kv[1]))[0] for name, v in routing.items()}
    rec_total = {
        "usable_short": sum(routing[name][r]["usable_short"] for name, r in recommended.items()),
        **{f"usable_h{h}": sum(routing[name][r][f"usable_h{h}"]
                               for name, r in recommended.items()) for h in HORIZONS},
    }

    columns = (["powertrain", "province", "avg_monthly_24m", "sample_short"]
               + [f"n_eff_h{h}" for h in HORIZONS]
               + [f"wape_{k}_h{h}" for k in ("abs", "share", "hy") for h in HORIZONS]
               + [f"usable_{k}_h{h}" for k in ("abs", "share", "hy") for h in HORIZONS]
               + [f"usable_short_{k}" for k in ("abs", "share", "hy")]
               + [f"usable_year_{k}" for k in ("abs", "share", "hy")])
    with (OUT / "hybrid_scorecard_five_class.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(cells)

    summary = dict(
        caliber="five_class_v1",
        caliber_note="插混不含增程、增程独立；五类合计=省总量；拆分前后不可直接比较",
        data_source="public.forecast_province_powertrain_monthly（3.146 vectordb）",
        window=[months[0], months[-1]], months=n, cells=len(cells),
        cells_main=len(main_cells),
        sample_short_cells=[dict(powertrain=LABEL[c["powertrain"]], province=c["province"],
                                 avg_monthly_24m=c["avg_monthly_24m"])
                            for c in cells if c["sample_short"]],
        criteria=dict(min_sample=MIN_SAMPLE, min_monthly=MIN_MONTHLY, wape_limit=WAPE_LIMIT),
        default_rule="h<=3 份额化，h>=6 绝对量（cut=3）",
        totals=totals, by_powertrain=by_pt, routing=routing, recommended_route=recommended,
        recommended_total=rec_total,
        annual_note="年度（12 个月加总）需要先定年度口径（CHRONOS-006），本表只覆盖 h=1..12",
    )
    (OUT / "hybrid_summary_five_class.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    L = ["# 分周期组合记分卡（CHRONOS-008 T008，五类口径 five_class_v1）", "",
         f"数据 {months[0]}~{months[-1]}（{n} 个月），{len(provinces)} 省 × 5 类（插混不含增程、增程独立）。"
         "协议、滚动起点、判据与 T007 完全一致；近 24 月月均 <300 的格单列。"
         "拆分前后数字不可直接比较。", "",
         f"## 三种口径总体（{len(main_cells)} 格）", "",
         "| 口径 | 短期可用 | 全年可用 | h1 | h3 | h6 | h12 | 平均 WAPE h1 | h3 | h6 | h12 |",
         "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    name_map = {"abs": "绝对量(M0)", "share": "份额化(M1)", "hy": "组合(h≤3 份额 + h≥6 绝对)"}
    for kind in ("abs", "share", "hy"):
        t = totals[kind]
        L.append(f"| {name_map[kind]} | {t['usable_short']}/{t['cells']} | {t['usable_year']}/{t['cells']} | "
                 f"{t['usable_h1']} | {t['usable_h3']} | {t['usable_h6']} | {t['usable_h12']} | "
                 f"{t['mean_wape']['h1']}% | {t['mean_wape']['h3']}% | {t['mean_wape']['h6']}% | "
                 f"{t['mean_wape']['h12']}% |")
    L += ["", "## 分动力：h=1 / h=12 上份额是否真的「救短不救长」", "",
          "| 动力 | 口径 | h1 可用 | h1 WAPE | h12 可用 | h12 WAPE |", "|---|---|---:|---:|---:|---:|"]
    for pt in CATS:
        for kind in ("abs", "share"):
            b = by_pt[LABEL[pt]][kind]
            L.append(f"| {LABEL[pt]} | {name_map[kind]} | {b['usable_h1']}/{b['cells']} | "
                     f"{b['mean_wape']['h1']}% | {b['usable_h12']}/{b['cells']} | "
                     f"{b['mean_wape']['h12']}% |")
    L += ["", "## 路由扫描（每种动力的 cut：h≤cut 用份额、h>cut 用绝对量）", "",
          "| 动力 | 路由 | 短期可用 | h1 | h3 | h6 | h12 | 平均 WAPE h1 | h3 | h6 | h12 |",
          "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for pt in CATS:
        for name, _ in POLICIES:
            r = routing[LABEL[pt]][name]
            L.append(f"| {LABEL[pt]} | {POLICY_DESC[name]} | {r['usable_short']} | {r['usable_h1']} | "
                     f"{r['usable_h3']} | {r['usable_h6']} | {r['usable_h12']} | "
                     f"{r['mean_wape']['h1']}% | {r['mean_wape']['h3']}% | "
                     f"{r['mean_wape']['h6']}% | {r['mean_wape']['h12']}% |")
    L += ["", "## 建议路由（按 短期可用 → h12 可用 → h6 可用 → 平均 WAPE 排序）", ""]
    for pt in CATS:
        best = recommended[LABEL[pt]]
        r = routing[LABEL[pt]][best]
        L.append(f"- **{LABEL[pt]}**：{POLICY_DESC[best]}；"
                 f"短期可用 {r['usable_short']}/{by_pt[LABEL[pt]]['abs']['cells']}，"
                 f"h6 可用 {r['usable_h6']}，h12 可用 {r['usable_h12']}，"
                 f"平均 WAPE h1 {r['mean_wape']['h1']}% / h12 {r['mean_wape']['h12']}%。")
    L += ["", "## 结论", "",
          f"- 统一混搭（h≤3 份额、h≥6 绝对）：短期可用 **{totals['hy']['usable_short']}/{len(main_cells)}**、"
          f"全年可用 **{totals['hy']['usable_year']}/{len(main_cells)}**；对比单用绝对量 "
          f"{totals['abs']['usable_short']}/{totals['abs']['usable_year']}、单用份额 "
          f"{totals['share']['usable_short']}/{totals['share']['usable_year']}。"
          "五类口径下插混与增程各自独立，不再有重叠相加。",
          f"- 按动力分别路由（上表）合计：短期可用 {rec_total['usable_short']}、"
          f"h1 {rec_total['usable_h1']}、h3 {rec_total['usable_h3']}、h6 {rec_total['usable_h6']}、"
          f"h12 {rec_total['usable_h12']}。",
          f"- 混搭相对单用份额：h1 保持 {totals['hy']['usable_h1']}（份额 {totals['share']['usable_h1']}），"
          f"h12 从 {totals['share']['usable_h12']} 回到 {totals['hy']['usable_h12']}"
          f"（绝对量 {totals['abs']['usable_h12']}），WAPE12 "
          f"{totals['share']['mean_wape']['h12']}% → {totals['hy']['mean_wape']['h12']}%。",
          "- 年度口径不在本表：需要先定 CHRONOS-006 的年度定义再评估。", ""]
    (OUT / "hybrid_scorecard_five_class.md").write_text("\n".join(L), encoding="utf-8")

    print(json.dumps({"totals": totals, "recommended": recommended}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
