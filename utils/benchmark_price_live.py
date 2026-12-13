# -*- coding: utf-8 -*-
"""S3 波3：价格三源 + 落地价的 146 库只读真源（开关隔离）。

三源严格分列，不合并、不跨源求中位数：
- ``dongchedi_owner_price``：``public.dongchedi_koubei`` 懂车帝车主自报
- ``user_submitted_price``：``public.autohome_koubei`` 汽车之家用户自报
- ``editor_market_price``：``public.terminal_price_4d_landing`` 16888 编辑行情
- ``landing_price``：由行情表 ``landing_price_wan``（含税/保险/上牌估算）给出低/中/高，
  ``estimate=true``，**不是票面成交价**。

粒度：月 × 级别 × 车型；目标月默认 2026-10，该车该列当月无样本时回退到最近有样本月，
``month_used``/``fallback`` 如实记录。只读连接：行情表走 ``user_insight_loader``，
口碑表走 ``vectordb``（与既有 fixtures 同口径）。
"""
from __future__ import annotations

import hashlib
import os
import re
from datetime import date
from pathlib import Path
from typing import Any

import psycopg2
from dotenv import dotenv_values, load_dotenv

from utils.price_normalization import parse_price_wan

ROOT = Path(__file__).resolve().parent.parent

TARGET_MONTH = "2026-10"
TERMINAL_TABLE = "public.terminal_price_4d_landing"
DCD_TABLE = "public.dongchedi_koubei"
AH_TABLE = "public.autohome_koubei"

COLUMNS = ("dongchedi_owner_price", "user_submitted_price", "editor_market_price")
COLUMN_TABLES = {
    "dongchedi_owner_price": DCD_TABLE,
    "user_submitted_price": AH_TABLE,
    "editor_market_price": TERMINAL_TABLE,
}
COLUMN_LABELS = {
    "dongchedi_owner_price": "懂车帝车主提交价",
    "user_submitted_price": "汽车之家用户自报成交价",
    "editor_market_price": "车主之家编辑行情价",
}

MISSING_MODEL = "表无此车型"
MISSING_MONTH = "无该月数据"
MISSING_SAMPLES = "样本量为 0"
MISSING_MAP = "表无此车型：miit 车系未匹配"

# 行情表口径：到店面议 / 质检异常 / 裸车价与指导价-优惠不自洽的行走不进样本。
EDITOR_QUALIFIER = ("discount_desc<>'到店面议' and qc_flag='ok' "
                    "and abs(guide_price_wan-coalesce(discount_wan,0)-deal_price_wan)<=0.02")


def _connect_loader():
    load_dotenv(ROOT / ".env")
    cfg = dotenv_values(ROOT / ".env")
    conn = psycopg2.connect(
        host=os.environ.get("NEW_CAR_PG_HOST", "192.168.3.146"), port=5432,
        dbname="vectordb", user=cfg["USER_INSIGHT_LOADER_USER"],
        password=cfg["USER_INSIGHT_LOADER_PASSWORD"], connect_timeout=8,
    )
    conn.set_session(readonly=True, autocommit=True)
    return conn


def _connect_vectordb():
    load_dotenv(ROOT / ".env.new-car")
    conn = psycopg2.connect(
        host=os.environ["NEW_CAR_PG_HOST"], port=os.environ["NEW_CAR_PG_PORT"],
        dbname=os.environ["NEW_CAR_PG_DATABASE"], user=os.environ["NEW_CAR_PG_USER"],
        password=os.environ["NEW_CAR_PG_PASSWORD"], connect_timeout=8,
    )
    conn.set_session(readonly=True, autocommit=True)
    return conn


def _percentile(ordered: list[float], q: float) -> float:
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * q
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction


def _stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "median": None, "p25": None, "p75": None}
    ordered = sorted(values)
    return {
        "n": len(ordered),
        "median": round(_percentile(ordered, 0.5), 2),
        "p25": round(_percentile(ordered, 0.25), 2),
        "p75": round(_percentile(ordered, 0.75), 2),
    }


def _month(value: Any) -> str:
    text = str(value or "").strip()
    match = re.match(r"(\d{4})-(\d{2})", text)
    return f"{match.group(1)}-{match.group(2)}" if match else ""


def _date_part(value: Any) -> str:
    text = str(value or "").strip()
    return text[:10] if len(text) >= 10 else text


def _pick_month(rows: list[dict[str, Any]], target: str) -> tuple[str, bool, list[str]]:
    months = sorted({row["month"] for row in rows if row.get("month")})
    if not months:
        return "", False, []
    if target in months:
        return target, False, months
    return months[-1], True, months


def _dcd_rows(cur, model: str, series_id: str) -> list[dict[str, Any]]:
    predicate, params = "carname ilike %s", [f"%{model}%"]
    if series_id:
        predicate, params = "series_id_input=%s or carname ilike %s", [int(series_id), f"%{model}%"]
    cur.execute(f"""
        select buyprice, bought_date, buyplace, collected_at
        from {DCD_TABLE} where {predicate}
    """, params)
    return [{"raw": raw, "month": _month(bought), "as_of": _date_part(collected)}
            for raw, bought, _place, collected in cur.fetchall()]


def _ah_rows(cur, model: str, series_id: str) -> list[dict[str, Any]]:
    predicate, params = "carname ilike %s", [f"%{model}%"]
    if series_id:
        predicate, params = "series_id_input=%s or carname ilike %s", [int(series_id), f"%{model}%"]
    cur.execute(f"""
        select buyprice, bought_date, collected_at
        from {AH_TABLE} where {predicate}
    """, params)
    return [{"raw": raw, "month": _month(bought), "as_of": _date_part(collected)}
            for raw, bought, collected in cur.fetchall()]


def _editor_rows(cur, series: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    cur.execute(f"""
        select month, count(*) from {TERMINAL_TABLE} where series=%s group by 1
    """, (series,))
    total_by_month = {_month(month): int(count or 0) for month, count in cur.fetchall()}
    cur.execute(f"""
        select month, city, trim, guide_price_wan, discount_wan, deal_price_wan,
               landing_price_wan, imported_at
        from {TERMINAL_TABLE}
        where series=%s and {EDITOR_QUALIFIER}
    """, (series,))
    rows = []
    for month, city, trim, guide, discount, deal, landing, imported in cur.fetchall():
        deal_wan = parse_price_wan(deal)
        if deal_wan is None:
            continue
        rows.append({
            "month": _month(month), "city": str(city or ""), "trim": str(trim or ""),
            "deal_wan": deal_wan, "landing_wan": parse_price_wan(landing),
            "guide_wan": parse_price_wan(guide), "discount_wan": parse_price_wan(discount),
            "as_of": _date_part(imported),
        })
    cur.execute(f"""
        select count(*) from {TERMINAL_TABLE}
        where series like %s and series <> %s
    """, (f"%{series}%", series))
    dirty = int(cur.fetchone()[0] or 0)
    return rows, {"city_prefixed_series_rows": dirty,
                  "total_by_month": total_by_month,
                  "total_rows": sum(total_by_month.values())}


def _quality_rows(rows: list[dict[str, Any]], month: str, field: str) -> tuple[list[float], int]:
    """返回（当月可解析样本, 当月总行数）；总行数是分母。"""

    month_rows = [row for row in rows if row["month"] == month]
    values = [row[field] for row in month_rows if row.get(field) is not None]
    return values, len(month_rows)


def _receipt(tag: str, model: str, month: str, n: int, fingerprint: str) -> str:
    return f"R-PRICE3-{tag}-{model}-{month.replace('-', '')}-{n}-{fingerprint[:8]}"


def _fingerprint(rows: list[dict[str, Any]], fields: tuple[str, ...]) -> str:
    lines = ["|".join(str(row.get(field, "")) for field in fields) for row in rows]
    lines.sort()
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:16]


def _column_block(
    column: str,
    model: str,
    rows: list[dict[str, Any]],
    field: str,
    target: str,
    *,
    absent: bool,
    total_by_month: dict[str, int] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    month, fallback, months = _pick_month(rows, target)
    if not rows:
        reason = MISSING_MODEL if absent else MISSING_SAMPLES
        return {
            "n": 0, "denominator": (total_by_month or {}).get(target, 0),
            "median": None, "p25": None, "p75": None,
            "median_wan": None, "p25_wan": None, "p75_wan": None, "window": "",
            "month_used": "", "fallback": False, "available_months": [],
            "as_of": "", "missing_reason": reason, "source_table": COLUMN_TABLES[column],
            "receipt_id": "", "alltime": {"n": 0, "median": None},
            **(extra or {}),
        }
    values, month_rows = _quality_rows(rows, month, field)
    denominator = (total_by_month or {}).get(month, month_rows)
    stats = _stats(values)
    alltime = _stats([row[field] for row in rows if row.get(field) is not None])
    block = {
        "n": stats["n"], "denominator": denominator,
        "median": stats["median"], "p25": stats["p25"], "p75": stats["p75"],
        # 与 fixtures/price-receipts.json 兼容的别名，供判定表/报告直接复用
        "median_wan": stats["median"], "p25_wan": stats["p25"], "p75_wan": stats["p75"],
        "window": month, "month_used": month, "fallback": fallback, "available_months": months,
        "as_of": max((row["as_of"] for row in rows if row["month"] == month), default=""),
        "source_table": COLUMN_TABLES[column],
        "alltime": {"n": alltime["n"], "median": alltime["median"]},
        **(extra or {}),
    }
    if stats["n"]:
        block["receipt_id"] = _receipt(
            {"dongchedi_owner_price": "DCD", "user_submitted_price": "AH",
             "editor_market_price": "XL"}[column],
            model, month, stats["n"], _fingerprint(rows, ("month", field)),
        )
        block["missing_reason"] = ""
    else:
        block["receipt_id"] = ""
        block["missing_reason"] = MISSING_SAMPLES
    return block


def _landing_block(model: str, editor_rows: list[dict[str, Any]], editor: dict[str, Any]) -> dict[str, Any]:
    month = editor.get("month_used") or ""
    month_rows = [row for row in editor_rows if row["month"] == month]
    values = [row["landing_wan"] for row in month_rows if row.get("landing_wan") is not None]
    stats = _stats(values)
    if not stats["n"]:
        return {
            "n": 0, "denominator": editor.get("denominator") or len(month_rows),
            "month_used": month,
            "low": None, "mid": None, "high": None,
            "missing_reason": editor.get("missing_reason") or MISSING_SAMPLES,
            "params": {}, "receipt_id": "", "as_of": "",
        }
    params = {
        "estimate": True,
        "method": "p25/p50/p75 of public.terminal_price_4d_landing.landing_price_wan",
        "month": month,
        "n": stats["n"],
        "denominator": editor.get("denominator") or len(month_rows),
        "included_fees": ["购置税(估算)", "保险(估算)", "上牌费(估算)"],
        "is_invoice_price": False,
        "qualifier": EDITOR_QUALIFIER,
        "caveats": "库内 landing_price_wan 为 16888 行情推算，仅供估算，不是票面成交价",
    }
    return {
        "n": stats["n"], "denominator": editor.get("denominator") or len(month_rows),
        "month_used": month,
        "low": stats["p25"], "mid": stats["median"], "high": stats["p75"],
        "params": params, "as_of": max((row["as_of"] for row in month_rows), default=""),
        "receipt_id": _receipt("LAND", model, month, stats["n"],
                               _fingerprint(month_rows, ("month", "city", "trim", "landing_wan"))),
        "missing_reason": "",
    }


def _resolve_series(cur, model: str, series_id: str) -> dict[str, Any]:
    if series_id:
        cur.execute("""
            select series_id, series_name, vehicle_class from miit.autohome_newcar_specs
            where series_id=%s limit 1
        """, (int(series_id),))
        row = cur.fetchone()
        if row:
            return {"matched": True, "series_id": str(row[0]),
                    "series_name": row[1], "vehicle_class": row[2] or "", "how": "series_id"}
    cur.execute("""
        select series_id, series_name, vehicle_class from miit.autohome_newcar_specs
        where series_name=%s limit 1
    """, (model,))
    row = cur.fetchone()
    if row:
        return {"matched": True, "series_id": str(row[0]),
                "series_name": row[1], "vehicle_class": row[2] or "", "how": "series_name"}
    return {"matched": False, "series_id": "", "series_name": "", "vehicle_class": "", "how": ""}


def collect_price_wave3(pool, target_month: str = TARGET_MONTH) -> dict[str, Any]:
    """按「月 × 级别 × 车型」采集三源价格与落地价估算（只读）。"""

    loader = _connect_loader()
    vectordb = _connect_vectordb()
    loader_cur = loader.cursor()
    v_cur = vectordb.cursor()
    payload: dict[str, Any] = {
        "generated_at": date.today().isoformat(),
        "target_month": target_month,
        "rule": ("三源分列不合并；中位数只在同列内计算；月内无样本回退最近有样本月并标记；"
                 "落地价为 estimate，不是票面成交价"),
        "tables": {"dongchedi": DCD_TABLE, "autohome": AH_TABLE, "editor": TERMINAL_TABLE},
        "models": {},
    }
    try:
        for member in pool.members:
            model = member.name
            mapping = _resolve_series(v_cur, model, member.series_id)
            block: dict[str, Any] = {"mapping": mapping, "target_month": target_month,
                                     "columns": {}, "landing": {}, "quality": {}}
            if not mapping["matched"]:
                for column in COLUMNS:
                    block["columns"][column] = {
                        "n": 0, "denominator": 0, "median": None, "p25": None, "p75": None,
                        "median_wan": None, "p25_wan": None, "p75_wan": None, "window": "",
                        "month_used": "", "fallback": False, "available_months": [],
                        "as_of": "", "missing_reason": MISSING_MAP,
                        "source_table": COLUMN_TABLES[column], "receipt_id": "",
                        "alltime": {"n": 0, "median": None},
                    }
                block["landing"] = {"n": 0, "low": None, "mid": None, "high": None,
                                    "missing_reason": MISSING_MAP, "params": {}, "receipt_id": ""}
                payload["models"][model] = block
                continue

            series = mapping["series_name"]
            dcd_rows = _dcd_rows(v_cur, model, mapping["series_id"])
            for row in dcd_rows:
                row["price_wan"] = parse_price_wan(row["raw"])
            ah_rows = _ah_rows(v_cur, model, mapping["series_id"])
            for row in ah_rows:
                row["price_wan"] = parse_price_wan(row["raw"])
            editor_rows, quality = _editor_rows(loader_cur, series)
            block["quality"] = quality

            block["columns"]["dongchedi_owner_price"] = _column_block(
                "dongchedi_owner_price", model, dcd_rows, "price_wan", target_month, absent=False)
            block["columns"]["user_submitted_price"] = _column_block(
                "user_submitted_price", model, ah_rows, "price_wan", target_month, absent=False)
            block["columns"]["editor_market_price"] = _column_block(
                "editor_market_price", model, editor_rows, "deal_wan", target_month,
                absent=quality["total_rows"] == 0,
                total_by_month=quality["total_by_month"])
            block["landing"] = _landing_block(
                model, editor_rows, block["columns"]["editor_market_price"])
            payload["models"][model] = block
    finally:
        loader.close()
        vectordb.close()
    return payload
