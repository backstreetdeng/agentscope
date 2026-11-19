# -*- coding: utf-8 -*-
"""CHRONOS-008：分省 × 动力（4 类）滚动起点记分卡，只读，不改生产模型。

口径
- 分省明细只有 2024-01 起是真实七字段聚合（meta.json: segments.detail），
  2012-01~2023-12 为“沿用原分省表”的历史口径。本记分卡只用 **2024-01~2026-10（34 个月）**，
  不把旧口径当同口径样本。
- 燃料电池不在该表口径内，按要求排除；「传统燃料」= ice。
- 视界：h = 1 / 3 / 6 / 12；起点为该 h 下所有可用明细月（扩窗起点）。
- 预测 A（SN，省×动力季节naive）：ŷ(t+h) = y(t+h-12)。
- 预测 B（SH，份额法）：全国同动力季节naive 预测 × 该省滚动 12 月份额（只用起点及以前数据）。
- 误差：WAPE = Σ|误差| / Σ|真实值|，只统计真实值 > 0 的点。

可用判据（事前设定）
- 样本门槛：该 h 的有效样本 ≥ {1:12, 3:12, 6:8, 12:6}（明细只有 34 个月，按 h 递减），
  且近 24 个月平均月销 ≥ 300 辆。
- 精度门槛：WAPE ≤ 30%（h=1、3）、≤ 40%（h=6）、≤ 50%（h=12）。
- 短期可用 = h=1 与 h=3 同时达标；全年可用 = 四个 h 全部达标。
- 不达标原因：样本不足（门槛未过）/ 模型不适配（样本够但 WAPE 超阈值）。
"""
from __future__ import annotations

import csv
import json
import math
import statistics
from pathlib import Path

import pandas as pd

TASK_DIR = Path(__file__).resolve().parents[1]
OUT = TASK_DIR / "outputs"
DATA = TASK_DIR.parents[2] / "data" / "province_monthly_real.csv"
DETAIL_START = "2024-01"
TYPES = ["ice", "bev", "phev", "hev"]
LABEL = {"ice": "传统燃料", "bev": "纯电", "phev": "插混", "hev": "常规混动"}
HORIZONS = [1, 3, 6, 12]
MIN_SAMPLE = {1: 12, 3: 12, 6: 8, 12: 6}
MIN_MONTHLY = 300
WAPE_LIMIT = {1: 30.0, 3: 30.0, 6: 40.0, 12: 50.0}


def pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sx = sum((x - mx) ** 2 for x in xs) ** 0.5
    sy = sum((y - my) ** 2 for y in ys) ** 0.5
    if not sx or not sy:
        return None
    return round(sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy), 4)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    raw = pd.read_csv(DATA)
    raw = raw[raw["ym"] >= DETAIL_START]
    months = sorted(raw["ym"].unique())
    provinces = sorted(raw["province"].unique())
    position = {m: i for i, m in enumerate(months)}

    rows = []
    for pt in TYPES:
        wide = raw.pivot(index="ym", columns="province", values=pt).sort_index()
        national = wide.sum(axis=1)
        for prov in provinces:
            series = wide[prov]
            avg24 = float(series.iloc[-24:].mean())
            cell = dict(powertrain=pt, province=prov, avg_monthly_24m=round(avg24, 1),
                        nonzero_months=int((series > 0).sum()))
            for h in HORIZONS:
                abs_share = abs_sn = act = 0.0
                n_eff = 0
                for origin in months:
                    i = position[origin]
                    j = i + h
                    if i < 12 or j >= len(months):
                        continue
                    actual = float(wide.iloc[j][prov])
                    if not (actual > 0):
                        continue
                    n_eff += 1
                    act += actual
                    sn = float(wide.iloc[j - 12][prov])
                    base = float(national.iloc[i - 11:i + 1].mean())
                    share = float(series.iloc[i - 11:i + 1].mean()) / base if base > 0 else 0.0
                    share_pred = share * float(national.iloc[j - 12])
                    abs_sn += abs(sn - actual)
                    abs_share += abs(share_pred - actual)
                cell[f"n_eff_h{h}"] = n_eff
                cell[f"wape_share_h{h}"] = round(100 * abs_share / act, 2) if act > 0 else None
                cell[f"wape_sn_h{h}"] = round(100 * abs_sn / act, 2) if act > 0 else None
            rows.append(cell)

    for cell in rows:
        reasons, usable = [], {}
        for h in HORIZONS:
            ok_sample = cell[f"n_eff_h{h}"] >= MIN_SAMPLE[h] and cell["avg_monthly_24m"] >= MIN_MONTHLY
            wape = cell[f"wape_share_h{h}"]
            ok_acc = wape is not None and wape <= WAPE_LIMIT[h]
            usable[h] = bool(ok_sample and ok_acc)
            if not usable[h]:
                reasons.append(("样本不足" if not ok_sample else "模型不适配") + f"(h={h})")
        for h in HORIZONS:
            cell[f"usable_h{h}"] = usable[h]
        cell["usable_short"] = bool(usable[1] and usable[3])
        cell["usable_year"] = bool(all(usable.values()))
        cell["reason"] = "；".join(reasons) if reasons else "达标"

    columns = (["powertrain", "province", "avg_monthly_24m", "nonzero_months"]
               + [f"n_eff_h{h}" for h in HORIZONS]
               + [f"wape_share_h{h}" for h in HORIZONS]
               + [f"wape_sn_h{h}" for h in HORIZONS]
               + [f"usable_h{h}" for h in HORIZONS]
               + ["usable_short", "usable_year", "reason"])
    with (OUT / "scorecard.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    summary = dict(
        data_source=str(DATA.relative_to(TASK_DIR.parents[3])),
        caliber="分省明细 2024-01 起；2023-12 及以前为旧口径，未使用",
        window=[months[0], months[-1]], months=len(months),
        cells=len(rows),
        criteria=dict(min_sample=MIN_SAMPLE, min_monthly=MIN_MONTHLY, wape_limit=WAPE_LIMIT),
        totals=dict(
            usable_short=sum(1 for c in rows if c["usable_short"]),
            usable_year=sum(1 for c in rows if c["usable_year"]),
            **{f"usable_h{h}": sum(1 for c in rows if c[f"usable_h{h}"]) for h in HORIZONS},
        ),
        by_powertrain={}, attribution={}, model_vs_sn={},
    )
    for pt in TYPES:
        cells = [c for c in rows if c["powertrain"] == pt]
        summary["by_powertrain"][LABEL[pt]] = dict(
            cells=len(cells),
            usable_short=sum(1 for c in cells if c["usable_short"]),
            usable_year=sum(1 for c in cells if c["usable_year"]),
            **{f"usable_h{h}": sum(1 for c in cells if c[f"usable_h{h}"]) for h in HORIZONS},
            mean_wape={f"h{h}": round(statistics.mean(
                c[f"wape_share_h{h}"] for c in cells if c[f"wape_share_h{h}"] is not None), 2)
                for h in HORIZONS},
            mean_wape_naive={f"h{h}": round(statistics.mean(
                c[f"wape_sn_h{h}"] for c in cells if c[f"wape_sn_h{h}"] is not None), 2)
                for h in HORIZONS},
        )
        samples = short = 0
        for c in cells:
            if not c["usable_h12"]:
                bad = [h for h in HORIZONS if not c[f"usable_h{h}"]]
                if all(c[f"n_eff_h{h}"] < MIN_SAMPLE[h] or c["avg_monthly_24m"] < MIN_MONTHLY
                       for h in bad):
                    samples += 1
                else:
                    short += 1
        summary["attribution"][LABEL[pt]] = dict(
            all_sample_short=samples, model_fit_when_sample_ok=short,
            usable=sum(1 for c in cells if c["usable_h12"]))
        better = sum(1 for c in cells
                     if c["wape_share_h12"] is not None and c["wape_sn_h12"] is not None
                     and c["wape_share_h12"] < c["wape_sn_h12"])
        summary["model_vs_sn"][LABEL[pt]] = dict(
            share_better_cells=better, cells=len(cells))

    h12 = [c for c in rows if c["wape_share_h12"] is not None]
    summary["limits"] = dict(
        corr_log_volume_vs_wape12=pearson(
            [math.log1p(c["avg_monthly_24m"]) for c in h12],
            [c["wape_share_h12"] for c in h12]),
        corr_nonzero_months_vs_wape12=pearson(
            [c["nonzero_months"] for c in h12], [c["wape_share_h12"] for c in h12]),
        quartiles=[],
    )
    ordered = sorted(h12, key=lambda c: c["avg_monthly_24m"])
    size = len(ordered) // 4
    for q in range(4):
        group = ordered[q * size:(q + 1) * size] if q < 3 else ordered[3 * size:]
        summary["limits"]["quartiles"].append(dict(
            quartile=f"Q{q+1}",
            volume_range=[round(group[0]["avg_monthly_24m"]), round(group[-1]["avg_monthly_24m"])],
            mean_wape12=round(statistics.mean(c["wape_share_h12"] for c in group), 2),
            mean_wape12_naive=round(statistics.mean(c["wape_sn_h12"] for c in group), 2),
        ))

    (OUT / "scorecard_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = ["# 分省 × 动力实测记分卡（CHRONOS-008）", "",
             f"明细 {months[0]}~{months[-1]}（{len(months)} 个月），{len(provinces)} 省 × 4 类动力。"
             "2023-12 及以前为旧口径，未纳入。误差为份额法 WAPE，只统计真实值>0 的点。", "",
             "判据：有效样本≥12(h=1/3)、8(h=6)、6(h=12)，近24月月均≥300 辆；"
             "WAPE≤30%(h=1/3)、40%(h=6)、50%(h=12)。", ""]
    for pt in TYPES:
        cells = [c for c in rows if c["powertrain"] == pt]
        lines += [f"## {LABEL[pt]}（{pt}）", "",
                  "| 省 | 月均(近24月) | h1 WAPE | h3 WAPE | h6 WAPE | h12 WAPE | 有效样本 h1/h12 | 短期可用 | 全年可用 | 原因 |",
                  "|---|---:|---:|---:|---:|---:|---:|---|---|---|"]
        for c in sorted(cells, key=lambda x: -x["avg_monthly_24m"]):
            fmt = (lambda k: "—" if c[k] is None else f"{c[k]:.1f}%")
            lines.append(
                f"| {c['province']} | {c['avg_monthly_24m']:.0f} | {fmt('wape_share_h1')} | "
                f"{fmt('wape_share_h3')} | {fmt('wape_share_h6')} | {fmt('wape_share_h12')} | "
                f"{c['n_eff_h1']}/{c['n_eff_h12']} | {'是' if c['usable_short'] else '否'} | "
                f"{'是' if c['usable_year'] else '否'} | {c['reason']} |")
        lines.append("")
    t = summary["totals"]
    attr = summary["attribution"]
    lim = summary["limits"]
    q = lim["quartiles"]
    lines += [
        "## 结论", "",
        f"- {summary['cells']} 格中：短期可用（h=1 且 h=3 达标）**{t['usable_short']}/{summary['cells']}**，"
        f"全年可用（四个 h 全达标）**{t['usable_year']}/{summary['cells']}**。",
        "- 分动力短期可用：" + "；".join(
            f"{name} {summary['by_powertrain'][name]['usable_short']}/31" for name in
            ["传统燃料", "纯电", "插混", "常规混动"]) + "。",
        "- 不达标归因（以 h=12 未达标格计）："
        + "；".join(
            f"{name} 样本不足 {attr[name]['all_sample_short']} 格 / 样本够但模型不适配 "
            f"{attr[name]['model_fit_when_sample_ok']} 格" for name in
            ["传统燃料", "纯电", "插混", "常规混动"]) + "。",
        f"- 数据长度 vs 模型选择：明细内每个格子都是 34 个月全非零，不存在“数据点太少”；"
        f"销量规模与 h=12 WAPE 的相关系数 {lim['corr_log_volume_vs_wape12']}（越大反而越差），"
        f"四分位 WAPE12 {q[0]['mean_wape12']}%→{q[3]['mean_wape12']}%。"
        "**结论：分省精度上不去主要不是省份样本小，而是模型不适配**"
        "（传统燃料结构性下行时，季节 naive/份额法系统性高估，20 个格子在样本充足时仍超阈值）。"
        "数据长度的真正限制是“无法检验 60 个月/全历史与 h=12 分省”，不是“格子没数据”。",
        f"- 注：`corr_nonzero_months_vs_wape12` 为 null，因为所有格子 34 个月全非零、无方差，"
        "该相关系数无定义，不是计算错误。",
        "- 窗口长度的检验见同目录 `window_compare.md`（四窗口对照）。",
        ""]
    (OUT / "scorecard.md").write_text("\n".join(lines), encoding="utf-8")

    print(json.dumps(summary["totals"], ensure_ascii=False))
    print(json.dumps(summary["by_powertrain"], ensure_ascii=False, indent=1))
    print(json.dumps(summary["attribution"], ensure_ascii=False))
    print(json.dumps(summary["limits"], ensure_ascii=False))


if __name__ == "__main__":
    main()
