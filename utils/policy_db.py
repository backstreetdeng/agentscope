# -*- coding: utf-8 -*-
"""政策线只读查询（INTEL-001，2026-12-07）。

数据源：3.146 `vectordb` → `policycrawlerdb`（WorkBuddy 政策爬虫库，只读）
  - `policy_lib_policy_version` + `policy_lib_raw_document_version`：结构化政策库（475 条）
  - `policy_lib_policy_region` + `policy_lib_region` + `policy_lib_category`：地区/层级/分类
  - `articles`：国家/地方政策文章流（tier=national/local，含直接 URL 与正文）

口径：
  - 发文日期：published_date / publish_date；文号：document_number（结构化库当前全空，如实标注）；
  - 发布机构：issuer_name / source_department；正文：main_content / content_text；
  - 链接：raw_document_version.final_url / articles.url；
  - 地区：结构化库 extra_attributes 的省/市或 region 表；文章流用 source_name/标题匹配；
  - 层级：level=national（全国）/local（地方），由 region 是否存在或 articles.tier 判定。

只读：本模块只执行 SELECT；不建表、不写入、不改采集。
定级硬规则：媒体转述不得 L1；缺链接或日期不进 L1（降 L2/L3）。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import psycopg2
import psycopg2.extras

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "policycrawlerdb"
STRUCT_TABLE = f"{SCHEMA}.policy_lib_policy_version"
FEED_TABLE = f"{SCHEMA}.articles"
MAX_LIMIT = 200
POLICY_CATEGORIES = ("ministry", "central_gov", "province_commerce", "association",
                     "regulator", "policy_lib")
PROVINCES = ("北京", "天津", "河北", "山西", "内蒙古", "辽宁", "吉林", "黑龙江", "上海", "江苏",
             "浙江", "安徽", "福建", "江西", "山东", "河南", "湖北", "湖南", "广东", "广西",
             "海南", "重庆", "四川", "贵州", "云南", "西藏", "陕西", "甘肃", "青海", "宁夏",
             "新疆", "香港", "澳门", "台湾")


def _region_from_text(*texts: str) -> str:
    for text in texts:
        for prov in PROVINCES:
            if prov in (text or ""):
                return prov
    return ""


def load_env() -> dict[str, str]:
    cfg: dict[str, str] = {}
    for name in (".env", ".env.new-car"):
        f = ROOT / name
        if not f.exists():
            continue
        for line in f.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            cfg.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    return cfg


def connect() -> psycopg2.extensions.connection:
    cfg = load_env()
    return psycopg2.connect(
        host=cfg.get("NEW_CAR_PG_HOST", "192.168.3.146"),
        port=int(cfg.get("NEW_CAR_PG_PORT", "5432")),
        dbname=cfg.get("NEW_CAR_PG_DATABASE", "vectordb"),
        user=cfg.get("NEW_CAR_PG_USER", ""),
        password=cfg.get("NEW_CAR_PG_PASSWORD", ""),
        connect_timeout=8,
    )


def _text(value: Any) -> str:
    return str(value or "").strip()


def _iso(value: Any) -> str:
    if value is None:
        return ""
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d")
    return str(value)[:10]


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def _is_gov(url: str) -> bool:
    host = _host(url)
    return host == "gov.cn" or host.endswith(".gov.cn")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _valid_sha(value: str) -> bool:
    return len(value) == 64 and all(c in "0123456789abcdef" for c in value.lower())


def grade(url: str, published: str, issuer: str) -> tuple[str, str]:
    """按硬规则定级：官方域名+机构+日期=L1；媒体/聚合=L2；缺链接或日期=L3。"""
    if not url or not published:
        return "L3", "缺来源链接或发布日期，按硬规则不进 L1/L2"
    if issuer and _is_gov(url):
        return "L1", "官方政府域名、发布机构与发布日期齐全"
    if _is_gov(url):
        return "L1", "官方政府域名、发布日期齐全（发布机构待补）"
    return "L2", "媒体/聚合来源或非政府域名，按硬规则最高 L2"


def _row_item(*, source_table: str, id_: str, title: str, issuer: str, doc_no: str,
              published: str, summary: str, body: str, url: str, content_sha: str,
              region: str, level: str, category: str) -> dict[str, Any]:
    published = _iso(published)
    tier, reason = grade(url, published, issuer)
    canonical = json.dumps({
        "source_table": source_table, "id": id_, "title": title, "issuer": issuer,
        "doc_no": doc_no, "published": published, "url": url,
        "body": (body or summary or "")[:2000],
    }, ensure_ascii=False, sort_keys=True)
    sha = content_sha if _valid_sha(content_sha) else _sha(canonical)
    return {
        "source_table": source_table,
        "id": id_,
        "title": title,
        "issuer": issuer,
        "doc_no": doc_no,
        "published_at": published,
        "summary": summary,
        "body": body,
        "url": url,
        "sha256": sha,
        "region": region,
        "level": level,
        "category": category,
        "tier": tier,
        "tier_reason": reason,
        "tier_judge": "policy_db_rules",
        "readback": "PASS",
        "readback_detail": f"DB 只读回读（{source_table}）",
    }


def _structured_query(cur, *, keyword: str, region: str, level: str,
                      date_from: str, date_to: str, category: str, limit: int) -> list[dict]:
    where = ["pv.published_date IS NOT NULL"]
    params: list[Any] = []
    if keyword:
        where.append("(pv.title ILIKE %s OR pv.main_content ILIKE %s OR pv.summary ILIKE %s)")
        params += [f"%{keyword}%"] * 3
    if date_from:
        where.append("pv.published_date >= %s")
        params.append(date_from)
    if date_to:
        where.append("pv.published_date <= %s")
        params.append(date_to)
    if category:
        where.append("(c.name ILIKE %s OR c.code ILIKE %s)")
        params += [f"%{category}%", f"%{category}%"]
    region_expr = ("COALESCE(r.name, pv.extra_attributes->>'province', "
                   "pv.extra_attributes->>'省', pv.extra_attributes->'sheet4_cells'->>'省')")
    if region:
        where.append(f"({region_expr} ILIKE %s OR pv.title ILIKE %s OR pv.issuer_name ILIKE %s)")
        params += [f"%{region}%"] * 3
    if level == "national":
        where.append(f"{region_expr} IS NULL")
    elif level == "local":
        where.append(f"{region_expr} IS NOT NULL")
    sql = f"""
        SELECT pv.id::text AS id, pv.title, pv.issuer_name, pv.document_number,
               pv.published_date, pv.summary, pv.main_content,
               rv.final_url, rv.content_sha256,
               {region_expr} AS region,
               CASE WHEN {region_expr} IS NULL THEN 'national' ELSE 'local' END AS level,
               c.name AS category
        FROM {SCHEMA}.policy_lib_policy_version pv
        LEFT JOIN {SCHEMA}.policy_lib_raw_document_version rv
               ON rv.id = pv.source_document_version_id
        LEFT JOIN {SCHEMA}.policy_lib_policy p ON p.id = pv.policy_id
        LEFT JOIN {SCHEMA}.policy_lib_category c ON c.id = p.primary_category_id
        LEFT JOIN {SCHEMA}.policy_lib_policy_region pr ON pr.policy_version_id = pv.id
        LEFT JOIN {SCHEMA}.policy_lib_region r ON r.id = pr.region_id
        WHERE {' AND '.join(where)}
        ORDER BY pv.published_date DESC NULLS LAST
        LIMIT %s
    """
    cur.execute(sql, tuple(params) + (limit,))
    out = []
    for row in cur.fetchall():
        out.append(_row_item(
            source_table=STRUCT_TABLE, id_=_text(row["id"]), title=_text(row["title"]),
            issuer=_text(row["issuer_name"]), doc_no=_text(row["document_number"]),
            published=_iso(row["published_date"]), summary=_text(row["summary"]),
            body=_text(row["main_content"]), url=_text(row["final_url"]),
            content_sha=_text(row["content_sha256"]), region=_text(row["region"]),
            level=_text(row["level"]), category=_text(row["category"]),
        ))
    return out


def _feed_query(cur, *, keyword: str, region: str, level: str,
                date_from: str, date_to: str, category: str, limit: int) -> list[dict]:
    where = [
        "a.tier IN ('national','local')",
        "a.category = ANY(%s)",
        "a.url IS NOT NULL AND a.url <> ''",
        "a.publish_date ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}'",
        "length(a.title) >= 6",
        "a.title NOT LIKE %s",
        "a.title NOT LIKE %s",
        "a.title NOT LIKE %s",
        "a.title NOT LIKE %s",
    ]
    params: list[Any] = [list(POLICY_CATEGORIES),
                         "%您访问的链接即将离开%", "%是否继续%", "%页面不存在%", "%404%"]
    if keyword:
        where.append("(a.title ILIKE %s OR a.summary_text ILIKE %s OR a.content_text ILIKE %s)")
        params += [f"%{keyword}%"] * 3
    if date_from:
        where.append("substr(a.publish_date,1,10)::date >= %s")
        params.append(date_from)
    if date_to:
        where.append("substr(a.publish_date,1,10)::date <= %s")
        params.append(date_to)
    if category:
        where.append("a.category ILIKE %s")
        params.append(f"%{category}%")
    if region:
        where.append("(a.source_name ILIKE %s OR a.source_department ILIKE %s OR a.title ILIKE %s)")
        params += [f"%{region}%"] * 3
    if level in ("national", "local"):
        where.append("a.tier = %s")
        params.append(level)
    sql = f"""
        SELECT a.id::text AS id, a.title, a.source_department, a.source_name,
               substr(a.publish_date,1,10)::date AS published_date,
               a.summary_text, a.content_text, a.url, a.content_hash,
               a.tier AS level, a.category
        FROM {FEED_TABLE} a
        WHERE {' AND '.join(where)}
        ORDER BY substr(a.publish_date,1,10)::date DESC NULLS LAST
        LIMIT %s
    """
    cur.execute(sql, tuple(params) + (limit,))
    out = []
    for row in cur.fetchall():
        issuer = _text(row["source_department"]) or _text(row["source_name"])
        region = _region_from_text(_text(row["source_name"]), _text(row["source_department"]),
                                   _text(row["title"]))
        out.append(_row_item(
            source_table=FEED_TABLE, id_=_text(row["id"]), title=_text(row["title"]),
            issuer=issuer, doc_no="", published=_iso(row["published_date"]),
            summary=_text(row["summary_text"]), body=_text(row["content_text"]),
            url=_text(row["url"]), content_sha=_text(row["content_hash"]),
            region=region, level=_text(row["level"]), category=_text(row["category"]),
        ))
    return out


def _verify(cur, items: list[dict]) -> None:
    """按 id 批量回读两表，校验标题/链接，更新 readback。"""
    by_table: dict[str, list[str]] = {}
    for item in items:
        by_table.setdefault(item["source_table"], []).append(item["id"])
    found: dict[tuple[str, str], tuple[str, str]] = {}
    ids = by_table.get(STRUCT_TABLE)
    if ids:
        cur.execute(
            f"""SELECT pv.id::text AS id, pv.title, rv.final_url
                FROM {SCHEMA}.policy_lib_policy_version pv
                LEFT JOIN {SCHEMA}.policy_lib_raw_document_version rv
                       ON rv.id = pv.source_document_version_id
                WHERE pv.id = ANY(%s::bigint[])""", (ids,))
        for row in cur.fetchall():
            found[(STRUCT_TABLE, str(row["id"]))] = (_text(row["title"]), _text(row["final_url"]))
    ids = by_table.get(FEED_TABLE)
    if ids:
        cur.execute(f"SELECT id::text AS id, title, url FROM {FEED_TABLE} WHERE id = ANY(%s::bigint[])",
                    (ids,))
        for row in cur.fetchall():
            found[(FEED_TABLE, str(row["id"]))] = (_text(row["title"]), _text(row["url"]))
    for item in items:
        hit = found.get((item["source_table"], item["id"]))
        if not hit:
            item["readback"], item["readback_detail"] = "FAIL", "DB 回读未命中该 id"
        elif hit[0] != item["title"] or (hit[1] and hit[1] != item["url"]):
            item["readback"], item["readback_detail"] = "FAIL", "DB 回读标题/链接不一致"
        else:
            item["readback"] = "PASS"
            item["readback_detail"] = f"DB 只读回读命中（{item['source_table']}）"


def query(*, keyword: str = "", region: str = "", level: str = "",
          date_from: str = "", date_to: str = "", category: str = "",
          limit: int = 50, include_feed: bool = True) -> dict[str, Any]:
    """只读查询政策库；返回 items/total_matched/coverage/field_gaps。"""
    limit = max(1, min(int(limit or 50), MAX_LIMIT))
    keyword = _text(keyword)
    region = _text(region)
    level = (level or "").strip().lower()
    conn = connect()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            items = _structured_query(cur, keyword=keyword, region=region, level=level,
                                      date_from=date_from, date_to=date_to,
                                      category=category, limit=limit)
            if include_feed:
                feed = _feed_query(cur, keyword=keyword, region=region, level=level,
                                   date_from=date_from, date_to=date_to,
                                   category=category, limit=limit)
                seen = {item["url"] for item in items if item["url"]}
                for item in feed:
                    if item["url"] and item["url"] in seen:
                        continue
                    items.append(item)
                    if item["url"]:
                        seen.add(item["url"])
            items.sort(key=lambda i: (i["published_at"], i["tier"]), reverse=True)
            items = items[:limit]
            _verify(cur, items)
    finally:
        conn.close()

    items.sort(key=lambda i: (i["published_at"], i["tier"]), reverse=True)
    tiers = {"L1": 0, "L2": 0, "L3": 0}
    for item in items:
        tiers[item["tier"]] = tiers.get(item["tier"], 0) + 1
    readback = {"PASS": 0, "FAIL": 0}
    for item in items:
        readback[item["readback"]] = readback.get(item["readback"], 0) + 1
    dates = [i["published_at"] for i in items if i["published_at"]]
    field_gaps = {
        "doc_no_missing": sum(1 for i in items if not i["doc_no"]),
        "issuer_missing": sum(1 for i in items if not i["issuer"]),
        "url_missing": sum(1 for i in items if not i["url"]),
        "region_missing": sum(1 for i in items if not i["region"]),
    }
    return {
        "success": True,
        "source": "146 vectordb policycrawlerdb（只读）",
        "tables": [STRUCT_TABLE, FEED_TABLE],
        "query": {"keyword": keyword, "region": region, "level": level,
                  "date_from": date_from, "date_to": date_to,
                  "category": category, "limit": limit},
        "date_range": (f"{min(dates)}~{max(dates)}" if dates else ""),
        "total_matched": len(items),
        "tier_counts": tiers,
        "readback_counts": readback,
        "field_gaps": field_gaps,
        "items": items,
        "note": "结构化库 document_number 当前全空（0/475），文号字段如实标注缺口；"
                "政策线只读，不写库、不自采。",
    }
