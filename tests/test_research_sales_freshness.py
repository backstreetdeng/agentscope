"""数据新鲜度与成稿密度回归（MKT-003）。

覆盖：
1. 报告最新月必须等于库内该实体最新月（detail 完整口径 + xl16888 补充段）；
2. 2026-05 之后不再无条件写死为“库内最新月”，xl 段必须标口径断点；
3. 低于密度阈值进披露、不返工；
4. 正文内联引用只认真实回执，不写占位符。

运行：
    $env:PYTHONPATH=$PWD; python -B tests/test_research_sales_freshness.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils import factsheet_builder
from utils.research_factsheet import sales_12m, sales_coverage
from utils.research_sections import (_caliber, _density, _step5_report, latest_expected_month)

FAILED: list[str] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}  {detail}")
    if not ok:
        FAILED.append(name)


def _conn():
    from tools.miit_tools import MiitService

    return MiitService()._connect()


def test_report_month_equals_entity_latest() -> None:
    series = ["零跑B10", "钛7", "坦克300"]
    data = sales_12m(series, months=12)
    coverage = data.get("coverage") or {}
    check("coverage.latest == 2026-10", coverage.get("latest") == "2026-10", coverage)
    check("明细完整口径止于 2026-05",
          coverage.get("detail_latest_complete") == "2026-05", coverage)
    check("口径断点标 2026-06", coverage.get("caliber_break_month") == "2026-06", coverage)

    conn = _conn()
    try:
        for item in data.get("series") or []:
            months = [row["period"] for row in item["months"]]
            if not months:
                check(f"{item['series']} 显式标时序缺失", bool(item.get("timeline_note")), item)
                continue
            check(f"{item['series']} 报告最新月=序列最大月",
                  item["latest_month"] == max(months), (item["latest_month"], months[-1]))
            latest_hl = max(m for m in months if m <= "2026-05") if any(
                m <= "2026-05" for m in months) else ""
            latest_xl = max((m for m in months if m > "2026-05"), default="")
            check(f"{item['series']} 按时序越过 2026-05 时必有 xl 段",
                  (not latest_xl) or item.get("caliber_break") is True,
                  (latest_xl, item.get("caliber_break")))
            check(f"{item['series']} 序列不含未来月", item["latest_month"] <= coverage["latest"],
                  item["latest_month"])
            check(f"{item['series']} 月份连续标注口径来源",
                  all(row.get("source_table") for row in item["months"]), item["months"][:1])
            check(f"{item['series']} 明细最新月与库内一致",
                  (not latest_hl) or latest_hl == "2026-05", latest_hl)
    finally:
        conn.close()

    b10 = next((item for item in data.get("series") or [] if item["series"] == "零跑B10"), None)
    check("零跑B10 在本次名单中", b10 is not None, series)
    if b10:
        check("零跑B10 最新月为 2026-10", b10["latest_month"] == "2026-10", b10["latest_month"])
        check("零跑B10 最新月来源为 xl16888",
              b10.get("latest_source") == factsheet_builder.SALES_XL_TABLE, b10.get("latest_source"))


def test_factsheet_coverage() -> None:
    conn = _conn()
    try:
        coverage = factsheet_builder.sales_coverage(conn, factsheet_builder.Metrics())
    finally:
        conn.close()
    check("factsheet 最新月 2026-10", coverage.get("latest") == "2026-10", coverage)
    check("factsheet 明细完整口径 2026-05",
          coverage.get("detail_latest_complete") == "2026-05", coverage)


def _pool_and_sales() -> tuple[list[dict], dict]:
    pool = []
    sales_series = []
    for index in range(10):
        name = f"测试车{index}"
        receipt = f"RCPT-MIIT-{index:010X}"
        pool.append({
            "series": name, "brand": "测试", "price_lo": "20.0", "price_hi": "24.0",
            "price_subband": "20-22.5万", "boxy_flag": "AUTO_BOXY",
            "body_structure": "SUV", "seats": "5", "powertrain": "插混",
            "receipt": receipt, "as_of": "2026-12-01", "tier": "P0",
        })
        sales_series.append({
            "series": name, "total": 1000 + index, "detail_total": 1000 + index, "xl_total": 200,
            "latest_month": "2026-10", "latest_volume": 200, "latest_source": "xl",
            "caliber_break": True, "months_count": 12, "timeline_status": "ok",
            "timeline_note": "", "stale": False, "stale_reason": "",
            "receipt": f"RCPT-SALES12-{index:010X}", "as_of": "2025-11~2026-10", "tier": "P0",
            "months": [],
        })
    sales = {
        "status": "ok", "series": sales_series, "unmatched_models": [],
        "period_range": "2025-11~2026-05",
        "coverage": {"detail_latest_complete": "2026-05", "xl_latest": "2026-10",
                     "latest": "2026-10", "caliber_break_month": "2026-06"},
        "query_budget": {"models_stale_count": 0, "models_missing_timeline_count": 0},
    }
    return pool, sales


def test_report_dynamic_month_and_citation() -> None:
    pool, sales = _pool_and_sales()
    coverage = sales["coverage"]
    caliber = _caliber({}, {"series": pool}, {"series": pool}, coverage)
    matrix = {
        "occupied": [{"price": "20-22.5万", "size": "中型(4700-4900)", "seats": "5座",
                      "powertrain": "插混", "boxy_series": [pool[0]["series"]], "boxy_sales": 1200}],
        "empty_validated": [], "empty_raw_count": 30,
    }
    falsified = {"rows": [], "summary": {"candidates": 0, "true_opportunities": 0,
                                         "pseudo_demand": 0, "evidence_blank": 0,
                                         "no_demand_cells": 0, "cut": []}}
    report = _step5_report(
        "测试题", {}, pool, sales, [], {"sources": {}, "matrix": matrix}, [],
        falsified=falsified, caliber=caliber, counter_args=[], wide={},
        source_audit={"distinct_sources": 20, "by_channel": {"参数/价格": 10, "销量": 10},
                      "calls": {"params": 1, "sales": 1}},
    )
    check("报告显示动态最新月 2026-10", "最新月（2026-10）" in report, report[:200])
    check("不再写死 2026-05 为库内最新月", "2026-05（库内最新月）" not in report, "")
    check("正文含真实回执引用", "RCPT-SALES12-0000000000" in report, "")
    check("不写占位回执符", "RCPT-SALES12-*" not in report and "RCPT-PRICE-*" not in report, "")
    check("口径声明写明细完整口径", "明细完整口径至 2026-05" in report, "")


def test_density_disclosure() -> None:
    low = _density("## 1（图1）\n无引用", {"distinct_sources": 3})
    check("低密度列入披露", "inline_citations" in low["shortfalls"]
          and "independent_sources" in low["shortfalls"], low)
    check("披露文案不返工", all("不返工" in text for text in low["disclosures"]), low["disclosures"])
    high_report = "（图1）（图2）" + " ".join(f"RCPT-X-{i:010X}" for i in range(21))
    high = _density(high_report, {"distinct_sources": 9})
    check("达阈值无披露", not high["shortfalls"] and not high["disclosures"], high)
    check("latest_expected_month 取最大值",
          latest_expected_month([{"latest_month": "2026-05"}, {"latest_month": "2026-10"}]) == "2026-10",
          "")


def test_web_fetch_limit() -> None:
    from utils.research_pipeline import _web_fetch_limit

    previous = os.environ.pop("RESEARCH_WEB_FETCH_LIMIT", None)
    try:
        check("默认正文穿透上限 8", _web_fetch_limit() == 8, _web_fetch_limit())
        os.environ["RESEARCH_WEB_FETCH_LIMIT"] = "10"
        check("可配置为 10", _web_fetch_limit() == 10, _web_fetch_limit())
        os.environ["RESEARCH_WEB_FETCH_LIMIT"] = "999"
        check("上限封顶 20", _web_fetch_limit() == 20, _web_fetch_limit())
    finally:
        os.environ.pop("RESEARCH_WEB_FETCH_LIMIT", None)
        if previous is not None:
            os.environ["RESEARCH_WEB_FETCH_LIMIT"] = previous


def main() -> int:
    test_report_month_equals_entity_latest()
    test_factsheet_coverage()
    test_report_dynamic_month_and_citation()
    test_density_disclosure()
    test_web_fetch_limit()
    if FAILED:
        print(f"\nFAILED {len(FAILED)}: {FAILED}")
        return 1
    print("\nALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
