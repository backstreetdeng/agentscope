# -*- coding: utf-8 -*-
"""CHRONOS-010 修订 A：用 23 省油价面板重跑 oil-prov-1（判据不变，D1 改用真实覆盖）。

冻结件：outputs/erev_ab/oil_protocol.md「修订 A」（2026-11-26 冻结后开跑）。
只读，不改生产默认。

数据：
  data/passenger-forecast/prov-oil/prov_oil_monthly.csv（92# 元/升省月；辽宁为元/吨，剔除）
  data/passenger-forecast/prov-oil/prov_oil_events.csv（审计用）
  data/province_monthly_five_class.csv（ICE 份额/销量）
  CHRONOS-009 outputs/p1/oil/oil_monthly_panel.csv（全国 dnet / Brent）

判定：
  D1-a 覆盖省数 ≥20；D1-b ≥15 省有 ≥36 个有价月且最长连续 ≥24 月；
  D1-c 双向 FE 后 log 价格残余标准差 ≥0.1%；
  D2 残余变异或有 F≥10 的工具；D3 β<0；D4 CI 不含 0；
  D5 份额半宽 ≤5pp 或相对 ≤50%；D6 leads 联合 p≥0.05；D7 ≥2 设定同向显著。

用法：python share-files/tasks/CHRONOS-010/tools/oil_estimability_panel.py
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

TASK = Path(__file__).resolve().parents[1]
ENGINE = TASK.parents[2]
ROOT = ENGINE.parent
OIL_M = ROOT / "data" / "passenger-forecast" / "prov-oil" / "prov_oil_monthly.csv"
OIL_E = ROOT / "data" / "passenger-forecast" / "prov-oil" / "prov_oil_events.csv"
FIVE = ENGINE / "data" / "province_monthly_five_class.csv"
NAT = ENGINE / "share-files" / "tasks" / "CHRONOS-009" / "outputs" / "p1" / "oil" / "oil_monthly_panel.csv"
OUT = TASK / "outputs" / "erev_ab"

SAMPLE = ("2022-01", "2026-02")
EVENT_THRESHOLD = 300.0
EVENT_SPACING_DAYS = 210


# ------------------------------------------------------------------ 工具
def ols_cluster(y, X, groups):
    n, k = X.shape
    XtX_inv = np.linalg.pinv(X.T @ X)
    beta = XtX_inv @ (X.T @ y)
    e = y - X @ beta
    meat = np.zeros((k, k))
    G = 0
    for g in np.unique(groups):
        m = groups == g
        Xg, eg = X[m], e[m]
        s = Xg.T @ eg
        meat += np.outer(s, s)
        G += 1
    V = XtX_inv @ meat @ XtX_inv
    if G > 1:
        V *= G / (G - 1.0)
    return beta, V, e, n, k, G


def wald(beta, V, idx):
    idx = list(idx)
    b = beta[idx]
    sub = V[np.ix_(idx, idx)]
    stat = float(b @ np.linalg.pinv(sub) @ b) / len(idx)
    p = float(1 - stats.f.cdf(stat, len(idx), 10 ** 6))
    return stat, p


def ci(beta, V, i):
    se = float(np.sqrt(max(V[i, i], 1e-18)))
    z = stats.norm.ppf(0.975)
    return beta[i] - z * se, beta[i] + z * se, se


def dummies(s, prefix):
    return pd.get_dummies(s, prefix=prefix, drop_first=True).astype(float)


def longest_run(yms):
    ords = sorted(pd.Period(y, freq="M").ordinal for y in yms)
    if not ords:
        return 0
    best = cur = 1
    for a, b in zip(ords, ords[1:]):
        cur = cur + 1 if b == a + 1 else 1
        best = max(best, cur)
    return best


# ------------------------------------------------------------------ 数据
def load_panel():
    m = pd.read_csv(OIL_M)
    m = m[(m["单位"] == "元/升") & m["92号"].notna()].copy()
    m = m[(m["月份"] >= SAMPLE[0]) & (m["月份"] <= SAMPLE[1])]
    px = m.groupby(["省份", "月份"])["92号"].mean().reset_index()
    px = px.rename(columns={"省份": "province", "月份": "ym", "92号": "price"})

    five = pd.read_csv(FIVE)
    five = five[(five.ym >= SAMPLE[0]) & (five.ym <= SAMPLE[1])].copy()
    five["five_total"] = five[["ice", "bev", "hev", "phev", "erev"]].sum(axis=1)
    five["ice_share_pp"] = five["ice"] / five["five_total"] * 100.0
    five["log_ice"] = np.log(five["ice"].clip(lower=1))

    df = five.merge(px, on=["province", "ym"], how="left")
    df["log_price"] = np.log(df["price"])
    df["month"] = pd.PeriodIndex(df["ym"], freq="M").month
    df["cny"] = df["ym"].isin(["2022-02", "2023-01", "2024-02", "2025-01", "2026-02"]).astype(int)
    tmap = {ym: k for k, ym in enumerate(sorted(df["ym"].unique()))}
    df["t"] = df["ym"].map(tmap) / 12.0

    # 省内差分（只在相邻月之间）
    df = df.sort_values(["province", "ym"]).reset_index(drop=True)
    for c in ("ice_share_pp", "log_ice", "log_price"):
        df["d_" + c] = df.groupby("province")[c].diff()
        gap = df.groupby("province")["t"].diff()
        df.loc[gap.isna() | (gap > 1.0 / 12.0 + 1e-9), "d_" + c] = np.nan
    return df


def coverage(px: pd.DataFrame):
    rows = []
    for p, g in px.groupby("province"):
        rows.append(dict(province=p, n_months=int(len(g)), longest_run=int(longest_run(g["ym"]))))
    cov = pd.DataFrame(rows).sort_values("n_months", ascending=False)
    return cov


def identification(df: pd.DataFrame):
    d = df.dropna(subset=["log_price"]).copy()
    s = d["log_price"] - d.groupby("province")["log_price"].transform("mean")
    s = s - d.groupby("ym")["log_price"].transform("mean")
    resid_sd = float(s.std(ddof=0))
    total_sd = float(d["log_price"].std(ddof=0))
    month_explained = float(1 - d.groupby("ym")["log_price"].transform("mean").var(ddof=0)
                            / max(total_sd ** 2, 1e-18))
    return dict(n_obs=int(len(d)), n_prov=int(d["province"].nunique()),
                resid_sd_log_price=resid_sd, total_sd_log_price=total_sd,
                month_fe_variance_share=month_explained,
                resid_pct=resid_sd * 100.0)


# ------------------------------------------------------------------ 设定
def fe_model(df, ycol):
    d = df.dropna(subset=[ycol, "log_price"]).copy()
    prov = dummies(d["province"], "p")
    mon = dummies(d["month"], "m")
    trend = pd.DataFrame(
        {f"tr_{p}": (d["province"] == p).astype(float) * d["t"].values
         for p in sorted(d["province"].unique())})
    X = np.column_stack([d["log_price"].values, d["cny"].values,
                         prov.values, mon.values, trend.values, np.ones(len(d))])
    g = pd.factorize(d["province"])[0]
    beta, V, _, n, k, G = ols_cluster(d[ycol].values, X, g)
    lo, hi, se = ci(beta, V, 0)
    return dict(coef=float(beta[0]), se=se, ci_low=lo, ci_high=hi,
                p=float(2 * (1 - stats.norm.cdf(abs(beta[0] / se)))),
                halfwidth=float((hi - lo) / 2), n=int(n), clusters=int(G))


def diff_model(df, ycol):
    d = df.dropna(subset=["d_" + ycol, "d_log_price"]).copy()
    mon = dummies(d["month"], "m")
    X = np.column_stack([d["d_log_price"].values, d["cny"].values, mon.values,
                         np.ones(len(d))])
    g = pd.factorize(d["province"])[0]
    beta, V, _, n, k, G = ols_cluster(d["d_" + ycol].values, X, g)
    lo, hi, se = ci(beta, V, 0)
    return dict(coef=float(beta[0]), se=se, ci_low=lo, ci_high=hi,
                p=float(2 * (1 - stats.norm.cdf(abs(beta[0] / se)))),
                halfwidth=float((hi - lo) / 2), n=int(n), clusters=int(G))


def iv_model(df, ycol, brent):
    d = df.merge(brent, left_on="ym", right_index=True, how="left")
    d = d.sort_values(["province", "ym"]).reset_index(drop=True)
    d["dbrent"] = d.groupby("province")["brent"].diff()
    d["dbrent_l1"] = d.groupby("province")["dbrent"].shift(1)
    d = d.dropna(subset=["d_" + ycol, "d_log_price", "dbrent", "dbrent_l1"]).copy()
    mon = dummies(d["month"], "m")
    W = np.column_stack([d["cny"].values, mon.values, np.ones(len(d))])
    Z = d[["dbrent", "dbrent_l1"]].values
    x = d["d_log_price"].values
    y = d["d_" + ycol].values
    g = pd.factorize(d["province"])[0]

    Xf = np.hstack([Z, W])
    bf, Vf, _, n, k, G = ols_cluster(x, Xf, g)
    F, Fp = wald(bf, Vf, [0, 1])
    xhat = (Xf @ bf).reshape(-1, 1)

    X2 = np.hstack([xhat, W])
    b2, V2, _, n2, k2, G2 = ols_cluster(y, X2, g)
    lo, hi, se = ci(b2, V2, 0)
    return dict(coef=float(b2[0]), se=se, ci_low=lo, ci_high=hi,
                p=float(2 * (1 - stats.norm.cdf(abs(b2[0] / se)))),
                halfwidth=float((hi - lo) / 2), first_stage_F=F,
                first_stage_p=Fp, n=int(n2), clusters=int(G2))


def pick_events(dnet: pd.Series):
    cand = dnet[dnet.abs() >= EVENT_THRESHOLD].sort_values(key=lambda s: s.abs(), ascending=False)
    chosen = []
    for ym in cand.index:
        ts = pd.Period(ym, freq="M").to_timestamp()
        if all(abs((ts - pd.Period(t, freq="M").to_timestamp()).days) >= EVENT_SPACING_DAYS
               for t in chosen):
            chosen.append(ym)
    return sorted(chosen)


def event_study(df, ycol, events, win=(-4, 3)):
    rels = [k for k in range(win[0], win[1] + 1) if k != -1]
    d = df.dropna(subset=[ycol]).copy()
    prov = dummies(d["province"], "p")
    mon = dummies(d["month"], "m")
    D = pd.DataFrame(0.0, index=d.index, columns=[f"D{k}" for k in rels])
    for p, g in d.groupby("province"):
        yms = list(g["ym"])
        pos = {ym: j for j, ym in enumerate(yms)}
        for e in events:
            if e not in pos:
                continue
            j0 = pos[e]
            for k in rels:
                j = j0 + k
                if 0 <= j < len(yms):
                    D.loc[g.index[j], f"D{k}"] = 1.0
    trend = pd.DataFrame(
        {f"tr_{p}": (d["province"] == p).astype(float) * d["t"].values
         for p in sorted(d["province"].unique())})
    X = np.column_stack([D.values, d["cny"].values, prov.values, mon.values,
                         trend.values, np.ones(len(d))])
    g = pd.factorize(d["province"])[0]
    beta, V, _, n, k, G = ols_cluster(d[ycol].values, X, g)
    path = []
    for j, rel in enumerate(rels):
        lo, hi, se = ci(beta, V, j)
        path.append(dict(rel_k=rel, coef=float(beta[j]), se=se, ci_low=lo, ci_high=hi,
                         p=float(2 * (1 - stats.norm.cdf(abs(beta[j] / se))))))
    idx0 = [rels.index(k) for k in range(0, 4)]
    cb = float(sum(beta[j] for j in idx0))
    cse = float(np.sqrt(sum(V[a, b] for a in idx0 for b in idx0)))
    leads = [rels.index(k) for k in (-4, -3, -2)]
    lF, lp = wald(beta, V, leads)
    return dict(events=events, n_events=len(events), n=int(n), clusters=int(G),
                path=path, cum=cb, cum_se=cse,
                cum_ci=[cb - 1.96 * cse, cb + 1.96 * cse],
                lead_F=lF, lead_p=lp)


# ------------------------------------------------------------------ 判定
def judge(d1, d2, share):
    sig = lambda r: not (r["ci_low"] < 0 < r["ci_high"])
    neg = lambda r: r["coef"] < 0
    D3 = all(neg(share[m]) for m in ("level", "diff", "iv"))
    D4 = all(sig(share[m]) for m in ("level", "diff", "iv"))
    D5 = (share["level"]["halfwidth"] <= 5.0) or (
        share["level"]["halfwidth"] <= 0.5 * abs(share["level"]["coef"]))
    D6 = share["event"]["lead_p"] >= 0.05
    sig_neg = [m for m in ("level", "diff", "iv") if sig(share[m]) and neg(share[m])]
    D7 = len(sig_neg) >= 2
    failed = []
    if not D3:
        failed.append("D3 符号")
    if not D4:
        failed.append("D4 显著（CI 覆盖 0）")
    if not D5:
        failed.append("D5 精度（半宽 >5pp 且相对 >50%）")
    if not D6:
        failed.append("D6 前趋势")
    if not D7:
        failed.append(f"D7 稳健（同向显著 {len(sig_neg)}/3 <2）")
    return dict(D1=d1["passed"], D2=d2["passed"], D3=bool(D3), D4=bool(D4), D5=bool(D5),
                D6=bool(D6), D7=bool(D7), failed_after_D1=failed,
                usable=bool(d1["passed"] and len(failed) == 0),
                verdict=("可进模型（仅覆盖省）" if d1["passed"] and len(failed) == 0
                         else "不可进模型；定为解释性上下文"))


def main():
    px_all = pd.read_csv(OIL_M)
    px_all = px_all[(px_all["单位"] == "元/升") & px_all["92号"].notna()].copy()
    px_all = px_all.rename(columns={"省份": "province", "月份": "ym", "92号": "raw"})
    cov = coverage(px_all)
    px = px_all[(px_all["ym"] >= SAMPLE[0]) & (px_all["ym"] <= SAMPLE[1])]
    df = load_panel()
    ident = identification(df)

    nat = pd.read_csv(NAT, index_col=0)
    nat.index = pd.PeriodIndex(nat.index, freq="M").strftime("%Y-%m")
    nat = nat.loc[SAMPLE[0]:SAMPLE[1]]
    brent = nat["brent"]
    events = pick_events(nat["dnet"].dropna())

    share = {
        "level": fe_model(df, "ice_share_pp"),
        "diff": diff_model(df, "ice_share_pp"),
        "iv": iv_model(df, "ice_share_pp", brent),
        "event": event_study(df, "ice_share_pp", events),
    }
    logice = {
        "level": fe_model(df, "log_ice"),
        "diff": diff_model(df, "log_ice"),
        "iv": iv_model(df, "log_ice", brent),
        "event": event_study(df, "log_ice", events),
    }

    n_cov = int(cov["province"].nunique())
    n_ge36 = int(((cov["n_months"] >= 36) & (cov["longest_run"] >= 24)).sum())
    d1 = {
        "coverage_provinces_any": n_cov,
        "coverage_in_window": int(px["province"].nunique()),
        "provinces_ge36m_run24": n_ge36,
        "resid_sd_log_price": ident["resid_sd_log_price"],
        "resid_pct": ident["resid_pct"],
        "a_coverage_ge20": n_cov >= 20,
        "b_ge15_prov_ge36m": n_ge36 >= 15,
        "c_resid_ge_0p1pct": ident["resid_sd_log_price"] >= 0.001,
        "literal_31_province_rule": False,
        "passed": bool(n_cov >= 20 and n_ge36 >= 15 and ident["resid_sd_log_price"] >= 0.001),
        "coverage_table": cov.to_dict("records"),
    }
    d2 = {
        **ident,
        "first_stage_F_brent": share["iv"]["first_stage_F"],
        "passed": bool(ident["resid_sd_log_price"] > 0
                       or share["iv"]["first_stage_F"] >= 10),
        "note": "双向 FE 残余变异 = 省间调价时点/幅度差异；Brent 工具只识别全国共同变动，"
                "若残余过小则省级弹性实际不可识别。",
    }
    verdict = judge(d1, d2, share)

    out = dict(protocol="oil-prov-1 修订 A", sample=list(SAMPLE),
               n_price_obs=int(df["price"].notna().sum()),
               n_obs_panel=int(df["price"].notna().sum()),
               D1=d1, D2=d2, national_share=share, national_log_ice=logice,
               criterion=verdict,
               notes=["辽宁 92# 仅元/吨，换算系数不可靠，剔除；8 省无任何采集（内蒙古/吉林/黑龙江/西藏/陕西/甘肃/新疆）",
                      "D1 原判据 31 省字面不过；修订 A 按真实覆盖判定，并补跑 D2–D7",
                      "事件时点沿用全国 NDRC |净调价|≥300 元/吨；窗口 −4..+3"],
               generated_by="tools/oil_estimability_panel.py")

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "oil_estimability_panel.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"样本 {SAMPLE[0]}~{SAMPLE[1]}；有价省月 {out['n_price_obs']}；覆盖省 {n_cov}；"
          f"≥36 月且连续≥24 月的省 {n_ge36}")
    print(f"D1: 覆盖≥20={d1['a_coverage_ge20']} 省数≥15={d1['b_ge15_prov_ge36m']} "
          f"残余≥0.1%={d1['c_resid_ge_0p1pct']}（残余 {ident['resid_pct']:.4f}%）→ {d1['passed']}")
    print(f"D2: 残余/月FE 解释 {ident['month_fe_variance_share']:.4f}；"
          f"一阶段 F={d2['first_stage_F_brent']:.1f} → {d2['passed']}")
    for name, r in share.items():
        if name == "event":
            print(f"  事件研究：{r['n_events']} 事件，累计 {r['cum']:+.3f}pp，"
                  f"CI [{r['cum_ci'][0]:+.3f},{r['cum_ci'][1]:+.3f}]，leads p={r['lead_p']:.3f}")
        else:
            print(f"  {name:5s} 份额 β={r['coef']:+.4f} CI[{r['ci_low']:+.4f},{r['ci_high']:+.4f}] "
                  f"p={r['p']:.3f} 半宽={r['halfwidth']:.3f}pp n={r['n']}")
    print("判定：", json.dumps(verdict, ensure_ascii=False))
    print("已写", OUT / "oil_estimability_panel.json")


if __name__ == "__main__":
    main()
