# -*- coding: utf-8 -*-
"""
A5c：2009-2011 三步税率的剂量反应（时序，单序列，无对照）
判据见 outputs/A5c_protocol.md（跑前冻结）
只读 CSV，不连库、不写库。
"""
import json
import os
import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHARE = os.path.join(ROOT, "outputs", "displacement_share_monthly.csv")
OUT = os.path.join(ROOT, "outputs")

LAG = 6  # HAC lag（与 A / A5b 一致）
CNY_MONTHS = {"2007-02", "2008-02", "2009-01", "2010-02", "2011-02",
              "2012-01", "2013-02", "2014-01"}
A5B_ACTUAL_2015 = 2.4976  # A5b 实测：政策期内平均份额位移（pp）


# ---------- 基础工具 ----------
def ols_hac(y, X, lag=LAG):
    X = np.asarray(X, float)
    y = np.asarray(y, float)
    n, p = X.shape
    XtX = X.T @ X
    XtX_inv = np.linalg.pinv(XtX)
    b = XtX_inv @ (X.T @ y)
    e = y - X @ b
    # Bartlett / Newey-West
    S = np.zeros((p, p))
    for l in range(lag + 1):
        w = 1.0 - l / (lag + 1.0)
        if l == 0:
            G = (X * e[:, None]).T @ (X * e[:, None])
        else:
            A = (X[l:] * e[l:, None]).T @ (X[:-l] * e[:-l, None])
            G = A + A.T
        S += w * G
    V = XtX_inv @ S @ XtX_inv * (n / (n - p))
    se = np.sqrt(np.maximum(np.diag(V), 1e-18))
    r2 = 1.0 - (e @ e) / ((y - y.mean()) @ (y - y.mean()))
    cond = np.linalg.cond(XtX)
    return dict(b=b, se=se, e=e, V=V, XtX_inv=XtX_inv, r2=r2, cond=cond, n=n, p=p)


def tstat(b, se):
    return b / se if se > 0 else np.nan


def rdev_of(ym):
    """1.6L 及以下法定税率相对 10% 基线的偏差（百分点）。"""
    if ym < "2007-01":
        return 0.0
    if ym == "2009-01":
        return -5.0 * 11.0 / 31.0   # 01-20 起生效，按天折算
    if "2009-02" <= ym <= "2009-12":
        return -5.0
    if "2010-01" <= ym <= "2010-12":
        return -2.5
    if "2015-10" <= ym <= "2016-12":
        return -5.0
    return 0.0


def build_panel():
    df = pd.read_csv(SHARE)
    df = df[(df["ym"] >= "2007-01") & (df["ym"] <= "2014-12")].copy()
    df = df.sort_values("ym").reset_index(drop=True)
    df["y"] = df["ym"].str[:4].astype(int)
    df["mo"] = df["ym"].str[5:7].astype(int)
    tt = np.arange(len(df), dtype=float)
    df["t"] = tt - tt.mean()   # 中心化，降低设计阵条件数
    df["cny"] = df["ym"].isin(CNY_MONTHS).astype(float)

    df["rdev"] = df["ym"].map(rdev_of)
    # 12 个月拖尾等权平均
    vals = df["rdev"].to_numpy()
    d = np.zeros(len(vals))
    for i in range(len(vals)):
        lo = max(0, i - 11)
        d[i] = vals[lo:i + 1].mean()
    df["d"] = d
    return df


def month_dummies(df, base=1):
    out = []
    names = []
    for m in range(1, 13):
        if m == base:
            continue
        out.append((df["mo"] == m).astype(float).to_numpy())
        names.append(f"D{m:02d}")
    return out, names


def run_s1(df):
    dums, dnames = month_dummies(df)
    cols = [np.ones(len(df))] + dums + [df["cny"].to_numpy(), df["t"].to_numpy(), df["d"].to_numpy()]
    names = ["const"] + dnames + ["cny", "trend", "d"]
    X = np.column_stack(cols)
    r = ols_hac(df["share_le16"].to_numpy(), X)
    i = names.index("d")
    theta = r["b"][i]
    se = r["se"][i]
    res = dict(theta=theta, se=se, t=tstat(theta, se),
               ci_lo=theta - 1.96 * se, ci_hi=theta + 1.96 * se,
               r2=r["r2"], cond=r["cond"], n=r["n"],
               implied_5pp=-5.0 * theta)
    return res, r, names


def run_s2(df):
    n = len(df)
    ym = df["ym"].to_numpy()
    P, K = {}, {}
    windows = {
        "09": ("2009-02", "2009-12"),
        "10": ("2010-01", "2010-12"),
        "11": ("2011-01", "2011-12"),
    }
    for k, (lo, hi) in windows.items():
        p = np.zeros(n)
        kk = np.zeros(n)
        cnt = 0
        for i, s in enumerate(ym):
            if lo <= s <= hi:
                p[i] = 1.0
                cnt += 1
                kk[i] = float(cnt)
        P[k], K[k] = p, kk

    dums, dnames = month_dummies(df)
    cols = [np.ones(n)] + dums + [df["cny"].to_numpy(), df["t"].to_numpy()]
    names = ["const"] + dnames + ["cny", "trend"]
    for k in ("09", "10", "11"):
        cols += [P[k], P[k] * K[k]]
        names += [f"post{k}", f"post{k}_k"]
    X = np.column_stack(cols)
    r = ols_hac(df["share_le16"].to_numpy(), X)

    out = {}
    kbar = {"09": 6.0, "10": 6.5, "11": 6.5}
    for k in ("09", "10", "11"):
        ib = names.index(f"post{k}")
        idk = names.index(f"post{k}_k")
        E = r["b"][ib] + r["b"][idk] * kbar[k]
        V = r["V"]
        var = V[ib, ib] + kbar[k] ** 2 * V[idk, idk] + 2 * kbar[k] * V[ib, idk]
        se = np.sqrt(max(var, 1e-18))
        out[k] = dict(beta=r["b"][ib], delta=r["b"][idk], delta_se=r["se"][idk],
                      delta_t=tstat(r["b"][idk], r["se"][idk]),
                      E=E, se=se, t=tstat(E, se),
                      ci_lo=E - 1.96 * se, ci_hi=E + 1.96 * se,
                      kbar=kbar[k])
    return out, r, names


def run_placebo(df, fake_start, fake_end, pre_start, dose):
    sub = df[(df["ym"] >= pre_start) & (df["ym"] <= fake_end)].copy().reset_index(drop=True)
    sub["t2"] = np.arange(len(sub))
    n = len(sub)
    p = np.zeros(n)
    kk = np.zeros(n)
    cnt = 0
    for i, s in enumerate(sub["ym"].to_numpy()):
        if fake_start <= s <= fake_end:
            p[i] = 1.0
            cnt += 1
            kk[i] = float(cnt)
    dums, _ = month_dummies(sub)
    cols = [np.ones(n)] + dums + [sub["cny"].to_numpy(), sub["t2"].to_numpy(), p, p * kk]
    names = ["const"] + [f"D{m:02d}" for m in range(2, 13)] + ["cny", "trend", "post", "post_k"]
    X = np.column_stack(cols)
    r = ols_hac(sub["share_le16"].to_numpy(), X)
    ib = names.index("post")
    idk = names.index("post_k")
    kb = kk.max() / 2.0 + 0.5
    E = r["b"][ib] + r["b"][idk] * kb
    V = r["V"]
    var = V[ib, ib] + kb ** 2 * V[idk, idk] + 2 * kb * V[ib, idk]
    se = np.sqrt(max(var, 1e-18))
    return dict(fake_start=fake_start, fake_end=fake_end, pre_start=pre_start, dose=dose,
                n=n, kbar=kb, E=E, se=se, t=tstat(E, se),
                ci_lo=E - 1.96 * se, ci_hi=E + 1.96 * se,
                theta=E / dose if dose else np.nan)


def local_slope(df, lo, hi):
    """在零剂量子窗内估计份额的线性趋势（pp/月），用于检验基线趋势是否可识别。"""
    sub = df[(df["ym"] >= lo) & (df["ym"] <= hi)].copy().reset_index(drop=True)
    tt = np.arange(len(sub), dtype=float)
    sub["t3"] = tt - tt.mean()
    dums, _ = month_dummies(sub)
    cols = [np.ones(len(sub))] + dums + [sub["cny"].to_numpy(), sub["t3"].to_numpy()]
    names = ["const"] + [f"D{m:02d}" for m in range(2, 13)] + ["cny", "trend"]
    X = np.column_stack(cols)
    r = ols_hac(sub["share_le16"].to_numpy(), X)
    i = names.index("trend")
    return dict(lo=lo, hi=hi, n=len(sub), slope=float(r["b"][i]),
                se=float(r["se"][i]), t=float(r["b"][i] / r["se"][i]))


def main():
    df = build_panel()
    s1, r1, n1 = run_s1(df)
    s2, r2full, n2 = run_s2(df)

    E = np.array([s2["09"]["E"], s2["10"]["E"], s2["11"]["E"]])
    dose = np.array([-5.0, -2.5, 0.0])
    theta3 = float((E @ dose) / (dose @ dose))
    resid = E - theta3 * dose
    sigma = float(np.sqrt((resid @ resid) / (len(E) - 1)))
    se3 = float(sigma / np.sqrt(dose @ dose))

    theta09 = s2["09"]["E"] / -5.0
    theta10 = s2["10"]["E"] / -2.5
    ratio_0910 = abs(theta09 / theta10) if theta10 != 0 else np.nan

    # 样本外：2015-10 ~ 2016-12
    yms = [f"{y}-{m:02d}" for y in (2015, 2016) for m in range(1, 13)]
    win = [s for s in yms if "2015-10" <= s <= "2016-12"]
    dsv = []
    for s in win:
        y, m = int(s[:4]), int(s[5:7])
        idx = (y - 2007) * 12 + (m - 1)
        vals = []
        for l in range(12):
            j = idx - l
            yy, mm = 2007 + j // 12, j % 12 + 1
            vals.append(rdev_of(f"{yy}-{mm:02d}"))
        dsv.append(np.mean(vals))
    d_2015_mean = float(np.mean(dsv))
    pred_2015 = s1["theta"] * d_2015_mean
    ratio_2015 = abs(pred_2015) / A5B_ACTUAL_2015 if A5B_ACTUAL_2015 else np.nan

    pl_2013 = run_placebo(df.assign(), "2013-01", "2013-12", "2011-01", -5.0)
    pl_2014 = run_placebo(df.assign(), "2014-01", "2014-12", "2012-01", 2.5)

    # 诊断：零剂量期前后两段的趋势方向是否一致（决定基线趋势能否外推）
    slope_pre = local_slope(df, "2007-01", "2008-12")
    slope_post = local_slope(df, "2012-01", "2014-12")

    # 判据
    G1 = bool(s1["theta"] < 0 and abs(s1["t"]) >= 2)
    same_sign = bool((E[0] > 0) and (E[1] > 0) and (E[2] > -1e9))  # 符号检查见下
    mono = bool(E[0] > E[1] > E[2])
    G2_prop = bool(0.5 <= ratio_0910 <= 2.0) if np.isfinite(ratio_0910) else False
    G2_zero = bool(abs(s2["11"]["E"]) <= 1.0)
    G2 = bool(E[0] > 0 and E[1] > 0 and G2_prop and G2_zero)
    G3 = bool(abs(s1["theta"]) >= 0.5)
    G4 = bool(abs(pl_2013["t"]) < 2 and abs(pl_2014["t"]) < 2)
    G5 = bool(pred_2015 > 0 and 0.5 <= ratio_2015 <= 2.0)

    if not G1 or not G2 or not G4:
        verdict = "no"
    elif not G3 or not G5:
        verdict = "conditional（情景）" if not G3 else "conditional"
    else:
        verdict = "conditional（强）"

    out = dict(
        sample=dict(n=int(s1["n"]), start="2007-01", end="2014-12"),
        s1=s1, s2=s2,
        dose_regression=dict(theta=theta3, se=se3, t=theta3 / se3 if se3 else np.nan,
                             sigma=sigma, n_points=len(E)),
        theta09=theta09, theta10=theta10, ratio_0910=ratio_0910,
        placebo=[pl_2013, pl_2014],
        oos_2015=dict(d_mean=d_2015_mean, predicted=pred_2015,
                      actual=A5B_ACTUAL_2015, ratio=ratio_2015),
        trend_diag=dict(pre=slope_pre, post=slope_post),
        gates=dict(G1=G1, G2=G2, G2_prop=G2_prop, G2_zero=G2_zero,
                   G3=G3, G4=G4, G5=G5, monotone=mono),
        cond_s1=s1["cond"], cond_s2=r2full["cond"], r2_s1=s1["r2"], r2_s2=r2full["r2"],
        verdict=verdict,
    )

    with open(os.path.join(OUT, "A5c_estimates.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2, default=float)

    rows = []
    for k, tag in (("09", "2009-02~2009-12"), ("10", "2010-01~2010-12"), ("11", "2011-01~2011-12")):
        rows.append(dict(window=tag, beta=s2[k]["beta"], delta=s2[k]["delta"],
                         delta_se=s2[k]["delta_se"], delta_t=s2[k]["delta_t"],
                         kbar=s2[k]["kbar"], E=s2[k]["E"], E_se=s2[k]["se"],
                         E_t=s2[k]["t"], E_ci_lo=s2[k]["ci_lo"], E_ci_hi=s2[k]["ci_hi"]))
    pd.DataFrame(rows).to_csv(os.path.join(OUT, "A5c_dose_response.csv"), index=False, encoding="utf-8-sig")

    print("=== S1 单一弹性 ===")
    for k, v in s1.items():
        print(f"  {k}: {v:.4f}" if isinstance(v, (int, float, np.floating)) else f"  {k}: {v}")
    print("\n=== S2 三段 ===")
    for k in ("09", "10", "11"):
        d = s2[k]
        print(f"  {k}: beta={d['beta']:.4f} delta={d['delta']:.4f} (t={d['delta_t']:.2f}) "
              f"E={d['E']:.4f} se={d['se']:.4f} t={d['t']:.2f} CI=[{d['ci_lo']:.2f},{d['ci_hi']:.2f}]")
    print(f"\n  剂量回归(-5,-2.5,0): theta={theta3:.4f} se={se3:.4f} t={theta3/se3:.2f} sigma={sigma:.4f}")
    print(f"  theta09={theta09:.4f} theta10={theta10:.4f} ratio={ratio_0910:.3f}")
    print("\n=== 安慰剂 ===")
    for p in (pl_2013, pl_2014):
        print(f"  {p['fake_start']}~{p['fake_end']} dose={p['dose']}: E={p['E']:.4f} "
              f"se={p['se']:.4f} t={p['t']:.2f} n={p['n']}")
    print("\n=== 样本外 2015-10 ===")
    print(f"  mean d={d_2015_mean:.4f} predicted={pred_2015:.4f} actual={A5B_ACTUAL_2015} ratio={ratio_2015:.3f}")
    print("\n=== 零剂量期趋势诊断（pp/月）===")
    for s in (slope_pre, slope_post):
        print(f"  {s['lo']}~{s['hi']} n={s['n']}: slope={s['slope']:.4f} se={s['se']:.4f} t={s['t']:.2f}")
    print("\n=== 判据 / 判定 ===")
    print(f"  G1={G1} G2={G2}(prop={G2_prop},zero={G2_zero}) G3={G3} G4={G4} G5={G5} mono={mono}")
    print(f"  cond_s1={s1['cond']:.1f} cond_s2={r2full['cond']:.1f} R2_s1={s1['r2']:.4f} R2_s2={r2full['r2']:.4f}")
    print(f"  VERDICT = {verdict}")


if __name__ == "__main__":
    main()
