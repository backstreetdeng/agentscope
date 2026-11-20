# -*- coding: utf-8 -*-
"""CHRONOS-008 T017：31 省 × 五类动力 Chronos-2 vs LightGBM(M2) 全量对照。

只出数字：不接生产、不改路由、不写数据库。
配置与五省抽样（province_chronos_vs_lgbm.py）完全一致：
- 数据 3.146 public.forecast_province_powertrain_monthly，58 个月 2022-01~2026-10；
- 起点 i=35..57，h=1/3/6/12 各自取 i+h<=57（h12 用 35..45）；
- Chronos-2 零样本单序列、cross_learning=False、无协变量、绝对量、P50；
- LightGBM M2 结构：每省 6 列面板（total/ice/bev/phev/hev/erev），
  滞后 1/2/3/6/12 + roll3/roll12 + 日历，quantile alpha=0.5、250 树、递归 12 步；
- 判据沿用：样本 >= {1:12,3:12,6:8,12:6}、近 24 月月均 >=300、
  WAPE <= {1:30,3:30,6:40,12:50}%。
"""
from __future__ import annotations

import json
import os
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
    conn = psycopg2.connect(
        host="192.168.3.146", port=5432, dbname="vectordb",
        user=env["USER_INSIGHT_LOADER_USER"],
        password=env["USER_INSIGHT_LOADER_PASSWORD"],
        connect_timeout=8, application_name="chronos008-all31")
    conn.set_session(readonly=True, autocommit=True)
    return conn


def load_frame(conn):
    sql = """
      select to_char(ym,'YYYY-MM') as ym, province,
             powertrain_code as pt, is_erev, sum(quantity)::bigint as qty
      from %s group by 1,2,3,4
    """ % TABLE
    df = pd.read_sql(sql, conn)
    erev = df[df["is_erev"] == "是"].copy()
    erev["pt"] = "erev"
    base = df[df["pt"] != "erev"]
    out = (pd.concat([base, erev], ignore_index=True)
           .groupby(["ym", "province", "pt"], as_index=False)["qty"].sum())
    e = out[out["pt"] == "erev"][["ym", "province", "qty"]].rename(
        columns={"qty": "erev_qty"})
    out = out.merge(e, on=["ym", "province"], how="left")
    m = out["pt"] == "phev"
    out.loc[m, "qty"] = out.loc[m, "qty"] - out.loc[m, "erev_qty"].fillna(0)
    return out.drop(columns=["erev_qty"])


def ym_index(ym):
    y, m = ym.split("-")
    return int(y) * 12 + int(m)


def add_months(ym, k):
    t = ym_index(ym) + k
    y, m = divmod(t - 1, 12)
    return "%04d-%02d" % (y, m + 1)


def feature_row(hist, ym, t0):
    y, m = int(ym[:4]), int(ym[5:7])
    f = {"month": m,
         "month_sin": float(np.sin(2 * np.pi * m / 12)),
         "month_cos": float(np.cos(2 * np.pi * m / 12)),
         "cny": 1 if CNY.get(y) == m else 0,
         "t": ym_index(ym) - t0}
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


def wape(vals, actuals):
    act = sum(actuals)
    return (100.0 * sum(abs(p - a) for p, a in zip(vals, actuals)) / act
            if act > 0 else None)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    conn = connect()
    raw = load_frame(conn)
    conn.close()

    months = sorted(raw["ym"].unique())
    assert months[0] == "2022-01" and months[-1] == "2026-10", months
    n = len(months)
    provinces = sorted(raw["province"].unique())
    print("[data] %d 省 × %d 月" % (len(provinces), n))

    series, panels = {}, {}
    for prov in provinces:
        sub = raw[raw["province"] == prov]
        wide = (sub.pivot_table(index="ym", columns="pt", values="qty", aggfunc="sum")
                .reindex(index=months).fillna(0.0))
        frame = pd.DataFrame(index=months)
        for pt in CATS:
            frame[pt] = wide[pt].astype(float) if pt in wide.columns else 0.0
            series[(prov, pt)] = frame[pt].values
        frame["total"] = frame[CATS].sum(axis=1)
        panels[prov] = frame[COLS]

    cells = [(p, c) for p in provinces for c in CATS]
    origins = list(range(ORIGIN_START, n))

    # ---------- Chronos-2：每起点一次前向，分批 ----------
    from chronos import Chronos2Pipeline
    pipe = Chronos2Pipeline.from_pretrained(str(MODEL_DIR))
    chr_pred = {}
    BATCH = 32
    for bi, i in enumerate(origins):
        for s0 in range(0, len(cells), BATCH):
            chunk = cells[s0:s0 + BATCH]
            batch = [series[c][:i + 1] for c in chunk]
            q, _m = pipe.predict_quantiles(
                inputs=batch, prediction_length=12,
                quantile_levels=[0.5], cross_learning=False)
            for cell, arr in zip(chunk, q):
                vec = arr.squeeze(0).numpy().reshape(-1)
                for h in HORIZONS:
                    if i + h < n:
                        chr_pred[(cell, h, i)] = float(vec[h - 1])
        print("[chronos] %s (%d/%d)" % (months[i], bi + 1, len(origins)), flush=True)

    # ---------- LightGBM ----------
    lgb_pred = {}
    for prov in provinces:
        for i in origins:
            path = lgbm_path(panels[prov], i, months, steps=12)
            for pt in CATS:
                for h in HORIZONS:
                    if i + h < n:
                        lgb_pred[((prov, pt), h, i)] = path[h][pt]
        print("[lgbm] %s done" % prov, flush=True)

    # ---------- 评估 ----------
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
            ca, la = row["wape_chr_h%d" % h], row["wape_lgb_h%d" % h]
            row["winner_h%d" % h] = ("chronos" if ca is not None and la is not None
                                     and ca < la else
                                     "lightgbm" if ca is not None and la is not None
                                     else None)
        row["usable_short_chr"] = bool(ok[("chr", 1)] and ok[("chr", 3)])
        row["usable_short_lgb"] = bool(ok[("lgb", 1)] and ok[("lgb", 3)])

    df = pd.DataFrame(rows)
    df.to_csv(OUT / "chronos_vs_lgbm_all31_cells.csv", index=False, encoding="utf-8-sig")

    # ---------- 汇总 ----------
    def agg(by):
        out = []
        for g in sorted(df[by].unique()):
            sub = df[df[by] == g]
            item = {by: g, "cells": len(sub)}
            for h in HORIZONS:
                item["usable_chr_h%d" % h] = int(sub["usable_chr_h%d" % h].sum())
                item["usable_lgb_h%d" % h] = int(sub["usable_lgb_h%d" % h].sum())
                item["wins_chr_h%d" % h] = int((sub["winner_h%d" % h] == "chronos").sum())
                item["mean_wape_chr_h%d" % h] = round(
                    float(sub["wape_chr_h%d" % h].mean()), 2)
                item["mean_wape_lgb_h%d" % h] = round(
                    float(sub["wape_lgb_h%d" % h].mean()), 2)
            item["usable_short_chr"] = int(sub["usable_short_chr"].sum())
            item["usable_short_lgb"] = int(sub["usable_short_lgb"].sum())
            out.append(item)
        return out

    by_pt = agg("powertrain")
    by_prov = agg("province")
    pd.DataFrame(by_pt).to_csv(OUT / "chronos_vs_lgbm_all31_by_powertrain.csv",
                               index=False, encoding="utf-8-sig")
    pd.DataFrame(by_prov).to_csv(OUT / "chronos_vs_lgbm_all31_by_province.csv",
                                 index=False, encoding="utf-8-sig")

    overall = {"cells": len(df), "provinces": len(provinces), "origins": len(origins)}
    for h in HORIZONS:
        overall["usable_chr_h%d" % h] = int(df["usable_chr_h%d" % h].sum())
        overall["usable_lgb_h%d" % h] = int(df["usable_lgb_h%d" % h].sum())
        both = df[df["usable_chr_h%d" % h] & df["usable_lgb_h%d" % h]]
        overall["both_usable_h%d" % h] = len(both)
        overall["wins_chr_h%d" % h] = int((both["winner_h%d" % h] == "chronos").sum())
        overall["mean_wape_chr_h%d" % h] = round(float(df["wape_chr_h%d" % h].mean()), 2)
        overall["mean_wape_lgb_h%d" % h] = round(float(df["wape_lgb_h%d" % h].mean()), 2)
    overall["usable_short_chr"] = int(df["usable_short_chr"].sum())
    overall["usable_short_lgb"] = int(df["usable_short_lgb"].sum())

    # 不可用清单
    bad = []
    for _, r in df.iterrows():
        for h in HORIZONS:
            if not r["usable_chr_h%d" % h]:
                bad.append({"province": r["province"], "powertrain": r["powertrain"],
                            "h": h, "avg_monthly_24m": r["avg_monthly_24m"],
                            "n": r["n_h%d" % h], "wape": r["wape_chr_h%d" % h]})
    pd.DataFrame(bad).to_csv(OUT / "chronos_all31_unusable.csv", index=False,
                             encoding="utf-8-sig")

    # 一致性：五省已跑过的格子
    old_path = OUT / "chronos_vs_lgbm_five_class_cells.csv"
    consistency = {"checked": 0, "diff": []}
    if old_path.exists():
        old = pd.read_csv(old_path)
        key = ["province", "powertrain"]
        new = df.set_index(key)
        for _, r in old.iterrows():
            k = (r["province"], r["powertrain"])
            if k not in new.index:
                continue
            consistency["checked"] += 1
            nr = new.loc[k]
            for col in ["n_h1", "n_h3", "n_h6", "n_h12",
                        "wape_chr_h1", "wape_chr_h3", "wape_chr_h6", "wape_chr_h12",
                        "wape_lgb_h1", "wape_lgb_h3", "wape_lgb_h6", "wape_lgb_h12"]:
                a, b = r[col], nr[col]
                if pd.isna(a) and pd.isna(b):
                    continue
                if pd.isna(a) or pd.isna(b) or abs(float(a) - float(b)) > 0.005:
                    consistency["diff"].append(
                        {"province": k[0], "powertrain": k[1], "field": col,
                         "old": None if pd.isna(a) else float(a),
                         "new": None if pd.isna(b) else float(b)})

    summary = {"overall": overall, "by_powertrain": by_pt,
               "consistency_five_province": consistency,
               "protocol": {"origins": origins, "min_sample": MIN_SAMPLE,
                            "wape_limit": WAPE_LIMIT, "min_monthly": MIN_MONTHLY,
                            "chronos": "zero-shot, cross_learning=False, P50, 绝对量",
                            "lgbm": "M2 结构 6 列面板, alpha=0.5, 250 树, 递归"}}
    (OUT / "chronos_vs_lgbm_all31_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps(overall, ensure_ascii=False, indent=1))
    print("consistency:", consistency["checked"], "diffs:", len(consistency["diff"]))


if __name__ == "__main__":
    main()
