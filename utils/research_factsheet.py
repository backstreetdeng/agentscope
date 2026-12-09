"""20-25 万方盒子「全集枚举 + 逐车型 12 月销量」能力（MKT-002 STEP1/STEP2）。

复用 `utils/factsheet_builder.py` 的冻结判据与查询逻辑，
不另写一套口径：
- STEP1：价格台账 + 工信部参数 → 价格带候选全集 + 方盒子几何代理判定；
- STEP2：上险零售 `public.new_car_monthly_sales_detail` 逐车型近 12 个月销量。

只读 146，不写库；不调用模型。`build_run` 会下载价格台账 CSV（失败回退缓存）。
"""
from __future__ import annotations

import csv
import hashlib
from pathlib import Path
from typing import Any

from utils import factsheet_builder

ROOT = Path(__file__).resolve().parents[1]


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
    """STEP2：仅在 STEP1 有名单后执行，逐车型取近 N 个月上险零售销量。"""
    names = [str(name).strip() for name in series_names if str(name).strip()]
    if not names:
        return {"status": "blocked_no_universe", "series": [], "unmatched_models": []}
    module = factsheet_builder
    from tools.miit_tools import MiitService

    conn = MiitService()._connect()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT DISTINCT year, month FROM public.new_car_monthly_sales_detail "
            "ORDER BY year DESC, month DESC LIMIT %s", (int(months),))
        periods = [(int(row[0]), int(row[1])) for row in cur.fetchall()]
        if not periods:
            return {"status": "empty", "series": [], "unmatched_models": names}
        cur.execute(
            "SELECT model, year, month, sum(sales_volume) AS v "
            "FROM public.new_car_monthly_sales_detail "
            "WHERE (year, month) IN %s GROUP BY 1,2,3 ORDER BY 1,2,3",
            (tuple(periods),))
        rows = cur.fetchall()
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

    buckets: dict[str, dict[tuple[int, int], int]] = {name: {} for name in names}
    unmatched: set[str] = set()
    for model, year, month, volume in rows:
        target = match(str(model))
        if not target:
            unmatched.add(str(model))
            continue
        buckets[target][(int(year), int(month))] = buckets[target].get((int(year), int(month)), 0) + int(volume or 0)

    out: list[dict[str, Any]] = []
    for name in names:
        monthly = sorted(buckets[name].items())
        if not monthly:
            continue
        total = sum(value for _, value in monthly)
        out.append({
            "series": name,
            "months": [{"period": f"{year}-{month:02d}", "volume": value} for (year, month), value in monthly],
            "total": total,
            "latest_month": f"{monthly[-1][0][0]}-{monthly[-1][0][1]:02d}",
            "receipt": _receipt("SALES12", name + "|" + ",".join(f"{y}-{m:02d}" for y, m in periods)),
            "as_of": f"{periods[-1][0]}-{periods[-1][1]:02d}~{periods[0][0]}-{periods[0][1]:02d}",
            "tier": "P0-上险零售",
        })
    out.sort(key=lambda item: item["total"], reverse=True)
    return {
        "status": "ok" if out else "empty",
        "series": out,
        "unmatched_models": sorted(unmatched)[:30],
        "months": len(periods),
        "period_range": f"{periods[-1][0]}-{periods[-1][1]:02d}~{periods[0][0]}-{periods[0][1]:02d}",
    }
