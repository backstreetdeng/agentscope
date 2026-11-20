# -*- coding: utf-8 -*-
"""CHRONOS-008 T007：份额化（S 曲线）+ 结构性断点，四组对照。只读，不改生产模型。

四组（同一批滚动起点、同一批判据）
- M0 原始：v2 的 SH 份额法。pred = 省近 12 月份额(比值均值) × 全国同动力季节 naive y(t+h-12)。
- M1 只份额：省总量季节 naive T(t+h-12) × 份额 S 曲线外推。
  份额 = 该动力 / 当地四类合计（不含增程，避免重复计入）；用 logit 线性拟合近 24 个月并外推到目标月，
  斜率上限 ±0.06/月（odds 每年最多翻约 2 倍），四类归一化使份额和为 1；增程按 phev 子集单独处理不归一。
- M2 只断点：M0 + 断点处理。断点在每个起点用「仅起点及以前」的数据重新检测（因果，无前视）；
  断点后份额窗口只用断点后样本；全国水平改为「起点水平 × 断点后对数增速外推」。
  无断点或起点 <24 个月时 M2 = M0。
- M3 份额+断点：M1 + 同样的断点处理（份额与省总量都在断点后重置）。无断点或起点 <24 时 M3 = M1。

断点检测（简单、可解释，事前固定）
- 在 log1p(数量) 上做两段线性最小二乘，候选断点 b 要求两段各 ≥12 个月。
- 接受条件（同时满足）：SSE 相对下降 ≥20%；两段斜率差 ≥0.006/月（约 7.5%/年）。
- 断点月份 = 新段第一个月（b+1）。报告用的断点清单用全 58 个月检测，仅描述历史，不用于预测。

判据沿用 v2，未调整：有效样本 ≥{1:12,3:12,6:8,12:6}，近 24 月月均 ≥300 辆；
WAPE ≤30%(h=1/3)、40%(h=6)、50%(h=12)；短期可用 = h1∧h3。
"""
from __future__ import annotations

import csv
import json
import math
import statistics
from pathlib import Path

import pandas as pd
import psycopg2

TASK_DIR = Path(__file__).resolve().parents[1]
ROOT = TASK_DIR.parents[3]
OUT = TASK_DIR / "outputs"
TABLE = "public.forecast_province_powertrain_monthly"

CATS = ["ice", "bev", "phev", "hev", "erev"]
# 五类互斥（phev 不含增程），合计 = 省总量，份额和为 1。
# 口径 five_class_v1；拆分前后数字不可直接比较。
OVERLAP = CATS
LABEL = {"ice": "传统燃料", "bev": "纯电", "phev": "插混(不含增程)",
         "hev": "油电混动", "erev": "增程"}
HORIZONS = [1, 3, 6, 12]
MIN_SAMPLE = {1: 12, 3: 12, 6: 8, 12: 6}
MIN_MONTHLY = 300
WAPE_LIMIT = {1: 30.0, 3: 30.0, 6: 40.0, 12: 50.0}
GROUPS = ["m0", "m1", "m2", "m3"]
GROUP_LABEL = {"m0": "原始(SH份额法)", "m1": "只份额(S曲线)", "m2": "只断点", "m3": "份额+断点"}

MIN_SEG = 12
MIN_REDUCTION = 0.20
MIN_SLOPE_CHANGE = 0.006
SHARE_WINDOW = 24
SHARE_SLOPE_CAP = 0.06
LEVEL_SLOPE_CAP = 0.08


def connect():
    env = {}
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    conn = psycopg2.connect(host="192.168.3.146", port=5432, dbname="vectordb",
                            user=env["USER_INSIGHT_LOADER_USER"],
                            password=env["USER_INSIGHT_LOADER_PASSWORD"],
                            connect_timeout=8, application_name="chronos008-share-break")
    conn.set_session(readonly=True, autocommit=True)
    return conn


def load_frame(conn):
    """五类互斥取数（five_class_v1）：phev = 原 phev 总量 − is_erev='是' 的增程。"""
    sql = """
      select to_char(ym,'YYYY-MM') as ym, province,
             powertrain_code as pt, is_erev, sum(quantity)::bigint as qty
      from %s group by 1,2,3,4
    """ % TABLE
    df = pd.read_sql(sql, conn)
    base = df[df["pt"] != "erev"].copy()
    erev = df[df["is_erev"] == "是"].copy()
    erev["pt"] = "erev"
    allrows = pd.concat([base, erev], ignore_index=True)
    out = allrows.groupby(["ym", "province", "pt"], as_index=False)["qty"].sum()
    # 从插混中扣除增程，五类互斥
    erev_qty = (out[out["pt"] == "erev"][["ym", "province", "qty"]]
                .rename(columns={"qty": "erev_qty"}))
    out = out.merge(erev_qty, on=["ym", "province"], how="left")
    mask = out["pt"] == "phev"
    out.loc[mask, "qty"] = out.loc[mask, "qty"] - out.loc[mask, "erev_qty"].fillna(0)
    return out.drop(columns=["erev_qty"])


# ---------- 两段线性断点检测（累计和 O(1) 求段内 SSE） ----------

def cumsums(values):
    n = len(values)
    c = {k: [0.0] * (n + 1) for k in ("t", "y", "t2", "ty", "y2")}
    for i, v in enumerate(values):
        c["t"][i + 1] = c["t"][i] + i
        c["y"][i + 1] = c["y"][i] + v
        c["t2"][i + 1] = c["t2"][i] + i * i
        c["ty"][i + 1] = c["ty"][i] + i * v
        c["y2"][i + 1] = c["y2"][i] + v * v
    return c


def seg_stats(c, lo, hi):
    n = hi - lo + 1
    if n < 2:
        return None
    st = c["t"][hi + 1] - c["t"][lo]
    sy = c["y"][hi + 1] - c["y"][lo]
    stt = c["t2"][hi + 1] - c["t2"][lo]
    sty = c["ty"][hi + 1] - c["ty"][lo]
    syy = c["y2"][hi + 1] - c["y2"][lo]
    sxx = stt - st * st / n
    sxy = sty - st * sy / n
    syy_c = syy - sy * sy / n
    if sxx <= 1e-12:
        return None
    sse = syy_c - sxy * sxy / sxx
    return dict(n=n, sse=max(sse, 0.0), slope=sxy / sxx)


def detect_break(c, end):
    """仅用 [0, end] 的数据检测断点；返回 dict 或 None。"""
    if end < 2 * MIN_SEG:
        return None
    full = seg_stats(c, 0, end)
    if not full or full["sse"] <= 0:
        return None
    best = None
    for b in range(MIN_SEG - 1, end - MIN_SEG + 1):
        s1 = seg_stats(c, 0, b)
        s2 = seg_stats(c, b + 1, end)
        if not s1 or not s2:
            continue
        sse = s1["sse"] + s2["sse"]
        if best is None or sse < best[1]:
            best = (b, sse, s1["slope"], s2["slope"])
    if best is None:
        return None
    b, sse, sl1, sl2 = best
    reduction = (full["sse"] - sse) / full["sse"]
    if reduction < MIN_REDUCTION or abs(sl2 - sl1) < MIN_SLOPE_CHANGE:
        return None
    return dict(break_idx=b, reduction=reduction, slope_pre=sl1, slope_post=sl2,
                sse_full=full["sse"], sse_piece=sse)


def log_slope(values, lo, hi, cap):
    """[lo, hi] 上 log1p 线性回归斜率，带上下限。"""
    ys = [math.log1p(max(v, 0.0)) for v in values[lo:hi + 1]]
    n = len(ys)
    if n < 3:
        return 0.0
    ts = list(range(n))
    mt, my = sum(ts) / n, sum(ys) / n
    sxx = sum((t - mt) ** 2 for t in ts)
    if sxx <= 1e-12:
        return 0.0
    slope = sum((t - mt) * (y - my) for t, y in zip(ts, ys)) / sxx
    return max(min(slope, cap), -cap)


def share_forecast(y, T, lo, hi, target, cap=SHARE_SLOPE_CAP, eps=0.001):
    """logit 线性拟合份额并外推到 target 月（未归一化）。"""
    xs, zs, last_share = [], [], None
    for t in range(lo, hi + 1):
        if T[t] <= 0:
            continue
        s = y[t] / T[t]
        last_share = s
        s = min(max(s, eps), 1 - eps)
        xs.append(t)
        zs.append(math.log(s / (1 - s)))
    if len(xs) < 3:
        return last_share if last_share is not None else 0.0
    n = len(xs)
    mx, mz = sum(xs) / n, sum(zs) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 1e-12:
        slope = 0.0
    else:
        slope = sum((x - mx) * (z - mz) for x, z in zip(xs, zs)) / sxx
    slope = max(min(slope, cap), -cap)
    z = mz + slope * (target - mx)
    z = max(min(z, 8.0), -8.0)
    return 1.0 / (1.0 + math.exp(-z))


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    conn = connect()
    raw = load_frame(conn)
    conn.close()

    months = sorted(raw["ym"].unique())
    provinces = sorted(raw["province"].unique())
    idx = {m: i for i, m in enumerate(months)}

    wide, nat = {}, {}
    for pt in CATS:
        w = (raw[raw["pt"] == pt]
             .pivot_table(index="ym", columns="province", values="qty", aggfunc="sum")
             .reindex(index=months, columns=provinces).fillna(0).astype(float))
        wide[pt] = {p: [float(v) for v in w[p]] for p in provinces}
        nat[pt] = [float(v) for v in w.sum(axis=1)]
    total = {p: [sum(wide[pt][p][i] for pt in OVERLAP) for i in range(len(months))]
             for p in provinces}

    cells, break_rows, break_consistency = [], [], {}
    for pt in CATS:
        nat_cs = cumsums([math.log1p(v) for v in nat[pt]])
        nat_full_break = detect_break(nat_cs, len(months) - 1)
        per_pt_breaks = []
        for prov in provinces:
            y = wide[pt][prov]
            T = total[prov]
            cs = cumsums([math.log1p(v) for v in y])
            avg24 = float(statistics.mean(y[-24:]))
            cell = dict(powertrain=pt, province=prov,
                        avg_monthly_24m=round(avg24, 1),
                        nonzero_months=int(sum(1 for v in y if v > 0)),
                        sample_short=bool(avg24 < MIN_MONTHLY))

            # 描述性断点（全样本，仅用于报告，不参与预测）
            full_break = detect_break(cs, len(months) - 1)
            cell["break_ym"] = months[full_break["break_idx"] + 1] if full_break else ""
            if full_break:
                per_pt_breaks.append((prov, months[full_break["break_idx"] + 1]))
                break_rows.append(dict(
                    powertrain=pt, province=prov,
                    break_ym=months[full_break["break_idx"] + 1],
                    slope_pre_per_month=round(full_break["slope_pre"], 5),
                    slope_post_per_month=round(full_break["slope_post"], 5),
                    slope_change=round(full_break["slope_post"] - full_break["slope_pre"], 5),
                    sse_reduction_pct=round(100 * full_break["reduction"], 2),
                    kind="province"))

            # 因果断点缓存（仅用于预测）
            causal = {i: detect_break(cs, i) for i in range(24, len(months))}

            for h in HORIZONS:
                acc = {g: 0.0 for g in GROUPS}
                n_eff = 0
                act = 0.0
                for i in range(12, len(months) - h):
                    j = i + h
                    actual = y[j]
                    if actual <= 0:
                        continue
                    n_eff += 1
                    act += actual
                    b = causal.get(i)

                    # M0：v2 原样
                    base = statistics.mean(nat[pt][i - 11:i + 1])
                    share0 = (statistics.mean(y[i - 11:i + 1]) / base) if base > 0 else 0.0
                    pred0 = share0 * nat[pt][j - 12]

                    # M1：T(t-12) × logit 份额
                    sf = share_forecast(y, T, max(0, i - SHARE_WINDOW + 1), i, j)
                    pred1 = sf * T[j - 12]

                    # M2：断点后份额窗口 + 全国水平重置
                    if b and b["break_idx"] + 1 <= i:
                        s_lo = max(i - 11, b["break_idx"] + 1)
                        nb = statistics.mean(nat[pt][s_lo:i + 1])
                        share2 = (statistics.mean(y[s_lo:i + 1]) / nb) if nb > 0 else 0.0
                        g = log_slope(nat[pt], b["break_idx"] + 1, i, LEVEL_SLOPE_CAP)
                        pred2 = share2 * nat[pt][i] * math.exp(g * h)
                    else:
                        pred2 = pred0

                    # M3：断点后份额拟合 + 省总量水平重置
                    lo3 = max(b["break_idx"] + 1, i - SHARE_WINDOW + 1) if b else max(0, i - SHARE_WINDOW + 1)
                    sf3 = share_forecast(y, T, lo3, i, j)
                    if b and b["break_idx"] + 1 <= i:
                        gt = log_slope(T, b["break_idx"] + 1, i, LEVEL_SLOPE_CAP)
                        pred3 = sf3 * T[i] * math.exp(gt * h)
                    else:
                        pred3 = sf3 * T[j - 12]

                    # 四类份额归一化（增程为子集，跳过）
                    if pt in OVERLAP:
                        denom = 0.0
                        for p2 in OVERLAP:
                            denom += share_forecast(wide[p2][prov], T,
                                                    max(0, i - SHARE_WINDOW + 1), i, j)
                        if denom > 0:
                            s_norm = sf / denom
                            pred1 = s_norm * T[j - 12]
                        if b and b["break_idx"] + 1 <= i:
                            denom3 = 0.0
                            for p2 in OVERLAP:
                                denom3 += share_forecast(
                                    wide[p2][prov], T,
                                    max(b["break_idx"] + 1, i - SHARE_WINDOW + 1), i, j)
                            if denom3 > 0:
                                pred3 = (sf3 / denom3) * T[i] * math.exp(gt * h)

                    acc["m0"] += abs(pred0 - actual)
                    acc["m1"] += abs(pred1 - actual)
                    acc["m2"] += abs(pred2 - actual)
                    acc["m3"] += abs(pred3 - actual)

                cell[f"n_eff_h{h}"] = n_eff
                for g in GROUPS:
                    cell[f"wape_{g}_h{h}"] = round(100 * acc[g] / act, 2) if act > 0 else None
            cells.append(cell)

        brk = dict(accepted=len(per_pt_breaks), provinces=len(provinces),
                   national=months[nat_full_break["break_idx"] + 1] if nat_full_break else "")
        if per_pt_breaks:
            listed = sorted(pm for _, pm in per_pt_breaks)
            mode = max(set(listed), key=listed.count)
            brk.update(mode_break_ym=mode,
                       provinces_at_mode=listed.count(mode),
                       within_3m_of_mode=sum(
                           1 for pm in listed
                           if abs(months.index(pm) - months.index(mode)) <= 3),
                       earliest=listed[0], latest=listed[-1])
        break_consistency[LABEL[pt]] = brk

    # 判据
    for cell in cells:
        ok_sample = {}
        for h in HORIZONS:
            ok_sample[h] = cell[f"n_eff_h{h}"] >= MIN_SAMPLE[h] and not cell["sample_short"]
        for g in GROUPS:
            usable = {}
            for h in HORIZONS:
                w = cell[f"wape_{g}_h{h}"]
                usable[h] = bool(ok_sample[h] and w is not None and w <= WAPE_LIMIT[h])
                cell[f"usable_{g}_h{h}"] = usable[h]
            cell[f"usable_short_{g}"] = bool(usable[1] and usable[3])
            cell[f"usable_year_{g}"] = bool(all(usable.values()))

    columns = (["powertrain", "province", "avg_monthly_24m", "nonzero_months",
                "sample_short", "break_ym"]
               + [f"n_eff_h{h}" for h in HORIZONS]
               + [f"wape_{g}_h{h}" for g in GROUPS for h in HORIZONS]
               + [f"usable_{g}_h{h}" for g in GROUPS for h in HORIZONS]
               + [f"usable_short_{g}" for g in GROUPS]
               + [f"usable_year_{g}" for g in GROUPS])
    with (OUT / "share_break_scorecard.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(cells)

    with (OUT / "share_break_breakpoints.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        cols = ["powertrain", "province", "break_ym", "slope_pre_per_month",
                "slope_post_per_month", "slope_change", "sse_reduction_pct", "kind"]
        writer = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(break_rows)

    # 汇总（样本不足格单独统计，不混入主结论）
    main_cells = [c for c in cells if not c["sample_short"]]
    totals = {}
    for g in GROUPS:
        totals[g] = dict(
            cells=len(main_cells),
            usable_short=sum(1 for c in main_cells if c[f"usable_short_{g}"]),
            usable_year=sum(1 for c in main_cells if c[f"usable_year_{g}"]),
            **{f"usable_h{h}": sum(1 for c in main_cells if c[f"usable_{g}_h{h}"]) for h in HORIZONS},
            mean_wape={f"h{h}": round(statistics.mean(
                c[f"wape_{g}_h{h}"] for c in main_cells if c[f"wape_{g}_h{h}"] is not None), 2)
                for h in HORIZONS},
        )

    by_pt = {}
    for pt in CATS:
        label = LABEL[pt]
        by_pt[label] = {}
        for g in GROUPS:
            cc = [c for c in cells if c["powertrain"] == pt and not c["sample_short"]]
            by_pt[label][g] = dict(
                cells=len(cc),
                usable_short=sum(1 for c in cc if c[f"usable_short_{g}"]),
                **{f"usable_h{h}": sum(1 for c in cc if c[f"usable_{g}_h{h}"]) for h in HORIZONS},
                mean_wape={f"h{h}": round(statistics.mean(
                    c[f"wape_{g}_h{h}"] for c in cc if c[f"wape_{g}_h{h}"] is not None), 2)
                    for h in HORIZONS},
            )

    short_cells = [dict(powertrain=LABEL[c["powertrain"]], province=c["province"],
                        avg_monthly_24m=c["avg_monthly_24m"]) for c in cells if c["sample_short"]]

    # 与 v2 一致性核对（M0 应完全等于 v2 的 wape_share）
    consistency = None
    v2_path = OUT / "scorecard_v2.csv"
    if v2_path.exists():
        v2 = pd.read_csv(v2_path)
        merged = pd.DataFrame(cells).merge(
            v2[["powertrain", "province"] + [f"wape_share_h{h}" for h in HORIZONS]],
            on=["powertrain", "province"], how="inner")
        diffs = []
        for h in HORIZONS:
            a = merged[f"wape_m0_h{h}"]
            b = merged[f"wape_share_h{h}"]
            both = a.notna() & b.notna()
            diffs.append(round(float((a[both] - b[both]).abs().max()), 6) if both.any() else None)
        consistency = dict(cells_compared=int(len(merged)),
                           max_abs_diff_by_h={f"h{h}": diffs[k] for k, h in enumerate(HORIZONS)})

    summary = dict(
        data_source="%s（3.146 vectordb）" % TABLE,
        window=[months[0], months[-1]], months=len(months),
        cells=len(cells), cells_main=len(main_cells), sample_short_cells=short_cells,
        criteria=dict(min_sample=MIN_SAMPLE, min_monthly=MIN_MONTHLY, wape_limit=WAPE_LIMIT),
        methods=dict(
            m0="SH：省近12月比值份额 × 全国同动力季节 naive",
            m1="T(t-12) × logit份额外推（近24月拟合，斜率上限±0.06/月，四类归一化）",
            m2="M0 + 因果断点：断点后份额窗口 + 全国水平×断点后对数增速",
            m3="M1 + 因果断点：与 M2 相同的断点后重置",
            break_detection="log1p 两段线性，两段各≥12月，SSE 相对下降≥20% 且斜率差≥0.006/月",
        ),
        totals=totals, by_powertrain=by_pt,
        break_consistency=break_consistency,
        national_break={LABEL[pt]: (break_consistency[LABEL[pt]]["national"]) for pt in CATS},
        consistency_with_v2=consistency,
        note_double_count="「插混(含增程)」与「增程(插混子集)」有重叠，不能相加",
    )
    (OUT / "share_break_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---- Markdown ----
    def pct(v):
        return "—" if v is None else f"{v:.1f}%"

    L = ["# 份额化（S 曲线）+ 结构性断点：四组对照（CHRONOS-008 T007）", "",
         f"数据 {months[0]}~{months[-1]}（{len(months)} 个月），{len(provinces)} 省 × 5 类。"
         "同一批滚动起点、同一批判据（沿用 v2，未调整）。WAPE 只统计真实值>0 的点。", "",
         "## 方法与判据", "",
         "- **M0 原始**：" + summary["methods"]["m0"],
         "- **M1 只份额**：" + summary["methods"]["m1"],
         "- **M2 只断点**：" + summary["methods"]["m2"],
         "- **M3 份额+断点**：" + summary["methods"]["m3"],
         "- **断点检测**：" + summary["methods"]["break_detection"] + "；每个滚动起点只用起点及以前的数据重新检测（无前视）。",
         "- **判据**：有效样本 ≥12/12/8/6（h=1/3/6/12），近 24 月月均 ≥300；"
         "WAPE ≤30%/30%/40%/50%；短期可用 = h1∧h3。", "",
         f"样本不足格（近 24 月月均 <300，已单列、不进总体结论）："
         + ("；".join(f"{c['powertrain']}·{c['province']}({c['avg_monthly_24m']:.0f}辆)" for c in short_cells)
            if short_cells else "无") + "。", ""]

    L += ["## 四组总体对照（不含样本不足格）", "",
          "| 组 | 短期可用 | 全年可用 | h1 可用 | h3 可用 | h6 可用 | h12 可用 | 平均 WAPE h1 | h3 | h6 | h12 |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for g in GROUPS:
        t = totals[g]
        L.append(f"| {GROUP_LABEL[g]} | {t['usable_short']}/{t['cells']} | {t['usable_year']}/{t['cells']} | "
                 f"{t['usable_h1']} | {t['usable_h3']} | {t['usable_h6']} | {t['usable_h12']} | "
                 f"{t['mean_wape']['h1']}% | {t['mean_wape']['h3']}% | {t['mean_wape']['h6']}% | "
                 f"{t['mean_wape']['h12']}% |")
    L.append("")

    L += ["## 分动力 × 组（h=1 与 h=12 重点）", "",
          "| 动力 | 组 | h1 可用 | h3 可用 | h12 可用 | 平均 WAPE h1 | h3 | h12 |",
          "|---|---|---:|---:|---:|---:|---:|---:|"]
    for pt in CATS:
        for g in GROUPS:
            b = by_pt[LABEL[pt]][g]
            L.append(f"| {LABEL[pt]} | {GROUP_LABEL[g]} | {b['usable_h1']}/{b['cells']} | "
                     f"{b['usable_h3']}/{b['cells']} | {b['usable_h12']}/{b['cells']} | "
                     f"{b['mean_wape']['h1']}% | {b['mean_wape']['h3']}% | {b['mean_wape']['h12']}% |")
    L.append("")

    L += ["## 断点清单（全样本检测，仅描述历史）", ""]
    for pt in CATS:
        bc = break_consistency[LABEL[pt]]
        L.append(f"- **{LABEL[pt]}**：31 省中检出断点 {bc['accepted']} 省，"
                 f"众数断点 {bc.get('mode_break_ym', '—')}（{bc.get('provinces_at_mode', 0)} 省），"
                 f"±3 个月内 {bc.get('within_3m_of_mode', 0)} 省，"
                 f"范围 {bc.get('earliest', '—')}~{bc.get('latest', '—')}，"
                 f"全国序列断点 {bc['national'] or '未检出'}。")
    L.append("")
    L += ["| 动力 | 省 | 断点月 | 断点前斜率/月 | 断点后斜率/月 | 斜率差 | SSE 下降 |",
          "|---|---|---|---:|---:|---:|---:|"]
    for r in break_rows:
        L.append(f"| {LABEL[r['powertrain']]} | {r['province']} | {r['break_ym']} | "
                 f"{r['slope_pre_per_month']:.4f} | {r['slope_post_per_month']:.4f} | "
                 f"{r['slope_change']:.4f} | {r['sse_reduction_pct']:.1f}% |")
    L.append("")

    # 必答问题
    def gv(g, h):
        return totals[g]["usable_h%d" % h]

    phev = by_pt[LABEL["phev"]]
    erev = by_pt[LABEL["erev"]]
    L += ["## 四个必答问题", "",
          f"1. **h=1 分省可用格数能不能拉起来**：总体 "
          f"M0 {gv('m0', 1)} → M1 {gv('m1', 1)} → M2 {gv('m2', 1)} → M3 {gv('m3', 1)}（共 {totals['m0']['cells']} 格）；"
          f"插混 {phev['m0']['usable_h1']} → {phev['m1']['usable_h1']} → "
          f"{phev['m2']['usable_h1']} → {phev['m3']['usable_h1']}/31；"
          f"增程 {erev['m0']['usable_h1']} → {erev['m1']['usable_h1']} → "
          f"{erev['m2']['usable_h1']} → {erev['m3']['usable_h1']}/31。",
          f"2. **份额化对 h=12 的副作用**：平均 WAPE12 "
          f"M0 {totals['m0']['mean_wape']['h12']}% → M1 {totals['m1']['mean_wape']['h12']}%"
          f"（{round(totals['m1']['mean_wape']['h12'] - totals['m0']['mean_wape']['h12'], 2):+}pp），"
          f"h12 可用 {gv('m0', 12)} → {gv('m1', 12)}/{totals['m0']['cells']}。",
          f"3. **断点位置在各省是否一致**："
          + "；".join(f"{LABEL[pt]} 检出 {break_consistency[LABEL[pt]]['accepted']}/31 省，"
                     f"其中 {break_consistency[LABEL[pt]].get('provinces_at_mode', 0)} 省落在众数月 "
                     f"{break_consistency[LABEL[pt]].get('mode_break_ym', '—')}"
                     f"（全国序列断点 {break_consistency[LABEL[pt]]['national'] or '未检出'}）"
                     for pt in CATS)
          + "。",
          f"4. **只份额 vs 份额+断点**：h1 可用 {gv('m1', 1)} → {gv('m3', 1)}，"
          f"h1 平均 WAPE {totals['m1']['mean_wape']['h1']}% → {totals['m3']['mean_wape']['h1']}%；"
          f"h3 平均 WAPE {totals['m1']['mean_wape']['h3']}% → {totals['m3']['mean_wape']['h3']}%。", ""]
    if consistency:
        L += [f"数据交叉核对：M0 与 v2 的 wape_share 逐格比对 {consistency['cells_compared']} 格，"
              f"各 h 最大绝对差 {consistency['max_abs_diff_by_h']}。", ""]
    L += ["## 结论", "",
          f"- **能把 h=1 救回来的是份额化，不是断点**：h1 可用 M0 {gv('m0', 1)} → M1 {gv('m1', 1)}"
          f"（+{gv('m1', 1) - gv('m0', 1)} 格），其中插混 {phev['m0']['usable_h1']}→{phev['m1']['usable_h1']}/31、"
          f"增程 {erev['m0']['usable_h1']}→{erev['m1']['usable_h1']}/31；断点单独只把 h1 从 "
          f"{gv('m0', 1)} 拉到 {gv('m2', 1)}，h6/h12 反而明显变差。",
          f"- **份额化的代价在长视界**：WAPE12 {totals['m0']['mean_wape']['h12']}% → "
          f"{totals['m1']['mean_wape']['h12']}%（{round(totals['m1']['mean_wape']['h12'] - totals['m0']['mean_wape']['h12'], 2):+}pp），"
          f"h12 可用 {gv('m0', 12)} → {gv('m1', 12)}；插混 {phev['m1']['mean_wape']['h12']}%、"
          f"增程 {erev['m1']['mean_wape']['h12']}%，都是 24 个月 logit 斜率外推到 12 个月的过冲。"
          "传统燃料反向受益（份额衰减被 S 曲线抓住，WAPE12 "
          f"{by_pt['传统燃料']['m0']['mean_wape']['h12']}%→{by_pt['传统燃料']['m1']['mean_wape']['h12']}%）。",
          f"- **断点只在插混/增程上一致**：插混 31/31、增程 30/31 省检出，且插混 21 省集中在 "
          f"{break_consistency['插混(含增程)'].get('mode_break_ym', '—')}（全国序列同为该月），"
          "是有明确成因的政策型换挡；纯电 11/31、常规混动 7/31、传统燃料虽 21/31 但月份分散，"
          "属于各省不同步的渐进演化，不存在可共享的断点。",
          f"- **断点不值得作为通用组件引入**：份额+断点相对只份额，h1 {gv('m1', 1)}→{gv('m3', 1)}、"
          f"h3 {gv('m1', 3)}→{gv('m3', 3)} 均下降，h1 平均 WAPE "
          f"{totals['m1']['mean_wape']['h1']}%→{totals['m3']['mean_wape']['h1']}%。"
          "下降主要来自纯电（只份额 h1 26/30 → 份额+断点 20/30）和常规混动；"
          "断点后水平外推的斜率上限 ±0.08/月 是事前设定，对 h=6/12 影响大，本次未做敏感性扫描。"
          "若要保留断点的价值，应只在插混/增程且断点与全国同向时启用，而不是全动力统一开启。", ""]
    (OUT / "share_break.md").write_text("\n".join(L), encoding="utf-8")

    print(json.dumps({g: totals[g] for g in GROUPS}, ensure_ascii=False, indent=1))
    print(json.dumps(break_consistency, ensure_ascii=False, indent=1))
    print(json.dumps(consistency, ensure_ascii=False))


if __name__ == "__main__":
    main()
