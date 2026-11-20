# -*- coding: utf-8 -*-
"""CHRONOS-008 T023：增换购“流向特征”是否帮预测（四类口径，只读）。

在 M2（LightGBM 分位数 P50 递推）特征结构上，加入分省流向特征，
全国 + 五省、h=1/3/6/12、滚动起点 35..57，与同结构无流向特征基线同格对比。

流向特征（全部来自增换购 D 档，四类：传统燃料/纯电/插混(含增程)/油电混动）：
  目标月 j 的特征取 j-2 月的流向（发布滞后保守按 1 个月，另留 1 个月缓冲）；
  多步预测时冻结在起点 t-1，不随递推更新，避免使用未来信息。
  - 流入总量、流入总量 3 月均值
  - 流入动力份额（4 类）
  - 前车为燃油的置换去向份额（4 类）
  - 流出总量（前省=p）

判据：总量 WAPE 改善 >=1pp 且三个窗口同向；或分动力份额误差改善 >=3pp。

用法（参数均可配置，不再依赖固定绝对路径）：
    set REPLACEMENT_CSV=D:\path\to\增换购_5年全量.csv
    python replacement_flow_feature_test.py                     # 读库 + 默认数据文件
    python replacement_flow_feature_test.py --flow-csv X.csv --out-dir out
    python replacement_flow_feature_test.py --offline-csv province_monthly_five_class.csv \
        --targets 全国,陕西                                     # 无库离线复现（抽样）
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
PANEL_CSV = ROOT / "forecast-engine" / "data" / "province_monthly_five_class.csv"

PROVINCES = ["广东", "山东", "上海", "陕西", "宁夏"]
CATS = ["ice", "bev", "phev", "hev"]  # phev 含增程（四类口径）
COLS = ["total"] + CATS
LABEL = {"ice": "传统燃料", "bev": "纯电", "phev": "插混(含增程)", "hev": "油电混动"}
PT_MAP = {"传统燃料": "ice", "纯电动": "bev",
          "插电式混合动力": "phev", "常规混合动力": "hev"}
HORIZONS = [1, 3, 6, 12]
ORIGIN_START = 35
CNY = {2022: 2, 2023: 1, 2024: 2, 2025: 1, 2026: 2, 2027: 2, 2028: 1}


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
                            connect_timeout=8, application_name="chronos008-flow-test")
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


def load_offline(path):
    """无库复现：从 province_monthly_five_class.csv 还原 (ym, province, pt, qty) 长表。

    phev 列即「插混含增程」，与库表四类口径一致（erev 不单列）。
    """
    d = pd.read_csv(path)
    d["ym"] = d["ym"].astype(str)
    parts = []
    for pt, col in (("ice", "ice"), ("bev", "bev"),
                    ("phev", "phev_incl_erev"), ("hev", "hev")):
        t = d[["ym", "province"]].copy()
        t["pt"], t["qty"] = pt, d[col].astype(float)
        parts.append(t)
    return pd.concat(parts, ignore_index=True)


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


def load_flow(months, path=None):
    fl = pd.read_csv(path or FLOW_CSV, encoding="utf-8-sig")
    fl = fl[fl["增换购年月"].astype(str).str.match(r"^\d{4}-\d{2}$")].copy()
    raw_rows = len(fl)
    fl = fl[fl["前车新能源类型"].isin(PT_MAP) & fl["后车新能源类型"].isin(PT_MAP)].copy()
    dropped = raw_rows - len(fl)
    fl["prev"] = fl["前车新能源类型"].map(PT_MAP)
    fl["next"] = fl["后车新能源类型"].map(PT_MAP)
    fl["ym"] = fl["增换购年月"].astype(str)
    fl["qty"] = fl["数量"].astype(float)

    inf = fl.groupby(["ym", "后车使用省份"])["qty"].sum()
    inp = fl.groupby(["ym", "后车使用省份", "next"])["qty"].sum()
    ice = fl[fl["prev"] == "ice"].groupby(["ym", "后车使用省份", "next"])["qty"].sum()
    outf = fl.groupby(["ym", "前车使用省份"])["qty"].sum()

    feat = {}
    for prov in sorted(set(fl["后车使用省份"]) | set(fl["前车使用省份"])):
        for m in months:
            tot = float(inf.get((m, prov), 0.0))
            row = {"in_total": tot, "out_total": float(outf.get((m, prov), 0.0))}
            for c in CATS:
                v = float(inp.get((m, prov, c), 0.0))
                row["in_share_" + c] = v / tot if tot > 0 else np.nan
                iv = float(ice.get((m, prov, c), 0.0))
                row["ice_to_%s_share" % c] = iv / tot if tot > 0 else np.nan
            feat[(prov, m)] = row

    # 全国聚合
    nat_in = fl.groupby("ym")["qty"].sum()
    nat_next = fl.groupby(["ym", "next"])["qty"].sum()
    nat_ice = fl[fl["prev"] == "ice"].groupby(["ym", "next"])["qty"].sum()
    for m in months:
        tot = float(nat_in.get(m, 0.0))
        row = {"in_total": tot, "out_total": tot}
        for c in CATS:
            v = float(nat_next.get((m, c), 0.0))
            row["in_share_" + c] = v / tot if tot > 0 else np.nan
            iv = float(nat_ice.get((m, c), 0.0))
            row["ice_to_%s_share" % c] = iv / tot if tot > 0 else np.nan
        feat[("全国", m)] = row

    # 3 月滚动
    for prov in sorted({k[0] for k in feat}):
        s = pd.Series([feat[(prov, m)]["in_total"] for m in months], index=months)
        r3 = s.rolling(3, min_periods=1).mean()
        for m in months:
            feat[(prov, m)]["in_total_roll3"] = float(r3.loc[m])
    return feat, {"flow_rows": raw_rows, "dropped_fuelcell_rows": dropped}


def ym_index(ym):
    y, m = ym.split("-")
    return int(y) * 12 + int(m)


def add_months(ym, k):
    t = ym_index(ym) + k
    y, m = divmod(t - 1, 12)
    return "%04d-%02d" % (y, m + 1)


def feature_row(hist, ym, t0, flow=None):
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
    if flow is not None:
        f.update(flow)
    return f


def lgbm_path(panel, origin_idx, months, flow_by_month, use_flow, steps=12):
    import lightgbm as lgb

    train = panel.iloc[:origin_idx + 1]
    t0 = ym_index(train.index[0])
    rows, ys = [], {c: [] for c in COLS}
    for i in range(12, len(train)):
        ym = train.index[i]
        fl = None
        if use_flow:
            j = months.index(ym)
            if j >= 2:
                fl = flow_by_month.get(months[j - 2])
        rows.append(feature_row(train.iloc[:i], ym, t0, fl))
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
    # 多步预测：流向冻结在起点 t-1（最后可得月），不随递推更新
    frozen = flow_by_month.get(months[origin_idx - 1]) if use_flow else None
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

    panels = build_panels(raw, months, PROVINCES)
    flow, flow_meta = load_flow(months, args.flow_csv)

    # 全国：用 retail_monthly.csv 的 total
    nat = pd.read_csv(ROOT / "forecast-engine" / "data" / "retail_monthly.csv")
    nat = nat.set_index("ym").reindex(months)
    nat_panel = pd.DataFrame(index=months)
    nat_panel["total"] = nat["total"].astype(float)
    # 全国四类：ice/bev/phev(含增程)/hev
    nat_panel["ice"] = nat["ice"].astype(float)
    nat_panel["bev"] = nat["bev"].astype(float)
    nat_panel["phev"] = nat["phev"].astype(float)
    nat_panel["hev"] = nat["hev"].astype(float)
    panels = {"全国": nat_panel[COLS], **panels}
    if args.targets:
        want = [t.strip() for t in args.targets.split(",") if t.strip()]
        panels = {k: v for k, v in panels.items() if k in want}

    # 起点与窗口
    origins = list(range(ORIGIN_START, n))
    windows = [[int(v) for v in w] for w in np.array_split(np.array(origins), 3)]

    cells = []
    for key, panel in panels.items():
        panel.attrs["key"] = key
        # 每起点只拟合一次，取 12 步路径供各 h 复用
        paths = {}
        for tag, use_flow in (("base", False), ("flow", True)):
            fa = ({m: flow.get((key, m)) for m in months} if use_flow else None)
            for i in origins:
                paths[(tag, i)] = lgbm_path(panel, i, months, fa, use_flow,
                                            steps=max(HORIZONS))
        print("[fit] %s done (%d paths)" % (key, len(paths)), flush=True)
        for h in HORIZONS:
            idxs = [i for i in origins if i + h < n and panel["total"].iloc[i + h] > 0]
            if len(idxs) < 6:
                continue
            rec = {"target": key, "h": h, "n_origins": len(idxs)}
            act_total = [float(panel["total"].iloc[i + h]) for i in idxs]
            for tag in ("base", "flow"):
                pa = [paths[(tag, i)][h]["total"] for i in idxs]
                rec["wape_" + tag] = round(wape(pa, act_total), 2)
                err, nshare = 0.0, 0
                for i in idxs:
                    p = paths[(tag, i)][h]
                    tot = max(p["total"], 1e-9)
                    at = max(float(panel["total"].iloc[i + h]), 1e-9)
                    for c in CATS:
                        err += abs(p[c] / tot - float(panel[c].iloc[i + h]) / at) * 100
                        nshare += 1
                rec["share_mae_" + tag] = round(err / nshare, 3)
                wins = []
                for w in windows:
                    wi = [i for i in w if i in idxs]
                    if len(wi) < 2:
                        wins.append(None)
                        continue
                    wins.append(wape([paths[(tag, i)][h]["total"] for i in wi],
                                     [float(panel["total"].iloc[i + h]) for i in wi]))
                rec["win_wape_" + tag] = [None if v is None else round(v, 2)
                                          for v in wins]
            rec["delta_wape"] = round(rec["wape_flow"] - rec["wape_base"], 2)
            rec["delta_share"] = round(rec["share_mae_flow"] - rec["share_mae_base"], 3)
            rec["win_delta"] = [
                None if (b is None or f is None) else round(f - b, 2)
                for b, f in zip(rec["win_wape_base"], rec["win_wape_flow"])]
            rec["pass_total"] = bool(rec["delta_wape"] <= -1.0
                                     and all(d is not None and d < 0 for d in rec["win_delta"]))
            rec["pass_share"] = bool(rec["delta_share"] <= -3.0)
            cells.append(rec)
            print("%-6s h=%-2d base=%.2f flow=%.2f d=%+.2f share %.3f->%.3f d=%+.3f"
                  % (key, h, rec["wape_base"], rec["wape_flow"], rec["delta_wape"],
                     rec["share_mae_base"], rec["share_mae_flow"], rec["delta_share"]),
                  flush=True)

    df = pd.DataFrame(cells)
    df.to_csv(out / "replacement_flow_feature_cells.csv", index=False,
              encoding="utf-8-sig")
    summary = {
        "protocol": {
            "targets": list(panels.keys()), "horizons": HORIZONS,
            "origins": origins, "windows": windows,
            "classes": CATS, "note": "phev 含增程；燃料电池行已剔除",
            "flow_features": ["in_total", "in_total_roll3", "in_share_{4类}",
                              "ice_to_{4类}_share", "out_total"],
            "leakage_rule": "目标月 j 用 j-2 月流向；多步预测冻结在起点 t-1",
            "criteria": {"total": "delta_wape<=-1 且三窗口同向",
                         "share": "delta_share<=-3pp"}},
        "flow_meta": flow_meta,
        "cells": cells,
        "overall": {
            "pass_total": int(df["pass_total"].sum()),
            "pass_share": int(df["pass_share"].sum()),
            "mean_delta_wape": round(float(df["delta_wape"].mean()), 2),
            "mean_delta_share": round(float(df["delta_share"].mean()), 3),
            "improved_cells": int((df["delta_wape"] < 0).sum()),
            "total_cells": len(df)},
    }
    (out / "replacement_flow_feature_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary["overall"], ensure_ascii=False))


if __name__ == "__main__":
    main()
