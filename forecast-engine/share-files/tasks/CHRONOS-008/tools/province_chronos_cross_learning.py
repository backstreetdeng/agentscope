# -*- coding: utf-8 -*-
"""CHRONOS-008 T022：Chronos-2 跨序列学习（cross_learning=True）对照实验。

与 T017（cross_learning=False）逐格对齐：
- 同样 31 省 × 5 类、起点 i=35..57、h=1/3/6/12、绝对量、P50、零样本；
- LGB 侧直接复用 T017 的 wape_lgb_*，不重算，保证同格；
- 唯一变量：Chronos 前向时 cross_learning=True。

分组方式：按动力分批，每批 = 同一动力的 31 个省（batch_size=31），
让同一动力内的小省共享大省形状；不跨动力混批（避免量级/形态差异干扰）。
结果依赖 batch 组成，已在该口径下固定。

不覆盖 chronos_vs_lgbm_all31_*，不接生产、不动路由、不写库。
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
LABEL = {"ice": "传统燃料", "bev": "纯电", "phev": "插混(不含增程)",
         "hev": "油电混动", "erev": "增程"}
HORIZONS = [1, 3, 6, 12]
ORIGIN_START = 35
MIN_SAMPLE = {1: 12, 3: 12, 6: 8, 12: 6}
MIN_MONTHLY = 300
WAPE_LIMIT = {1: 30.0, 3: 30.0, 6: 40.0, 12: 50.0}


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
        connect_timeout=8, application_name="chronos008-crosslearning")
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


def wape(vals, actuals):
    act = sum(actuals)
    return (100.0 * sum(abs(p - a) for p, a in zip(vals, actuals)) / act
            if act > 0 else None)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    old = pd.read_csv(OUT / "chronos_vs_lgbm_all31_cells.csv")
    old_idx = old.set_index(["province", "powertrain"])

    conn = connect()
    raw = load_frame(conn)
    conn.close()

    months = sorted(raw["ym"].unique())
    n = len(months)
    provinces = sorted(raw["province"].unique())
    origins = list(range(ORIGIN_START, n))

    series = {}
    for prov in provinces:
        sub = raw[raw["province"] == prov]
        wide = (sub.pivot_table(index="ym", columns="pt", values="qty", aggfunc="sum")
                .reindex(index=months).fillna(0.0))
        for pt in CATS:
            series[(prov, pt)] = (wide[pt].astype(float).values
                                  if pt in wide.columns else np.zeros(n))

    # 省级规模档（沿用上一轮：按 24 月总量三分位）
    scale = old.groupby("province")["avg_monthly_24m"].sum()
    tier_map = pd.qcut(scale, 3, labels=["小省", "中省", "大省"]).to_dict()

    from chronos import Chronos2Pipeline
    pipe = Chronos2Pipeline.from_pretrained(str(MODEL_DIR))
    print("[api] cross_learning 参数可用；分组=按动力 31 省一批", flush=True)

    pred = {}
    for bi, i in enumerate(origins):
        for pt in CATS:
            chunk = [(p, pt) for p in provinces]
            batch = [series[c][:i + 1] for c in chunk]
            q, _m = pipe.predict_quantiles(
                inputs=batch, prediction_length=12,
                quantile_levels=[0.5], cross_learning=True,
                batch_size=len(batch))
            for cell, arr in zip(chunk, q):
                vec = np.asarray(arr.squeeze(0).numpy()).reshape(-1)
                for h in HORIZONS:
                    if i + h < n:
                        pred[(cell, h, i)] = float(vec[h - 1])
        print("[cross-learning] %s (%d/%d)" % (months[i], bi + 1, len(origins)),
              flush=True)

    rows = []
    for prov in provinces:
        for pt in CATS:
            cell = (prov, pt)
            s = series[cell]
            o = old_idx.loc[cell]
            avg24 = float(o["avg_monthly_24m"])
            row = dict(province=prov, powertrain=pt, label=LABEL[pt],
                       tier=str(tier_map[prov]), avg_monthly_24m=round(avg24, 1))
            for h in HORIZONS:
                idxs = [i for i in origins if i + h < n and s[i + h] > 0]
                act = [float(s[i + h]) for i in idxs]
                cp = [pred[(cell, h, i)] for i in idxs]
                cl = wape(cp, act) if act else None
                row["n_h%d" % h] = len(idxs)
                row["wape_cl_h%d" % h] = round(cl, 2) if cl is not None else None
                row["wape_old_h%d" % h] = o["wape_chr_h%d" % h]
                row["wape_lgb_h%d" % h] = o["wape_lgb_h%d" % h]
                row["delta_cl_vs_old_h%d" % h] = (
                    round(cl - float(o["wape_chr_h%d" % h]), 2)
                    if cl is not None and not pd.isna(o["wape_chr_h%d" % h]) else None)
                sample_ok = (len(idxs) >= MIN_SAMPLE[h] and avg24 >= MIN_MONTHLY)
                for tag, v in (("cl", cl), ("old", o["wape_chr_h%d" % h]),
                               ("lgb", o["wape_lgb_h%d" % h])):
                    row["usable_%s_h%d" % (tag, h)] = bool(
                        sample_ok and v is not None and not pd.isna(v)
                        and float(v) <= WAPE_LIMIT[h])
            rows.append(row)

    df = pd.DataFrame(rows)
    df.to_csv(OUT / "chronos_cross_learning_all31_cells.csv", index=False,
              encoding="utf-8-sig")

    # ---------- 汇总 ----------
    def mean_of(sub, col):
        v = sub[col].dropna()
        return round(float(v.mean()), 2) if len(v) else None

    def agg(sub):
        item = {"cells": len(sub)}
        for h in HORIZONS:
            d = sub["delta_cl_vs_old_h%d" % h].dropna()
            item["usable_cl_h%d" % h] = int(sub["usable_cl_h%d" % h].sum())
            item["usable_old_h%d" % h] = int(sub["usable_old_h%d" % h].sum())
            item["mean_wape_cl_h%d" % h] = mean_of(sub, "wape_cl_h%d" % h)
            item["mean_wape_old_h%d" % h] = mean_of(sub, "wape_old_h%d" % h)
            item["mean_wape_lgb_h%d" % h] = mean_of(sub, "wape_lgb_h%d" % h)
            item["mean_delta_h%d" % h] = round(float(d.mean()), 2) if len(d) else None
            item["wins_vs_old_h%d" % h] = int((d < 0).sum())
            item["n_delta_h%d" % h] = int(len(d))
        return item

    overall = agg(df)
    by_pt = {pt: agg(df[df["powertrain"] == pt]) for pt in CATS}
    by_tier = {t: agg(df[df["tier"] == t]) for t in ["小省", "中省", "大省"]}

    # 重点：小/大省 × 插混/增程
    focus = {}
    for t in ["小省", "中省", "大省"]:
        for pt in ["phev", "erev"]:
            sub = df[(df["tier"] == t) & (df["powertrain"] == pt)]
            focus["%s_%s" % (t, pt)] = agg(sub)

    summary = {
        "protocol": {
            "chronos": "zero-shot, cross_learning=True, P50, 绝对量, "
                       "按动力分批(每批 31 省, batch_size=31)",
            "baseline": "T017 cross_learning=False（同一批 155 格）",
            "origins": origins, "min_sample": MIN_SAMPLE,
            "wape_limit": WAPE_LIMIT, "min_monthly": MIN_MONTHLY,
            "tier_rule": "省级 24 月总量三分位：小省 10 / 中省 11 / 大省 10"},
        "overall": overall,
        "by_powertrain": by_pt,
        "by_tier": by_tier,
        "focus_tier_powertrain": focus,
    }
    (OUT / "chronos_cross_learning_all31_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({"overall": overall,
                      "focus": {k: {h: v["mean_delta_h%d" % h] for h in HORIZONS}
                                for k, v in focus.items()}},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
