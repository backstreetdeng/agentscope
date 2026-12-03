# -*- coding: utf-8 -*-
"""新鲜度账：每张核心表记录“最新数据月”与“按节奏应到月”，落后即标记。

月度数据的应到月 = 当前月的前一个月（当月数据通常尚未完整）。
不能用“批次日期”代替业务数据月；批次只说明什么时候导入。
"""
from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path
from typing import Any, Callable

from . import datacard
from .pipeline import month_shift, months_between

MARKET_DB = Path(__file__).resolve().parents[1] / "db" / "market.db"


def _pg_month(conn, sql: str, column: str = "m") -> str | None:
    with conn.cursor() as cur:
        cur.execute(sql)
        row = cur.fetchone()
    return row[0] if row and row[0] else None


def _probe_legacy(conn) -> str | None:
    return _pg_month(conn, "SELECT to_char(max(sales_month),'YYYY-MM') FROM public.new_car_monthly_sales")


def _probe_energy(conn) -> str | None:
    return _pg_month(conn, "SELECT to_char(max(sales_month),'YYYY-MM') FROM public.new_car_monthly_sales_by_energy")


def _probe_province(conn) -> str | None:
    if not MARKET_DB.exists():
        return None
    query = ("SELECT max(ym) FROM indicators_raw WHERE source='PROVINCE_WORKBOOK_BY_PROVINCE_V1'")
    with sqlite3.connect(str(MARKET_DB)) as local:
        row = local.execute(query).fetchone()
    return row[0] if row and row[0] else None


def _probe_detail(conn) -> str | None:
    return _pg_month(
        conn,
        "SELECT to_char(max(make_date(year, month, 1)),'YYYY-MM') FROM public.new_car_monthly_sales_detail",
    )


def _probe_gasgoo(conn) -> str | None:
    return _pg_month(conn, "SELECT max(period)::text FROM external_data.car_model_sales")


def _probe_autohome(conn) -> str | None:
    return _pg_month(conn, "SELECT to_char(max(collected_at),'YYYY-MM') FROM public.autohome_koubei")


def _probe_dongchedi(conn) -> str | None:
    return _pg_month(conn, "SELECT to_char(max(collected_at),'YYYY-MM') FROM public.dongchedi_koubei")


def _probe_reputation(conn) -> str | None:
    batch = _pg_month(conn, "SELECT max(import_batch) FROM public.new_car_reputation_review_tag")
    if batch and len(batch) >= 6 and batch[:6].isdigit():
        return f"{batch[:4]}-{batch[4:6]}"
    return None


def _probe_policy(conn) -> str | None:
    return _pg_month(conn, "SELECT to_char(max(updated_at),'YYYY-MM') FROM external_data.policy_event")


def _probe_knowledge(conn) -> str | None:
    return _pg_month(conn, "SELECT to_char(max(fetched_at),'YYYY-MM') FROM knowledge.documents")


def _probe_user_research(conn) -> str | None:
    return _pg_month(conn, "SELECT to_char(max(created_at),'YYYY-MM') FROM user_insight.interview")


PROBES: dict[str, Callable[[Any], str | None]] = {
    "sales_model_legacy": _probe_legacy,
    "sales_model_energy": _probe_energy,
    "sales_province_retail": _probe_province,
    "sales_model_detail": _probe_detail,
    "sales_gasgoo": _probe_gasgoo,
    "koubei_autohome": _probe_autohome,
    "koubei_dongchedi": _probe_dongchedi,
    "reputation_tags": _probe_reputation,
    "policy_event": _probe_policy,
    "knowledge_docs": _probe_knowledge,
    "user_research": _probe_user_research,
}


def expected_month(cadence: str, today: date | None = None) -> str | None:
    if cadence != "monthly":
        return None
    today = today or date.today()
    return month_shift(f"{today:%Y-%m}", -1)


def compute_freshness(conn, cards: list[dict[str, Any]], today: date | None = None,
                      refresh: bool = True) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for card in cards:
        if card.get("status") == "deprecated":
            continue
        cadence = card.get("cadence") or "monthly"
        latest = card.get("latest_data_month")
        if refresh and card["card_id"] in PROBES:
            try:
                probed = PROBES[card["card_id"]](conn)
            except Exception as exc:  # noqa: BLE001 - 权限/表缺失不中断其他卡
                probed = None
                note_suffix = f"；探测失败：{type(exc).__name__}"
            else:
                note_suffix = ""
            if probed:
                latest = probed
                if probed != card.get("latest_data_month"):
                    datacard.update_card_latest(conn, card["card_id"], probed)
        else:
            note_suffix = ""
        expected = expected_month(cadence, today)
        lag = 0
        stale = None
        if expected and latest:
            lag = max(0, months_between(expected, latest))
            stale = lag > 0
        rows.append({
            "table_name": card["target_table"],
            "card_id": card["card_id"],
            "cadence": cadence,
            "latest_data_month": latest,
            "expected_month": expected,
            "lag_months": lag if expected and latest else None,
            "is_stale": stale,
            "note": (card.get("notes") or "") + note_suffix,
        })
    return _dedupe_by_table(rows)


def _dedupe_by_table(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """一张表可能被多张卡指向（如标准 5 字段与上险明细同表），按表名合并。"""
    merged: dict[str, dict[str, Any]] = {}
    for row in rows:
        table = row["table_name"]
        current = merged.get(table)
        if current is None:
            merged[table] = dict(row)
            continue
        cards = f"{current['card_id']}、{row['card_id']}"
        lag = max(current.get("lag_months") or 0, row.get("lag_months") or 0)
        if lag > (current.get("lag_months") or 0):
            merged[table] = dict(row)
        merged[table]["lag_months"] = lag if lag else current.get("lag_months")
        merged[table]["is_stale"] = bool(lag) if (current.get("is_stale") is not None
                                                   or row.get("is_stale") is not None) else None
        merged[table]["note"] = f"多张卡指向本表：{cards}；{merged[table].get('note') or ''}"
    return list(merged.values())
