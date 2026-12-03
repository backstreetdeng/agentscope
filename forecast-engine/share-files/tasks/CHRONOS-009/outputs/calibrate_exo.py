# -*- coding: utf-8 -*-
"""CHRONOS-009 系数标定：把「事件 -> 生效区间 -> 乘数」从建议变成有实测支撑的数字。

只读，不写库、不改生产代码、不碰 policy_event* 三表。

数据：
  forecast-engine/data/retail_monthly.csv         全国月度 分动力 零售
  forecast-engine/data/province_monthly_real.csv  31 省月度 分动力 零售
  external_data.exo_policy_measure 只读（省级置换细则的生效/降档/暂停日期）

输出（全部在 outputs/）：
  event_coefficients.csv     逐事件明细：窗口/对照/样本量/点估计/CI/能不能用
  multipliers.csv            给预测引擎：scope × 生效月份 × base/bull/bear
  insufficient_samples.csv   样本不足、只能先用文献或经验值的清单
  README.md                  结论在前、数字在后
  002_exo_event_coefficient_ddl.sql  落库用 DDL（未执行）

用法：
    python outputs/calibrate_exo.py
    python outputs/calibrate_exo.py --no-db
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
TASK = HERE.parent
DATA = TASK.parents[2] / "data"
SEEDS = TASK / "collect" / "seeds"

CODE2PROV = {
    "110000": "北京", "120000": "天津", "130000": "河北", "140000": "山西", "150000": "内蒙古",
    "210000": "辽宁", "220000": "吉林", "230000": "黑龙江", "310000": "上海", "320000": "江苏",
    "330000": "浙江", "340000": "安徽", "350000": "福建", "360000": "江西", "370000": "山东",
    "410000": "河南", "420000": "湖北", "430000": "湖南", "440000": "广东", "450000": "广西",
    "460000": "海南", "500000": "重庆", "510000": "四川", "520000": "贵州", "530000": "云南",
    "540000": "西藏", "610000": "陕西", "620000": "甘肃", "630000": "青海", "640000": "宁夏",
    "650000": "新疆",
}


# --------------------------------------------------------------------------- 基础
def load_retail() -> pd.DataFrame:
    df = pd.read_csv(DATA / "retail_monthly.csv")
    df["nev"] = df["bev"] + df["phev"]
    df["nevshare"] = df["nev"] / df["total"]
    df["ymd"] = pd.to_datetime(df["ym"] + "-01")
    return df.sort_values("ymd").reset_index(drop=True)


def load_province() -> pd.DataFrame:
    df = pd.read_csv(DATA / "province_monthly_real.csv")
    df["nev"] = df["bev"] + df["phev"]
    df["total_c"] = df["bev"] + df["phev"] + df["hev"] + df["ice"]
    df["nevshare"] = np.where(df["total_c"] > 0, df["nev"] / df["total_c"], np.nan)
    df["ymd"] = pd.to_datetime(df["ym"] + "-01")
    return df.sort_values(["province", "ymd"]).reset_index(drop=True)


def ols(y, X):
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    n, k = X.shape
    s2 = float(resid @ resid) / max(n - k, 1)
    XtX_inv = np.linalg.pinv(X.T @ X)
    se = np.sqrt(np.maximum(np.diag(XtX_inv) * s2, 0))
    r2 = 1 - float(resid @ resid) / float(((y - y.mean()) ** 2).sum())
    return dict(beta=beta, se=se, resid=resid, n=n, k=k, s2=s2, r2=r2)


def hac_se(X, resid, lag=3):
    n, k = X.shape
    XtX_inv = np.linalg.pinv(X.T @ X)
    meat = X.T @ (X * (resid ** 2)[:, None])
    for L in range(1, lag + 1):
        w = X[L:].T @ (X[:-L] * (resid[L:] * resid[:-L])[:, None])
        meat += (1 - L / (lag + 1)) * (w + w.T)
    V = XtX_inv @ meat @ XtX_inv
    return np.sqrt(np.maximum(np.diag(V), 0))


def cluster_se(X, resid, groups):
    XtX_inv = np.linalg.pinv(X.T @ X)
    meat = np.zeros((X.shape[1], X.shape[1]))
    uniq = pd.unique(groups)
    for g in uniq:
        m = groups == g
        s = X[m].T @ resid[m]
        meat += np.outer(s, s)
    G, (n, k) = len(uniq), X.shape
    V = (G / (G - 1)) * ((n - 1) / max(n - k, 1)) * XtX_inv @ meat @ XtX_inv
    return np.sqrt(np.maximum(np.diag(V), 0))


def mfeat(s):
    return pd.to_datetime(s)


# --------------------------------------------------------------------------- A1 末班车
def exp_a1(r: pd.DataFrame) -> dict:
    """2025-12 新能源购置税免征最后一个月。相邻月 DiD（月度季节性差异被年份间对照吸收）。

    d_y = [log NEV_Dec - log NEV_Nov] - [log ICE_Dec - log ICE_Nov]
    事件 2025 相对基线年份 2022-2024 的差 = 政策效应（相对 ICE 的 NEV 额外年末抬升）。
    """
    idx = r.set_index("ym")

    def d_of(y):
        dec = r[r.ym == f"{y}-12"]
        nov = r[r.ym == f"{y}-11"]
        if dec.empty or nov.empty:
            return np.nan
        return (np.log(dec.nev.iloc[0]) - np.log(nov.nev.iloc[0])) - \
               (np.log(dec.ice.iloc[0]) - np.log(nov.ice.iloc[0]))

    vals = {y: d_of(y) for y in range(2019, 2026)}

    def est(base_years):
        b = np.array([vals[y] for y in base_years if not np.isnan(vals[y])])
        eff = vals[2025] - b.mean()
        se = b.std(ddof=1) / np.sqrt(len(b))
        tcrit = stats.t.ppf(0.975, len(b) - 1)
        return dict(effect=eff, lo=eff - tcrit * se, hi=eff + tcrit * se,
                    se=se, n_base=len(b), base_mean=float(b.mean()), n=len(b) + 1)

    main = est([2022, 2023, 2024])
    rob = est([2019, 2020, 2021, 2022, 2023, 2024])

    # 水平口径辅助（说明为什么不用水平量）
    lvl = {}
    for c in ["nev", "ice", "total"]:
        g = idx.loc["2025-01":"2025-11", c].sum() / idx.loc["2024-01":"2024-11", c].sum()
        pred = idx.loc["2024-12", c] * g
        lvl[c] = float(idx.loc["2025-12", c] / pred - 1)
    nov_ratio = np.mean([idx.loc[f"{y}-12", "nev"] / idx.loc[f"{y}-11", "nev"] for y in (2022, 2023, 2024)])
    lvl["nev_dec_nov_ratio_effect"] = float(idx.loc["2025-12", "nev"] / (idx.loc["2025-11", "nev"] * nov_ratio) - 1)

    return dict(event_id="cn_purchase_tax_nev_exempt_final_month_202512",
                event_month="2025-12", main=main, robust=rob, level_check=lvl,
                detail={str(k): float(v) for k, v in vals.items()})


# --------------------------------------------------------------------------- A2 减半
def exp_a2(r: pd.DataFrame) -> dict:
    """2026-01 起新能源购置税减半（5%，上限 1.5 万）。同一「相邻月 DiD」设计：
    s_y = [log NEV_Jan - log NEV_Dec] - [log CTRL_Jan - log CTRL_Dec]

    对照取总量（primary）与燃油（alt）。总量为主，因为 2026 年 ICE 序列在 3 月起
    出现断点（同比 -40%），用 ICE 作对照会把断点算进政策效应。
    """
    def d_of(y, ctrl):
        jan = r[r.ym == f"{y}-01"]
        dec = r[r.ym == f"{y-1}-12"]
        if jan.empty or dec.empty:
            return np.nan
        return (np.log(jan.nev.iloc[0]) - np.log(dec.nev.iloc[0])) - \
               (np.log(jan[ctrl].iloc[0]) - np.log(dec[ctrl].iloc[0]))

    def est(vals, base_years):
        b = np.array([vals[y] for y in base_years if not np.isnan(vals[y])])
        eff = vals[2026] - b.mean()
        se = b.std(ddof=1) / np.sqrt(len(b))
        tcrit = stats.t.ppf(0.975, max(len(b) - 1, 1))
        return dict(effect=float(eff), lo=float(eff - tcrit * se), hi=float(eff + tcrit * se),
                    se=float(se), n_base=len(b), base_mean=float(b.mean()), n=len(b) + 1)

    v_tot = {y: d_of(y, "total") for y in range(2021, 2027)}
    v_ice = {y: d_of(y, "ice") for y in range(2021, 2027)}
    main = est(v_tot, [2022, 2023, 2024, 2025])
    rob = est(v_tot, [2023, 2024, 2025])
    alt = est(v_ice, [2022, 2023, 2024, 2025])

    # 2026 全年（3-10 月同期同比，避开春节错位）
    yoy = {}
    for c in ["nev", "ice", "total"]:
        a = r[(r.ymd >= "2025-03-01") & (r.ymd <= "2025-10-01")][c].sum()
        b = r[(r.ymd >= "2026-03-01") & (r.ymd <= "2026-10-01")][c].sum()
        yoy[c] = float(b / a - 1)
    common_lo = yoy["ice"]
    bound_hi = (1 + yoy["nev"]) / (1 + 0.0) - 1
    bound_lo = (1 + yoy["nev"]) / (1 + common_lo) - 1

    # ICE 序列断点体检：2026 年各月 ICE 同比
    ice_yoy = {}
    for m in range(1, 11):
        a = r[r.ym == f"2025-{m:02d}"]
        b = r[r.ym == f"2026-{m:02d}"]
        if len(a) and len(b):
            ice_yoy[m] = float(b.ice.iloc[0] / a.ice.iloc[0] - 1)

    return dict(event_id="cn_purchase_tax_nev_half_2026", event_month="2026-01",
                main=main, robust=rob, alt_ice_ctrl=alt, yoy=yoy,
                bound_lo=float(bound_lo), bound_hi=float(bound_hi), ice_yoy=ice_yoy,
                detail={str(k): float(v) for k, v in v_tot.items()},
                detail_ice={str(k): float(v) for k, v in v_ice.items()})


# --------------------------------------------------------------------------- B1 报废翻倍
def exp_b1(r: pd.DataFrame) -> dict:
    """2024-07-25 报废更新补贴翻倍（NEV 1 万->2 万、燃油 0.7->1.5 万），全国同比增速断点。"""
    d = r.copy()
    for c in ["nev", "ice", "total"]:
        d[c + "_yoy"] = np.log(d[c] / d[c].shift(12))
    pre_m = ["2024-03", "2024-04", "2024-05", "2024-06"]
    post_m = ["2024-08", "2024-09", "2024-10", "2024-11"]
    res = {}
    for c in ["total", "nev", "ice"]:
        pre = d[d.ym.isin(pre_m)][c + "_yoy"].values
        post = d[d.ym.isin(post_m)][c + "_yoy"].values
        eff = post.mean() - pre.mean()
        se = np.sqrt(pre.var(ddof=1) / len(pre) + post.var(ddof=1) / len(post))
        res[c] = dict(effect=float(eff), lo=float(eff - 1.96 * se), hi=float(eff + 1.96 * se),
                      n_pre=len(pre), n_post=len(post), se=float(se),
                      pre_mean=float(pre.mean()), post_mean=float(post.mean()))
    res["nev_minus_ice"] = dict(effect=res["nev"]["effect"] - res["ice"]["effect"],
                                lo=res["nev"]["lo"] - res["ice"]["hi"],
                                hi=res["nev"]["hi"] - res["ice"]["lo"],
                                n_pre=4, n_post=4,
                                pre_mean=res["nev"]["pre_mean"] - res["ice"]["pre_mean"],
                                post_mean=res["nev"]["post_mean"] - res["ice"]["post_mean"])
    return dict(event_id="cn_tradein_scrappage_boost_202407", event_month="2024-07",
                results=res, window="2024-08..2024-11 vs 2024-03..06")


# --------------------------------------------------------------------------- B2 省级暂停
def load_province_events(use_db=True) -> pd.DataFrame:
    if use_db:
        try:
            sys.path.insert(0, str(TASK / "collect"))
            from load_exo import connect  # type: ignore
            c = connect()
            c.set_session(readonly=True)
            cur = c.cursor()
            cur.execute("""
                select geo_codes[1] as code, effective_start, effective_end, sub_category
                from external_data.exo_policy_measure
                where category='trade_in' and geo_level='province'
                order by effective_start
            """)
            rows = cur.fetchall()
            c.close()
            cut = {}
            for code, st, en, sub in rows:
                code = (code or "")[:2] + "0000"
                dates = []
                if sub == "replacement_adjust" and st is not None:
                    dates.append(pd.Timestamp(st))
                if sub == "replacement" and en is not None and pd.Timestamp(en) < pd.Timestamp("2025-12-31"):
                    dates.append(pd.Timestamp(en) + pd.offsets.MonthBegin(1))
                if dates:
                    cut[code] = min(cut.get(code, pd.Timestamp("2099-01-01")), min(dates))
            return pd.DataFrame({"code": list(cut), "cut": list(cut.values())})
        except Exception as e:  # noqa: BLE001
            print(f"[warn] DB 只读失败，回落种子 CSV：{e}", file=sys.stderr)
    frames = []
    for f in ["c2_provinces.csv", "c2_provinces_b.csv"]:
        p = SEEDS / f
        if p.exists():
            frames.append(pd.read_csv(p, encoding="utf-8-sig", dtype=str))
    s = pd.concat(frames, ignore_index=True)
    s = s[s.sub_category.isin(["replacement", "replacement_adjust"])]
    out = {}
    for _, row in s.iterrows():
        code = (row.get("geo_codes") or "")[:6]
        if row["sub_category"] == "replacement_adjust":
            dt = pd.Timestamp(row["effective_start"])
        else:
            en = pd.Timestamp(row["effective_end"]) if row.get("effective_end") else None
            dt = en + pd.offsets.MonthBegin(1) if en is not None and en < pd.Timestamp("2025-12-31") else None
        if dt is not None:
            out[code] = min(out.get(code, pd.Timestamp("2099-01-01")), dt)
    return pd.DataFrame({"code": list(out), "cut": list(out.values())})


def exp_b2(pv: pd.DataFrame, ev: pd.DataFrame) -> dict:
    ev = ev.copy()
    ev["province"] = ev["code"].map(CODE2PROV)
    ev = ev.dropna(subset=["province"])
    cohort = dict(zip(ev["province"], ev["cut"]))

    d = pv[(pv.ymd >= "2024-07-01") & (pv.ymd <= "2026-10-01") & (pv.total_c > 0)].copy()
    d["mi"] = (d.ymd.dt.year - 2024) * 12 + d.ymd.dt.month
    d["D"] = 0.0
    for p, cut in cohort.items():
        d.loc[(d.province == p) & (d.ymd >= cut), "D"] = 1.0
    d["rel"] = np.nan
    for p, cut in cohort.items():
        m = d.province == p
        d.loc[m, "rel"] = (d.loc[m, "ymd"].dt.year - cut.year) * 12 + (d.loc[m, "ymd"].dt.month - cut.month)

    provs = sorted(d.province.unique())
    months = sorted(d.mi.unique())

    def build(trends=False, extra=None):
        cols = [np.ones(len(d)), d["D"].values]
        for p in provs[1:]:
            cols.append((d.province == p).astype(float).values)
        for m in months[1:]:
            cols.append((d.mi == m).astype(float).values)
        if trends:
            for p in provs[1:]:
                cols.append(((d.province == p).astype(float) * d.mi).values)
        if extra is not None:
            for c in extra:
                cols.append(c)
        return np.column_stack(cols)

    res = {}
    for spec, trends in [("twfe", False), ("twfe_prov_trend", True)]:
        X = build(trends)
        for nm, y in [("log_total", np.log(d.total_c.values)),
                      ("nevshare", d.nevshare.values),
                      ("log_nev", np.log(np.maximum(d.nev.values, 1))),
                      ("log_ice", np.log(np.maximum(d.ice.values, 1)))]:
            f = ols(y, X)
            se = cluster_se(X, f["resid"], d.province.values)
            b, s = float(f["beta"][1]), float(se[1])
            res[f"{spec}:{nm}"] = dict(effect=b, lo=b - 1.96 * s, hi=b + 1.96 * s,
                                       se=s, n=f["n"], r2=float(f["r2"]))

    # 事件研究（twfe）
    bins = [("<=-4", lambda x: x <= -4), ("-3", lambda x: x == -3), ("-2", lambda x: x == -2),
            ("0", lambda x: x == 0), ("1..2", lambda x: 1 <= x <= 2), (">=3", lambda x: x >= 3)]
    rel = d["rel"].values
    extra = [np.array([1.0 if (not np.isnan(x)) and fn(x) else 0.0 for x in rel]) for _, fn in bins]
    Xe = build(False, extra)
    es = {}
    for nm, y in [("log_total", np.log(d.total_c.values)), ("nevshare", d.nevshare.values)]:
        f = ols(y, Xe)
        se = cluster_se(Xe, f["resid"], d.province.values)
        es[nm] = {bins[i][0]: (float(f["beta"][2 + i]), float(se[2 + i])) for i in range(len(bins))}

    treated = sorted(set(cohort) & set(pv.province.unique()))
    return dict(event_id="prov_tradein_replace_cut_2025h2", event_month="2025-08..2025-11",
                results=res, event_study=es,
                cohorts={k: str(v.date()) for k, v in sorted(cohort.items(), key=lambda x: x[1])},
                n_treated=len(treated), n_control=len([p for p in provs if p not in cohort]),
                n_obs=len(d))


# --------------------------------------------------------------------------- 输出
def write_csv(path: Path, rows: list[dict], cols: list[str]):
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in cols})


def fmt_month_range(start: str, end: str) -> list[str]:
    s = pd.Timestamp(start + "-01")
    e = pd.Timestamp(end + "-01")
    out = []
    while s <= e:
        out.append(s.strftime("%Y-%m"))
        s += pd.offsets.MonthBegin(1)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-db", action="store_true")
    args = ap.parse_args()

    r = load_retail()
    pv = load_province()
    a1 = exp_a1(r)
    a2 = exp_a2(r)
    b1 = exp_b1(r)
    ev = load_province_events(use_db=not args.no_db)
    b2 = exp_b2(pv, ev)

    print("== A1 末班车 ==", json.dumps(a1["main"], ensure_ascii=False, default=float))
    print("   robust(2019-2024):", json.dumps(a1["robust"], ensure_ascii=False, default=float))
    print("   level_check:", {k: round(v, 4) for k, v in a1["level_check"].items()})
    print("== A2 减半 ==", json.dumps(a2["main"], ensure_ascii=False, default=float))
    print("   robust(剔除2023):", json.dumps(a2["robust"], ensure_ascii=False, default=float))
    print("   yoy:", {k: round(v, 4) for k, v in a2["yoy"].items()}, "bound", round(a2["bound_lo"], 4), round(a2["bound_hi"], 4))
    print("== B1 报废翻倍 ==", {k: round(v["effect"], 4) for k, v in b1["results"].items()})
    print("== B2 省级暂停 ==", {k: (round(v["effect"], 4), round(v["lo"], 4), round(v["hi"], 4))
                                for k, v in b2["results"].items()})
    print("   cohorts", b2["cohorts"], "treated", b2["n_treated"], "control", b2["n_control"])
    print("   es", {k: {kk: f"{b:+.3f}" for kk, (b, s) in v.items()} for k, v in b2["event_study"].items()})

    (HERE / "_raw_estimates.json").write_text(
        json.dumps(dict(a1=a1, a2=a2, b1=b1, b2=b2), ensure_ascii=False, indent=2, default=str),
        encoding="utf-8")

    # ---------------- event_coefficients.csv
    rows = []
    m1, r1 = a1["main"], a1["robust"]
    rows.append(dict(
        event_id=a1["event_id"], event_name="2025-12 新能源购置税免征最后一个月",
        scope="nev_vs_ice", effective_start="2025-12", effective_end="2025-12",
        window="2025-11/2025-12 相邻月", control="2022-2024 同月相邻月差（省级不适用，全国口径）",
        method="adjacent_month_did", n_obs=m1["n"], point_est=round(m1["effect"], 4),
        ci_low=round(m1["lo"], 4), ci_high=round(m1["hi"], 4),
        pct=round(100 * (np.exp(m1["effect"]) - 1), 2),
        usable="no", usability_note="CI 跨 0；点估计随基线年份在 0%~+10% 间摆动；水平量口径为负（年末整体偏弱）。",
        note="见 README §2.1"))
    rows.append(dict(
        event_id=a1["event_id"] + "_robust", event_name="同上（基线 2019-2024）",
        scope="nev_vs_ice", effective_start="2025-12", effective_end="2025-12",
        window="2025-11/2025-12 相邻月", control="2019-2024 同月相邻月差",
        method="adjacent_month_did", n_obs=r1["n"], point_est=round(r1["effect"], 4),
        ci_low=round(r1["lo"], 4), ci_high=round(r1["hi"], 4),
        pct=round(100 * (np.exp(r1["effect"]) - 1), 2), usable="no",
        usability_note="换基线年份后点估计 ≈ 0，说明结论对基线选择敏感。", note="稳健性"))
    m2, r2 = a2["main"], a2["robust"]
    rows.append(dict(
        event_id=a2["event_id"], event_name="2026-01 起新能源购置税减半（5%，上限 1.5 万）",
        scope="nev_vs_total", effective_start="2026-01", effective_end="2027-12",
        window="2025-12/2026-01 相邻月", control="2022-2025 同月相邻月差（对照=总量）",
        method="adjacent_month_did", n_obs=m2["n"], point_est=round(m2["effect"], 4),
        ci_low=round(m2["lo"], 4), ci_high=round(m2["hi"], 4),
        pct=round(100 * (np.exp(m2["effect"]) - 1), 2),
        usable="conditional",
        usability_note="只在 2026-01 边界月可测；2026-02 起月度口径测不到持续负向，持续性按文献先验。",
        note="见 README §2.2"))
    rows.append(dict(
        event_id=a2["event_id"] + "_robust", event_name="同上（剔除 2022 基线年）",
        scope="nev_vs_total", effective_start="2026-01", effective_end="2027-12",
        window="2025-12/2026-01 相邻月", control="2023/2024/2025 同月相邻月差（对照=总量）",
        method="adjacent_month_did", n_obs=r2["n"], point_est=round(r2["effect"], 4),
        ci_low=round(r2["lo"], 4), ci_high=round(r2["hi"], 4),
        pct=round(100 * (np.exp(r2["effect"]) - 1), 2), usable="conditional",
        usability_note="剔除 2022 后点估计更负、CI 更窄。", note="稳健性"))
    rows.append(dict(
        event_id=a2["event_id"] + "_ice_ctrl", event_name="同上（对照=燃油，仅参考）",
        scope="nev_vs_ice", effective_start="2026-01", effective_end="2027-12",
        window="2025-12/2026-01 相邻月", control="2022-2025 同月相邻月差（对照=燃油）",
        method="adjacent_month_did", n_obs=a2["alt_ice_ctrl"]["n"],
        point_est=round(a2["alt_ice_ctrl"]["effect"], 4),
        ci_low=round(a2["alt_ice_ctrl"]["lo"], 4), ci_high=round(a2["alt_ice_ctrl"]["hi"], 4),
        pct=round(100 * (np.exp(a2["alt_ice_ctrl"]["effect"]) - 1), 2), usable="no",
        usability_note="2026 年燃油序列有断点（3 月起同比 -40%），该系数高估政策效应。", note="仅参考"))
    for c in ["total", "nev", "ice"]:
        v = b1["results"][c]
        rows.append(dict(
            event_id=b1["event_id"], event_name="2024-07-25 报废更新补贴翻倍", scope=c,
            effective_start="2024-08", effective_end="2024-11",
            window=b1["window"], control="2024-03..06 同比增速为基线（前后对比）",
            method="yoy_growth_break", n_obs=v["n_pre"] + v["n_post"],
            point_est=round(v["effect"], 4), ci_low=round(v["lo"], 4), ci_high=round(v["hi"], 4),
            pct=round(100 * (np.exp(v["effect"]) - 1), 2),
            usable="yes" if (v["lo"] > 0 or v["hi"] < 0) else "no",
            usability_note="同比增速断点显著；归因不排他（同期省级置换细则 + 价格战）。",
            note="见 README §2.3"))
    v = b1["results"]["nev_minus_ice"]
    rows.append(dict(
        event_id=b1["event_id"] + "_ddd", event_name="同上：NEV 响应 - ICE 响应", scope="nev_minus_ice",
        effective_start="2024-08", effective_end="2024-11", window=b1["window"],
        control="NEV 与 ICE 各自的同比增速差再相减", method="triple_diff",
        n_obs=8, point_est=round(v["effect"], 4), ci_low=round(v["lo"], 4), ci_high=round(v["hi"], 4),
        pct=round(100 * (np.exp(v["effect"]) - 1), 2), usable="no",
        usability_note="CI 跨 0；档差（2 万 vs 1.5 万）的方向一致但强度测不出。", note="档差效应"))
    for key, v in b2["results"].items():
        spec, nm = key.split(":")
        rows.append(dict(
            event_id=b2["event_id"], event_name="2025H2 省级置换补贴降档/暂停", scope=nm,
            effective_start=b2["event_month"].split("..")[0],
            effective_end="2026-10",
            window="2024-07..2026-10 面板", control="16 个未降档省（never-treated）",
            method=f"staggered_did_{spec}", n_obs=v["n"],
            point_est=round(v["effect"], 4), ci_low=round(v["lo"], 4), ci_high=round(v["hi"], 4),
            pct=round(100 * (np.exp(v["effect"]) - 1), 2) if nm.startswith("log") else round(100 * v["effect"], 2),
            usable="no",
            usability_note=("事件研究 leads 在 -35pp~+63pp 间跳动，平行趋势不成立；"
                            if nm.startswith("log_") and nm == "log_total"
                            else "主口径已被判定预趋势不平，本行不单独采信。"),
            note="见 README §2.4"))

    write_csv(HERE / "event_coefficients.csv", rows,
              ["event_id", "event_name", "scope", "effective_start", "effective_end", "window",
               "control", "method", "n_obs", "point_est", "ci_low", "ci_high", "pct",
               "usable", "usability_note", "note"])

    # ---------------- multipliers.csv
    shares_2025 = float(r[r.ym == "2025-11"].nevshare.iloc[0])
    mrows = []

    def add(event_id, scope, months, base, bear, bull, usable, basis, note, forward):
        for mm in months:
            mrows.append(dict(event_id=event_id, scope=scope, effective_month=mm,
                              base=round(base, 4), bear=round(bear, 4), bull=round(bull, 4),
                              usable=usable, basis=basis, forward_applicable=forward, note=note))

    e1 = np.exp(a1["main"]["effect"]); e1l = np.exp(a1["main"]["lo"]); e1h = np.exp(a1["main"]["hi"])
    add(a1["event_id"], "nev_level", ["2025-12"], e1, e1l, e1h, "no", "calibrated_weak",
        "相对 ICE 的 NEV 额外年末抬升；CI 跨 1", False)
    add(a1["event_id"], "total", ["2025-12"], 1 + shares_2025 * (e1 - 1),
        1 + shares_2025 * (e1l - 1), 1 + shares_2025 * (e1h - 1), "no", "derived_from_nev",
        "按 2025-11 NEV 份额折算到总量", False)
    add(a1["event_id"], "nev_share", ["2025-12"], e1 / (1 + shares_2025 * (e1 - 1)),
        e1l / (1 + shares_2025 * (e1h - 1)), e1h / (1 + shares_2025 * (e1l - 1)),
        "no", "derived_from_nev", "份额乘数 = NEV 乘数 / 总量乘数", False)

    e2 = np.exp(a2["main"]["effect"]); e2l = np.exp(a2["main"]["lo"]); e2h = np.exp(a2["main"]["hi"])
    add(a2["event_id"], "nev_level", ["2026-01"], e2, e2l, e2h, "conditional", "calibrated_weak",
        "观测的边界月效应（含末班车透支镜像）；纯政策口径约 0.89", True)
    add(a2["event_id"], "nev_level", fmt_month_range("2026-02", "2027-12"), 0.98, 0.95, 1.00,
        "no", "literature_prior", "5% 价格上升 × 弹性 0.6~1.0；数据不支持可测的持续性负向", True)
    add(a2["event_id"], "total", fmt_month_range("2026-01", "2026-01"),
        1 + shares_2025 * (e2 - 1), 1 + shares_2025 * (e2l - 1), 1 + shares_2025 * (e2h - 1),
        "conditional", "derived_from_nev", "按 2025-11 NEV 份额折算", True)
    add(a2["event_id"], "total", fmt_month_range("2026-02", "2027-12"), 1 - shares_2025 * 0.02,
        1 - shares_2025 * 0.05, 1.0, "no", "literature_prior", "同上折算", True)
    add(a2["event_id"], "nev_share", ["2026-01"],
        e2 / (1 + shares_2025 * (e2 - 1)), e2l / (1 + shares_2025 * (e2h - 1)),
        e2h / (1 + shares_2025 * (e2l - 1)), "conditional", "derived_from_nev",
        "份额乘数 = NEV 乘数 / 总量乘数", True)
    add(a2["event_id"], "nev_share", fmt_month_range("2026-02", "2027-12"), 1.0, 0.97, 1.00,
        "no", "literature_prior", "结构效应弱且方向不稳", True)

    for c, label in [("total", "总量"), ("nev", "NEV 量"), ("ice", "燃油量")]:
        v = b1["results"][c]
        add(b1["event_id"], c, fmt_month_range("2024-08", "2024-11"),
            np.exp(v["effect"]), np.exp(v["lo"]), np.exp(v["hi"]), "yes", "calibrated",
            f"同期同比增速差（{label}），回测用", False)
    add(b1["event_id"], "nev_share", fmt_month_range("2024-08", "2024-11"),
        np.exp(b1["results"]["nev_minus_ice"]["effect"]),
        np.exp(b1["results"]["nev_minus_ice"]["lo"]),
        np.exp(b1["results"]["nev_minus_ice"]["hi"]), "no", "calibrated_weak",
        "NEV-ICE 档差效应，CI 跨 1", False)

    t = b2["results"]["twfe:log_total"]
    ns = b2["results"]["twfe:nevshare"]
    add(b2["event_id"], "total", fmt_month_range("2025-08", "2026-10"),
        np.exp(t["effect"]), np.exp(t["lo"]), np.exp(t["hi"]), "no", "calibrated_weak",
        "省级口径，仅对已降档省；需按省映射后再用", False)
    add(b2["event_id"], "nev_share", fmt_month_range("2025-08", "2026-10"),
        1 + ns["effect"], 1 + ns["lo"], 1 + ns["hi"], "no", "calibrated_weak",
        "份额为绝对值差，乘数=1+Δshare", False)

    write_csv(HERE / "multipliers.csv", mrows,
              ["event_id", "scope", "effective_month", "base", "bear", "bull", "usable",
               "basis", "forward_applicable", "note"])

    # ---------------- insufficient_samples.csv
    ins = [
        dict(event_id="cn_purchase_tax_nev_exempt_final_month_202512", gap="单事件月，N=1；基线年份仅 3 年",
             why="全国月度序列只有一个 2025-12；同月对照空间不存在",
             fallback="+10%（区间 0~+21%）", source="本库实测 + 2022/2024 两个『已知截止日』年份的年末脉冲",
             uncertainty="高；换基线年份点估计归零"),
        dict(event_id="cn_purchase_tax_nev_half_2026", gap="持续性不可识别；2026 只有 10 个月",
             why="2026 年市场整体收缩、ICE 序列 2026-03 起出现断点，共同冲击与政策效应不可分离",
             fallback="2026-02 起 NEV 乘数 0.98（0.95~1.00）", source="价格弹性文献区间 0.6~1.0，5% 价格上升",
             uncertainty="高；数据方向反而是 NEV 跑赢 ICE"),
        dict(event_id="cn_tradein_scrappage_boost_202407", gap="前后各 4 个月，N=8",
             why="2024-09 起省级置换细则同时落地，无法把国家翻倍与省级叠加分开",
             fallback="总量 +19.4%（CI +9.6%~+30.1%）", source="本库实测，前后对比",
             uncertainty="中；归因不排他"),
        dict(event_id="prov_tradein_replace_cut_2025h2", gap="处理时点内生；平行趋势不成立",
             why="省里停补是因为资金用尽，时点与当地需求强度相关；事件研究 leads 在 -35pp~+63pp 间跳动",
             fallback="总量 -4.1%（CI -8.3%~+0.4%）", source="本库实测，staggered DiD",
             uncertainty="中高；建议只用方向不用点值"),
        dict(event_id="cn_tradein_2026", gap="政策文本已入库，但 2026 年的省级细则尚未落地",
             why="省级执行口径未发布，无法估计 2026 年以旧换新的幅度效应",
             fallback="沿用 2025 年系数（总量 +17.8% 的量级按资金规模折算）", source="2025 实测 + 2026 全国细则 8%/1.5 万上限",
             uncertainty="高；资金总额未公布"),
        dict(event_id="class3_restriction", gap="本轮未标定",
             why="任务优先级为类1/类2；上海 2023-01 插混不发牌、贵阳 2019 取消限购等样本已在 analysis/transmission.md 列出",
             fallback="待下一轮；建议先用文献值", source="transmission.md S12/S13",
             uncertainty="—"),
    ]
    write_csv(HERE / "insufficient_samples.csv", ins,
              ["event_id", "gap", "why", "fallback", "source", "uncertainty"])

    # ---------------- README.md
    p1 = 100 * (np.exp(a1["main"]["effect"]) - 1)
    p1l = 100 * (np.exp(a1["main"]["lo"]) - 1)
    p1h = 100 * (np.exp(a1["main"]["hi"]) - 1)
    p1r = 100 * (np.exp(a1["robust"]["effect"]) - 1)
    p2 = 100 * (np.exp(a2["main"]["effect"]) - 1)
    p2l = 100 * (np.exp(a2["main"]["lo"]) - 1)
    p2h = 100 * (np.exp(a2["main"]["hi"]) - 1)
    p2r = 100 * (np.exp(a2["robust"]["effect"]) - 1)
    bt = b1["results"]
    b2t = b2["results"]
    b2es = b2["event_study"]["log_total"]

    md = f"""# CHRONOS-009 外因系数标定：结论在前

标定日期 2026-11-23。只读 `retail_monthly.csv` / `province_monthly_real.csv` 与
`external_data.exo_policy_measure`（只读），未接生产、未改路由、未动 forecast-engine 代码，
未写任何库表（落库 DDL 见 `002_exo_event_coefficient_ddl.sql`，未执行）。
`multipliers.csv` 就是给预测引擎的消费入口。

## 0. 一句话结论

**现在能用的只有两条**：① 2024-07-25 报废补贴翻倍，总量 +{100*(np.exp(bt["total"]["effect"])-1):.1f}%
（CI +{100*(np.exp(bt["total"]["lo"])-1):.1f}%~+{100*(np.exp(bt["total"]["hi"])-1):.1f}%），
NEV +{100*(np.exp(bt["nev"]["effect"])-1):.1f}%、燃油 +{100*(np.exp(bt["ice"]["effect"])-1):.1f}%；
② 2026-01 购置税减半在边界月让 NEV 相对总量低 {abs(p2):.1f}%（CI {p2l:+.1f}%~{p2h:+.1f}%）；
其中约 {100*a1["main"]["effect"]:.0f} 个百分点是末班车透支的镜像，扣掉后政策净效应约
{100*(a2["main"]["effect"]+a1["main"]["effect"]):.0f}%（乘数 {np.exp(a2["main"]["effect"]+a1["main"]["effect"]):.2f}）。
且只在 1 月可测，2 月起测不到。
末班车（+{p1:.1f}%，换基线≈{p1r:+.1f}%）和省级暂停（预趋势不平）都不合格。
按你的要求，测不出来就写测不出来——下面每个数都标了能不能用。

## 1. 能不能用：一张判定表

| 事件 | 点估计（NEV 相对对照） | 95% CI | N | 判定 |
|---|---|---|---|---|
| 2025-12 免税末班车（对照=燃油） | +{p1:.1f}% | {p1l:+.1f}% ~ {p1h:+.1f}% | 1 事件月 + 3 基线年 | **不能用**（换基线≈{p1r:+.1f}%） |
| 2026-01 起购置税减半（对照=总量） | {p2:.1f}% | {p2l:+.1f}% ~ {p2h:+.1f}% | 1 事件月 + 4 基线年 | **边界月可用**（2 月起测不到） |
| 2024-07 报废补贴翻倍（总量） | +{100*(np.exp(bt["total"]["effect"])-1):.1f}% | +{100*(np.exp(bt["total"]["lo"])-1):.1f}% ~ +{100*(np.exp(bt["total"]["hi"])-1):.1f}% | 4+4 月 | **可用** |
| 2025H2 省级置换降档/暂停（总量） | {100*(np.exp(b2t["twfe:log_total"]["effect"])-1):+.1f}% | {100*(np.exp(b2t["twfe:log_total"]["lo"])-1):+.1f}% ~ {100*(np.exp(b2t["twfe:log_total"]["hi"])-1):+.1f}% | 868 省月 | **不能用**（预趋势不平） |

## 2. 逐事件

### 2.1 2025-12 新能源购置税免征最后一个月

- **为什么不能用水平量**：2025-12 全国总量 232.9 万辆，比「2024-12 × 2025 年前 11 月同比」
  的朴素外推低 {abs(100*a1["level_check"]["total"]):.1f}%，NEV 也低 {abs(100*a1["level_check"]["nev"]):.1f}%。
  这不是政策没起效，而是 2025 年下半年整体需求走弱，年末经销商冲量弱于往年。
- **改用相邻月 DiD**：先把年末的季节性用「ICE 同月涨幅」抵消，再和 2022–2024 三年比。
  NEV 相对 ICE 的年末抬升比基线高 **{p1:+.1f}%**。
- **但结论不稳**：把基线换成 2019–2024 六年，点估计变成 **{p1r:+.1f}%**。差异来源是
  2019–2021 的免税并没有明确截止日，本来就没有末班车。2022–2024 才是「有已知截止日」的可比年份。
- **判断**：方向与机制一致（有末班车，幅度约 +{p1:.0f}%），但月度全国口径只有 1 个事件月，
  不能给出可用点估计。建议引擎用 **NEV 乘数 {e1:.2f}，区间 [{e1l:.2f}, {e1h:.2f}]**，标注 `usable=no`。
- 详细逐年值：{json.dumps(a1["detail"], ensure_ascii=False)}

### 2.2 2026-01 起购置税减半（5%，上限 1.5 万）

- **看 2025-12 → 2026-01 的断点**（对照取总量）：NEV 相对总量 **{p2:+.1f}%**
  （CI {p2l:+.1f}% ~ {p2h:+.1f}%）。剔除 2022（1 月异常强）后为 {p2r:+.1f}%。
  若改用燃油作对照，则是 {100*(np.exp(a2["alt_ice_ctrl"]["effect"])-1):+.1f}%——差异来自 2026 年燃油序列本身的问题（见下）。
- **拆一下这个 1 月跌幅**：同期末班车只把 2025-12 的 NEV 相对抬高了约 {100*a1["main"]["effect"]:.0f}%，
  远小于 1 月的跌幅。也就是说 1 月的下移不全是「透支」，把透支额加回去后，
  **减半本身的净效应约 {100*(a2["main"]["effect"]+a1["main"]["effect"]):.0f}%**
  （对应 NEV 乘数 {np.exp(a2["main"]["effect"]+a1["main"]["effect"]):.2f}）。
- **2 月起测不到持续性**：2026-03~10 同比，NEV {100*a2["yoy"]["nev"]:+.1f}%、燃油 {100*a2["yoy"]["ice"]:+.1f}%、
  总量 {100*a2["yoy"]["total"]:+.1f}%。若把燃油跌幅当共同冲击，NEV 的相对效应落在
  [{100*min(a2["bound_lo"], a2["bound_hi"]):+.1f}%, {100*max(a2["bound_lo"], a2["bound_hi"]):+.1f}%]，
  即区间完全包含 0、且偏正——**2 月之后没有可测的持续负向**。
- **数据体检（必须写出来）**：2026 年燃油序列出现断点，逐月同比
  {", ".join(f"{m}月{100*v:+.0f}%" for m, v in a2["ice_yoy"].items())}。
  2026-03 起稳定在 -40% 附近，不像单纯需求下滑，更像口径变化。**因此凡以 ICE 作对照的系数都只作参考。**
- **判断**：1 月乘数可用但只能当「边界月冲击」，2 月起按弱先验；持续性不可识别。
- 缺失的关键维度：**价格带**。减半有 1.5 万上限，30 万以上车型实际税负增幅被封顶，
  本可以拿「高价段 vs 低价段」做三重差分，但现有底表没有价格带维度（见 `insufficient_samples.csv`）。

### 2.3 2024-07-25 报废更新补贴翻倍

- 设计：2024-03~06（政策前）与 2024-08~11（翻倍后）的同比增速差。
- 结果：总量 **+{100*(np.exp(bt["total"]["effect"])-1):.1f}%**（+{100*(np.exp(bt["total"]["lo"])-1):.1f}%~+{100*(np.exp(bt["total"]["hi"])-1):.1f}%），
  NEV **+{100*(np.exp(bt["nev"]["effect"])-1):.1f}%**，燃油 **+{100*(np.exp(bt["ice"]["effect"])-1):.1f}%**。
- 档差（NEV 2 万 vs 燃油 1.5 万）应让 NEV 反应更强，实测 NEV−燃油 = 
  {100*(np.exp(bt["nev_minus_ice"]["effect"])-1):+.1f}%，**方向对但 CI 跨 0**（样本 4+4 个月）。
- **判断**：总量系数可用（回测口径），结构档差系数不能用。

### 2.4 2025H2 省级置换补贴降档/暂停

- 先说一个必须写清楚的事实：**31 个省的 2025 年置换细则生效月几乎全部是 2025-01-01**，
  没有省间错时，所以「按细则生效月做省间对照」这条路在这个数据上是走不通的。
- 能用的错时冲击是 2025 年下半年各省资金耗尽后的降档/暂停，共 {b2["n_treated"]} 个处理省、{b2["n_control"]} 个对照省、
  {b2["n_obs"]} 个省月。降档月分布：{b2["cohorts"]}
- 结果：总量 **{100*(np.exp(b2t["twfe:log_total"]["effect"])-1):+.1f}%**（{100*(np.exp(b2t["twfe:log_total"]["lo"])-1):+.1f}%~{100*(np.exp(b2t["twfe:log_total"]["hi"])-1):+.1f}%），
  NEV 份额 {100*b2t["twfe:nevshare"]["effect"]:+.2f}pp；加省趋势后总量变成 
  {100*(np.exp(b2t["twfe_prov_trend:log_total"]["effect"])-1):+.1f}%。
- **为什么不能用**：事件研究系数在 -35pp 到 +63pp 之间跳动，预趋势完全不平；而且「什么时候停补」本身就是
  资金耗尽的内生结果，与当地需求强度相关。**只能取方向（停补→销量与 NEV 份额双降），不要用点值。**

## 3. 给引擎的乘数表

`multipliers.csv` 列：`event_id, scope, effective_month, base, bear, bull, usable, basis, forward_applicable, note`。

- `scope` 三档：`total`（总量）、`nev_level`（新能源分量）、`nev_share`（新能源份额）。
  折算关系：`total = 1 + s·(nev_level − 1)`，`nev_share = nev_level / total`，`s` 取 2025-11 的 NEV 份额 {shares_2025:.3f}。
- `base / bull / bear` 就是点估计与 95% CI 上下界（bull 为对 NEV 有利一侧），不是主观情景。
- `forward_applicable=true` 的只有 2026-01 及以后（购置税减半），其余为回测/历史口径。
- 2027-01~12 沿用 2026-02 起的先验（政策延续到 2027-12-31），`usable=no`。

## 4. 哪些事件没有样本、只能先用文献或经验值

见 `insufficient_samples.csv`。摘要：

| 事件 | 缺什么 | 建议替代 |
|---|---|---|
| 2025-12 末班车 | 只有 1 个事件月 | +10%（0~+21%） |
| 2026 减半的持续性 | 2026 仅 10 个月 + ICE 序列断点 | 0.98（0.95~1.00） |
| 报废翻倍的档差 | 4+4 个月 | 方向可用，点值不用 |
| 2026 以旧换新 | 省级细则未落地 | 按资金规模折算 2025 系数 |
| 类3 限购/路权 | 本轮未标定 | 下一轮；样本清单见 transmission.md |

## 5. 复现

```
python outputs/calibrate_exo.py            # 连库取省级日期
python outputs/calibrate_exo.py --no-db    # 只用 seeds/c2_provinces*.csv 的日期
```

中间结果写到 `_raw_estimates.json`（逐事件原始估计，便于复核）。
"""
    (HERE / "README.md").write_text(md, encoding="utf-8")

    # ---------------- DDL
    ddl = """-- CHRONOS-009 系数标定结果表（建议，未执行）
-- 只增不改：同一 (event_id, scope, spec, version) 不覆盖，重跑另起 version。
-- 不碰 external_data.policy_event / policy_event_coefficient / policy_event_feed（2026-11-23 已迁至 external_data）。

create table if not exists external_data.exo_event_coefficient (
    coeff_id        bigserial primary key,
    event_id        text        not null,
    event_name      text,
    scope           text        not null check (scope in ('total','nev_level','nev_share','nev','ice','nev_vs_ice','nev_minus_ice')),
    effective_start date,
    effective_end   date,
    window_text     text,
    control_text    text,
    method          text        not null,
    n_obs           integer,
    point_est       double precision,
    ci_low          double precision,
    ci_high         double precision,
    usable          text        not null check (usable in ('yes','conditional','no')),
    usability_note  text,
    source_data     text        not null default 'retail_monthly.csv+province_monthly_real.csv',
    version         text        not null default '2026-11-23',
    created_at      timestamptz not null default now(),
    unique (event_id, scope, method, version)
);

comment on table external_data.exo_event_coefficient is
  'CHRONOS-009 外因事件系数标定结果：逐事件窗口/对照/样本量/点估计/CI/可用性判定';

create table if not exists external_data.exo_event_multiplier (
    multiplier_id   bigserial primary key,
    event_id        text    not null,
    scope           text    not null check (scope in ('total','nev_level','nev_share')),
    effective_month char(7) not null,
    base            double precision not null,
    bull            double precision not null,
    bear            double precision not null,
    usable          text    not null check (usable in ('yes','conditional','no')),
    basis           text    not null,
    forward_applicable boolean not null default false,
    note            text,
    version         text    not null default '2026-11-23',
    created_at      timestamptz not null default now(),
    unique (event_id, scope, effective_month, version)
);

comment on table external_data.exo_event_multiplier is
  'CHRONOS-009 给预测引擎直接消费的乘数表：scope × 生效月份 × base/bull/bear';

grant select on external_data.exo_event_coefficient, external_data.exo_event_multiplier
  to public;
"""
    (HERE / "002_exo_event_coefficient_ddl.sql").write_text(ddl, encoding="utf-8")

    print("\nwrote:")
    for f in ["event_coefficients.csv", "multipliers.csv", "insufficient_samples.csv",
              "README.md", "002_exo_event_coefficient_ddl.sql"]:
        print("  ", HERE / f)


if __name__ == "__main__":
    main()
