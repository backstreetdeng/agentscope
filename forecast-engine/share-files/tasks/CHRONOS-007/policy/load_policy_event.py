# -*- coding: utf-8 -*-
"""CHRONOS-007 T010：建政策事件表并载入 3 条已知政策样例。

只做结构与样例，不做采集。可重复执行：
- 建表/视图用 DDL 文件（if not exists / create or replace）
- 样例按主键 upsert，不会重复插入
账号权限已实测：public 有 CREATE，external_data 无 USAGE/CREATE。
"""
from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

import psycopg2

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[4]  # .../myproject（.env 所在）
DDL = HERE / "001_policy_event_ddl.sql"
EVENT_CSV = HERE / "policy_event_sample.csv"
COEF_CSV = HERE / "policy_event_coefficient_sample.csv"

EVENT_COLS = ["event_id", "tier", "title", "doc_no", "issuer", "publish_date", "url",
              "geo_level", "geo_codes", "powertrain_scope", "vehicle_limited",
              "vehicle_note", "direction", "effective_start", "start_rule",
              "effective_end", "end_rule", "included_in_forecast", "source_status",
              "review_status", "reviewed_by", "reviewed_at", "last_verified", "note"]


def connect():
    env = {}
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return psycopg2.connect(host="192.168.3.146", port=5432, dbname="vectordb",
                            user=env["USER_INSIGHT_LOADER_USER"],
                            password=env["USER_INSIGHT_LOADER_PASSWORD"],
                            connect_timeout=8, application_name="chronos007-policy-ddl")


def norm(col, value):
    value = (value or "").strip()
    if col in ("vehicle_limited", "included_in_forecast"):
        return value.lower() == "true"
    if value == "":
        return None
    return value


def main():
    conn = connect()
    conn.autocommit = False
    cur = conn.cursor()
    cur.execute(DDL.read_text(encoding="utf-8"))

    events = list(csv.DictReader(EVENT_CSV.open(encoding="utf-8-sig")))
    sql = "insert into public.policy_event ({cols}) values ({ph}) ".format(
        cols=", ".join(EVENT_COLS), ph=", ".join(["%s"] * len(EVENT_COLS)))
    sql += ("on conflict (event_id) do update set "
            + ", ".join("{c} = excluded.{c}".format(c=c) for c in EVENT_COLS[1:])
            + ", updated_at = now()")
    for row in events:
        vals = [norm(c, row[c]) for c in EVENT_COLS]
        cur.execute(sql, vals)

    coefs = list(csv.DictReader(COEF_CSV.open(encoding="utf-8-sig")))
    cur.executemany("""
        insert into public.policy_event_coefficient
            (event_id, scenario, layer, multiplier, strength_status, basis)
        values (%s, %s, %s, %s, %s, %s)
        on conflict (event_id, scenario) do update set
            layer = excluded.layer, multiplier = excluded.multiplier,
            strength_status = excluded.strength_status, basis = excluded.basis,
            updated_at = now()
    """, [(c["event_id"], c["scenario"], c["layer"],
           float(c["multiplier"]) if c["multiplier"].strip() else None,
           c["strength_status"], c["basis"] or None) for c in coefs])

    cur.execute("select count(*) from public.policy_event")
    n_events = cur.fetchone()[0]
    cur.execute("select count(*) from public.policy_event_coefficient")
    n_coefs = cur.fetchone()[0]
    cur.execute("select count(*) from public.policy_event_feed")
    n_feed = cur.fetchone()[0]
    cur.execute("""select event_id, tier, review_status, included_in_forecast,
                          coalesce(effective_start::text, '-'), coalesce(effective_end::text, '-')
                   from public.policy_event order by event_id""")
    rows = cur.fetchall()
    conn.commit()
    conn.close()

    print("policy_event: %d 行，policy_event_coefficient: %d 行，policy_event_feed: %d 行"
          % (n_events, n_coefs, n_feed))
    for r in rows:
        print("  ", r)
    if n_feed == 0:
        print("feed 为空属预期：样例全部 review_status=unreviewed / included_in_forecast=false，"
              "评审并纳入后才会出现在视图里。")
    print("今天：", date.today().isoformat())


if __name__ == "__main__":
    main()
