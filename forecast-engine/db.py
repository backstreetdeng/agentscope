# -*- coding: utf-8 -*-
"""公共数据库访问。

indicators 防污染：
  物理表为 indicators_raw，视图 indicators 一旦被直接查询即报错
  （no such function: _forbidden_direct_indicators_query__use_ingest_load_wide）。
  读取请走 ingest.ingest:load_wide() / ingest.ingest_province:load_province_wide()，
  它们会在 SQL 中显式按 source 过滤，避免真实与 SAMPLE_* 模拟行混读。
"""
import os
import sqlite3

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "db", "market.db")
SCHEMA_PATH = os.path.join(BASE_DIR, "db", "schema.sql")


def get_conn():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _migrate_indicators(conn):
    """把旧库的实表 indicators 迁移为 indicators_raw，给防污染视图腾出同名位置。"""
    objects = {name: kind for name, kind in conn.execute(
        "SELECT name, type FROM sqlite_master WHERE name IN ('indicators', 'indicators_raw')")}
    if objects.get("indicators") == "table" and "indicators_raw" not in objects:
        conn.execute("ALTER TABLE indicators RENAME TO indicators_raw")
        conn.commit()


def init_db():
    conn = get_conn()
    _migrate_indicators(conn)
    with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
        conn.executescript(f.read())
    conn.commit()
    return conn
