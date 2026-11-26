# -*- coding: utf-8 -*-
"""
把「月度排量销量数据_全量.csv」（2022-01~2026-10）物化为独立序列。
只落 CSV，不建库、不拼中汽协旧表、不改已有产物。

五处修正（用户定）：
  1. 删「合计」行
  2. 4.0-5.0L + 5.0-6.0L → 「4.0升以上」
  3. 用 是否增程式 从插混拆出增程
  4. 纯电（排量段=0）剔出份额分母
  5. 增程有真实排量段，保留并计入分母

输出：
  data/displacement_2022_2026_long.csv       长表（稀疏，仅非零行）
  outputs/displacement_2022_2026_national.csv 月度全国合计与份额
  outputs/displacement_2022_2026_bins.csv     月度排量结构（含分母）
"""
import os
import numpy as np
import pandas as pd

SRC = r"c:\Users\legio\.trae-cn\attachments\f03f15de-a28f-4491-bfb5-44acfd055585_0383e74c-d2b2-4644-b918-9d6487896ed9_月度排量销量数据_全量.csv"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTD = os.path.join(ROOT, "data")
OUTO = os.path.join(ROOT, "outputs")

BIN_CANON = {
    "0": None,                      # 纯电：无排量，剔出分母
    "1.0L以下": "<=1.0L",
    "1.0-1.6L": "1.0-1.6L",
    "1.6-2.0L": "1.6-2.0L",
    "2.0-2.5L": "2.0-2.5L",
    "2.5-3.0L": "2.5-3.0L",
    "3.0-4.0L": "3.0-4.0L",
    "4.0-5.0L": ">=4.0L",
    "5.0-6.0L": ">=4.0L",
}


def load():
    d = pd.read_csv(SRC, encoding="utf-8-sig")
    raw = len(d)
    d = d[d["年月"].astype(str).str.match(r"^\d{4}-\d{2}$")].copy()
    d = d.rename(columns={"年月": "ym", "使用省份": "province", "新能源类型": "power_raw",
                          "是否增程式": "erev_flag", "排量段": "bin_raw", "数量": "sales"})
    d["bin_raw"] = d["bin_raw"].astype(str)
    d["sales"] = pd.to_numeric(d["sales"], errors="coerce").fillna(0).astype(int)

    def pw(r):
        if r["power_raw"] == "纯电动":
            return "bev"
        if r["power_raw"] == "插电式混合动力":
            return "erev" if r["erev_flag"] == "是" else "phev"
        if r["power_raw"] == "常规混合动力":
            return "hev"
        if r["power_raw"] == "传统燃料":
            return "ice"
        return "other"

    d["power"] = d.apply(pw, axis=1)
    d["bin"] = d["bin_raw"].map(BIN_CANON).fillna("无排量(纯电)")
    # 一致性断言
    assert (d.loc[d.power == "bev", "bin"] == "无排量(纯电)").all()
    assert (d.loc[d.bin == "无排量(纯电)", "power"] == "bev").all()
    d["in_denom"] = d["bin"] != "无排量(纯电)"
    return d, raw


def main():
    d, raw = load()
    print(f"源行数 {raw} → 明细 {len(d)}（剔除合计行 {raw - len(d)}）")
    print("月份", d.ym.nunique(), d.ym.min(), d.ym.max(), "省份", d.province.nunique())
    print("重复键", d.duplicated(["ym", "province", "power", "bin"]).sum())
    print("类别分布\n", d.groupby("power")["sales"].agg(["sum", "count"]).to_string())
    print("排量段分布\n", d.groupby("bin")["sales"].agg(["sum", "count"]).to_string())

    long = d[["ym", "province", "power", "erev_flag", "bin", "sales", "in_denom"]].copy()
    long = long.sort_values(["ym", "province", "power", "bin"]).reset_index(drop=True)
    long.to_csv(os.path.join(OUTD, "displacement_2022_2026_long.csv"), index=False, encoding="utf-8-sig")

    # 全国排量结构（分母 = 有排量合计）
    bins = d[d.in_denom].pivot_table(index="ym", columns="bin", values="sales",
                                     aggfunc="sum", fill_value=0)
    order = ["<=1.0L", "1.0-1.6L", "1.6-2.0L", "2.0-2.5L", "2.5-3.0L", "3.0-4.0L", ">=4.0L"]
    bins = bins.reindex(columns=order, fill_value=0)
    bins["disp_total"] = bins.sum(axis=1)
    bins["bev_no_disp"] = d[~d.in_denom].groupby("ym")["sales"].sum().reindex(bins.index).fillna(0).astype(int)
    bins["total_all"] = bins["disp_total"] + bins["bev_no_disp"]
    for c in order:
        bins[f"share_{c}"] = bins[c] / bins["disp_total"] * 100
    bins["le16"] = bins["<=1.0L"] + bins["1.0-1.6L"]
    bins["share_le16"] = bins["le16"] / bins["disp_total"] * 100
    bins.to_csv(os.path.join(OUTO, "displacement_2022_2026_bins.csv"), encoding="utf-8-sig")

    pw = d.pivot_table(index="ym", columns="power", values="sales", aggfunc="sum", fill_value=0)
    nat = pd.DataFrame({
        "disp_total": bins["disp_total"],
        "le16": bins["le16"],
        "share_le16": bins["share_le16"].round(4),
        "bev": pw["bev"], "phev": pw["phev"], "erev": pw["erev"],
        "hev": pw["hev"], "ice": pw["ice"],
        "total_all": bins["total_all"],
    })
    nat.index.name = "ym"
    nat.to_csv(os.path.join(OUTO, "displacement_2022_2026_national.csv"), encoding="utf-8-sig")

    print("\n=== 月度序列 ===")
    print(nat[["disp_total", "share_le16", "total_all"]].head(3).to_string())
    print(nat[["disp_total", "share_le16", "total_all"]].tail(3).to_string())
    print(f"\n份额 2022-01~2026-10: min {nat.share_le16.min():.2f} max {nat.share_le16.max():.2f} mean {nat.share_le16.mean():.2f}")
    print("年度均值:", " ".join(f"{y}:{v:.2f}" for y, v in nat.share_le16.groupby(nat.index.str[:4]).mean().items()))

    # ---------- 对账：库内五类表 ----------
    engine = os.path.dirname(os.path.dirname(os.path.dirname(ROOT)))  # tasks/CHRONOS-012 → forecast-engine
    five = pd.read_csv(os.path.join(engine, "data", "province_monthly_five_class.csv"))
    rows = []
    for ym in ["2022-01", "2022-02"]:
        a = d[d.ym == ym].groupby(["province", "power"])["sales"].sum().unstack(fill_value=0)
        b = five[five.ym == ym].set_index("province")
        for k in ["ice", "bev", "hev", "phev", "erev"]:
            x, y = a[k].sum() if k in a else 0, b[k].sum()
            rows.append(dict(ym=ym, kind=k, new=x, lib=y, diff=x - y, rel_pct=(x - y) / y * 100))
    rec = pd.DataFrame(rows)
    print("\n=== 与库内五类表对账 ===")
    print(rec.round(2).to_string(index=False))


if __name__ == "__main__":
    main()
