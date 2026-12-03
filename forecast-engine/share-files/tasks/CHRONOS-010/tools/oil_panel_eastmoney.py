# -*- coding: utf-8 -*-
"""CHRONOS-010：以东财分省油价为唯一源，重跑 oil-prov-1 修订 A（判据不动）。

输入：
  146 库 external_data.observation_raw，variable_id in prov_oil_92/95/0
    （31 省 × 125 调价日 = 3872 行/品种，2021-01-01~2026-11-27，元/升，
     period='省份|调价日'；WorkBuddy 2026-11-27 回灌入库 run_id=prov_oil_backfill_20261127_171656。
     湖南 124/125、云南 70/125 行带 8 位小数 → 读取层 round(2)，不回改表）
  data/province_monthly_five_class.csv（ICE 份额/销量）
  CHRONOS-009 outputs/p1/oil/oil_monthly_panel.csv（全国 dnet / Brent）

处理：
  1) 读取层修约到 2 位（round(2)，仅在此层，不改 observation_raw）；
  2) 调价日缺省省 → 沿用上一生效价（carry-forward），并计数标记，不做插值；
  3) 按日展开 -> 按月内生效天数加权 -> 月度价；
  4) 与本地 prov_oil_monthly.csv（元/升、非辽宁）对账；
  5) 复用 oil_estimability_panel 的模型函数，按原判据重跑 D1–D7。

用法：python share-files/tasks/CHRONOS-010/tools/oil_panel_eastmoney.py [--from-xlsx]
  --from-xlsx：回落读 xlsx 副本（库不可用时），产物文件名带 _xlsx 后缀以区分。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

TASK = Path(__file__).resolve().parents[1]
TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TASK.parent / "CHRONOS-009" / "collect"))

import oil_estimability_panel as base  # noqa: E402

ENGINE = TASK.parents[2]
ROOT = ENGINE.parent
XL = ROOT / "data" / "passenger-forecast" / "prov-oil" / "prov_oil_eastmoney_2021_2026.xlsx"
LOCAL = ROOT / "data" / "passenger-forecast" / "prov-oil" / "prov_oil_monthly.csv"
FIVE = ENGINE / "data" / "province_monthly_five_class.csv"
NAT = ENGINE / "share-files" / "tasks" / "CHRONOS-009" / "outputs" / "p1" / "oil" / "oil_monthly_panel.csv"
OUT = TASK / "outputs" / "erev_ab"

SAMPLE = base.SAMPLE
SHEETS = {"92号汽油": "p92", "95号汽油": "p95", "0号柴油": "p0"}
VARS = {"prov_oil_92": "p92", "prov_oil_95": "p95", "prov_oil_0": "p0"}
FILL_LOG = []
TAG = ""          # --from-xlsx 时产物名加 _xlsx 后缀


def load_long() -> pd.DataFrame:
    """读库（默认）或 xlsx（回落）-> province, date, p92/p95/p0（元/升，2 位小数）。"""
    if "--from-xlsx" in sys.argv:
        global TAG
        TAG = "_xlsx"
        frames = []
        for sheet, col in SHEETS.items():
            d = pd.read_excel(XL, sheet_name=sheet)
            d["调价日"] = pd.to_datetime(d["调价日"])
            m = d.melt(id_vars="调价日", var_name="province", value_name=col)
            m = m.rename(columns={"调价日": "date"})
            frames.append(m.set_index(["province", "date"]))
        df = pd.concat(frames, axis=1).reset_index()
    else:
        from load_exo import connect
        c = connect()
        c.set_session(readonly=True)
        cur = c.cursor()
        cur.execute("""
            select variable_id, split_part(period,'|',1) as province,
                   split_part(period,'|',2)::date as date, value
            from external_data.observation_raw
            where variable_id in ('prov_oil_92','prov_oil_95','prov_oil_0')
        """)
        rows = cur.fetchall()
        c.close()
        df = (pd.DataFrame(rows, columns=["variable_id", "province", "date", "value"])
                .pivot(index=["province", "date"], columns="variable_id", values="value")
                .rename(columns=VARS).reset_index())
        FILL_LOG.append(f"DB 读取 {len(rows)} 行，run_id=prov_oil_backfill_20261127_171656")
    for col in SHEETS.values():
        raw = df[col].copy()
        df[col] = df[col].round(2)              # 湖南/云南 8 位小数：读取层修约
        changed = ((raw - df[col]).abs() > 1e-9) & raw.notna()
        if changed.any():
            FILL_LOG.append(f"{col}: 修约 {int(changed.sum())} 个单元格")
    return df.sort_values(["province", "date"]).reset_index(drop=True)


def carry_forward(df: pd.DataFrame) -> pd.DataFrame:
    """调价日缺省 -> 沿用上一生效价；计数，不插值。"""
    out = []
    for p, g in df.groupby("province", sort=True):
        g = g.sort_values("date").copy()
        for col in SHEETS.values():
            filled = g[col].isna() & g[col].ffill().notna()
            if filled.any():
                g.loc[filled, col + "_ffill"] = 1
                FILL_LOG.append(f"{p} {col} 沿用上一价 {int(filled.sum())} 个调价日")
            else:
                g[col + "_ffill"] = 0
            g[col] = g[col].ffill()
        out.append(g)
    return pd.concat(out, ignore_index=True)


def to_monthly(df: pd.DataFrame) -> pd.DataFrame:
    """按日展开（生效价阶梯）-> 月内天数加权均价。"""
    rows = []
    for p, g in df.groupby("province", sort=True):
        g = g.sort_values("date")
        idx = pd.date_range("2021-01-01", "2026-11-30", freq="D")
        mon_idx = pd.date_range("2021-01-01", "2026-11-01", freq="MS")
        step = g.set_index("date")[list(SHEETS.values())].reindex(idx).ffill()
        tmp = pd.DataFrame({"province": p, "ym": mon_idx.strftime("%Y-%m")})
        for col in SHEETS.values():
            tmp[col] = step[col].resample("MS").mean().reindex(mon_idx).values
            ff = g.set_index("date")[col + "_ffill"].reindex(idx).fillna(0)
            tmp[col + "_ffill_days"] = ff.resample("MS").sum().reindex(mon_idx).values
        rows.append(tmp)
    return pd.concat(rows, ignore_index=True).sort_values(["province", "ym"]).reset_index(drop=True)


def build_df(monthly: pd.DataFrame) -> pd.DataFrame:
    five = pd.read_csv(FIVE)
    five = five[(five.ym >= SAMPLE[0]) & (five.ym <= SAMPLE[1])].copy()
    five["five_total"] = five[["ice", "bev", "hev", "phev", "erev"]].sum(axis=1)
    five["ice_share_pp"] = five["ice"] / five["five_total"] * 100.0
    five["log_ice"] = np.log(five["ice"].clip(lower=1))

    px = monthly[["province", "ym", "p92"]].rename(columns={"p92": "price"})
    px = px[(px.ym >= SAMPLE[0]) & (px.ym <= SAMPLE[1])]
    df = five.merge(px, on=["province", "ym"], how="left")
    df["log_price"] = np.log(df["price"])
    df["month"] = pd.PeriodIndex(df["ym"], freq="M").month
    df["cny"] = df["ym"].isin(["2022-02", "2023-01", "2024-02", "2025-01", "2026-02"]).astype(int)
    tmap = {ym: k for k, ym in enumerate(sorted(df["ym"].unique()))}
    df["t"] = df["ym"].map(tmap) / 12.0
    df = df.sort_values(["province", "ym"]).reset_index(drop=True)
    for c in ("ice_share_pp", "log_ice", "log_price"):
        df["d_" + c] = df.groupby("province")[c].diff()
        gap = df.groupby("province")["t"].diff()
        df.loc[gap.isna() | (gap > 1.0 / 12.0 + 1e-9), "d_" + c] = np.nan
    return df


def reconcile(monthly: pd.DataFrame) -> dict:
    loc = pd.read_csv(LOCAL)
    loc["p92"] = pd.to_numeric(loc["92号"], errors="coerce")
    loc = loc[loc.p92.notna() & (loc.p92 < 20)][["省份", "月份", "p92"]]
    loc = loc.rename(columns={"省份": "province", "月份": "ym"})
    mg = loc.merge(monthly[["province", "ym", "p92"]], on=["province", "ym"], how="inner",
                   suffixes=("_local", "_em"))
    mg["diff"] = mg["p92_local"] - mg["p92_em"]
    mg.to_csv(OUT / f"oil_reconcile_v2{TAG}.csv", index=False, encoding="utf-8-sig")
    d = mg["diff"]
    return dict(n=len(mg), mean=float(d.mean()), sd=float(d.std()),
                p50=float(d.median()), p75=float(d.abs().quantile(0.75)),
                max_abs=float(d.abs().max()),
                n_gt_015=int((d.abs() > 0.15).sum()))


def coverage(monthly: pd.DataFrame) -> dict:
    w = monthly[(monthly.ym >= SAMPLE[0]) & (monthly.ym <= SAMPLE[1]) & monthly.p92.notna()]
    per = w.groupby("province")["ym"].agg(["count", "nunique"])
    runs = {p: base.longest_run(g["ym"]) for p, g in w.groupby("province")}
    ge36 = int(sum((int(per.loc[p, "count"]) >= 36) and (runs[p] >= 24) for p in per.index))
    return dict(provinces_any=int(monthly.p92.notna().groupby(monthly.province).any().sum()),
                provinces_in_window=int(len(per)),
                province_months_in_window=int(per["count"].sum()),
                provinces_ge36_run24=ge36,
                literal_31=bool(len(per) == 31),
                per_province={p: dict(months=int(per.loc[p, "count"]), longest_run=int(runs[p]))
                              for p in per.index})


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    long = load_long()
    long = carry_forward(long)
    monthly = to_monthly(long)

    monthly.to_csv(OUT / f"prov_oil_monthly_v2{TAG}.csv", index=False, encoding="utf-8-sig")
    long.to_csv(OUT / f"prov_oil_eastmoney_long{TAG}.csv", index=False, encoding="utf-8-sig")
    rec = reconcile(monthly)
    cov = coverage(monthly)

    df = build_df(monthly)
    nat = pd.read_csv(NAT)
    nat = nat.rename(columns={"Unnamed: 0": "ym"})
    nat["ym"] = pd.PeriodIndex(nat["ym"], freq="M").strftime("%Y-%m")
    brent = nat.set_index("ym")["brent"].astype(float)
    dnet = nat.set_index("ym")["dnet"].astype(float).loc[SAMPLE[0]:SAMPLE[1]]
    events = base.pick_events(dnet)

    share = dict(level=base.fe_model(df, "ice_share_pp"),
                 diff=base.diff_model(df, "ice_share_pp"),
                 iv=base.iv_model(df, "ice_share_pp", brent),
                 event=base.event_study(df, "ice_share_pp", events))
    level_log = dict(level=base.fe_model(df, "log_ice"),
                     diff=base.diff_model(df, "log_ice"),
                     iv=base.iv_model(df, "log_ice", brent),
                     event=base.event_study(df, "log_ice", events))

    ident = base.identification(df)
    d1 = dict(passed=(cov["provinces_any"] >= 20 and cov["provinces_ge36_run24"] >= 15
                      and ident["resid_pct"] >= 0.1),
              **{k: cov[k] for k in ("provinces_any", "provinces_in_window",
                                     "province_months_in_window", "provinces_ge36_run24",
                                     "literal_31")},
              resid_pct=ident["resid_pct"])
    d2 = dict(passed=(ident["resid_pct"] >= 0.1 or share["iv"]["first_stage_F"] >= 10), **ident)

    verdict = base.judge(d1, d2, share)
    result = dict(source=("xlsx fallback" if TAG else
                          "eastmoney RPTA_WEB_YJ_JH via 146db observation_raw "
                          "run_id=prov_oil_backfill_20261127_171656"),
                  sample=list(SAMPLE), coverage=cov, reconcile=rec,
                  fix_log=FILL_LOG, D1=d1, D2=d2, share=share, log_ice=level_log,
                  events=events, verdict=verdict)
    (OUT / f"oil_panel_v2{TAG}.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    print(json.dumps(dict(coverage={k: cov[k] for k in
                                    ("provinces_any", "provinces_in_window",
                                     "province_months_in_window", "provinces_ge36_run24",
                                     "literal_31")},
                          reconcile=rec, D1=d1["passed"], D2=d2["passed"],
                          share={k: {kk: round(vv, 4) if isinstance(vv, (int, float)) else vv
                                     for kk, vv in v.items() if kk != "path"}
                                 for k, v in share.items()},
                          verdict=verdict["failed_after_D1"], usable=verdict["usable"]),
                     ensure_ascii=False, indent=2, default=str))
    print("fix_log:", FILL_LOG[:12])


if __name__ == "__main__":
    main()
