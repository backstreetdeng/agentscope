# -*- coding: utf-8 -*-
"""CHRONOS-012 · A5b：≤1.6L 份额的 ITS（单序列，无对照）

判据见 outputs/A5b_protocol.md（跑前冻结）。本脚本只做估计，不改判据。

主规格 S1：
  s_t = α + Σ γ_m D_m + τ·t + β·post_t + δ·(post_t × k_t) + ε
  s_t  : ≤1.6L 份额（百分点），分母 = 分排量合计
  post : 2015-10 ~ 2016-12
  SE   : Newey-West HAC，lag = 6

安慰剂（预注册、硬条款）：假事件 2017-10（15 期）、2019-10（4 期，停在 2020-01）
稳健性：R1 剔抢装月、R2 2010 起、R3 预测式 ITS
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np
from scipy import stats

HERE = Path(__file__).resolve().parent
TASK = HERE.parent
OUT = TASK / "outputs"


def ym_list(lo: str, hi: str) -> list[str]:
    y0, m0 = map(int, lo.split("-"))
    y1, m1 = map(int, hi.split("-"))
    out = []
    y, m = y0, m0
    while (y, m) <= (y1, m1):
        out.append(f"{y}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def load_share() -> dict:
    rows = list(csv.DictReader(open(OUT / "displacement_share_monthly.csv", encoding="utf-8-sig")))
    return {r["ym"]: float(r["share_le16"]) for r in rows if r.get("share_le16")}


def design(sample: list[str], post_lo: str | None, post_hi: str | None, with_post: bool):
    n = len(sample)
    cols = [np.ones(n)]
    names = ["const"]
    # 11 个月份哑变量（1 月为基准）
    months = [int(x.split("-")[1]) for x in sample]
    for m in range(2, 13):
        cols.append(np.array([1.0 if mm == m else 0.0 for mm in months]))
        names.append(f"m{m}")
    cols.append(np.arange(1, n + 1, dtype=float))
    names.append("trend")
    if with_post:
        post = np.array([1.0 if (post_lo <= x <= post_hi) else 0.0 for x in sample])
        k = np.zeros(n)
        cnt = 0
        for i, x in enumerate(sample):
            if post_lo <= x <= post_hi:
                cnt += 1
                k[i] = float(cnt)   # 窗口内 1..T，窗口外为 0
        cols += [post, post * k]
        names += ["post", "post_x_k"]
    return np.column_stack(cols), names


def ols_hac(y: np.ndarray, X: np.ndarray, lag: int = 6):
    XtX_inv = np.linalg.pinv(X.T @ X)
    b = XtX_inv @ X.T @ y
    e = y - X @ b
    n, k = X.shape
    S = np.zeros((k, k))
    for l in range(lag + 1):
        w = 1 - l / (lag + 1)
        if l == 0:
            Xe = X * e[:, None]
            G = Xe.T @ Xe
        else:
            A = (X[l:] * e[l:, None]).T @ (X[:-l] * e[:-l, None])
            G = A + A.T
        S += w * G
    V = XtX_inv @ S @ XtX_inv
    se = np.sqrt(np.diag(V))
    return b, se, e, XtX_inv, V


def fit(sample: list[str], y_all: dict, post_lo, post_hi, drop=(), lag=6):
    """主估计量 = 政策期内的**平均份额位移**（protocol §2 的定义）。

    规格含 level shift 与政策期内斜率变化；直接读 post 系数只在时间被中心化时
    才等于「政策起点处的跳变」，不是平均位移。平均位移 = β + δ·k̄，
    其中 k̄ 为窗口内 k 的均值（15 期窗口 k̄=8，4 期窗口 k̄=2.5）。
    该量是拟合值的线性组合，与参数化方式无关，故可跨口径比较。
    """
    s = [x for x in sample if x not in drop]
    y = np.array([y_all[x] for x in s])
    X, names = design(s, post_lo, post_hi, True)
    b, se, e, XtX_inv, V = ols_hac(y, X, lag)
    ip, ik = names.index("post"), names.index("post_x_k")
    ks = []
    for x in s:
        if post_lo <= x <= post_hi:
            ks.append(len(ks) + 1)
    kbar = float(np.mean(ks))
    c = np.zeros(len(b)); c[ip] = 1.0; c[ik] = kbar
    avg = float(c @ b)
    sd = float(np.sqrt(c @ V @ c))
    t = avg / sd
    p = 2 * (1 - stats.norm.cdf(abs(t)))
    ci = (avg - 1.96 * sd, avg + 1.96 * sd)
    return {"beta": avg, "se": sd, "t": t, "p": p, "ci": ci,
            "level": float(b[ip]), "slope": float(b[ik]), "kbar": float(kbar),
            "n": len(s), "cond": float(np.linalg.cond(X)),
            "sigma": float(np.sqrt(np.sum(e ** 2) / (len(s) - X.shape[1])))}


def forecast_its(sample: list[str], y_all: dict, est_lo, est_hi, fc_lo, fc_hi):
    """预测式 ITS：估计窗内拟合（月份哑变量 + 趋势），窗外外推，效应 = 实际-预测均值"""
    est = [x for x in sample if est_lo <= x <= est_hi]
    fc = [x for x in sample if fc_lo <= x <= fc_hi]
    y = np.array([y_all[x] for x in est])
    X, names = design(est, None, None, False)
    b, se, e, XtX_inv, _V = ols_hac(y, X, 6)
    sigma2 = float(np.sum(e ** 2) / (len(est) - X.shape[1]))
    # 外推：月份哑变量 + 趋势（t 从估计窗末尾继续）
    n_est = len(est)
    Xf = design(est + fc, None, None, False)[0][n_est:]
    pred = Xf @ b
    act = np.array([y_all[x] for x in fc])
    eff = act - pred
    # 均值的预测误差方差
    vp = np.array([sigma2 * (1 + x @ XtX_inv @ x) for x in Xf])
    var_mean = float(np.mean(vp) / len(fc) + np.var(eff, ddof=1) / len(fc) * 0)
    se_mean = float(np.sqrt(np.mean(vp) / len(fc)))
    return {"effect": float(np.mean(eff)), "se": se_mean,
            "z": float(np.mean(eff) / se_mean) if se_mean else None,
            "pred": pred.tolist(), "actual": act.tolist(), "ym": fc}


def main():
    y_all = load_share()
    SAMPLE = [x for x in ym_list("2007-01", "2018-12") if x in y_all]

    # 主规格
    main = fit(SAMPLE, y_all, "2015-10", "2016-12")

    # 安慰剂（硬条款）
    p2017 = fit([x for x in ym_list("2007-01", "2018-12") if x in y_all], y_all, "2017-10", "2018-12")
    p2019 = fit([x for x in ym_list("2007-01", "2020-01") if x in y_all], y_all, "2019-10", "2020-01")

    # 稳健性
    r1 = fit(SAMPLE, y_all, "2015-10", "2016-12", drop=("2015-12", "2016-12"))
    r2 = fit([x for x in ym_list("2010-01", "2018-12") if x in y_all], y_all, "2015-10", "2016-12")
    r3 = forecast_its([x for x in ym_list("2010-01", "2016-12") if x in y_all],
                      y_all, "2010-01", "2015-09", "2015-10", "2016-12")

    # F5 归因：2017 恢复 10% 后份额是否回落
    s2016 = np.mean([y_all[x] for x in ym_list("2016-01", "2016-12") if x in y_all])
    s2017 = np.mean([y_all[x] for x in ym_list("2017-01", "2017-12") if x in y_all])
    f5 = {"mean_2016": float(s2016), "mean_2017": float(s2017), "drop": float(s2017 - s2016),
          "pass": bool(s2017 - s2016 < 0)}

    res = {"main": main, "placebo_2017_10": p2017, "placebo_2019_10": p2019,
           "R1_drop_peak": r1, "R2_from_2010": r2, "R3_forecast_its": r3, "F5": f5,
           "sample": {"lo": SAMPLE[0], "hi": SAMPLE[-1], "n": len(SAMPLE)}}

    # 判定
    f1 = main["beta"] >= 2.0
    f2 = abs(p2017["t"]) < 2 and abs(p2019["t"]) < 2
    f3 = (main["ci"][0] > 0) and (abs(main["beta"]) / main["se"] >= 2)
    same_sign = all(np.sign(x["beta"] if "beta" in x else x["effect"]) == np.sign(main["beta"])
                    for x in (r1, r2, r3))
    within = all(0.5 <= abs(x["beta"] if "beta" in x else x["effect"]) / abs(main["beta"]) <= 1.5
                 for x in (r1, r2, r3))
    f4 = bool(same_sign and within)
    if not (f2 and f3 and f4):
        verdict = "no"
    elif f1 and f5["pass"]:
        verdict = "conditional（强）"
    elif f1:
        verdict = "conditional"
    else:
        verdict = "conditional（情景）"

    res["gates"] = {"F1_amplitude": bool(f1), "F2_placebo": bool(f2), "F3_precision": bool(f3),
                    "F4_robust": bool(f4), "F5_attribution": f5["pass"]}
    res["verdict"] = verdict

    (OUT / "A5b_estimates.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")

    with (OUT / "A5b_coefficients.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["spec", "effect_pp", "se", "t_or_z", "ci_lo", "ci_hi", "n"])
        for name, r in [("S1_main", main), ("placebo_2017-10", p2017), ("placebo_2019-10", p2019),
                        ("R1_drop_peak", r1), ("R2_from_2010", r2)]:
            w.writerow([name, round(r["beta"], 4), round(r["se"], 4), round(r["t"], 4),
                        round(r["ci"][0], 4), round(r["ci"][1], 4), r["n"]])
        w.writerow(["R3_forecast_its", round(r3["effect"], 4), round(r3["se"], 4),
                    round(r3["z"], 4), "", "", len(r3["ym"])])

    print(json.dumps({
        "main": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in main.items() if k != "ci"},
        "main_ci": [round(main["ci"][0], 4), round(main["ci"][1], 4)],
        "placebo_2017": round(p2017["beta"], 4), "placebo_2017_t": round(p2017["t"], 3),
        "placebo_2019": round(p2019["beta"], 4), "placebo_2019_t": round(p2019["t"], 3),
        "R1": round(r1["beta"], 4), "R2": round(r2["beta"], 4), "R3": round(r3["effect"], 4),
        "F5": f5, "gates": res["gates"], "verdict": verdict,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
