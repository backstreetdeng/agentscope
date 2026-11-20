# -*- coding: utf-8 -*-
"""CHRONOS-008 T016：分省 × 动力 Chronos-2 vs LightGBM(M2) 抽样对照（五类口径）。

只出数字：不接生产、不改路由、不写数据库。
口径 five_class_v1：插混不含增程、增程独立成第五类（is_erev='是'）；五类互斥。
拆分前后数字不可直接比较，本脚本另出「新旧口径对比（插混）」。
不含燃料电池乘用车（本数据集 0 行）。

选省规则（事前定，不按结果挑）
- 按近 24 个月五类合计销量分大/中/小；
- 五个省覆盖五类动力且各格近 24 月月均 >= 300 辆；
- 必须包含上海（旧口径插混 h=12 WAPE 97.59% 那格）。
最终：广东、山东（大）；上海、陕西（中）；宁夏（小）。

对照协议（两模型完全一致）
- 数据：3.146 `public.forecast_province_powertrain_monthly`，2022-01~2026-10 共 58 个月。
- 起点：i = 35..56（至少 36 个月上下文），h=1/3/6/12 各自取 i+h <= 57。
- 每格每起点只用 <= 起点月 的信息，无前视。
- 误差 WAPE = Σ|err|/Σactual，只统计 actual>0；判据沿用 CHRONOS-008：
  样本 >= {1:12,3:12,6:8,12:6}、近 24 月月均 >= 300、WAPE <= {1:30,3:30,6:40,12:50}%。

Chronos-2（零样本）
- 单条序列独立预测：每个 (省, 动力) 一条序列，cross_learning=False（默认），
  不传协变量，不做跨序列/跨省信息共享；同一起点内 25 条序列只是同批前向，互不影响。
- 绝对量（辆），不做份额化；上下文 = 起点前全部可用月份（36~57 个点），不截断、不补零。
- 直接输出 12 步，h=1/3/6/12 取同一批预测的第 h 步。

LightGBM（M2 结构，58 个月窗口）
- M2 原设计是「全局 LightGBM 分位数 + 递归多步」，列间滞后特征共享信息；
  分省层生产实际用的是份额/绝对量路由，没有 LightGBM，因此这里按 M2 结构
  在分省 × 动力上重建：每省一个 6 列（total/ice/bev/phev/hev/erev）面板，
  同 M2 的日历/滞后 1,2,3,6,12 + roll3/roll12 特征，alpha=0.5，250 棵树，
  起点前全部可用月份训练（<=58），递归 12 步取 P50。
- 绝对量（辆），不做份额化；每省内部跨动力共享滞后特征（与 Chronos-2 不同，报告写明）。

已知代价
- 两模型都按单类动力独立预测，四类加总 != 省总量；本脚本量化该不一致（不修复）。
"""
from __future__ import annotations

import csv
import json
import os
import statistics
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import psycopg2

os.environ.setdefault("HF_HUB_OFFLINE", "1")

TASK_DIR = Path(__file__).resolve().parents[1]
ROOT = TASK_DIR.parents[3]
OUT = TASK_DIR / "outputs"
TABLE = "public.forecast_province_powertrain_monthly"
MODEL_DIR = ROOT / "forecast-engine" / "_models" / "amazon__chronos-2"

PROVINCES = ["广东", "山东", "上海", "陕西", "宁夏"]
CATS = ["ice", "bev", "phev", "hev", "erev"]
COLS = ["total"] + CATS
LABEL = {"ice": "传统燃料", "bev": "纯电", "phev": "插混(不含增程)",
         "hev": "油电混动", "erev": "增程"}
HORIZONS = [1, 3, 6, 12]
ORIGIN_START = 35
MIN_SAMPLE = {1: 12, 3: 12, 6: 8, 12: 6}
MIN_MONTHLY = 300
WAPE_LIMIT = {1: 30.0, 3: 30.0, 6: 40.0, 12: 50.0}

CNY = {2021: 2, 2022: 2, 2023: 1, 2024: 2, 2025: 1, 2026: 2, 2027: 2, 2028: 1}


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
                            connect_timeout=8, application_name="chronos008-chronos-vs-lgbm")
    conn.set_session(readonly=True, autocommit=True)
    return conn


def load_frame(conn):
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
    # 五类互斥：插混扣除增程
    erev_qty = (out[out["pt"] == "erev"][["ym", "province", "qty"]]
                .rename(columns={"qty": "erev_qty"}))
    out = out.merge(erev_qty, on=["ym", "province"], how="left")
    mask = out["pt"] == "phev"
    out.loc[mask, "qty"] = out.loc[mask, "qty"] - out.loc[mask, "erev_qty"].fillna(0)
    return out.drop(columns=["erev_qty"])


def ym_index(ym):
    y, m = ym.split("-")
    return int(y) * 12 + int(m)


def add_months(ym, k):
    t = ym_index(ym) + k
    y, m = divmod(t - 1, 12)
    return "%04d-%02d" % (y, m + 1)


# ---------------- LightGBM（M2 结构） ----------------
def feature_row(hist, ym, t0):
    y, m = int(ym[:4]), int(ym[5:7])
    f = {
        "month": m,
        "month_sin": np.sin(2 * np.pi * m / 12),
        "month_cos": np.cos(2 * np.pi * m / 12),
        "cny": 1 if CNY.get(y) == m else 0,
        "t": ym_index(ym) - t0,
    }
    for c in COLS:
        s = hist[c].values
        for k in (1, 2, 3, 6, 12):
            f["%s_lag%d" % (c, k)] = s[-k] if len(s) >= k else np.nan
        f["%s_roll3" % c] = float(np.mean(s[-3:]))
        f["%s_roll12" % c] = float(np.mean(s[-12:])) if len(s) >= 12 else np.nan
    return f


def build_training(df):
    t0 = ym_index(df.index[0])
    rows, ys = [], {c: [] for c in COLS}
    for i in range(12, len(df)):
        rows.append(feature_row(df.iloc[:i], df.index[i], t0))
        for c in COLS:
            ys[c].append(float(df[c].iloc[i]))
    return pd.DataFrame(rows), {c: np.asarray(ys[c]) for c in COLS}


def lgbm_path(panel, origin_idx, months, steps=12):
    """用 <= origin 的数据拟合 M2 结构，返回 {h: {col: pred}}。"""
    import lightgbm as lgb

    train = panel.iloc[:origin_idx + 1]
    t0 = ym_index(train.index[0])
    X, ys = build_training(train)
    models = {}
    for col in COLS:
        model = lgb.LGBMRegressor(
            objective="quantile", alpha=0.5, n_estimators=250,
            learning_rate=0.05, num_leaves=7, min_child_samples=8,
            subsample=0.9, colsample_bytree=0.9, random_state=42, verbose=-1)
        model.fit(X, ys[col])
        models[col] = model
    hist = train.copy()
    columns = list(X.columns)
    out = {}
    for k in range(1, steps + 1):
        ym = add_months(months[origin_idx], k)
        x = pd.DataFrame([feature_row(hist, ym, t0)])[columns]
        vals = {c: max(float(models[c].predict(x)[0]), 1.0) for c in COLS}
        out[k] = vals
        hist.loc[ym] = vals
    return out


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    conn = connect()
    raw = load_frame(conn)
    conn.close()

    months = sorted(raw["ym"].unique())
    assert months[0] == "2022-01" and months[-1] == "2026-10", months
    n = len(months)

    # 每个 (省, 动力) 一条 58 月序列
    series = {}
    panels = {}
    for prov in PROVINCES:
        sub = raw[raw["province"] == prov]
        wide = (sub.pivot_table(index="ym", columns="pt", values="qty", aggfunc="sum")
                .reindex(index=months).fillna(0.0))
        for pt in CATS:
            series[(prov, pt)] = wide[pt].astype(float).values if pt in wide.columns \
                else np.zeros(n)
        frame = pd.DataFrame(index=months)
        for pt in CATS:
            frame[pt] = wide[pt].astype(float) if pt in wide.columns else 0.0
        frame["total"] = frame[CATS].sum(axis=1)
        panels[prov] = frame[COLS]

    cells = [(prov, pt) for prov in PROVINCES for pt in CATS]
    origins = list(range(ORIGIN_START, n))  # 35..57；h 越界时弃用

    # ---- Chronos-2：每起点 25 条独立序列 ----
    from chronos import Chronos2Pipeline
    pipe = Chronos2Pipeline.from_pretrained(str(MODEL_DIR))
    chr_pred = {}  # (cell, h, origin_idx) -> value
    for i in origins:
        batch = [series[cell][:i + 1] for cell in cells]
        q, _mean = pipe.predict_quantiles(
            inputs=batch, prediction_length=12,
            quantile_levels=[0.5], cross_learning=False)
        for cell, arr in zip(cells, q):
            vec = arr.squeeze(0).numpy().reshape(-1)
            for h in HORIZONS:
                if i + h < n:
                    chr_pred[(cell, h, i)] = float(vec[h - 1])
        print("[chronos] origin %s (%d/%d)" % (months[i], i - origins[0] + 1, len(origins)))

    # ---- LightGBM：每省每起点拟合一次，递归 12 步 ----
    lgb_pred = {}
    for prov in PROVINCES:
        for i in origins:
            path = lgbm_path(panels[prov], i, months, steps=12)
            for pt in CATS:
                for h in HORIZONS:
                    if i + h < n:
                        lgb_pred[((prov, pt), h, i)] = path[h][pt]
        print("[lgbm] %s done" % prov)

    # ---- 评估 ----
    def wape(vals, actuals):
        act = sum(actuals)
        return (100.0 * sum(abs(p - a) for p, a in zip(vals, actuals)) / act
                if act > 0 else None)

    rows = []
    for cell in cells:
        prov, pt = cell
        s = series[cell]
        avg24 = float(np.mean(s[-24:]))
        row = dict(province=prov, powertrain=pt, label=LABEL[pt],
                   avg_monthly_24m=round(avg24, 1))
        for h in HORIZONS:
            idxs = [i for i in origins if i + h < n and s[i + h] > 0]
            act = [float(s[i + h]) for i in idxs]
            cp = [chr_pred[(cell, h, i)] for i in idxs]
            lp = [lgb_pred[(cell, h, i)] for i in idxs]
            row["n_h%d" % h] = len(idxs)
            row["wape_chr_h%d" % h] = round(wape(cp, act), 2) if act else None
            row["wape_lgb_h%d" % h] = round(wape(lp, act), 2) if act else None
        rows.append(row)

    for row in rows:
        ok = {}
        for h in HORIZONS:
            sample_ok = (row["n_h%d" % h] >= MIN_SAMPLE[h]
                         and row["avg_monthly_24m"] >= MIN_MONTHLY)
            for name in ("chr", "lgb"):
                v = row["wape_%s_h%d" % (name, h)]
                ok[(name, h)] = bool(sample_ok and v is not None and v <= WAPE_LIMIT[h])
        for h in HORIZONS:
            row["usable_chr_h%d" % h] = ok[("chr", h)]
            row["usable_lgb_h%d" % h] = ok[("lgb", h)]
        row["usable_short_chr"] = bool(ok[("chr", 1)] and ok[("chr", 3)])
        row["usable_short_lgb"] = bool(ok[("lgb", 1)] and ok[("lgb", 3)])
        row["winner_h1"] = _winner(row, 1)
        row["winner_h3"] = _winner(row, 3)
        row["winner_h6"] = _winner(row, 6)
        row["winner_h12"] = _winner(row, 12)

    # ---- 汇总：按动力 / 按省 ----
    def agg(key):
        out = []
        for group in sorted({r[key] for r in rows}):
            sub = [r for r in rows if r[key] == group]
            item = {key: group,
                    "cells": len(sub),
                    "usable_short_chr": sum(1 for r in sub if r["usable_short_chr"]),
                    "usable_short_lgb": sum(1 for r in sub if r["usable_short_lgb"])}
            for h in HORIZONS:
                item["usable_chr_h%d" % h] = sum(1 for r in sub if r["usable_chr_h%d" % h])
                item["usable_lgb_h%d" % h] = sum(1 for r in sub if r["usable_lgb_h%d" % h])
                for name in ("chr", "lgb"):
                    vals = [r["wape_%s_h%d" % (name, h)] for r in sub
                            if r["wape_%s_h%d" % (name, h)] is not None]
                    item["mawape_%s_h%d" % (name, h)] = round(statistics.mean(vals), 2) if vals else None
                item["chr_wins_h%d" % h] = sum(
                    1 for r in sub if r["winner_h%d" % h] == "chronos")
            out.append(item)
        return out

    by_pt = agg("powertrain")
    by_prov = agg("province")

    overall = {}
    for h in HORIZONS:
        overall["h%d" % h] = dict(
            chr_wins=sum(1 for r in rows if r["winner_h%d" % h] == "chronos"),
            lgb_wins=sum(1 for r in rows if r["winner_h%d" % h] == "lightgbm"),
            usable_chr=sum(1 for r in rows if r["usable_chr_h%d" % h]),
            usable_lgb=sum(1 for r in rows if r["usable_lgb_h%d" % h]),
            mawape_chr=round(statistics.mean(
                r["wape_chr_h%d" % h] for r in rows if r["wape_chr_h%d" % h] is not None), 2),
            mawape_lgb=round(statistics.mean(
                r["wape_lgb_h%d" % h] for r in rows if r["wape_lgb_h%d" % h] is not None), 2),
        )

    # ---- 总量不一致（四类加总 vs 省总量实际） ----
    inconsistent = {}
    for h in HORIZONS:
        for name, table in (("chronos", chr_pred), ("lightgbm", lgb_pred)):
            errs = []
            for prov in PROVINCES:
                total_actual = sum(series[(prov, pt)] for pt in CATS)
                for i in origins:
                    if i + h >= n:
                        continue
                    act = float(total_actual[i + h])
                    if act <= 0:
                        continue
                    pred = sum(float(table[((prov, pt), h, i)]) for pt in CATS)
                    errs.append(abs(pred - act) / act)
            inconsistent["%s_h%d" % (name, h)] = round(100 * statistics.mean(errs), 2) if errs else None

    summary = dict(
        task="CHRONOS-008 T016 分省×动力 Chronos-2 vs LightGBM(M2) 抽样对照（五类口径）",
        caliber="five_class_v1",
        caliber_note="插混不含增程、增程独立；五类互斥，合计=省总量；拆分前后不可直接比较",
        data=dict(table=TABLE, window=[months[0], months[-1]], months=n),
        provinces=PROVINCES,
        selection="近24月五类合计：广东/山东（大）、上海/陕西（中）、宁夏（小）；"
                  "五省五类近24月月均均≥300；含上海（旧口径插混 h12 WAPE 97.59% 那格）",
        protocol=dict(
            origins="i=35..56（>=36 个月上下文），h=1/3/6/12 取 i+h<=57",
            wape="Σ|err|/Σactual，仅 actual>0",
            criteria=dict(min_sample=MIN_SAMPLE, min_monthly=MIN_MONTHLY, wape_limit=WAPE_LIMIT),
            chronos="零样本、单序列独立（cross_learning=False）、无协变量、绝对量；"
                    "上下文=起点前全部可用（36~57 点），不截断不补零；一次输出 12 步",
            lightgbm="M2 结构重建：每省 6 列面板（total/ice/bev/phev/hev/erev），"
                     "滞后 1/2/3/6/12+roll3/roll12+日历，alpha=0.5、250 树，"
                     "起点前全部可用（<=58 月）训练，递归 12 步取 P50；绝对量",
            known_cost="五类独立预测，加总不等于省总量；数值见 total_mismatch_pct",
        ),
        total_mismatch_pct=inconsistent,
        note_phev="插混=不含增程；增程独立成类。与旧口径（插混含增程）不可直接比较",
        by_powertrain=by_pt,
        by_province=by_prov,
        overall=overall,
        cells=len(rows),
    )
    (OUT / "chronos_vs_lgbm_five_class_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    cell_cols = (["province", "powertrain", "label", "avg_monthly_24m"]
                 + ["n_h%d" % h for h in HORIZONS]
                 + ["wape_chr_h%d" % h for h in HORIZONS]
                 + ["wape_lgb_h%d" % h for h in HORIZONS]
                 + ["usable_chr_h%d" % h for h in HORIZONS]
                 + ["usable_lgb_h%d" % h for h in HORIZONS]
                 + ["usable_short_chr", "usable_short_lgb"]
                 + ["winner_h%d" % h for h in HORIZONS])
    old_path = OUT / "chronos_vs_lgbm_cells.csv"
    with (OUT / "chronos_vs_lgbm_five_class_cells.csv").open(
            "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cell_cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)

    for name, data in (("by_powertrain", by_pt), ("by_province", by_prov)):
        cols = ([data[0].keys()][0])
        with (OUT / ("chronos_vs_lgbm_five_class_%s.csv" % name)).open(
                "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(cols), extrasaction="ignore")
            w.writeheader()
            w.writerows(data)

    # ---- Markdown ----
    def pct(v):
        return "—" if v is None else "%.1f%%" % v

    lines = ["# 分省 × 动力：Chronos-2 vs LightGBM(M2) 抽样对照（CHRONOS-008 T016，五类口径）", "",
             "只出数字，不接生产、不改路由。数据 %s~%s（%d 个月），%d 省 × 5 类；"
             "插混不含增程、增程独立，五类互斥。" %
             (months[0], months[-1], n, len(PROVINCES)),
             "口径 five_class_v1；拆分前后口径不同，数字不可直接比较。", "",
             "## 选省（事前规则）", "",
             "近 24 个月按五类合计取大、中、小：广东、山东（大）；上海、陕西（中）；宁夏（小）。"
             "五省五类近 24 月月均均 ≥300 辆；上海为必选项（旧口径插混 h=12 WAPE 97.59% 那格）。", "",
             "## 实现细节", "",
             "- **Chronos-2**：零样本；每个（省,动力）一条序列单独预测，`cross_learning=False`，"
             "不传协变量，**无任何跨序列/跨省信息共享**；同一起点 25 条只是同批前向。"
             "上下文=起点前全部可用月份（36~57 个点），不截断、不补零；一次输出 12 步取 h。",
             "- **LightGBM**：分省层生产实际走份额/绝对量路由、没有 LightGBM；本次按 M2 结构重建"
             "（每省 6 列面板，列间滞后特征共享、alpha=0.5、250 树、递归 12 步），"
             "训练窗口为起点前全部可用（≤58 个月）。**存在省内部跨动力信息共享**，与 Chronos-2 不同。",
             "- **量纲**：两者都用绝对量（辆），未份额化；不可与份额法结果混比。",
             "- **已知代价**：五类独立预测，加总 ≠ 省总量。平均偏差见下表（数值为均值 |Σpred−实际总量|/实际总量）。",
             "", "## 总量不一致（已知代价）", "",
             "| 视界 | Chronos-2 | LightGBM |", "|---|---:|---:|"]
    for h in HORIZONS:
        lines.append("| h=%d | %s | %s |" % (
            h, pct(inconsistent["chronos_h%d" % h]), pct(inconsistent["lightgbm_h%d" % h])))

    lines += ["", "## 按动力汇总（平均 WAPE / 可用格数）", "",
              "| 动力 | 模型 | h1 | h3 | h6 | h12 | 短期可用 | h1 胜出格 |",
              "|---|---|---:|---:|---:|---:|---:|---:|"]
    for item in by_pt:
        for name, tag in (("chr", "Chronos-2"), ("lgb", "LightGBM")):
            lines.append("| %s | %s | %s | %s | %s | %s | %d/%d | %s |" % (
                LABEL[item["powertrain"]], tag,
                pct(item["mawape_%s_h1" % name]), pct(item["mawape_%s_h3" % name]),
                pct(item["mawape_%s_h6" % name]), pct(item["mawape_%s_h12" % name]),
                item["usable_short_%s" % name], item["cells"],
                ("%d/%d" % (item["chr_wins_h1"], item["cells"]))
                if name == "chr" else "—"))

    lines += ["", "## 按省汇总（平均 WAPE / 可用格数）", "",
              "| 省 | 模型 | h1 | h3 | h6 | h12 | 短期可用 |",
              "|---|---|---:|---:|---:|---:|---:|"]
    for item in by_prov:
        for name, tag in (("chr", "Chronos-2"), ("lgb", "LightGBM")):
            lines.append("| %s | %s | %s | %s | %s | %s | %d/%d |" % (
                item["province"], tag,
                pct(item["mawape_%s_h1" % name]), pct(item["mawape_%s_h3" % name]),
                pct(item["mawape_%s_h6" % name]), pct(item["mawape_%s_h12" % name]),
                item["usable_short_%s" % name], item["cells"]))

    lines += ["", "## 按视界汇总（25 格）", "",
              "| 视界 | Chronos 胜 | LGB 胜 | 可用 Chr | 可用 LGB | 平均 WAPE Chr | 平均 WAPE LGB |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for h in HORIZONS:
        o = overall["h%d" % h]
        lines.append("| h=%d | %d | %d | %d | %d | %.1f%% | %.1f%% |" % (
            h, o["chr_wins"], o["lgb_wins"], o["usable_chr"], o["usable_lgb"],
            o["mawape_chr"], o["mawape_lgb"]))

    lines += ["", "## 结论（五类口径）", ""]
    for pt in CATS:
        item = next(x for x in by_pt if x["powertrain"] == pt)
        wins = [item["chr_wins_h%d" % h] for h in HORIZONS]
        lines.append(
            "- **%s**：Chronos h1/h3/h6/h12 胜 %d/%d/%d/%d；平均 WAPE "
            "Chr %s / %s / %s / %s，LGB %s / %s / %s / %s。" % (
                LABEL[pt], wins[0], wins[1], wins[2], wins[3],
                pct(item["mawape_chr_h1"]), pct(item["mawape_chr_h3"]),
                pct(item["mawape_chr_h6"]), pct(item["mawape_chr_h12"]),
                pct(item["mawape_lgb_h1"]), pct(item["mawape_lgb_h3"]),
                pct(item["mawape_lgb_h6"]), pct(item["mawape_lgb_h12"])))
    short = {tag: sum(1 for r in rows if r["usable_short_%s" % tag]) for tag in ("chr", "lgb")}
    year = {tag: sum(1 for r in rows if r["usable_%s_h12" % tag]) for tag in ("chr", "lgb")}
    lines += [
        "",
        "短期可用格：Chronos %d/%d，LightGBM %d/%d；"
        "h12 可用格：Chronos %d/%d，LightGBM %d/%d。" % (
            short["chr"], len(rows), short["lgb"], len(rows),
            year["chr"], len(rows), year["lgb"], len(rows)),
        "",
        "插混列已剔除增程、增程单列；两者不可与拆分前口径直接比较。"
        "逐格得失见下节「新旧口径对比（插混）」。", ""]

    # ---- 新旧口径对比（插混）----
    if old_path.exists():
        old_cells = pd.read_csv(old_path, encoding="utf-8-sig")
        old_phev = old_cells[old_cells["powertrain"] == "phev"].set_index("province")
        new_phev = {r["province"]: r for r in rows if r["powertrain"] == "phev"}

        def _num(v):
            return None if v is None or (isinstance(v, float) and v != v) else float(v)

        cmp_rows = []
        for prov in PROVINCES:
            if prov not in old_phev.index or prov not in new_phev:
                continue
            old_r, new_r = old_phev.loc[prov], new_phev[prov]
            for h in HORIZONS:
                oc = _num(old_r["wape_chr_h%d" % h])
                ol = _num(old_r["wape_lgb_h%d" % h])
                nc = _num(new_r["wape_chr_h%d" % h])
                nl = _num(new_r["wape_lgb_h%d" % h])
                ow, nw = old_r["winner_h%d" % h], new_r["winner_h%d" % h]
                cmp_rows.append(dict(
                    province=prov, horizon=h,
                    old_phev_chr=oc, new_phev_chr=nc,
                    delta_chr=(None if oc is None or nc is None else round(nc - oc, 2)),
                    old_phev_lgb=ol, new_phev_lgb=nl,
                    delta_lgb=(None if ol is None or nl is None else round(nl - ol, 2)),
                    old_winner=ow, new_winner=nw, flip=bool(ow != nw)))
        with (OUT / "chronos_vs_lgbm_five_class_vs_old.csv").open(
                "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(cmp_rows[0].keys()), extrasaction="ignore")
            w.writeheader()
            w.writerows(cmp_rows)

        flips = [c for c in cmp_rows if c["flip"]]
        lines += ["", "## 新旧口径对比（插混）", "",
                  "旧=插混含增程；新=插混不含增程（增程单列）。差异仅来自口径拆分，不可当模型优劣解读。", "",
                  "| 省 | h | 旧 Chr | 新 Chr | ΔChr | 旧 LGB | 新 LGB | ΔLGB | 旧胜 | 新胜 | 翻转 |",
                  "|---|---|---:|---:|---:|---:|---:|---:|---|---|---|"]
        for c in cmp_rows:
            lines.append("| %s | %d | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
                c["province"], c["horizon"], pct(c["old_phev_chr"]), pct(c["new_phev_chr"]),
                "—" if c["delta_chr"] is None else "%+.1fpp" % c["delta_chr"],
                pct(c["old_phev_lgb"]), pct(c["new_phev_lgb"]),
                "—" if c["delta_lgb"] is None else "%+.1fpp" % c["delta_lgb"],
                c["old_winner"], c["new_winner"], "是" if c["flip"] else ""))
        lines += ["", "插混胜负翻转 %d 格：%s" % (
            len(flips), "、".join("%s h=%d（%s→%s）" % (
                c["province"], c["horizon"], c["old_winner"], c["new_winner"])
                for c in flips) or "无"), ""]

    lines += ["", "## 逐格（省 × 动力）", "",
              "| 省 | 动力 | 月均24 | h1 Chr | h1 LGB | h3 Chr | h3 LGB | h6 Chr | h6 LGB | h12 Chr | h12 LGB |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in rows:
        lines.append("| %s | %s | %.0f | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            r["province"], LABEL[r["powertrain"]], r["avg_monthly_24m"],
            pct(r["wape_chr_h1"]), pct(r["wape_lgb_h1"]),
            pct(r["wape_chr_h3"]), pct(r["wape_lgb_h3"]),
            pct(r["wape_chr_h6"]), pct(r["wape_lgb_h6"]),
            pct(r["wape_chr_h12"]), pct(r["wape_lgb_h12"])))
    lines.append("")

    (OUT / "chronos_vs_lgbm_five_class.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps(summary["total_mismatch_pct"], ensure_ascii=False))
    print(json.dumps(by_pt, ensure_ascii=False, indent=1))


def _winner(row, h):
    c = row["wape_chr_h%d" % h]
    l = row["wape_lgb_h%d" % h]
    if c is None or l is None:
        return "na"
    if abs(c - l) < 1e-9:
        return "tie"
    return "chronos" if c < l else "lightgbm"


if __name__ == "__main__":
    main()
