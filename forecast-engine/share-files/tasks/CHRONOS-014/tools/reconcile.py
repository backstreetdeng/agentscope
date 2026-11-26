# -*- coding: utf-8 -*-
"""CHRONOS-014 对账：本表省×月系别合计 vs 库里五类总量（forecast_province_powertrain_monthly）。只读。"""
import warnings
import numpy as np
import pandas as pd
import psycopg2

warnings.filterwarnings("ignore")
SRC = (r"C:\Users\legio\WorkBuddy\2026-11-19-11-07-28\catarc-sales"
       r"\月度零售销量数据_2022-01至2026-10_含车型系别.csv")
ENV = r"E:\AI\data\envs\helloagent\myproject\.env"
OUT = (r"E:\AI\data\envs\helloagent\myproject\forecast-engine\share-files\tasks"
       r"\CHRONOS-014\outputs")
TABLE = "public.forecast_province_powertrain_monthly"
CATS = ["ice", "bev", "phev", "hev", "erev"]


def connect():
    env = {}
    for line in open(ENV, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    conn = psycopg2.connect(host="192.168.3.146", port=5432, dbname="vectordb",
                            user=env["USER_INSIGHT_LOADER_USER"],
                            password=env["USER_INSIGHT_LOADER_PASSWORD"],
                            connect_timeout=10, application_name="chronos014-reconcile")
    conn.set_session(readonly=True, autocommit=True)
    return conn


def load_db(conn):
    sql = """
      select to_char(ym,'YYYY-MM') as ym, province,
             powertrain_code as pt, is_erev, sum(quantity)::bigint as qty
      from %s group by 1,2,3,4
    """ % TABLE
    df = pd.read_sql(sql, conn)
    base = df[df["pt"] != "erev"].copy()
    erev = df[df["is_erev"] == "是"].copy()
    erev["pt"] = "erev"
    allrows = pd.concat([base, erev], ignore_index=True)
    out = allrows.groupby(["ym", "province", "pt"], as_index=False)["qty"].sum()
    erev_qty = out[out["pt"] == "erev"][["ym", "province", "qty"]].rename(columns={"qty": "erev_qty"})
    out = out.merge(erev_qty, on=["ym", "province"], how="left")
    out.loc[out["pt"] == "phev", "qty"] = (out.loc[out["pt"] == "phev", "qty"]
                                           - out.loc[out["pt"] == "phev", "erev_qty"].fillna(0))
    tot5 = out.groupby(["ym", "province"], as_index=False)["qty"].sum().rename(columns={"qty": "db_total"})
    return tot5, out


print("== 读 CSV ==")
cdf = pd.read_csv(SRC, encoding="utf-8-sig")
cdf.columns = [c.strip() for c in cdf.columns]
cdf = cdf[cdf["使用省份"].notna()].copy()
cdf["年月"] = cdf["年月"].astype(str).str.strip()
cdf["使用省份"] = cdf["使用省份"].astype(str).str.strip()
csv_tot = (cdf.groupby(["年月", "使用省份"], as_index=False)["数量"].sum()
           .rename(columns={"年月": "ym", "使用省份": "province", "数量": "csv_total"}))
print("csv province-months:", len(csv_tot), " provinces:", csv_tot.province.nunique(),
      " months:", csv_tot.ym.nunique())

print("\n== 连接数据库 ==")
conn = connect()
db_tot, _ = load_db(conn)
conn.close()
print("db province-months:", len(db_tot), " provinces:", db_tot.province.nunique(),
      " months:", db_tot.ym.nunique())

# 省份名对齐
csv_p = set(csv_tot.province.unique())
db_p = set(db_tot.province.unique())
print("\ncsv-only provinces:", sorted(csv_p - db_p))
print("db-only provinces:", sorted(db_p - csv_p))

m = csv_tot.merge(db_tot, on=["ym", "province"], how="inner")
m["diff"] = m["csv_total"] - m["db_total"]
m["pct"] = 100.0 * m["diff"] / m["db_total"].replace(0, np.nan)
m.to_csv(OUT + r"\reconcile_prov_month.csv", index=False, encoding="utf-8-sig")

print("\n== 逐省逐月偏离 ==")
print("matched cells:", len(m), "/", len(csv_tot))
print("national csv_total:", int(m["csv_total"].sum()), " db_total:", int(m["db_total"].sum()))
nat_diff = int(m["csv_total"].sum() - m["db_total"].sum())
print("national diff:", nat_diff, " pct: %.3f%%" % (100.0 * nat_diff / m["db_total"].sum()))
print("cell pct: median %.3f%%  mean %.3f%%  min %.3f%%  max %.3f%%" %
      (m["pct"].median(), m["pct"].mean(), m["pct"].min(), m["pct"].max()))
print("abs pct: median %.3f%%  p90 %.3f%%  p99 %.3f%%" %
      (m["pct"].abs().median(), m["pct"].abs().quantile(0.9), m["pct"].abs().quantile(0.99)))
print("cells |pct|>1%%: %d (%.1f%%)" %
      (int((m["pct"].abs() > 1).sum()), 100.0 * (m["pct"].abs() > 1).mean()))
print("cells |pct|>5%%: %d (%.1f%%)" %
      (int((m["pct"].abs() > 5).sum()), 100.0 * (m["pct"].abs() > 5).mean()))

print("\n== 按月全国偏离（csv vs db, %）==")
mt = m.groupby("ym").apply(lambda g: 100.0 * (g["csv_total"].sum() - g["db_total"].sum()) / g["db_total"].sum())
print(mt.round(3).to_string())

print("\n== 偏离最大的 12 个省×月 ==")
print(m.reindex(m["pct"].abs().sort_values(ascending=False).index).head(12)
      [["ym", "province", "csv_total", "db_total", "diff", "pct"]].to_string(index=False))

print("\n== 分省汇总（全期合计偏离 %）==")
pg = m.groupby("province").apply(
    lambda g: pd.Series({"csv": g["csv_total"].sum(), "db": g["db_total"].sum()}))
pg["pct"] = 100.0 * (pg["csv"] - pg["db"]) / pg["db"]
print(pg.sort_values("pct").round(3).to_string())
