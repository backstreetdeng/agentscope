# -*- coding: utf-8 -*-
"""CHRONOS-008 T005：分省 × 动力明细入库维护脚本（一条命令完成校验 + 增量入库 + 版本记录）。

用法：
  python maintain_monthly_detail.py --file ..\\..\\share-files\\月度零售销量数据_2022-01至2026-10.xlsx
  python maintain_monthly_detail.py --file <xlsx> --full      # 全量重写（含修正历史月份时用）
  python maintain_monthly_detail.py --ddl                     # 只打印 DDL / GRANT，不连库

流程：先跑同目录 validate_monthly_detail.run()，不通过直接退出、不写库；
通过后单事务 upsert（唯一键幂等）+ 写版本表。
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import sys
from pathlib import Path

import pandas as pd
import psycopg2
from psycopg2.extras import execute_values

TASK_DIR = Path(__file__).resolve().parents[1]
ROOT = TASK_DIR.parents[3]
PG = dict(host="192.168.3.146", port=5432, dbname="vectordb",
          user="user_insight_loader", connect_timeout=8,
          application_name="chronos008-maintain")

TABLE = "public.forecast_province_powertrain_monthly"
LOAD_TABLE = "public.forecast_province_powertrain_load"
TYPE_CODE = {"传统燃料": "ice", "纯电动": "bev",
             "插电式混合动力": "phev", "常规混合动力": "hev"}

DDL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
  ym             date        NOT NULL,
  province       text        NOT NULL,
  powertrain     text        NOT NULL,
  powertrain_code text       NOT NULL,
  origin         text        NOT NULL,
  series_origin  text        NOT NULL,
  is_erev        text        NOT NULL DEFAULT '',
  quantity       bigint      NOT NULL,
  source_file    text        NOT NULL,
  source_sha256  char(64)    NOT NULL,
  loaded_at      timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT forecast_ppt_monthly_pkey PRIMARY KEY
    (ym, province, powertrain, origin, series_origin, is_erev),
  CONSTRAINT forecast_ppt_monthly_code_chk CHECK (powertrain_code IN ('ice','bev','phev','hev')),
  CONSTRAINT forecast_ppt_monthly_ym_chk   CHECK (ym = date_trunc('month', ym)::date),
  CONSTRAINT forecast_ppt_monthly_erev_chk CHECK (is_erev IN ('是','否','')),
  CONSTRAINT forecast_ppt_monthly_qty_chk  CHECK (quantity >= 0)
);
CREATE INDEX IF NOT EXISTS forecast_ppt_monthly_ym_idx
  ON {TABLE} (ym);

CREATE TABLE IF NOT EXISTS {LOAD_TABLE} (
  source_sha256 char(64)    PRIMARY KEY,
  source_file   text        NOT NULL,
  data_first_ym date        NOT NULL,
  data_last_ym  date        NOT NULL,
  rows_written  integer     NOT NULL,
  loaded_at     timestamptz NOT NULL DEFAULT now(),
  note          text
);
"""

GRANT = """
-- 若希望把表放进专用 schema（当前账号无 CREATE DATABASE 权限，需 DBA 执行）：
CREATE SCHEMA IF NOT EXISTS forecast;
GRANT USAGE, CREATE ON SCHEMA forecast TO user_insight_loader;
ALTER TABLE public.forecast_province_powertrain_monthly SET SCHEMA forecast;
ALTER TABLE public.forecast_province_powertrain_load    SET SCHEMA forecast;
GRANT SELECT ON ALL TABLES IN SCHEMA forecast TO vectordb;
"""


def load_env():
    path = ROOT / ".env"
    env = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_frame(xlsx):
    df = pd.read_excel(xlsx)
    df["ym"] = pd.to_datetime(df["年月"], errors="coerce").dt.strftime("%Y-%m")
    df["数量"] = pd.to_numeric(df["数量"], errors="coerce")
    df = df[df["ym"].notna()].copy()
    df["powertrain_code"] = df["新能源类型"].map(TYPE_CODE)
    df = df[df["powertrain_code"].notna()].copy()
    df["is_erev"] = df["是否增程式"].fillna("").astype(str).replace({"nan": ""})
    df["series_origin"] = df["车型系别"].fillna("").astype(str)
    return df


def run_validation(xlsx):
    spec = importlib.util.spec_from_file_location(
        "chronos008_validate", TASK_DIR / "tools" / "validate_monthly_detail.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.run(xlsx, out_prefix="acceptance_v2")


def ensure_schema(conn):
    with conn.cursor() as cur:
        cur.execute(DDL)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", required=False, type=Path)
    parser.add_argument("--full", action="store_true", help="全量 upsert（默认只写最后已入库月及之后）")
    parser.add_argument("--ddl", action="store_true", help="只打印 DDL/GRANT")
    args = parser.parse_args()

    if args.ddl or not args.file:
        print(DDL)
        print(GRANT)
        return 0
    xlsx = args.file.resolve()
    if not xlsx.exists():
        print("文件不存在：%s" % xlsx)
        return 2

    print("[1/3] 验收：%s" % xlsx.name)
    code = run_validation(xlsx)
    if code != 0:
        print("验收不通过，未写入数据库。详见 outputs/acceptance_v2.md")
        return 1

    digest = sha256(xlsx)
    df = load_frame(xlsx)
    print("[2/3] 数据 %d 行，%s ~ %s，sha256=%s…" % (
        len(df), df["ym"].min(), df["ym"].max(), digest[:8]))

    env = load_env()
    cfg = dict(PG)
    cfg["user"] = env.get("USER_INSIGHT_LOADER_USER", PG["user"])
    cfg["password"] = env.get("USER_INSIGHT_LOADER_PASSWORD", "")
    conn = psycopg2.connect(**cfg)
    try:
        ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT max(ym) FROM %s" % TABLE)
            max_ym = cur.fetchone()[0]
        top = df["ym"].max()
        if args.full or max_ym is None:
            work = df
            mode = "全量"
        else:
            floor = max_ym.strftime("%Y-%m")
            work = df[df["ym"] >= floor]
            mode = "增量（%s 起，含最后已入库月以覆盖修正）" % floor

        rows = list(zip(
            ["%s-01" % ym for ym in work["ym"]],
            work["使用省份"], work["新能源类型"], work["powertrain_code"],
            work["进口国产"], work["series_origin"], work["is_erev"],
            work["数量"].astype("int64"),
            [xlsx.name] * len(work), [digest] * len(work)))
        sql = """INSERT INTO %s
          (ym, province, powertrain, powertrain_code, origin, series_origin, is_erev,
           quantity, source_file, source_sha256)
          VALUES %%s
          ON CONFLICT (ym, province, powertrain, origin, series_origin, is_erev)
          DO UPDATE SET quantity=EXCLUDED.quantity, powertrain_code=EXCLUDED.powertrain_code,
                        source_file=EXCLUDED.source_file, source_sha256=EXCLUDED.source_sha256,
                        loaded_at=now()""" % TABLE
        with conn:
            with conn.cursor() as cur:
                execute_values(cur, sql, rows, page_size=5000)
                cur.execute("""INSERT INTO %s
                    (source_sha256, source_file, data_first_ym, data_last_ym,
                     rows_written, note)
                    VALUES (%%s, %%s, %%s, %%s, %%s, %%s)
                    ON CONFLICT (source_sha256) DO UPDATE SET
                      source_file=EXCLUDED.source_file,
                      data_first_ym=EXCLUDED.data_first_ym,
                      data_last_ym=EXCLUDED.data_last_ym,
                      rows_written=EXCLUDED.rows_written,
                      loaded_at=now(), note=EXCLUDED.note""" % LOAD_TABLE,
                    (digest, xlsx.name, "%s-01" % df["ym"].min(), "%s-01" % top,
                     len(df), "%s；本次写 %d 行" % (mode, len(rows))))
        with conn.cursor() as cur:
            cur.execute("SELECT count(*), min(ym), max(ym) FROM %s" % TABLE)
            total, lo, hi = cur.fetchone()
    finally:
        conn.close()

    print("[3/3] 写入完成：模式=%s，本次 upsert %d 行；表内 %d 行，覆盖 %s ~ %s" % (
        mode, len(rows), total, lo, hi))
    print("维护说明：下月新文件到手后，重跑本命令即可（只补新月份，不重导全表）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
