"""汽车热榜查询（remoshuang.com → 146 vectordb / external_data）只读工具。

数据源：192.168.3.146 PostgreSQL `vectordb` → `external_data`
  - rsh_hot_snapshot  热榜快照（查询主表）
  - rsh_collect_run   采集运行日志（连接/健康检查）

只读：本模块只执行 SELECT，不写这两张表；采集由 WorkBuddy 自动化负责。

口径（交接文档 2026-12-07 实测）：
  - category='auto' 九来源汽车热榜；category='hot' 全站每日热榜归档
  - capture_date 为北京时间日期；*_at / site_first_seen 为 UTC timestamptz，
    展示与「每日新增」判定统一 `AT TIME ZONE 'Asia/Shanghai'`
  - heat_value 单位「万」，跨来源可比性有限；排序时缺失值放最后
  - 「今日新增」用 site_first_seen 转北京时间判定，不用 capture_date 推算
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import psycopg2.extras
from agentscope.message import TextBlock
from agentscope.tool import ToolChunk

from tools.capability_contract import CapabilityError, build_receipt, json_text
from tools.capability_tools import _connect
from tools.custom_tools import ReadOnlyBusinessTool, record_tool_call

BEIJING = ZoneInfo("Asia/Shanghai")
SCHEMA = "external_data"
TABLE = "rsh_hot_snapshot"

MODES = ("today", "date", "source", "keyword", "new", "top", "health")
DEFAULT_CATEGORY = "auto"
MAX_LIMIT = 200


def _today_bj() -> date:
    return datetime.now(BEIJING).date()


def _iso(value: Any) -> str:
    if value is None:
        return ""
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d")
    return str(value)


def _iso_ts(value: Any) -> str:
    """UTC timestamptz → 北京时间 ISO 字符串。"""
    if value is None:
        return ""
    try:
        return value.astimezone(BEIJING).isoformat(timespec="seconds")
    except (AttributeError, ValueError):
        return str(value)


class RshHotlistService:
    """external_data.rsh_hot_snapshot / rsh_collect_run 只读查询。"""

    COLUMNS = (
        "source_key, source_name, category, capture_date, rank, title, url, "
        "heat_value, heat_label, description, site_first_seen"
    )

    @staticmethod
    def _parse_date(value: str | None) -> date:
        text = (value or "").strip()
        if not text:
            return _today_bj()
        try:
            return date.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"date 需为 YYYY-MM-DD：{text}") from exc

    @staticmethod
    def _item(row: dict[str, Any], *, include_first_seen: bool = False) -> dict[str, Any]:
        heat = row.get("heat_value")
        item = {
            "source_key": row.get("source_key"),
            "source_name": row.get("source_name"),
            "category": row.get("category"),
            "capture_date": _iso(row.get("capture_date")),
            "rank": row.get("rank"),
            "title": row.get("title"),
            "url": row.get("url"),
            "heat_value": float(heat) if heat is not None else None,
            "heat_label": row.get("heat_label"),
            "description": row.get("description"),
        }
        if include_first_seen:
            item["site_first_seen_bj"] = _iso_ts(row.get("site_first_seen"))
        return item

    def health(self, limit: int = 5) -> dict[str, Any]:
        """最近 N 条采集运行日志 + 热榜覆盖概览（只读）。"""
        limit = max(1, min(int(limit or 5), 20))
        conn = _connect()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    f'SELECT run_id, source_key, started_at, finished_at, status, '
                    f'rows_fetched, rows_new, rows_dup, error_text, note '
                    f'FROM "{SCHEMA}".rsh_collect_run '
                    f'ORDER BY started_at DESC LIMIT %s',
                    (limit,),
                )
                runs = cur.fetchall()
                cur.execute(
                    f'SELECT category, count(*) AS n, min(capture_date) AS d0, '
                    f'max(capture_date) AS d1 FROM "{SCHEMA}".{TABLE} GROUP BY category'
                )
                coverage_rows = cur.fetchall()
                cur.execute(
                    f'SELECT count(*) AS n FROM "{SCHEMA}".{TABLE} '
                    f'WHERE category = %s AND capture_date = %s',
                    (DEFAULT_CATEGORY, _today_bj()),
                )
                today_rows = int(cur.fetchone()["n"])
        finally:
            conn.close()
        latest = runs[0] if runs else {}
        return {
            "success": True,
            "checked_at": datetime.now(BEIJING).isoformat(timespec="seconds"),
            "latest_run": {
                "run_id": latest.get("run_id"),
                "source_key": latest.get("source_key"),
                "status": latest.get("status"),
                "started_at": _iso_ts(latest.get("started_at")),
                "finished_at": _iso_ts(latest.get("finished_at")),
                "rows_fetched": latest.get("rows_fetched"),
                "rows_new": latest.get("rows_new"),
                "rows_dup": latest.get("rows_dup"),
                "error_text": (latest.get("error_text") or "")[:200],
            } if latest else None,
            "runs": [
                {
                    "run_id": row.get("run_id"),
                    "source_key": row.get("source_key"),
                    "status": row.get("status"),
                    "started_at": _iso_ts(row.get("started_at")),
                    "finished_at": _iso_ts(row.get("finished_at")),
                    "rows_fetched": row.get("rows_fetched"),
                    "rows_new": row.get("rows_new"),
                    "rows_dup": row.get("rows_dup"),
                    "error_text": (row.get("error_text") or "")[:200],
                    "note": (row.get("note") or "")[:200],
                }
                for row in runs
            ],
            "coverage": {
                str(row["category"]): {
                    "rows": int(row["n"]),
                    "date_from": _iso(row["d0"]),
                    "date_to": _iso(row["d1"]),
                }
                for row in coverage_rows
            },
            "today_auto_rows": today_rows,
            "today_bj": _today_bj().isoformat(),
        }

    def query(
        self,
        mode: str = "today",
        *,
        date_str: str | None = None,
        source_key: str = "",
        keyword: str = "",
        days: int = 7,
        limit: int = 50,
        category: str = "",
    ) -> dict[str, Any]:
        mode = (mode or "today").strip().lower()
        if mode not in MODES:
            raise ValueError(f"mode 只能是 {'/'.join(MODES)}")
        if mode == "health":
            return self.health(limit=5)

        limit = max(1, min(int(limit or 50), MAX_LIMIT))
        days = max(0, min(int(days or 0), 3650))
        target = self._parse_date(date_str)
        source_key = (source_key or "").strip()
        keyword = (keyword or "").strip()

        cat = (category or "").strip().lower()
        if cat not in {"auto", "hot", "all"}:
            cat = "all" if mode == "keyword" and not cat else DEFAULT_CATEGORY

        where: list[str] = []
        params: list[Any] = []
        order = "ORDER BY heat_value DESC NULLS LAST, rank ASC NULLS LAST"
        include_first_seen = False
        as_of = target.isoformat()
        q: dict[str, Any] = {"mode": mode, "date": as_of, "days": days,
                             "source_key": source_key, "keyword": keyword,
                             "category": cat, "limit": limit}

        if mode in {"today", "date", "top"}:
            where.append("category = %s")
            params.append(DEFAULT_CATEGORY if cat == "all" else cat)
            where.append("capture_date = %s")
            params.append(target)
            if mode == "top":
                q["category"] = DEFAULT_CATEGORY if cat == "all" else cat
            if source_key:
                where.append("source_key = %s")
                params.append(source_key)
        elif mode == "source":
            if not source_key:
                raise ValueError("mode=source 时 source_key 不能为空")
            where.append("category = %s")
            params.append(DEFAULT_CATEGORY if cat == "all" else cat)
            where.append("source_key = %s")
            params.append(source_key)
            window = days or 7
            lower = target - timedelta(days=window - 1)
            where.append("capture_date >= %s")
            params.append(lower)
            as_of = f"{lower.isoformat()}~{target.isoformat()}"
            q["days"] = window
            order = "ORDER BY capture_date DESC, rank ASC NULLS LAST, heat_value DESC NULLS LAST"
        elif mode == "keyword":
            if not keyword:
                raise ValueError("mode=keyword 时 keyword 不能为空")
            if cat != "all":
                where.append("category = %s")
                params.append(cat)
            where.append("title ILIKE %s")
            params.append(f"%{keyword}%")
            if days:
                lower = target - timedelta(days=days - 1)
                where.append("capture_date >= %s")
                params.append(lower)
                as_of = f"{lower.isoformat()}~{target.isoformat()}"
            order = "ORDER BY capture_date DESC, heat_value DESC NULLS LAST, rank ASC NULLS LAST"
        elif mode == "new":
            where.append("category = %s")
            params.append(DEFAULT_CATEGORY if cat == "all" else cat)
            where.append("(site_first_seen AT TIME ZONE 'Asia/Shanghai')::date = %s")
            params.append(target)
            if source_key:
                where.append("source_key = %s")
                params.append(source_key)
            include_first_seen = True

        where_sql = " AND ".join(where) if where else "TRUE"
        conn = _connect()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(
                    f'SELECT count(*) AS n FROM "{SCHEMA}".{TABLE} WHERE {where_sql}',
                    tuple(params),
                )
                total = int(cur.fetchone()["n"])
                cur.execute(
                    f'SELECT {self.COLUMNS} FROM "{SCHEMA}".{TABLE} '
                    f'WHERE {where_sql} {order} LIMIT %s',
                    tuple(params) + (limit,),
                )
                rows = cur.fetchall()
        finally:
            conn.close()

        items = [self._item(row, include_first_seen=include_first_seen) for row in rows]
        return {
            "success": True,
            "mode": mode,
            "query": q,
            "as_of": as_of,
            "heat_unit": "万",
            "total_matched": total,
            "returned": len(items),
            "truncated": total > len(items),
            "note": "heat_value 单位为「万」，跨来源可比性有限，缺失值已置后；"
                    "单调来源检查请用 mode=source。",
            "items": items,
        }


class RshHotlistQueryTool(ReadOnlyBusinessTool):
    """汽车热榜（remoshuang.com 九来源 + 全站归档）只读查询工具。"""

    name = "rsh_hotlist_query"
    description = (
        "查询汽车热榜（只读，数据源 146 vectordb external_data.rsh_hot_snapshot）。"
        "mode=today 今日九来源汽车热榜；date 指定日期；source 指定来源近 N 天；"
        "keyword 按标题关键词跨来源/归档检索；new 今日新增（site_first_seen 北京时间判定）；"
        "top 热度 TopN；health 最近采集运行日志。返回来源名、标题、原文链接、"
        "热度（单位万，缺失置后）、名次、日期，并附 standard-v1 回执。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "mode": {
                "type": "string",
                "enum": list(MODES),
                "description": "today/date/source/keyword/new/top/health，默认 today。",
                "default": "today",
            },
            "date": {"type": "string", "description": "目标日期 YYYY-MM-DD（北京时间）；默认今天。"},
            "source_key": {"type": "string", "description": "来源键，如 dongchedi；mode=source 时必填。"},
            "keyword": {"type": "string", "description": "标题关键词，如：埃安；mode=keyword 时必填。"},
            "days": {"type": "integer", "description": "回溯天数：source 默认 7（传 0 同 7）；keyword 传 0 表示不限（默认）；最大 3650。", "default": 0},
            "limit": {"type": "integer", "description": "返回条数，默认 50，最大 200。", "default": 50},
            "category": {
                "type": "string",
                "enum": ["auto", "hot", "all"],
                "description": "auto=九来源汽车热榜（默认）；hot=全站归档；all=两者（keyword 默认）。",
            },
        },
        "required": [],
    }

    TIER = "P1"
    SOURCE = "vectordb:external_data.rsh_hot_snapshot"
    SOURCE_TYPE = "db"

    async def call(
        self,
        mode: str = "today",
        date: str = "",
        source_key: str = "",
        keyword: str = "",
        days: int = 0,
        limit: int = 50,
        category: str = "",
    ) -> ToolChunk:
        mode = (mode or "today").strip().lower()
        try:
            result = await asyncio.to_thread(
                RshHotlistService().query, mode,
                date_str=date, source_key=source_key, keyword=keyword,
                days=days, limit=limit, category=category,
            )
            if mode == "health":
                status = "ok" if result.get("runs") else "empty"
                row_count = len(result.get("runs") or [])
                as_of = result.get("today_bj", "")
            else:
                status = "ok" if result.get("returned") else "empty"
                row_count = int(result.get("returned") or 0)
                as_of = result.get("as_of", "")
            result["status"] = status
            result["receipt"] = build_receipt(
                tool=self.name, tier=self.TIER, source=self.SOURCE,
                source_type=self.SOURCE_TYPE,
                location=f"{SCHEMA}.{TABLE}", status=status,
                row_count=row_count, as_of=as_of,
                extra={"mode": mode},
            )
            record_tool_call(
                self.name, status,
                f"mode={mode}; source={source_key[:30]}; keyword={keyword[:30]}; count={row_count}",
            )
            return ToolChunk(content=[TextBlock(text=json_text(result))])
        except ValueError as exc:
            err = CapabilityError("invalid_input", str(exc), source=self.SOURCE,
                                  location=f"{SCHEMA}.{TABLE}", tier=self.TIER)
        except Exception as exc:  # noqa: BLE001 - 数据库/连接错误统一回执
            err = CapabilityError("unreachable", f"{type(exc).__name__}: {exc}",
                                  source=self.SOURCE, location=f"{SCHEMA}.{TABLE}", tier=self.TIER)
        record_tool_call(self.name, "error", f"mode={mode}; {err.error_type}")
        return ToolChunk(content=[TextBlock(text=json_text({
            "success": False,
            "status": "error",
            "error": err.as_dict(),
            "receipt": build_receipt(
                tool=self.name, tier=self.TIER, source=self.SOURCE,
                source_type=self.SOURCE_TYPE, location=f"{SCHEMA}.{TABLE}",
                status="error", row_count=0, error_type=err.error_type,
                error=str(err), extra={"mode": mode},
            ),
        }))])


def build_hotlist_toolkit() -> list[ReadOnlyBusinessTool]:
    """汽车热榜只读工具集（当前一个统一查询工具）。"""
    return [RshHotlistQueryTool()]
