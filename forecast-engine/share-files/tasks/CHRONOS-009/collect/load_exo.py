# -*- coding: utf-8 -*-
"""CHRONOS-009 T008：把种子 CSV 落到 external_data（幂等，可重复执行）。

用法：
    python collect/load_exo.py                       # 全量：建表+导入所有已存在的数据文件
    python collect/load_exo.py --ddl-only            # 只建表
    python collect/load_exo.py --measure seeds/c1_tax_subsidy.csv

约定：
- measure/value/region/series 都是「按 measure_id（或 series_id）先删后插」，重跑结果一致；
- 只写 external_data 下 exo_ 前缀的 6 张表，不碰 policy_event / policy_event_coefficient / policy_event_feed；
- value_status 由 data/exo_value_check.csv 回填：原文出现=verified_official，未出现=pending_verification。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import date, datetime
from pathlib import Path

import psycopg2
from psycopg2.extras import execute_values

HERE = Path(__file__).resolve().parent
TASK_DIR = HERE.parent
DATA = TASK_DIR / "data"
SEEDS = HERE / "seeds"
SCHEMA = TASK_DIR / "schema" / "001_exo_policy_ddl.sql"


def load_env():
    for p in [TASK_DIR, *TASK_DIR.parents]:
        f = p / ".env"
        if f.exists():
            env = {}
            for line in f.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
            return env
    return {}


def connect():
    env = load_env()
    return psycopg2.connect(host="192.168.3.146", port=5432, dbname="vectordb",
                            user=env.get("USER_INSIGHT_LOADER_USER"),
                            password=env.get("USER_INSIGHT_LOADER_PASSWORD"),
                            connect_timeout=10, application_name="chronos009-load")


def read_csv(p: Path):
    with p.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def d(s):
    s = (s or "").strip()
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def num(s):
    s = (s or "").strip()
    return float(s) if s else None


def codes(s):
    return [c.strip() for c in (s or "").replace("|", ";").replace("，", ";").split(";") if c.strip()]


MEASURE_COLS = ["measure_id", "category", "sub_category", "title", "doc_no", "issuer", "publish_date",
                "effective_start", "effective_end", "start_rule", "end_rule", "geo_level",
                "geo_scope_note", "target_scope", "vehicle_limit_note", "direction", "magnitude_kind",
                "magnitude_text", "status", "uncertainty_note", "source_url", "source_tier",
                "last_verified", "note"]


def load_measures(cur, rows):
    meas = [(r["measure_id"], r["category"], r.get("sub_category") or None, r["title"],
             r.get("doc_no") or None, r.get("issuer") or None, d(r.get("publish_date")),
             d(r["effective_start"]), d(r.get("effective_end")), r["start_rule"], r["end_rule"],
             r["geo_level"], codes(r.get("geo_codes")), r.get("geo_scope_note") or None,
             r["target_scope"], r.get("vehicle_limit_note") or None, r["direction"],
             r.get("magnitude_kind") or None, r.get("magnitude_text") or None, r["status"],
             r.get("uncertainty_note") or None, r.get("source_url") or None, r.get("source_tier") or None,
             d(r.get("last_verified")) or date.today(), r.get("note") or None) for r in rows]

    execute_values(cur, """
        insert into external_data.exo_policy_measure
        (measure_id,category,sub_category,title,doc_no,issuer,publish_date,effective_start,effective_end,
         start_rule,end_rule,geo_level,geo_codes,geo_scope_note,target_scope,vehicle_limit_note,direction,
         magnitude_kind,magnitude_text,status,uncertainty_note,source_url,source_tier,last_verified,note)
        values %s
        on conflict (measure_id) do update set
          category=excluded.category, sub_category=excluded.sub_category, title=excluded.title,
          doc_no=excluded.doc_no, issuer=excluded.issuer, publish_date=excluded.publish_date,
          effective_start=excluded.effective_start, effective_end=excluded.effective_end,
          start_rule=excluded.start_rule, end_rule=excluded.end_rule, geo_level=excluded.geo_level,
          geo_codes=excluded.geo_codes, geo_scope_note=excluded.geo_scope_note,
          target_scope=excluded.target_scope, vehicle_limit_note=excluded.vehicle_limit_note,
          direction=excluded.direction, magnitude_kind=excluded.magnitude_kind,
          magnitude_text=excluded.magnitude_text, status=excluded.status,
          uncertainty_note=excluded.uncertainty_note, source_url=excluded.source_url,
          source_tier=excluded.source_tier, last_verified=excluded.last_verified, note=excluded.note
    """, meas)


def load_values(cur, rows, check):
    mids = sorted({r["measure_id"] for r in rows})
    cur.execute("delete from external_data.exo_policy_value where measure_id = any(%s)", (mids,))
    vals = []
    for r in rows:
        key = (r["measure_id"], r["param_key"], r.get("qualifier") or "", d(r.get("apply_from")))
        found = check.get((r["measure_id"], r["param_key"], r.get("qualifier") or ""))
        if (r.get("value_basis") or "") == "derived":
            status = "derived"
        else:
            status = "verified_official" if found == "true" else "pending_verification"
        note = r.get("source_note") or ""
        if status == "derived":
            note += "｜派生值：按官方退坡比例由上一年标准推算，原文未直接列出"
        elif found != "true":
            note += "｜值级未核验：正文与附件均未命中该数值"
        vals.append((r["measure_id"], r["param_key"], num(r.get("param_value")), r.get("unit") or None,
                     r.get("qualifier") or "", d(r.get("apply_from")), d(r.get("apply_to")), status, note))
    execute_values(cur, """
        insert into external_data.exo_policy_value
        (measure_id,param_key,param_value,unit,qualifier,apply_from,apply_to,value_status,source_note)
        values %s on conflict (measure_id,param_key,qualifier,apply_from) do update set
          param_value=excluded.param_value, unit=excluded.unit, apply_to=excluded.apply_to,
          value_status=excluded.value_status, source_note=excluded.source_note
    """, vals)


def load_regions(cur, rows):
    if not rows:
        return
    mids = sorted({r["measure_id"] for r in rows})
    cur.execute("delete from external_data.exo_policy_region where measure_id = any(%s)", (mids,))
    vals = [(r["measure_id"], r["region_code"], r["region_name"], r["applies"].lower() in ("true", "1", "yes"),
             r.get("rule_note") or None, d(r.get("effective_start")), d(r.get("effective_end"))) for r in rows]
    execute_values(cur, """
        insert into external_data.exo_policy_region
        (measure_id,region_code,region_name,applies,rule_note,effective_start,effective_end)
        values %s on conflict (measure_id,region_code) do update set
          region_name=excluded.region_name, applies=excluded.applies, rule_note=excluded.rule_note,
          effective_start=excluded.effective_start, effective_end=excluded.effective_end
    """, vals)


def load_series(cur, rows):
    if not rows:
        return
    sids = sorted({r["series_id"] for r in rows})
    cur.execute("delete from external_data.exo_series_point where series_id = any(%s)", (sids,))
    vals = [(r["series_id"], d(r["obs_date"]), r["item"], num(r.get("change_yuan_per_ton")),
             num(r.get("price_yuan_per_ton")), d(r.get("prev_obs_date")), r.get("source_url") or None,
             r.get("status") or "verified_official", r.get("note") or None) for r in rows]
    execute_values(cur, """
        insert into external_data.exo_series_point
        (series_id,obs_date,item,change_yuan_per_ton,price_yuan_per_ton,prev_obs_date,source_url,status,note)
        values %s on conflict (series_id,obs_date,item) do update set
          change_yuan_per_ton=excluded.change_yuan_per_ton, price_yuan_per_ton=excluded.price_yuan_per_ton,
          prev_obs_date=excluded.prev_obs_date, source_url=excluded.source_url,
          status=excluded.status, note=excluded.note
    """, vals)


def load_evidence(cur, rows):
    if not rows:
        return
    mids = sorted({r["measure_id"] for r in rows if r.get("measure_id")})
    if mids:
        cur.execute("delete from external_data.exo_evidence where measure_id = any(%s)", (mids,))
    vals = [(r.get("measure_id") or None, r.get("series_id") or None, r["url"], r["url_key"],
             r.get("title") or None, int(r["http_status"]) if r.get("http_status") else None,
             r.get("content_sha256") or None,
             r.get("fetched_at") or datetime.now().isoformat(timespec="seconds"),
             r.get("wayback_url") or None, r.get("extract_note") or None,
             str(r.get("is_primary")).lower() == "true") for r in rows]
    execute_values(cur, """
        insert into external_data.exo_evidence
        (measure_id,series_id,url,url_key,title,http_status,content_sha256,fetched_at,wayback_url,extract_note,is_primary)
        values %s
    """, vals)


def load_series_evidence(cur, rows):
    """连续变量（油价）的证据：按 series_id 先删后插，measure_id 为空。"""
    if not rows:
        return
    sids = sorted({r["series_id"] for r in rows})
    cur.execute("delete from external_data.exo_evidence where series_id = any(%s)", (sids,))
    vals = [(None, r.get("series_id") or None, r["url"], r["url_key"], r.get("title") or None,
             int(r["http_status"]) if r.get("http_status") else None,
             r.get("content_sha256") or None,
             r.get("fetched_at") or datetime.now().isoformat(timespec="seconds"),
             r.get("wayback_url") or None, r.get("extract_note") or None,
             str(r.get("is_primary")).lower() == "true") for r in rows]
    execute_values(cur, """
        insert into external_data.exo_evidence
        (measure_id,series_id,url,url_key,title,http_status,content_sha256,fetched_at,wayback_url,extract_note,is_primary)
        values %s
    """, vals)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ddl-only", action="store_true")
    ap.add_argument("--measure", nargs="*", default=None)
    args = ap.parse_args(argv)

    conn = connect()
    conn.autocommit = False
    cur = conn.cursor()
    run_id = "load_" + datetime.now().strftime("%Y%m%dT%H%M%S")
    stats = {}

    cur.execute(SCHEMA.read_text(encoding="utf-8"))
    print("DDL ok")
    if args.ddl_only:
        conn.commit()
        return 0

    mfiles = [Path(x) for x in (args.measure or [])] or sorted(SEEDS.glob("c*_*.csv"))
    mfiles = [f for f in mfiles if "_values" not in f.name and "_regions" not in f.name]
    mrows = []
    for f in mfiles:
        mrows += read_csv(f)
    load_measures(cur, mrows)
    stats["measure"] = len(mrows)

    vfile = SEEDS / "c_values.csv"
    if vfile.exists():
        check_rows = read_csv(DATA / "exo_value_check.csv") if (DATA / "exo_value_check.csv").exists() else []
        check = {}
        for r in check_rows:  # 同一参数跨年度多行：任一命中即视为原文可核（派生行单独按 derived 处理）
            k = (r["measure_id"], r["param_key"], r.get("qualifier") or "")
            if check.get(k) != "true":
                check[k] = r["found"]
        load_values(cur, read_csv(vfile), check)
        stats["value"] = len(read_csv(vfile))

    rfile = SEEDS / "c_regions.csv"
    if rfile.exists():
        rr = read_csv(rfile)
        load_regions(cur, rr)
        stats["region"] = len(rr)

    sfile = DATA / "exo_series_point.csv"
    if sfile.exists():
        sr = read_csv(sfile)
        load_series(cur, sr)
        stats["series"] = len(sr)

    efile = DATA / "exo_evidence.csv"
    if efile.exists():
        er = read_csv(efile)
        load_evidence(cur, er)
        stats["evidence"] = len(er)

    sfile_ev = DATA / "exo_series_evidence.csv"
    if sfile_ev.exists():
        se = read_csv(sfile_ev)
        load_series_evidence(cur, se)
        stats["series_evidence"] = len(se)

    # 种子只有 search_kw、URL 由检索解析的条目：回填主表 source_url（取 primary 证据）
    cur.execute("""
        update external_data.exo_policy_measure m
           set source_url = e.url
          from (select distinct on (measure_id) measure_id, url
                  from external_data.exo_evidence
                 where measure_id is not null
                 order by measure_id, is_primary desc, http_status desc nulls last) e
         where e.measure_id = m.measure_id
           and (m.source_url is null or m.source_url = '')
    """)

    cur.execute("""
        insert into external_data.exo_collect_run
        (run_id,mode,finished_at,measures_in,measures_out,note)
        values (%s,'load',now(),%s,%s,%s)
        on conflict (run_id) do nothing
    """, (run_id, stats.get("measure", 0), stats.get("measure", 0), json.dumps(stats, ensure_ascii=False)))
    conn.commit()

    cur.execute("select category, count(*), min(effective_start), max(coalesce(effective_end,effective_start))"
                " from external_data.exo_policy_measure group by 1 order by 1")
    for r in cur.fetchall():
        print("  ", r)
    cur.execute("select count(*) from external_data.exo_policy_value")
    print("   values:", cur.fetchone()[0])
    cur.close()
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
