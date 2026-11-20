# -*- coding: utf-8 -*-
"""CHRONOS-008 T024：增换购占比（趋势指标）能否帮预测（四类口径，只读）。

占比定义
  分子：某省某月「后车新车二手车 = 新车」的 `数量` 求和（后车使用省份归集）。
        不用全量行，因为全量行含二手车交易，与「新车零售」分母不可比
        （全量口径覆盖率最高到 106.8%，占比 >100% 无意义）。
  分母：同省同月零售量（3.146 forecast_province_powertrain_monthly 的 total；
        全国用 forecast-engine/data/retail_monthly.csv 的 total）。
  首购占比 = 1 - 增换购占比（严格互补，不另设特征）。

覆盖率漂移处理（两套都跑，逐格同条件对比）
  A 后段稳定段：只用 2025-01 起的占比（2025 年均 56.9%、2026 年均 55.6%，
    相邻两年年均差 1.3pp，是唯一接近持平的相邻年份）；更早月份特征置 NaN，
    起点也限制在特征可用区间，基线与实验用同一批起点。
  B 全期覆盖校正：分子除以当月全国新车覆盖率 c_m（c_m = 全国新车增换购 / 全国零售），
    把「采集覆盖提升」这个共同趋势扣掉，再除以本省零售。

特征形态：rep_share、rep_share_roll3、rep_share_roll12；目标月 j 用 j-2 月值
（发布滞后 1 月 + 1 月缓冲），多步预测冻结在起点 t-1，不随递推更新。

判据沿用：总量 WAPE 改善 >=1pp 且三窗口同向；或分动力份额误差改善 >=3pp。
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd
import psycopg2

os.environ.setdefault("HF_HUB_OFFLINE", "1")

TASK_DIR = Path(__file__).resolve().parents[2]
ROOT = TASK_DIR.parents[3]
OUT = TASK_DIR / "outputs" / "replacement"
TABLE = "public.forecast_province_powertrain_monthly"
FLOW_CSV = os.environ.get("REPLACEMENT_CSV") or (
    r"C:\Users\legio\WorkBuddy\2026-11-19-11-07-28\catarc-sales"
    r"\增换购_5年全量_2022-01至2026-10.csv")

PROVINCES = ["广东", "山东", "上海", "陕西", "宁夏"]
CATS = ["ice", "bev", "phev", "hev"]  # phev 含增程
COLS = ["total"] + CATS
HORIZONS = [1, 3, 6, 12]
ORIGIN_START = 35
A_START = "2025-01"
CNY = {2022: 2, 2023: 1, 2024: 2, 2025: 1, 2026: 2, 2027: 2, 2028: 1}
SCHEMES = ["A_back", "B_corrected"]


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
                            connect_timeout=8, application_name="chronos008-share-test")
    conn.set_session(readonly=True, autocommit=True)
    return conn


def load_retail(conn):
    sql = """
      select to_char(ym,'YYYY-MM') as ym, province,
             powertrain_code as pt, is_erev, sum(quantity)::bigint as qty
      from %s group by 1,2,3,4
    """ % TABLE
    df = pd.read_sql(sql, conn)
    base = df[df["pt"] != "erev"].copy()
    erev = df[df["is_erev"] == "是"].copy()
    erev["pt"] = "erev"
    out = pd.concat([base, erev], ignore_index=True).groupby(
        ["ym", "province", "pt"], as_index=False)["qty"].sum()
    return out


def build_panels(raw, months, provinces):
    panels = {}
    for prov in provinces:
        sub = raw[raw["province"] == prov]
        wide = (sub.pivot_table(index="ym", columns="pt", values="qty", aggfunc="sum")
                .reindex(index=months).fillna(0.0))
        f = pd.DataFrame(index=months)
        for c in CATS:
            if c == "phev":
                f["phev"] = (wide.get("phev", pd.Series(0.0, index=months))
                             + wide.get("erev", pd.Series(0.0, index=months)))
            else:
                f[c] = wide.get(c, pd.Series(0.0, index=months))
        f["total"] = f[CATS].sum(axis=1)
        panels[prov] = f[COLS].astype(float)
    return panels


def load_offline(path):
    """无库复现：从 province_monthly_five_class.csv 还原 (ym, province, pt, qty) 长表。"""
    d = pd.read_csv(path)
    d["ym"] = d["ym"].astype(str)
    parts = []
    for pt, col in (("ice", "ice"), ("bev", "bev"),
                    ("phev", "phev_incl_erev"), ("hev", "hev")):
        t = d[["ym", "province"]].copy()
        t["pt"], t["qty"] = pt, d[col].astype(float)
        parts.append(t)
    return pd.concat(parts, ignore_index=True)


def load_shares(months, retail_by_prov, nat_retail, path=None):
    fl = pd.read_csv(path or FLOW_CSV, encoding="utf-8-sig", dtype=str)
    fl = fl[fl["增换购年月"].astype(str).str.match(r"^\d{4}-\d{2}$")].copy()
    fl["数量"] = pd.to_numeric(fl["数量"])
    new = fl[fl["后车新车二手车"] == "新车"].copy()
    new["ym"] = new["增换购年月"].astype(str)

    by_prov = new.groupby(["ym", "后车使用省份"])["数量"].sum()
    nat_new = new.groupby("ym")["数量"].sum()
    cov = pd.Series({m: (float(nat_new.get(m, 0.0)) / float(nat_retail[m])
                        if nat_retail.get(m, 0) else np.nan) for m in months})
    # 校正因子不能用当月覆盖率：全国口径下会退化成恒等 100（分子即覆盖率本身），
    # 采集口径是慢变量，用 12 个月滚动均值（截至当月，不涉未来）。
    cov_s = cov.rolling(12, min_periods=6).mean()
    start_idx = months.index(A_START)

    feat_a, feat_b = {}, {}
    targets = [("全国", None)] + [(p, p) for p in PROVINCES]
    for key, prov in targets:
        if prov is None:
            num = pd.Series([float(nat_new.get(m, 0.0)) for m in months], index=months)
            den = pd.Series([float(nat_retail[m]) for m in months], index=months)
        else:
            num = pd.Series([float(by_prov.get((m, prov), 0.0)) for m in months],
                            index=months)
            den = pd.Series([float(retail_by_prov.get((m, prov), 0.0)) for m in months],
                            index=months)
        raw_share = 100.0 * num / den.replace(0.0, np.nan)
        corr = 100.0 * (num / cov_s) / den.replace(0.0, np.nan)

        for tag, s, keep_from in (("A_back", raw_share, start_idx),
                                  ("B_corrected", corr, 0)):
            r3 = s.rolling(3, min_periods=1).mean()
            r12 = s.rolling(12, min_periods=6).mean()
            dst = feat_a if tag == "A_back" else feat_b
            for j, m in enumerate(months):
                if j < keep_from:
                    dst[(key, m)] = {"rep_share": np.nan, "rep_share_roll3": np.nan,
                                     "rep_share_roll12": np.nan}
                else:
                    dst[(key, m)] = {"rep_share": float(s.loc[m]),
                                     "rep_share_roll3": float(r3.loc[m]),
                                     "rep_share_roll12": float(r12.loc[m])}
    meta = {
        "numerator": "后车新车二手车=新车 的 数量 求和（按后车使用省份归集；全国=全表新车行）",
        "denominator": "省级：forecast_province_powertrain_monthly 四类合计；全国：retail_monthly.csv total",
        "cov_new_2022_mean": round(float(np.mean([100 * cov.iloc[i] for i in range(12)])), 1),
        "cov_new_2026_mean": round(float(np.mean([100 * cov.iloc[-10:]])), 1),
        "A_start": A_START,
        "A_first_usable_origin": months[start_idx + 1],
        "B_correction": "校正因子 = 全国新车覆盖率的 12 个月滚动均值（截至特征月），避免当月相除退化为常数",
    }
    return feat_a, feat_b, meta


def ym_index(ym):
    y, m = ym.split("-")
    return int(y) * 12 + int(m)


def add_months(ym, k):
    t = ym_index(ym) + k
    y, m = divmod(t - 1, 12)
    return "%04d-%02d" % (y, m + 1)


def feature_row(hist, ym, t0, extra=None):
    y, m = int(ym[:4]), int(ym[5:7])
    f = {"month": m, "month_sin": np.sin(2 * np.pi * m / 12),
         "month_cos": np.cos(2 * np.pi * m / 12),
         "cny": 1 if CNY.get(y) == m else 0, "t": ym_index(ym) - t0}
    for c in COLS:
        s = hist[c].values
        for k in (1, 2, 3, 6, 12):
            f["%s_lag%d" % (c, k)] = s[-k] if len(s) >= k else np.nan
        f["%s_roll3" % c] = float(np.mean(s[-3:]))
        f["%s_roll12" % c] = float(np.mean(s[-12:])) if len(s) >= 12 else np.nan
    if extra is not None:
        f.update(extra)
    return f


def lgbm_path(panel, origin_idx, months, feat, use_feat, steps=12):
    import lightgbm as lgb

    train = panel.iloc[:origin_idx + 1]
    t0 = ym_index(train.index[0])
    rows, ys = [], {c: [] for c in COLS}
    for i in range(12, len(train)):
        ym = train.index[i]
        ex = None
        if use_feat:
            j = months.index(ym)
            if j >= 2:
                ex = feat.get(months[j - 2])
        rows.append(feature_row(train.iloc[:i], ym, t0, ex))
        for c in COLS:
            ys[c].append(float(train[c].iloc[i]))
    X = pd.DataFrame(rows)
    models = {}
    for col in COLS:
        m = lgb.LGBMRegressor(
            objective="quantile", alpha=0.5, n_estimators=250,
            learning_rate=0.05, num_leaves=7, min_child_samples=8,
            subsample=0.9, colsample_bytree=0.9, random_state=42, verbose=-1)
        m.fit(X, ys[col])
        models[col] = m
    hist = train.copy()
    columns = list(X.columns)
    frozen = feat.get(months[origin_idx - 1]) if use_feat else None
    out = {}
    for k in range(1, steps + 1):
        ym = add_months(months[origin_idx], k)
        x = pd.DataFrame([feature_row(hist, ym, t0, frozen)])[columns]
        vals = {c: max(float(models[c].predict(x)[0]), 1.0) for c in COLS}
        out[k] = vals
        hist.loc[ym] = vals
    return out


def wape(pred, act):
    a = sum(act)
    return 100.0 * sum(abs(p - q) for p, q in zip(pred, act)) / a if a > 0 else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--flow-csv", default=FLOW_CSV, help="增换购 D 档全量 CSV")
    ap.add_argument("--out-dir", default=str(OUT))
    ap.add_argument("--offline-csv", default=None,
                    help="用本地分省五类 CSV 代替数据库（断网复现）")
    ap.add_argument("--targets", default="", help="逗号分隔目标，如 全国,陕西；空=全部")
    args = ap.parse_args()
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)

    if args.offline_csv:
        raw = load_offline(args.offline_csv)
    else:
        conn = connect()
        raw = load_retail(conn)
        conn.close()

    months = sorted(raw["ym"].unique())
    n = len(months)
    assert months[0] == "2022-01" and months[-1] == "2026-10", months

    prov_retail = raw.groupby(["ym", "province"])["qty"].sum()
    panels = build_panels(raw, months, PROVINCES)

    nat = pd.read_csv(ROOT / "forecast-engine" / "data" / "retail_monthly.csv")
    nat = nat.set_index("ym").reindex(months)
    nat_panel = pd.DataFrame(index=months)
    nat_panel["total"] = nat["total"].astype(float)
    nat_panel["ice"] = nat["ice"].astype(float)
    nat_panel["bev"] = nat["bev"].astype(float)
    nat_panel["phev"] = nat["phev"].astype(float)
    nat_panel["hev"] = nat["hev"].astype(float)
    panels = {"全国": nat_panel[COLS], **panels}
    if args.targets:
        want = [t.strip() for t in args.targets.split(",") if t.strip()]
        panels = {k: v for k, v in panels.items() if k in want}

    nat_retail = nat["total"].astype(float).to_dict()
    retail_lookup = {(m, p): float(v) for (m, p), v in prov_retail.items()}
    feat_a, feat_b, meta = load_shares(months, retail_lookup, nat_retail, args.flow_csv)
    feats = {"A_back": feat_a, "B_corrected": feat_b}

    origins = list(range(ORIGIN_START, n))
    cells = []
    for key, panel in panels.items():
        base = {i: lgbm_path(panel, i, months, None, False, steps=max(HORIZONS))
                for i in origins}
        print("[base] %s done" % key, flush=True)
        for scheme in SCHEMES:
            fmap = {m: feats[scheme][(key, m)] for m in months}
            paths = {i: lgbm_path(panel, i, months, fmap, True,
                                  steps=max(HORIZONS)) for i in origins}
            print("[%s] %s done" % (scheme, key), flush=True)
            for h in HORIZONS:
                idxs = [i for i in origins if i + h < n
                        and panel["total"].iloc[i + h] > 0
                        and (scheme == "B_corrected" or months[i - 1] >= A_START)]
                if len(idxs) < 6:
                    continue
                wins = [w for w in np.array_split(np.array(idxs), 3)]
                rec = {"target": key, "h": h, "scheme": scheme, "n_origins": len(idxs)}
                act_total = [float(panel["total"].iloc[i + h]) for i in idxs]
                for tag, src in (("base", base), ("share", paths)):
                    pa = [src[i][h]["total"] for i in idxs]
                    rec["wape_" + tag] = round(wape(pa, act_total), 2)
                    err, nsh = 0.0, 0
                    for i in idxs:
                        p = src[i][h]
                        tot = max(p["total"], 1e-9)
                        at = max(float(panel["total"].iloc[i + h]), 1e-9)
                        for c in CATS:
                            err += abs(p[c] / tot - float(panel[c].iloc[i + h]) / at) * 100
                            nsh += 1
                    rec["share_mae_" + tag] = round(err / nsh, 3)
                    wv = []
                    for w in wins:
                        wi = [int(i) for i in w]
                        if len(wi) < 2:
                            wv.append(None)
                        else:
                            wv.append(wape([src[i][h]["total"] for i in wi],
                                           [float(panel["total"].iloc[i + h]) for i in wi]))
                    rec["win_wape_" + tag] = [None if v is None else round(v, 2)
                                              for v in wv]
                rec["delta_wape"] = round(rec["wape_share"] - rec["wape_base"], 2)
                rec["delta_share"] = round(rec["share_mae_share"] - rec["share_mae_base"], 3)
                rec["win_delta"] = [
                    None if (b is None or f is None) else round(f - b, 2)
                    for b, f in zip(rec["win_wape_base"], rec["win_wape_share"])]
                rec["pass_total"] = bool(rec["delta_wape"] <= -1.0
                                        and all(d is not None and d < 0
                                                for d in rec["win_delta"]))
                rec["pass_share"] = bool(rec["delta_share"] <= -3.0)
                cells.append(rec)
                print("%-6s %-12s h=%-2d base=%.2f share=%.2f d=%+.2f "
                      "sh %.3f->%.3f d=%+.3f"
                      % (key, scheme, h, rec["wape_base"], rec["wape_share"],
                         rec["delta_wape"], rec["share_mae_base"],
                         rec["share_mae_share"], rec["delta_share"]), flush=True)

    df = pd.DataFrame(cells)
    df.to_csv(out / "replacement_share_feature_cells.csv", index=False,
              encoding="utf-8-sig")
    summary = {
        "protocol": {
            "targets": list(panels.keys()), "horizons": HORIZONS,
            "origins": origins, "schemes": SCHEMES,
            "classes": CATS, "note": "phev 含增程；仅四类口径",
            "features": ["rep_share", "rep_share_roll3", "rep_share_roll12"],
            "leakage_rule": "目标月 j 用 j-2 占比；多步冻结在起点 t-1",
            "criteria": {"total": "delta_wape<=-1 且三窗口同向",
                         "share": "delta_share<=-3pp"},
            "first_buy_share": "1 - rep_share（严格互补，未单列特征）"},
        "coverage": meta,
        "overall": {},
        "by_scheme": {},
    }
    for scheme in SCHEMES:
        sub = df[df["scheme"] == scheme]
        summary["by_scheme"][scheme] = {
            "cells": len(sub),
            "pass_total": int(sub["pass_total"].sum()),
            "pass_share": int(sub["pass_share"].sum()),
            "mean_delta_wape": round(float(sub["delta_wape"].mean()), 2),
            "median_delta_wape": round(float(sub["delta_wape"].median()), 2),
            "improved_cells": int((sub["delta_wape"] < 0).sum()),
            "mean_delta_share": round(float(sub["delta_share"].mean()), 3),
        }
    summary["overall"] = {
        "cells": len(df),
        "pass_total": int(df["pass_total"].sum()),
        "pass_share": int(df["pass_share"].sum()),
        "mean_delta_wape": round(float(df["delta_wape"].mean()), 2),
        "improved_cells": int((df["delta_wape"] < 0).sum()),
    }
    summary["cells"] = cells
    (out / "replacement_share_feature_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary["overall"], ensure_ascii=False))
    print(json.dumps(summary["by_scheme"], ensure_ascii=False))


if __name__ == "__main__":
    main()
