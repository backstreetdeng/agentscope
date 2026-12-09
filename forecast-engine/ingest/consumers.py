# -*- coding: utf-8 -*-
"""消费方声明：谁在读哪张表、要求什么口径、期望最新到哪个月。

与 `data_source_card.consumed_by` 互为表里：
- 卡上的 consumed_by 是「数据源视角」的反向索引；
- 这里是「消费方视角」的正向声明。
两者对不上（声明了但卡没登记、卡登记了但没有声明、表名不一致）都要报出来。

判表原则（写进代码注释，防止再按时间戳选表）：
    选表看**口径 + 覆盖**，不看「谁的时间戳更新」。
    2026-08 截止的 8 款车表，覆盖窄、口径来源依赖派生；
    2026-05 截止的 1,580 款车明细表，覆盖宽、口径链完整（上险/零售）。
    前者时间新但不能替代后者；跨口径（批发 vs 零售/上险）更不可互换。

min_latest_month 是「期望最新到哪个月」的下限：
- 实际表的最新月 >= 该值才算满足；低于即判数据契约不满足，消费方应报错而不是静默读旧表。
- 非月度数据源用 None，表示不做月份下限约束。
"""
from __future__ import annotations

# caliber_kind 的机器码 → 人读标签。判表只认机器码。
CALIBER_LABELS = {
    "retail_insurance": "上险/零售",
    "retail": "零售",
    "retail_inferred": "零售（推断）",
    "wholesale": "批发",
    "policy": "政策",
    "reputation": "口碑",
    "document": "文档",
    "qualitative": "定性",
    "config": "配置",
    "archive": "档案",
    "price_benefit": "价格权益",
    "external": "外部变量",
    None: "归属待定",
}


def _c(consumer: str, module: str, kind: str, table: str, caliber: str,
       min_latest_month: str | None, note: str = "") -> dict:
    return {
        "consumer": consumer,
        "module": module,
        "kind": kind,
        "table": table,
        "required_caliber": caliber,
        "min_latest_month": min_latest_month,
        "note": note,
    }


CONSUMERS: list[dict] = [
    _c("benchmark_monthly_sales", "tools/benchmark_sales_tools.py", "tool",
       "public.new_car_monthly_sales_detail", "retail_insurance", "2026-05",
       "竞品对标月销量主源；覆盖 1,580 款、2022-01~2026-05"),
    _c("benchmark_monthly_sales", "tools/benchmark_sales_tools.py", "tool",
       "public.new_car_monthly_sales", "retail_insurance", "2026-08",
       "仅对 8 款车的 2026-06~08 补月；口径待核，非主源"),
    _c("benchmark_policy_documents", "tools/benchmark_policy_tools.py", "tool",
       "external_data.policy_document", "policy", "2026-11",
       "行业级/地方级政策背景，非车型级证据"),
    _c("market_data.monthly_sales_read", "mcp/market_data/monthly_sales_read.py", "service",
       "public.new_car_monthly_sales_by_energy", "retail", "2026-05"),
    _c("market_data.monthly_sales_read", "mcp/market_data/monthly_sales_read.py", "service",
       "public.new_car_monthly_sales", "retail_insurance", "2026-08"),
    _c("market_data.policy_read", "mcp/market_data/api_read_models.py", "service",
       "policy_record", "policy", None, "业务政策台账；当前账号无 SELECT，无法核对"),
    _c("market_data.reputation_read", "mcp/market_data/reputation_sources.py", "service",
       "public.autohome_koubei", "reputation", None),
    _c("market_data.reputation_read", "mcp/market_data/reputation_sources.py", "service",
       "public.dongchedi_koubei", "reputation", None),
    _c("market_data.reputation_read", "mcp/market_data/reputation_sources.py", "service",
       "public.new_car_reputation_review_tag", "reputation", None),
    _c("reputation_monitor_dashboard", "192.168.3.146:8020", "dashboard",
       "bci.comment_item", "reputation", None,
       "口碑采集监控看板；只看板消费，不进竞品/预测链路"),
    _c("reputation_monitor_dashboard", "192.168.3.146:8020", "dashboard",
       "bci.comment_task", "reputation", None,
       "8020 /api/tasks、/api/summary(tasks_today/last_task)"),
    _c("competitor_insight.report_api", "competitor_insight/server/report_api.py", "service",
       "bci.report", "reputation", None,
       "报告写入/读取/导出：report_service 写 bci.report，app.py /api/bci/report/* 与 /export 供页面/下载"),
    _c("reputation_monitor_dashboard", "192.168.3.146:8020", "dashboard",
       "bci.mp_article", "document", None,
       "8020 /api/mp_articles、/api/mp_trend、/api/summary(mp_*)"),
    _c("we_mp_rss_ui", "192.168.3.146:8002", "ui",
       "sqlite://146/we-mp-rss/articles", "document", None,
       "we-mp-rss 自身页面；仅前端展示，不进竞品/预测链路"),
    _c("CHRONOS-010/tools/oil_panel_eastmoney.py", "CHRONOS-010/tools/oil_panel_eastmoney.py",
       "script", "external_data.observation_raw", "external", "2026-11",
       "油价面板任务读取，非生产链路"),
    _c("competitor_insight.analysis_service", "competitor_insight/server/analysis_service.py", "service",
       "public.autohome_koubei", "reputation", None),
    _c("competitor_insight.analysis_service", "competitor_insight/server/analysis_service.py", "service",
       "public.new_car_reputation_review_tag", "reputation", None),
    _c("competitor_insight.archive_api", "competitor_insight/server/archive_api.py", "service",
       "user_insight.interview", "qualitative", None),
    _c("customer_insight.retrieval_service", "customer_insight/retrieval_service.py", "service",
       "user_insight.interview", "qualitative", None),
    _c("competitor_insight.archive_store", "competitor_insight/server/archive_store.py", "service",
       "bci.archive", "archive", None),
    _c("miit.params_search", "tools/miit_tools.py", "tool",
       "miit.ods_pz_detail_info", "config", None),
    _c("forecast_engine.events_export", "forecast-engine/events/export_events.py", "pipeline",
       "external_data.policy_event", "policy", None),
    _c("forecast_engine.agent_tools", "forecast-engine/agent/tools.py", "tool",
       "forecast-engine/db/market.db#indicators", "retail", None),
    _c("forecast_engine.ingest.province", "forecast-engine/ingest/ingest_province.py", "pipeline",
       "forecast-engine/db/market.db#indicators", "retail", None),
    _c("forecast_engine.ingest.detail", "forecast-engine/ingest/detail.py", "pipeline",
       "public.new_car_monthly_sales_detail", "retail_insurance", "2026-05"),
    _c("forecast_engine.ingest.detail", "forecast-engine/ingest/detail.py", "pipeline",
       "public.new_car_monthly_sales_by_energy", "retail", "2026-05"),
    _c("forecast_engine.ingest.detail", "forecast-engine/ingest/detail.py", "pipeline",
       "public.new_car_monthly_sales", "retail_insurance", "2026-08"),
    _c("data_pipeline.matrix", "scripts/data_pipeline.py", "cli",
       "public.new_car_monthly_sales_detail", "retail_insurance", None),
]


def by_consumer(consumer_id: str) -> list[dict]:
    return [item for item in CONSUMERS if item["consumer"] == consumer_id]


def by_table(table: str) -> list[dict]:
    return [item for item in CONSUMERS if item["table"] == table]


def caliber_label(kind: str | None) -> str:
    return CALIBER_LABELS.get(kind, kind or "未标注")
