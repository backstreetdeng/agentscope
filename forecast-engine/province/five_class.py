# -*- coding: utf-8 -*-
"""五类动力统一取数入口（CHRONOS-008 五类拆分，口径 five_class_v1）。

五类（互斥，编码固定）：
- ice   传统燃料（燃油）
- bev   纯电
- phev  插混（不含增程）
- erev  增程
- hev   油电混动（常规混动）

口径定义（2026-11-19 定）：
- 增程 = `is_erev='是'` 的行；只出现在插电式混合动力里，且 100% 为国产行。
- 插混（不含增程）= 库内 phev 总量 − 增程；`is_erev='否'` 与空串都留在这里
  （空串 21,487 行全部为进口行，按「未标注增程」处理）。
- 五类合计 = 省总量（31 省 × 58 个月逐格成立）。
- 不含燃料电池乘用车（本数据集 0 行）。

数据源：
- 评估脚本：PostgreSQL `public.forecast_province_powertrain_monthly`（唯一含 is_erev）。
- 生产脚本：本地物化序列 `data/province_monthly_five_class.csv`，由源工作簿
  `share-files/月度零售销量数据_2022-01至2026-10.xlsx` 生成，与库内逐格一致，
  避免月度批处理依赖内网库。重建：`python province/five_class.py --build`。

用法：
    from province.five_class import load, CATS, LABEL
    data = load()              # 生产：本地物化序列
    data = load(conn)          # 评估：PostgreSQL 连接（只读）
    data["months"], data["provinces"], data["frames"]["erev"]
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

ENGINE = Path(__file__).resolve().parents[1]
ROOT = ENGINE.parent

CATS = ["ice", "bev", "phev", "hev", "erev"]
LABEL = {
    "ice": "传统燃料",
    "bev": "纯电",
    "phev": "插混(不含增程)",
    "hev": "油电混动",
    "erev": "增程",
}
CALIBER = "five_class_v1"
CALIBER_NOTE = ("五类互斥：插混不含增程，增程独立；五类合计=省总量。"
                "拆分前后数字不可直接比较；不含燃料电池乘用车。")

DATA_DIR = ENGINE / "data"
LOCAL_CSV = DATA_DIR / "province_monthly_five_class.csv"
XLSX_GLOB = "月度零售销量数据_*.xlsx"
XLSX_DIR = ENGINE / "share-files"
PG_TABLE = "public.forecast_province_powertrain_monthly"
TYPE_CODE = {"传统燃料": "ice", "纯电动": "bev",
             "插电式混合动力": "phev", "常规混合动力": "hev"}

EREV_SAMPLE_MIN = 300.0   # 既有判据：近 24 月月均 <300 视为样本不足/参考值


# ---------------- PostgreSQL（评估口径） ----------------

def connect_pg():
    """只读连接 3.146 明细库（账号取自 myproject/.env）。"""
    import psycopg2

    env = {}
    path = ROOT / ".env"
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip().strip('"').strip("'")
    conn = psycopg2.connect(host="192.168.3.146", port=5432, dbname="vectordb",
                            user=env["USER_INSIGHT_LOADER_USER"],
                            password=env["USER_INSIGHT_LOADER_PASSWORD"],
                            connect_timeout=8,
                            application_name="forecast-five-class")
    conn.set_session(readonly=True, autocommit=True)
    return conn


def load_from_pg(conn):
    """从明细表取 58 个月，返回五类宽表（phev 已剔除增程）。"""
    sql = """
      select to_char(ym,'YYYY-MM') as ym, province,
             powertrain_code as pt, coalesce(is_erev,'') as is_erev,
             sum(quantity)::bigint as qty
      from %s group by 1,2,3,4
    """ % PG_TABLE
    raw = pd.read_sql(sql, conn)
    return _normalize(raw, source="postgres:%s" % PG_TABLE)


# ---------------- 本地物化序列（生产口径） ----------------

def load_local(path=LOCAL_CSV):
    """读取物化 CSV；文件不存在时报错并提示重建命令（不静默降级）。"""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(
            "五类物化序列缺失：%s；请运行 `python province/five_class.py --build`" % path)
    frame = pd.read_csv(path, dtype={"ym": str})
    expected = {"ym", "province", "ice", "bev", "phev", "hev", "erev", "phev_incl_erev"}
    missing = expected - set(frame.columns)
    if missing:
        raise ValueError("五类物化序列缺列：%s" % sorted(missing))
    months = sorted(frame["ym"].unique())
    provinces = sorted(frame["province"].unique())
    frames = {}
    for pt in CATS:
        frames[pt] = (frame.pivot_table(index="ym", columns="province", values=pt,
                                        aggfunc="sum")
                      .reindex(index=months, columns=provinces).fillna(0.0).astype(float))
    incl = (frame.pivot_table(index="ym", columns="province", values="phev_incl_erev",
                              aggfunc="sum")
            .reindex(index=months, columns=provinces).fillna(0.0).astype(float))
    return dict(months=months, provinces=provinces, frames=frames,
                phev_incl_erev=incl, source="local:%s" % path, caliber=CALIBER)


def load(conn=None):
    """统一入口：传连接走库（评估），不传走本地物化序列（生产）。"""
    return load_from_pg(conn) if conn is not None else load_local()


def _normalize(raw, source):
    """raw(ym, province, pt, is_erev, qty) -> 五类宽表。"""
    raw = raw.copy()
    raw["qty"] = pd.to_numeric(raw["qty"], errors="coerce").fillna(0.0)
    base = (raw.groupby(["ym", "province", "pt"], as_index=False)["qty"].sum())
    wide = (base.pivot_table(index=["ym", "province"], columns="pt", values="qty",
                             aggfunc="sum").fillna(0.0))
    for pt in CATS:
        if pt not in wide.columns:
            wide[pt] = 0.0
    erev = (raw[raw["is_erev"].astype(str).str.strip() == "是"]
            .groupby(["ym", "province"], as_index=False)["qty"].sum()
            .rename(columns={"qty": "erev_qty"}).set_index(["ym", "province"]))
    wide["phev_incl_erev"] = wide["phev"]
    wide["erev"] = erev["erev_qty"].reindex(wide.index).fillna(0.0)
    wide["phev"] = wide["phev"] - wide["erev"]
    if (wide[CATS] < 0).any().any():
        raise ValueError("五类拆分出现负值，检查 is_erev 标注与类型映射")

    months = sorted(raw["ym"].unique())
    provinces = sorted(raw["province"].unique())
    frames = {}
    for pt in CATS:
        w = wide[pt].unstack("province") if "province" in wide.index.names else None
        frames[pt] = (w.reindex(index=months, columns=provinces).fillna(0.0).astype(float))
    incl = (wide["phev_incl_erev"].unstack("province")
            .reindex(index=months, columns=provinces).fillna(0.0).astype(float))
    return dict(months=months, provinces=provinces, frames=frames,
                phev_incl_erev=incl, source=source, caliber=CALIBER)


# ---------------- 物化 / 校验 ----------------

def _sqlite_total(months, provinces):
    sys.path.insert(0, str(ENGINE))
    from ingest.ingest_province import load_province_wide
    total = load_province_wide("total")
    return total.reindex(index=months, columns=provinces).fillna(0.0).astype(float)


def verify(data, check_sqlite=True):
    """恒等式与口径校验，返回可写入元数据的 dict。"""
    months, provinces, frames = data["months"], data["provinces"], data["frames"]
    sums = sum(frames[pt] for pt in CATS)
    out = {"cells": len(months) * len(provinces), "months": len(months),
           "provinces": len(provinces), "source": data.get("source")}
    if "phev_incl_erev" in data:
        diff = (frames["phev"] + frames["erev"] - data["phev_incl_erev"]).abs()
        out["phev_split_max_abs_diff"] = round(float(diff.values.max()), 6)
    if check_sqlite:
        total = _sqlite_total(months, provinces)
        diff = (sums - total).abs()
        out["sum5_vs_province_total_max_abs_diff"] = round(float(diff.values.max()), 6)
        out["sum5_vs_total_mismatch_cells"] = int((diff.values > 0).sum())
    erev = frames["erev"]
    avg = erev.tail(24).mean()
    short = sorted(p for p in provinces if float(avg.get(p, 0.0)) < EREV_SAMPLE_MIN)
    out["erev_avg24_insufficient"] = [
        {"province": p, "avg_monthly_24m": round(float(avg[p]), 1)} for p in short]
    out["erev_note"] = ("增程独立成类，不合并回插混；近 24 月月均 <%.0f 辆的省标为"
                        "样本不足/参考值" % EREV_SAMPLE_MIN)
    out["caliber"] = CALIBER
    out["caliber_note"] = CALIBER_NOTE
    return out


def build(path=LOCAL_CSV, xlsx=None):
    """从源工作簿物化五类序列，并按省总量与库内四类核对后写 CSV。"""
    if xlsx is None:
        files = sorted(XLSX_DIR.glob(XLSX_GLOB))
        if not files:
            raise FileNotFoundError("未找到源工作簿：%s/%s" % (XLSX_DIR, XLSX_GLOB))
        xlsx = files[-1]
    xlsx = Path(xlsx)

    # 支持多 sheet（如月度增量单独成 sheet，参考 chronos2_data 的合并方式）：
    # 各 sheet 的月份集合不得重叠，否则数据块覆盖关系不明确，直接报错；
    # 缺必需列的 sheet 直接报错，不做静默补齐。
    required_cols = {"年月", "数量", "新能源类型", "是否增程式", "使用省份"}
    parts = []
    months_seen = set()
    for name, part in pd.read_excel(xlsx, sheet_name=None).items():
        missing = required_cols - set(part.columns)
        if missing:
            raise ValueError("工作簿 sheet %r 缺必需列：%s" % (name, sorted(missing)))
        part = part.copy()
        part["ym"] = pd.to_datetime(part["年月"], errors="coerce").dt.strftime("%Y-%m")
        part["qty"] = pd.to_numeric(part["数量"], errors="coerce")
        part = part[part["ym"].notna() & part["qty"].notna()].copy()
        overlap = months_seen & set(part["ym"].unique())
        if overlap:
            raise ValueError("工作簿 sheet %r 与其他 sheet 月份重叠：%s" % (name, sorted(overlap)))
        months_seen |= set(part["ym"].unique())
        parts.append(part)
    if not parts:
        raise ValueError("工作簿没有可用数据：%s" % xlsx)
    df = pd.concat(parts, ignore_index=True)
    df["pt"] = df["新能源类型"].map(TYPE_CODE)
    df = df[df["pt"].notna()].copy()
    df["is_erev"] = df["是否增程式"].fillna("").astype(str).str.strip()
    raw = (df.groupby(["ym", "使用省份", "pt", "is_erev"], as_index=False)["qty"].sum()
           .rename(columns={"使用省份": "province"}))
    data = _normalize(raw, source="xlsx:%s" % xlsx.name)

    # 与库内省总量、四类逐格核对（差异 0 才允许写盘）
    report = verify(data, check_sqlite=True)
    if report.get("sum5_vs_province_total_max_abs_diff", 0) > 0:
        raise ValueError("五类合计与省总量不一致：%s" % report)
    if report.get("phev_split_max_abs_diff", 0) > 0:
        raise ValueError("插混+增程 != 原插混：%s" % report)

    rows = []
    for ym in data["months"]:
        for prov in data["provinces"]:
            rows.append({
                "ym": ym, "province": prov,
                **{pt: int(round(float(data["frames"][pt].loc[ym, prov]))) for pt in CATS},
                "phev_incl_erev": int(round(float(data["phev_incl_erev"].loc[ym, prov]))),
            })
    out = pd.DataFrame(rows, columns=["ym", "province"] + CATS + ["phev_incl_erev"])
    out.to_csv(path, index=False, encoding="utf-8")
    print("已物化 %s：%d 省 × %d 月 × 5 类 = %d 行" % (
        path, len(data["provinces"]), len(data["months"]), len(out)))
    print("恒等式：五类合计 vs 省总量 max|diff| = %s；插混+增程 vs 原插混 max|diff| = %s" % (
        report["sum5_vs_province_total_max_abs_diff"],
        report["phev_split_max_abs_diff"]))
    print("增程近 24 月月均 <300 的省：%s" % (
        "、".join("%s %.1f" % (x["province"], x["avg_monthly_24m"])
                  for x in report["erev_avg24_insufficient"]) or "无"))
    return out, report


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description="五类动力序列物化/校验")
    parser.add_argument("--build", action="store_true", help="从源工作簿重建本地物化序列")
    parser.add_argument("--verify", action="store_true", help="校验本地序列恒等式")
    args = parser.parse_args()
    if args.build:
        _, rep = build()
        print(json.dumps(rep, ensure_ascii=False, indent=1))
    elif args.verify:
        print(json.dumps(verify(load_local()), ensure_ascii=False, indent=1))
    else:
        print(json.dumps(verify(load_local()), ensure_ascii=False, indent=1))
