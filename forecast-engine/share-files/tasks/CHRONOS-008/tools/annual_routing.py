# -*- coding: utf-8 -*-
"""CHRONOS-008 T012：年度加总评估（同一路由，只出数字，不改生产）。

口径：
- 数据 3.146 `public.forecast_province_powertrain_monthly`（58 个月，31 省 × 5 类）。
- 滚动起点与 T008/T010 一致：i=12..n-13（能凑满 12 个月实际值的 34 个起点）。
- 路由与生产接线一致：ice 全份额；bev/hev 全绝对；phev h<=6 份额、h=12 绝对；
  erev h<=6 份额、h=12 绝对。窗口默认 58 个月，ice@h12 与小省@h12 用 24 个月
  （小省 = 起点近 12 月四类合计占全国 < 2%）。
- 回测锚（与生产不同之处，仅此一处）：生产用全国 M2 预测；回测无逐起点全国预测，
  沿用 T008 的全国/省总量季节 naive（nat[j-12]、T[j-12]）。
- 逐省逐月按五类归位到省总量 T[j-12]；五类互斥（插混不含增程、增程独立，口径 five_class_v1）。
- 判据沿用既有门槛：年度按 h=12 一档（有效样本 >=6、近 24 月月均 >=300、WAPE <=50%）。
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
    CATS, LABEL, MIN_MONTHLY, MIN_SAMPLE, OVERLAP, WAPE_LIMIT,
    connect, load_frame, share_forecast,
)

OUT = TASK_DIR / "outputs"
HISTORY_MONTHS = 58
SHORT_WINDOW = 24
SMALL_SHARE = 0.02
ANNUAL_WAPE_LIMIT = WAPE_LIMIT[12]
ANNUAL_MIN_SAMPLE = MIN_SAMPLE[12]


def route_of(pt, h):
    if pt in ("bev", "hev"):
        return "abs"
    if pt == "ice":
        return "share"
    if pt == "phev":
        return "share" if h <= 6 else "abs"
    if pt == "erev":
        return "share" if h <= 6 else "abs"
    raise ValueError(pt)


def window_of(pt, h, small):
    if h == 12 and (pt == "ice" or small):
        return SHORT_WINDOW
    return HISTORY_MONTHS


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

    origins = list(range(12, n - 12))
    # (pt, prov) -> [annual_err, annual_actual, month_h12_err, month_h12_actual, n_eff]
    acc = {(pt, p): [0.0, 0.0, 0.0, 0.0, 0] for pt in CATS for p in provinces}
    small_at = {}

    for prov in provinces:
        T = total[prov]
        for i in origins:
            recent = sum(total[prov][i - 11:i + 1])
            national = sum(sum(total[p][i - 11:i + 1]) for p in provinces)
            small = (recent / national) < SMALL_SHARE if national > 0 else False
            small_at.setdefault(prov, [0, 0])
            small_at[prov][0] += 1 if small else 0
            small_at[prov][1] += 1
            annual_pred = {pt: 0.0 for pt in CATS}
            annual_act = {pt: 0.0 for pt in CATS}
            for h in range(1, 13):
                j = i + h
                pred = {}
                for pt in CATS:
                    w = window_of(pt, h, small)
                    lo = max(0, i - w + 1)
                    if route_of(pt, h) == "share":
                        den = sum(share_forecast(wide[p2][prov], T, lo, i, j) for p2 in OVERLAP)
                        s = (share_forecast(wide[pt][prov], T, lo, i, j) / den
                             if den > 0 else 0.0) if pt in OVERLAP else \
                            share_forecast(wide[pt][prov], T, lo, i, j)
                        pred[pt] = s * T[j - 12]
                    else:
                        base = statistics.mean(nat[pt][lo:i + 1])
                        s = (statistics.mean(wide[pt][prov][lo:i + 1]) / base
                             if base > 0 else 0.0)
                        pred[pt] = s * nat[pt][j - 12]
                whole = sum(pred[pt] for pt in OVERLAP)
                factor = T[j - 12] / whole if whole > 0 else 1.0
                for pt in OVERLAP:
                    pred[pt] *= factor
                for pt in CATS:
                    annual_pred[pt] += pred[pt]
                    annual_act[pt] += wide[pt][prov][j]
                    if h == 12 and wide[pt][prov][j] > 0:
                        acc[(pt, prov)][2] += abs(pred[pt] - wide[pt][prov][j])
                        acc[(pt, prov)][3] += wide[pt][prov][j]
            for pt in CATS:
                if annual_act[pt] > 0:
                    acc[(pt, prov)][0] += abs(annual_pred[pt] - annual_act[pt])
                    acc[(pt, prov)][1] += annual_act[pt]
                    acc[(pt, prov)][4] += 1

    cells = []
    for pt in CATS:
        for prov in provinces:
            y = wide[pt][prov]
            avg24 = float(statistics.mean(y[-24:]))
            err_a, act_a, err_m, act_m, ne = acc[(pt, prov)]
            annual = round(100 * err_a / act_a, 2) if act_a > 0 else None
            monthly = round(100 * err_m / act_m, 2) if act_m > 0 else None
            cell = dict(
                powertrain=LABEL[pt], pt=pt, province=prov,
                avg_monthly_24m=round(avg24, 1),
                sample_short=bool(avg24 < MIN_MONTHLY),
                n_eff=ne,
                wape_annual=annual,
                wape_month_h12=monthly,
                delta_pp=(round(annual - monthly, 2)
                          if annual is not None and monthly is not None else None),
            )
            cell["usable_annual"] = bool(
                ne >= ANNUAL_MIN_SAMPLE and not cell["sample_short"]
                and annual is not None and annual <= ANNUAL_WAPE_LIMIT)
            cell["usable_month_h12"] = bool(
                ne >= ANNUAL_MIN_SAMPLE and not cell["sample_short"]
                and monthly is not None and monthly <= ANNUAL_WAPE_LIMIT)
            cells.append(cell)

    main_cells = [c for c in cells if not c["sample_short"]]

    def agg(group):
        vals_a = [c["wape_annual"] for c in group if c["wape_annual"] is not None]
        vals_m = [c["wape_month_h12"] for c in group if c["wape_month_h12"] is not None]
        deltas = [c["delta_pp"] for c in group if c["delta_pp"] is not None]
        return dict(
            cells=len(group),
            usable_annual=sum(1 for c in group if c["usable_annual"]),
            usable_month_h12=sum(1 for c in group if c["usable_month_h12"]),
            mean_wape_annual=round(statistics.mean(vals_a), 2) if vals_a else None,
            mean_wape_month_h12=round(statistics.mean(vals_m), 2) if vals_m else None,
            mean_delta_pp=round(statistics.mean(deltas), 2) if deltas else None,
            worsened_gt5pp=sum(1 for d in deltas if d > 5),
            improved_gt5pp=sum(1 for d in deltas if d < -5),
        )

    summary = dict(
        caliber="five_class_v1",
        caliber_note="插混不含增程、增程独立；五类互斥；拆分前后不可直接比较",
        data_source="public.forecast_province_powertrain_monthly（3.146 vectordb）",
        window=[months[0], months[-1]], months=n, cells=len(cells),
        cells_main=len(main_cells),
        origins=[months[origins[0]], months[origins[-1]]], origin_count=len(origins),
        route={
            "ice": "share 全部", "bev": "abs 全部", "hev": "abs 全部",
            "phev": "share h<=6 / abs h=12", "erev": "share h<=6 / abs h=12",
        },
        window_rule={"default": HISTORY_MONTHS, "short": SHORT_WINDOW,
                     "short_applies": "ice@h12 与小省@h12",
                     "small_province_threshold": SMALL_SHARE,
                     "small_province_rule": "起点近 12 月四类合计占全国 <2%；此处列过半起点为小省的省",
                     "small_provinces": sorted(p for p, (c, t) in small_at.items()
                                               if t and c * 2 > t)},
        anchor="回测沿用 T008 季节 naive（nat[j-12]、T[j-12]）；生产用全国 M2 预测",
        criteria={"source": "沿用 h=12 一档",
                  "min_sample": ANNUAL_MIN_SAMPLE, "min_monthly": MIN_MONTHLY,
                  "wape_limit": ANNUAL_WAPE_LIMIT},
        totals=agg(main_cells),
        by_powertrain={LABEL[pt]: agg([c for c in cells
                                       if c["pt"] == pt and not c["sample_short"]])
                       for pt in CATS},
        sample_short_cells=[dict(powertrain=c["powertrain"], province=c["province"],
                                 avg_monthly_24m=c["avg_monthly_24m"])
                            for c in cells if c["sample_short"]],
    )
    (OUT / "annual_routing_five_class_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    columns = ["powertrain", "pt", "province", "avg_monthly_24m", "sample_short",
               "n_eff", "wape_annual", "wape_month_h12", "delta_pp",
               "usable_annual", "usable_month_h12"]
    with (OUT / "annual_routing_five_class.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(cells)

    t = summary["totals"]
    L = ["# 年度加总评估（CHRONOS-008 T012，同一路由，五类口径 five_class_v1）", "",
         f"数据 {months[0]}~{months[-1]}（{n} 个月），{len(provinces)} 省 × 5 类 = "
         f"{len(cells)} 格；滚动起点 {summary['origins'][0]}~{summary['origins'][-1]}"
         f"（{len(origins)} 个，能凑满 12 个月实际值）。", "",
         "年度 = 12 个月预测加总 vs 12 个月实际加总；逐月对照 = 同一路由的 h=12 单月 WAPE。",
         "判据沿用既有门槛：年度按 h=12 一档（有效样本 >=6、近 24 月月均 >=300、WAPE <=50%）。",
         "插混不含增程、增程独立；拆分前后数字不可直接比较。", "",
         "## 总体（非样本不足格）", "",
         "| 指标 | 年度加总 | 逐月 h=12 |", "|---|---:|---:|",
         f"| 可用格数 | {t['usable_annual']}/{t['cells']} | {t['usable_month_h12']}/{t['cells']} |",
         f"| 平均 WAPE | {t['mean_wape_annual']}% | {t['mean_wape_month_h12']}% |",
         f"| 平均变化 | {t['mean_delta_pp']}pp | — |",
         f"| 恶化 >5pp / 改善 >5pp | {t['worsened_gt5pp']} / {t['improved_gt5pp']} | — |",
         "", "## 分动力", "",
         "| 动力 | 格数 | 年度可用 | 逐月 h12 可用 | 年度 WAPE | 逐月 WAPE | Δ |",
         "|---|---:|---:|---:|---:|---:|---:|"]
    for pt in CATS:
        b = summary["by_powertrain"][LABEL[pt]]
        L.append(f"| {LABEL[pt]} | {b['cells']} | {b['usable_annual']}/{b['cells']} | "
                 f"{b['usable_month_h12']}/{b['cells']} | {b['mean_wape_annual']}% | "
                 f"{b['mean_wape_month_h12']}% | {b['mean_delta_pp']}pp |")
    L += ["", "## 样本不足格（近 24 月月均 < 300，单列不进总体）", ""]
    if summary["sample_short_cells"]:
        for c in summary["sample_short_cells"]:
            L.append(f"- {c['powertrain']} · {c['province']}：近 24 月月均 {c['avg_monthly_24m']}")
    else:
        L.append("- 无")
    L += ["", "## 说明", "",
          "- 回测锚与生产不同：回测无逐起点全国 M2 预测，沿用 T008 的 nat[j-12] / T[j-12] 季节 naive；",
          "- 五类互斥：插混不含增程、增程独立，均参与五类归一化（five_class_v1）；",
          "- 路由与窗口同生产：ice 全份额、bev/hev 全绝对、phev h<=6 份额 h=12 绝对、",
          "  erev h<=6 份额 h=12 绝对；窗口默认 58 个月，ice@h12 与小省@h12 用 24 个月。", ""]
    (OUT / "annual_routing_five_class.md").write_text("\n".join(L), encoding="utf-8")

    print(json.dumps({"totals": t, "by_powertrain": summary["by_powertrain"]},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
