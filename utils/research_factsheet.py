"""20-25 万方盒子「全集枚举 + 逐车型 12 月销量」能力（MKT-002 STEP1/STEP2）。

复用 `utils/factsheet_builder.py` 的冻结判据与查询逻辑，
不另写一套口径：
- STEP1：价格台账 + 工信部参数 → 价格带候选全集 + 方盒子几何代理判定；
- STEP2：上险零售 `public.new_car_monthly_sales_detail`（至 2026-05 完整口径）+
  xl16888 第三方推定零售 `external_data.xl16888_model_sales_monthly`（2026-06 起）
  逐车型时序；两个口径分开标注，跨断点不求和、不算环比。

只读 146，不写库；不调用模型。`build_run` 会下载价格台账 CSV（失败回退缓存）。
"""
from __future__ import annotations

import csv
import hashlib
import os
from datetime import date
from pathlib import Path
from typing import Any

from utils import factsheet_builder

ROOT = Path(__file__).resolve().parents[1]

# 口径断点与表名与 tools/benchmark_sales_tools.py 保持同一来源，避免两套写法漂移。
DETAIL_TABLE = "public.new_car_monthly_sales_detail"
XL_TABLE = "external_data.xl16888_model_sales_monthly"
DETAIL_CUTOFF_MONTH = "2026-05"   # 明细表完整口径（上险）截止月
XL_CALIBER = "retail_inferred（第三方推定零售）"
CALIBER_BREAK_MONTH = "2026-06"


def _month(value: Any) -> str:
    if isinstance(value, date):
        return value.strftime("%Y-%m")
    return str(value or "")[:7]


def sales_coverage(conn) -> dict[str, Any]:
    """读两表实际覆盖：明细完整口径截止月 + xl16888 最新月 + 应到最新月。"""
    cur = conn.cursor()
    cur.execute(f"SELECT max(make_date(year, month, 1)) FROM {DETAIL_TABLE}")
    detail_max = _month(cur.fetchone()[0])
    cur.execute(f"SELECT max(period) FROM {XL_TABLE}")
    xl_max = _month(cur.fetchone()[0])
    # 明细 2026-06 起仅国产、进口缺失，不能当完整口径；完整段止于 DETAIL_CUTOFF_MONTH。
    detail_complete = min(detail_max, DETAIL_CUTOFF_MONTH) if detail_max else ""
    latest = max(x for x in (detail_complete, xl_max) if x) if (detail_complete or xl_max) else ""
    return {
        "detail_table": DETAIL_TABLE,
        "detail_latest_raw": detail_max,
        "detail_latest_complete": detail_complete,
        "detail_months_after_cutoff": bool(detail_max and detail_max > DETAIL_CUTOFF_MONTH),
        "xl_table": XL_TABLE,
        "xl_caliber": XL_CALIBER,
        "xl_latest": xl_max,
        "latest": latest,
        "caliber_break_month": CALIBER_BREAK_MONTH if xl_max and xl_max >= CALIBER_BREAK_MONTH else "",
    }


def _receipt(prefix: str, key: str) -> str:
    return f"RCPT-{prefix}-{hashlib.sha1(key.encode('utf-8')).hexdigest()[:10].upper()}"


def enumerate_universe(price_lo: float = 20.0, price_hi: float = 25.0,
                       out_dir: str | Path | None = None) -> dict[str, Any]:
    """STEP1：按「品类 × 价格带」反查在售车型全集（方盒子几何代理）。"""
    module = factsheet_builder
    module.PRICE_LO, module.PRICE_HI = float(price_lo), float(price_hi)
    target = Path(out_dir) if out_dir else ROOT / "outputs" / "MKT-002" / "_factsheet"
    meta = module.build_run(target)
    rows = list(csv.DictReader((target / "factsheet.csv").open(encoding="utf-8-sig")))
    series: list[dict[str, Any]] = []
    for row in rows:
        if row.get("boxy_flag") not in {"AUTO_BOXY", "MANUAL_REVIEW"}:
            continue
        series.append({
            "series": row.get("series") or "",
            "brand": row.get("brand") or "",
            "price_lo": row.get("price_lo_wan") or "",
            "price_hi": row.get("price_hi_wan") or "",
            "price_subband": row.get("price_subband") or "",
            "boxy_flag": row.get("boxy_flag") or "",
            "body_structure": row.get("body_structure") or "",
            "seats": row.get("seats") or "",
            "powertrain": row.get("powertrain_class") or "",
            "receipt": row.get("price_receipt") or row.get("miit_receipt") or "",
            "as_of": row.get("price_as_of") or "",
            "tier": row.get("price_tier") or row.get("miit_tier") or "",
        })
    return {
        "status": "ok" if series else "empty",
        "series": series,
        "counts": meta.get("counts") or {},
        "matrix": meta.get("matrix") or {},
        "receipts": meta.get("receipts") or 0,
        "as_of": meta.get("generated_at") or "",
        "out_dir": str(target),
        "tool_calls": meta.get("tool_calls") or {},
    }


def sales_12m(series_names: list[str], months: int = 12) -> dict[str, Any]:
    """STEP2：仅在 STEP1 有名单后执行，逐车型取近 N 个月零售时序。

    - 明细表（上险，完整口径）取至 2026-05 的近 N 个月；
    - xl16888（第三方推定零售）取 2026-06 起的补充段；
    - 两段逐月列同一序列，逐月带 ``caliber_break`` 标记，不跨断点求和/算环比；
    - 每款车带 ``latest_month``（该实体库内最新月）与 ``timeline_status``；
      不足 N 个月或全无记录时显式写「时序缺失」，不静默丢车。
    """
    names = [str(name).strip() for name in series_names if str(name).strip()]
    if not names:
        return {"status": "blocked_no_universe", "series": [], "unmatched_models": []}
    try:
        budget_limit = int(os.getenv("RESEARCH_SALES_MODEL_BUDGET", "300"))
    except (TypeError, ValueError):
        budget_limit = 300
    budget_limit = max(1, min(budget_limit, 1000))
    models_skipped = names[budget_limit:]
    names = names[:budget_limit]
    module = factsheet_builder
    from tools.miit_tools import MiitService

    conn = MiitService()._connect()
    try:
        coverage = sales_coverage(conn)
        detail_cutoff = coverage["detail_latest_complete"] or DETAIL_CUTOFF_MONTH
        cur = conn.cursor()
        cur.execute(
            "SELECT DISTINCT year, month FROM public.new_car_monthly_sales_detail "
            "WHERE make_date(year, month, 1) <= %s::date "
            "ORDER BY year DESC, month DESC LIMIT %s",
            (f"{detail_cutoff}-01", int(months)),
        )
        periods = [(int(row[0]), int(row[1])) for row in cur.fetchall()]
        if not periods:
            return {"status": "empty", "series": [], "unmatched_models": names,
                    "coverage": coverage, "query_budget": {"db_queries": 1}}
        cur.execute(
            "SELECT model, year, month, sum(sales_volume) AS v "
            "FROM public.new_car_monthly_sales_detail "
            "WHERE (year, month) IN %s GROUP BY 1,2,3 ORDER BY 1,2,3",
            (tuple(periods),))
        rows = cur.fetchall()
        cur.execute(
            "SELECT model_name, period, sales_volume, import_batch "
            "FROM external_data.xl16888_model_sales_monthly "
            "WHERE period > %s ORDER BY model_name, period",
            (detail_cutoff,),
        )
        xl_rows = cur.fetchall()
    finally:
        conn.close()

    norm_map = {module.norm(name): name for name in names}
    aliases = getattr(module, "ALIASES", {})

    def match(model: str) -> str | None:
        key = module.norm(model)
        if key in norm_map:
            return norm_map[key]
        alias = aliases.get(key)
        if alias and alias in names:
            return alias
        for norm_name, name in sorted(norm_map.items(), key=lambda item: -len(item[0])):
            if len(norm_name) >= 2 and (norm_name in key or key in norm_name):
                return name
        return None

    # 逐月序列：period -> {volume, source_table, caliber_break}
    buckets: dict[str, dict[str, dict[str, Any]]] = {name: {} for name in names}
    unmatched: set[str] = set()
    for model, year, month, volume in rows:
        target = match(str(model))
        if not target:
            unmatched.add(str(model))
            continue
        period = f"{int(year)}-{int(month):02d}"
        slot = buckets[target].setdefault(period, {"volume": 0, "source_table": DETAIL_TABLE,
                                                   "caliber_break": False})
        slot["volume"] += int(volume or 0)
    xl_matched = 0
    for model, period, volume, batch in xl_rows:
        target = match(str(model))
        if not target:
            continue
        xl_matched += 1
        buckets[target][str(period)[:7]] = {
            "volume": int(volume or 0),
            "source_table": XL_TABLE,
            "caliber_break": True,
            "import_batch": str(batch or ""),
        }

    latest_expected = coverage["latest"]
    out: list[dict[str, Any]] = []
    missing_timeline: list[str] = []
    stale_series: list[str] = []
    for name in names:
        monthly = sorted(buckets[name].items())
        if not monthly:
            missing_timeline.append(name)
            out.append({
                "series": name, "months": [], "total": 0, "detail_total": 0, "xl_total": 0,
                "latest_month": "", "latest_volume": 0, "latest_source": "",
                "caliber_break": False, "months_count": 0,
                "timeline_status": "missing", "timeline_note": "时序缺失：库内无该车系销量记录",
                "stale": bool(latest_expected), "stale_reason": (
                    f"库内无销量记录，落后应到 {latest_expected}" if latest_expected else ""),
                "receipt": "", "as_of": "", "tier": "P0-上险零售",
            })
            continue
        detail_total = sum(v["volume"] for _, v in monthly if not v["caliber_break"])
        xl_total = sum(v["volume"] for _, v in monthly if v["caliber_break"])
        latest_month, latest_slot = monthly[-1]
        timeline_status = "ok" if len(monthly) >= int(months) else "insufficient"
        timeline_note = "" if timeline_status == "ok" else (
            f"时序缺失：仅 {len(monthly)} 个月（要求 {int(months)} 个月）")
        if timeline_status != "ok":
            missing_timeline.append(name)
        stale = bool(latest_expected) and latest_month < latest_expected
        if stale:
            stale_series.append(name)
        out.append({
            "series": name,
            "months": [{"period": period, **slot} for period, slot in monthly],
            "total": detail_total,          # 同口径求和：只加上险完整段
            "detail_total": detail_total,
            "xl_total": xl_total,           # 第三方推定段单列，不与上险相加
            "latest_month": latest_month,
            "latest_volume": latest_slot["volume"],
            "latest_source": latest_slot["source_table"],
            "caliber_break": any(slot["caliber_break"] for _, slot in monthly),
            "months_count": len(monthly),
            "timeline_status": timeline_status,
            "timeline_note": timeline_note,
            "stale": stale,
            "stale_reason": (
                f"库内该车系最新 {latest_month}，落后应到 {latest_expected}" if stale else ""),
            "receipt": _receipt("SALES12", name + "|" + ",".join(p for p, _ in monthly)),
            "as_of": f"{monthly[0][0]}~{latest_month}",
            "tier": "P0-上险零售 / P1-第三方推定零售",
        })
    out.sort(key=lambda item: item["total"], reverse=True)
    return {
        "status": "ok" if any(item["months"] for item in out) else "empty",
        "series": out,
        "unmatched_models": sorted(unmatched)[:30],
        "months": len(periods),
        "period_range": f"{periods[-1][0]}-{periods[-1][1]:02d}~{periods[0][0]}-{periods[0][1]:02d}",
        "coverage": coverage,
        "query_budget": {
            "db_queries": 4,
            "budget_limit": budget_limit,
            "models_requested": len(names) + len(models_skipped),
            "models_processed": len(names),
            "models_skipped_by_budget": len(models_skipped),
            "models_with_timeline": sum(1 for item in out if item["months"]),
            "xl_rows_scanned": len(xl_rows),
            "xl_rows_matched": xl_matched,
            "models_missing_timeline": missing_timeline[:30],
            "models_missing_timeline_count": len(missing_timeline),
            "models_stale": stale_series[:30],
            "models_stale_count": len(stale_series),
        },
    }
