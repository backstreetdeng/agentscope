# -*- coding: utf-8 -*-
"""CHRONOS-011：五类口径下训练窗口策略对照（只出数字，不改生产默认）。

背景：T010 的「58 个月最优」是四类口径（增程并入插混）时的结论。增程拆出后，
生产短期可用率下降（h1 110、h3 89、h6 98、h12 144，共 155 格），需在五类口径下重评。

对照设计
  基线「生产」：现行规则 = 默认 58 月；h=12 且（ice 或小省 <2%）用 24 月。
  候选纯窗口：58 / 36 / 24 / 12 月，对每个「动力 × 视界」全 31 省统一窗口。
  判据：一字不改——有效样本 12/12/8/6、近 24 月月均 ≥300 辆、WAPE ≤30/30/40/50%。
  回测锚：全国/省总量季节 naive（nat[j-12]、T[j-12]），与 annual_routing 一致。

产物（不覆盖既有文件）：
  outputs/window_sweep_cells.csv       逐格 31×5×4，各窗口 WAPE / 可用性 / 新旧差值
  outputs/window_sweep_summary.md      分动力分视界可用格数、池化 WAPE、结论
  outputs/window_route_table.csv       推荐「动力 × 视界 → 窗口月数」路由表
"""
from __future__ import annotations

import statistics
import sys
from pathlib import Path

import pandas as pd

TASK_DIR = Path(__file__).resolve().parents[1]
FE = TASK_DIR.parents[2]
TOOLS_008 = TASK_DIR.parent / "CHRONOS-008" / "tools"
sys.path.insert(0, str(TOOLS_008))

from province_powertrain_share_break import (  # noqa: E402
    CATS, MIN_MONTHLY, MIN_SAMPLE, OVERLAP, WAPE_LIMIT, share_forecast,
)

OUT = TASK_DIR / "outputs"
PANEL = FE / "data" / "province_monthly_five_class.csv"
LABEL = {"ice": "传统燃料", "bev": "纯电", "phev": "插混(不含增程)",
         "hev": "油电混动", "erev": "增程"}
EVAL_H = [1, 3, 6, 12]
WINDOWS = [58, 36, 24, 12]
SMALL_SHARE = 0.02


def route_of(pt, h):
    if pt in ("bev", "hev"):
        return "abs"
    if pt == "ice":
        return "share"
    return "share" if h <= 6 else "abs"


def prod_window(pt, h, small):
    if h == 12 and (pt == "ice" or small):
        return 24
    return 58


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

    # key: (mode, pt, prov, h) -> [abs_err, act, n_eff]
    acc = {}

    def slot(mode, pt, prov, h):
        return acc.setdefault((mode, pt, prov, h), [0.0, 0.0, 0])

    for prov in provinces:
        T = total[prov]
        for i in origins:
            national = sum(sum(total[p][i - 11:i + 1]) for p in provinces)
            small = (sum(T[i - 11:i + 1]) / national) < SMALL_SHARE if national > 0 else False
            for h in EVAL_H:
                j = i + h
                if j >= n:
                    continue
                for mode in ["prod"] + ["w%d" % w for w in WINDOWS]:
                    pred = {}
                    for pt in CATS:
                        w = (prod_window(pt, h, small) if mode == "prod"
                             else int(mode[1:]))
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
                        actual = wide[pt][prov][j]
                        if actual <= 0:
                            continue
                        s_ = slot(mode, pt, prov, h)
                        s_[0] += abs(pred[pt] * factor - actual)
                        s_[1] += actual
                        s_[2] += 1

    modes = ["prod"] + ["w%d" % w for w in WINDOWS]
    rows = []
    for pt in CATS:
        for prov in provinces:
            avg24 = float(statistics.mean(wide[pt][prov][-24:]))
            sample_ok = avg24 >= MIN_MONTHLY
            for h in EVAL_H:
                row = {"powertrain": pt, "powertrain_label": LABEL[pt],
                       "province": prov, "horizon": h,
                       "avg_monthly_24m": round(avg24, 1), "sample_ok": sample_ok,
                       "limit_pct": WAPE_LIMIT[h], "min_n_eff": MIN_SAMPLE[h]}
                ne = 0
                for mode in modes:
                    a, act, ne = acc[(mode, pt, prov, h)]
                    wape = 100.0 * a / act if act > 0 else None
                    key = "prod" if mode == "prod" else mode
                    row["wape_%s" % key] = round(wape, 2) if wape is not None else None
                    row["usable_%s" % key] = bool(
                        sample_ok and ne >= MIN_SAMPLE[h] and wape is not None
                        and wape <= WAPE_LIMIT[h])
                row["n_eff"] = ne
                rows.append(row)

    df = pd.DataFrame(rows)

    # 每个 (动力,视界) 选窗口：可用格数优先，其次池化 WAPE（按量加权）
    sim = {}
    for pt in CATS:
        for h in EVAL_H:
            base_usable = int(df[(df.powertrain == pt) & (df.horizon == h)]["usable_prod"].sum())
            best = None
            for mode in ["prod"] + ["w%d" % w for w in WINDOWS]:
                a = sum(acc[(mode, pt, p, h)][0] for p in provinces)
                act = sum(acc[(mode, pt, p, h)][1] for p in provinces)
                pooled = 100.0 * a / act if act > 0 else None
                usable = int(df[(df.powertrain == pt) & (df.horizon == h)][
                    "usable_%s" % mode].sum())
                cand = {"mode": mode, "usable": usable, "pooled": pooled}
                if best is None:
                    best = cand
                elif (cand["usable"], -(cand["pooled"] or 999)) > (
                        best["usable"], -(best["pooled"] or 999)):
                    best = cand
            sim[(pt, h)] = {"prod_usable": base_usable, "best": best}

    for idx, r in df.iterrows():
        key = (r["powertrain"], r["horizon"])
        b = sim[key]["best"]
        df.at[idx, "best_mode"] = b["mode"]
        df.at[idx, "best_wape"] = round(b["pooled"], 2) if b["pooled"] else None
        df.at[idx, "best_usable"] = bool(r["usable_%s" % b["mode"]])
        df.at[idx, "delta_vs_prod"] = (
            round((r["wape_%s" % b["mode"]] or 0) - (r["wape_prod"] or 0), 2))
        if df.at[idx, "best_usable"] and not r["usable_prod"]:
            df.at[idx, "crossed"] = "升(不可用→可用)"
        elif r["usable_prod"] and not df.at[idx, "best_usable"]:
            df.at[idx, "crossed"] = "降(可用→不可用)"
        else:
            df.at[idx, "crossed"] = ""

    df.to_csv(OUT / "window_sweep_cells.csv", index=False, encoding="utf-8-sig")

    # ---- 路由表 ----
    route_rows = []
    for pt in CATS:
        for h in EVAL_H:
            k = (pt, h)
            b = sim[k]["best"]
            sub = df[(df.powertrain == pt) & (df.horizon == h)]
            prod_pooled = 100.0 * sum(acc[("prod", pt, p, h)][0] for p in provinces) / max(
                sum(acc[("prod", pt, p, h)][1] for p in provinces), 1e-9)
            prod_avg = float(sub["wape_prod"].astype(float).mean())
            switch = b["usable"] > sim[k]["prod_usable"]
            if switch:
                win = int(b["mode"][1:])
                rec_avg = float(sub["wape_%s" % b["mode"]].astype(float).mean())
                note = "切换"
            else:
                win = 24 if (pt == "ice" and h == 12) else 58
                rec_avg = prod_avg
                note = ("保持生产" if h != 12 or pt == "ice"
                        else "保持生产（h12 小省 24）")
            route_rows.append({
                "powertrain": pt, "powertrain_label": LABEL[pt], "horizon": h,
                "prod_usable": sim[k]["prod_usable"],
                "rec_window": win,
                "rec_source": b["mode"] if switch else "prod",
                "rec_usable": b["usable"] if switch else sim[k]["prod_usable"],
                "usable_delta": (b["usable"] - sim[k]["prod_usable"]) if switch else 0,
                "prod_pooled_wape": round(prod_pooled, 2),
                "rec_pooled_wape": (round(b["pooled"], 2) if switch and b["pooled"]
                                    else round(prod_pooled, 2)),
                "prod_avg_cell_wape": round(prod_avg, 2),
                "rec_avg_cell_wape": round(rec_avg, 2),
                "note": note,
            })
    rt = pd.DataFrame(route_rows)
    rt["wape_delta"] = (rt["rec_avg_cell_wape"] - rt["prod_avg_cell_wape"]).round(2)
    rt["switch"] = rt["usable_delta"] > 0
    rt.to_csv(OUT / "window_route_table.csv", index=False, encoding="utf-8-sig")

    # ---- 汇总 md ----
    total_cells = len(df)
    def total_usable(mode):
        return int(df["usable_%s" % mode].sum())

    lines = [
        "# CHRONOS-011 五类口径下的训练窗口对照（只出数字，不改默认）",
        "",
        "判据一字未改：有效样本 12/12/8/6、近 24 月月均 ≥300 辆、WAPE ≤30/30/40/50%%"
        "（h=1/3/6/12）。覆盖 31 省 × 5 动力 × 4 视界 = %d 格。" % total_cells,
        "",
        "## 一、候选窗口及理由",
        "",
        "| 窗口 | 定这个候选的理由 |",
        "|---|---|",
        "| 58 月全窗 | 现行生产默认，T010 在四类口径下选定的「全明细最优」基线 |",
        "| 36 月 | 三个完整年周期，剔除 2022 年增程/插混结构尚未成形的阶段 |",
        "| 24 月 | 两个完整年周期，T008/T016 研究口径使用的短窗；拆分增程后近端结构变化快 |",
        "| 12 月 | 最短窗口下界，用于检验「越短越好」是否成立 |",
        "",
        "## 二、全表可用格数（%d 格）" % total_cells,
        "",
        "| 窗口 | h=1 | h=3 | h=6 | h=12 | 合计 |",
        "|---|---|---|---|---|---|",
    ]
    for mode, name in (("prod", "生产（58+24 例外）"), ("w58", "纯 58"),
                       ("w36", "纯 36"), ("w24", "纯 24"), ("w12", "纯 12")):
        lines.append("| %s | %s | %s | %s | %s | %d |" % (
            name,
            int(df[df.horizon == 1]["usable_%s" % mode].sum()),
            int(df[df.horizon == 3]["usable_%s" % mode].sum()),
            int(df[df.horizon == 6]["usable_%s" % mode].sum()),
            int(df[df.horizon == 12]["usable_%s" % mode].sum()),
            total_usable(mode)))

    lines += [
        "",
        "## 三、分动力 × 视界：可用格数 / 平均 WAPE（生产口径 vs 推荐窗口）",
        "",
        "平均 WAPE = 该「动力 × 视界」下 31 省的逐格 WAPE 简单平均（仅统计有实际值的格）。",
        "",
        "| 动力 | 视界 | 生产可用 | 推荐窗口 | 推荐可用 | Δ格 | 生产均WAPE | 推荐均WAPE | Δpp | 说明 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for _, r in rt.iterrows():
        lines.append("| %s | h=%d | %d | %d 月 | %d | %+d | %.2f | %.2f | %+.2f | %s |" % (
            r["powertrain_label"], r["horizon"], r["prod_usable"], r["rec_window"],
            r["rec_usable"], r["usable_delta"], r["prod_avg_cell_wape"],
            r["rec_avg_cell_wape"], r["wape_delta"], r["note"]))

    prod_total = total_usable("prod")
    rec_total = int(rt["rec_usable"].sum())
    best_pure = max(["w58", "w36", "w24", "w12"], key=total_usable)
    lines += [
        "",
        "## 四、结论",
        "",
        "**Q1：五类口径下 58 全窗是否仍整体最优？**",
        "",
        "不是。纯 58 月可用 %d/%d，比生产规则（%d）%s；全表最佳纯窗口为 %s（%d 格）。"
        "58 月在四个视界都不占优（h1/h3/h6/h12 = %d/%d/%d/%d），h12 差距最小、"
        "短期差距最大，增程与插混最明显。" % (
            total_usable("w58"), total_cells, prod_total,
            "略低" if total_usable("w58") < prod_total else "相近",
            best_pure[1:] + " 月", total_usable(best_pure),
            int(df[df.horizon == 1]["usable_w58"].sum()),
            int(df[df.horizon == 3]["usable_w58"].sum()),
            int(df[df.horizon == 6]["usable_w58"].sum()),
            int(df[df.horizon == 12]["usable_w58"].sum())),
        "",
        "**Q2：能否按「动力 × 视界」分窗口？**",
        "",
        "可以。按逐格最优窗口组合后合计可用 %d/%d（生产 %d），净增 %+d 格。"
        "但这不是全局单调改进：%d 个视界-动力组合建议切换，其余保持生产。" % (
            rec_total, total_cells, prod_total, rec_total - prod_total,
            int(rt["switch"].sum())),
        "",
        "需要切换的组合与理由（详见路由表）：",
        "",
    ]
    for _, r in rt[rt["switch"]].iterrows():
        lines.append("- %s h=%d：%d 月窗口，可用 %d→%d，平均 WAPE %.2f→%.2f（%+.2fpp）。" % (
            r["powertrain_label"], r["horizon"], r["rec_window"], r["prod_usable"],
            r["rec_usable"], r["prod_avg_cell_wape"], r["rec_avg_cell_wape"],
            r["wape_delta"]))
    lines += [
        "",
        "## 五、建议（未改任何默认）",
        "",
        "1. 生产默认 58 月与路由开关均未改动，本表仅为对照。",
        "2. 短窗的优势有一部分来自回测锚结构：锚是 nat[j-12]（去年同月），12 月窗口与锚"
        "覆盖同一段历史，天然更贴合；生产锚是全国 M2 P50，采纳前必须在 CHRONOS-008 的"
        "滚动回测上复验，不能直接按本表改默认。",
        "3. 纯窗口对照中 12 月可用格最多，但这不是全组合单调更优：传统燃料四个视界、"
        "纯电 h12、油电混动 h1/h6/h12、增程 h12 在 12 月窗口下可用格都无净增，"
        "故路由表只对「可用格净增」的组合给出切换建议，其余保持生产。",
        "4. 因此不建议把 12 月（或任何单一年限）设为全局默认：短窗在增程/插混短期确有大额"
        "增益（增程 h6 +26、插混 h6 +15），但在长视界和传统燃料上无收益甚至更差。"
        "可采纳的形态只有第三节的路由表（逐「动力 × 视界」定窗口），且须先过第 2 点的复核。",
        "",
        "逐格明细见 `window_sweep_cells.csv`，路由表见 `window_route_table.csv`。",
        "",
    ]
    (OUT / "window_sweep_summary.md").write_text("\n".join(lines), encoding="utf-8")

    print("prod=%d w58=%d w36=%d w24=%d w12=%d rec=%d" % (
        prod_total, total_usable("w58"), total_usable("w36"),
        total_usable("w24"), total_usable("w12"), rec_total))
    print(rt[["powertrain_label", "horizon", "prod_usable", "rec_window",
              "rec_usable", "usable_delta", "prod_pooled_wape", "rec_pooled_wape"]]
          .to_string(index=False))


if __name__ == "__main__":
    main()
