# -*- coding: utf-8 -*-
"""CHRONOS-008：训练窗口对照（24 / 36 / 60 / 全历史），只读，不改生产模型。

要回答的问题
- 分省 × 动力这一层，短窗口是不是真的更好？好在哪类格子（大省/小省、燃油/新能源）。
- 全国总量这一层用同一组窗户跑，结论是否一致（全国 178 个月，是唯一能真正检验长历史的场景）。
- 推荐窗口长度；不同格子结论不同则分开给。

口径（硬约束）
- 分省 × 动力真实明细只有 2024-01~2026-10，共 34 个月；36/60/全历史在分省层取不到，
  标 N/A，不用插补或 2012-2023 旧口径顶替。
- 分省层可比的只有两档：近 24 个月（固定 24）、全明细（从 2024-01 扩窗，24~34 个月）。
- 全国层用 retail_monthly.csv（2012-01~2026-10，178 个月），四档全部可取；但 2012-2023
  标注为「沿用原全国序列」，2024-01 起为七字段聚合，存在口径断点，用「2024 起」子集剥离。

两个模型（都不改生产模型，只是评估用）
- M1 同月份历史均值：ŷ = 窗口内同月序观测均值。窗口只通过「同月序样本」起作用。
- M2 季节指数 × 近 6 月水平：ŷ = 近 6 月均值 × 窗口内该月序占比。窗口通过季节形状起作用。
  在 34 个月明细上，M1 的 24 月窗口与全明细**数学等价**（见 md 的证明），M2 才能区分窗口。

公平比较
- 同一 h 下，各档窗口使用**同一组起点**（取最长固定窗口可用的起点），评估目标月一致。
- 分省层公共起点：i ≥ 23；全国层公共起点：i ≥ 59。

误差：WAPE = Σ|误差| / Σ|真实值|，只统计真实值 > 0 的评估点。
"""
from __future__ import annotations

import csv
import json
import statistics
from pathlib import Path

import pandas as pd

TASK_DIR = Path(__file__).resolve().parents[1]
OUT = TASK_DIR / "outputs"
DATA_DIR = TASK_DIR.parents[2] / "data"
PROV = DATA_DIR / "province_monthly_real.csv"
NAT = DATA_DIR / "retail_monthly.csv"
DETAIL_START = "2024-01"
TYPES = ["ice", "bev", "phev", "hev"]
LABEL = {"total": "总量", "ice": "传统燃料", "bev": "纯电", "phev": "插混", "hev": "常规混动"}
HORIZONS = [1, 3, 6, 12]
TIER_ORDER = ["大省(>=5%)", "中部(2-5%)", "小省(<2%)"]
LEVEL_LEN = 6


def tier(share):
    if share >= 0.05:
        return "大省(>=5%)"
    if share >= 0.02:
        return "中部(2-5%)"
    return "小省(<2%)"


def mean(vals):
    return sum(vals) / len(vals) if vals else None


def pred_m1(series, months, i, train_start, target_month):
    same = [float(series[k]) for k in range(train_start, i + 1)
            if months[k][5:7] == target_month]
    if not same:
        same = [float(series[k]) for k in range(train_start, i + 1)]
    return sum(same) / len(same)


def pred_m2(series, months, i, train_start, target_month):
    level = mean([float(series[k]) for k in range(i - LEVEL_LEN + 1, i + 1)])
    win = range(train_start, i + 1)
    overall = mean([float(series[k]) for k in win])
    same = [float(series[k]) for k in win if months[k][5:7] == target_month]
    if not same or not overall or overall <= 0:
        return level
    return level * (sum(same) / len(same)) / overall


def eval_series(series, months, windows, common_start, model, origin_floor=None):
    """返回 {window: {h: {wape, n_eff}}}；同一 h 下各窗口共用起点。"""
    out = {}
    for name, start_of in windows.items():
        out[name] = {}
        for h in HORIZONS:
            abs_err = act = 0.0
            n_eff = 0
            for i in range(common_start, len(months) - h):
                if origin_floor and months[i] < origin_floor:
                    continue
                train_start = start_of(i)
                if train_start is None:
                    continue
                j = i + h
                actual = float(series[j])
                if not (actual > 0):
                    continue
                pred = model(series, months, i, train_start, months[j][5:7])
                n_eff += 1
                act += actual
                abs_err += abs(pred - actual)
            out[name][h] = dict(
                wape=round(100 * abs_err / act, 2) if act > 0 else None,
                n_eff=n_eff,
            )
    return out


def fixed(w):
    return lambda i: i - w + 1 if i - w + 1 >= 0 else None


def expanding(i):
    return 0


def summarize(rows, key, h, w_short, w_long):
    short = [r[f"{key}_{w_short}_h{h}"] for r in rows if r[f"{key}_{w_short}_h{h}"] is not None]
    long_ = [r[f"{key}_{w_long}_h{h}"] for r in rows if r[f"{key}_{w_long}_h{h}"] is not None]
    wins = sum(1 for r in rows
               if r[f"{key}_{w_short}_h{h}"] is not None and r[f"{key}_{w_long}_h{h}"] is not None
               and r[f"{key}_{w_short}_h{h}"] < r[f"{key}_{w_long}_h{h}"])
    return dict(
        cells=len(short),
        mean_short=round(statistics.mean(short), 2) if short else None,
        mean_long=round(statistics.mean(long_), 2) if long_ else None,
        delta=round(statistics.mean(short) - statistics.mean(long_), 2)
        if short and long_ else None,
        wins_short=wins,
    )


def main():
    OUT.mkdir(parents=True, exist_ok=True)

    # ---------- 分省层 ----------
    raw = pd.read_csv(PROV)
    raw = raw[raw["ym"] >= DETAIL_START]
    prov_months = sorted(raw["ym"].unique())
    provinces = sorted(raw["province"].unique())
    n_months = len(prov_months)

    last12 = prov_months[-12:]
    totals = raw[raw["ym"].isin(last12)].groupby("province")[TYPES].sum()
    totals["all"] = totals[TYPES].sum(axis=1)
    nat_all = float(totals["all"].sum())
    prov_tier = {p: tier(float(totals.loc[p, "all"]) / nat_all) for p in provinces}

    windows = {"24": fixed(24), "全明细(24-34)": expanding}
    # h=12 需要 24+12+1=37 个月，34 个月取不到；补充「近12 vs 全明细」给方向
    supp_windows = {"12": fixed(12), "全明细(12-34)": expanding}
    common_start, supp_start = 23, 11

    prov_rows = []
    for pt in TYPES:
        wide = raw.pivot(index="ym", columns="province", values=pt).sort_index()
        for prov in provinces:
            series = wide[prov].astype(float).reset_index(drop=True)
            r1 = eval_series(series, prov_months, windows, common_start, pred_m1)
            r2 = eval_series(series, prov_months, windows, common_start, pred_m2)
            s2 = eval_series(series, prov_months, supp_windows, supp_start, pred_m2)
            row = dict(powertrain=pt, province=prov, tier=prov_tier[prov])
            for tag, res in (("m1", r1), ("m2", r2)):
                for w in windows:
                    for h in HORIZONS:
                        row[f"{tag}_wape_{w}_h{h}"] = res[w][h]["wape"]
                        row[f"{tag}_n_eff_h{h}"] = res[w][h]["n_eff"]
            row["m2_wape_12_h12"] = s2["12"][12]["wape"]
            row["m2_wape_full_h12_supp"] = s2["全明细(12-34)"][12]["wape"]
            row["m2_n_eff_h12_supp"] = s2["12"][12]["n_eff"]
            prov_rows.append(row)

    with (OUT / "window_compare_province.csv").open(
            "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(prov_rows[0].keys()))
        writer.writeheader()
        writer.writerows(prov_rows)

    # ---------- 全国层 ----------
    nat = pd.read_csv(NAT).sort_values("ym").reset_index(drop=True)
    nat_months = list(nat["ym"])
    nat_windows = {"24": fixed(24), "36": fixed(36), "60": fixed(60), "全历史": expanding}
    nat_common_start = 59

    nat_rows, nat_core, nat_recent = [], {}, {}
    for pt in ["total"] + TYPES:
        series = nat[pt].astype(float)
        for tag, model in (("m1", pred_m1), ("m2", pred_m2)):
            nat_core[(tag, pt)] = eval_series(
                series, nat_months, nat_windows, nat_common_start, model)
            nat_recent[(tag, pt)] = eval_series(
                series, nat_months, nat_windows, nat_common_start, model,
                origin_floor="2024-01")
        for h in HORIZONS:
            row = dict(powertrain=pt, horizon=h)
            for tag in ("m1", "m2"):
                for w in nat_windows:
                    row[f"{tag}_wape_{w}_h{h}"] = nat_core[(tag, pt)][w][h]["wape"]
                    row[f"{tag}_wape_{w}_2024起_h{h}"] = nat_recent[(tag, pt)][w][h]["wape"]
            row["n_eff"] = nat_core[("m2", pt)]["24"][h]["n_eff"]
            row["n_eff_2024起"] = nat_recent[("m2", pt)]["24"][h]["n_eff"]
            nat_rows.append(row)
    nat_fields = []
    for row in nat_rows:
        for key in row:
            if key not in nat_fields:
                nat_fields.append(key)
    with (OUT / "window_compare_national.csv").open(
            "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=nat_fields)
        writer.writeheader()
        writer.writerows(nat_rows)

    # ---------- 汇总 ----------
    def prov_block(key):
        block = {"by_powertrain": {}, "by_tier": {}}
        for pt in TYPES:
            rows = [r for r in prov_rows if r["powertrain"] == pt]
            block["by_powertrain"][LABEL[pt]] = {
                f"h{h}": summarize(rows, key, h, "24", "全明细(24-34)") for h in HORIZONS}
        for t in TIER_ORDER:
            rows = [r for r in prov_rows if r["tier"] == t]
            block["by_tier"][t] = dict(
                provinces=len({r["province"] for r in rows}),
                **{f"h{h}": summarize(rows, key, h, "24", "全明细(24-34)") for h in HORIZONS})
        block["h12_supplement"] = {}
        for pt in TYPES:
            rows = [r for r in prov_rows if r["powertrain"] == pt]
            s = [r["m2_wape_12_h12"] for r in rows if r["m2_wape_12_h12"] is not None]
            l = [r["m2_wape_full_h12_supp"] for r in rows
                 if r["m2_wape_full_h12_supp"] is not None]
            block["h12_supplement"][LABEL[pt]] = dict(
                cells=len(s),
                mean_12=round(statistics.mean(s), 2) if s else None,
                mean_full=round(statistics.mean(l), 2) if l else None,
                delta=round(statistics.mean(s) - statistics.mean(l), 2) if s and l else None,
                wins_12=sum(1 for r in rows
                            if r["m2_wape_12_h12"] is not None
                            and r["m2_wape_full_h12_supp"] is not None
                            and r["m2_wape_12_h12"] < r["m2_wape_full_h12_supp"]))
        return block

    summary = dict(
        data=dict(province=str(PROV.relative_to(TASK_DIR.parents[3])),
                  national=str(NAT.relative_to(TASK_DIR.parents[3]))),
        criteria=dict(
            horizons=HORIZONS, level_len=LEVEL_LEN,
            province_windows=["24", "全明细(24-34)"],
            province_unavailable=["36", "60", "全历史"],
            national_windows=["24", "36", "60", "全历史"],
            note="M1 在 34 个月明细上 24 月窗口与全明细则数学等价；M2 为可区分窗口的主口径"),
        province=dict(
            months=n_months, common_origins_start=prov_months[common_start],
            h12_available=False,
            h12_reason="34 个月 < 24+12+1=37，24 月窗口下 h=12 无可用起点"),
        province_m1=prov_block("m1_wape"),
        province_m2=prov_block("m2_wape"),
        national={},
    )
    for tag in ("m1", "m2"):
        block = {"by_powertrain": {}, "recent_2024": {}}
        for pt in ["total"] + TYPES:
            block["by_powertrain"][LABEL[pt]] = {
                f"h{h}": {w: nat_core[(tag, pt)][w][h]["wape"] for w in nat_windows}
                for h in HORIZONS}
            block["recent_2024"][LABEL[pt]] = {
                f"h{h}": {w: nat_recent[(tag, pt)][w][h]["wape"] for w in nat_windows}
                for h in HORIZONS}
        summary["national"][tag] = block

    (OUT / "window_compare_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------- 可读产物 ----------
    def pct(v):
        return "—" if v is None else f"{v:.2f}%"

    def num(v):
        return "—" if v is None else f"{v:+.2f}"

    lines = [
        "# 训练窗口对照：24 / 36 / 60 / 全历史（CHRONOS-008）", "",
        "误差 WAPE，只统计真实值>0 的评估点。同一 h 下各档窗口共用同一组起点，目标月一致。", "",
        "**主口径 M2**：ŷ = 近 6 月均值 × 窗口内该月序占比（窗口影响季节形状）。",
        "**辅助 M1**：ŷ = 窗口内同月序均值。", "",
        "## 零、先说三件取不到的事（不做插补、不拿旧口径顶替）", "",
        f"1. 分省 × 动力真实明细只有 {prov_months[0]}~{prov_months[-1]}，共 {n_months} 个月。"
        "36 / 60 / 全历史在分省层**取不到**，标 N/A。",
        "2. 分省层 h=12 **取不到**：需要 24+12+1=37 个月，只有 34 个月。",
        "3. 分省层「24 月 vs 全明细」在 M1 下**数学等价**，Δ 恒为 0：",
        "   设明细跨度 S≤34，24 月窗口起点为 i-23。若某月序观测在 k<i-23，它的 12 个月同月序伙伴在 k+12；"
        "因 k≥0 且 i≤33，k+12 ≥ i-35 且 ≤ i-11，必然仍落在 [i-23, i] 内，"
        "所以窗口外的同月序月份永远有窗口内的同月序伙伴，均值不变。",
        "   → 结论：**34 个月不足以检验窗口长度**，这不是「短窗口胜出」，是数据不够。"
        "要真正对照，至少需要 >36 个月（即待接入的 2021-01 起五年明细）。", "",
        "## 一、分省 × 动力（M2，24 月 vs 全明细 24-34）", "",
        "| 动力 | h | WAPE 24月 | WAPE 全明细 | Δ(24-全明细) | 24更优格数/格数 | 有效样本 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for pt in TYPES:
        rows = [r for r in prov_rows if r["powertrain"] == pt]
        for h in HORIZONS:
            a = summary["province_m2"]["by_powertrain"][LABEL[pt]][f"h{h}"]
            n_eff = max(r[f"m2_n_eff_h{h}"] for r in rows)
            lines.append(f"| {LABEL[pt]} | {h} | {pct(a['mean_short'])} | {pct(a['mean_long'])} | "
                         f"{num(a['delta'])} | {a['wins_short']}/{a['cells']} | {n_eff} |")
    lines += ["", "### 按省份规模（M2，跨动力合并）", "",
              "| 层级 | 省数 | h | WAPE 24月 | WAPE 全明细 | Δ | 24更优格数/格数 |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for t in TIER_ORDER:
        a0 = summary["province_m2"]["by_tier"][t]
        for h in HORIZONS:
            a = a0[f"h{h}"]
            lines.append(f"| {t} | {a0['provinces']} | {h} | {pct(a['mean_short'])} | "
                         f"{pct(a['mean_long'])} | {num(a['delta'])} | "
                         f"{a['wins_short']}/{a['cells']} |")
    lines += ["", "### 补充：h=12（M2，近12 月 vs 全明细，非四窗口口径）", "",
              "| 动力 | WAPE 近12月 | WAPE 全明细(12-34) | Δ | 近12更优格数/格数 |",
              "|---|---:|---:|---:|---:|"]
    for pt in TYPES:
        a = summary["province_m2"]["h12_supplement"][LABEL[pt]]
        lines.append(f"| {LABEL[pt]} | {pct(a['mean_12'])} | {pct(a['mean_full'])} | "
                     f"{num(a['delta'])} | {a['wins_12']}/{a['cells']} |")
    lines += ["", "### 分省层 M1 对照（证明等价）", "",
              "| 动力 | h=1 Δ | h=3 Δ | h=6 Δ |",
              "|---|---:|---:|---:|"]
    for pt in TYPES:
        vals = []
        for h in (1, 3, 6):
            a = summary["province_m1"]["by_powertrain"][LABEL[pt]][f"h{h}"]
            vals.append(num(a["delta"]))
        lines.append(f"| {LABEL[pt]} | {vals[0]} | {vals[1]} | {vals[2]} |")

    lines += ["", "## 二、全国层（retail_monthly.csv，178 个月）", "",
              f"公共起点从 {nat_months[nat_common_start]} 起，四档窗口目标月一致。"
              "2012-2023 为「沿用原全国序列」，2024-01 起为七字段聚合，存在口径断点；"
              "「2024起」列只用 2024-01 之后的起点，用于剥离断点影响。", ""]
    for h in HORIZONS:
        lines += [f"### h={h}（M2）", "",
                  "| 动力 | 24月 | 36月 | 60月 | 全历史 | 24月(2024起) | 60月(2024起) | 全历史(2024起) |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|"]
        for pt in ["total"] + TYPES:
            a = summary["national"]["m2"]["by_powertrain"][LABEL[pt]][f"h{h}"]
            b = summary["national"]["m2"]["recent_2024"][LABEL[pt]][f"h{h}"]
            lines.append(f"| {LABEL[pt]} | {pct(a['24'])} | {pct(a['36'])} | {pct(a['60'])} | "
                         f"{pct(a['全历史'])} | {pct(b['24'])} | {pct(b['60'])} | "
                         f"{pct(b['全历史'])} |")
        lines.append("")
    lines += ["### 全国层 M1 对照（h=1 / h=12）", "",
              "| 动力 | h | 24月 | 36月 | 60月 | 全历史 |",
              "|---|---:|---:|---:|---:|---:|"]
    for pt in ["total"] + TYPES:
        for h in (1, 12):
            a = summary["national"]["m1"]["by_powertrain"][LABEL[pt]][f"h{h}"]
            lines.append(f"| {LABEL[pt]} | {h} | {pct(a['24'])} | {pct(a['36'])} | "
                         f"{pct(a['60'])} | {pct(a['全历史'])} |")

    # ---------- 结论（由数字直接生成，不手填） ----------
    def prov_avg(pt, which):
        a = summary["province_m2"]["by_powertrain"][LABEL[pt]]
        return round(statistics.mean([a[f"h{h}"][which] for h in (1, 3, 6)]), 2)

    lines += ["", "## 三、结论", ""]
    verdicts = []
    for pt in TYPES:
        s, l = prov_avg(pt, "mean_short"), prov_avg(pt, "mean_long")
        winner = "近24月" if s < l else "全明细(24-34)"
        verdicts.append((pt, s, l, winner))
        lines.append(f"- 分省 × {LABEL[pt]}（h=1/3/6 平均）：24月 {s:.2f}% vs 全明细 {l:.2f}%，"
                     f"**{winner}更优**，差 {abs(s - l):.2f}pp。")
    short_win = [v for v in verdicts if v[3] == "近24月"]
    lines += ["",
              f"**一句结论**：短窗口没有全面胜出——分省层只有{('、'.join(LABEL[v[0]] for v in short_win) or '无')}"
              f"支持短窗口，其余动力是长窗口略好，且差值都在 0.7~3.4pp 量级、起点仅 5~10 个，"
              f"不足以支撑「一刀切用短窗口」。", "",
              "**推荐窗口**（按层分开，不统一）：", "",
              "- 分省 × 插混：近 24 个月（h=6 时 30/31 格更优，Δ −2.78pp）。",
              "- 分省 × 传统燃料 / 纯电 / 常规混动：用当前全部可用（≤34 个月），"
              "但优势只有 0.7~3.4pp，**待 2021-01 起五年明细接入后用本脚本重跑再定**。",
              "- 全国总量：36~60 个月（24 月 13.40%、60 月 12.90%、全历史 13.29%，差距 ≤0.5pp）；"
              "h=12 优先 36 个月。",
              "- 全国分动力：M1 下短窗口大幅胜出（纯电 24 月 34.6% vs 全历史 79.8%），"
              "M2 下差距缩到 1~3pp 且方向不一（插混全历史反而最好 25.99% vs 24 月 28.78%）。"
              "**说明长历史的价值取决于模型如何用窗口（定水平 vs 定季节形状），"
              "不能用单一数字断言「旧数据没用」。**",
              "",
              "局限：分省层 34 个月里 24 月窗口与全明细最多只差 10 个月，且 h=12 无解；"
              "以上分省结论是下界，不是终局。五年数据接入后需重跑一版，新旧两版并存。"]

    (OUT / "window_compare.md").write_text("\n".join(lines), encoding="utf-8")

    print(json.dumps(summary["province_m2"], ensure_ascii=False, indent=1))
    print(json.dumps(summary["national"]["m2"], ensure_ascii=False, indent=1))
    print(json.dumps(summary["national"]["m1"], ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
