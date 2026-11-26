# -*- coding: utf-8 -*-
"""
A5e: 2022-06 购置税减半 · 省内分档处理组/对照组 DiD
只读 CSV，不连库、不写库。判据见 outputs/A5e_protocol.md（跑前冻结）。
>2.0L 是替代边际，不是未处理对照；识别的是份额再配置。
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
GT20 = {"2.0-2.5L", "2.5-3.0L", "3.0-4.0L", ">=4.0L"}

def cb(m, name):
    ci = m.conf_int().loc[name].tolist()
    return {"coef": float(m.params[name]), "se": float(m.bse[name]), "t": float(m.tvalues[name]),
            "ci_lo": float(ci[0]), "ci_hi": float(ci[1])}

def theta_from_beta(beta, se_beta, r0):
    """β = Δ ln(le/gt). 返回 θ(pp/pp), CI, Δs(pp), s0."""
    s0 = r0 / (1 + r0)
    r1 = r0 * np.exp(beta)
    s1 = r1 / (1 + r1)
    ds = 100 * (s1 - s0)
    theta = ds / 5.0
    dtheta = 20 * s1 * (1 - s1)          # dθ/dβ
    return {"beta": beta, "s0": float(s0), "s1": float(s1), "delta_s_pp": float(ds),
            "theta": float(theta), "theta_se": float(abs(dtheta) * se_beta),
            "theta_ci_lo": float(theta - 1.96 * abs(dtheta) * se_beta),
            "theta_ci_hi": float(theta + 1.96 * abs(dtheta) * se_beta)}

# ---------- load ----------
raw = pd.read_csv(DATA, encoding="utf-8-sig"); raw["ym"] = raw["ym"].astype(str)
d = raw[(raw["power"].isin(["ice", "hev"])) & (raw["in_denom"] == True)].copy()

# province-month aggregate: le (<=2.0L) vs gt (>2.0L)
d["grp"] = np.where(d["bin"].isin(LE20), "le", np.where(d["bin"].isin(GT20), "gt", None))
d = d[d["grp"].notna()].copy()
agg = d.pivot_table(index=["province", "ym"], columns="grp", values="sales", aggfunc="sum").reset_index()
agg["total"] = agg["le"] + agg["gt"]
agg["share_le"] = 100 * agg["le"] / agg["total"]
agg["y"] = np.log(agg["le"]) - np.log(agg["gt"])     # >0 everywhere (checked)
agg["mo"] = agg["ym"].str[-2:].astype(int)

PRE = [f"2022-{m:02d}" for m in range(1, 6)]
POST = [f"2022-{m:02d}" for m in range(6, 13)]
REST = [f"2023-{m:02d}" for m in range(1, 13)]
agg["Post"] = agg["ym"].isin(POST).astype(float)
agg["Post_cut"] = agg["ym"].isin(POST).astype(float)
agg["Post_rest"] = agg["ym"].isin(REST).astype(float)

# r0 from pre geometric ratio
pre = agg[(agg["ym"] >= "2022-01") & (agg["ym"] <= "2022-05")]
r0 = float(np.exp(pre["y"].mean()))
print("pre n=", len(pre), " r0=", round(r0, 3), " s0=", round(r0/(1+r0), 4))
print("raw pre share_le (pooled)=", round(100*pre["le"].sum()/pre["total"].sum(), 3))

# ---------- S_E1: 12-month ratio DiD ----------
s1 = agg[agg["ym"].isin(PRE + POST)].copy()
m1 = smf.ols("y ~ C(province) + Post", data=s1).fit(
    cov_type="cluster", cov_kwds={"groups": s1["province"]})
b1 = cb(m1, "Post")
th1 = theta_from_beta(b1["coef"], b1["se"], r0)
print("\n=== S_E1 (12m, no seasonality control) ===")
print("beta =", round(b1["coef"], 4), " t =", round(b1["t"], 3), " CI =", [round(b1["ci_lo"], 4), round(b1["ci_hi"], 4)])
print("theta =", round(th1["theta"], 4), " se =", round(th1["theta_se"], 4),
      " CI =", [round(th1["theta_ci_lo"], 4), round(th1["theta_ci_hi"], 4)], " dS_pp =", round(th1["delta_s_pp"], 3))

# ---------- S_R: 24-month with month-of-year FE + cut/restore ----------
sr = agg[agg["ym"].isin(PRE + POST + REST)].copy()
mR = smf.ols("y ~ C(province) + C(mo) + Post_cut + Post_rest", data=sr).fit(
    cov_type="cluster", cov_kwds={"groups": sr["province"]})
bc = cb(mR, "Post_cut"); br = cb(mR, "Post_rest")
thc = theta_from_beta(bc["coef"], bc["se"], r0)
thr = theta_from_beta(br["coef"], br["se"], r0)
print("\n=== S_R (24m, mo-of-year FE) ===")
print("beta_cut =", round(bc["coef"], 4), " t =", round(bc["t"], 3),
      " theta_cut =", round(thc["theta"], 4))
print("beta_rest=", round(br["coef"], 4), " t =", round(br["t"], 3),
      " theta_rest=", round(thr["theta"], 4))
rev_pass = bool(thc["theta"] > 0 and thr["theta"] <= 0.5 * thc["theta"])

# ---------- pre-trend (2022H1 only) ----------
p1 = agg[agg["ym"].isin(PRE)].copy()
p1["m_idx"] = p1["mo"]
mt = smf.ols("y ~ C(province) + m_idx", data=p1).fit(cov_type="cluster", cov_kwds={"groups": p1["province"]})
trend_t = float(mt.tvalues["m_idx"]); trend_p = float(mt.pvalues["m_idx"])
print("\npre-trend (2022H1) slope t =", round(trend_t, 3), " p =", round(trend_p, 4))

# ---------- S_E2: 4-bin heterogeneity via province-level log ratios (avoids FE rank issue) ----------
def bgroup(b):
    if b in ("<=1.0L", "1.0-1.6L"): return "le16"
    if b == "1.6-2.0L": return "b16_20"
    if b == "2.0-2.5L": return "b20_25"
    return "gt25"
d4 = d.copy(); d4["bg"] = d4["bin"].map(bgroup)
agg4 = d4.groupby(["province", "ym", "bg"])["sales"].sum().reset_index()
agg4 = agg4[agg4["ym"].isin(PRE + POST)].copy()
agg4["lg"] = np.log(agg4["sales"] + 1)
wide = agg4.pivot_table(index=["province", "ym"], columns="bg", values="lg").reset_index()
wide["Post"] = wide["ym"].isin(POST).astype(float)
het = {}
pairs = {"b16_20_vs_le16": ("b16_20", "le16"), "b20_25_vs_le16": ("b20_25", "le16"),
         "gt25_vs_le16": ("gt25", "le16"), "b20_25_vs_b16_20": ("b20_25", "b16_20")}
print("\n=== S_E2 (4-bin heterogeneity, province-level log ratios) ===")
for name, (a, b) in pairs.items():
    tmp = wide.dropna(subset=[a, b]).copy()
    tmp["yrel"] = tmp[a] - tmp[b]
    mm = smf.ols("yrel ~ C(province) + Post", data=tmp).fit(
        cov_type="cluster", cov_kwds={"groups": tmp["province"]})
    het[name] = cb(mm, "Post")
    c = het[name]
    print(f"  {name}: {c['coef']:+.4f} (t={c['t']:.2f}) CI [{c['ci_lo']:+.4f},{c['ci_hi']:+.4f}]")

# raw aggregate shares pre/post (pooled + province-mean delta)
def raw_share(df, months):
    x = df[df["ym"].isin(months)]
    tot = x.groupby("bg")["sales"].sum()
    return (100 * tot / tot.sum()).round(3)
rs_pre = raw_share(agg4, PRE); rs_post = raw_share(agg4, POST)
print("\nraw group share pre:\n", rs_pre.to_string())
print("raw group share post:\n", rs_post.to_string())
# aggregate ≤2.0L share: pooled pre/post + province-level mean delta
d4["le20_sales"] = np.where(d4["bg"].isin(["le16", "b16_20"]), d4["sales"], 0)
gm = d4.groupby(["province", "ym"]).agg(le=("le20_sales", "sum"), tot=("sales", "sum")).reset_index()
gm["s"] = 100 * gm["le"] / gm["tot"]
pre_s = gm[gm["ym"].isin(PRE)].groupby("province")["s"].mean()
post_s = gm[gm["ym"].isin(POST)].groupby("province")["s"].mean()
ds_prov = (post_s - pre_s)
print("aggregate <=2.0L share: pooled pre={:.3f} post={:.3f}; province-mean Delta={:.3f}pp (sd {:.3f})".format(
    100 * gm[gm.ym.isin(PRE)]["le"].sum() / gm[gm.ym.isin(PRE)]["tot"].sum(),
    100 * gm[gm.ym.isin(POST)]["le"].sum() / gm[gm.ym.isin(POST)]["tot"].sum(),
    ds_prov.mean(), ds_prov.std()))

# ---------- S_E2b: 24m seasonality-controlled heterogeneity (key robustness) ----------
agg4_24 = d4[d4["ym"].isin(PRE + POST + REST)].groupby(["province", "ym", "bg"])["sales"].sum().reset_index()
agg4_24["lg"] = np.log(agg4_24["sales"] + 1)
w24 = agg4_24.pivot_table(index=["province", "ym"], columns="bg", values="lg").reset_index()
w24["mo"] = w24["ym"].str[-2:].astype(int)
w24["Post_cut"] = w24["ym"].isin(POST).astype(float)
w24["Post_rest"] = w24["ym"].isin(REST).astype(float)
het24 = {}
print("\n=== S_E2b (4-bin, 24m, mo-of-year FE) post_cut coefficients ===")
for name, (a, b) in pairs.items():
    tmp = w24.dropna(subset=[a, b]).copy()
    tmp["yrel"] = tmp[a] - tmp[b]
    mm = smf.ols("yrel ~ C(province) + C(mo) + Post_cut + Post_rest", data=tmp).fit(
        cov_type="cluster", cov_kwds={"groups": tmp["province"]})
    het24[name] = cb(mm, "Post_cut")
    c = het24[name]
    print(f"  {name}: {c['coef']:+.4f} (t={c['t']:.2f}) CI [{c['ci_lo']:+.4f},{c['ci_hi']:+.4f}]")

# ---------- gates ----------
g1 = bool(th1["theta"] > 0 and abs(b1["t"]) >= 2)
g2 = bool((th1["theta_ci_lo"] > 0) or (th1["theta_ci_hi"] < 0))
g3 = bool(abs(th1["theta"]) >= 0.5)
g4 = rev_pass
g5 = bool(trend_p > 0.10)
if g1 and g2 and g3 and g4:
    verdict = "conditional"
elif g1 and g2:
    verdict = "conditional"
else:
    verdict = "no"
gates = {"G1_direction_signif": g1, "G2_precision_ci_excl0": g2, "G3_magnitude_ge_0.5": g3,
         "G4_reversal": g4, "G5_pretrend_p_gt_0.1": g5}

# ---------- save ----------
agg4.groupby("bg")["sales"].sum().to_csv(OUT + r"\A5e_bin_groups.csv", encoding="utf-8-sig", header=["sales_total"])
est = {
    "r0": r0, "s0": th1["s0"],
    "s1_12m": {**b1, **th1},
    "sR_24m": {"cut": {**bc, **thc}, "rest": {**br, **thr}, "reversal_pass": rev_pass},
    "pretrend_2022H1": {"slope_t": trend_t, "p": trend_p},
    "heterogeneity_4bin": het,
    "heterogeneity_4bin_24m_seasonality_adj": het24,
    "raw_share_pre": rs_pre.to_dict(),
    "raw_share_post": rs_post.to_dict(),
    "agg_le20_share_pre": float(rs_pre.get("le16", 0) + rs_pre.get("b16_20", 0)),
    "agg_le20_share_post": float(rs_post.get("le16", 0) + rs_post.get("b16_20", 0)),
    "prov_mean_delta_le20_pp": float(ds_prov.mean()),
    "gates": gates, "verdict": verdict,
}
with open(OUT + r"\A5e_estimates.json", "w", encoding="utf-8") as f:
    json.dump(est, f, ensure_ascii=False, indent=2)
print("\n=== GATES ===")
for k, v in gates.items(): print(f"  {k}: {v}")
print("VERDICT:", verdict)
print("saved A5e_estimates.json / A5e_bin_groups.csv")
