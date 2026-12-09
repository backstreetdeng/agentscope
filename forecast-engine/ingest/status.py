# -*- coding: utf-8 -*-
"""数据源三方对账：数据源卡（登记）↔ 实际表（探测）↔ 消费方声明（consumers.py）。

设计动机（同一类事故已发生五次）：
    新数据进来了，但消费方不知道。卡只记「我是什么」，不记「谁在读我」；
    消费方把表名写死，读完不校验口径与新鲜度；「哪个更新」靠时间戳判断，
    而时间戳新不等于口径对、覆盖全。

判表原则（与本文件、DATA-STATUS.md、选表代码保持一致）：
    看**口径 + 覆盖**，不看「谁的时间戳更新」。
    2026-08 截止的 8 款车表，覆盖窄、口径来源依赖派生；
    2026-05 截止的 1,580 款车明细表，覆盖宽、口径链完整（上险/零售）。
    批发（external_data.car_model_sales）与零售/上险不可互换。

三方不一致时的处理：
- 卡登记最新月 ≠ 实际表最新月 → 卡过期，错误；
- 实际表最新月 < 消费方声明下限 → 数据契约不满足，错误（禁止静默读旧表）；
- 卡登记口径 ≠ 消费方要求口径 → 错口径，错误；
- 表不可探测（无权限/不存在）→ 归属待定，只能报「无法核对」，不能当成健康。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

from . import consumers, freshness, pipeline

MARKET_DB = Path(__file__).resolve().parents[1] / "db" / "market.db"
STATUS_PATH = Path(__file__).resolve().parents[2] / "DATA-STATUS.md"

HEALTHY = "健康"
STALE = "过期"
UNDETERMINED = "归属待定"
UNUSED = "无人使用"
STATE_ORDER = {STALE: 0, UNDETERMINED: 1, UNUSED: 2, HEALTHY: 3}


# 每张表一条探测语句，统一返回 (rows, models, min_month, max_month).
TABLE_PROBES: dict[str, str] = {
    "public.new_car_monthly_sales": (
        "SELECT count(*), count(DISTINCT model), "
        "to_char(min(sales_month),'YYYY-MM'), to_char(max(sales_month),'YYYY-MM') "
        "FROM public.new_car_monthly_sales"
    ),
    "public.new_car_monthly_sales_by_energy": (
        "SELECT count(*), count(DISTINCT model), "
        "to_char(min(sales_month),'YYYY-MM'), to_char(max(sales_month),'YYYY-MM') "
        "FROM public.new_car_monthly_sales_by_energy"
    ),
    "public.new_car_monthly_sales_detail": (
        "SELECT count(*), count(DISTINCT model), "
        "to_char(min(make_date(year, month, 1)),'YYYY-MM'), "
        "to_char(max(make_date(year, month, 1)),'YYYY-MM') "
        "FROM public.new_car_monthly_sales_detail"
    ),
    "external_data.car_model_sales": (
        "SELECT count(*), count(DISTINCT model_name), min(period)::text, max(period)::text "
        "FROM external_data.car_model_sales"
    ),
    "public.autohome_koubei": (
        "SELECT count(*), count(DISTINCT carname), "
        "to_char(min(collected_at),'YYYY-MM'), to_char(max(collected_at),'YYYY-MM') "
        "FROM public.autohome_koubei"
    ),
    "public.dongchedi_koubei": (
        "SELECT count(*), count(DISTINCT carname), "
        "to_char(min(collected_at),'YYYY-MM'), to_char(max(collected_at),'YYYY-MM') "
        "FROM public.dongchedi_koubei"
    ),
    "public.new_car_reputation_review_tag": (
        "SELECT count(*), count(DISTINCT model), NULL, max(import_batch) "
        "FROM public.new_car_reputation_review_tag"
    ),
    "external_data.policy_event": (
        "SELECT count(*), NULL, to_char(min(updated_at),'YYYY-MM'), "
        "to_char(max(updated_at),'YYYY-MM') FROM external_data.policy_event"
    ),
    "external_data.policy_document": (
        "SELECT count(*), NULL, to_char(min(publish_date),'YYYY-MM'), "        "to_char(max(publish_date),'YYYY-MM') FROM external_data.policy_document"
    ),
    "knowledge.documents": (
        "SELECT count(*), NULL, to_char(min(fetched_at),'YYYY-MM'), "
        "to_char(max(fetched_at),'YYYY-MM') FROM knowledge.documents"
    ),
    "user_insight.interview": (
        "SELECT count(*), count(DISTINCT vehicle_model), "
        "to_char(min(created_at),'YYYY-MM'), to_char(max(created_at),'YYYY-MM') "
        "FROM user_insight.interview"
    ),
    "bci.archive": (
        "SELECT count(*), count(DISTINCT interview_id), "
        "to_char(min(generated_at),'YYYY-MM'), to_char(max(generated_at),'YYYY-MM') "
        "FROM bci.archive"
    ),
    "miit.ods_pz_detail_info": "SELECT count(*), NULL, NULL, NULL FROM miit.ods_pz_detail_info",
    # 属主 market_mcp_reader；2026-12-02 已授 vectordb 与 user_insight_loader SELECT，两账号探测均可通。
    "policy_record": (
        "SELECT count(*), count(DISTINCT NULLIF(province, '')), "
        "to_char(min(monitor_date),'YYYY-MM'), to_char(max(monitor_date),'YYYY-MM') "
        "FROM public.policy_record"
    ),
    "external_data.observation_raw": (
        "SELECT count(*), count(DISTINCT variable_id), "
        "to_char(max(retrieved_at::timestamptz),'YYYY-MM'), "
        "to_char(max(retrieved_at::timestamptz),'YYYY-MM') "
        "FROM external_data.observation_raw"
    ),
    "external_data.cpca_maker_rank": (
        "SELECT count(*), count(DISTINCT maker), min(period)::text, max(period)::text "
        "FROM external_data.cpca_maker_rank"
    ),
    "external_data.xl16888_model_sales_monthly": (
        "SELECT count(*), count(DISTINCT model_id), min(period)::text, max(period)::text "
        "FROM external_data.xl16888_model_sales_monthly"
    ),
    "bci.comment_item": "SELECT count(*), NULL, NULL, NULL FROM bci.comment_item",
    "bci.mp_article": (
        "SELECT count(*), NULL, "
        "to_char(min(publish_time),'YYYY-MM'), to_char(max(publish_time),'YYYY-MM') "
        "FROM bci.mp_article"
    ),
    "bci.comment_task": (
        "SELECT count(*), count(DISTINCT platform), "
        "to_char(max(requested_at),'YYYY-MM'), to_char(max(finished_at),'YYYY-MM') "
        "FROM bci.comment_task"
    ),
    "bci.daily_plan": (
        "SELECT count(*), NULL, to_char(max(created_at),'YYYY-MM'), "
        "to_char(max(created_at),'YYYY-MM') FROM bci.daily_plan"
    ),
    "bci.report": (
        "SELECT count(*), NULL, to_char(max(created_at),'YYYY-MM'), "
        "to_char(max(created_at),'YYYY-MM') FROM bci.report"
    ),
}

# MySQL 表（腾讯云，不在 146 PG）：连接参数从配置取，缺参数时报“未配置凭据”，不伪造行数。
# 探测 = 行数 + 最后写入时间；时间列名按候选顺序从 information_schema 解析（说明未给确切列名）。
MYSQL_PROBES: dict[str, dict[str, Any]] = {
    "price_monitor.ledger": {
        "prefix": "PRICE_MONITOR_MYSQL", "database": "price_monitor", "table": "ledger",
        "time_columns": ("updated_at", "collected_at", "created_at", "crawl_time", "insert_time"),
    },
    "price_monitor.search_log": {
        "prefix": "PRICE_MONITOR_MYSQL", "database": "price_monitor", "table": "search_log",
        "time_columns": ("searched_at", "created_at", "updated_at", "query_time"),
    },
    "price_monitor.keyword_dict": {
        # 说明称配置表、规模小，未给时间列；无时间列时只核对行数。
        "prefix": "PRICE_MONITOR_MYSQL", "database": "price_monitor", "table": "keyword_dict",
        "time_columns": (),
    },
    "mp_task.mp_backfill_task": {
        "prefix": "MP_TASK_MYSQL", "database": "mp_task", "table": "mp_backfill_task",
        "time_columns": ("updated_at", "created_at", "created_time", "requested_at"),
    },
}

# 需要 loader 账号探测的表（vectordb 无 SELECT）。
LOADER_TABLES = {"external_data.policy_document"}


def _probe_result(values: tuple | None, error: str | None = None) -> dict[str, Any]:
    if error:
        return {"rows": None, "models": None, "min_month": None, "max_month": None,
                "error": error}
    rows, models, min_month, max_month = values
    return {
        "rows": int(rows) if rows is not None else None,
        "models": int(models) if models is not None else None,
        "min_month": _month_text(min_month),
        "max_month": _month_text(max_month),
        "error": None,
    }


def _month_text(value: Any) -> str | None:
    """批次号（20261111T113525）也要归一到 YYYY-MM，避免被当成“月份不同”。"""
    if not value:
        return None
    text = str(value)
    if re.match(r"^\d{4}-\d{2}$", text):
        return text
    match = re.match(r"^(\d{4})(\d{2})", text)
    return f"{match.group(1)}-{match.group(2)}" if match else text


def _probe_local_sqlite(table: str) -> dict[str, Any]:
    if not MARKET_DB.exists():
        return _probe_result(None, f"本地库不存在：{MARKET_DB}")
    source = "PROVINCE_WORKBOOK_BY_PROVINCE_V1"
    try:
        with sqlite3.connect(str(MARKET_DB)) as local:
            total = local.execute(
                "SELECT count(*) FROM indicators_raw WHERE source=?", (source,)
            ).fetchone()[0]
            low, high = local.execute(
                "SELECT min(ym), max(ym) FROM indicators_raw WHERE source=?", (source,)
            ).fetchone()
        return _probe_result((total, None, low, high))
    except Exception as exc:  # noqa: BLE001 - 本地库缺失不拖垮整表
        return _probe_result(None, f"{type(exc).__name__}: {str(exc)[:80]}")


def _probe_sqlite_target(table: str) -> dict[str, Any]:
    """sqlite:// 目标：只认显式路径；远程 146 的库需配置挂载路径，不回落 market.db。"""
    rest = table[len("sqlite://"):]
    cfg = {}
    try:
        from .datacard import load_env

        cfg = load_env()
    except Exception:  # noqa: BLE001
        pass
    path = os.environ.get("WE_MP_RSS_SQLITE_PATH") or cfg.get("WE_MP_RSS_SQLITE_PATH")
    if not path:
        return _probe_result(
            None, f"未配置：远程 SQLite（{rest}），请设置 WE_MP_RSS_SQLITE_PATH 指向 146 上的 articles 库"
        )
    try:
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as local:
            total = local.execute("SELECT count(*) FROM articles").fetchone()[0]
        return _probe_result((total, None, None, None))
    except Exception as exc:  # noqa: BLE001
        return _probe_result(None, f"{type(exc).__name__}: {str(exc)[:80]}")


def _mysql_time_column(cur, database: str, table: str, candidates: tuple[str, ...]) -> str | None:
    """从 information_schema 找时间列；优先用候选名，否则取第一个 datetime/timestamp/date 列。"""
    cur.execute(
        "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s "
        "AND DATA_TYPE IN ('datetime','timestamp','date') ORDER BY ORDINAL_POSITION",
        (database, table),
    )
    columns = [row[0] for row in cur.fetchall()]
    for name in candidates:
        if name in columns:
            return name
    return columns[0] if columns else None


def _probe_mysql(table: str) -> dict[str, Any]:
    spec = MYSQL_PROBES[table]
    prefix = spec["prefix"]
    try:
        from .datacard import load_env

        cfg = load_env()
    except Exception:  # noqa: BLE001
        cfg = {}
    def get(key: str, default: str = "") -> str:
        return os.environ.get(f"{prefix}_{key}") or cfg.get(f"{prefix}_{key}") or default

    host, user, password = get("HOST"), get("USER"), get("PASSWORD")
    database = get("DATABASE", spec["database"])
    port = int(get("PORT", "3306") or 3306)
    missing = [f"{prefix}_{k}" for k, v in (("HOST", host), ("USER", user), ("PASSWORD", password)) if not v]
    if missing:
        return _probe_result(None, "未配置凭据：缺少 " + "/".join(missing))
    try:
        import pymysql  # type: ignore
    except Exception:  # noqa: BLE001
        return _probe_result(None, "未配置：缺少 MySQL 驱动 pymysql")
    try:
        conn = pymysql.connect(host=host, port=port, user=user, password=password,
                               database=database, charset="utf8mb4",
                               connect_timeout=5, read_timeout=8)
        try:
            with conn.cursor() as cur:
                target = f"`{database}`.`{spec['table']}`"
                cur.execute(f"SELECT COUNT(*) FROM {target}")
                total = cur.fetchone()[0]
                latest = None
                column = _mysql_time_column(cur, database, spec["table"],
                                            spec.get("time_columns") or ())
                if column:
                    cur.execute(
                        f"SELECT DATE_FORMAT(MAX(`{column}`), '%Y-%m-%d %H:%i:%s') "
                        f"FROM {target}"
                    )
                    row = cur.fetchone()
                    latest = row[0] if row else None
        finally:
            conn.close()
        return _probe_result((total, None, latest, latest))
    except Exception as exc:  # noqa: BLE001
        return _probe_result(None, f"{type(exc).__name__}: {str(exc)[:80]}")


class ProbeCache:
    """一次运行内复用连接，避免每张表都新建连接。"""

    def __init__(self, conn) -> None:
        self._conn = conn
        self._loader = None
        self._results: dict[str, dict[str, Any]] = {}

    def close(self) -> None:
        if self._loader is not None:
            try:
                self._loader.close()
            except Exception:  # noqa: BLE001
                pass
            self._loader = None

    def _loader_conn(self):
        if self._loader is None:
            from . import datacard

            self._loader = datacard.connect_loader(readonly=True)
        return self._loader

    def probe(self, table: str) -> dict[str, Any]:
        if table in self._results:
            return self._results[table]
        if table.startswith("sqlite://"):
            result = _probe_sqlite_target(table)
        elif "#" in table:
            result = _probe_local_sqlite(table)
        elif table in MYSQL_PROBES:
            result = _probe_mysql(table)
        else:
            sql = TABLE_PROBES.get(table)
            if not sql:
                result = _probe_result(None, "未登记探测语句")
            else:
                conn = self._loader_conn() if table in LOADER_TABLES else self._conn
                try:
                    with conn.cursor() as cur:
                        cur.execute(sql)
                        result = _probe_result(cur.fetchone())
                except Exception as exc:  # noqa: BLE001 - 单表失败不中断
                    try:
                        conn.rollback()
                    except Exception:  # noqa: BLE001
                        pass
                    result = _probe_result(None, f"{type(exc).__name__}: {str(exc)[:80]}")
        self._results[table] = result
        return result


def _state(card: dict, probe: dict, lag: int | None) -> tuple[str, str]:
    if probe.get("error"):
        return UNDETERMINED, probe["error"]
    if lag is not None and lag > 0:
        return STALE, f"落后应到月 {lag} 个月"
    if not card.get("consumed_by"):
        return UNUSED, "没有登记任何消费方"
    if not card.get("caliber_kind"):
        return UNDETERMINED, "口径未标注，无法判定是否可替代"
    return HEALTHY, ""


def status_rows(conn, cards: list[dict[str, Any]], today: date | None = None) -> list[dict[str, Any]]:
    cache = ProbeCache(conn)
    rows: list[dict[str, Any]] = []
    try:
        for card in cards:
            if card.get("status") == "deprecated":
                continue
            probe = cache.probe(card["target_table"])
            card_latest = card.get("latest_data_month")
            actual_latest = probe.get("max_month")
            latest = actual_latest or card_latest
            expected = freshness.expected_month(card.get("cadence") or "monthly", today)
            lag = None
            if expected and latest:
                lag = max(0, pipeline.months_between(expected, latest))
            state, reason = _state(card, probe, lag)
            cards_on_table = [c for c in cards if c.get("target_table") == card["target_table"]]
            rows.append({
                "card_id": card["card_id"],
                "name": card["name"],
                "target_table": card["target_table"],
                "caliber_kind": card.get("caliber_kind"),
                "caliber": consumers.caliber_label(card.get("caliber_kind")),
                "models": probe.get("models"),
                "rows": probe.get("rows"),
                "month_range": [probe.get("min_month"), probe.get("max_month")]
                if probe.get("min_month") or probe.get("max_month") else None,
                "latest_data_month": latest,
                "card_latest_month": card_latest,
                "actual_latest_month": actual_latest,
                "expected_month": expected,
                "lag_months": lag,
                "state": state,
                "state_reason": reason,
                "notes": card.get("notes"),
                "consumed_by": [item.get("consumer") for item in (card.get("consumed_by") or [])],
                "consumer_count": len(card.get("consumed_by") or []),
                "updated_at": card.get("updated_at"),
                "shared_card_count": len(cards_on_table),
            })
    finally:
        cache.close()
    rows.sort(key=lambda r: (STATE_ORDER.get(r["state"], 9), r["card_id"]))
    return rows


# ---------------------------------------------------------------------------
# 消费方三方校验
# ---------------------------------------------------------------------------

def _pick_card(cards: list[dict], table: str) -> dict | None:
    matches = [c for c in cards if c["target_table"] == table and c.get("status") != "deprecated"]
    if not matches:
        return None
    return matches[0]


def verify_consumer(conn, consumer_id: str, cards: list[dict] | None = None,
                    table: str | None = None) -> dict[str, Any]:
    """校验某个消费方的三方一致性；返回 status=ok|warn|error。"""
    if cards is None:
        from . import datacard

        cards = datacard.list_cards(conn)
    declarations = consumers.by_consumer(consumer_id)
    if table:
        declarations = [d for d in declarations if d["table"] == table]
    if not declarations:
        return {
            "status": "error",
            "consumer": consumer_id,
            "error": "消费方未在 consumers.py 声明，禁止读表",
            "checks": [],
        }

    cache = ProbeCache(conn)
    checks: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    try:
        for decl in declarations:
            target = decl["table"]
            card = _pick_card(cards, target)
            probe = cache.probe(target)
            item: dict[str, Any] = {
                "table": target,
                "card_id": card["card_id"] if card else None,
                "required_caliber": decl["required_caliber"],
                "min_latest_month": decl["min_latest_month"],
                "actual_latest_month": probe.get("max_month"),
                "probe_error": probe.get("error"),
                "problems": [],
            }
            problems: list[str] = item["problems"]
            if card is None:
                problems.append(f"数据源卡未登记目标表 {target}（新表必须先登记）")
            else:
                registered = [x.get("consumer") for x in (card.get("consumed_by") or [])]
                if consumer_id not in registered:
                    problems.append(f"卡 {card['card_id']} 的 consumed_by 未登记消费方 {consumer_id}")
                if card.get("caliber_kind") != decl["required_caliber"]:
                    problems.append(
                        f"口径不符：卡登记 {card.get('caliber_kind')}，声明要求 {decl['required_caliber']}"
                    )
                if probe.get("error"):
                    warnings.append({
                        "table": target,
                        "message": f"无法核对（{probe['error']}），只能标归属待定，不能当健康",
                    })
                else:
                    actual = probe.get("max_month")
                    card_latest = card.get("latest_data_month")
                    if actual and card_latest and actual != card_latest:
                        problems.append(
                            f"卡登记最新月 {card_latest} ≠ 实际表最新月 {actual}（卡已过期）"
                        )
                    need = decl.get("min_latest_month")
                    if need and actual and actual < need:
                        problems.append(
                            f"实际表最新月 {actual} < 声明下限 {need}（不允许静默读旧表）"
                        )
            item["status"] = "error" if problems else "ok"
            checks.append(item)

            # 覆盖建议：同口径存在覆盖更广的表时提示，但不自动改消费方接线。
            # 若本消费方同时声明了更宽的表（主源+补月表），说明是有意拆分，不再告警。
            own_tables = {d["table"] for d in declarations}
            if card is not None:
                current_models = probe.get("models") or 0
                for other in cards:
                    if other is card or other.get("status") == "deprecated":
                        continue
                    if other.get("caliber_kind") != card.get("caliber_kind"):
                        continue
                    if other["target_table"] in own_tables:
                        continue
                    other_probe = cache.probe(other["target_table"])
                    other_models = other_probe.get("models") or 0
                    if current_models and other_models >= current_models * 1.5:
                        warnings.append({
                            "table": other["target_table"],
                            "card_id": other["card_id"],
                            "message": (
                                f"同口径存在覆盖更广的表：{other['card_id']} 覆盖 {other_models} 款、"
                                f"到 {other_probe.get('max_month') or '-'}；当前表覆盖 {current_models} 款、"
                                f"到 {probe.get('max_month') or '-'}。选表看口径与覆盖，不只看时间新旧。"
                            ),
                        })
    finally:
        cache.close()

    errors = [c for c in checks if c["status"] == "error"]
    status = "error" if errors else ("warn" if warnings else "ok")
    result: dict[str, Any] = {
        "status": status,
        "consumer": consumer_id,
        "checks": checks,
        "warnings": warnings,
    }
    if errors:
        result["error"] = "；".join(p for c in errors for p in c["problems"])
    return result


def verify_all(conn, cards: list[dict] | None = None) -> list[dict[str, Any]]:
    if cards is None:
        from . import datacard

        cards = datacard.list_cards(conn)
    seen: list[tuple[str, str]] = []
    for decl in consumers.CONSUMERS:
        key = (decl["consumer"], decl["table"])
        if key not in seen:
            seen.append(key)
    return [verify_consumer(conn, consumer, cards, table) for consumer, table in seen]


def verify_for_tool(consumer_id: str, table: str | None = None) -> dict[str, Any]:
    """工具调用前的自校验：独立只读连接，不依赖消费方自己的连接账号。"""
    from . import datacard

    conn = datacard.connect(readonly=True)
    try:
        return verify_consumer(conn, consumer_id, table=table)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 卡 ↔ 声明 的反向一致性
# ---------------------------------------------------------------------------

def validate_cards(cards: Iterable[dict[str, Any]]) -> list[str]:
    """登记合规检查：新表必须填 consumed_by，在用表必须标口径。"""
    problems: list[str] = []
    for card in cards:
        if card.get("status") == "deprecated":
            continue
        if "consumed_by" not in card:
            problems.append(f"{card.get('card_id')} 缺少 consumed_by（新表登记必须填，可为空列表但要显式）")
        if not card.get("caliber_kind"):
            problems.append(f"{card.get('card_id')} 缺少 caliber_kind（无法按口径判表）")
    return problems


def wiring_gaps(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """卡上登记了但没声明、声明了但卡没登记、表名不一致。"""
    gaps: list[dict[str, Any]] = []
    declared = {(d["consumer"], d["table"]) for d in consumers.CONSUMERS}
    declared_consumers = {d["consumer"] for d in consumers.CONSUMERS}
    for card in cards:
        if card.get("status") == "deprecated":
            continue
        for item in card.get("consumed_by") or []:
            consumer = item.get("consumer")
            if not consumer:
                gaps.append({"card_id": card["card_id"], "consumer": None,
                             "problem": "consumed_by 存在空 consumer"})
                continue
            if consumer not in declared_consumers:
                gaps.append({
                    "card_id": card["card_id"], "consumer": consumer,
                    "problem": f"卡登记了消费方 {consumer}，但 consumers.py 无声明",
                })
            elif (consumer, card["target_table"]) not in declared:
                gaps.append({
                    "card_id": card["card_id"], "consumer": consumer,
                    "problem": f"消费方声明的表与卡的目标表 {card['target_table']} 不一致",
                })
    for decl in consumers.CONSUMERS:
        card = _pick_card(cards, decl["table"])
        if card is None:
            gaps.append({
                "card_id": None, "consumer": decl["consumer"],
                "problem": f"消费方声明读 {decl['table']}，但没有数据源卡登记该表",
            })
    return gaps


# ---------------------------------------------------------------------------
# DATA-STATUS.md 渲染
# ---------------------------------------------------------------------------

def _cell(value: Any) -> str:
    if value is None or value == "":
        return "-"
    return str(value).replace("|", "\\|").replace("\n", " ")


def render_markdown(rows: list[dict[str, Any]], gaps: list[dict[str, Any]],
                    generated_at: datetime | None = None) -> str:
    generated_at = generated_at or datetime.now()
    lines = [
        "# 数据源状态（自动生成，勿手改）",
        "",
        "> 本文件由 `python scripts/data_pipeline.py status --write` 从",
        "> `external_data.data_source_card` + 实际表探测 + `consumed_by` 汇总生成；",
        "> `run --apply` 与 `refresh` 入库后自动重跑。手写一定会过时，过时就会变成新的坑。",
        "",
        "**判表原则：看口径与覆盖，不看「谁的时间戳更新」。**",
        "2026-08 截止的 8 款车表，覆盖窄、口径链依赖派生；2026-05 截止的 1,580 款车明细表，",
        "覆盖宽、口径链完整（上险/零售）。前者时间新但不能替代后者；批发口径与零售/上险不可互换。",
        "",
        f"生成时间：{generated_at:%Y-%m-%d %H:%M}　｜　共 {len(rows)} 张在用数据源卡"
        "（弃用卡已排除）",
        "",
        "| 名称 | 口径 | 覆盖车型数 | 时间范围 | 最新月 | 应到月 | 落后月数 | 状态 | 被谁消费 | 最后更新 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        span = "-"
        if row["month_range"]:
            span = f"{row['month_range'][0] or '?'}~{row['month_range'][1] or '?'}"
        consumers_text = "、".join(row["consumed_by"]) or "无"
        lines.append(
            "| {name} | {caliber} | {models} | {span} | {latest} | {expected} | {lag} | {state} | "
            "{consumers} | {updated} |".format(
                name=_cell(row["name"]),
                caliber=_cell(row["caliber"]),
                models=_cell(row["models"]),
                span=_cell(span),
                latest=_cell(row["latest_data_month"]),
                expected=_cell(row["expected_month"]),
                lag=_cell(row["lag_months"]),
                state=_cell(row["state"]),
                consumers=_cell(consumers_text),
                updated=_cell((row.get("updated_at") or "")[:16]),
            )
        )

    lines += [
        "",
        "## 每日在生产、此前未登记（2026-12-01 补卡）",
        "",
        "来源：腾讯文档《资源信息跟进表》；仅登记，不代表已接入读取，未取数、未核权限。",
        "",
        "| 任务 | 时间 | 产出落点 | 生产方 |",
        "| --- | --- | --- | --- |",
        "| 品牌价格权益采集 | 08:30 采集；11:45~12:20 完成；12:30 本地核对 | `mysql.price_monitor.ledger`（+search_log/keyword_dict） | 腾讯云（systemd timer） |",
        "| 抖音/小红书/微博口碑采集 | 08:30 采集；09:00/10:00 巡检；16:00 总结 | `vectordb.bci.comment_item / daily_plan / report` | 旧电脑 |",
        "| 公众号采集 | RPA 09:00/12:00；146 定时拉取 | `mysql.mp_task.mp_backfill_task` → SQLite `articles` → `vectordb.bci.mp_article` | 旧电脑 + 146 |",
        "",
    ]

    lines += [
        "",
        "> 非健康卡逐张处置（现象 / 根因 / 解除动作 / 归谁）：`forecast-engine/share-files/deliverables/非健康数据源卡处置清单-2026-12-01.md`",
        "",
    ]

    lines += ["", "## 状态说明", "",
              "- **健康**：可探测、未落后应到月、有消费方、口径已标注。",
              "- **过期**：实际最新月落后「应到月」（月度数据应到上一个月）。",
              "- **归属待定**：表不可探测（无 SELECT/不存在）或口径未标注，无法判断能否使用。",
              "- **无人使用**：没有登记任何消费方——数据进来了没人读，需要接线或明确弃用。",
              "- **最后更新**：数据源卡元数据最后更新时间（入库或改卡），不是数据月份；"
              "数据最新到哪个月看「最新月」。",
              ""]

    attention = [r for r in rows if r["state"] != HEALTHY]
    lines += ["## 需要处理", ""]
    if not attention:
        lines.append("- 无。")
    for row in attention:
        detail = (row['state_reason'] or '需人工确认').strip()
        if row.get("notes"):
            detail += f"。卡上说明：{row['notes']}"
        lines.append(
            f"- **{row['state']}**｜{row['name']}（`{row['target_table']}`）：{detail}"
        )
    if gaps:
        lines.append("")
        lines.append("### 卡与消费方声明不一致")
        for gap in gaps:
            lines.append(f"- {gap['card_id'] or '无卡'}｜{gap['consumer'] or '空'}：{gap['problem']}")
    lines.append("")
    return "\n".join(lines)


def write_markdown(path: Path | str | None = None, rows: list[dict[str, Any]] | None = None,
                   gaps: list[dict[str, Any]] | None = None) -> Path:
    path = Path(path) if path else STATUS_PATH
    path.write_text(render_markdown(rows or [], gaps or []), encoding="utf-8")
    return path


def payload(conn, cards: list[dict[str, Any]] | None = None,
            today: date | None = None) -> dict[str, Any]:
    from . import datacard

    if cards is None:
        cards = datacard.list_cards(conn)
    rows = status_rows(conn, cards, today)
    gaps = wiring_gaps(cards)
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "principle": "判表看口径与覆盖，不看时间戳新旧；批发与零售/上险不可互换。",
        "rows": rows,
        "wiring_gaps": gaps,
        "summary": {state: sum(1 for r in rows if r["state"] == state)
                    for state in (HEALTHY, STALE, UNDETERMINED, UNUSED)},
    }


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)
