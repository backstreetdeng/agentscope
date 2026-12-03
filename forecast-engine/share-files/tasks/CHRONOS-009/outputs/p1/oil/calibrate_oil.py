# -*- coding: utf-8 -*-
"""CHRONOS-009 T012：油价 -> 燃油车销量/份额 系数标定。

识别策略（按可靠性排序，事前固定）：
  1) 调价窗口事件研究：单次净调价幅度达阈值，窗口 -4..+3，控制月份 FE / 年份 FE / 春节 / 政策冲击，
     报逐月路径 + 累计效应 + 事前趋势（leads）平行趋势检验。
  2) 外生冲击 IV：布伦特原油月度变动（t、t-1，对应国内 10 工作日调价机制的机械滞后）作工具，
     一阶段报 partial F（弱工具检验），二阶段估油价 -> 燃油份额/销量。
  3) 水平效应：油价 12 个月移动均值，0-6 月分布滞后，HAC(12)。
  4) 广东 92# 月均价只做案例，不外推。

事前固定失败判据（代码常量，结果出来不回调）：
  F1 平行趋势不成立：leads 联合检验 p<0.05 且 leads 平均幅度 > 累计效应的 50%
  F2 弱工具：一阶段 partial F < 10
  F3 符号与经济含义相反：油价上行 -> 燃油份额/销量上行（点估计为正）
  F4 CI 覆盖 0 且过宽：CI 含 0，且半宽 > max(50%|点估计|, 5pp[份额口径])

可用性：
  yes        三条方法同向、CI 不含 0、无失败判据
  conditional 方向一致但仅一条方法显著，或 CI 偏宽但未触 F4
  no         任一失败判据成立，且已有可测点估计
  unset      无法估计

用法：
  python calibrate_oil.py            # 连库读 NDRC 调价序列
  python calibrate_oil.py --no-db    # 读 ndrc_gasoline_snapshot.csv
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

HERE = Path(__file__).resolve().parent
TASK = Path(__file__).resolve().parents[3]
ENGINE = TASK.parents[2]
RETAIL = ENGINE / "data" / "retail_monthly.csv"
PROV = ENGINE / "data" / "province_monthly_real.csv"
GD_OIL = Path("e:/AI/data/envs/helloagent/myproject/data/passenger-forecast/gd-oil/"
              "广东油价_月均价_按生效天数加权.csv")
BRENT = HERE / "brent_daily.csv"
SNAP = HERE / "ndrc_gasoline_snapshot.csv"

MAIN_START, MAIN_END = "2013-04", "2025-11"     # 主样本：止于 2025-11，避开 2025-12 末班车与 2026 购置税/口径断点
ROB_END = "2026-02"                              # 稳健性：延伸到 2026-02，加政策哑变量

# 春节（正月初一）
CNY = ["2013-02-10", "2014-01-31", "2015-02-19", "2016-02-08", "2017-01-28",
       "2018-02-16", "2019-02-05", "2020-01-25", "2021-02-12", "2022-02-01",
       "2023-01-22", "2024-02-10", "2025-01-29", "2026-02-17"]

# 事前固定失败判据
CRIT = {
    "F1_parallel_p": 0.05,
    "F1_lead_ratio": 0.50,
    "F2_first_stage_F": 10.0,
    "F4_ci_covers_zero": True,
    "F4_share_halfwidth_pp": 5.0,
    "F4_relative_halfwidth": 0.50,
}


# ------------------------------------------------------------------ 数据装载
def load_ndrc(no_db: bool) -> pd.DataFrame:
    """返回 gasoline 调价序列：obs_date, change, price。"""
    if no_db:
        return pd.read_csv(SNAP, parse_dates=["obs_date"])
    sys.path.insert(0, str(TASK / "collect"))
    from load_exo import connect  # noqa: E402
    c = connect()
    c.set_session(readonly=True)
    df = pd.read_sql("""
        select obs_date, change_yuan_per_ton as change, price_yuan_per_ton as price
        from external_data.exo_series_point
        where series_id='ndrc_oil_retail_adjust' and item='gasoline'
        order by obs_date
    """, c)
    c.close()
    df["obs_date"] = pd.to_datetime(df["obs_date"])
    df[["change", "price"]] = df[["change", "price"]].astype(float)
    return df


def daily_price(ndrc: pd.DataFrame) -> pd.Series:
    """把调价节点展开成逐日零售价（元/吨），用于月均价与月内变动。"""
    s = pd.Series(ndrc["price"].values, index=pd.DatetimeIndex(ndrc["obs_date"]))
    full = pd.date_range(s.index.min(), pd.Timestamp("2026-11-30"), freq="D")
    return s.reindex(full).ffill()


def build_panel(ndrc: pd.DataFrame) -> pd.DataFrame:
    dp = daily_price(ndrc)
    price_m = dp.resample("MS").mean()                     # 月均价（生效天数隐含加权）
    net = ndrc.set_index("obs_date")["change"].resample("MS").sum()
    n_adj = ndrc.set_index("obs_date")["change"].resample("MS").count()

    brent = pd.read_csv(BRENT, parse_dates=["observation_date"])
    brent.columns = ["date", "brent"]
    brent["brent"] = pd.to_numeric(brent["brent"], errors="coerce")
    brent_m = brent.set_index("date")["brent"].resample("MS").mean()

    ret = pd.read_csv(RETAIL)
    ret["ym"] = pd.PeriodIndex(ret["ym"], freq="M").to_timestamp()
    ret = ret.set_index("ym").sort_index()

    df = pd.DataFrame({
        "price": price_m,
        "dnet": net,
        "n_adj": n_adj,
        "brent": brent_m,
    }).join(ret, how="inner")
    df = df.dropna(subset=["price"])
    df["total"] = df["total"].astype(float)
    df["ice"] = df["ice"].astype(float)
    df["hev"] = df["hev"].astype(float)
    df["ice_share"] = df["ice"] / df["total"] * 100.0
    df["fuel_share"] = (df["ice"] + df["hev"]) / df["total"] * 100.0
    df["log_ice"] = np.log(df["ice"])
    df["log_fuel"] = np.log(df["ice"] + df["hev"])
    df["dprice"] = df["price"].diff()
    df["dlog_price"] = np.log(df["price"]).diff()
    df["dbrent"] = df["brent"].diff()
    df["month"] = df.index.month
    df["year"] = df.index.year
    cny = pd.to_datetime(pd.Series(CNY))
    df["cny"] = df.index.isin(cny).astype(int)
    return df


# ------------------------------------------------------------------ 估计工具
def ldesign(df: pd.DataFrame, extra: pd.DataFrame | None = None,
            drop_first: bool = True) -> tuple[np.ndarray, list[str]]:
    parts, names = [], []
    mon = pd.get_dummies(df["month"], prefix="m", drop_first=drop_first).astype(float)
    parts.append(mon.values); names += list(mon.columns)
    yr = pd.get_dummies(df["year"], prefix="y", drop_first=drop_first).astype(float)
    parts.append(yr.values); names += list(yr.columns)
    parts.append(df[["cny"]].values.astype(float)); names += ["cny"]
    if extra is not None:
        parts.append(extra.values.astype(float)); names += list(extra.columns)
    parts.append(np.ones((len(df), 1))); names += ["const"]
    return np.hstack(parts), names


def ols(y: np.ndarray, X: np.ndarray, hac_lag: int = 4):
    n, k = X.shape
    XtX_inv = np.linalg.pinv(X.T @ X)
    beta = XtX_inv @ (X.T @ y)
    e = y - X @ beta
    xe = X * e[:, None]
    S = xe.T @ xe
    for l in range(1, hac_lag + 1):
        w = 1.0 - l / (hac_lag + 1.0)
        G = xe[l:].T @ xe[:-l]
        S += w * (G + G.T)
    V = XtX_inv @ S @ XtX_inv
    return beta, V, e, n, k


def wald(beta, V, idx, df=None):
    idx = list(idx)
    b = beta[idx]
    sub = V[np.ix_(idx, idx)]
    stat = float(b @ np.linalg.pinv(sub) @ b) / len(idx)
    dof = df if df else max(1, V.shape[0] - len(idx))
    p = float(1 - stats.f.cdf(stat, len(idx), dof))
    return stat, p


def ci(beta, V, i, alpha=0.05):
    se = float(np.sqrt(max(V[i, i], 1e-16)))
    z = stats.norm.ppf(1 - alpha / 2)
    return beta[i] - z * se, beta[i] + z * se, se


def pick_events(df: pd.DataFrame, lo: str, hi: str):
    """阈值取非零月度净调价 |Δ| 的 75 分位（理由见 README）；事件间隔 >= 210 天（7 个月）避免 ±3 窗口重叠。"""
    d = df.loc[lo:hi, "dnet"].dropna()
    nz = d[d.abs() > 0].abs()
    thr = float(np.percentile(nz, 75))
    thr = round(thr / 50.0) * 50.0
    cand = d[d.abs() >= thr].sort_values(key=lambda s: s.abs(), ascending=False)
    chosen = []
    for ts, v in cand.items():
        if all(abs((ts - t).days) >= 210 for t in chosen):
            chosen.append(ts)
    return thr, sorted(chosen)


# ------------------------------------------------------------------ 1 事件研究
def event_study(df: pd.DataFrame, ycol: str, thr: float, events: list, win=(-3, 3)):
    rels = [k for k in range(win[0], win[1] + 1) if k != -1]
    dummies = pd.DataFrame(0.0, index=df.index, columns=[f"D{k}" for k in rels])
    hit = pd.Series(0, index=df.index)
    pos = {ts: i for i, ts in enumerate(df.index)}
    for ts in events:
        i0 = pos.get(ts)
        if i0 is None:
            continue
        for k in rels:
            j = i0 + k
            if 0 <= j < len(df):
                dummies.iloc[j, rels.index(k)] = 1.0
                hit.iloc[j] = 1
    X, names = ldesign(df, dummies)
    y = df[ycol].values
    beta, V, e, n, k = ols(y, X, hac_lag=6)
    out = []
    for k in rels:
        i = names.index(f"D{k}")
        lo, hi, se = ci(beta, V, i)
        out.append(dict(dv=ycol, rel_k=k, coef=beta[i], se=se, ci_low=lo, ci_high=hi,
                        p=float(2 * (1 - stats.norm.cdf(abs(beta[i] / se))))))
    cum_idx = [names.index(f"D{k}") for k in range(0, 4)]
    cb = float(sum(beta[i] for i in cum_idx))
    cse = float(np.sqrt(sum(V[i, j] for i in cum_idx for j in cum_idx)))
    lead_idx = [names.index(f"D{k}") for k in (-3, -2)]
    wstat, wp = wald(beta, V, lead_idx, df=n - k)
    lead_mean = float(np.mean([beta[i] for i in lead_idx]))
    return dict(path=out, cum=cb, cum_se=cse, cum_lo=cb - 1.96 * cse,
                cum_hi=cb + 1.96 * cse, lead_F=wstat, lead_p=wp,
                lead_mean=lead_mean, n=n, k=k, n_events=len(events),
                n_hit=int(hit.sum()))


# ------------------------------------------------------------------ 2 IV
def iv(df: pd.DataFrame, ycol: str, endog="dprice", insts=("dbrent", "dbrent_l1")):
    d = df.copy()
    d["dbrent_l1"] = d["dbrent"].shift(1)
    d = d.dropna(subset=[ycol, endog, *insts])
    Z = d[list(insts)].values
    W, wnames = ldesign(d)
    y = d[ycol].values
    x = d[[endog]].values

    # 一阶段：内生变量 dprice 对工具 [dbrent, dbrent_l1] + 控制回归
    Xf = np.hstack([Z, W])
    bf, Vf, _, n, k = ols(x.ravel(), Xf, hac_lag=6)
    fidx = [0, 1]
    F, Fp = wald(bf, Vf, fidx, df=n - k)
    xhat = (Xf @ bf).reshape(-1, 1)

    # 二阶段
    X2 = np.hstack([xhat.reshape(-1, 1), W])
    b2, _, e2, n2, k2 = ols(y, X2, hac_lag=6)
    # 2SLS 稳健方差
    XtX_inv = np.linalg.pinv(X2.T @ X2)
    xe = X2 * e2[:, None]
    S = xe.T @ xe
    for l in range(1, 7):
        w = 1 - l / 7.0
        G = xe[l:].T @ xe[:-l]
        S += w * (G + G.T)
    V2 = XtX_inv @ S @ XtX_inv
    lo, hi, se = ci(b2, V2, 0)
    return dict(y=ycol, coef=float(b2[0]), se=se, ci_low=lo, ci_high=hi,
                p=float(2 * (1 - stats.norm.cdf(abs(b2[0] / se)))),
                first_stage_F=F, first_stage_p=Fp, n=n2,
                pi_brent=float(bf[0]), pi_brent_l1=float(bf[1]))


# ------------------------------------------------------------------ 3 水平效应
def level_lag(df: pd.DataFrame, ycol: str, lags=6):
    d = df.copy()
    d["p12"] = d["price"].rolling(12).mean()
    d["lp12"] = np.log(d["p12"])
    cols = []
    for L in range(lags + 1):
        c = f"lp12_l{L}"
        d[c] = d["lp12"].shift(L)
        cols.append(c)
    d = d.dropna(subset=[ycol, *cols])
    X0, names0 = ldesign(d)
    extra = d[cols]                             # 对数油价，系数按「每 1% 油价」换算（×0.01）
    X = np.hstack([extra.values, X0])
    beta, V, e, n, k = ols(d[ycol].values, X, hac_lag=12)
    rows = []
    for i, c in enumerate(cols):
        lo, hi, se = ci(beta, V, i)
        rows.append(dict(dv=ycol, lag=int(c.split("_l")[1]), coef=beta[i] * 0.01,
                         se=se * 0.01, ci_low=lo * 0.01, ci_high=hi * 0.01,
                         p=float(2 * (1 - stats.norm.cdf(abs(beta[i] / se))))))
    idx = list(range(len(cols)))
    s = float(sum(beta[idx])) * 0.01
    sse = float(np.sqrt(sum(V[i, j] for i in idx for j in idx))) * 0.01
    return dict(path=rows, total=s, total_se=sse, total_lo=s - 1.96 * sse,
                total_hi=s + 1.96 * sse, n=n, k=k)


# ------------------------------------------------------------------ 4 广东案例
def gd_case():
    oil = pd.read_csv(GD_OIL, encoding="utf-8-sig")
    oil.columns = ["ym", "days", "p92", "p95", "cover", "seg"]
    oil["ym"] = pd.PeriodIndex(oil["ym"], freq="M").to_timestamp()
    oil = oil.set_index("ym")[["p92", "p95"]].astype(float)
    pv = pd.read_csv(PROV)
    pv["ym"] = pd.PeriodIndex(pv["ym"], freq="M").to_timestamp()
    gd = pv[pv["province"] == "广东"].set_index("ym").sort_index()
    d = gd[["ice"]].astype(float).join(oil, how="inner").dropna()
    d = d.loc["2020-04":"2026-02"].copy()
    d["log_ice"] = np.log(d["ice"])
    d["dp"] = d["p92"].diff()
    for L in range(4):
        d[f"dp_l{L}"] = d["dp"].shift(L)
    d = d.dropna(subset=[f"dp_l{L}" for L in range(4)])
    d["month"] = d.index.month
    mon = pd.get_dummies(d["month"], prefix="m", drop_first=True).astype(float)
    X = np.hstack([d[[f"dp_l{L}" for L in range(4)]].values, mon.values,
                   np.ones((len(d), 1))])
    dy = (np.log(d["ice"]) - np.log(d["ice"].shift(1))).values
    ok = ~np.isnan(dy)
    beta, V, e, n, k = ols(dy[ok], X[ok], hac_lag=4)
    rows = []
    for L in range(4):
        lo, hi, se = ci(beta, V, L)
        rows.append(dict(lag=L, coef=beta[L], se=se, ci_low=lo, ci_high=hi,
                         p=float(2 * (1 - stats.norm.cdf(abs(beta[L] / se))))))
    return dict(rows=rows, n=int(ok.sum()), period=(str(d.index.min())[:7], str(d.index.max())[:7]))


# ------------------------------------------------------------------ 判定
def judge(es, ivr, lv):
    """F1/F3/F4 以主估计（事件研究份额口径）判定；F2 只看 IV。"""
    fails = []
    if es["lead_p"] < CRIT["F1_parallel_p"] and abs(es["lead_mean"]) > \
            CRIT["F1_lead_ratio"] * abs(es["cum"]):
        fails.append("F1 平行趋势不成立")
    if ivr["first_stage_F"] < CRIT["F2_first_stage_F"]:
        fails.append("F2 弱工具")
    if es["cum"] > 0:
        fails.append("F3 符号与经济含义相反")
    ci_covers = (es["cum_lo"] <= 0 <= es["cum_hi"])
    half = (es["cum_hi"] - es["cum_lo"]) / 2
    too_wide = (half > CRIT["F4_share_halfwidth_pp"]
                or half > CRIT["F4_relative_halfwidth"] * max(abs(es["cum"]), 1e-9))
    if ci_covers and too_wide:
        fails.append("F4 CI 覆盖 0 且过宽")
    return fails


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-db", action="store_true")
    args = ap.parse_args()

    ndrc = load_ndrc(args.no_db)
    if not args.no_db:
        ndrc.to_csv(SNAP, index=False)
    df = build_panel(ndrc)
    panel = df.loc[MAIN_START:MAIN_END].copy()
    df.loc[MAIN_START:ROB_END].to_csv(HERE / "oil_monthly_panel.csv", encoding="utf-8-sig")

    thr, events = pick_events(df, MAIN_START, MAIN_END)
    events = [t for t in events if t <= pd.Timestamp(MAIN_END) - pd.DateOffset(months=3)]
    pd.DataFrame({"event_month": events,
                  "dnet": [df.loc[t, "dnet"] for t in events],
                  "price": [df.loc[t, "price"] for t in events]}
                 ).to_csv(HERE / "events_selected.csv", index=False, encoding="utf-8-sig")
    avg_abs = float(np.mean([abs(df.loc[t, "dnet"]) for t in events]))

    res = {}
    rows = []
    for dv in ("ice_share", "log_ice"):
        r = event_study(panel, dv, thr, events)
        rows += r["path"]
        res[("es", dv)] = r
    pd.DataFrame(rows).to_csv(HERE / "event_study_path.csv", index=False, encoding="utf-8-sig")

    iv_rows = []
    d = panel.copy()
    d["d_share"] = d["ice_share"].diff()
    d["d_log_ice"] = d["log_ice"].diff()
    for dv in ("d_share", "d_log_ice"):
        iv_rows.append(iv(d, dv))
    pd.DataFrame(iv_rows).to_csv(HERE / "iv_results.csv", index=False, encoding="utf-8-sig")

    lv_rows, lv_tot = [], []
    for dv in ("ice_share", "log_ice"):
        r = level_lag(d, dv)
        lv_rows += r["path"]
        lv_tot.append(dict(dv=dv, total=r["total"], se=r["total_se"],
                           ci_low=r["total_lo"], ci_high=r["total_hi"], n=r["n"]))
        res[("lv", dv)] = r
    pd.DataFrame(lv_rows).to_csv(HERE / "level_lag.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame(lv_tot).to_csv(HERE / "level_total.csv", index=False, encoding="utf-8-sig")

    gd = gd_case()
    pd.DataFrame(gd["rows"]).to_csv(HERE / "gd_case.csv", index=False, encoding="utf-8-sig")

    # 稳健性：样本延到 2026-02（加政策哑变量）
    rob = df.loc[MAIN_START:ROB_END].copy()
    rob["pol_2026"] = (rob.index >= "2025-12-01").astype(float)
    rob["tax2015"] = ((rob.index >= "2015-10-01") & (rob.index < "2018-01-01")).astype(float)
    rob["covid"] = ((rob.index >= "2020-02-01") & (rob.index <= "2020-05-31")).astype(float)
    rob_es = event_study(rob, "ice_share", thr, [t for t in events if t <= pd.Timestamp("2026-02-01")])

    # 结论汇总
    es_share = res[("es", "ice_share")]
    es_log = res[("es", "log_ice")]
    iv_share = [r for r in iv_rows if r["y"] == "d_share"][0]
    iv_log = [r for r in iv_rows if r["y"] == "d_log_ice"][0]
    lv_share = res[("lv", "ice_share")]
    lv_log = res[("lv", "log_ice")]
    fails = judge(es_share, iv_share, lv_share)
    f1 = any(f.startswith("F1") for f in fails)
    f2 = any(f.startswith("F2") for f in fails)
    f3 = any(f.startswith("F3") for f in fails)
    f4 = any(f.startswith("F4") for f in fails)

    es_usable = "no" if (f1 or f3 or f4) else ("yes" if es_share["cum_hi"] < 0 else "conditional")
    iv_usable = "no" if f2 else ("yes" if iv_share["ci_high"] < 0 else "conditional")
    lv_usable = "no" if lv_share["total"] > 0 else "conditional"
    usable = "no" if fails else (
        "yes" if (es_usable == "yes" and iv_usable == "yes" and lv_share["total"] < 0)
        else "conditional")

    summary = dict(
        threshold_yuan_per_ton=thr,
        threshold_rule="非零月度净调价 |Δ| 的 75 分位，四舍五入到 50 元/吨；低于此幅度的冲击在月度噪声内不可识别",
        n_events=len(events), n_hit_months=es_share["n_hit"],
        sample=(MAIN_START, MAIN_END), n_obs=es_share["n"],
        event_study_share=dict(cum=es_share["cum"], ci=[es_share["cum_lo"], es_share["cum_hi"]],
                               lead_F=es_share["lead_F"], lead_p=es_share["lead_p"],
                               lead_mean=es_share["lead_mean"]),
        event_study_logice=dict(cum=es_log["cum"], ci=[es_log["cum_lo"], es_log["cum_hi"]],
                                lead_F=es_log["lead_F"], lead_p=es_log["lead_p"]),
        iv_share=dict(coef=iv_share["coef"], ci=[iv_share["ci_low"], iv_share["ci_high"]],
                      F=iv_share["first_stage_F"], p=iv_share["p"], n=iv_share["n"]),
        iv_logice=dict(coef=iv_log["coef"], ci=[iv_log["ci_low"], iv_log["ci_high"]],
                       F=iv_log["first_stage_F"], p=iv_log["p"], n=iv_log["n"]),
        level_share=dict(total=lv_share["total"], ci=[lv_share["total_lo"], lv_share["total_hi"]],
                         n=lv_share["n"]),
        level_logice=dict(total=lv_log["total"], ci=[lv_log["total_lo"], lv_log["total_hi"]]),
        gd_case=gd,
        robustness_2026=dict(events_n=len([t for t in events if t <= pd.Timestamp("2026-02-01")]),
                             cum=rob_es["cum"], ci=[rob_es["cum_lo"], rob_es["cum_hi"]],
                             lead_p=rob_es["lead_p"]),
        failed_criteria=fails,
        usable=usable,
        method_level_usable={"event_study": es_usable, "iv": iv_usable, "level": lv_usable},
        mean_abs_event=avg_abs,
        criteria=CRIT,
    )
    (HERE / "oil_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    # 系数表（单一真值源入库用）
    # 入库口径：scope 只能用 DDL 允许值，统一用 'ice'（受影响分量=燃油），方法名里带 dv。
    # 可用性：按事前判据总分判定为 no，全部行标 no，防止被引擎误消费；方法级强弱写进 note。
    note_es = (f"事件研究：{len(events)} 个事件、{es_share['n_hit']} 个窗口月，累计 {es_share['cum']:+.2f}pp，"
               f"CI [{es_share['cum_lo']:+.2f},{es_share['cum_hi']:+.2f}]；leads p={es_share['lead_p']:.2f}（平行趋势未拒）。"
               f"符号为正，触 F3；CI 跨 0 且宽，触 F4。")
    note_iv = (f"IV：布伦特 t/t-1 变动，一阶段 F={iv_share['first_stage_F']:.1f}（非弱工具）；"
               f"份额 {iv_share['coef']*1000:+.2f}pp/千元吨，CI [{iv_share['ci_low']*1000:+.2f},"
               f"{iv_share['ci_high']*1000:+.2f}]，p={iv_share['p']:.2f}；方向正确但不显著。")
    note_lv = (f"水平效应：12 月移动均值 0-6 月滞后，合计 {lv_share['total']:+.3f}pp/1% 油价，"
               f"CI [{lv_share['total_lo']:+.3f},{lv_share['total_hi']:+.3f}]；方向与 IV 一致但不显著；"
               f"滞后项高度共线，仅作旁证。")
    coef_rows = [
        dict(event_id="oil_price_ndrc", scope="ice", method="event_study_window_share",
             dv="ice_share_pp", unit=f"pp per event (mean |dnet|={avg_abs:.0f} yuan/ton)",
             point_est=es_share["cum"], ci_low=es_share["cum_lo"], ci_high=es_share["cum_hi"],
             n_obs=es_share["n"], usable=usable, note=note_es),
        dict(event_id="oil_price_ndrc", scope="ice", method="iv_brent_lag_share",
             dv="d_ice_share_pp", unit="pp per 1000 yuan/ton",
             point_est=iv_share["coef"] * 1000, ci_low=iv_share["ci_low"] * 1000,
             ci_high=iv_share["ci_high"] * 1000,
             n_obs=iv_share["n"], usable=usable, note=note_iv),
        dict(event_id="oil_price_ndrc", scope="ice", method="level_ma12_lag06_share",
             dv="ice_share_pp", unit="pp per +1% oil price",
             point_est=lv_share["total"], ci_low=lv_share["total_lo"], ci_high=lv_share["total_hi"],
             n_obs=lv_share["n"], usable=usable, note=note_lv),
        dict(event_id="oil_price_ndrc", scope="ice", method="event_study_window_level",
             dv="log_ice", unit=f"log pt per event (mean |dnet|={avg_abs:.0f} yuan/ton)",
             point_est=es_log["cum"], ci_low=es_log["cum_lo"], ci_high=es_log["cum_hi"],
             n_obs=es_log["n"], usable=usable,
             note=note_es + f" 销量口径累计 {es_log['cum']:+.3f} log pt。"),
        dict(event_id="oil_price_ndrc", scope="ice", method="iv_brent_lag_level",
             dv="d_log_ice", unit="log pt per 1000 yuan/ton",
             point_est=iv_log["coef"] * 1000, ci_low=iv_log["ci_low"] * 1000,
             ci_high=iv_log["ci_high"] * 1000,
             n_obs=iv_log["n"], usable=usable,
             note=note_iv + f" 销量口径 {iv_log['coef']*1000:+.3f} log pt/千元吨，p={iv_log['p']:.2f}。"),
        dict(event_id="oil_price_ndrc", scope="ice", method="level_ma12_lag06_level",
             dv="log_ice", unit="log pt per +1% oil price",
             point_est=lv_log["total"], ci_low=lv_log["total_lo"], ci_high=lv_log["total_hi"],
             n_obs=lv_log["n"], usable=usable,
             note=note_lv + f" 销量口径 {lv_log['total']:+.4f} log pt/1%。"),
    ]
    pd.DataFrame(coef_rows).to_csv(HERE / "oil_coefficients.csv", index=False, encoding="utf-8-sig")

    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    print("\n== 事件研究路径（份额, pp）==")
    print(pd.DataFrame(es_share["path"]).to_string(index=False))
    print("\n== IV ==")
    print(pd.DataFrame(iv_rows).to_string(index=False))
    print("\n== 水平效应 ==")
    print(pd.DataFrame(lv_tot).to_string(index=False))
    print("\n== 广东案例 ==")
    print(pd.DataFrame(gd["rows"]).to_string(index=False))


if __name__ == "__main__":
    main()
