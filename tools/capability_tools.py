"""P0 能力工具封装：价格权益、新车节奏、口碑原文、社媒声量。

这些工具只做只读查询与标准回执，不承载任何业务判断：
- 价格权益：HTTP 首选源 ``/price/api/records``（8790 rights 与 public.rights_record 禁用）；
- 新车节奏：public.new_car_model + public.planned_new_car + bci.vehicle_calendar；
- 口碑：public.autohome_koubei / dongchedi_koubei / new_car_reputation_review_tag；
- 社媒声量：8020 聚合接口，只给计数与任务，不冒充逐条评论。
"""
from __future__ import annotations

import asyncio
from typing import Any

import psycopg2
import psycopg2.extras
from agentscope.message import TextBlock
from agentscope.tool import ToolChunk

from tools.capability_contract import CapabilityError, build_receipt, json_text
from tools.custom_tools import ReadOnlyBusinessTool, record_tool_call
from tools.miit_tools import _load_env


def _chunk(payload: dict[str, Any]) -> ToolChunk:
    return ToolChunk(content=[TextBlock(text=json_text(payload))])


def _error_payload(
    *,
    tool: str,
    tier: str,
    source: str,
    source_type: str,
    location: str,
    exc: CapabilityError,
    status: str = "error",
) -> dict[str, Any]:
    return {
        "success": False,
        "status": status,
        "receipt": build_receipt(
            tool=tool, tier=tier, source=source, source_type=source_type,
            location=location, status=status, row_count=0,
            error_type=exc.error_type, error=str(exc),
        ),
        "error": exc.as_dict(),
    }


def _connect() -> psycopg2.extensions.connection:
    cfg = _load_env()
    return psycopg2.connect(
        host=cfg.get("NEW_CAR_PG_HOST", "192.168.3.146"),
        port=int(cfg.get("NEW_CAR_PG_PORT", "5432")),
        dbname=cfg.get("NEW_CAR_PG_DATABASE", "vectordb"),
        user=cfg.get("NEW_CAR_PG_USER", ""),
        password=cfg.get("NEW_CAR_PG_PASSWORD", ""),
        connect_timeout=8,
    )


# ---------------------------------------------------------------------------
# 价格权益（HTTP 首选源）
# ---------------------------------------------------------------------------
class PriceRightsTool(ReadOnlyBusinessTool):
    """价格权益台账只读查询（HTTP 首选源，禁用 8790 rights 与 rights_record）。"""

    name = "price_rights_query"
    description = (
        "查询价格权益监测台账（只读）。首选源 http://82.157.138.187/price 的 "
        "/price/api/records（日更 08:30）。返回活动名、原/现指导价、现金优惠、金融政策、"
        "其他权益、source_url、confidence、monitor_date。价格为文本口径，不做金额换算。"
        "8790 /mcp/rights 与 public.rights_record 已禁用为现价来源，不得改走旧源。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "车型/活动/权益关键词，例如：零跑B10。"},
            "brand": {"type": "string", "description": "品牌过滤，例如：零跑。"},
            "date_from": {"type": "string", "description": "监测日期下限 YYYY-MM-DD。"},
            "date_to": {"type": "string", "description": "监测日期上限 YYYY-MM-DD。"},
            "page": {"type": "integer", "description": "页码，默认 1。", "default": 1},
            "size": {"type": "integer", "description": "每页条数，默认 20，最大 200。", "default": 20},
            "mode": {
                "type": "string",
                "enum": ["records", "stats"],
                "description": "records=明细（默认）；stats=台账概览。",
                "default": "records",
            },
        },
        "required": [],
    }

    TIER = "P0"
    SOURCE_TYPE = "http"

    async def call(
        self,
        query: str = "",
        brand: str = "",
        date_from: str = "",
        date_to: str = "",
        page: int = 1,
        size: int = 20,
        mode: str = "records",
    ) -> ToolChunk:
        from integrations import price_monitor

        endpoint = price_monitor.base_url() + ("/api/stats" if mode == "stats" else "/api/records")
        try:
            if mode == "stats":
                data = await asyncio.to_thread(price_monitor.stats)
                items: list[dict[str, Any]] = []
            else:
                data = await asyncio.to_thread(
                    price_monitor.records, query, brand, date_from, date_to, page, size,
                )
                items = list(data.get("items") or [])
            as_of = max(
                (str(item.get("monitor_date") or "") for item in items), default="",
            ) or str(data.get("as_of") or "")
            payload = {
                "success": True,
                "status": "ok" if (items or mode == "stats") else "empty",
                "tier": self.TIER,
                "source": endpoint,
                "caliber": "价格权益文本台账；价格不做金额换算",
                "items": items,
                "total": data.get("total"),
                "page": data.get("page"),
                "size": data.get("size"),
                "stats": data if mode == "stats" else None,
                "receipt": build_receipt(
                    tool=self.name, tier=self.TIER, source=endpoint, source_type=self.SOURCE_TYPE,
                    location=f"/price/api/{mode}", status="ok" if (items or mode == "stats") else "empty",
                    row_count=len(items), as_of=as_of,
                ),
                "note": "引用时必须带 monitor_date 与 source_url；C/L3 单源质量需在正文标注。",
            }
            record_tool_call(
                self.name, "success" if items or mode == "stats" else "empty",
                f"query={query[:40]}; brand={brand}; mode={mode}; count={len(items)}",
            )
            return _chunk(payload)
        except price_monitor.PriceMonitorError as exc:
            err = CapabilityError(
                exc.kind if exc.kind in {"timeout", "unreachable", "auth"} else "http_error",
                str(exc), source=endpoint, location=f"/price/api/{mode}", tier=self.TIER,
            )
            record_tool_call(self.name, "error", f"query={query[:40]}; {err.error_type}: {exc}")
            return _chunk(_error_payload(
                tool=self.name, tier=self.TIER, source=endpoint, source_type=self.SOURCE_TYPE,
                location=f"/price/api/{mode}", exc=err,
            ))
        except Exception as exc:  # noqa: BLE001 - 统一转为显式能力错误
            err = CapabilityError("upstream_error", f"{type(exc).__name__}: {exc}",
                                  source=endpoint, location=f"/price/api/{mode}", tier=self.TIER)
            record_tool_call(self.name, "error", f"query={query[:40]}; {err.error_type}: {exc}")
            return _chunk(_error_payload(
                tool=self.name, tier=self.TIER, source=endpoint, source_type=self.SOURCE_TYPE,
                location=f"/price/api/{mode}", exc=err,
            ))


# ---------------------------------------------------------------------------
# 新车节奏（已上市 / 规划 / 事件日历）
# ---------------------------------------------------------------------------
class NewCarRhythmTool(ReadOnlyBusinessTool):
    """上市与规划节奏只读查询。"""

    name = "new_car_rhythm"
    description = (
        "查询新车节奏（只读）：已上市款型 public.new_car_model、规划车 public.planned_new_car、"
        "事件日历 bci.vehicle_calendar。返回上市年月/日期、能源类型、款型名、规划状态与事件日。"
        "规划日期可能跳票，必须保留 as_of；规划车不得写成已上市。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "model": {"type": "string", "description": "车型/车系关键词，例如：零跑B10。"},
            "stage": {
                "type": "string",
                "enum": ["all", "released", "planned", "calendar"],
                "description": "all=三类都查（默认）；released=已上市；planned=规划；calendar=事件日历。",
                "default": "all",
            },
            "limit": {"type": "integer", "description": "每类返回上限，默认 20，最大 100。", "default": 20},
        },
        "required": ["model"],
    }

    TIER = "P0"
    SOURCE = "vectordb:public.new_car_model|public.planned_new_car|bci.vehicle_calendar"
    SOURCE_TYPE = "db"

    @staticmethod
    def _iso(value: Any) -> str:
        return value.strftime("%Y-%m-%d") if hasattr(value, "strftime") else (str(value) if value else "")

    async def call(self, model: str, stage: str = "all", limit: int = 20) -> ToolChunk:
        keyword = str(model or "").strip()
        if not keyword:
            err = CapabilityError("invalid_input", "model 不能为空", source=self.SOURCE,
                                  location="new_car_model", tier=self.TIER)
            return _chunk(_error_payload(
                tool=self.name, tier=self.TIER, source=self.SOURCE, source_type=self.SOURCE_TYPE,
                location="new_car_model", exc=err, status="unsupported",
            ))
        stage = str(stage or "all").lower()
        if stage not in {"all", "released", "planned", "calendar"}:
            err = CapabilityError("invalid_input", "stage 只能是 all/released/planned/calendar",
                                  source=self.SOURCE, location="new_car_model", tier=self.TIER)
            return _chunk(_error_payload(
                tool=self.name, tier=self.TIER, source=self.SOURCE, source_type=self.SOURCE_TYPE,
                location="new_car_model", exc=err, status="unsupported",
            ))
        limit = max(1, min(int(limit or 20), 100))
        try:
            result = await asyncio.to_thread(self._query, keyword, stage, limit)
            status = "ok" if result["total"] else "empty"
            result["receipt"] = build_receipt(
                tool=self.name, tier=self.TIER, source=self.SOURCE, source_type=self.SOURCE_TYPE,
                location="public.new_car_model/planned_new_car/bci.vehicle_calendar",
                status=status, row_count=result["total"], as_of=result.get("as_of", ""),
            )
            result["success"] = True
            result["status"] = status
            record_tool_call(self.name, status, f"model={keyword[:40]}; stage={stage}; count={result['total']}")
            return _chunk(result)
        except psycopg2.Error as exc:
            err = CapabilityError("unreachable", f"数据库查询失败：{type(exc).__name__}: {exc}",
                                  source=self.SOURCE, location="new_car_model", tier=self.TIER)
            record_tool_call(self.name, "error", f"model={keyword[:40]}; {err.error_type}")
            return _chunk(_error_payload(
                tool=self.name, tier=self.TIER, source=self.SOURCE, source_type=self.SOURCE_TYPE,
                location="new_car_model", exc=err,
            ))
        except Exception as exc:  # noqa: BLE001
            err = CapabilityError("upstream_error", f"{type(exc).__name__}: {exc}",
                                  source=self.SOURCE, location="new_car_model", tier=self.TIER)
            record_tool_call(self.name, "error", f"model={keyword[:40]}; {err.error_type}")
            return _chunk(_error_payload(
                tool=self.name, tier=self.TIER, source=self.SOURCE, source_type=self.SOURCE_TYPE,
                location="new_car_model", exc=err,
            ))

    def _query(self, keyword: str, stage: str, limit: int) -> dict[str, Any]:
        like = f"%{keyword}%"
        conn = _connect()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                released: list[dict[str, Any]] = []
                planned: list[dict[str, Any]] = []
                calendar: list[dict[str, Any]] = []
                as_of = ""
                if stage in {"all", "released"}:
                    cur.execute(
                        "SELECT model_style_id, launch_year, launch_month, launch_date, brand, model, "
                        "style_name, energy_type, vehicle_level, import_batch "
                        "FROM public.new_car_model "
                        "WHERE model ILIKE %s OR style_name ILIKE %s OR brand ILIKE %s "
                        "ORDER BY launch_year DESC NULLS LAST, launch_month DESC NULLS LAST, model_style_id "
                        "LIMIT %s",
                        (like, like, like, limit),
                    )
                    released = [dict(row) for row in cur.fetchall()]
                    dates = [self._iso(row.get("launch_date")) for row in released if row.get("launch_date")]
                    if dates:
                        as_of = max(dates)
                if stage in {"all", "planned"}:
                    cur.execute(
                        "SELECT brand, model_code, origin_series, market_status, launch_year, launch_month, "
                        "launch_quarter, energy_type, price_band, source_batch "
                        "FROM public.planned_new_car "
                        "WHERE model_code ILIKE %s OR origin_series ILIKE %s OR brand ILIKE %s "
                        "ORDER BY launch_year DESC NULLS LAST, launch_month DESC NULLS LAST, source_row "
                        "LIMIT %s",
                        (like, like, like, limit),
                    )
                    planned = [dict(row) for row in cur.fetchall()]
                    if not as_of:
                        batches = sorted({str(row.get("source_batch") or "") for row in planned if row.get("source_batch")})
                        as_of = f"source_batch:{batches[-1]}" if batches else ""
                if stage in {"all", "calendar"}:
                    cur.execute(
                        "SELECT series_name, stage, event_date, source_title, source_url, updated_at "
                        "FROM bci.vehicle_calendar "
                        "WHERE series_name ILIKE %s "
                        "ORDER BY event_date DESC NULLS LAST, updated_at DESC NULLS LAST "
                        "LIMIT %s",
                        (like, limit),
                    )
                    calendar = [dict(row) for row in cur.fetchall()]
                    dates = [self._iso(row.get("event_date")) for row in calendar if row.get("event_date")]
                    if dates:
                        as_of = max([as_of, max(dates)]) if as_of and as_of[:4].isdigit() else max(dates)
        finally:
            conn.close()
        return {
            "model": keyword,
            "stage": stage,
            "released": released,
            "planned": planned,
            "calendar": calendar,
            "counts": {"released": len(released), "planned": len(planned), "calendar": len(calendar)},
            "total": len(released) + len(planned) + len(calendar),
            "as_of": as_of,
            "caliber": "已上市款型/规划车/事件日历分开返回；规划日期可能跳票，不得写成已上市。",
        }


# ---------------------------------------------------------------------------
# 口碑（库内原文 + 标签）
# ---------------------------------------------------------------------------
class ReputationTool(ReadOnlyBusinessTool):
    """口碑原文与标签只读查询。"""

    name = "reputation_reviews"
    description = (
        "查询库内口碑（只读）：public.new_car_reputation_review_tag 标签汇总、"
        "public.autohome_koubei 与 public.dongchedi_koubei 原文摘录。返回标签计数、原文片段、"
        "评分与详情链接。无原文链接的二手总结不得当证据；小红书已剔除。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "model": {"type": "string", "description": "车型名，例如：零跑B10。"},
            "source": {
                "type": "string",
                "enum": ["all", "tags", "autohome", "dongchedi"],
                "description": "all=标签+两站原文（默认）。",
                "default": "all",
            },
            "direction": {
                "type": "string",
                "enum": ["", "positive", "negative"],
                "description": "标签方向过滤；空=全部。",
                "default": "",
            },
            "limit": {"type": "integer", "description": "每类返回上限，默认 20，最大 100。", "default": 20},
        },
        "required": ["model"],
    }

    TIER = "P0"
    SOURCE = "vectordb:public.autohome_koubei|public.dongchedi_koubei|public.new_car_reputation_review_tag"
    SOURCE_TYPE = "db"

    async def call(
        self,
        model: str,
        source: str = "all",
        direction: str = "",
        limit: int = 20,
    ) -> ToolChunk:
        keyword = str(model or "").strip()
        if not keyword:
            err = CapabilityError("invalid_input", "model 不能为空", source=self.SOURCE,
                                  location="new_car_reputation_review_tag", tier=self.TIER)
            return _chunk(_error_payload(
                tool=self.name, tier=self.TIER, source=self.SOURCE, source_type=self.SOURCE_TYPE,
                location="new_car_reputation_review_tag", exc=err, status="unsupported",
            ))
        source = str(source or "all").lower()
        if source not in {"all", "tags", "autohome", "dongchedi"}:
            err = CapabilityError("invalid_input", "source 只能是 all/tags/autohome/dongchedi",
                                  source=self.SOURCE, location="new_car_reputation_review_tag", tier=self.TIER)
            return _chunk(_error_payload(
                tool=self.name, tier=self.TIER, source=self.SOURCE, source_type=self.SOURCE_TYPE,
                location="new_car_reputation_review_tag", exc=err, status="unsupported",
            ))
        direction = str(direction or "").strip().lower()
        limit = max(1, min(int(limit or 20), 100))
        try:
            result = await asyncio.to_thread(self._query, keyword, source, direction, limit)
            status = "ok" if result["total"] else "empty"
            result.update(success=True, status=status)
            result["receipt"] = build_receipt(
                tool=self.name, tier=self.TIER, source=self.SOURCE, source_type=self.SOURCE_TYPE,
                location="autohome_koubei/dongchedi_koubei/review_tag", status=status,
                row_count=result["total"], as_of=result.get("as_of", ""),
            )
            record_tool_call(self.name, status, f"model={keyword[:40]}; source={source}; count={result['total']}")
            return _chunk(result)
        except psycopg2.Error as exc:
            err = CapabilityError("unreachable", f"数据库查询失败：{type(exc).__name__}: {exc}",
                                  source=self.SOURCE, location="autohome_koubei", tier=self.TIER)
            record_tool_call(self.name, "error", f"model={keyword[:40]}; {err.error_type}")
            return _chunk(_error_payload(
                tool=self.name, tier=self.TIER, source=self.SOURCE, source_type=self.SOURCE_TYPE,
                location="autohome_koubei", exc=err,
            ))
        except Exception as exc:  # noqa: BLE001
            err = CapabilityError("upstream_error", f"{type(exc).__name__}: {exc}",
                                  source=self.SOURCE, location="autohome_koubei", tier=self.TIER)
            record_tool_call(self.name, "error", f"model={keyword[:40]}; {err.error_type}")
            return _chunk(_error_payload(
                tool=self.name, tier=self.TIER, source=self.SOURCE, source_type=self.SOURCE_TYPE,
                location="autohome_koubei", exc=err,
            ))

    @staticmethod
    def _clip(text: Any, limit: int = 300) -> str:
        value = str(text or "").strip()
        return value[:limit] + ("…" if len(value) > limit else "")

    def _query(self, keyword: str, source: str, direction: str, limit: int) -> dict[str, Any]:
        like = f"%{keyword}%"
        conn = _connect()
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                tags: list[dict[str, Any]] = []
                autohome: list[dict[str, Any]] = []
                dongchedi: list[dict[str, Any]] = []
                as_of = ""
                if source in {"all", "tags"}:
                    clauses = ["model ILIKE %s"]
                    args: list[Any] = [like]
                    if direction in {"positive", "negative"}:
                        clauses.append("direction = %s")
                        args.append(direction)
                    args.append(limit)
                    cur.execute(
                        "SELECT direction, primary_label, secondary_label, tertiary_label, "
                        "count(*) AS mentions, max(import_batch) AS import_batch "
                        "FROM public.new_car_reputation_review_tag "
                        "WHERE " + " AND ".join(clauses) + " "
                        "GROUP BY direction, primary_label, secondary_label, tertiary_label "
                        "ORDER BY mentions DESC LIMIT %s",
                        args,
                    )
                    tags = [dict(row) for row in cur.fetchall()]
                    batches = sorted({str(row.get("import_batch") or "") for row in tags if row.get("import_batch")})
                    if batches:
                        as_of = f"tag_batch:{batches[-1]}"
                if source in {"all", "autohome"}:
                    cur.execute(
                        "SELECT carname, specname, posttime_v2, feeling_summary, content_full, "
                        "average_score, satisfied, dissatisfied, detail_url, updated_at "
                        "FROM public.autohome_koubei WHERE carname ILIKE %s "
                        "ORDER BY updated_at DESC NULLS LAST LIMIT %s",
                        (like, limit),
                    )
                    autohome = [
                        {**dict(row), "content_full": self._clip(row.get("content_full"))}
                        for row in cur.fetchall()
                    ]
                if source in {"all", "dongchedi"}:
                    cur.execute(
                        "SELECT carname, specname, posttime, content, average_score, "
                        "digg_count, comment_count, detail_url, updated_at "
                        "FROM public.dongchedi_koubei WHERE carname ILIKE %s "
                        "ORDER BY updated_at DESC NULLS LAST LIMIT %s",
                        (like, limit),
                    )
                    dongchedi = [
                        {**dict(row), "content": self._clip(row.get("content"))}
                        for row in cur.fetchall()
                    ]
                dates = [
                    str(row.get("updated_at"))[:10]
                    for row in [*autohome, *dongchedi]
                    if row.get("updated_at")
                ]
                if dates:
                    latest = max(dates)
                    as_of = max([as_of, latest]) if as_of and as_of[:4].isdigit() else latest
        finally:
            conn.close()
        return {
            "model": keyword,
            "source": source,
            "direction": direction,
            "tags": tags,
            "autohome": autohome,
            "dongchedi": dongchedi,
            "counts": {"tags": len(tags), "autohome": len(autohome), "dongchedi": len(dongchedi)},
            "total": len(tags) + len(autohome) + len(dongchedi),
            "as_of": as_of,
            "caliber": "库内口碑；标签为聚合计数，原文带详情链接；无原文链接的二手总结不得当证据。",
        }


# ---------------------------------------------------------------------------
# 召回中心（市场监管总局，jpaas 列表接口 + 详情页）
# ---------------------------------------------------------------------------
class RecallSearchTool(ReadOnlyBusinessTool):
    """市场监管总局召回中心「汽车召回」检索（只读）。

    采集口径按 ``integrations/recall_center.py``（参照 recall-center-collector 执行说明）：
    列表走 jpaas ``/api-gateway/.../build/unit``（翻页参数必须打包进 paramJson），
    详情抓静态页 ``id="zoom"`` 正文。默认排除商用车（货车/底盘/客车等）。
    """

    name = "recall_search"
    description = (
        "检索市场监管总局缺陷产品召回中心的汽车召回公告（只读，实时采集）。"
        "入参：时间窗 date_from/date_to（YYYY-MM-DD）、品牌或车型关键词 keyword、"
        "include_commercial 是否含商用车（默认 false，排除货车/底盘/客车/摩托等）。"
        "返回：日期、标题、召回编号、车辆数、生产日期区间、正文摘录、原文 URL、sha256 指纹与标准回执。"
        "接口无总数，只能按页倒序扫描；时间窗越早需要翻越多页。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "keyword": {"type": "string", "description": "品牌/车型关键词，匹配标题与正文；空=不过滤。"},
            "date_from": {"type": "string", "description": "公告日期下限 YYYY-MM-DD。"},
            "date_to": {"type": "string", "description": "公告日期上限 YYYY-MM-DD。"},
            "include_commercial": {
                "type": "boolean",
                "description": "是否含商用车（货车/底盘/客车/摩托等）；默认 false 排除。",
                "default": False,
            },
            "pages": {"type": "integer", "description": "扫描列表页数，每页 15 条；默认 3，上限 20。", "default": 3},
            "max_details": {"type": "integer", "description": "最多抓取的详情页数；默认 10，上限 30。", "default": 10},
            "with_detail": {"type": "boolean", "description": "是否抓详情正文；false 只返回列表摘要。", "default": True},
        },
        "required": [],
    }

    TIER = "P1"
    SOURCE_TYPE = "http"
    LIST_LOCATION = "/api-gateway/jpaas-publish-server/front/page/build/unit"

    @staticmethod
    def SOURCE() -> str:
        from integrations import recall_center

        return recall_center.base_url()

    @staticmethod
    def _record_sha256(record: dict[str, Any]) -> str:
        import hashlib

        core = "|".join(str(record.get(k) or "") for k in ("date", "title", "url", "recall_no", "content"))
        return hashlib.sha256(core.encode("utf-8")).hexdigest()

    @staticmethod
    def _clip(text: Any, limit: int = 500) -> str:
        value = str(text or "").strip()
        return value[:limit] + ("…" if len(value) > limit else "")

    def _invalid(self, message: str, location: str) -> ToolChunk:
        err = CapabilityError("invalid_input", message,
                              source=self.SOURCE(), location=location, tier=self.TIER)
        record_tool_call(self.name, "error", f"{err.error_type}: {message}")
        return _chunk(_error_payload(
            tool=self.name, tier=self.TIER, source=self.SOURCE(), source_type=self.SOURCE_TYPE,
            location=location, exc=err, status="unsupported",
        ))

    async def call(
        self,
        keyword: str = "",
        date_from: str = "",
        date_to: str = "",
        include_commercial: bool = False,
        pages: int = 3,
        max_details: int = 10,
        with_detail: bool = True,
    ) -> ToolChunk:
        from datetime import datetime
        from integrations import recall_center

        date_from = str(date_from or "").strip()
        date_to = str(date_to or "").strip()
        for name, value in (("date_from", date_from), ("date_to", date_to)):
            if value:
                try:
                    datetime.strptime(value, "%Y-%m-%d")
                except ValueError:
                    return self._invalid(f"{name} 必须是 YYYY-MM-DD，收到 {value!r}", self.LIST_LOCATION)
        if date_from and date_to and date_from > date_to:
            return self._invalid(f"date_from {date_from} 晚于 date_to {date_to}", self.LIST_LOCATION)
        pages = max(1, min(int(pages or 3), 20))
        max_details = max(0, min(int(max_details if max_details is not None else 10), 30))
        keyword = str(keyword or "").strip()

        try:
            hits, scanned = await asyncio.to_thread(
                self._scan, keyword, date_from, date_to, bool(include_commercial), pages,
            )
            detailed = 0
            if with_detail and max_details > 0:
                for record in hits[:max_details]:
                    await asyncio.sleep(1.0)  # 站点要求请求间隔 >=1 秒
                    try:
                        detail = await asyncio.to_thread(recall_center.fetch_detail, record["url"], record["title"])
                    except recall_center.RecallCenterError as exc:
                        record["detail_error"] = f"{type(exc).__name__}: {exc}"
                        continue
                    record.update(detail)
                    detailed += 1
            for record in hits:
                record["sha256"] = self._record_sha256(record)
                record["content"] = self._clip(record.get("content"), 500)
                record["content_chars"] = len(str(record.get("content") or ""))
            status = "ok" if hits else "empty"
            as_of = max((str(r.get("date") or "") for r in hits), default="")
            payload = {
                "success": True,
                "status": status,
                "tier": self.TIER,
                "source": self.SOURCE(),
                "items": hits,
                "counts": {
                    "matched": len(hits),
                    "pages_scanned": scanned,
                    "details_fetched": detailed,
                },
                "filters": {
                    "keyword": keyword,
                    "date_from": date_from,
                    "date_to": date_to,
                    "include_commercial": bool(include_commercial),
                },
                "caliber": "召回编号 V=车辆系、I=排放系；正文摘录 500 字；sha256=date|title|url|recall_no|content 指纹。",
                "receipt": build_receipt(
                    tool=self.name, tier=self.TIER, source=self.SOURCE(),
                    source_type=self.SOURCE_TYPE,
                    location=f"{self.LIST_LOCATION} + art 详情页",
                    status=status, row_count=len(hits), as_of=as_of,
                ),
                "note": "默认排除商用车；商用车召回公告被过滤不计入结果。",
            }
            record_tool_call(
                self.name, status,
                f"keyword={keyword[:30]}; window={date_from}~{date_to}; matched={len(hits)}; detail={detailed}",
            )
            return _chunk(payload)
        except recall_center.RecallCenterError as exc:
            error_type = {
                "timeout": "timeout",
                "unreachable": "unreachable",
                "http": "http_error",
                "parse": "parse_error",
            }.get(exc.kind, "upstream_error")
            err = CapabilityError(error_type, str(exc), source=self.SOURCE(),
                                  location=self.LIST_LOCATION, tier=self.TIER)
            record_tool_call(self.name, "error", f"{err.error_type}: {exc}")
            return _chunk(_error_payload(
                tool=self.name, tier=self.TIER, source=self.SOURCE(), source_type=self.SOURCE_TYPE,
                location=self.LIST_LOCATION, exc=err,
            ))
        except Exception as exc:  # noqa: BLE001
            err = CapabilityError("upstream_error", f"{type(exc).__name__}: {exc}",
                                  source=self.SOURCE(), location=self.LIST_LOCATION, tier=self.TIER)
            record_tool_call(self.name, "error", f"{err.error_type}: {exc}")
            return _chunk(_error_payload(
                tool=self.name, tier=self.TIER, source=self.SOURCE(), source_type=self.SOURCE_TYPE,
                location=self.LIST_LOCATION, exc=err,
            ))

    def _scan(
        self,
        keyword: str,
        date_from: str,
        date_to: str,
        include_commercial: bool,
        pages: int,
    ) -> tuple[list[dict[str, Any]], int]:
        """按页倒序扫描列表，返回（命中记录，扫描页数）。"""
        from integrations import recall_center

        hits: list[dict[str, Any]] = []
        scanned = 0
        for page in range(1, pages + 1):
            items = recall_center.fetch_list(page)
            scanned = page
            if not items:
                break
            stop = False
            for item in items:
                date = str(item.get("date") or "")
                if date_to and date > date_to:
                    continue
                if date_from and date and date < date_from:
                    stop = True  # 列表倒序，后面只会更早
                    break
                if not include_commercial and not recall_center.is_passenger(item["title"]):
                    continue
                if keyword and keyword not in item["title"]:
                    continue
                hits.append({
                    "date": date,
                    "title": item["title"],
                    "url": item["url"],
                    "recall_no": "",
                    "vehicle_count": None,
                    "prod_date_range": "",
                    "content": "",
                })
            if stop:
                break
        return hits, scanned


# ---------------------------------------------------------------------------
# 公众号文章（8020 列表镜像 + 8002 WeRSS 正文优先）
# ---------------------------------------------------------------------------
class WechatArticlesTool(ReadOnlyBusinessTool):
    """公众号文章检索（只读）：正文优先 8002 WeRSS，8020 只做列表兜底。

    如实边界（不许隐去）：
    - 8020 ``/api/mp_articles`` 的 offset 被服务端忽略，只能回溯**最近 200 篇**；
    - 正文走 8002：AK-SK 可用时走管理 API ``/api/v1/wx/articles``（2026-12-07 实测，
      ``Authorization: AK-SK {key}:{secret}``，按公众号分页检索历史全文，content/content_html，
      每号扫描上限 4×100 篇）；AK 缺失时回落公开 feed ``/rss/{feed_id}``（仅最新一篇）；
    - 源码依据 rachelos/we-mp-rss：core/auth.py::get_current_user_or_ak、apis/article.py
      L411-465/L574-577、core/models/article.py L45-46；
    - 直抓 mp.weixin.qq.com 兜底实测返回壳页（blocked），壳页不当正文。
    """

    name = "wechat_articles"
    description = (
        "检索公众号文章（只读）。入参：keyword（公众号名或标题关键词）、date_from/date_to"
        "（发布日期窗 YYYY-MM-DD）、limit（返回条数，默认 20，上限 200）、with_body/max_bodies"
        "（是否抓正文及抓几条）、max_pages（历史正文按号扫描页数，每页 100 篇，默认 4、上限 20）。"
        "返回标题、公众号、发布时间、原文链接、正文（或 body_unavailable"
        " 原因）、sha256 与标准回执。**列表只能回溯最近 200 篇**（8020 offset 无效）；正文走 8002"
        " 管理 API（AK-SK，按公众号分页检索历史全文，实测可用），AK 缺失时回落 feed（仅最新一篇）；"
        "直抓兜底会被壳页拦截。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "keyword": {"type": "string", "description": "公众号名或标题关键词；空=不过滤。"},
            "date_from": {"type": "string", "description": "发布日期下限 YYYY-MM-DD。"},
            "date_to": {"type": "string", "description": "发布日期上限 YYYY-MM-DD。"},
            "limit": {"type": "integer", "description": "返回条数上限；默认 20，最大 200。", "default": 20},
            "with_body": {"type": "boolean", "description": "是否尝试抓正文；默认 true。", "default": True},
            "max_bodies": {"type": "integer", "description": "最多尝试抓正文的条数；默认 5，上限 20。", "default": 5},
            "max_pages": {"type": "integer",
                          "description": "历史正文按号扫描页数（每页 100 篇）；默认 4（=400 篇），"
                                         "安全上限 20（=2000 篇/号）。未命中只表示文章不在 8002 库内"
                                         "（该号未订阅或采集未落正文），不表示窗口不足。",
                          "default": 4},
        },
        "required": [],
    }

    TIER = "P1"
    SOURCE_TYPE = "http"
    LIST_LOCATION = "/api/mp_articles"
    BODY_CLIP = 800

    @staticmethod
    def SOURCE() -> str:
        from integrations import wechat_mp

        return wechat_mp.base_url()

    @staticmethod
    def _record_sha256(record: dict[str, Any]) -> str:
        import hashlib

        core = "|".join(str(record.get(k) or "") for k in ("title", "mp_name", "pub_time", "url"))
        return hashlib.sha256(core.encode("utf-8")).hexdigest()

    @staticmethod
    def _pub_date(value: Any) -> str:
        return str(value or "")[:10]

    @staticmethod
    def _clip(text: Any, limit: int) -> str:
        value = str(text or "").strip()
        return value[:limit] + ("…" if len(value) > limit else "")

    def _invalid(self, message: str) -> ToolChunk:
        err = CapabilityError("invalid_input", message,
                              source=self.SOURCE(), location=self.LIST_LOCATION, tier=self.TIER)
        record_tool_call(self.name, "error", f"{err.error_type}: {message}")
        return _chunk(_error_payload(
            tool=self.name, tier=self.TIER, source=self.SOURCE(), source_type=self.SOURCE_TYPE,
            location=self.LIST_LOCATION, exc=err, status="unsupported",
        ))

    @staticmethod
    def _rss_key() -> str:
        """读取 WECHAT_MP_RSS_KEY（首次调用时从 .env 加载一次）。"""
        import os

        key = os.getenv("WECHAT_MP_RSS_KEY", "").strip()
        if key:
            return key
        from pathlib import Path

        env_path = Path(__file__).resolve().parents[1] / ".env"
        try:
            for line in env_path.read_text(encoding="utf-8-sig").splitlines():
                line = line.strip()
                if line.startswith("WECHAT_MP_RSS_KEY="):
                    key = line.split("=", 1)[1].strip()
                    os.environ.setdefault("WECHAT_MP_RSS_KEY", key)
                    return key
        except OSError:
            pass
        return ""

    @staticmethod
    def _rss_secret() -> str:
        """读取 WECHAT_MP_RSS_SECRET（首次调用时从 .env 加载一次）。"""
        import os

        secret = os.getenv("WECHAT_MP_RSS_SECRET", "").strip()
        if secret:
            return secret
        from pathlib import Path

        env_path = Path(__file__).resolve().parents[1] / ".env"
        try:
            for line in env_path.read_text(encoding="utf-8-sig").splitlines():
                line = line.strip()
                if line.startswith("WECHAT_MP_RSS_SECRET="):
                    secret = line.split("=", 1)[1].strip()
                    os.environ.setdefault("WECHAT_MP_RSS_SECRET", secret)
                    return secret
        except OSError:
            pass
        return ""

    @staticmethod
    def _http_get(url: str, timeout: int = 20, headers: dict[str, str] | None = None) -> tuple[int, str]:
        """WeRSS HTTP GET（测试可 mock）。返回 (status, body_text)。"""
        import urllib.error
        import urllib.request

        req = urllib.request.Request(url, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.read().decode("utf-8", "ignore")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(500).decode("utf-8", "ignore")

    @staticmethod
    def _html_to_text(raw_html: str) -> str:
        """content:encoded（HTML 转义富文本）→ 纯文本段落。"""
        import html as html_mod
        import re

        text = html_mod.unescape(raw_html)
        text = re.sub(r"(?i)<(br|/p|/section|/div|/h[1-6]|/li)[^>]*>", "\n", text)
        text = re.sub(r"<[^>]+>", "", text)
        text = html_mod.unescape(text)
        lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
        return "\n".join(lines)

    def _werss_status(self) -> dict[str, Any]:
        """8002 WeRSS 可用性：实测结论（2026-12-07 探明）。"""
        import os

        from integrations import wechat_mp

        key = self._rss_key()
        secret = self._rss_secret()
        probe = wechat_mp.probe_we_rss()
        status, feed_body = self._http_get(wechat_mp.rss_url() + "/rss")
        feeds = self._parse_feeds(feed_body) if status == 200 else []
        ak_ok = bool(key and secret)
        api_ok = False
        api_mps = 0
        if ak_ok:
            st, data = self._http_json(
                wechat_mp.rss_url() + "/api/v1/wx/mps?limit=100&offset=0")
            if st == 200 and isinstance(data, dict):
                lst = (data.get("data") or {}).get("list") or data.get("list") or []
                api_ok = bool(lst)
                api_mps = len(lst)
        return {
            "key_configured": bool(key),
            "secret_configured": bool(secret),
            "probe_http_status": probe.get("http_status"),
            "auth_mode": ("管理 API /api/v1/wx/* 用 Authorization: AK-SK {key}:{secret}"
                          "（源码 core/auth.py::get_current_user_or_ak，实测 200）；"
                          "AK 不可用时正文回落公开 feed /rss/{feed_id}（实测未强制 ak）"),
            "auth_required": bool(probe.get("auth_required")),
            "usable": api_ok or (status == 200 and bool(feeds)),
            "api_usable": api_ok,
            "api_mps_count": api_mps,
            "feeds_count": len(feeds),
            "note": ("正文优先管理 API /api/v1/wx/articles（按公众号分页检索历史全文，"
                     "content/content_html）；AK 未配置时回落 feed（仅最新一篇）。"
                     if api_ok else
                     "正文取自 /rss/{feed_id} 的 content:encoded；每个 feed 仅含该号最新一篇，"
                     "历史文章仍标 body_unavailable。"),
        }

    @staticmethod
    def _parse_feeds(rss_body: str) -> list[dict[str, str]]:
        """解析 /rss 根 feed：公众号名 ↔ feed_id 映射。"""
        import re

        feeds: list[dict[str, str]] = []
        for item in re.findall(r"<item>([\s\S]*?)</item>", rss_body or ""):
            title = re.search(r"<title>([\s\S]*?)</title>", item)
            link = re.search(r"<link>([^<]+)</link>", item)
            feed_id = link.group(1).strip().rstrip("/").split("/")[-1] if link else ""
            feeds.append({"mp_name": title.group(1).strip() if title else "",
                          "feed_id": feed_id})
        return feeds

    @staticmethod
    def _http_json(url: str, timeout: int = 25) -> tuple[int, Any]:
        """带 AK-SK 头的 GET 并解析 JSON（测试可 mock）。"""
        import json as json_mod

        from integrations import wechat_mp

        headers = {"Accept": "application/json"}
        ak, sk = WechatArticlesTool._rss_key(), WechatArticlesTool._rss_secret()
        if ak and sk:
            headers["Authorization"] = f"AK-SK {ak}:{sk}"
        target = wechat_mp.rss_url() + url if url.startswith("/") else url
        status, text = WechatArticlesTool._http_get(target, timeout, headers=headers)
        try:
            return status, json_mod.loads(text)
        except ValueError:
            return status, text[:400]

    def _body_via_werss_api(self, record: dict[str, Any],
                            max_pages: int = 4) -> dict[str, Any] | None:
        """8002 管理 API 正文：按公众号分页检索历史文章全文（AK-SK）。

        源码依据（rachelos/we-mp-rss）：apis/article.py L411-465（列表 offset/limit<=100/
        mp_id/has_content）、L574-577（详情 content=true）；core/models/article.py
        L45-46（content/content_html）。max_pages 控制每号扫描页数（每页 100 篇）；
        2026-12-07 实测当前库每号 has_content ≤72 篇，默认 4 页已全覆盖，
        未命中说明文章不在 8002 库内（该号未订阅或采集未落正文）。
        """
        import re

        mp_name = str(record.get("mp_name") or "").strip()
        st, data = self._http_json("/api/v1/wx/mps?limit=100&offset=0")
        if st != 200 or not isinstance(data, dict):
            return {"text": "", "reason": f"werss_api_http_{st}"}
        lst = (data.get("data") or {}).get("list") or data.get("list") or []
        mp_id = ""
        for row in lst:
            name = str(row.get("mp_name") or row.get("name") or "").strip()
            if name and mp_name and (name in mp_name or mp_name in name):
                mp_id = str(row.get("id") or "")
                break
        if not mp_id:
            return {"text": "", "reason": "werss_mp_not_subscribed"}
        target = str(record.get("url") or "").strip()

        def norm(url: str) -> str:
            return url.split("?")[0].strip().rstrip("/")

        article_id = ""
        scanned_articles = 0

        def find_in_rows(rows: list) -> str:
            for row in rows:
                url = str(row.get("url") or "").strip()
                if url == target or (url and norm(url) == norm(target)):
                    return str(row.get("id") or "")
            return ""

        if mp_id:
            for page in range(max_pages):
                st, data = self._http_json(
                    f"/api/v1/wx/articles?mp_id={mp_id}&offset={page * 100}&limit=100&has_content=true")
                if st != 200 or not isinstance(data, dict):
                    return {"text": "", "reason": f"werss_api_http_{st}"}
                rows = (data.get("data") or {}).get("list") or data.get("list") or []
                if not rows:
                    break
                scanned_articles += len(rows)
                article_id = find_in_rows(rows)
                if article_id:
                    break
        if not article_id and str(record.get("title") or "").strip():
            # mps 名匹配失败或号内未命中：用文章标题搜索兜底
            from urllib.parse import quote as _quote

            st, data = self._http_json(
                f"/api/v1/wx/articles?search={_quote(str(record['title']).strip())}"
                f"&offset=0&limit=20&has_content=true")
            if st == 200 and isinstance(data, dict):
                rows = (data.get("data") or {}).get("list") or data.get("list") or []
                article_id = find_in_rows(rows)
        if not article_id:
            scanned = scanned_articles
            return {"text": "", "reason": (
                f"werss_not_in_recent_400: 未在 8002 库内命中"
                f"（scanned {max_pages} pages / {scanned} articles, "
                f"mp_id={mp_id or 'n/a'}）；请确认该号是否订阅、采集时是否落正文；"
                f"max_pages 仅为扫描页数，不解决缺库")}
        st, detail = self._http_json(f"/api/v1/wx/articles/{article_id}?content=true")
        if st != 200 or not isinstance(detail, dict):
            return {"text": "", "reason": f"werss_api_http_{st}"}
        art = (detail.get("data") or {})
        art = art.get("article") or art.get("article_info") or art
        content = str(art.get("content") or "")
        if not content.strip():
            return {"text": "", "reason": "werss_empty_content"}
        text = self._html_to_text(content)
        return {"text": text, "source": "we_rss", "article_id": article_id}

    def _body_via_werss(self, record: dict[str, Any],
                        max_pages: int = 4) -> dict[str, Any] | None:
        """8002 正文：AK-SK 可用走管理 API（历史全文）；否则回落公开 feed（仅最新一篇）。"""
        import os
        from urllib.parse import quote

        ak, secret = self._rss_key(), self._rss_secret()
        if ak and secret:
            result = self._body_via_werss_api(record, max_pages)
            if result is not None:
                # API 层结论即为最终结论（含 not_in_recent / not_subscribed），不回落 feed
                return result
        import re

        from integrations import wechat_mp

        base = wechat_mp.rss_url()
        key = self._rss_key()
        st, root = self._http_get(base + "/rss")
        if st != 200:
            return {"text": "", "reason": f"werss_root_http_{st}"}
        feeds = self._parse_feeds(root)
        mp_name = str(record.get("mp_name") or "").strip()
        feed_id = ""
        for feed in feeds:
            fname = feed["mp_name"]
            if not fname or not mp_name:
                continue
            if fname in mp_name or mp_name in fname:
                feed_id = feed["feed_id"]
                break
        if not feed_id:
            return {"text": "", "reason": "werss_mp_not_subscribed"}
        suffix = f"?ak={quote(key)}" if key else ""
        st, feed_body = self._http_get(base + f"/rss/{feed_id}{suffix}")
        if st != 200:
            return {"text": "", "reason": f"werss_feed_http_{st}"}
        import re

        items = re.findall(r"<item>([\s\S]*?)</item>", feed_body)
        target = str(record.get("url") or "").strip()
        for item in items:
            link = re.search(r"<link>([^<]+)</link>", item)
            if not link or link.group(1).strip() != target:
                continue
            m = re.search(r"<content:encoded>([\s\S]*?)</content:encoded>", item)
            if not m:
                return {"text": "", "reason": "werss_no_content_encoded"}
            text = self._html_to_text(m.group(1))
            if not text.strip():
                return {"text": "", "reason": "werss_empty_content"}
            return {"text": text, "source": "we_rss_feed", "feed_id": feed_id}
        latest_title = re.search(r"<title>([\s\S]*?)</title>", items[0]) if items else None
        return {"text": "", "reason": "werss_feed_latest_only",
                "feed_latest_title": latest_title.group(1).strip() if latest_title else ""}

    async def call(
        self,
        keyword: str = "",
        date_from: str = "",
        date_to: str = "",
        limit: int = 20,
        with_body: bool = True,
        max_bodies: int = 5,
        max_pages: int = 4,
    ) -> ToolChunk:
        from datetime import datetime
        from integrations import wechat_mp

        date_from = str(date_from or "").strip()
        date_to = str(date_to or "").strip()
        for name, value in (("date_from", date_from), ("date_to", date_to)):
            if value:
                try:
                    datetime.strptime(value, "%Y-%m-%d")
                except ValueError:
                    return self._invalid(f"{name} 必须是 YYYY-MM-DD，收到 {value!r}")
        if date_from and date_to and date_from > date_to:
            return self._invalid(f"date_from {date_from} 晚于 date_to {date_to}")
        limit = max(1, min(int(limit or 20), 200))
        max_bodies = max(0, min(int(max_bodies if max_bodies is not None else 5), 20))
        try:
            raw_pages = int(max_pages)
        except (TypeError, ValueError):
            return self._invalid(f"max_pages 必须是整数（1-20），收到 {max_pages!r}")
        if not 1 <= raw_pages <= 20:
            return self._invalid(
                f"max_pages 必须在 1-20（安全上限：每页 100 篇，20 页即 2000 篇/号），收到 {raw_pages}；"
                f"如需更深回溯请分批调用或经授权扩容")
        max_pages = raw_pages
        keyword = str(keyword or "").strip()

        try:
            werss = await asyncio.to_thread(self._werss_status)
            listed = await asyncio.to_thread(wechat_mp.articles, 200)  # 服务端硬上限 200
            hits: list[dict[str, Any]] = []
            for item in listed:
                pub_date = self._pub_date(item.get("pub_time"))
                if date_to and pub_date and pub_date > date_to:
                    continue
                if date_from and pub_date and pub_date < date_from:
                    continue
                if keyword:
                    hay = (str(item.get("title") or "") + str(item.get("mp_name") or "")).lower()
                    if keyword.lower() not in hay:
                        continue
                hits.append({
                    "title": str(item.get("title") or "").strip(),
                    "mp_name": str(item.get("mp_name") or "").strip(),
                    "pub_time": str(item.get("pub_time") or ""),
                    "url": str(item.get("url") or ""),
                })
            hits = hits[:limit]
            fetched_bodies = 0
            body_errors = 0
            if with_body and max_bodies > 0:
                werss_usable = bool(werss.get("usable"))
                for record in hits[:max_bodies]:
                    body = None
                    if werss_usable:
                        body = await asyncio.to_thread(self._body_via_werss, record, max_pages)
                    if body and body.get("text"):
                        record["body"] = self._clip(body["text"], self.BODY_CLIP)
                        record["body_source"] = str(body.get("source") or "we_rss")
                        fetched_bodies += 1
                        continue
                    werss_reason = str((body or {}).get("reason") or "")
                    if werss_usable and werss_reason:
                        suffix = ""
                        if werss_reason == "werss_feed_latest_only":
                            latest = str((body or {}).get("feed_latest_title") or "")[:40]
                            suffix = f"（feed 最新篇：{latest}）" if latest else ""
                        record["body_unavailable"] = werss_reason + suffix
                        body_errors += 1
                        continue
                    # WeRSS 未覆盖时的直抓兜底（实测壳页 blocked，如实标注）
                    await asyncio.sleep(1.0)  # 直抓兜底：限速
                    try:
                        direct = await asyncio.to_thread(
                            wechat_mp.article_content, record["url"])
                    except wechat_mp.WechatMpError as exc:
                        record["body_unavailable"] = (
                            f"direct_fetch_blocked: {exc}" if exc.kind == "blocked"
                            else f"direct_fetch_error({exc.kind}): {exc}")
                        body_errors += 1
                        continue
                    except ValueError as exc:
                        record["body_unavailable"] = f"invalid_url: {exc}"
                        body_errors += 1
                        continue
                    if direct.get("text"):
                        record["body"] = self._clip(direct["text"], self.BODY_CLIP)
                        record["body_source"] = "direct"
                    else:
                        record["body_unavailable"] = "direct_fetch_empty"
                    fetched_bodies += 1
            for index, record in enumerate(hits):
                record["sha256"] = self._record_sha256(record)
                record.setdefault("body", "")
                record.setdefault("body_source", "")
                record["body_unavailable"] = record.get("body_unavailable", "")
                if not record.get("body") and not record["body_unavailable"]:
                    record["body_unavailable"] = (
                        "not_attempted: 超出 max_bodies" if with_body and index >= max_bodies
                        else "" if not with_body else "not_attempted: 未命中正文路径"
                    )
            status = "ok" if hits else "empty"
            as_of = max((self._pub_date(r.get("pub_time")) for r in hits), default="")
            payload = {
                "success": True,
                "status": status,
                "tier": self.TIER,
                "source": self.SOURCE(),
                "items": hits,
                "counts": {
                    "matched": len(hits),
                    "listed_recent": len(listed),
                    "bodies_fetched": fetched_bodies,
                    "body_errors": body_errors,
                },
                "filters": {"keyword": keyword, "date_from": date_from, "date_to": date_to},
                "we_rss": werss,
                "limitation": wechat_mp.LIMITATION,
                "caliber": "列表=8020 最近 200 篇镜像；正文=8002 管理 API /api/v1/wx/articles"
                           "（AK-SK 鉴权，按公众号分页检索历史全文，2026-12-07 实测 content "
                           "2190 字）；AK 缺失时回落 feed（仅最新一篇）；壳页不当正文。",
                "receipt": build_receipt(
                    tool=self.name, tier=self.TIER, source=self.SOURCE(),
                    source_type=self.SOURCE_TYPE,
                    location=f"{self.LIST_LOCATION}（列表）+ 8002/直抓（正文）",
                    status=status, row_count=len(hits), as_of=as_of,
                ),
            }
            record_tool_call(
                self.name, status,
                f"keyword={keyword[:30]}; window={date_from}~{date_to}; matched={len(hits)}; bodies={fetched_bodies}",
            )
            return _chunk(payload)
        except wechat_mp.WechatMpError as exc:
            error_type = {
                "timeout": "timeout",
                "unreachable": "unreachable",
                "auth": "auth",
                "http": "http_error",
                "parse": "parse_error",
                "blocked": "upstream_error",
            }.get(exc.kind, "upstream_error")
            err = CapabilityError(error_type, str(exc), source=self.SOURCE(),
                                  location=self.LIST_LOCATION, tier=self.TIER)
            record_tool_call(self.name, "error", f"{err.error_type}: {exc}")
            return _chunk(_error_payload(
                tool=self.name, tier=self.TIER, source=self.SOURCE(), source_type=self.SOURCE_TYPE,
                location=self.LIST_LOCATION, exc=err,
            ))
        except Exception as exc:  # noqa: BLE001
            err = CapabilityError("upstream_error", f"{type(exc).__name__}: {exc}",
                                  source=self.SOURCE(), location=self.LIST_LOCATION, tier=self.TIER)
            record_tool_call(self.name, "error", f"{err.error_type}: {exc}")
            return _chunk(_error_payload(
                tool=self.name, tier=self.TIER, source=self.SOURCE(), source_type=self.SOURCE_TYPE,
                location=self.LIST_LOCATION, exc=err,
            ))


# ---------------------------------------------------------------------------
# 社媒声量（8020 聚合，不冒充评论原文）
# ---------------------------------------------------------------------------
class SocialVolumeTool(ReadOnlyBusinessTool):
    """抖音口碑看板聚合声量只读查询。"""

    name = "social_volume"
    description = (
        "查询抖音口碑看板聚合声量（只读，8020 /api/summary、/api/tasks、/api/trend）。"
        "返回平台评论总量、最近采集任务与按天趋势。重要边界：8020 没有逐条评论接口，"
        "计数不得冒充评论原文；评论原文需 social MCP 或 bci.comment_item。小红书已剔除。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "model": {"type": "string", "description": "车型关键词，用于在最近任务中过滤；空=不按车型过滤。"},
            "limit": {"type": "integer", "description": "返回最近任务数，默认 20，最大 200。", "default": 20},
            "trend_days": {"type": "integer", "description": "趋势天数，默认 14。", "default": 14},
        },
        "required": [],
    }

    TIER = "P1"
    SOURCE = "http://192.168.3.146:8020"
    SOURCE_TYPE = "http"

    async def call(self, model: str = "", limit: int = 20, trend_days: int = 14) -> ToolChunk:
        from integrations import douyin_social

        limit = max(1, min(int(limit or 20), 200))
        trend_days = max(1, min(int(trend_days or 14), 90))
        try:
            summary, tasks, trend = await asyncio.gather(
                asyncio.to_thread(douyin_social.summary),
                asyncio.to_thread(douyin_social.tasks, "", "", douyin_social.MAX_TASKS),
                asyncio.to_thread(douyin_social.trend, trend_days),
            )
            keyword = str(model or "").strip().lower()
            matched = [
                row for row in tasks
                if not keyword or keyword in str(row.get("series_name") or "").lower()
            ][:limit]
            last_task = summary.get("last_task")
            if isinstance(last_task, dict):
                as_of = str(last_task.get("fin_time") or last_task.get("req_time") or "")
            elif last_task:
                as_of = str(last_task)
            else:
                as_of = str((tasks[0] if tasks else {}).get("fin_time")
                            or (tasks[0] if tasks else {}).get("req_time") or "")
            payload = {
                "success": True,
                "status": "ok",
                "tier": self.TIER,
                "source": douyin_social.base_url(),
                "summary": summary,
                "matched_tasks": matched,
                "tasks_total_returned": len(tasks),
                "trend": trend,
                "counts": {
                    "matched_tasks": len(matched),
                    "tasks_returned": len(tasks),
                    "trend_points": len(trend),
                },
                "limitation": douyin_social.LIMITATION,
                "receipt": build_receipt(
                    tool=self.name, tier=self.TIER, source=douyin_social.base_url(),
                    source_type=self.SOURCE_TYPE, location="/api/summary|/api/tasks|/api/trend",
                    status="ok", row_count=len(matched), as_of=as_of,
                ),
                "note": "只作声量/覆盖校验；不得把计数写成评论原文或热度排名。",
            }
            record_tool_call(self.name, "success", f"model={model[:40]}; matched={len(matched)}")
            return _chunk(payload)
        except douyin_social.DouyinSocialError as exc:
            err = CapabilityError(
                exc.kind if exc.kind in {"timeout", "unreachable", "auth"} else "http_error",
                str(exc), source=self.SOURCE, location="/api/summary", tier=self.TIER,
            )
            record_tool_call(self.name, "error", f"model={model[:40]}; {err.error_type}: {exc}")
            return _chunk(_error_payload(
                tool=self.name, tier=self.TIER, source=self.SOURCE, source_type=self.SOURCE_TYPE,
                location="/api/summary", exc=err,
            ))
        except Exception as exc:  # noqa: BLE001
            err = CapabilityError("upstream_error", f"{type(exc).__name__}: {exc}",
                                  source=self.SOURCE, location="/api/summary", tier=self.TIER)
            record_tool_call(self.name, "error", f"model={model[:40]}; {err.error_type}: {exc}")
            return _chunk(_error_payload(
                tool=self.name, tier=self.TIER, source=self.SOURCE, source_type=self.SOURCE_TYPE,
                location="/api/summary", exc=err,
            ))
