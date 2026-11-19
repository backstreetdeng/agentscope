# -*- coding: utf-8 -*-
"""CHRONOS-008 T010：四窗口对照，用 58 个月（2022-01~2026-10）重跑。

与 T002（window_compare.py，34 个月）的区别
- 数据源改为已入库的 3.146 `public.forecast_province_powertrain_monthly`（58 个月）。
- 分省层窗口：24 / 36 / 全明细（2022-01 起）；**60 仍 N/A（58<60）**。
  34 个月版里 N/A 的两项——36 月窗口、h=12——现在都能评估。
- 同一 h 下三档窗口共用起点：取最长固定窗口（36）的起点，即 i≥35。
  h=12 时目标月 j=i+12≤57 → i≤45，可用起点 35..45（11 个）。
- 全国层仍读 retail_monthly.csv（178 个月），口径与 34 个月版完全一致，
  重跑只为在同一次执行里给出对照，数字应与旧版逐格相同。

两个模型（与旧版相同，不改生产模型）
- M1 同月份历史均值：ŷ = 窗口内同月序观测均值。
- M2 季节指数 × 近 6 月水平：ŷ = 近 6 月均值 × 窗口内该月序占比。
  58 个月下 M1 的「24 月 vs 全明细」不再恒等（见 md 的说明），M2 仍是主口径。

判据（事前沿用，不因结果调整）
- WAPE = Σ|误差|/Σ|真实值|，只统计真实值>0 的评估点。
- 分动力一类 = 四类合计口径（ice/bev/phev/hev，phev 含增程，不另拆增程，
  与 T001/T002 的四窗口口径一致）。
"""
from __future__ import annotations

import csv
import json
import statistics
from pathlib import Path

import pandas as pd
import psycopg2

TASK_DIR = Path(__file__).resolve().parents[1]
ROOT = TASK_DIR.parents[3]
OUT = TASK_DIR / "outputs"
DATA_DIR = TASK_DIR.parents[2] / "data"
NAT = DATA_DIR / "retail_monthly.csv"
TABLE = "public.forecast_province_powertrain_monthly"

TYPES = ["ice", "bev", "phev", "hev"]
LABEL = {"total": "总量", "ice": "传统燃料", "bev": "纯电", "phev": "插混(含增程)",
         "hev": "常规混动"}
HORIZONS = [1, 3, 6, 12]
TIER_ORDER = ["大省(>=5%)", "中部(2-5%)", "小省(<2%)"]
LEVEL_LEN = 6
PROV_COMMON_START = 35          # 36 月窗口的最短起点
PROV_WINDOWS = ["24", "36", "全明细"]
PROV_WINDOW_LABEL = {"24": "24月", "36": "36月", "全明细": "全明细(2022-01起)"}
NAT_WINDOWS = ["24", "36", "60", "全历史"]
NAT_COMMON_START = 59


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
                            connect_timeout=8, application_name="chronos008-window-v2")
    conn.set_session(readonly=True, autocommit=True)
    return conn


def load_frame(conn):
    sql = """
      select to_char(ym,'YYYY-MM') as ym, province,
             powertrain_code as pt, sum(quantity)::bigint as qty
      from %s group by 1,2,3
    """ % TABLE
    df = pd.read_sql(sql, conn)
    df["qty"] = df["qty"].astype(float)
    return df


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


def summarize(rows, key, h, base="24", other="全明细"):
    a = [r[f"{key}_{base}_h{h}"] for r in rows if r[f"{key}_{base}_h{h}"] is not None]
    b = [r[f"{key}_{other}_h{h}"] for r in rows if r[f"{key}_{other}_h{h}"] is not None]
    both = [(r[f"{key}_{base}_h{h}"], r[f"{key}_{other}_h{h}"]) for r in rows
            if r[f"{key}_{base}_h{h}"] is not None
            and r[f"{key}_{other}_h{h}"] is not None]
    return dict(
        cells=len(a),
        mean_base=round(statistics.mean(a), 2) if a else None,
        mean_other=round(statistics.mean(b), 2) if b else None,
        delta=round(statistics.mean(a) - statistics.mean(b), 2) if both else None,
        wins_base=sum(1 for x, y in both if x < y),
        wins_other=sum(1 for x, y in both if y < x),
        both=len(both),
    )


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    conn = connect()
    raw = load_frame(conn)
    conn.close()

    prov_months = sorted(raw["ym"].unique())
    provinces = sorted(raw["province"].unique())
    n_months = len(prov_months)

    last12 = prov_months[-12:]
    # 按四类合计计算省份规模（本表 pt 只有 ice/bev/phev/hev，erev 是 phev 子集）
    totals = raw[raw["ym"].isin(last12) & raw["pt"].isin(TYPES)] \
        .groupby("province")["qty"].sum()
    nat_all = float(totals.sum())
    prov_tier = {p: tier(float(totals.get(p, 0.0)) / nat_all) for p in provinces}

    windows = {"24": fixed(24), "36": fixed(36), "全明细": expanding}

    prov_rows = []
    for pt in TYPES:
        wide = (raw[raw["pt"] == pt]
                .pivot_table(index="ym", columns="province", values="qty", aggfunc="sum")
                .reindex(index=prov_months, columns=provinces)
                .fillna(0).astype(float))
        for prov in provinces:
            series = wide[prov].astype(float).reset_index(drop=True)
            r1 = eval_series(series, prov_months, windows, PROV_COMMON_START, pred_m1)
            r2 = eval_series(series, prov_months, windows, PROV_COMMON_START, pred_m2)
            row = dict(powertrain=pt, province=prov, tier=prov_tier[prov])
            for tag, res in (("m1", r1), ("m2", r2)):
                for w in PROV_WINDOWS:
                    for h in HORIZONS:
                        row[f"{tag}_wape_{w}_h{h}"] = res[w][h]["wape"]
                        row[f"{tag}_n_eff_h{h}"] = res[w][h]["n_eff"]
            prov_rows.append(row)

    with (OUT / "window_compare_v2_province.csv").open(
            "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(prov_rows[0].keys()))
        writer.writeheader()
        writer.writerows(prov_rows)

    # ---------- 全国层（与 34 个月版同口径，数字应逐格一致） ----------
    nat = pd.read_csv(NAT).sort_values("ym").reset_index(drop=True)
    nat_months = list(nat["ym"])
    nat_windows = {"24": fixed(24), "36": fixed(36), "60": fixed(60), "全历史": expanding}

    nat_rows, nat_core, nat_recent = [], {}, {}
    for pt in ["total"] + TYPES:
        series = nat[pt].astype(float)
        for tag, model in (("m1", pred_m1), ("m2", pred_m2)):
            nat_core[(tag, pt)] = eval_series(
                series, nat_months, nat_windows, NAT_COMMON_START, model)
            nat_recent[(tag, pt)] = eval_series(
                series, nat_months, nat_windows, NAT_COMMON_START, model,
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
    with (OUT / "window_compare_v2_national.csv").open(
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
                f"h{h}": {
                    "24_vs_36": summarize(rows, key, h, "24", "36"),
                    "24_vs_full": summarize(rows, key, h, "24", "全明细"),
                    "36_vs_full": summarize(rows, key, h, "36", "全明细"),
                } for h in HORIZONS}
        for t in TIER_ORDER:
            rows = [r for r in prov_rows if r["tier"] == t]
            block["by_tier"][t] = dict(
                provinces=len({r["province"] for r in rows}),
                **{f"h{h}": {
                    "24_vs_36": summarize(rows, key, h, "24", "36"),
                    "24_vs_full": summarize(rows, key, h, "24", "全明细"),
                } for h in HORIZONS})
        return block

    summary = dict(
        data=dict(province=TABLE + "（3.146 vectordb）",
                  national=str(NAT.relative_to(ROOT)),
                  province_span=[prov_months[0], prov_months[-1]],
                  province_months=n_months),
        criteria=dict(
            horizons=HORIZONS, level_len=LEVEL_LEN,
            province_windows=PROV_WINDOW_LABEL,
            province_unavailable=["60"],
            province_common_origins_start=prov_months[PROV_COMMON_START],
            national_windows=NAT_WINDOWS,
            note=("同一 h 下三档窗口共用起点 i≥35；分省层 h=12 可用起点 "
                  f"{prov_months[PROV_COMMON_START]}~{prov_months[-13]}；"
                  "60 月窗口在 58 个月上仍 N/A，不做插补"),
        ),
        province_h12_available=True,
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

    (OUT / "window_compare_v2_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------- 可读产物 ----------
    def pct(v):
        return "—" if v is None else f"{v:.2f}%"

    def num(v):
        return "—" if v is None else f"{v:+.2f}"

    lines = [
        "# 训练窗口对照（58 个月重跑，CHRONOS-008 T010）", "",
        f"数据：3.146 `{TABLE}`，{prov_months[0]}~{prov_months[-1]} 共 {n_months} 个月、"
        f"{len(provinces)} 省。误差 WAPE，只统计真实值>0 的评估点。", "",
        "**主口径 M2**：ŷ = 近 6 月均值 × 窗口内该月序占比（窗口影响季节形状）。",
        "**辅助 M1**：ŷ = 窗口内同月序均值。", "",
        "同一 h 下三档窗口共用起点（i≥35，即 "
        f"{prov_months[PROV_COMMON_START]} 起），目标月一致。", "",
        "## 零、与 34 个月版相比，哪些 N/A 补上了", "",
        "| 项 | 34 个月版（T002） | 58 个月版（本次） |",
        "|---|---|---|",
        "| 分省 36 月窗口 | N/A（34<36） | **可取** |",
        "| 分省 h=12 | N/A（需 37 个月） | **可取**（11 个起点） |",
        "| 分省 60 月窗口 | N/A | 仍 N/A（58<60） |",
        "| 分省全历史 | 等价于 24 月 | 独立可取（36~58 个月） |",
        "",
        "M1 在 34 个月版上与 24 月窗口数学等价；58 个月下不再等价：起点 i≥36 时，"
        "窗口外的同月序月份（如 2022-01）其配对月份已落到 24 月窗口之外，均值会变。",
        "因此本次 M1 的窗口差异也是真实差异，不再是恒 0。",
        "",
        "**注意**：本次 24 月列的起点是 2024-12（为与 36 月窗口对齐），"
        "旧版 T002 的 24 月列起点是 2023-12，两者起点集不同，**不可逐格直接对比**；",
        "可比的是各自版本内部「同一 h、不同窗口」的差。",
        "",
        "## 一、分省 × 动力（M2）", "",
        "| 动力 | h | 24月 | 36月 | 全明细 | Δ(24−36) | Δ(24−全) | 24胜/36胜/全胜 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    def wins3(rows, h):
        out = [0, 0, 0]
        for r in rows:
            vals = [r[f"m2_wape_{w}_h{h}"] for w in PROV_WINDOWS]
            if any(v is None for v in vals):
                continue
            best = min(vals)
            if vals.count(best) == 1:
                out[vals.index(best)] += 1
        return out

    for pt in TYPES:
        rows = [r for r in prov_rows if r["powertrain"] == pt]
        for h in HORIZONS:
            a36 = summary["province_m2"]["by_powertrain"][LABEL[pt]][f"h{h}"]["24_vs_36"]
            af = summary["province_m2"]["by_powertrain"][LABEL[pt]][f"h{h}"]["24_vs_full"]
            w = wins3(rows, h)
            lines.append(
                f"| {LABEL[pt]} | {h} | {pct(a36['mean_base'])} | {pct(a36['mean_other'])} | "
                f"{pct(af['mean_other'])} | {num(a36['delta'])} | {num(af['delta'])} | "
                f"{w[0]}/{w[1]}/{w[2]} |")
    lines += ["", "> 说明：Δ = 24 月 −（对照窗口），负值表示 24 月更优；"
              "最后一列按 24 月/36 月/全明细三档谁 WAPE 最低计数（并列不计）。", ""]

    lines += ["### 按省份规模（M2，跨动力合并）", "",
              "| 层级 | 省数 | h | 24月 | 36月 | 全明细 | Δ(24−36) | Δ(24−全) |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for t in TIER_ORDER:
        a0 = summary["province_m2"]["by_tier"][t]
        for h in HORIZONS:
            a36 = a0[f"h{h}"]["24_vs_36"]
            af = a0[f"h{h}"]["24_vs_full"]
            lines.append(f"| {t} | {a0['provinces']} | {h} | {pct(a36['mean_base'])} | "
                         f"{pct(a36['mean_other'])} | {pct(af['mean_other'])} | "
                         f"{num(a36['delta'])} | {num(af['delta'])} |")
    lines += ["", "### 分省层 M1 对照（58 个月下不再是恒 0）", "",
              "| 动力 | h | 24月 | 36月 | 全明细 | Δ(24−36) | Δ(24−全) |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for pt in TYPES:
        for h in HORIZONS:
            a36 = summary["province_m1"]["by_powertrain"][LABEL[pt]][f"h{h}"]["24_vs_36"]
            af = summary["province_m1"]["by_powertrain"][LABEL[pt]][f"h{h}"]["24_vs_full"]
            lines.append(f"| {LABEL[pt]} | {h} | {pct(a36['mean_base'])} | "
                         f"{pct(a36['mean_other'])} | {pct(af['mean_other'])} | "
                         f"{num(a36['delta'])} | {num(af['delta'])} |")

    lines += ["", "## 二、全国层（retail_monthly.csv，178 个月，与 34 个月版同口径）", "",
              f"公共起点从 {nat_months[NAT_COMMON_START]} 起，四档窗口目标月一致；"
              "「2024起」列只用 2024-01 之后的起点，用于剥离 2022-2023 口径断点。", ""]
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

    # ---------- 结论（由数字直接生成） ----------
    def avg3(pt, which):
        a = summary["province_m2"]["by_powertrain"][LABEL[pt]]
        vals = [a[f"h{h}"][which]["mean_base"] for h in (1, 3, 6)]
        return round(statistics.mean(vals), 2)

    def avg_other(pt, which, other):
        a = summary["province_m2"]["by_powertrain"][LABEL[pt]]
        vals = [a[f"h{h}"][which]["mean_other"] for h in (1, 3, 6)]
        return round(statistics.mean(vals), 2)

    lines += ["", "## 三、结论", ""]
    for pt in TYPES:
        s = avg3(pt, "24_vs_36")
        s36 = avg_other(pt, "24_vs_36", "36")
        sf = avg_other(pt, "24_vs_full", "全明细")
        hi = summary["province_m2"]["by_powertrain"][LABEL[pt]]["h12"]["24_vs_full"]
        rec = min((("24月", s), ("36月", s36), ("全明细", sf)), key=lambda kv: kv[1])
        lines.append(
            f"- 分省 × {LABEL[pt]}（h=1/3/6 平均）：24月 {s:.2f}% / 36月 {s36:.2f}% / "
            f"全明细 {sf:.2f}%，**{rec[0]}最优**；h=12 时 24月 {pct(hi['mean_base'])} vs "
            f"全明细 {pct(hi['mean_other'])}（Δ {num(hi['delta'])}）。")
    lines += ["",
              "**与 34 个月版对照**：旧版因数据只有 34 个月，36 月窗口与 h=12 都是 N/A，"
              "结论只能是「34 个月不足以检验窗口长度」。本次补齐后，窗口差异第一次可量化；"
              "但 58 个月里 24 月窗口与 36 月窗口仅差 12 个月，仍属短跨度，"
              "**结论按下界读，不当作终局**。60 月窗口依旧 N/A，不做插补。", "",
              "**局限**：分省层 h=12 只有 11 个起点（2024-12~2025-10 起），"
              "单格 WAPE 波动大；表内为各格算术平均，未加权。"]
    (OUT / "window_compare_v2.md").write_text("\n".join(lines), encoding="utf-8")

    print(json.dumps(summary["province_m2"]["by_powertrain"], ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
