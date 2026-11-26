# -*- coding: utf-8 -*-
"""CHRONOS-014 数据剖面：含车型系别的月度零售销量表。只读。"""
import warnings
import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")
SRC = (r"C:\Users\legio\WorkBuddy\2026-11-19-11-07-28\catarc-sales"
       r"\月度零售销量数据_2022-01至2026-10_含车型系别.csv")

df = pd.read_csv(SRC, encoding="utf-8-sig")
df.columns = [c.strip() for c in df.columns]
print("shape:", df.shape)
print("columns:", list(df.columns))
print("\ndtypes:\n", df.dtypes)
print("\nnull per col:\n", df.isna().sum())
bad = df[df["使用省份"].isna() | df["车型系别"].isna() | df["新能源类型"].isna()]
if len(bad):
    print("\n== 关键字段缺失行（拟剔除）==")
    print(bad.to_string())
df = df.dropna(subset=["使用省份", "车型系别", "新能源类型"]).copy()

df["年月"] = df["年月"].astype(str).str.strip()
df["使用省份"] = df["使用省份"].astype(str).str.strip()
df["车型系别"] = df["车型系别"].astype(str).str.strip()
df["新能源类型"] = df["新能源类型"].astype(str).str.strip()
df["进口国产"] = df["进口国产"].astype(str).str.strip()
df["是否增程式"] = df["是否增程式"].fillna("").astype(str).str.strip()
df["数量"] = pd.to_numeric(df["数量"], errors="coerce")

months = sorted(df["年月"].unique())
provs = sorted(df["使用省份"].unique())
print("\nmonths: n=%d  %s .. %s" % (len(months), months[0], months[-1]))
# 期望 58 个月
exp = pd.period_range("2022-01", "2026-10", freq="M").strftime("%Y-%m")
missing = [m for m in list(exp) if m not in set(months)]
print("missing months vs 2022-01..2026-10:", missing)
print("provinces: n=%d" % len(provs))
print(provs)

print("\n== 车型系别 取值 ==")
g = df.groupby("车型系别").agg(rows=("数量", "size"), qty=("数量", "sum"))
g["qty_share_%"] = 100 * g["qty"] / g["qty"].sum()
g = g.sort_values("qty", ascending=False)
print(g.to_string())

print("\n== 新能源类型 ==")
print(df.groupby("新能源类型").agg(rows=("数量", "size"), qty=("数量", "sum")).to_string())
print("\n== 进口国产 ==")
print(df.groupby("进口国产").agg(rows=("数量", "size"), qty=("数量", "sum")).to_string())
print("\n== 是否增程式 ==")
print(df.groupby("是否增程式").agg(rows=("数量", "size"), qty=("数量", "sum")).to_string())

print("\n== 重复行（全字段）==", int(df.duplicated().sum()))
print("== 覆盖：省×月 组合数 ==", df.groupby(["使用省份", "年月"]).ngroups, "期望", len(provs) * len(months))

# 每省月份数
pm = df.groupby("使用省份")["年月"].nunique()
print("\n每省月份数分布:", pm.value_counts().to_dict())
short = pm[pm < len(months)]
if len(short):
    print("月份不全的省:\n", short.to_string())

# 月度全国合计
mt = df.groupby("年月")["数量"].sum()
print("\n全国月度合计（万辆）前/后若干:")
print((mt / 1e4).round(2).to_string())

# 省×月×系别 合计 & 份额分母校验
cell = df.groupby(["使用省份", "年月", "车型系别"])["数量"].sum().reset_index()
tot = cell.groupby(["使用省份", "年月"])["数量"].sum()
print("\n省×月 组数:", len(tot), " 组均系别数:", round(cell.groupby(['使用省份','年月']).size().mean(), 3))
print("最小单元格销量:", cell["数量"].min(), " 负值行:", int((df["数量"] < 0).sum()))
