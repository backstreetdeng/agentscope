"""竞品对标库内月销量只读工具。

数据源（2026-11-30 切换）：public.new_car_monthly_sales_detail（上险/交强险零售口径）。
覆盖 2022-01 ~ 2026-05、1,580 款车型、107,832 行；粒度=车型×能源×排量×系别×价格段×
进口国产×月，同车型同月多行需按销量求和。竞品对标的「月销量」维度只引用本表；
库内未覆盖车型如实标无数据，不得用联网搜索数字冒充库内销量。证据等级统一标「库内数据」。

旧表 public.new_car_monthly_sales（8 款重点车型，2025-01~2026-08）保留不删，
标记为历史遗留、非主源：8 款车型是明细表的同名子集，2025-01~2026-05 共 83/83 格
与明细表求和值一致；2026-06~08 共 24 行为旧表独有，作为这 8 款车的补充月保留可用，
但来源必须写死为旧表批次 20260928、口径待核、非明细表，不得与明细表批次混写。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import date
from typing import Any

import psycopg2

from agentscope.message import TextBlock
from agentscope.tool import ToolChunk

from tools.custom_tools import ReadOnlyBusinessTool, record_tool_call
from tools.miit_tools import _load_env

SALES_TABLE = "public.new_car_monthly_sales_detail"
LEGACY_TABLE = "public.new_car_monthly_sales"
CALIBER = "上险（交强险）零售口径，单位辆"
SALES_MONTH_SQL = "make_date(year, month, 1)"
_NORM_SQL = "upper(replace(replace(model, ' ', ''), '-', ''))"

_COVERAGE_SQL = f"""
SELECT count(*) AS row_count,
       count(DISTINCT model) AS model_count,
       min({SALES_MONTH_SQL}) AS min_month,
       max({SALES_MONTH_SQL}) AS max_month
FROM {SALES_TABLE}
""".strip()


def _month(value: Any) -> str:
    return value.strftime("%Y-%m") if isinstance(value, date) else str(value)[:7]


def _norm_model(model: str) -> str:
    return re.sub(r"[\s\-]", "", model or "").upper()


CONSUMER_ID = "benchmark_monthly_sales"


def _contract_check() -> dict[str, Any]:
    """调用前三方校验：卡登记 / 实际表 / 本消费方声明（口径、期望最新月）。

    校验自身故障降级为告警，不阻断查询；明确不一致时拒绝读表，
    不允许静默使用旧表或错口径。
    """
    try:
        import sys as _sys
        from pathlib import Path as _Path

        engine = str(_Path(__file__).resolve().parents[1] / "forecast-engine")
        if engine not in _sys.path:
            _sys.path.insert(0, engine)
        from ingest import status as data_status

        return data_status.verify_for_tool(CONSUMER_ID)
    except Exception as exc:  # noqa: BLE001 - 校验自身故障不阻断业务查询
        return {
            "status": "warn",
            "warnings": [{"message": f"数据契约校验不可用：{type(exc).__name__}: {exc}"}],
        }


class MonthlySalesService:
    """库内月销量只读访问（psycopg2 直连，凭据与款型配置库一致）。"""

    def __init__(self) -> None:
        self._cfg = _load_env()

    def _connect(self) -> psycopg2.extensions.connection:
        return psycopg2.connect(
            host=self._cfg.get("NEW_CAR_PG_HOST", "192.168.3.146"),
            port=int(self._cfg.get("NEW_CAR_PG_PORT", "5432")),
            dbname=self._cfg.get("NEW_CAR_PG_DATABASE", "vectordb"),
            user=self._cfg.get("NEW_CAR_PG_USER", ""),
            password=self._cfg.get("NEW_CAR_PG_PASSWORD", ""),
            connect_timeout=8,
        )

    def _coverage(self, cur: Any) -> dict[str, Any]:
        cur.execute(_COVERAGE_SQL)
        total, model_count, min_month, max_month = cur.fetchone()
        cur.execute(
            f"SELECT DISTINCT import_batch FROM {SALES_TABLE} WHERE import_batch IS NOT NULL ORDER BY import_batch"
        )
        batches = [row[0] for row in cur.fetchall() if row[0]]
        cutoff = _month(max_month) if max_month else ""
        return {
            "storage_table": SALES_TABLE,
            "caliber": CALIBER,
            "row_count": int(total),
            "covered_model_count": int(model_count),
            "month_range": [_month(min_month), cutoff] if min_month else [],
            "data_cutoff_month": cutoff,
            "import_batches": batches,
            "cutoff_note": (
                f"库内明细数据截止 {cutoff}（上险零售口径）。这是数据口径与入库节奏，不是缺失；"
                "2026-06 起由业务按月提供后增量入库。"
            ),
            "legacy_table": {
                "table": LEGACY_TABLE,
                "status": "历史遗留、非主源；仅 8 款车型的 2026-06~08 可作补充",
                "caliber": "口径待核，非明细表",
                "batch": "20260928",
                "month_range": ["2025-01", "2026-08"],
                "covered_model_count": 8,
                "covered_models": ["小鹏GX", "极氪9X", "理想i8", "理想L9", "蔚来ES8", "问界M8", "领克900", "魏牌V9X"],
                "relation": (
                    "旧表 8 款车型均为明细表同名子集；2025-01~2026-05 重叠 83/83 格销量一致，"
                    "2026-06~08 共 24 行为旧表独有、明细表未覆盖，可作为这 8 款车的补充月。"
                ),
                "usage_rule": "补月来源必须写死为旧表批次 20260928、口径待核、非明细表；不得与明细表批次混写。",
            },
        }

    def _resolve_model(self, cur: Any, model: str) -> tuple[str | None, str, list[str]]:
        """精确归一化匹配优先；无命中再按包含匹配。返回 (匹配名, 匹配方式, 候选)。"""
        norm = _norm_model(model)
        if not norm:
            return None, "none", []
        cur.execute(
            f"SELECT DISTINCT model FROM {SALES_TABLE} WHERE {_NORM_SQL} = %s ORDER BY model",
            (norm,),
        )
        exact = [row[0] for row in cur.fetchall()]
        if len(exact) == 1:
            return exact[0], "exact_normalized", exact
        cur.execute(
            f"SELECT DISTINCT model FROM {SALES_TABLE} WHERE {_NORM_SQL} LIKE %s ORDER BY model LIMIT 12",
            (f"%{norm}%",),
        )
        candidates = [row[0] for row in cur.fetchall()]
        if len(candidates) == 1:
            return candidates[0], "fuzzy_contains", candidates
        if len(candidates) > 1:
            return None, "ambiguous", candidates
        return None, "none", []

    def monthly_sales(self, model: str, months: int = 12) -> dict[str, Any]:
        model = (model or "").strip()
        if not model:
            raise ValueError("model 不能为空。")
        contract = _contract_check()
        if contract.get("status") == "error":
            return {
                "success": False,
                "status": "data_contract_mismatch",
                "source": "db",
                "evidence_level": "in_library",
                "storage_table": SALES_TABLE,
                "caliber": CALIBER,
                "model": model,
                "reason": contract.get("error"),
                "contract_checks": contract.get("checks"),
                "note": (
                    "数据契约不满足（卡登记/实际表/消费方声明三者不一致），已拒绝读表；"
                    "先修数据源卡或消费方声明，不得静默使用旧表或错口径。"
                ),
            }
        months = max(1, min(int(months), 60))
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                coverage = self._coverage(cur)
                matched_model, match_type, candidates = self._resolve_model(cur, model)
                if matched_model is None:
                    return self._unmatched(model, match_type, candidates, coverage)
                cur.execute(
                    f"""SELECT model, {SALES_MONTH_SQL} AS sales_month,
                               SUM(sales_volume) AS sales_volume,
                               max(import_batch) AS import_batch
                        FROM {SALES_TABLE}
                        WHERE model = %s
                        GROUP BY model, sales_month
                        ORDER BY sales_month DESC
                        LIMIT %s""",
                    (matched_model, months),
                )
                detail_rows = cur.fetchall()
                cur.execute(
                    f"""SELECT model, sales_month, sales_volume, import_batch
                        FROM {LEGACY_TABLE}
                        WHERE model = %s
                        ORDER BY sales_month""",
                    (matched_model,),
                )
                legacy_rows = cur.fetchall()
        finally:
            conn.close()

        detail_series = [
            {
                "month": _month(row[1]),
                "month_label": _month(row[1]),
                "sales_volume": int(row[2]),
                "source_table": SALES_TABLE,
                "source_label": "明细表",
                "import_batch": str(row[3]) if row[3] else "",
                "caliber": CALIBER,
                "aggregation": "同月多行 SUM(sales_volume) 聚合",
                "evidence_note": f"库内数据｜明细表｜上险零售｜批次 {row[3] or '未提供'}｜同月多行已聚合",
            }
            for row in reversed(detail_rows)
        ]
        legacy_all = [
            {
                "month": _month(row[1]),
                "month_label": _month(row[1]),
                "sales_volume": int(row[2]),
                "source_table": LEGACY_TABLE,
                "source_label": "旧表",
                "import_batch": str(row[3]) if row[3] else "",
                "caliber": "口径待核，非明细表",
                "aggregation": "旧表按月单行，无聚合",
                "evidence_note": f"库内数据｜旧表《典型车型上市后销量》，口径待核，非明细表｜批次 {row[3] or '20260928'}",
            }
            for row in legacy_rows
        ]
        # 只在明细表已覆盖月份之后补旧表，避免同月两个批次混用
        if detail_series:
            detail_latest = detail_series[-1]["month"]
            legacy_supplement = [x for x in legacy_all if x["month"] > detail_latest]
        else:
            legacy_supplement = legacy_all
        series = (detail_series + legacy_supplement)[-months:]

        if not series:
            return self._unmatched(model, "no_rows", [], coverage, matched=matched_model)

        latest = series[-1]
        previous = series[-2] if len(series) > 1 else None
        recent = series[-3:]
        latest_batch = latest["import_batch"]
        detail_batch = detail_series[-1]["import_batch"] if detail_series else None
        legacy_months = [x["month"] for x in series if x["source_table"] == LEGACY_TABLE]
        detail_months = [x["month"] for x in series if x["source_table"] == SALES_TABLE]
        source_mix = bool(legacy_months and detail_months)
        receipt = (
            f"R-DBSALES-{latest_batch or 'NA'}-"
            f"{hashlib.md5(matched_model.encode('utf-8')).hexdigest()[:6]}"
        )
        cutoff = coverage["data_cutoff_month"]
        latest_month = latest["month"]
        recent_avg = round(sum(item["sales_volume"] for item in recent) / len(recent), 1)
        recent_mixed = any(x["source_table"] == LEGACY_TABLE for x in recent)

        if latest["source_table"] == LEGACY_TABLE:
            note = (
                f"库内数据｜旧表《典型车型上市后销量》，口径待核，非明细表｜批次 {latest_batch}｜"
                f"本车型最新月 {latest_month}｜旧表按月单行，无聚合"
            )
            if detail_series:
                note += "；其余月份来自明细表（见分月 source_table 与各自批次）"
        else:
            note = (
                f"库内数据｜{SALES_TABLE}｜{CALIBER}｜批次 {latest_batch}｜"
                f"库内数据截止 {cutoff}（本车型最新月 {latest_month}）｜同月多行已SUM聚合"
            )
            if legacy_months:
                note += (
                    f"；另含旧表补月 {legacy_months[0]}~{legacy_months[-1]}"
                    "（口径待核，非明细表，来源见分月）"
                )
        if recent_mixed:
            note += f"；近3月均值 {recent_avg} 含旧表补月，跨批次不可与纯明细月直接比较"

        if latest["source_table"] == LEGACY_TABLE and not detail_series:
            cutoff_note = (
                "该车型仅旧表覆盖：旧表《典型车型上市后销量》批次 20260928，口径待核，非明细表。"
            )
        elif legacy_months:
            cutoff_note = (
                f"明细表库内截止 {cutoff}；{legacy_months[0]}~{legacy_months[-1]} 由旧表"
                "《典型车型上市后销量》补足（批次 20260928，口径待核，非明细表）。"
            )
        else:
            cutoff_note = coverage["cutoff_note"]

        return {
            "success": True,
            "status": "ok",
            "source": "db",
            "evidence_level": "in_library",
            "storage_table": SALES_TABLE,
            "caliber": latest["caliber"],
            "model": model,
            "matched": True,
            "matched_model": matched_model,
            "match_type": match_type,
            "import_batch": latest_batch,
            "detail_import_batch": detail_batch,
            "latest_import_batch": latest_batch,
            "latest_source_table": latest["source_table"],
            "latest_source_label": latest["source_label"],
            "data_cutoff_month": cutoff,
            "latest_available_month": latest_month,
            "data_cutoff_note": cutoff_note,
            "month_range": coverage["month_range"],
            "source_mix": source_mix,
            "legacy_supplement_months": legacy_months,
            "items": series,
            "latest_month_sales": latest["sales_volume"],
            "previous_month_sales": previous["sales_volume"] if previous else None,
            "mom_change": (
                latest["sales_volume"] - previous["sales_volume"] if previous else None
            ),
            "previous_source_table": previous["source_table"] if previous else None,
            "mom_mixed_sources": bool(
                previous and previous["source_table"] != latest["source_table"]
            ),
            "recent_3m_avg": recent_avg,
            "recent_3m_months": [x["month"] for x in recent],
            "recent_3m_mixed_sources": recent_mixed,
            "peak_sales": max(item["sales_volume"] for item in series),
            "total_months": len(series),
            "aggregation": (
                "SUM(sales_volume) by model×month"
                if latest["source_table"] == SALES_TABLE
                else "legacy single row per month"
            ),
            "aggregation_detail": (
                "明细表按车型×能源×排量×系别×价格段×进口国产×月拆分，同车型同月多行已按 "
                "SUM(sales_volume) 聚合；外部单一口径若采用不同车型名边界或渠道范围，数值可能不同。"
                if latest["source_table"] == SALES_TABLE
                else "旧表每月每车型单行，未做聚合；口径待核，非明细表。"
            ),
            "receipt_id": receipt,
            "note_template": note,
            "contract_warnings": contract.get("warnings") or [],
            "coverage": coverage,
        }

    def _unmatched(
        self,
        model: str,
        match_type: str,
        candidates: list[str],
        coverage: dict[str, Any],
        matched: str | None = None,
    ) -> dict[str, Any]:
        ambiguous = match_type == "ambiguous"
        status = "ambiguous" if ambiguous else "no_data"
        reason = (
            f"车型名匹配到多个候选：{'、'.join(candidates)}，请用车型全称重试。"
            if ambiguous
            else "库内明细表未匹配到该车型"
        )
        note = (
            f"库内数据｜{SALES_TABLE}（{CALIBER}）｜库内数据截止 {coverage['data_cutoff_month']}｜"
            + ("车型名不唯一，未取数；" if ambiguous else "未覆盖该车型；")
            + "矩阵该格标 na 并在报告「数据缺口」写明，不得用联网搜索数字替代库内销量。"
        )
        return {
            "success": True,
            "status": status,
            "source": "db",
            "evidence_level": "in_library",
            "storage_table": SALES_TABLE,
            "caliber": CALIBER,
            "model": model,
            "matched": False,
            "matched_model": matched,
            "match_type": match_type,
            "reason": reason,
            "candidate_matches": candidates,
            "data_cutoff_month": coverage["data_cutoff_month"],
            "data_cutoff_note": coverage["cutoff_note"],
            "note": note + "可尝试去掉空格或“EV”等后缀，改用车型全称。",
            "coverage": coverage,
            "next_step": "如需联网参考，只能作为「联网数据」单独标注，不得进入月销量维度单元格。",
        }


def _chunk(result: dict[str, Any]) -> ToolChunk:
    return ToolChunk(content=[TextBlock(text=json.dumps(result, ensure_ascii=False, default=str))])


class BenchmarkMonthlySalesTool(ReadOnlyBusinessTool):
    """查询库内车型月销量（竞品对标「月销量」维度唯一来源）。"""

    name = "benchmark_monthly_sales"
    description = (
        "查询库内车型月度销量（只读）。数据来自 public.new_car_monthly_sales_detail，"
        "上险/交强险零售口径，覆盖 2022-01 至 2026-05、1,580 款车；库内数据截止 2026-05。"
        "8 款重点车型的 2026-06~08 由旧表 public.new_car_monthly_sales 补足"
        "（批次 20260928，口径待核、非明细表），返回 latest_source_table / latest_import_batch "
        "区分来源。返回月度序列、最新月销量、环比、近 3 月均值、截止月份与批次，"
        "并对车型名做空格/连字符归一化与包含匹配。明细表同月多行按车型×月 SUM 聚合。"
        "库内未覆盖或名称不唯一时返回 status=no_data / ambiguous；该结果属于「库内数据」，"
        "不得用联网搜索数字替代。"
    )
    input_schema = {
        "type": "object",
        "properties": {
            "model": {"type": "string", "description": "车型名，例如：问界M8、零跑B10。"},
            "months": {
                "type": "integer",
                "description": "返回最近 N 个月，默认 12，最大 60。",
                "default": 12,
            },
        },
        "required": ["model"],
    }

    async def call(self, model: str, months: int = 12) -> ToolChunk:
        try:
            result = await asyncio.to_thread(MonthlySalesService().monthly_sales, model, months)
            record_tool_call(
                self.name,
                "success" if result.get("status") == "ok" else result.get("status", "no_data"),
                f"model={model[:60]}; status={result.get('status')}; "
                f"count={len(result.get('items') or [])}; batch={result.get('import_batch', '')}",
            )
            return _chunk(result)
        except Exception as exc:
            record_tool_call(self.name, "error", f"model={model[:60]}; error={type(exc).__name__}: {exc}")
            return _chunk(
                {
                    "success": False,
                    "status": "unavailable",
                    "source": "db",
                    "evidence_level": "in_library",
                    "storage_table": SALES_TABLE,
                    "caliber": CALIBER,
                    "model": model,
                    "reason": f"{type(exc).__name__}: {exc}"[:300],
                    "note": "库内销量表暂不可用，月销量维度标 insufficient 并写入数据缺口；不得用联网数字替代。",
                },
            )


def build_benchmark_sales_tools() -> list[ReadOnlyBusinessTool]:
    """竞品对标月销量工具集（当前一个查询工具）。

    2026-12-06 起统一从 ``tools.capability_registry`` 取工具。
    """

    from tools.capability_registry import build_tools

    return build_tools("sales_db")
