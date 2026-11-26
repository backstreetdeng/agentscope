# -*- coding: utf-8 -*-
"""
A5d: 2022-06 购置税减半 · 省×排量连续处理 DiD
只读 CSV，不连库、不写库。判据见 outputs/A5d_protocol.md（跑前冻结）。
"""
import json, warnings
import numpy as np
import pandas as pd
import statsmodels.formula.api as smf

warnings.filterwarnings("ignore")

BASE = r"E:\AI\data\envs\helloagent\myproject\forecast-engine\share-files\tasks\CHRONOS-012"
DATA = BASE + r"\data\displacement_2022_2026_long.csv"
OUT = BASE + r"\outputs"

LE20 = {"<=1.0L", "1.0-1.6L", "1.6-2.0L"}

# ---------- 1. load ----------
raw = pd.read_csv(DATA, encoding="utf-8-sig")
raw["ym"] = raw["ym"].astype(str)

def province_month_share(df, denom_powers):
    """返回 (province, ym) -> share<=2.0L(pp) 的长表；分母限定在 denom_powers 且 in_denom。"""
    d = df[df["in_denom"] == True].copy()
    if denom_powers is not None:
        d = d[d["power"].isin(denom_powers)].copy()
    d["le20"] = d["bin"].isin(LE20)
    tot = d.groupby(["province", "ym"])["sales"].sum().rename("denom")
    num = d[d["le20"]].groupby(["province", "ym"])["sales"].sum().rename("le20")
    m = pd.concat([tot, num], axis=1).fillna(0.0)
    m["share"] = np.where(m["denom"] > 0, 100.0 * m["le20"] / m["denom"], np.nan)
    m = m.reset_index()
    return m

def build_panel(share_long, months):
    p = share_long[share_long["ym"].isin(months)].copy()
    p = p.dropna(subset=["share"]).copy()
    # balanced check
    return p

def add_treat(p, pre_months):
    pre = p[p["ym"].isin(pre_months)]
    dose = pre.groupby("province")["share"].mean().rename("D_p")
    vol = pre.groupby("province")["denom"].mean().rename("pre_denom")
    d = pd.concat([dose, vol], axis=1).reset_index()
    d["T_p"] = 5.0 * d["D_p"] / 100.0          # pp 税率削减（省份平均）
    d["T_c"] = d["T_p"] - d["T_p"].mean()
    d["D_c"] = d["D_p"] - d["D_p"].mean()
    p = p.merge(d[["province", "D_p", "T_p", "T_c", "D_c", "pre_denom"]], on="province", how="left")
    return p, d

def cluster_fit(df, formula, prov_col="province"):
    m = smf.ols(formula, data=df).fit(cov_type="cluster", cov_kwds={"groups": df[prov_col]})
    return m

def coef_block(m, name):
    b = m.params[name]; se = m.bse[name]; t = m.tvalues[name]
    ci = m.conf_int().loc[name].tolist()
    return {"coef": float(b), "se": float(se), "t": float(t), "ci_lo": float(ci[0]), "ci_hi": float(ci[1])}

PRE = [f"2022-{mm:02d}" for mm in range(1, 6)]          # 2022-01..05
POST = [f"2022-{mm:02d}" for mm in range(6, 13)]        # 2022-06..12
M2022 = [f"2022-{mm:02d}" for mm in range(1, 13)]
RESTORE = [f"2023-{mm:02d}" for mm in range(1, 13)]

# ---------- 2. primary share (fuel-only) ----------
share_fuel = province_month_share(raw, {"ice", "hev"})
share_all = province_month_share(raw, None)

p_s1_raw = build_panel(share_fuel, M2022)
p_s1, dose_fuel = add_treat(p_s1_raw, PRE)
p_s1["Post"] = p_s1["ym"].isin(POST).astype(float)
p_s1["z"] = p_s1["T_c"] * p_s1["Post"]
p_s1["zD"] = p_s1["D_c"] * p_s1["Post"]

# balanced check
cnt = p_s1.groupby("province").size()
print("S1 n =", len(p_s1), " provinces =", p_s1.province.nunique(),
      " months =", p_s1.ym.nunique(), " min obs/prov =", int(cnt.min()))
print("D_p describe:\n", dose_fuel["D_p"].describe().round(3).to_string())
print("T_p (pp tax cut) std =", round(dose_fuel["T_p"].std(), 4),
      " range =", round(dose_fuel["T_p"].min(), 3), "-", round(dose_fuel["T_p"].max(), 3))

# ---------- 3. S1 main ----------
m_s1 = cluster_fit(p_s1, "share ~ C(province) + C(ym) + z")
s1_theta = coef_block(m_s1, "z")
# beta from separate fit on D_c x Post
m_s1b = cluster_fit(p_s1, "share ~ C(province) + C(ym) + zD")
s1_beta = coef_block(m_s1b, "zD")
s1_r2 = float(m_s1.rsquared)
theta = s1_theta["coef"]
implied_5pp = theta * 5.0
std_T = float(dose_fuel["T_p"].std())
implied_std = theta * std_T

print("\n=== S1 (fuel-only primary) ===")
print("theta (pp share / pp tax) =", round(theta, 4), " se =", round(s1_theta["se"], 4),
      " t =", round(s1_theta["t"], 3), " CI =", [round(s1_theta["ci_lo"], 4), round(s1_theta["ci_hi"], 4)])
print("beta (pp share / pp dose D) =", round(s1_beta["coef"], 4), " se =", round(s1_beta["se"], 4),
      " CI =", [round(s1_beta["ci_lo"], 4), round(s1_beta["ci_hi"], 4)])
print("implied 5pp effect (pp) =", round(implied_5pp, 3), " implied 1-std-dose effect =", round(implied_std, 4))
print("R2 =", round(s1_r2, 4))

# ---------- 4. reversal R: 2022-01..2023-12 ----------
M_ALL = M2022 + RESTORE
p_r_raw = build_panel(share_fuel, M_ALL)
p_r, _ = add_treat(p_r_raw, PRE)
p_r["cut"] = p_r["ym"].isin(POST).astype(float)
p_r["rest"] = p_r["ym"].isin(RESTORE).astype(float)
p_r["z_cut"] = p_r["T_c"] * p_r["cut"]
p_r["z_rest"] = p_r["T_c"] * p_r["rest"]
m_r = cluster_fit(p_r, "share ~ C(province) + C(ym) + z_cut + z_rest")
r_cut = coef_block(m_r, "z_cut")
r_rest = coef_block(m_r, "z_rest")
print("\n=== Reversal R (2022-01..2023-12) ===")
print("theta_cut =", round(r_cut["coef"], 4), " t =", round(r_cut["t"], 3), " CI =",
      [round(r_cut["ci_lo"], 4), round(r_cut["ci_hi"], 4)])
print("theta_rest =", round(r_rest["coef"], 4), " t =", round(r_rest["t"], 3), " CI =",
      [round(r_rest["ci_lo"], 4), round(r_rest["ci_hi"], 4)])
rev_pass = bool(r_rest["coef"] <= 0.5 * r_cut["coef"])

# ---------- 5. event study (diagnostic, no gate) ----------
es_months = [f"2022-{mm:02d}" for mm in range(1, 13)] + [f"2023-{mm:02d}" for mm in range(1, 13)]
ref = "2022-05"
p_es = p_r.copy()
inter_cols = []
for k in es_months:
    if k == ref:
        continue
    col = "es_" + k.replace("-", "")
    p_es[col] = p_es["T_c"] * (p_es["ym"] == k).astype(float)
    inter_cols.append(col)
formula_es = "share ~ C(province) + C(ym) + " + " + ".join(inter_cols)
m_es = cluster_fit(p_es, formula_es)
es_points = []
for k in es_months:
    if k == ref:
        es_points.append({"ym": k, "coef": 0.0, "se": 0.0, "ci_lo": 0.0, "ci_hi": 0.0, "ref": True})
        continue
    col = "es_" + k.replace("-", "")
    cb = coef_block(m_es, col)
    es_points.append({"ym": k, "coef": cb["coef"], "se": cb["se"],
                      "ci_lo": cb["ci_lo"], "ci_hi": cb["ci_hi"], "ref": False})
# pre leads joint F (2022-01..04)
pre_cols = ["es_" + k.replace("-", "") for k in ["2022-01", "2022-02", "2022-03", "2022-04"]]
ftest = m_es.f_test(" = 0, ".join(pre_cols) + " = 0")
pre_p = float(ftest.pvalue)
post_es = [x["coef"] for x in es_points if (not x["ref"]) and x["ym"].startswith("2022-") and int(x["ym"][-2:]) >= 6]
avg_post_es = float(np.mean(post_es)) if post_es else float("nan")
print("\n=== Event study (diagnostic) ===")
print("pre-lead joint F p =", round(pre_p, 4), " avg 2022H2 beta_k =", round(avg_post_es, 4))
for x in es_points:
    tag = "(ref)" if x["ref"] else f'{x["coef"]:+.3f} [{x["ci_lo"]:+.3f},{x["ci_hi"]:+.3f}]'
    print(f'  {x["ym"]}: {tag}')

# ---------- 6. robustness ----------
# R1: in_denom denominator
p_r1_raw = build_panel(share_all, M2022)
p_r1, dose_all = add_treat(p_r1_raw, PRE)
p_r1["Post"] = p_r1["ym"].isin(POST).astype(float)
p_r1["z"] = p_r1["T_c"] * p_r1["Post"]
m_r1 = cluster_fit(p_r1, "share ~ C(province) + C(ym) + z")
r1 = coef_block(m_r1, "z")

# R2: drop Beijing & Guangdong
p_r2 = p_s1[~p_s1["province"].isin(["北京", "广东"])].copy()
m_r2 = cluster_fit(p_r2, "share ~ C(province) + C(ym) + z")
r2 = coef_block(m_r2, "z")

# WLS diagnostic by pre volume (not a gate)
p_s1["w"] = p_s1["pre_denom"]
m_wls = smf.wls("share ~ C(province) + C(ym) + z", data=p_s1, weights=p_s1["w"]).fit(
    cov_type="cluster", cov_kwds={"groups": p_s1["province"]})
wls = coef_block(m_wls, "z")

print("\n=== Robustness ===")
print("R1 (in_denom denom): theta =", round(r1["coef"], 4), " t =", round(r1["t"], 3))
print("R2 (drop 北京/广东): theta =", round(r2["coef"], 4), " t =", round(r2["t"], 3))
print("WLS by volume (diagnostic): theta =", round(wls["coef"], 4), " t =", round(wls["t"], 3))

# ---------- 7. gates ----------
g1 = bool(theta > 0 and abs(s1_theta["t"]) >= 2)
g2 = bool((s1_theta["ci_lo"] > 0) or (s1_theta["ci_hi"] < 0)) and bool((s1_theta["ci_lo"] > 0))
g2_precision = bool(s1_theta["ci_lo"] > 0 or s1_theta["ci_hi"] < 0)
g3 = bool(abs(theta) >= 0.5)
g5 = bool(pre_p > 0.10)

if (g1 and g2_precision and g3 and rev_pass):
    verdict = "conditional"
elif (g1 and g2_precision and (not g3)):
    verdict = "conditional"
elif g1 and g2_precision:
    verdict = "conditional"
else:
    verdict = "no"

gates = {"G1_direction_signif": g1, "G2_precision_ci_excl0": g2_precision,
         "G3_magnitude_ge_0.5": g3, "G4_reversal": rev_pass, "G5_pretrend_p_gt_0.1": g5}

# ---------- 8. save ----------
dose_out = dose_fuel.copy()
dose_out = dose_out.sort_values("D_p", ascending=False)[["province", "D_p", "T_p", "pre_denom"]]
dose_out.to_csv(OUT + r"\A5d_province_dose.csv", index=False, encoding="utf-8-sig")

est = {
    "sample_s1": {"n": int(len(p_s1)), "provinces": int(p_s1.province.nunique()),
                  "months": int(p_s1.ym.nunique()), "start": "2022-01", "end": "2022-12"},
    "dose": {"D_mean": float(dose_fuel["D_p"].mean()), "D_std": float(dose_fuel["D_p"].std()),
             "D_min": float(dose_fuel["D_p"].min()), "D_max": float(dose_fuel["D_p"].max()),
             "T_mean": float(dose_fuel["T_p"].mean()), "T_std": float(dose_fuel["T_p"].std()),
             "T_min": float(dose_fuel["T_p"].min()), "T_max": float(dose_fuel["T_p"].max())},
    "s1": {**s1_theta, "r2": s1_r2, "beta_per_dose": s1_beta,
           "implied_5pp": float(implied_5pp), "implied_1std_dose": float(implied_std)},
    "reversal": {"theta_cut": r_cut, "theta_rest": r_rest, "pass": rev_pass,
                 "sample": "2022-01..2023-12"},
    "event_study": {"points": es_points, "pre_joint_F_p": pre_p, "avg_2022H2": avg_post_es},
    "robustness": {"R1_in_denom": r1, "R2_drop_bj_gd": r2, "WLS_by_volume_diagnostic": wls},
    "gates": gates,
    "verdict": verdict,
}
with open(OUT + r"\A5d_estimates.json", "w", encoding="utf-8") as f:
    json.dump(est, f, ensure_ascii=False, indent=2)

print("\n=== GATES ===")
for k, v in gates.items():
    print(f"  {k}: {v}")
print("VERDICT:", verdict)
print("saved A5d_estimates.json / A5d_province_dose.csv")
