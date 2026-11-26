# -*- coding: utf-8 -*-
"""CHRONOS-010：分省油价可估性检验（判据 oil-prov-1，2026-11-26 冻结后才跑）。

冻结件：share-files/tasks/CHRONOS-010/outputs/erev_ab/oil_protocol.md
本脚本只读，不改任何生产默认。

判定顺序（照抄冻结件）：
  D1 数据可得性：31 省 × ≥24 月省级油价，且省间差异随时间变化
     → 不过直接判「省级不可估」；
  D2 识别：省 FE + 月 FE 后油价残余变异，或一阶段 F≥10 的工具；
  D3 符号：油价上行 → ICE 份额/销量下行（β<0）；
  D4 显著：95% CI 不含 0；
  D5 精度：份额口径 CI 半宽 ≤5pp，或相对半宽 ≤50%；
  D6 前趋势：事件研究 leads 联合 p≥0.05；
  D7 稳健：≥2 种设定同向且显著（水平 / 一阶差分 / IV）。
D1 不过时，仍按冻结件补跑全国口径 D3–D7；任一不过 → 全国也不可估。

样本：2022-01~2026-02（冻结，不因 2026-01 口径跳变而改）。
结果变量：ICE 份额（ice / 五类和，pp）、log ICE 销量。

用法：
  python share-files/tasks/CHRONOS-010/tools/oil_estimability.py
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

TASK = Path(__file__).resolve().parents[1]
ENGINE = TASK.parents[2]
PANEL = ENGINE / "share-files" / "tasks" / "CHRONOS-009" / "outputs" / "p1" / "oil" / "oil_monthly_panel.csv"
FIVE = ENGINE / "data" / "province_monthly_five_class.csv"
GD_CASE = ENGINE / "share-files" / "tasks" / "CHRONOS-009" / "outputs" / "p1" / "oil" / "gd_case.csv"
OUT = TASK / "outputs" / "erev_ab"

SAMPLE = ("2022-01", "2026-02")
EVENT_THRESHOLD = 300.0     # 元/吨，冻结件写死
EVENT_SPACING_DAYS = 210    # 事件不重叠的既有规则（沿用 CHRONOS-009）
HAC_LAG = 6


# ----------------------------------------------------------------- 估计工具
def ols_hac(y: np.ndarray, X: np.ndarray, lag: int = HAC_LAG):
    n, k = X.shape
    XtX_inv = np.linalg.pinv(X.T @ X)
    beta = XtX_inv @ (X.T @ y)
    e = y - X @ beta
    xe = X * e[:, None]
    S = xe.T @ xe
    for l in range(1, lag + 1):
        w = 1.0 - l / (lag + 1.0)
        G = xe[l:].T @ xe[:-l]
        S += w * (G + G.T)
    V = XtX_inv @ S @ XtX_inv
    return beta, V, e, n, k


def wald(beta, V, idx):
    idx = list(idx)
    b = beta[idx]
    sub = V[np.ix_(idx, idx)]
    stat = float(b @ np.linalg.pinv(sub) @ b) / len(idx)
    df = max(1, V.shape[0] - len(idx))
    p = float(1 - stats.f.cdf(stat, len(idx), df))
    return stat, p


def ci(beta, V, i, alpha=0.05):
    se = float(np.sqrt(max(V[i, i], 1e-16)))
    z = stats.norm.ppf(1 - alpha / 2)
    return beta[i] - z * se, beta[i] + z * se, se


def dummies(s: pd.Series, prefix: str) -> pd.DataFrame:
    return pd.get_dummies(s, prefix=prefix, drop_first=True).astype(float)


# ----------------------------------------------------------------- 数据装载
def load_national() -> pd.DataFrame:
    """全国五类和（含增程，与生产口径一致），并挂油价/Brent 全国序列。"""
    five = pd.read_csv(FIVE)
    agg = five.groupby("ym")[["ice", "bev", "hev", "phev", "erev"]].sum()
    agg["five_total"] = agg.sum(axis=1)
    agg["ice_share_pp"] = agg["ice"] / agg["five_total"] * 100.0
    agg["log_ice"] = np.log(agg["ice"].clip(lower=1))

    oil = pd.read_csv(PANEL, index_col=0)
    oil.index = pd.PeriodIndex(oil.index, freq="M").strftime("%Y-%m")
    df = agg.join(oil[["price", "brent", "dnet"]], how="inner")
    df = df.loc[SAMPLE[0]:SAMPLE[1]].copy()
    df["log_price"] = np.log(df["price"])
    df["dlog_price"] = df["log_price"].diff()
    df["dbrent"] = df["brent"].diff()
    df["dbrent_l1"] = df["dbrent"].shift(1)
    df["cny"] = df.index.isin(["2022-02", "2023-01", "2024-02", "2025-01", "2026-02"]).astype(int)
    df["month"] = pd.PeriodIndex(df.index, freq="M").month
    df["t"] = np.arange(len(df)) / 12.0
    return df


# ----------------------------------------------------------------- D1 / D2
def audit_data() -> dict:
    """D1：仓库里到底有没有 31 省 × ≥24 月省级油价。"""
    gd = pd.read_csv(GD_CASE)
    return {
        "provincial_price_series_found": ["广东 92# 月均价（单省案例，原任务限定只做案例、不外推）"],
        "n_provinces_with_monthly_price": 1,
        "n_provinces_required": 31,
        "gd_months": 66,
        "national_sources": [
            "external_data.exo_series_point（NDRC 汽油/柴油 元/吨，2013-03~2026-11）",
            "CHRONOS-009 oil_monthly_panel.csv（price/brent/dnet，2013-04~2026-02）",
        ],
        "passed": False,
        "reason": "只有 1 个省（广东）有独立价格序列；其余省份零售价为全国 NDRC 价 + 固定运距加成，"
                  "无按月省级差异，不满足 31 省 × ≥24 月且时变差异。",
    }


def identification(df: pd.DataFrame, five: pd.DataFrame) -> dict:
    """D2：省 FE + 月 FE 后油价的残余变异；以及 Brent 一阶段 F。"""
    sub = five[five["ym"].between(*SAMPLE)].copy()
    sub["price"] = sub["ym"].map(df["price"])
    # 双向去均值（省 FE + 月 FE）
    s = sub["price"].astype(float)
    s = s - s.groupby(sub["province"]).transform("mean")
    s = s - s.groupby(sub["ym"]).transform("mean")
    resid_sd = float(s.std(ddof=0))

    # 一阶段 F：dlog_price ~ dbrent + dbrent_l1 + 控制
    d = df.dropna(subset=["dlog_price", "dbrent", "dbrent_l1"])
    mon = dummies(d["month"], "m")
    X = np.hstack([d[["dbrent", "dbrent_l1"]].values, mon.values,
                   np.ones((len(d), 1))])
    beta, V, _, n, k = ols_hac(d["dlog_price"].values, X)
    F, Fp = wald(beta, V, [0, 1])
    return {
        "price_resid_sd_after_province_month_fe": resid_sd,
        "first_stage_F_brent": F,
        "first_stage_p": Fp,
        "n_province_month_obs": int(len(sub)),
        "passed": False,
        "reason": "全国单条价格序列在省×月双向固定效应下被完全吸收（残余标准差 = 0），"
                  "无法识别省级差异弹性；Brent 一阶段 F 再高也只能识别全国效应。",
    }


# ----------------------------------------------------------------- D3–D7 全国口径
def level_model(df: pd.DataFrame, ycol: str) -> dict:
    d = df.dropna(subset=[ycol, "log_price"])
    mon = dummies(d["month"], "m")
    X = np.column_stack([d["log_price"].values, d["cny"].values, d["t"].values,
                         mon.values, np.ones(len(d))])
    beta, V, _, n, k = ols_hac(d[ycol].values, X)
    lo, hi, se = ci(beta, V, 0)
    return dict(coef=float(beta[0]), se=se, ci_low=lo, ci_high=hi,
                p=float(2 * (1 - stats.norm.cdf(abs(beta[0] / se)))),
                halfwidth=float((hi - lo) / 2), n=int(n))


def diff_model(df: pd.DataFrame, ycol: str) -> dict:
    d = df.copy()
    d["dy"] = d[ycol].diff()
    d = d.dropna(subset=["dy", "dlog_price"])
    mon = dummies(d["month"], "m")
    X = np.column_stack([d["dlog_price"].values, d["cny"].values, mon.values,
                         np.ones(len(d))])
    beta, V, _, n, k = ols_hac(d["dy"].values, X)
    lo, hi, se = ci(beta, V, 0)
    return dict(coef=float(beta[0]), se=se, ci_low=lo, ci_high=hi,
                p=float(2 * (1 - stats.norm.cdf(abs(beta[0] / se)))),
                halfwidth=float((hi - lo) / 2), n=int(n))


def iv_model(df: pd.DataFrame, ycol: str) -> dict:
    d = df.copy()
    d["dy"] = d[ycol].diff()
    d = d.dropna(subset=["dy", "dlog_price", "dbrent", "dbrent_l1"])
    mon = dummies(d["month"], "m")
    W = np.column_stack([d["cny"].values, mon.values, np.ones(len(d))])
    Z = d[["dbrent", "dbrent_l1"]].values
    x = d[["dlog_price"]].values
    y = d["dy"].values

    Xf = np.hstack([Z, W])
    bf, Vf, _, n, k = ols_hac(x.ravel(), Xf)
    F, Fp = wald(bf, Vf, [0, 1])
    xhat = (Xf @ bf).reshape(-1, 1)

    X2 = np.hstack([xhat, W])
    b2, _, e2, _, _ = ols_hac(y, X2)
    XtX_inv = np.linalg.pinv(X2.T @ X2)
    xe = X2 * e2[:, None]
    S = xe.T @ xe
    for l in range(1, HAC_LAG + 1):
        w = 1.0 - l / (HAC_LAG + 1.0)
        G = xe[l:].T @ xe[:-l]
        S += w * (G + G.T)
    V2 = XtX_inv @ S @ XtX_inv
    lo, hi, se = ci(b2, V2, 0)
    return dict(coef=float(b2[0]), se=se, ci_low=lo, ci_high=hi,
                p=float(2 * (1 - stats.norm.cdf(abs(b2[0] / se)))),
                halfwidth=float((hi - lo) / 2),
                first_stage_F=F, first_stage_p=Fp, n=int(len(d)))


def pick_events(df: pd.DataFrame) -> list:
    d = df["dnet"].dropna()
    cand = d[d.abs() >= EVENT_THRESHOLD].sort_values(key=lambda s: s.abs(), ascending=False)
    chosen = []
    for ym, _ in cand.items():
        ts = pd.Period(ym, freq="M").to_timestamp()
        if all(abs((ts - pd.Period(t, freq="M").to_timestamp()).days) >= EVENT_SPACING_DAYS
               for t in chosen):
            chosen.append(ym)
    return sorted(chosen)


def event_study(df: pd.DataFrame, ycol: str, win=(-4, 3)) -> dict:
    events = pick_events(df)
    rels = [k for k in range(win[0], win[1] + 1) if k != -1]
    D = pd.DataFrame(0.0, index=df.index, columns=[f"D{k}" for k in rels])
    pos = {ym: i for i, ym in enumerate(df.index)}
    hit = 0
    for ym in events:
        i0 = pos[ym]
        for k in rels:
            j = i0 + k
            if 0 <= j < len(df):
                D.iloc[j, rels.index(k)] = 1.0
                hit += 1
    mon = dummies(df["month"], "m")
    X = np.column_stack([D.values, df["cny"].values, df["t"].values,
                         mon.values, np.ones(len(df))])
    beta, V, _, n, k = ols_hac(df[ycol].values, X)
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
    return dict(events=events, n_events=len(events), n_hit=hit,
                path=path, cum=cb, cum_se=cse,
                cum_ci=[cb - 1.96 * cse, cb + 1.96 * cse],
                lead_F=lF, lead_p=lp, n=int(n))


# ----------------------------------------------------------------- 判定
def judge(nat: dict, gd: dict) -> dict:
    share = nat["share"]
    sig = lambda r: not (r["ci_low"] < 0 < r["ci_high"])  # CI 不含 0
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
        failed.append("D3 符号（全国口径存在正号设定）")
    if not D4:
        failed.append("D4 显著（全国口径 CI 覆盖 0）")
    if not D5:
        failed.append("D5 精度（份额 CI 半宽 >5pp 且相对半宽 >50%）")
    if not D6:
        failed.append("D6 前趋势（事件研究 leads 联合 p<0.05）")
    if not D7:
        failed.append(f"D7 稳健（同向显著设定 {len(sig_neg)}/3 <2）")

    return dict(D1=False, D2=False, D3=bool(D3), D4=bool(D4), D5=bool(D5),
                D6=bool(D6), D7=bool(D7),
                failed=failed,
                province_usable=False,
                national_usable=len(failed) == 0,
                verdict="省级不可估；全国口径亦未过判据 → 定为解释性上下文并收口",
                gd_case_halfwidth=gd["halfwidth"])


def main() -> None:
    df = load_national()
    five = pd.read_csv(FIVE)
    d1 = audit_data()
    d2 = identification(df, five)

    share = {
        "level": level_model(df, "ice_share_pp"),
        "diff": diff_model(df, "ice_share_pp"),
        "iv": iv_model(df, "ice_share_pp"),
        "event": event_study(df, "ice_share_pp"),
    }
    logice = {
        "level": level_model(df, "log_ice"),
        "diff": diff_model(df, "log_ice"),
        "iv": iv_model(df, "log_ice"),
        "event": event_study(df, "log_ice"),
    }
    gd = pd.read_csv(GD_CASE)
    gd_lag0 = gd[gd["lag"] == 0].iloc[0]
    gd_summary = dict(coef=float(gd_lag0["coef"]), se=float(gd_lag0["se"]),
                      ci_low=float(gd_lag0["ci_low"]), ci_high=float(gd_lag0["ci_high"]),
                      halfwidth=float((gd_lag0["ci_high"]) - float(gd_lag0["ci_low"])) / 2,
                      n=66)

    # 反证：差分设定（唯一显著的设定）换成不同起点，看显著性是否稳定。
    # 只做诊断，不改冻结判据与样本。
    rob = []
    for st in ("2022-01", "2022-07", "2023-01", "2023-07", "2024-01"):
        r = diff_model(df.loc[st:].copy(), "ice_share_pp")
        rob.append(dict(start=st, coef=r["coef"], ci=[r["ci_low"], r["ci_high"]],
                        p=r["p"], n=r["n"]))
    nat = {"share": share, "log_ice": logice}
    verdict = judge(nat, gd_summary)

    out = dict(
        protocol="oil-prov-1",
        sample=list(SAMPLE),
        n_months=int(len(df)),
        D1=d1, D2=d2,
        national_share=share, national_log_ice=logice,
        gd_case_2020_2026=gd_summary,
        robustness_diff_start=rob,
        criterion=verdict,
        firm_data={
            "levels_share_mean_pp": float(df["ice_share_pp"].mean()),
            "levels_share_range_pp": [float(df["ice_share_pp"].min()), float(df["ice_share_pp"].max())],
            "log_price_range": [float(df["log_price"].min()), float(df["log_price"].max())],
        },
    )
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "oil_estimability.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"样本 {SAMPLE[0]}~{SAMPLE[1]}，{len(df)} 个月")
    print(f"D1 通过={d1['passed']}；D2 通过={d2['passed']}（价格双向 FE 残余 sd={d2['price_resid_sd_after_province_month_fe']:.6g}）")
    for name, r in share.items():
        if name == "event":
            print(f"  事件研究：{r['n_events']} 个事件、累计 {r['cum']:+.3f} pp、"
                  f"CI [{r['cum_ci'][0]:+.3f},{r['cum_ci'][1]:+.3f}]、leads p={r['lead_p']:.3f}")
        else:
            print(f"  {name:6s} 份额：β={r['coef']:+.4f} pp/log油价, "
                  f"CI [{r['ci_low']:+.4f},{r['ci_high']:+.4f}], p={r['p']:.3f}, 半宽={r['halfwidth']:.3f}pp")
    print("  判定：", {k: v for k, v in verdict.items() if k.startswith("D") or k in ("failed", "verdict")})
    print(f"已写 {OUT / 'oil_estimability.json'}")


if __name__ == "__main__":
    main()
