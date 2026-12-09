"""竞品对标库内月销量只读工具。

主序列（2022-01~2026-05）：``public.new_car_monthly_sales_detail``（上险/交强险零售口径）。
补充段（2026-06~2026-10）：``external_data.xl16888_model_sales_monthly``（车主之家第三方
聚合、``retail_inferred`` 推定零售）。两段口径不同，必须标 ``caliber_break``，
禁止跨断点算环比/近 3 月均值；2026-05 为双源重叠校验月，两值并排保留、不合并。

车型名必须经 ``utils.benchmark_model_aliases`` 规范别名表做精确归一化匹配；
禁止用裸短名（如 ``N7``）直接 ``LIKE`` 取数，模糊命中只返回候选供上游确认。

旧表 public.new_car_monthly_sales（8 款重点车型，2025-01~2026-08）保留不删，
标记为历史遗留、非主源；xl16888 已覆盖 2026-06~10 时不再用旧表补月。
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
from utils.benchmark_model_aliases import (
    canonical_model,
    model_aliases,
    normalized_aliases,
    pick_exact_candidate,
)

SALES_TABLE = "public.new_car_monthly_sales_detail"
XL_TABLE = "external_data.xl16888_model_sales_monthly"
LEGACY_TABLE = "public.new_car_monthly_sales"
CALIBER = "上险（交强险）零售口径，单位辆"
XL_CALIBER = "retail_inferred（第三方推定零售，非上险）"
XL_SOURCE_KIND = "third_party_aggregator"
SALES_SOURCE_TIER = "P1"
CALIBER_BREAK_MONTH = "2026-06"
DETAIL_CUTOFF_MONTH = "2026-05"
SALES_MONTH_SQL = "make_date(year, month, 1)"
_NORM_SQL = "upper(replace(replace(model, ' ', ''), '-', ''))"
_XL_NORM_SQL = "upper(replace(replace(model_name, ' ', ''), '-', ''))"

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


def _model_hash(model: str) -> str:
    return hashlib.md5(str(model or "").encode("utf-8")).hexdigest()[:6]


def _detail_receipt(batch: str, model: str) -> str:
    return f"R-DBSALES-{batch or 'NA'}-{_model_hash(model)}"


def _xl_receipt(batch: str, model: str, month: str) -> str:
    """xl16888 回执：R-DBSALES-XL-{batch}-{modelhash6}-{YYYY-MM}。"""

    return f"R-DBSALES-XL-{batch or 'NA'}-{_model_hash(model)}-{month}"


def _normalized_rows(rows: Any) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        month = str(row.get("month") or "")[:7]
        if not month:
            continue
        try:
            volume = int(row.get("sales_volume"))
        except (TypeError, ValueError):
            continue
        result.append({
            "month": month,
            "sales_volume": volume,
            "import_batch": str(row.get("import_batch") or ""),
        })
    result.sort(key=lambda item: item["month"])
    return result


def _xl_item(row: dict[str, Any], model: str, *, caliber_break: bool) -> dict[str, Any]:
    batch = row["import_batch"]
    return {
        "month": row["month"],
        "month_label": row["month"],
        "sales_volume": row["sales_volume"],
        "source_table": XL_TABLE,
        "source_label": "第三方聚合（车主之家 xl16888）",
        "import_batch": batch,
        "caliber": XL_CALIBER,
        "source_kind": XL_SOURCE_KIND,
        "aggregation": "xl16888 唯一键 (model_id, period)，每月一行",
        "caliber_break": caliber_break,
        "receipt_id": _xl_receipt(batch, model, row["month"]),
        "as_of": f"{row['month']}-01",
        "evidence_note": (
            f"库内数据｜{XL_TABLE}｜{XL_CALIBER}｜批次 {batch or '未提供'}｜"
            f"{row['month']}"
        ),
    }


def combine_sales_series(
    detail_rows: Any,
    xl_rows: Any,
    *,
    months: int = 12,
    model: str = "",
) -> dict[str, Any]:
    """合并上险明细与 xl16888 补充段，并做断点/重叠标注。

    - 2022-01~2026-05 主序列取 detail；2026-06~2026-10 取 xl（``caliber_break``）；
    - 2026-05 双源重叠月两值并排保留，不合并、不取平均；
    - 环比/近 3 月均值只在同一 ``source_table`` 内计算，跨断点一律不计算；
    - 只有一个月时标 ``first_month``，样本过小不作曲势。
    """

    months = max(1, min(int(months), 60))
    detail = [
        row for row in _normalized_rows(detail_rows)
        if row["month"] <= DETAIL_CUTOFF_MONTH
    ]
    xl = _normalized_rows(xl_rows)
    detail_latest = DETAIL_CUTOFF_MONTH
    xl_by_month = {row["month"]: row for row in xl}

    items: list[dict[str, Any]] = []
    overlap_conflicts: list[dict[str, Any]] = []
    for row in detail:
        batch = row["import_batch"]
        item = {
            "month": row["month"],
            "month_label": row["month"],
            "sales_volume": row["sales_volume"],
            "source_table": SALES_TABLE,
            "source_label": "明细表",
            "import_batch": batch,
            "caliber": CALIBER,
            "source_kind": "structured",
            "aggregation": "同月多行 SUM(sales_volume) 聚合",
            "caliber_break": False,
            "receipt_id": _detail_receipt(batch, model),
            "as_of": f"{row['month']}-01",
            "evidence_note": (
                f"库内数据｜{SALES_TABLE}｜上险零售｜批次 {batch or '未提供'}｜"
                f"同月多行已聚合"
            ),
        }
        peer = xl_by_month.get(row["month"])
        if peer and row["month"] == DETAIL_CUTOFF_MONTH:
            # 只校验断点前最后一个月（2026-05），避免把断点前的历史差异刷进报告。
            diff = row["sales_volume"] - peer["sales_volume"]
            base = (row["sales_volume"] + peer["sales_volume"]) / 2
            pct = round(diff / base * 100, 1) if base else None
            item["overlap_xl_value"] = peer["sales_volume"]
            item["overlap_diff"] = diff
            item["overlap_diff_pct"] = pct
            if pct is not None and abs(pct) > 2:
                item["status"] = "disputed"
                overlap_conflicts.append({
                    "month": row["month"],
                    "detail_value": row["sales_volume"],
                    "xl_value": peer["sales_volume"],
                    "diff": diff,
                    "diff_pct": pct,
                    "detail_batch": batch,
                    "xl_batch": peer["import_batch"],
                    "status": "disputed",
                    "note": (
                        f"{row['month']} 双源差异：明细表 {row['sales_volume']:,} vs "
                        f"xl16888 {peer['sales_volume']:,}"
                        f"（相差 {abs(diff)} 辆 / {abs(pct)}%）；"
                        "两表口径不同，不合并、不取平均"
                    ),
                })
        items.append(item)

    xl_supplement = False
    if detail:
        xl_supplement = True
        for row in xl:
            if row["month"] <= detail_latest:
                continue
            items.append(_xl_item(row, model, caliber_break=True))
    else:
        # 无 detail 基线时 xl 是唯一来源，不存在 detail→xl 切换断点。
        xl_supplement = bool(xl)
        for row in xl:
            items.append(_xl_item(row, model, caliber_break=False))

    items.sort(key=lambda item: item["month"])
    series = items[-months:]
    latest = series[-1] if series else None
    previous = series[-2] if len(series) >= 2 else None

    def same_source(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool:
        return bool(a and b and a.get("source_table") == b.get("source_table"))

    mom_change = None
    mom_reason = ""
    if latest and previous:
        if same_source(latest, previous):
            mom_change = latest["sales_volume"] - previous["sales_volume"]
        else:
            mom_reason = (
                "跨口径断点：2026-06 起为 xl16888 第三方推定零售，"
                "2026-05 及以前为上险零售，不计算环比"
            )
    elif latest:
        mom_reason = "仅有单月数据，不计算环比"

    tail: list[dict[str, Any]] = []
    if latest:
        for item in reversed(series):
            if item["source_table"] != latest["source_table"]:
                break
            tail.append(item)
        tail = list(reversed(tail))[-3:]
    recent_avg = (
        round(sum(item["sales_volume"] for item in tail) / len(tail), 1)
        if len(tail) >= 3 else None
    )
    recent_reason = "" if recent_avg is not None else "同源可用月份不足 3 个，不计算近3月均值"
    first_month = len(series) == 1
    sample_small = bool(latest and latest["sales_volume"] < 100)
    break_month = CALIBER_BREAK_MONTH if any(item.get("caliber_break") for item in series) else ""

    return {
        "items": series,
        "latest": latest,
        "previous": previous,
        "source_mix": bool(detail and xl_supplement),
        "xl_supplement_months": [item["month"] for item in series if item["source_table"] == XL_TABLE],
        "caliber_break": bool(break_month),
        "caliber_break_month": break_month,
        "source_switch_month": break_month,
        "overlap_conflicts": overlap_conflicts,
        "mom_change": mom_change,
        "mom_skipped_reason": mom_reason,
        "mom_mixed_sources": bool(previous and not same_source(latest, previous)),
        "recent_3m_avg": recent_avg,
        "recent_3m_months": [item["month"] for item in tail],
        "recent_3m_mixed_sources": False,
        "recent_3m_skipped_reason": recent_reason,
        "first_month": first_month,
        "sample_small": sample_small,
        "trend_allowed": bool(recent_avg is not None and not sample_small),
    }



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

        result = data_status.verify_for_tool(CONSUMER_ID)
        # ②a 起月销量不再消费旧表 public.new_car_monthly_sales；旧表卡过期
        # 不应阻断 detail + xl16888 的读取，但 detail 自身异常仍必须报错。
        used = {SALES_TABLE, XL_TABLE}
        checks = result.get("checks") or []
        relevant = [item for item in checks if str(item.get("table")) in used]
        if result.get("status") == "error" and relevant and not any(
            item.get("status") == "error" for item in relevant
        ):
            dropped = [
                str(item.get("table")) for item in checks
                if item not in relevant and item.get("status") == "error"
            ]
            result = dict(result)
            result["status"] = "warn"
            result.pop("error", None)
            result["checks"] = relevant
            result.setdefault("warnings", []).append({
                "table": ",".join(dropped) or LEGACY_TABLE,
                "message": (
                    "已停止消费旧表 public.new_car_monthly_sales；其数据卡过期"
                    "不影响 detail + xl16888 月销量读取。"
                ),
            })
        return result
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
                f"库内明细数据截止 {cutoff}（上险零售口径）。2026-06 起明细仅国产、进口缺失，"
                "按口径断点由 xl16888 补足；不能用明细 2026-06~11 行对外引用完整口径。"
            ),
            "benchmark_cutoff_month": DETAIL_CUTOFF_MONTH,
            "legacy_table": {
                "table": LEGACY_TABLE,
                "status": "历史遗留、非主源；②a 起不再作为补月来源",
                "caliber": "口径待核，非明细表",
                "batch": "20260928",
                "month_range": ["2025-01", "2026-08"],
                "covered_model_count": 8,
                "covered_models": ["小鹏GX", "极氪9X", "理想i8", "理想L9", "蔚来ES8", "问界M8", "领克900", "魏牌V9X"],
                "usage_rule": "2026-06 起统一改用 xl16888；旧表不再参与月销量拼接。",
            },
        }

    def _coverage_xl(self, cur: Any) -> dict[str, Any]:
        cur.execute(
            f"SELECT count(*), count(DISTINCT model_name), min(period), max(period) FROM {XL_TABLE}"
        )
        total, model_count, min_month, max_month = cur.fetchone()
        cur.execute(
            f"SELECT DISTINCT import_batch FROM {XL_TABLE} WHERE import_batch IS NOT NULL ORDER BY import_batch"
        )
        batches = [row[0] for row in cur.fetchall() if row[0]]
        return {
            "storage_table": XL_TABLE,
            "caliber": XL_CALIBER,
            "source_kind": XL_SOURCE_KIND,
            "row_count": int(total),
            "covered_model_count": int(model_count),
            "month_range": [str(min_month or ""), str(max_month or "")],
            "data_cutoff_month": str(max_month or ""),
            "import_batches": batches,
            "cutoff_note": (
                f"xl16888 覆盖至 {max_month or '未知'}；2026-06 起为第三方推定零售（retail_inferred），"
                "与 2026-05 及以前的上险口径不可直接比较。"
            ),
            "usage_rule": "只作为 2026-06 起的补充段；2026-05 仅用于双源重叠校验，不合并、不取平均。",
        }

    def _resolve_model(
        self,
        cur: Any,
        model: str,
        table: str = SALES_TABLE,
        name_col: str = "model",
    ) -> tuple[str | None, str, list[str]]:
        """规范别名表 + 精确归一化匹配；模糊命中只返回候选，绝不自动取数。"""

        canonical = canonical_model(model)
        source = "xl" if table == XL_TABLE else "detail"
        norms = normalized_aliases(canonical, source)
        if _norm_model(model) not in norms:
            norms.append(_norm_model(model))
        norm_sql = _XL_NORM_SQL if table == XL_TABLE else _NORM_SQL
        cur.execute(
            f"SELECT DISTINCT {name_col} FROM {table} WHERE {norm_sql} = ANY(%s) ORDER BY {name_col}",
            (norms,),
        )
        exact = [str(row[0]) for row in cur.fetchall() if row[0] is not None]
        if len(exact) == 1:
            return exact[0], "exact_normalized", exact
        if len(exact) > 1:
            return None, "ambiguous", exact
        # 只做候选诊断，不用于取值：裸短名（如 N7）不得自动命中任何近似车型。
        cur.execute(
            f"SELECT DISTINCT {name_col} FROM {table} WHERE {norm_sql} LIKE %s ORDER BY {name_col} LIMIT 12",
            (f"%{_norm_model(model)}%",),
        )
        candidates = [str(row[0]) for row in cur.fetchall() if row[0] is not None]
        return None, ("candidate_only" if candidates else "none"), candidates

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
        canonical = canonical_model(model)
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                coverage = self._coverage(cur)
                xl_coverage = self._coverage_xl(cur)
                detail_model, detail_match, detail_candidates = self._resolve_model(
                    cur, model, SALES_TABLE, "model",
                )
                xl_model, xl_match, xl_candidates = self._resolve_model(
                    cur, model, XL_TABLE, "model_name",
                )
                if detail_model is None and xl_model is None:
                    match_type = (
                        detail_match if detail_match != "none" else xl_match
                    )
                    candidates = detail_candidates or xl_candidates
                    return self._unmatched(
                        model, match_type, candidates, coverage, xl_coverage=xl_coverage,
                    )
                detail_rows: list[dict[str, Any]] = []
                if detail_model:
                    cur.execute(
                        f"""SELECT model, {SALES_MONTH_SQL} AS sales_month,
                                   SUM(sales_volume) AS sales_volume,
                                   max(import_batch) AS import_batch
                            FROM {SALES_TABLE}
                            WHERE model = %s
                            GROUP BY model, sales_month
                            ORDER BY sales_month DESC
                            LIMIT %s""",
                        (detail_model, months),
                    )
                    detail_rows = [
                        {
                            "month": _month(row[1]),
                            "sales_volume": int(row[2]),
                            "import_batch": str(row[3]) if row[3] else "",
                        }
                        for row in cur.fetchall()
                    ]
                xl_rows: list[dict[str, Any]] = []
                if xl_model:
                    cur.execute(
                        f"""SELECT period, sales_volume, import_batch
                            FROM {XL_TABLE}
                            WHERE model_name = %s
                            ORDER BY period DESC
                            LIMIT %s""",
                        (xl_model, months),
                    )
                    xl_rows = [
                        {
                            "month": _month(row[0]),
                            "sales_volume": int(row[1]),
                            "import_batch": str(row[2]) if row[2] else "",
                        }
                        for row in cur.fetchall()
                    ]
        finally:
            conn.close()

        combined = combine_sales_series(
            detail_rows, xl_rows, months=months, model=canonical or model,
        )
        series = combined["items"]
        latest = combined["latest"]
        if latest is None:
            return self._unmatched(
                model, "no_rows", [], coverage, xl_coverage=xl_coverage,
                matched=detail_model or xl_model,
            )

        previous = combined["previous"]
        latest_batch = latest["import_batch"]
        detail_batch = next(
            (item["import_batch"] for item in reversed(series)
             if item["source_table"] == SALES_TABLE),
            "",
        )
        receipt = latest.get("receipt_id") or _detail_receipt(latest_batch, canonical)
        overlap_note = "；".join(item["note"] for item in combined["overlap_conflicts"])

        if latest["source_table"] == XL_TABLE:
            note = (
                f"库内数据｜{XL_TABLE}｜{XL_CALIBER}｜批次 {latest_batch}｜"
                f"最新月 {latest['month']}｜2026-06 起口径断点，"
                "禁止与 2026-05 及以前的上险口径直接比较或计算环比"
            )
            if overlap_note:
                note += f"；{overlap_note}"
            if combined["first_month"]:
                note += "；上市首月，样本过小，不作趋势/排名"
            elif combined["sample_small"]:
                note += "；样本过小，不作趋势/排名"
            if combined["recent_3m_avg"] is not None:
                note += f"；近3月均值 {combined['recent_3m_avg']}（仅 xl16888 同源月份）"
        else:
            note = (
                f"库内数据｜{SALES_TABLE}｜{CALIBER}｜批次 {latest_batch}｜"
                f"库内数据截止 {coverage['data_cutoff_month']}（本车型最新月 {latest['month']}）｜"
                "同月多行已SUM聚合"
            )
            if overlap_note:
                note += f"；{overlap_note}"

        cutoff_note = (
            xl_coverage["cutoff_note"]
            if latest["source_table"] == XL_TABLE
            else coverage["cutoff_note"]
        )
        if latest["source_table"] == XL_TABLE:
            cutoff_note = (
                f"明细表完整口径截止 {DETAIL_CUTOFF_MONTH}（2026-06 起仅国产、进口缺失，"
                f"不用于竞品对标）；{CALIBER_BREAK_MONTH}~{xl_coverage['data_cutoff_month']} "
                "由 xl16888 补足（第三方推定零售，非上险，跨断点不可直接比较）。"
            )

        return {
            "success": True,
            "status": "ok",
            "source": "db",
            "evidence_level": "in_library",
            "storage_table": latest["source_table"],
            "caliber": latest["caliber"],
            "model": model,
            "matched": True,
            "matched_model": canonical or detail_model or xl_model,
            "detail_model": detail_model,
            "xl_model": xl_model,
            "match_type": detail_match if detail_model else xl_match,
            "import_batch": latest_batch,
            "detail_import_batch": detail_batch,
            "latest_import_batch": latest_batch,
            "latest_source_table": latest["source_table"],
            "latest_source_label": latest["source_label"],
            "source_kind": latest.get("source_kind") or "structured",
            "source_tier": SALES_SOURCE_TIER,
            "data_cutoff_month": latest["month"],
            "latest_available_month": latest["month"],
            "data_cutoff_note": cutoff_note,
            "month_range": xl_coverage["month_range"] or coverage["month_range"],
            "source_mix": combined["source_mix"],
            "caliber_break": combined["caliber_break"],
            "caliber_break_month": combined["caliber_break_month"],
            "source_switch_month": combined["source_switch_month"],
            "overlap_conflicts": combined["overlap_conflicts"],
            "xl_supplement_months": combined["xl_supplement_months"],
            "legacy_supplement_months": [],
            "items": series,
            "latest_month_sales": latest["sales_volume"],
            "previous_month_sales": previous["sales_volume"] if previous else None,
            "mom_change": combined["mom_change"],
            "mom_skipped_reason": combined["mom_skipped_reason"],
            "previous_source_table": previous["source_table"] if previous else None,
            "mom_mixed_sources": combined["mom_mixed_sources"],
            "recent_3m_avg": combined["recent_3m_avg"],
            "recent_3m_months": combined["recent_3m_months"],
            "recent_3m_mixed_sources": combined["recent_3m_mixed_sources"],
            "recent_3m_skipped_reason": combined["recent_3m_skipped_reason"],
            "first_month": combined["first_month"],
            "sample_small": combined["sample_small"],
            "trend_allowed": combined["trend_allowed"],
            "peak_sales": max(item["sales_volume"] for item in series),
            "total_months": len(series),
            "aggregation": (
                "SUM(sales_volume) by model×month"
                if latest["source_table"] == SALES_TABLE
                else "xl16888 唯一键 (model_id, period)"
            ),
            "aggregation_detail": (
                "明细表按车型×能源×排量×系别×价格段×进口国产×月拆分，同车型同月多行已按 "
                "SUM(sales_volume) 聚合；2026-06 起为 xl16888 第三方推定零售，口径不同。"
                if latest["source_table"] == SALES_TABLE
                else "xl16888 每月每车型一行，第三方整理；2026-05 双源重叠月已并排保留，不合并。"
            ),
            "receipt_id": receipt,
            "note_template": note,
            "contract_warnings": contract.get("warnings") or [],
            "coverage": coverage,
            "xl_coverage": xl_coverage,
        }

    def _unmatched(
        self,
        model: str,
        match_type: str,
        candidates: list[str],
        coverage: dict[str, Any],
        matched: str | None = None,
        xl_coverage: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ambiguous = match_type == "ambiguous"
        status = "ambiguous" if ambiguous else "no_data"
        if ambiguous:
            reason = f"车型名匹配到多个候选：{'、'.join(candidates)}，请用车型全称重试。"
        elif match_type == "candidate_only":
            reason = (
                f"裸短名未在规范别名表中登记；仅找到近似候选：{'、'.join(candidates)}。"
                "请改用规范全称（如“日产N7”），不得自动按包含关系取数。"
            )
        else:
            reason = "库内销量表（明细/ xl16888）未匹配到该车型"
        note = (
            f"库内数据｜{SALES_TABLE} 与 {XL_TABLE}｜"
            f"明细截止 {coverage['data_cutoff_month']}、xl16888 截止 "
            f"{(xl_coverage or {}).get('data_cutoff_month', '未知')}｜"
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
            "xl_coverage": xl_coverage or {},
            "next_step": "如需联网参考，只能作为「联网数据」单独标注，不得进入月销量维度单元格。",
        }


def _chunk(result: dict[str, Any]) -> ToolChunk:
    return ToolChunk(content=[TextBlock(text=json.dumps(result, ensure_ascii=False, default=str))])


class BenchmarkMonthlySalesTool(ReadOnlyBusinessTool):
    """查询库内车型月销量（竞品对标「月销量」维度唯一来源）。"""

    name = "benchmark_monthly_sales"
    description = (
        "查询库内车型月度销量（只读）。主序列来自 public.new_car_monthly_sales_detail"
        "（上险/交强险零售，覆盖 2022-01 至 2026-05）；2026-06~2026-10 由"
        " external_data.xl16888_model_sales_monthly 补充（车主之家第三方聚合、retail_inferred"
        " 推定零售）。两段口径不同，返回 caliber_break/source_switch_month；"
        "2026-05 为双源重叠校验月，两值并排保留、不合并。环比与近 3 月均值只在同一来源内计算，"
        "跨断点不计算；只有单月时标 first_month/sample_small，不作趋势。"
        "车型名先经规范别名表做精确归一化匹配，裸短名（如 N7）只返回候选，不自动取数。"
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
