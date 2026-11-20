# -*- coding: utf-8 -*-
"""CHRONOS-008 T018：份额口径 Chronos-2 vs LightGBM（仅燃油/纯电/油电混动）。

口径：target = 该动力 / 省内五类合计；预测份额后乘 T[i+h-12]（省内总量季节 naive）
还原辆数，两模型共用同一条分母，差异只来自份额建模。
判据、起点、h 与 T017 绝对量对照完全一致。
只出数字：不接生产、不改路由、不写数据库。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from province_chronos_vs_lgbm_all31 import (  # noqa: E402
    CATS, CNY, HORIZONS, MIN_MONTHLY, MIN_SAMPLE, MODEL_DIR, ORIGIN_START,
    OUT, WAPE_LIMIT, add_months, connect, load_frame, wape, ym_index,
)

os.environ.setdefault("HF_HUB_OFFLINE", "1")
SHARE_CATS = ["ice", "bev", "hev"]


def share_features(hist, ym, t0):
    y, m = int(ym[:4]), int(ym[5:7])
    f = {"month": m,
         "month_sin": float(np.sin(2 * np.pi * m / 12)),
         "month_cos": float(np.cos(2 * np.pi * m / 12)),
         "cny": 1 if CNY.get(y) == m else 0,
         "t": ym_index(ym) - t0}
    s = np.asarray(hist, dtype=float)
    for k in (1, 2, 3, 6, 12):
        f["lag%d" % k] = s[-k] if len(s) >= k else np.nan
    f["roll3"] = float(np.mean(s[-3:]))
    f["roll12"] = float(np.mean(s[-12:])) if len(s) >= 12 else np.nan
    return f


def lgb_share_path(series, months, origin, steps=12):
    import lightgbm as lgb
    t0 = ym_index(months[0])
    X, y = [], []
    for i in range(12, origin + 1):
        X.append(share_features(series[:i], months[i], t0))
        y.append(float(series[i]))
    X = pd.DataFrame(X)
    X = X.loc[:, X.notna().any()]
    model = lgb.LGBMRegressor(objective="quantile", alpha=0.5, n_estimators=250,
                              learning_rate=0.05, num_leaves=7, min_child_samples=8,
                              subsample=0.9, colsample_bytree=0.9,
                              random_state=42, verbose=-1)
    model.fit(X, np.asarray(y))
    cols = list(X.columns)
    hist = list(np.asarray(series, dtype=float)[:origin + 1])
    out = {}
    for k in range(1, steps + 1):
        arr = np.asarray(hist, dtype=float)
        row = pd.DataFrame([share_features(arr, add_months(months[origin], k), t0)])[cols]
        v = float(model.predict(row)[0])
        out[k] = v
        hist.append(v)
    return out


def main():
    conn = connect()
    raw = load_frame(conn)
    conn.close()

    months = sorted(raw["ym"].unique())
    n = len(months)
    provinces = sorted(raw["province"].unique())
    origins = list(range(ORIGIN_START, n))

    share, total = {}, {}
    for prov in provinces:
        sub = raw[raw["province"] == prov]
        wide = (sub.pivot_table(index="ym", columns="pt", values="qty", aggfunc="sum")
                .reindex(index=months).fillna(0.0))
        T = np.zeros(n)
        q = {}
        for pt in CATS:
            q[pt] = wide[pt].astype(float).values if pt in wide.columns else np.zeros(n)
            T = T + q[pt]
        total[prov] = T
        for pt in SHARE_CATS:
            share[(prov, pt)] = np.divide(q[pt], T, out=np.zeros(n), where=T > 0)

    cells = [(p, c) for p in provinces for c in SHARE_CATS]

    chr_s, lgb_s = {}, {}
    cache = OUT / "chronos_all31_share_cache.json"
    if cache.exists():
        for k, v in json.loads(cache.read_text(encoding="utf-8")).items():
            p, pt, h, i = k.split("|")
            chr_s[(p, pt, int(h), int(i))] = float(v)
        print("[chronos-share] loaded cache: %d" % len(chr_s), flush=True)
    else:
        from chronos import Chronos2Pipeline
        pipe = Chronos2Pipeline.from_pretrained(str(MODEL_DIR))
        for bi, i in enumerate(origins):
            batch = [np.asarray(share[c][:i + 1], dtype=float) for c in cells]
            q, _m = pipe.predict_quantiles(
                inputs=batch, prediction_length=12,
                quantile_levels=[0.5], cross_learning=False)
            for cell, arr in zip(cells, q):
                vec = arr.squeeze(0).numpy().reshape(-1)
                for h in HORIZONS:
                    if i + h < n:
                        chr_s[(cell, h, i)] = float(vec[h - 1])
            print("[chronos-share] %s (%d/%d)" % (months[i], bi + 1, len(origins)),
                  flush=True)
        cache.write_text(json.dumps(
            {"|".join([str(x) for x in k]): v for k, v in chr_s.items()}),
            encoding="utf-8")

    for prov in provinces:
        for pt in SHARE_CATS:
            for i in origins:
                path = lgb_share_path(share[(prov, pt)], months, i, steps=12)
                for h in HORIZONS:
                    if i + h < n:
                        lgb_s[((prov, pt), h, i)] = path[h]
        print("[lgbm-share] %s done" % prov, flush=True)

    rows = []
    for cell in cells:
        prov, pt = cell
        s = share[cell]
        T = total[prov]
        avg24_units = float(np.mean([s[j] * T[j] for j in range(n - 24, n)]))
        row = {"province": prov, "powertrain": pt,
               "avg_monthly_24m": round(avg24_units, 1),
               "avg_share_24m": round(float(np.mean(s[-24:])), 4)}
        for h in HORIZONS:
            idxs = [i for i in origins if i + h < n and T[i + h - 12] > 0]
            act_u = [s[i + h] * T[i + h] for i in idxs]
            base_u = [T[i + h - 12] for i in idxs]
            cu = [chr_s[(cell, h, i)] * T[i + h - 12] for i in idxs]
            lu = [lgb_s[(cell, h, i)] * T[i + h - 12] for i in idxs]
            act_s = [s[i + h] for i in idxs]
            cs = [chr_s[(cell, h, i)] for i in idxs]
            ls = [lgb_s[(cell, h, i)] for i in idxs]
            row["n_h%d" % h] = len(idxs)
            row["base_wape_h%d" % h] = round(wape(base_u, act_u), 2) if act_u else None
            row["wape_chr_h%d" % h] = round(wape(cu, act_u), 2) if act_u else None
            row["wape_lgb_h%d" % h] = round(wape(lu, act_u), 2) if act_u else None
            row["wape_chr_share_h%d" % h] = round(wape(cs, act_s), 4) if act_s else None
            row["wape_lgb_share_h%d" % h] = round(wape(ls, act_s), 4) if act_s else None
        rows.append(row)

    for row in rows:
        for h in HORIZONS:
            sample_ok = (row["n_h%d" % h] >= MIN_SAMPLE[h]
                         and row["avg_monthly_24m"] >= MIN_MONTHLY)
            for name in ("chr", "lgb"):
                v = row["wape_%s_h%d" % (name, h)]
                row["usable_%s_h%d" % (name, h)] = bool(
                    sample_ok and v is not None and v <= WAPE_LIMIT[h])
            ca, la = row["wape_chr_h%d" % h], row["wape_lgb_h%d" % h]
            row["winner_h%d" % h] = (None if ca is None or la is None
                                     else ("chronos" if ca < la else "lightgbm"))
        row["usable_short_chr"] = bool(row["usable_chr_h1"] and row["usable_chr_h3"])
        row["usable_short_lgb"] = bool(row["usable_lgb_h1"] and row["usable_lgb_h3"])

    df = pd.DataFrame(rows)
    df.to_csv(OUT / "chronos_vs_lgbm_all31_share.csv", index=False,
              encoding="utf-8-sig")

    # ---------- 份额 vs 绝对量：逐格对比 ----------
    abs_path = OUT / "chronos_vs_lgbm_all31_cells.csv"
    cmp_rows = []
    if abs_path.exists():
        ab = pd.read_csv(abs_path).set_index(["province", "powertrain"])
        for _, r in df.iterrows():
            k = (r["province"], r["powertrain"])
            if k not in ab.index:
                continue
            a = ab.loc[k]
            for h in HORIZONS:
                cmp_rows.append({
                    "province": k[0], "powertrain": k[1], "h": h,
                    "wape_chr_abs": a["wape_chr_h%d" % h],
                    "wape_chr_share": r["wape_chr_h%d" % h],
                    "chr_delta_share_minus_abs": round(
                        r["wape_chr_h%d" % h] - a["wape_chr_h%d" % h], 2),
                    "wape_lgb_abs": a["wape_lgb_h%d" % h],
                    "wape_lgb_share": r["wape_lgb_h%d" % h],
                    "lgb_delta_share_minus_abs": round(
                        r["wape_lgb_h%d" % h] - a["wape_lgb_h%d" % h], 2),
                    "winner_abs": a["winner_h%d" % h],
                    "winner_share": r["winner_h%d" % h],
                    "flip": bool(a["winner_h%d" % h] != r["winner_h%d" % h]),
                })
        pd.DataFrame(cmp_rows).to_csv(
            OUT / "chronos_vs_lgbm_all31_share_vs_abs.csv", index=False,
            encoding="utf-8-sig")

    summary = {"cells": len(df), "origins": len(origins)}
    for h in HORIZONS:
        summary["usable_chr_h%d" % h] = int(df["usable_chr_h%d" % h].sum())
        summary["usable_lgb_h%d" % h] = int(df["usable_lgb_h%d" % h].sum())
        both = df[df["usable_chr_h%d" % h] & df["usable_lgb_h%d" % h]]
        summary["both_h%d" % h] = len(both)
        summary["wins_chr_h%d" % h] = int((both["winner_h%d" % h] == "chronos").sum())
        summary["mean_wape_chr_h%d" % h] = round(float(df["wape_chr_h%d" % h].mean()), 2)
        summary["mean_wape_lgb_h%d" % h] = round(float(df["wape_lgb_h%d" % h].mean()), 2)
    summary["flips"] = int(sum(1 for r in cmp_rows if r["flip"]))
    summary["flip_cells"] = [{"province": r["province"], "powertrain": r["powertrain"],
                              "h": r["h"], "from": r["winner_abs"],
                              "to": r["winner_share"]} for r in cmp_rows if r["flip"]]
    (OUT / "chronos_vs_lgbm_all31_share_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
