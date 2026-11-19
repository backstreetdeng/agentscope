# -*- coding: utf-8 -*-
"""CHRONOS-008 T013：h=12 水平锚增长校正（只出数字，不改生产，不接开关）。

选这条思路的原因（不是调参）：
- T012 的年度误差集中在「水平漂移」：现有多数格子的 h=12 锚点仍是 nat[j-12] /
  T[j-12]（去年同月），等于默认未来 12 个月全国水平零增长；而 2022-2026 各动力
  全国同比差异很大（插混高增、燃油下滑）。
- 因此不改模型结构，只把锚点前移：pred *= 全国该动力（份额类用全国总量）
  滚动 12 个月同比 g = sum(近12月)/sum(再前12月)，并给阻尼 0.5 版本与
  「每格最优标量」上界（oracle，仅说明可改进空间，不是方法）。

协议：
- 数据、起点、判据与 T007/T008/T012 一致：58 个月、i=12..45（34 个起点）、
  h=12、WAPE 池化（Σ|err|/Σact，只统计实际值 >0 的点）。
- 判据沿用 h=12 一档：有效样本 >=6、近 24 月月均 >=300、WAPE <=50%，不调整。
- 路由与窗口同 T011：ice 份额（24 月窗口）、bev/hev/phev/erev 绝对量（默认 58 月，
  小省 24 月）。**唯一与 T012 不同**：本实验不做省总量归位，保持 T007/T008 的
  逐格独立评估口径，便于与历史记分卡对照。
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
H = 12
HISTORY_MONTHS = 58
SHORT_WINDOW = 24
SMALL_SHARE = 0.02
G_CLAMP = (0.5, 1.8)
WAPE_LIMIT_H12 = WAPE_LIMIT[H]
MIN_SAMPLE_H12 = MIN_SAMPLE[H]


def route_of(pt):
    """h=12 固定路由：只有燃油走份额，其余走绝对量。"""
    return "share" if pt == "ice" else "abs"


def base_pred(pt, prov, T, i, j, small, wide, nat):
    window = SHORT_WINDOW if (pt == "ice" or small) else HISTORY_MONTHS
    lo = max(0, i - window + 1)
    if route_of(pt) == "share":
        den = sum(share_forecast(wide[p2][prov], T, lo, i, j) for p2 in OVERLAP)
        s = share_forecast(wide[pt][prov], T, lo, i, j) / den if den > 0 else 0.0
        return s * T[j - 12]
    base = statistics.mean(nat[pt][lo:i + 1])
    s = statistics.mean(wide[pt][prov][lo:i + 1]) / base if base > 0 else 0.0
    return s * nat[pt][j - 12]


def growth(series, i):
    cur = sum(series[i - 11:i + 1])
    prev = sum(series[i - 23:i - 11])
    if prev <= 0 or cur <= 0:
        return 1.0
    return min(max(cur / prev, G_CLAMP[0]), G_CLAMP[1])


def weighted_median_k(pairs):
    """min_k Σ|k*p - a| 的最优 k（按 p 加权的 r=a/p 加权中位数）。"""
    if not pairs:
        return 1.0
    ratios = sorted(((a / p, p) for p, a in pairs if p > 0), key=lambda t: t[0])
    total = sum(w for _, w in ratios)
    acc = 0.0
    for r, w in ratios:
        acc += w
        if acc * 2 >= total:
            return r
    return ratios[-1][0]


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
    total = {p: [sum(wide[pt][p][idx] for pt in OVERLAP) for idx in range(n)]
             for p in provinces}
    nat_total = [sum(total[p][idx] for p in provinces) for idx in range(n)]

    origins = list(range(12, n - H))  # 34 个（i=12..45，j=i+12<=n-1）
    # (pt, prov) -> 累计 [base_err, base_act, g1_err, g05_err, n_eff]
    acc = {(pt, p): [0.0, 0.0, 0.0, 0.0, 0] for pt in CATS for p in provinces}
    pairs = {(pt, p): [] for pt in CATS for p in provinces}
    # 全国层偏置参照：各动力 h=12 全国合计
    nat_bias = {pt: [0.0, 0.0] for pt in CATS}

    for prov in provinces:
        T = total[prov]
        for i in origins:
            j = i + H
            recent = sum(T[i - 11:i + 1])
            national = sum(nat_total[i - 11:i + 1])
            small = (recent / national) < SMALL_SHARE if national > 0 else False
            for pt in CATS:
                pred = base_pred(pt, prov, T, i, j, small, wide, nat)
                actual = wide[pt][prov][j]
                if actual <= 0:
                    continue
                g_pt = growth(nat_total if pt == "ice" else nat[pt], i)
                slot = acc[(pt, prov)]
                slot[0] += abs(pred - actual)
                slot[1] += actual
                slot[2] += abs(pred * (1.0 + 0.5 * (g_pt - 1.0)) - actual)
                slot[3] += abs(pred * g_pt - actual)
                slot[4] += 1
                pairs[(pt, prov)].append((pred, actual))
                nat_bias[pt][0] += pred * g_pt - actual
                nat_bias[pt][1] += actual

    cells = []
    for pt in CATS:
        for prov in provinces:
            y = wide[pt][prov]
            avg24 = float(statistics.mean(y[-24:]))
            e0, act, e05, e1, ne = acc[(pt, prov)]
            cell = dict(
                powertrain=LABEL[pt], pt=pt, province=prov,
                avg_monthly_24m=round(avg24, 1),
                sample_short=bool(avg24 < MIN_MONTHLY),
                n_eff=ne,
                wape_base=round(100 * e0 / act, 2) if act > 0 else None,
                wape_g1=round(100 * e1 / act, 2) if act > 0 else None,
                wape_g05=round(100 * e05 / act, 2) if act > 0 else None,
            )
            k = weighted_median_k(pairs[(pt, prov)])
            orc_err = orc_act = 0.0
            for p, a in pairs[(pt, prov)]:
                orc_err += abs(k * p - a)
                orc_act += a
            cell["best_k"] = round(k, 4)
            cell["wape_oracle"] = round(100 * orc_err / orc_act, 2) if orc_act > 0 else None
            cell["delta_g1"] = (round(cell["wape_g1"] - cell["wape_base"], 2)
                                if cell["wape_g1"] is not None else None)
            cell["delta_g05"] = (round(cell["wape_g05"] - cell["wape_base"], 2)
                                 if cell["wape_g05"] is not None else None)
            for kind in ("base", "g1", "g05", "oracle"):
                wv = cell[f"wape_{kind}"]
                cell[f"usable_{kind}"] = bool(
                    ne >= MIN_SAMPLE_H12 and not cell["sample_short"]
                    and wv is not None and wv <= WAPE_LIMIT_H12)
            cells.append(cell)

    main_cells = [c for c in cells if not c["sample_short"]]

    def agg(group):
        out = dict(cells=len(group))
        for kind in ("base", "g1", "g05", "oracle"):
            vals = [c[f"wape_{kind}"] for c in group if c[f"wape_{kind}"] is not None]
            out[f"usable_{kind}"] = sum(1 for c in group if c[f"usable_{kind}"])
            out[f"mean_wape_{kind}"] = round(statistics.mean(vals), 2) if vals else None
        d1 = [c["delta_g1"] for c in group if c["delta_g1"] is not None]
        d05 = [c["delta_g05"] for c in group if c["delta_g05"] is not None]
        out["improved_g1_gt5"] = sum(1 for d in d1 if d < -5)
        out["worsened_g1_gt5"] = sum(1 for d in d1 if d > 5)
        out["improved_g05_gt5"] = sum(1 for d in d05 if d < -5)
        out["worsened_g05_gt5"] = sum(1 for d in d05 if d > 5)
        return out

    summary = dict(
        data_source="public.forecast_province_powertrain_monthly（3.146 vectordb）",
        window=[months[0], months[-1]], months=n,
        origins=[months[origins[0]], months[origins[-1]]], origin_count=len(origins),
        protocol="h=12；路由与窗口同 T011；不做省总量归位（与 T012 的唯一差别）",
        idea="把 h=12 锚点前移：pred ×= 全国滚动 12 个月同比 g（ice 用全国总量，其余用同动力）；"
             "g1 不阻尼、g05 阻尼 0.5、oracle 为每格最优标量（上界，不是方法）",
        growth_clamp=list(G_CLAMP),
        criteria={"min_sample": MIN_SAMPLE_H12, "min_monthly": MIN_MONTHLY,
                  "wape_limit": WAPE_LIMIT_H12},
        totals=agg(main_cells),
        by_powertrain={LABEL[pt]: agg([c for c in cells
                                       if c["pt"] == pt and not c["sample_short"]])
                       for pt in CATS},
        national_bias_h12={LABEL[pt]: round(100 * nat_bias[pt][0] / nat_bias[pt][1], 2)
                           for pt in CATS if nat_bias[pt][1] > 0},
        sample_short_cells=[dict(powertrain=c["powertrain"], province=c["province"],
                                 avg_monthly_24m=c["avg_monthly_24m"])
                            for c in cells if c["sample_short"]],
    )
    (OUT / "h12_growth_anchor_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    columns = ["powertrain", "pt", "province", "avg_monthly_24m", "sample_short", "n_eff",
               "wape_base", "wape_g1", "wape_g05", "wape_oracle", "best_k",
               "delta_g1", "delta_g05",
               "usable_base", "usable_g1", "usable_g05", "usable_oracle"]
    with (OUT / "h12_growth_anchor.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(cells)

    t = summary["totals"]
    L = ["# h=12 水平锚增长校正（CHRONOS-008 T013，只出数字）", "",
         f"数据 {months[0]}~{months[-1]}（{n} 个月），{len(provinces)} 省 × 5 类；"
         f"起点 {summary['origins'][0]}~{summary['origins'][-1]}（{len(origins)} 个）。", "",
         "思路：现有 h=12 锚点（nat[j-12] / T[j-12]）默认全国水平零增长；改为乘以全国滚动",
         "12 个月同比 g（ice 用全国总量，其余用同动力），并给阻尼 0.5 版与每格最优标量上界。", "",
         "判据沿用 h=12 一档（样本 >=6、近 24 月月均 >=300、WAPE <=50%），未调整。", "",
         "## 总体（非样本不足格）", "",
         "| 口径 | 可用格数 | 平均 WAPE |", "|---|---:|---:|"]
    names = {"base": "基线（同路由，无校正）", "g1": "g 不阻尼",
             "g05": "g 阻尼 0.5", "oracle": "每格最优标量（上界，非方法）"}
    for kind in ("base", "g1", "g05", "oracle"):
        L.append(f"| {names[kind]} | {t[f'usable_{kind}']}/{t['cells']} | "
                 f"{t[f'mean_wape_{kind}']}% |")
    L += ["", f"改善 >5pp：g1 {t['improved_g1_gt5']} 格、g05 {t['improved_g05_gt5']} 格；"
              f"恶化 >5pp：g1 {t['worsened_g1_gt5']} 格、g05 {t['worsened_g05_gt5']} 格。", "",
          "## 分动力", "",
          "| 动力 | 格数 | 基线可用 | g1 可用 | g05 可用 | 基线 WAPE | g1 WAPE | g05 WAPE | 上界 WAPE |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for pt in CATS:
        b = summary["by_powertrain"][LABEL[pt]]
        L.append(f"| {LABEL[pt]} | {b['cells']} | {b['usable_base']}/{b['cells']} | "
                 f"{b['usable_g1']}/{b['cells']} | {b['usable_g05']}/{b['cells']} | "
                 f"{b['mean_wape_base']}% | {b['mean_wape_g1']}% | {b['mean_wape_g05']}% | "
                 f"{b['mean_wape_oracle']}% |")
    L += ["", "## 标量诊断（每格最优 k，判断是否存在共同的水平偏差）", ""]
    ks = sorted(c["best_k"] for c in main_cells)
    near = sum(1 for k in ks if 0.85 <= k <= 1.15)
    L.append(f"- 全部 {len(ks)} 格：中位数 {round(statistics.median(ks), 3)}，"
             f"p10 {ks[len(ks) // 10]}，p90 {ks[9 * len(ks) // 10]}，"
             f"k∈[0.85,1.15] 共 {near} 格")
    L.append("- 分动力中位数：" + "；".join(
        f"{LABEL[pt]} {round(statistics.median([c['best_k'] for c in main_cells if c['pt'] == pt]), 3)}"
        for pt in CATS if any(c["pt"] == pt for c in main_cells)))
    L.append("- 读法：k 接近 1 说明基线水平锚已基本校准，h=12 误差主要来自波动而非共同水平偏差；"
             "此时再乘增长因子只会把噪声放大。")
    L += ["", "## 全国层 h=12 偏置（Σ(校正预测−实际)/Σ实际，正=高估）", ""]
    for pt in CATS:
        key = LABEL[pt]
        if key in summary["national_bias_h12"]:
            L.append(f"- {key}：{summary['national_bias_h12'][key]}%")
    L += ["", "## 样本不足格（单列，不进总体）", ""]
    if summary["sample_short_cells"]:
        for c in summary["sample_short_cells"]:
            L.append(f"- {c['powertrain']} · {c['province']}：近 24 月月均 {c['avg_monthly_24m']}")
    else:
        L.append("- 无")
    L += ["", "## 说明", "",
          "- 本实验与 T012 的唯一差别是不做省总量归位，保持 T007/T008 的逐格独立口径；",
          "- 增程含在插混内、不参与四类归一化，沿用 T007/T008/T012；",
          "- oracle 只用于说明「换一个标量能到什么水平」，不构成可上线方法。", ""]
    (OUT / "h12_growth_anchor.md").write_text("\n".join(L), encoding="utf-8")

    print(json.dumps({"totals": t, "by_powertrain": summary["by_powertrain"],
                      "national_bias_h12": summary["national_bias_h12"]},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
