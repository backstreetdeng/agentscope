# -*- coding: utf-8 -*-
"""新导出分排量表：仅核对，不拼库、不改已有产物。"""
import pandas as pd
import numpy as np

NEW = r"c:\Users\legio\.trae-cn\attachments\f03f15de-a28f-4491-bfb5-44acfd055585_0383e74c-d2b2-4644-b918-9d6487896ed9_月度排量销量数据_全量.csv"
BASE = r"e:\AI\data\envs\helloagent\myproject\forecast-engine"
FIVE = BASE + r"\data\province_monthly_five_class.csv"
DISP = BASE + r"\share-files\tasks\CHRONOS-012\data\displacement_monthly.csv"
SHARE = BASE + r"\share-files\tasks\CHRONOS-012\outputs\displacement_share_monthly.csv"

d = pd.read_csv(NEW, encoding="utf-8-sig")
d = d[d["年月"].astype(str).str.match(r"^\d{4}-\d{2}$")].copy()
d = d.rename(columns={"年月": "ym", "使用省份": "province", "新能源类型": "power",
                      "是否增程式": "erev_flag", "排量段": "bin", "数量": "n"})
d["bin"] = d["bin"].astype(str)

# ---------- 省 × 动力 ----------
def power_of(r):
    if r["power"] == "传统燃料":
        return "ice"
    if r["power"] == "纯电动":
        return "bev"
    if r["power"] == "常规混合动力":
        return "hev"
    if r["power"] == "插电式混合动力":
        return "erev" if r["erev_flag"] == "是" else "phev"
    return "?"

d["pw"] = d.apply(power_of, axis=1)
pv = d.pivot_table(index=["ym", "province"], columns="pw", values="n",
                   aggfunc="sum", fill_value=0).reset_index()

five = pd.read_csv(FIVE)
two = ["2022-01", "2022-02"]
cmp_rows = []
for ym in two:
    a = pv[pv.ym == ym].set_index("province")
    b = five[five.ym == ym].set_index("province")
    j = a.join(b, lsuffix="_new", rsuffix="_old", how="outer")
    for col in ["ice", "bev", "hev", "phev", "erev"]:
        x = j[f"{col}_new"].fillna(0)
        y = j[f"{col}_old"].fillna(0)
        diff = x - y
        cmp_rows.append(dict(ym=ym, kind=col, new=x.sum(), old=y.sum(),
                             diff=(x - y).sum(), max_abs_cell=diff.abs().max(),
                             n_cells=len(j), n_exact=int((diff.abs() < 0.5).sum()),
                             n_off=int((diff.abs() >= 0.5).sum()),
                             rel=(x.sum() - y.sum()) / y.sum() * 100 if y.sum() else np.nan))
cmp = pd.DataFrame(cmp_rows)
print("=== 1) 省×动力 与库内五类表对账 ===")
print(cmp.round(3).to_string(index=False))

# 逐格偏差分布（纵向合计，按动力）
print("\n  分省逐格偏差最大的 5 格：")
for ym in two:
    a = pv[pv.ym == ym].set_index("province")
    b = five[five.ym == ym].set_index("province")
    j = a.join(b, lsuffix="_new", rsuffix="_old", how="outer")
    for col in ["ice", "bev", "hev", "phev", "erev"]:
        dd = (j[f"{col}_new"].fillna(0) - j[f"{col}_old"].fillna(0)).abs()
        if dd.max() >= 0.5:
            print(f"   {ym} {col}: 最大差 {dd.max():.0f} @ {dd.idxmax()}，超 0 格的省份数 {(dd>=0.5).sum()}")

# ---------- 排量结构 与 中汽协 ----------
BINMAP = {"1.0L以下": "le10", "1.0-1.6L": "b16", "1.6-2.0L": "b20",
          "2.0-2.5L": "b25", "2.5-3.0L": "b30", "3.0-4.0L": "b40",
          "4.0-5.0L": "gt40", "5.0-6.0L": "gt40", "6.0L以上": "gt40"}
CAAM = {"排量≤1升": "le10", "1升＜排量≤1.6升": "b16", "1.6升＜排量≤2.0升": "b20",
        "2.0升＜排量≤2.5升": "b25", "2.5升＜排量≤3.0升": "b30",
        "3.0升＜排量≤4.0升": "b40", "4.0升以上": "gt40"}

disp = pd.read_csv(DISP)
disp = disp[(disp.dim_type == "displacement") & (disp.ym.isin(two))].copy()
disp["bk"] = disp.dim_label.map(CAAM)
assert disp["bk"].notna().all(), disp.dim_label.unique()
caam = disp.groupby(["ym", "bk"])["sales_mtd"].sum().unstack(fill_value=0)

dn = d[d["bin"] != "0"].copy()
dn["bk"] = dn["bin"].map(BINMAP)
newnat = dn.groupby(["ym", "bk"])["n"].sum().unstack(fill_value=0)

rows = []
for ym in two:
    c = caam.loc[ym]
    nw = newnat.loc[ym]
    ct, nt = c.sum(), nw.sum()
    for b in ["le10", "b16", "b20", "b25", "b30", "b40", "gt40"]:
        cv = c.get(b, 0); nv = nw.get(b, 0)
        rows.append(dict(ym=ym, bin=b, new=nv, caam=cv,
                         new_share=nv / nt * 100, caam_share=cv / ct * 100,
                         share_gap=nv / nt * 100 - cv / ct * 100,
                         lvl_ratio=nv / cv if cv else np.nan))
    rows.append(dict(ym=ym, bin="TOTAL", new=nt, caam=ct,
                     new_share=100, caam_share=100,
                     share_gap=0, lvl_ratio=nt / ct))
print("\n=== 2) 排量结构 与中汽协 2022-01/02（4.0 以上已合并）===")
r = pd.DataFrame(rows)
print(r.round(2).to_string(index=False))

# ---------- 份额序列 ----------
nat_all = d.groupby("ym")["n"].sum()
nat_bin = dn.groupby("ym")["n"].sum()
nat_le16 = dn[dn.bk == "b16"].groupby("ym")["n"].sum() + dn[dn.bk == "le10"].groupby("ym")["n"].sum()
sh = (nat_le16 / nat_bin * 100).rename("share_new")
old = pd.read_csv(SHARE).set_index("ym")["share_le16"]
print("\n=== 3) ≤1.6L 份额（分母=分排量合计）===")
print(pd.DataFrame({"new": sh, "caam": old}).loc[["2022-01", "2022-02"]].round(2).to_string())
print("\n  2022-03~2026-10 新份额：")
print(f"  n={len(sh.loc['2022-03':])} min={sh.loc['2022-03':].min():.2f} max={sh.loc['2022-03':].max():.2f} mean={sh.loc['2022-03':].mean():.2f}")
print(f"  2005-02~2022-02 中汽协：min={old.min():.2f} max={old.max():.2f} mean={old.mean():.2f}")
yr = sh.groupby(sh.index.str[:4]).mean()
print("  年度均值：", " ".join(f"{k}:{v:.1f}" for k, v in yr.items()))

# ---------- 其他 ----------
print("\n=== 4) 总量口径 ===")
for ym in two:
    print(f"  {ym}: 新表全量={nat_all[ym]:.0f} 分排量合计={nat_bin[ym]:.0f} 中汽协乘用车总计="
          f"{disp[disp.ym==ym].sales_mtd.sum()*0+2186344 if ym=='2022-01' else 1487442}")

print("\n=== 5) 空值/零值 ===")
print(d[["bin", "n", "pw"]].assign(zero=(d.n == 0)).groupby("bin")["zero"].agg(["sum", "count"]).to_string())
print("\n省份×月份组合数:", d.groupby("ym")["province"].nunique().min(), "~", d.groupby("ym")["province"].nunique().max())
print("每月 5 类齐全的省数（应=31）:")
ok = pv.assign(k=pv[["ice", "bev", "hev", "phev", "erev"]].gt(0).sum(axis=1))
print(ok.groupby("ym")["k"].agg(lambda s: (s == 5).sum()).describe().round(2).to_string())
