# -*- coding: utf-8 -*-
"""深度调研内部数据库层（MKT-002，2026-12-06）。

数据形态分流的第一层：结构化事实（车型参数、销量、公告）只读 146 `vectordb`，
不经过知识门户，也不联网。非结构化资料（研报、政策解读、口碑原声）仍走
`utils/kb_portal.py`；两层都没有才联网。

数据源（与竞品对标共用只读通道，本模块不修改竞品对标代码）：
- miit.ods_pz_base_info / miit.ods_pz_detail_info：工信部公告款型配置（车型参数、公告批次）
- public.new_car_monthly_sales_detail：车型月销量（上险零售口径，数据截止见返回）

价格：库内无可用现价表（public.rights_record 是旧副本，项目规则禁用当现价），
本层如实返回缺口，不拿旧数据冒充现价。

每条命中都带表名与 `RCPT-DB-*` 回执，报告按「DB 层」标注，便于逐条复核。
"""
from __future__ import annotations

import hashlib
import re
import threading
import time
from datetime import date, datetime
from typing import Any
from urllib.parse import quote

import psycopg2
import psycopg2.extras

from tools.miit_tools import HARD_PARAM_KEYS, _load_env

MIIT_BASE = "miit.ods_pz_base_info"
MIIT_DETAIL = "miit.ods_pz_detail_info"
SALES_TABLE = "public.new_car_monthly_sales_detail"
SALES_CALIBER = "上险（交强险）零售口径，单位辆"

MAX_MODELS_PER_QUERY = 2
MAX_SOURCES = 8
MAX_SALES_MONTHS = 24
MAX_MIIT_TRIMS = 2
MAX_SALES_YEARS = 2

# 结构化事实的检索词提示；含这些词的查询优先查库。
_STRUCTURED_HINTS = (
    "参数", "配置", "款型", "续航", "轴距", "尺寸", "整备质量", "电池", "电机", "功率",
    "扭矩", "排量", "油耗", "电耗", "销量", "月销", "交付量", "上险", "零售量",
    "价格", "售价", "指导价", "优惠", "上市", "公告", "工信部", "车型",
)
# 非结构化资料优先知识门户；出现这些词时不再先查库（政策解读/研报/口碑等）。
_UNSTRUCTURED_HINTS = (
    "研报", "研究报告", "行业报告", "深度报告", "趋势", "展望", "前景", "格局",
    "政策解读", "解读", "影响分析", "战略", "规划", "口碑", "评价", "车主",
    "访谈", "原声", "舆情", "投诉", "渗透率", "竞争格局",
)

_BRAND_ALIASES = {
    "埃安": "AION",
    "极氪": "ZEEKR",
    "小鹏": "XPENG",
    "蔚来": "NIO",
    "问界": "AITO",
    "零跑": "Leapmotor",
    "比亚迪": "BYD",
    "特斯拉": "Tesla",
}

_CATALOG_TTL_SECONDS = 300.0
_catalog_lock = threading.Lock()
_catalog_cache: dict[str, Any] = {"at": 0.0, "models": []}


class ResearchDbError(Exception):
    """内部数据库异常；kind ∈ unavailable|query，供报告显式告警。"""

    def __init__(self, kind: str, detail: str):
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail[:200]


def classify_query(query: str) -> str:
    """把检索词分成 structured（先查库）/ unstructured（先查知识门户）。

    规则顺序：出现研报/政策解读/口碑类词 → unstructured（即使同句有"销量"，
    因为它问的是解读而非事实）；否则出现参数/销量/公告类词 → structured；
    其余默认 unstructured（业务资料优先，符合既有 KB 第一道习惯）。
    """

    text = str(query or "")
    if any(hint in text for hint in _UNSTRUCTURED_HINTS):
        return "unstructured"
    if any(hint in text for hint in _STRUCTURED_HINTS):
        return "structured"
    return "unstructured"


def split_queries(queries: list[str]) -> tuple[list[str], list[str]]:
    structured: list[str] = []
    unstructured: list[str] = []
    for query in queries:
        (structured if classify_query(query) == "structured" else unstructured).append(query)
    return structured, unstructured


def _connect() -> psycopg2.extensions.connection:
    cfg = _load_env()
    if not cfg.get("NEW_CAR_PG_USER"):
        raise ResearchDbError("unavailable", "缺少 NEW_CAR_PG_USER（.env.new-car）")
    return psycopg2.connect(
        host=cfg.get("NEW_CAR_PG_HOST", "192.168.3.146"),
        port=int(cfg.get("NEW_CAR_PG_PORT", "5432")),
        dbname=cfg.get("NEW_CAR_PG_DATABASE", "vectordb"),
        user=cfg.get("NEW_CAR_PG_USER", ""),
        password=cfg.get("NEW_CAR_PG_PASSWORD", ""),
        connect_timeout=8,
        application_name="deep-research-db-layer",
    )


def _model_catalog() -> list[str]:
    """库内车型名清单（miit + 销量表去重并集），TTL 缓存；失败抛 ResearchDbError。"""

    now = time.time()
    with _catalog_lock:
        if _catalog_cache["models"] and now - float(_catalog_cache["at"]) < _CATALOG_TTL_SECONDS:
            return list(_catalog_cache["models"])
        conn = _connect()
        try:
            with conn.cursor() as cur:
                cur.execute(f"SELECT DISTINCT model_name FROM {MIIT_BASE}")
                names = {str(row[0]) for row in cur.fetchall() if row and row[0]}
                cur.execute(f"SELECT DISTINCT model FROM {SALES_TABLE}")
                names |= {str(row[0]) for row in cur.fetchall() if row and row[0]}
        except psycopg2.Error as exc:
            raise ResearchDbError("query", f"读取车型清单失败：{exc}") from exc
        finally:
            conn.close()
        models = sorted((name for name in names if len(name) >= 2), key=len, reverse=True)
        _catalog_cache.update({"at": now, "models": models})
        return list(models)


def _query_models(query: str, catalog: list[str], limit: int = MAX_MODELS_PER_QUERY) -> list[str]:
    """在查询词中识别库内车型名：长名优先，避免「L9」误命中「L9 Pro」等。"""

    text = str(query or "")
    for cn, en in _BRAND_ALIASES.items():
        if cn in text:
            text = text + " " + text.replace(cn, en)
    matched: list[str] = []
    for name in catalog:
        if name in matched:
            continue
        if name.lower() in text.lower():
            # 已经是某个已选长名的子串（如先选到「理想L9」，再遇「L9」）则跳过。
            if any(name in chosen for chosen in matched):
                continue
            matched.append(name)
        if len(matched) >= limit:
            break
    return matched


def _receipt(table: str, key: str) -> str:
    digest = hashlib.sha1(f"{table}|{key}".encode("utf-8")).hexdigest()[:10].upper()
    return f"RCPT-DB-{digest}"


def _iso(value: Any) -> str:
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y-%m-%d")
    return str(value or "")[:10]


def _miit_sources(cur: Any, model: str, max_trims: int = MAX_MIIT_TRIMS) -> list[dict[str, Any]]:
    """取一款车的公告款型与硬参数；按款型逐条返回，便于报告逐款引用。"""

    cur.execute(
        f"SELECT car_id, type_name, batch_no, create_time FROM {MIIT_BASE} "
        f"WHERE model_name = %s ORDER BY create_time DESC, type_name DESC LIMIT %s",
        (model, max_trims),
    )
    rows = cur.fetchall()
    if not rows:
        return []
    key_names = [name for names in HARD_PARAM_KEYS.values() for name in names]
    # 多款型一次批量取硬参数，避免每款型各发一条 detail 查询（N+1）。
    car_ids = [str(row.get("car_id") or "") for row in rows if row.get("car_id")]
    params_by_car: dict[str, dict[str, str]] = {}
    if car_ids:
        cur.execute(
            f"SELECT car_id, pz_name, pz_value FROM {MIIT_DETAIL} "
            f"WHERE car_id = ANY(%s) AND pz_name = ANY(%s)",
            (car_ids, key_names),
        )
        for item in cur.fetchall():
            params_by_car.setdefault(str(item["car_id"]), {}).setdefault(
                str(item["pz_name"]), str(item["pz_value"]))
    sources: list[dict[str, Any]] = []
    for row in rows:
        car_id = str(row.get("car_id") or "")
        params = params_by_car.get(car_id, {})
        type_name = str(row.get("type_name") or model)
        batch = str(row.get("batch_no") or "")
        as_of = _iso(row.get("create_time"))
        body = f"款型：{type_name}（car_id={car_id}）"
        if params:
            body += "；硬参数：" + "；".join(f"{name}={value}" for name, value in params.items())
        body += f"。数据来源：工信部公告款型配置（{MIIT_BASE} / {MIIT_DETAIL}）"
        sources.append({
            "title": f"工信部公告款型配置：{type_name}",
            "url": f"pg://vectordb/{MIIT_BASE}?model_name={quote(model)}&car_id={quote(car_id)}",
            "tier": "DB",
            "origin": "db",
            "as_of": as_of or date.today().isoformat(),
            "snippet": body[:600],
            "page_text": body,
            "table": MIIT_BASE,
            "receipt": _receipt(MIIT_BASE, f"{model}|{car_id}|{batch}"),
            "business_domain": "内部数据库",
            "batch": batch,
            "matched_query": "",
        })
    return sources


def _sales_sources(cur: Any, model: str, max_years: int = MAX_SALES_YEARS) -> list[dict[str, Any]]:
    """取一款车最近两年销量分段（同车型同月多行求和，上险零售口径）。"""

    cur.execute(
        f"SELECT year, month, sum(sales_volume) AS sales, max(import_batch) AS batch "
        f"FROM {SALES_TABLE} WHERE model = %s GROUP BY year, month "
        f"ORDER BY year DESC, month DESC LIMIT %s",
        (model, MAX_SALES_MONTHS),
    )
    rows = cur.fetchall()
    if not rows:
        return []
    by_year: dict[int, list[dict[str, Any]]] = {}
    for row in reversed(rows):
        by_year.setdefault(int(row["year"]), []).append(row)
    years = sorted(by_year)[-max_years:]
    sources: list[dict[str, Any]] = []
    for year in years:
        seg = by_year[year]
        points = "；".join(
            f"{int(row['year'])}-{int(row['month']):02d} {int(row['sales'] or 0)} 辆" for row in seg
        )
        total = sum(int(row["sales"] or 0) for row in seg)
        latest = seg[-1]
        batch = str(latest.get("batch") or "")
        body = (
            f"{model} {year} 年各月销量（{SALES_CALIBER}）：{points}；合计 {total} 辆；"
            f"最新月 {int(latest['year'])}-{int(latest['month']):02d}；"
            f"数据截止按库内批次 {batch or '—'}（数据口径与入库节奏，不代表缺失）"
        )
        sources.append({
            "title": f"库内月销量（上险零售）：{model} {year}年",
            "url": f"pg://vectordb/{SALES_TABLE}?model={quote(model)}&year={year}",
            "tier": "DB",
            "origin": "db",
            "as_of": f"{int(latest['year'])}-{int(latest['month']):02d}",
            "snippet": body[:600],
            "page_text": body,
            "table": SALES_TABLE,
            "receipt": _receipt(SALES_TABLE, f"{model}|{year}|{batch}"),
            "business_domain": "内部数据库",
            "batch": batch,
            "matched_query": "",
        })
    return sources


def _price_gap_queries(queries: list[str]) -> list[str]:
    return [q for q in queries if any(hint in q for hint in ("价格", "售价", "指导价", "优惠"))]


def execute_db_retrieval(
    queries: list[str],
    log: list[dict[str, Any]] | None = None,
    max_sources: int = MAX_SOURCES,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """内部数据库第一道检索（结构化事实）。返回 (sources, info)。

    info: {hits, warning, tables, status, gap, queries}
    - warning 非空表示库不可达/查询失败（报告显式告警）；
    - gap 记录库内确实缺的形态（如价格），不作为命中，也不编造来源。
    """

    started = time.time()
    queries = [str(q).strip() for q in queries if str(q).strip()]
    info: dict[str, Any] = {
        "hits": 0, "warning": None, "tables": [], "status": "empty",
        "gap": [], "queries": list(queries),
    }
    if not queries:
        return [], info
    try:
        catalog = _model_catalog()
    except ResearchDbError as exc:
        info["warning"] = f"内部数据库不可用（{exc.kind}）：{exc.detail}"
        info["status"] = "error"
        if log is not None:
            log.append({"stage": "db", "status": "error", "kind": exc.kind, "detail": exc.detail,
                        "queries": list(queries)})
        return [], info

    matched: dict[str, str] = {}
    for query in queries:
        for model in _query_models(query, catalog):
            matched.setdefault(model, query)
    if not matched:
        info["status"] = "no_entity"
        if log is not None:
            log.append({"stage": "db", "status": "empty", "detail": "库内未匹配到车型实体",
                        "queries": list(queries)})
        _record_price_gap(queries, info, log)
        return [], info

    sources: list[dict[str, Any]] = []
    tables: set[str] = set()
    seen: set[str] = set()
    conn = _connect()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            for model in matched:
                if len(sources) >= max_sources:
                    break
                for builder in (_miit_sources, _sales_sources):
                    try:
                        built = builder(cur, model)
                    except psycopg2.Error as exc:
                        raise ResearchDbError("query", f"{model} 查询失败：{exc}") from exc
                    for source in built:
                        if len(sources) >= max_sources:
                            break
                        key = f"{source['table']}|{source['title']}"
                        if key in seen:
                            continue
                        seen.add(key)
                        source["matched_query"] = matched[model]
                        sources.append(source)
                        tables.add(source["table"])
    except ResearchDbError as exc:
        info["warning"] = f"内部数据库查询失败（{exc.kind}）：{exc.detail}"
        info["status"] = "error"
        if log is not None:
            log.append({"stage": "db", "status": "error", "kind": exc.kind, "detail": exc.detail})
        return [], info
    finally:
        conn.close()

    info["hits"] = len(sources)
    info["tables"] = sorted(tables)
    info["status"] = "ok" if sources else "no_hit"
    if log is not None:
        log.append({
            "stage": "db", "status": "ok" if sources else "empty", "hits": len(sources),
            "tables": info["tables"], "models": sorted(matched),
            "elapsed_s": round(time.time() - started, 2), "queries": list(queries),
        })
    _record_price_gap(queries, info, log)
    return sources, info


def _record_price_gap(queries: list[str], info: dict[str, Any], log: list[dict[str, Any]] | None) -> None:
    price_queries = _price_gap_queries(queries)
    if not price_queries:
        return
    info["gap"].append("价格：库内无可用现价表（public.rights_record 为旧副本，禁用当现价）")
    if log is not None:
        log.append({
            "stage": "db", "status": "gap", "table": "price",
            "detail": "库内无可用现价表；旧 rights 副本禁用当现价，价格结论需另查权威源或联网",
            "queries": price_queries,
        })


def extend_db_retrieval(
    query: str,
    sources: list[dict[str, Any]],
    log: list[dict[str, Any]] | None = None,
    max_new: int = 2,
) -> int:
    """DAG 补证轮的 DB 入口：单查询再查库，新命中并入 sources（按表+车型去重）。"""

    hits, info = execute_db_retrieval([query], log, max_sources=max_new)
    existing = {f"{s.get('table')}|{s.get('title')}" for s in sources if s.get("origin") == "db"}
    added = 0
    for hit in hits:
        key = f"{hit.get('table')}|{hit.get('title')}"
        if key in existing:
            continue
        existing.add(key)
        hit["n"] = 0
        sources.append(hit)
        added += 1
    if added:
        for idx, item in enumerate(sources, start=1):
            item["n"] = idx
    if log is not None and not hits and info.get("status"):
        log.append({"stage": "db", "status": "empty", "detail": info.get("status"), "queries": [query]})
    return added
