# -*- coding: utf-8 -*-
"""数据源卡 / 入库台账 / 新鲜度账的存取层。

业务库：192.168.3.146 vectordb，全部元数据放 external_data schema
（`vectordb` 账号对该 schema 有建表权限，已实测）。
本模块不含任何业务数据写入，只维护元数据三张表：
- external_data.data_source_card   数据源卡
- external_data.data_ingest_ledger 入库台账
- external_data.data_freshness     新鲜度账快照
"""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

PROJECT_ROOT = Path(__file__).resolve().parents[2]
LANDING_DIR = PROJECT_ROOT / "forecast-engine" / "share-files"
DDL_PATH = Path(__file__).resolve().parent / "datapipeline_schema.sql"

CARD_COLUMNS = (
    "card_id", "name", "caliber", "caliber_kind", "fields", "coverage_start",
    "coverage_end", "provider", "provided_date", "target_table", "parser",
    "cadence", "latest_batch", "latest_data_month", "status", "consumed_by",
    "notes", "producer", "producer_schedule", "output_target", "owner",
    "producer_note",
)
JSON_COLUMNS = {"fields", "consumed_by"}


def load_env() -> dict[str, str]:
    """读取 .env / .env.new-car（只取键值，不输出凭据）。"""
    cfg: dict[str, str] = {}
    for name in (".env", ".env.new-car"):
        path = PROJECT_ROOT / name
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            cfg.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    return cfg


def connect(readonly: bool = False):
    import psycopg2

    cfg = load_env()
    conn = psycopg2.connect(
        host=cfg.get("NEW_CAR_PG_HOST", "192.168.3.146"),
        port=int(cfg.get("NEW_CAR_PG_PORT", "5432")),
        dbname=cfg.get("NEW_CAR_PG_DATABASE", "vectordb"),
        user=cfg.get("NEW_CAR_PG_USER", ""),
        password=cfg.get("NEW_CAR_PG_PASSWORD", ""),
        connect_timeout=10,
    )
    if readonly:
        conn.set_session(readonly=True, autocommit=True)
    return conn


def connect_loader(readonly: bool = True):
    """用 loader 账号连接（external_data.policy_document 归属 loader，vectordb 无 SELECT）。"""
    import psycopg2

    cfg = load_env()
    conn = psycopg2.connect(
        host=cfg.get("NEW_CAR_PG_HOST", "192.168.3.146"),
        port=int(cfg.get("NEW_CAR_PG_PORT", "5432")),
        dbname=cfg.get("NEW_CAR_PG_DATABASE", "vectordb"),
        user=cfg.get("USER_INSIGHT_LOADER_USER", ""),
        password=cfg.get("USER_INSIGHT_LOADER_PASSWORD", ""),
        connect_timeout=10,
    )
    if readonly:
        conn.set_session(readonly=True, autocommit=True)
    return conn


# ---------------------------------------------------------------------------
# 建表
# ---------------------------------------------------------------------------

def ensure_schema(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(DDL_PATH.read_text(encoding="utf-8"))
    conn.commit()


# ---------------------------------------------------------------------------
# 数据源卡
# ---------------------------------------------------------------------------

def upsert_cards(conn, cards: Iterable[dict[str, Any]]) -> int:
    rows = []
    for card in cards:
        rows.append(tuple(
            json.dumps(card.get(key) or [], ensure_ascii=False)
            if key in JSON_COLUMNS else card.get(key)
            for key in CARD_COLUMNS
        ))
    columns = ", ".join(CARD_COLUMNS)
    placeholders = ", ".join(["%s"] * len(CARD_COLUMNS))
    with conn.cursor() as cur:
        cur.executemany(
            f"""INSERT INTO external_data.data_source_card ({columns})
               VALUES ({placeholders})
               ON CONFLICT (card_id) DO UPDATE SET
                 name=EXCLUDED.name, caliber=EXCLUDED.caliber,
                 caliber_kind=EXCLUDED.caliber_kind, fields=EXCLUDED.fields,
                 coverage_start=EXCLUDED.coverage_start, coverage_end=EXCLUDED.coverage_end,
                 provider=EXCLUDED.provider, provided_date=EXCLUDED.provided_date,
                 target_table=EXCLUDED.target_table, parser=EXCLUDED.parser,
                 cadence=EXCLUDED.cadence, latest_batch=EXCLUDED.latest_batch,
                 latest_data_month=EXCLUDED.latest_data_month, status=EXCLUDED.status,
                 consumed_by=EXCLUDED.consumed_by, notes=EXCLUDED.notes,
                 producer=EXCLUDED.producer,
                 producer_schedule=EXCLUDED.producer_schedule,
                 output_target=EXCLUDED.output_target,
                 owner=EXCLUDED.owner,
                 producer_note=EXCLUDED.producer_note,
                 updated_at=CURRENT_TIMESTAMP""",
            rows,
        )
    conn.commit()
    return len(rows)


def list_cards(conn) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """SELECT card_id, name, caliber, caliber_kind, fields, coverage_start, coverage_end,
                      provider, provided_date, target_table, parser, cadence,
                      latest_batch, latest_data_month, status, consumed_by, notes, updated_at
               FROM external_data.data_source_card ORDER BY card_id"""
        )
        cols = [d[0] for d in cur.description]
        out = []
        for row in cur.fetchall():
            item = dict(zip(cols, row))
            if isinstance(item.get("provided_date"), date):
                item["provided_date"] = item["provided_date"].isoformat()
            if isinstance(item.get("updated_at"), datetime):
                item["updated_at"] = item["updated_at"].isoformat(timespec="seconds")
            if isinstance(item.get("consumed_by"), str):
                item["consumed_by"] = json.loads(item["consumed_by"])
            out.append(item)
    return out


def get_card(conn, card_id: str) -> dict[str, Any] | None:
    for card in list_cards(conn):
        if card["card_id"] == card_id:
            return card
    return None


def update_card_after_ingest(conn, card_id: str, batch: str, latest_month: str, coverage_end: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """UPDATE external_data.data_source_card
               SET latest_batch=%s, latest_data_month=%s, coverage_end=%s,
                   status=CASE WHEN status IN ('legacy', 'deprecated') THEN status ELSE 'active' END,
                   updated_at=CURRENT_TIMESTAMP
               WHERE card_id=%s""",
            (batch, latest_month, coverage_end, card_id),
        )
    conn.commit()


def update_card_latest(conn, card_id: str, latest_month: str | None, batch: str | None = None) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """UPDATE external_data.data_source_card
               SET latest_data_month=COALESCE(%s, latest_data_month),
                   latest_batch=COALESCE(%s, latest_batch),
                   updated_at=CURRENT_TIMESTAMP
               WHERE card_id=%s""",
            (latest_month, batch, card_id),
        )
    conn.commit()


# ---------------------------------------------------------------------------
# 入库台账
# ---------------------------------------------------------------------------

def write_ledger(conn, entry: dict[str, Any]) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO external_data.data_ingest_ledger
               (card_id, file_name, file_sha256, file_size, file_mtime, rows_total,
                rows_added, rows_replaced, batch, result, detail)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                entry.get("card_id"), entry.get("file_name"), entry.get("file_sha256"),
                entry.get("file_size"), entry.get("file_mtime"), entry.get("rows_total"),
                entry.get("rows_added", 0), entry.get("rows_replaced", 0),
                entry.get("batch"), entry.get("result"),
                json.dumps(entry.get("detail"), ensure_ascii=False, default=str),
            ),
        )
    conn.commit()


TABLE_COMMENTS = {
    "public.sales_import": (
        "已弃用（2026-11-30）：metric_definition / source_caliber 为空，"
        "无法判定批发、零售或上险口径；26 个中文列且无批次列，无法回溯来源。"
        "保留历史数据与表结构，不再作为任何链路的数据源。"
    ),
    "public.new_car_monthly_sales_detail": (
        "上险（交强险）零售口径的车型级明细，单位辆；粒度=车型×能源×排量×系别×价格段×"
        "进口国产×月，无省份。2022-01~2026-05 全字段；2026-06 起按核心字段"
        "（年/月/车型/数量）降级入库，缺失属性写入 missing_fields，不丢月份；"
        "data_tier=full/core/core_total。派生聚合只从 2025-01 起，2022-2024 不回填。"
        "旧表 public.new_car_monthly_sales 的 8 款车 2026-06~08 由旧表补足"
        "（批次 20260928，口径待核、非本表）。"
        "口径红线：external_data.car_model_sales 为批发口径，批发仅作渠道先行指标，"
        "不得作为销量口径使用，不得用于填充本表或其派生表。"
    ),
    "public.new_car_monthly_sales": (
        "重点车型（8 款）月度销量，单位辆，历史遗留、非主源。2025-01~2026-05 与"
        "public.new_car_monthly_sales_detail 重叠 83/83 格一致；2026-06~08 共 24 行为本表独有，"
        "可作为这 8 款车的补充月（批次 20260928，口径待核、非明细表），引用时必须与明细表批次分开标注。"
        "口径红线：external_data.car_model_sales 为批发口径，批发仅作渠道先行指标，"
        "不得作为销量口径使用，不得与本表混用（反例：领克900 2026-01 批发 2,826 vs 零售 934）。"
    ),
    "public.new_car_monthly_sales_by_energy": (
        "车型×能源上险/零售口径月销量，单位辆；由 public.new_car_monthly_sales_detail 按"
        "车型×能源×月派生，仅 2025-01 起，某月存在缺能源行时该月整月不进本表。"
        "口径红线：external_data.car_model_sales 为批发口径，批发仅作渠道先行指标，"
        "不得作为销量口径使用，不得与本表混用。"
    ),
    "external_data.car_model_sales": (
        "批发口径（狭义乘用车批发，盖世采集）。批发仅作渠道先行指标，"
        "不得作为销量口径使用；与零售/上险的 public.new_car_monthly_sales、"
        "public.new_car_monthly_sales_detail 不可混用。反例：领克900 2026-01 "
        "批发 2,826 vs 零售 934。本表属主为 postgres，vectordb 无权改写注释，"
        "口径约束同时登记在 external_data.data_source_card.sales_gasgoo。"
    ),
}


def apply_table_comments(conn) -> list[str]:
    """给弃用表写数据库注释留痕；非表属主时跳过，不中断。"""
    applied: list[str] = []
    previous = conn.autocommit
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            for table, comment in TABLE_COMMENTS.items():
                try:
                    cur.execute(f"COMMENT ON TABLE {table} IS %s", (comment,))
                    applied.append(table)
                except Exception:  # noqa: BLE001 - 只留痕，失败不阻塞
                    continue
    finally:
        conn.autocommit = previous
    return applied


def list_ledger(conn, limit: int = 30) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            """SELECT ledger_id, run_at, card_id, file_name, rows_total, rows_added,
                      rows_replaced, batch, result, detail
               FROM external_data.data_ingest_ledger ORDER BY ledger_id DESC LIMIT %s""",
            (limit,),
        )
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


# ---------------------------------------------------------------------------
# 新鲜度快照
# ---------------------------------------------------------------------------

def write_freshness(conn, rows: Iterable[dict[str, Any]]) -> None:
    with conn.cursor() as cur:
        cur.execute("DELETE FROM external_data.data_freshness")
        for row in rows:
            cur.execute(
                """INSERT INTO external_data.data_freshness
                   (table_name, card_id, cadence, latest_data_month, expected_month,
                    lag_months, is_stale, note, checked_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,CURRENT_TIMESTAMP)
                   ON CONFLICT (table_name) DO UPDATE SET
                     card_id=EXCLUDED.card_id, cadence=EXCLUDED.cadence,
                     latest_data_month=EXCLUDED.latest_data_month,
                     expected_month=EXCLUDED.expected_month,
                     lag_months=EXCLUDED.lag_months, is_stale=EXCLUDED.is_stale,
                     note=EXCLUDED.note, checked_at=CURRENT_TIMESTAMP""",
                (
                    row["table_name"], row.get("card_id"), row.get("cadence"),
                    row.get("latest_data_month"), row.get("expected_month"),
                    row.get("lag_months"), row.get("is_stale"), row.get("note"),
                ),
            )
    conn.commit()
