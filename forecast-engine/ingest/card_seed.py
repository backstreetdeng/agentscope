# -*- coding: utf-8 -*-
"""核心数据源卡的初始登记。

每张卡只描述“这份数据是什么、放哪张表、多久更新一次、谁在读”，不含业务明细。
parser 为 None 表示只登记与新鲜度检查，暂不接自动入库。

两个必须填的字段（2026-11-30 起）：
- caliber_kind：口径代码，机器判表只认口径与覆盖，不认“谁的时间戳更新”；
  8 月截止的 8 款车表不如 5 月截止的 1,580 款表。
- consumed_by：反向索引，谁在读这张表；空列表即“数据进来了没人用”，应能被查出来。
"""
from __future__ import annotations

from datetime import date

TODAY = date.today()


def _reader(consumer: str, module: str, kind: str = "service", note: str = "") -> dict:
    item = {"consumer": consumer, "module": module, "kind": kind}
    if note:
        item["note"] = note
    return item


CARDS: list[dict] = [
    {
        "card_id": "sales_model_energy",
        "name": "车型×能源月度销量（标准 5 字段）",
        "caliber": "乘用车零售口径，单位辆；一行=车型×新能源类型×自然月；同一车型同一月份多来源时以最新文件覆盖，不累加。",
        "caliber_kind": "retail",
        "fields": [
            {"name": "年", "type": "int", "required": True},
            {"name": "月", "type": "int", "required": True},
            {"name": "车型", "type": "str", "required": True},
            {"name": "新能源类型", "type": "enum", "required": True,
             "values": ["传统燃料", "纯电动", "常规混合动力", "插电式混合动力", "燃料电池"]},
            {"name": "数量", "type": "int", "required": True},
        ],
        "coverage_start": "2025-01",
        "coverage_end": "2026-05",
        "provider": "业务（月度数据.xlsx，历史文件）",
        "provided_date": date(2026, 10, 14),
        "target_table": "public.new_car_monthly_sales_by_energy",
        "parser": "model_energy_5field",
        "cadence": "monthly",
        "latest_batch": "20261014-f86815c0ffd0",
        "latest_data_month": "2026-05",
        "status": "active",
        "consumed_by": [
            _reader("market_data.monthly_sales_read", "mcp/market_data/monthly_sales_read.py"),
            _reader("forecast_engine.ingest.detail", "forecast-engine/ingest/detail.py", "pipeline",
                    "明细派生聚合时反查能源表重叠月"),
        ],
        "notes": "19,349 行 / 1,224 车型；由 ops/import_monthly_model_sales.py 发布。",
    },
    {
        "card_id": "sales_model_legacy",
        "name": "重点车型上市后销量（宽表：月份×车型）",
        "caliber": "重点车型月度销量，单位辆；首列为月份，其余每列为车型；month_index 为上市后第 N 个有量月份。",
        "caliber_kind": "retail_insurance",
        "fields": [
            {"name": "日期组合_新 (月)", "type": "month", "required": True},
            {"name": "<车型名>×N", "type": "int", "required": False},
        ],
        "coverage_start": "2025-01",
        "coverage_end": "2026-08",
        "provider": "业务（典型车型上市后销量.xlsx，外部目录 乘用车-新车明细板块-0927）",
        "provided_date": date(2026, 9, 28),
        "target_table": "public.new_car_monthly_sales",
        "parser": "wide_month_model",
        "cadence": "monthly",
        "latest_batch": "20260928",
        "latest_data_month": "2026-08",
        "status": "legacy",
        "consumed_by": [
            _reader("benchmark_monthly_sales", "tools/benchmark_sales_tools.py", "tool",
                    "竞品对标 2026-06~08 补月来源（仅 8 款车，批次 20260928，口径待核、非明细表）"),
            _reader("market_data.monthly_sales_read", "mcp/market_data/monthly_sales_read.py"),
            _reader("forecast_engine.ingest.detail", "forecast-engine/ingest/detail.py", "pipeline",
                    "派生聚合时校验重叠月"),
        ],
        "notes": "历史遗留、非主源：8 款车型是明细表同名子集，2025-01~2026-05 重叠 83/83 格一致；2026-06~08 共 24 行为本表独有，作为这 8 款车的补充月保留可用（批次 20260928，口径待核、非明细表）。引用补月必须写死旧表来源与旧表批次，不得与明细表批次混写。",
    },
    {
        "card_id": "sales_model_retail_sync",
        "name": "重点车型总量表派生同步（零售明细 → 8 款车型总量）",
        "caliber": "派生口径：由 public.new_car_monthly_sales_by_energy 按车型×月求和；与源表重叠月逐格一致才增量写入；month_index 为上市后第 N 个有量月。",
        "caliber_kind": "retail_insurance",
        "fields": [
            {"name": "model", "type": "str", "required": True},
            {"name": "sales_month", "type": "month", "required": True},
            {"name": "sales_volume", "type": "int", "required": True},
        ],
        "coverage_start": "2025-01",
        "coverage_end": "2026-08",
        "provider": "系统派生（pipeline.sync_legacy_from_energy）",
        "provided_date": None,
        "target_table": "public.new_car_monthly_sales",
        "parser": "energy_to_legacy",
        "cadence": "monthly",
        "latest_batch": None,
        "latest_data_month": "2026-08",
        "status": "legacy",
        "consumed_by": [
            _reader("benchmark_monthly_sales", "tools/benchmark_sales_tools.py", "tool",
                    "仅 2026-06~08 补月（同 target_table，旧表批次 20260928）"),
            _reader("market_data.monthly_sales_read", "mcp/market_data/monthly_sales_read.py"),
        ],
        "notes": "历史遗留、非源表：与 sales_model_legacy 指向同一张表，是宽表的派生同步器；2026-06~08（批次 20260928，口径待核、非明细表）作为 8 款车补充月保留可用，引用时必须注明旧表来源与旧表批次。",
    },
    {
        "card_id": "sales_model_detail",
        "name": "车型级上险明细（19 列，含属性与分段字段标记）",
        "caliber": "上险（交强险）零售口径，单位辆；粒度=车型×能源×排量×系别×价格段×进口国产×月，无省份。2022-01~2026-05 全字段；2026-06~11 国产+进口完整入库，按核心字段降级入库。",
        "caliber_kind": "retail_insurance",
        "fields": [
            {"name": "年/月/车型/数量", "type": "core", "required": True},
            {"name": "新能源类型", "type": "energy", "required": False},
            {"name": "企业简称/品牌/车型系别/车型类别/车型级别/价格段/是否豪华/进口国产/新车型系别/排量L/排量段/电动汽车续驶里程/价格区间", "type": "attr", "required": False},
        ],
        "coverage_start": "2022-01",
        "coverage_end": "2026-11",
        "provider": "业务（月度报告用上险数据国产+进口2022-2026.5-发送版.xlsx；2026.6-2026.11-月报版-全量含进口.csv）",
        "provided_date": date(2026, 11, 30),
        "target_table": "public.new_car_monthly_sales_detail",
        "parser": "insurance_detail_full",
        "cadence": "monthly",
        "latest_batch": "20261209-84b75d24f575",
        "latest_data_month": "2026-11",
        "status": "active",
        "consumed_by": [
            _reader("benchmark_monthly_sales", "tools/benchmark_sales_tools.py", "tool",
                    "竞品对标「月销量」主源；同月多行按销量求和"),
            _reader("forecast_engine.ingest.detail", "forecast-engine/ingest/detail.py", "pipeline",
                    "派生能源表/重点车型总量表；字段可用性矩阵"),
            _reader("data_pipeline.matrix", "scripts/data_pipeline.py", "cli",
                    "字段可用性矩阵输出"),
        ],
        "notes": ("与 public.new_car_monthly_sales 重叠 2025-01~2026-05 共 83/83 格一致、与 by_energy "
                  "19,349/19,349 格一致，确认同为上险零售口径。2022-01~2026-05 全字段（1,580 车型）；"
                  "2026-06~11 由批次 20261209-84b75d24f575 补全为国产+进口（国产 13,355 行/9,546,562 辆 + "
                  "进口 1,395 行/160,691 辆），累计 1,665 车型；进口月量 226~243 行、2.36~2.97 万辆，"
                  "与 2026-05 的 239 行/29,400 辆相符。此前批次 20261209-e46fbc4f8668 仅国产，已被本批覆盖。"
                  "旧表 8 款车的 2026-06~08 由旧表批次 20260928 补足（口径待核、非明细表）。"
                  "派生聚合只处理 2025-01 起。"),
    },
    {
        "card_id": "sales_province_retail",
        "name": "分省零售（省份×月份×动力，含七字段明细）",
        "caliber": "31 省份乘用车零售，单位辆；五字段历史表 + 七字段明细表，同月明细覆盖历史；缺失省×月×类别按零处理。",
        "caliber_kind": "retail",
        "fields": [
            {"name": "年月", "type": "month", "required": True},
            {"name": "使用省份", "type": "str", "required": True},
            {"name": "新能源类型", "type": "enum", "required": True},
            {"name": "进口国产", "type": "enum", "required": False},
            {"name": "车型系别", "type": "str", "required": False},
            {"name": "是否增程式", "type": "enum", "required": False},
            {"name": "数量", "type": "int", "required": True},
        ],
        "coverage_start": "2012-01",
        "coverage_end": "2026-10",
        "provider": "业务（月度销量-省份.xlsx）",
        "provided_date": date(2026, 11, 18),
        "target_table": "forecast-engine/db/market.db#indicators",
        "parser": "province_retail",
        "cadence": "monthly",
        "latest_batch": "PROVINCE_WORKBOOK_BY_PROVINCE_V1",
        "latest_data_month": "2026-10",
        "status": "registered",
        "consumed_by": [
            _reader("forecast_engine.agent_tools", "forecast-engine/agent/tools.py", "tool"),
            _reader("forecast_engine.ingest.province", "forecast-engine/ingest/ingest_province.py", "pipeline"),
        ],
        "notes": ("五字段 sheet 自 2017-02；七字段明细（省份×能源×进口国产×系别×是否增程式）自 2022-01，"
                  "69,126 行、58 个月、31 省、省×月 1,798 组，到 2026-10，已落库 "
                  "public.forecast_province_powertrain_monthly（含 series_origin / is_erev；"
                  "loader 可读，vectordb 未授权）。CHRONOS-013/014 实读 WorkBuddy 外部路径的同名文件，"
                  "不依赖 share-files。2026-11-30 已把含车型系别 CSV 移入 processed/20261130/；"
                  "两份 xlsx 仍被 five_class --build 与 build_*_from_workbook.py 直接读，暂留落地区。"
                  "本卡登记结构，自动入库待接（province 走独立脚本）。"),
    },
    {
        "card_id": "sales_model_insurance",
        "name": "上险明细（车型×能源×月份，19 列宽表）",
        "caliber": "上险口径车型明细，单位辆；含企业/品牌/系别/排量/价格段等属性；按 年×月×车型×新能源类型 汇总为车型月销量。",
        "caliber_kind": "retail_insurance",
        "fields": [
            {"name": "企业简称", "type": "str", "required": True},
            {"name": "年", "type": "int", "required": True},
            {"name": "月", "type": "int", "required": True},
            {"name": "车型", "type": "str", "required": True},
            {"name": "新能源类型", "type": "enum", "required": True},
            {"name": "数量", "type": "int", "required": True},
        ],
        "coverage_start": "2012-01",
        "coverage_end": "2026-05",
        "provider": "业务（月度报告用上险数据国产+进口2012-2026.5-发送版(1).xlsx）",
        "provided_date": date(2026, 10, 27),
        "target_table": "public.new_car_monthly_sales_by_energy",
        "parser": "insurance_detail",
        "cadence": "monthly",
        "latest_batch": None,
        "latest_data_month": "2026-05",
        "status": "deprecated",
        "consumed_by": [],
        "notes": "由 sales_model_detail（19 列明细）取代：旧卡只聚合到车型×能源，丢属性且无法做字段可用性矩阵。保留解析器供旧宽表应急，勿再新增批次。",
    },
    {
        "card_id": "sales_import_raw",
        "name": "车型×月销量明细（sales_import，口径待标注）",
        "caliber": "车型月度销量明细，单位辆；26 个字段，含成交价/续航/车身形式等；表内无口径说明字段，metric_definition 与 source_caliber 均为空，使用前需业务确认。",
        "caliber_kind": None,
        "fields": [
            {"name": "销售日期", "type": "int", "required": True, "format": "YYYYMM"},
            {"name": "通用名称", "type": "str", "required": True},
            {"name": "销量", "type": "int", "required": False},
        ],
        "coverage_start": "2025-01",
        "coverage_end": "2026-02",
        "provider": "手工批次导入（无脚本）",
        "provided_date": None,
        "target_table": "public.sales_import",
        "parser": None,
        "cadence": "monthly",
        "latest_batch": None,
        "latest_data_month": "2026-02",
        "status": "deprecated",
        "consumed_by": [],
        "notes": ("2026-11-30 弃用并保留留痕：metric_definition / source_caliber 全为空，"
                  "无法判定批发/零售/上险；26 个中文列、无 import_batch，无法回溯来源；"
                  "全仓 .py 无任何读取方（仅文档提及）。不删表、不删数据。"),
    },
    {
        "card_id": "sales_gasgoo",
        "name": "车型月销量（盖世批发口径）",
        "caliber": "盖世汽车批发销量，单位辆；以 run_id 标记采集批次。批发仅作渠道先行指标，不得作为销量口径使用；与零售/上险的 new_car_monthly_sales、new_car_monthly_sales_detail 不可混用。",
        "caliber_kind": "wholesale",
        "fields": [
            {"name": "period", "type": "str", "required": True, "format": "YYYY-MM"},
            {"name": "model_name", "type": "str", "required": True},
            {"name": "sales_units", "type": "int", "required": True},
            {"name": "run_id", "type": "str", "required": True},
        ],
        "coverage_start": None,
        "coverage_end": "2026-10",
        "provider": "采集：close-loop-2026-11-02 / gasgoo-202610-backfill",
        "provided_date": None,
        "target_table": "external_data.car_model_sales",
        "parser": None,
        "cadence": "monthly",
        "latest_batch": "close-loop-2026-11-02",
        "latest_data_month": "2026-10",
        "status": "registered",
        "consumed_by": [],
        "notes": ("67,275 行。批发口径，仅作渠道先行指标，不得作为销量口径使用；当前无任何业务读取方"
                  "（仅新鲜度探测会读 max(period)）。反例：领克900 2026-01 批发 2,826 vs 零售 934。"),
    },
    {
        "card_id": "koubei_autohome",
        "name": "汽车之家认证车主口碑",
        "caliber": "逐条口碑原文与评分，采集批次入库；collected_at 为采集时刻，不是口碑发布时间。",
        "caliber_kind": "reputation",
        "fields": [
            {"name": "koubei_id", "type": "str"}, {"name": "carname", "type": "str"},
            {"name": "average_score", "type": "num"}, {"name": "content_full", "type": "text"},
            {"name": "collected_at", "type": "ts"},
        ],
        "coverage_start": None,
        "coverage_end": "2026-11",
        "provider": "采集（autohome_koubei_runs）",
        "provided_date": None,
        "target_table": "public.autohome_koubei",
        "parser": None,
        "cadence": "monthly",
        "latest_batch": None,
        "latest_data_month": "2026-11",
        "status": "registered",
        "consumed_by": [
            _reader("market_data.reputation_read", "mcp/market_data/reputation_sources.py"),
            _reader("competitor_insight.analysis_service", "competitor_insight/server/analysis_service.py"),
        ],
        "notes": "34,649 条；最后采集 2026-11-04。",
    },
    {
        "card_id": "koubei_dongchedi",
        "name": "懂车帝口碑",
        "caliber": "逐条口碑原文与 10 项分维评分，采集批次入库。",
        "caliber_kind": "reputation",
        "fields": [
            {"name": "gid", "type": "str"}, {"name": "carname", "type": "str"},
            {"name": "score_json", "type": "json"}, {"name": "collected_at", "type": "ts"},
        ],
        "coverage_start": None,
        "coverage_end": "2026-11",
        "provider": "采集（dongchedi_koubei_runs）",
        "provided_date": None,
        "target_table": "public.dongchedi_koubei",
        "parser": None,
        "cadence": "monthly",
        "latest_batch": None,
        "latest_data_month": "2026-11",
        "status": "registered",
        "consumed_by": [
            _reader("market_data.reputation_read", "mcp/market_data/reputation_sources.py"),
        ],
        "notes": "10,964 条 / 43 批；最后采集 2026-11-04。",
    },
    {
        "card_id": "reputation_tags",
        "name": "口碑逐条标签与车型汇总",
        "caliber": "口碑标签三级分类，按 import_batch 批次导入；表内无时间列，只能用批次日期判断新旧。",
        "caliber_kind": "reputation",
        "fields": [
            {"name": "model", "type": "str"}, {"name": "primary_label", "type": "str"},
            {"name": "import_batch", "type": "str"},
        ],
        "coverage_start": None,
        "coverage_end": "2026-11",
        "provider": "批次导入",
        "provided_date": None,
        "target_table": "public.new_car_reputation_review_tag",
        "parser": None,
        "cadence": "batch",
        "latest_batch": "20261111T113525",
        "latest_data_month": "2026-11",
        "status": "registered",
        "consumed_by": [
            _reader("market_data.reputation_read", "mcp/market_data/reputation_sources.py"),
            _reader("competitor_insight.analysis_service", "competitor_insight/server/analysis_service.py"),
        ],
        "notes": "38,018 条 / 425 车型；只有 1 个批次。",
    },
    {
        "card_id": "policy_event",
        "name": "政策事件库（购置税/补贴/以旧换新/限购）",
        "caliber": "结构化政策事件 + 三情景系数；L1–L4 证据分级必填，未评审事件不进 feed。",
        "caliber_kind": "policy",
        "fields": [
            {"name": "event_id", "type": "str"}, {"name": "event_type", "type": "str"},
            {"name": "effective_start", "type": "date"}, {"name": "scope", "type": "str"},
        ],
        "coverage_start": None,
        "coverage_end": "2026-11",
        "provider": "CHRONOS-007/009 采集与人工整理",
        "provided_date": None,
        "target_table": "external_data.policy_event",
        "parser": None,
        "cadence": "event",
        "latest_batch": "p1-2026-11-23",
        "latest_data_month": "2026-11",
        "status": "registered",
        "consumed_by": [
            _reader("forecast_engine.events_export", "forecast-engine/events/export_events.py", "pipeline"),
        ],
        "notes": "另有 external_data.exo_* 油价与系数表；不含实时采集。39 条。",
    },
    {
        "card_id": "policy_document",
        "name": "自采政策原文库（国家级 + 省级）",
        "caliber": "政策原文逐条入库（标题/文号/发文机关/发布日期/原文链接/证据分级），national=行业级、province=地方级；不是业务政策台账 policy_record，两条线互不相通。",
        "caliber_kind": "policy",
        "fields": [
            {"name": "doc_key", "type": "str"}, {"name": "title", "type": "str"},
            {"name": "doc_no", "type": "str"}, {"name": "issuer", "type": "str"},
            {"name": "publish_date", "type": "date"}, {"name": "geo_level", "type": "enum"},
            {"name": "geo_codes", "type": "json"}, {"name": "url", "type": "text"},
        ],
        "coverage_start": "2022-01",
        "coverage_end": "2026-11",
        "provider": "CHRONOS-007 自采（loader 账号入库）",
        "provided_date": None,
        "target_table": "external_data.policy_document",
        "parser": None,
        "cadence": "monthly",
        "latest_batch": None,
        "latest_data_month": "2026-11",
        "status": "registered",
        "consumed_by": [
            _reader("benchmark_policy_documents", "tools/benchmark_policy_tools.py", "tool",
                    "竞品对标行业级/地方级政策背景"),
        ],
        "notes": ("1,151 条（国家级 112 / 省级 1,039），发布日期 2022-01-07~2026-11-19；"
                  "归属 loader 账号，vectordb 无 SELECT，探测需用 loader 连接。"
                  "与 policy_record（业务台账）是两套数据，不能互相替代。"),
    },
    {
        "card_id": "policy_record",
        "name": "业务政策台账（policy MCP）",
        "caliber": "业务侧政策台账，payload 含政策名称/省份/城市/补贴内容/来源链接，按 monitor_date 监测；与自采 policy_document 原文库不是同一来源。",
        "caliber_kind": "policy",
        "fields": [
            {"name": "record_id", "type": "str"}, {"name": "policy_name", "type": "str"},
            {"name": "province", "type": "str"}, {"name": "city", "type": "str"},
            {"name": "monitor_date", "type": "date"}, {"name": "payload", "type": "json"},
        ],
        "coverage_start": None,
        "coverage_end": None,
        "provider": "业务政策台账（market_data MCP 读取，policy_record 表）",
        "provided_date": None,
        "target_table": "policy_record",
        "parser": None,
        "cadence": "monthly",
        "latest_batch": None,
        "latest_data_month": "2026-10",
        "status": "registered",
        "consumed_by": [
            _reader("market_data.policy_read", "mcp/market_data/api_read_models.py"),
        ],
        "notes": ("2026-12-02 实测：vectordb、user_insight_loader 两账号 SELECT 均已通，1,134 行；"
                  "latest monitor_date 2026-10-10、updated_at 2026-10-12，落后应到月 2026-11，"
                  "按月度新鲜度判过期。cadence 由 batch 调整为 monthly 以纳入新鲜度账；consumed_by 不变。"
                  "2026-12-02 由 postgres 补授 loader，ACL 已含 user_insight_loader=r。"),
    },
    {
        "card_id": "policycrawlerdb_policy_lib",
        "name": "政策库系统 policycrawlerdb（整库弃用，他组维护）",
        "caliber": "其他组维护的政策结构化库：政策主表/版本/有效期/适用地区/补贴项目与补贴规则 + 文章采集与爬虫来源登记；冻结快照，不接受新增或续接。",
        "caliber_kind": "policy",
        "fields": [
            {"name": "policy_lib_policy.public_id", "type": "str"},
            {"name": "policy_lib_policy_version.title", "type": "text"},
            {"name": "policy_lib_policy_version.published_date", "type": "date"},
            {"name": "policy_lib_policy_period.start_date/end_date", "type": "date"},
            {"name": "policy_lib_subsidy_rule.subsidy_amount_cny/subsidy_rate", "type": "num"},
        ],
        "coverage_start": "2013-01",
        "coverage_end": "2026-07",
        "provider": "其他组维护（非本仓库数据管道，我方从未维护）",
        "provided_date": None,
        "target_table": "policycrawlerdb.policy_lib_policy",
        "parser": None,
        "cadence": "batch",
        "latest_batch": None,
        "latest_data_month": "2026-07",
        "status": "deprecated",
        "consumed_by": [],
        "notes": ("2026-12-01 决策：**整库不使用**。维护方为他组，我方从未维护、后续也不维护，不再接入/引用/续接。"
                  "结构化政策（policy_lib_policy 475、policy_lib_subsidy_program 175、policy_lib_subsidy_rule 611、"
                  "policy_lib_raw_document 481）最后写入 2026-07-31（policy_lib_policy_identity 尾巴 2026-08-11）；"
                  "articles 在 2026-07 建库后仍有零星爬取（8 月 170 / 9 月 137 / 10 月 238 行），"
                  "最后批次 2026-10-09 09:41–10:21，之后为 0。整 schema 44 张表均不接入。"
                  "与 external_data.policy_document 几乎不重叠（URL 归一命中 3/1,151、标题 0、文号全空），不可互替；"
                  "政策数据一律使用 policy_document（原文）+ policy_event（事件）。"
                  "2026-11-30 全库盘点中给本库的「建议接入」自本决策起作废，不得再翻出当可用源。"),
    },
    {
        "card_id": "knowledge_docs",
        "name": "行业知识库文档（已弃用，迁 WeKnora）",
        "caliber": "原 MKT-001 自建行业文章库（knowledge.documents）；2026-12-01 起整 schema 停用，仅保留历史快照。",
        "caliber_kind": "document",
        "fields": [
            {"name": "doc_id", "type": "str"}, {"name": "title", "type": "str"},
            {"name": "published_at", "type": "ts"}, {"name": "fetched_at", "type": "ts"},
        ],
        "coverage_start": None,
        "coverage_end": "2026-11",
        "provider": "原 MKT-001 常驻采集（已停）",
        "provided_date": None,
        "target_table": "knowledge.documents",
        "parser": None,
        "cadence": "monthly",
        "latest_batch": None,
        "latest_data_month": "2026-11",
        "status": "deprecated",
        "consumed_by": [],
        "notes": (
            "2026-12-01 决策：knowledge schema 退化，知识库迁至 WeKnora，后续不再调用；表保留不删，仅作历史快照。"
            "24 篇已导出为 md（含标题/来源/发布日期/入库时间等元数据），"
            "路径 forecast-engine/share-files/knowledge-export-20261201/，供人工上传 WeKnora，勿删除。"
            "2026-12-06 实测修正：知识检索主路改为本机网关 127.0.0.1:18982（/kb/search、/kb/fetch），"
            "网关内部用门户账号密码换 token，不再依赖 PORTAL_API_KEY，也不再直连 WeKnora 两个专题库；"
            "PORTAL_KEY_DEADLINE 改为 env 配置，未配置即不设截止。"
            "网关按资料领域（政策标准 75、质量召回 31、市场研究 78、新能源汽车 25、企业与资本等）检索，"
            "返回 document_id/chunk_id，正文按 /kb/fetch 取回，参考来源用标题+日期。"
            "参数/配置类板块只走库内 PG，不向知识库发请求；价格/权益等非结构化资料才查知识库。"
            "回执：主路 backend=gateway；仅当网关 error/timeout 才降级 weknora，降级原因写 backend_reason/fallback，"
            "且备路召回按空结果处理，不得写成知识库情报或有效来源。"
            "开关 KNOWLEDGE_BACKEND=auto|portal|weknora：auto/portal 走网关；weknora=纯备路。"
            "DAG 取证白名单本轮未动（他窗口在跑原型，解冻后再接）。"
        ),
    },
    {
        "card_id": "user_research",
        "name": "深访与问卷（用户研究）",
        "caliber": "定性深访逐题回答/原话证据 + 定量问卷样本；按项目批次导入。",
        "caliber_kind": "qualitative",
        "fields": [
            {"name": "interview_id", "type": "str"}, {"name": "question_id", "type": "str"},
            {"name": "answer_text", "type": "text"}, {"name": "created_at", "type": "ts"},
        ],
        "coverage_start": None,
        "coverage_end": "2026-11",
        "provider": "ops/import_user_insight.py 批次导入",
        "provided_date": None,
        "target_table": "user_insight.interview",
        "parser": None,
        "cadence": "batch",
        "latest_batch": None,
        "latest_data_month": "2026-10",
        "status": "registered",
        "consumed_by": [
            _reader("competitor_insight.archive_api", "competitor_insight/server/archive_api.py"),
            _reader("customer_insight.retrieval_service", "customer_insight/retrieval_service.py"),
        ],
        "notes": "63 访谈 / 5,355 回答 / 81,437 条原话证据。",
    },
    {
        "card_id": "bci_archive",
        "name": "竞品洞察档案与报告",
        "caliber": "单人 43 维档案字段与报告版本；重跑原地覆盖，archive_run 记批次。",
        "caliber_kind": "archive",
        "fields": [
            {"name": "archive_id", "type": "str"}, {"name": "interview_id", "type": "str"},
            {"name": "generated_at", "type": "ts"},
        ],
        "coverage_start": None,
        "coverage_end": "2026-11",
        "provider": "竞品洞察页面生成",
        "provided_date": None,
        "target_table": "bci.archive",
        "parser": None,
        "cadence": "batch",
        "latest_batch": None,
        "latest_data_month": "2026-11",
        "status": "registered",
        "consumed_by": [
            _reader("competitor_insight.archive_store", "competitor_insight/server/archive_store.py"),
        ],
        "notes": "33 行 / 30 人；取数须 count(distinct interview_id)。",
    },
    {
        "card_id": "miit_params",
        "name": "工信部公告参数与款型维表",
        "caliber": "公告申报参数，P0 硬参数唯一锚；按批次导入。",
        "caliber_kind": "config",
        "fields": [
            {"name": "model_name", "type": "str"}, {"name": "type_name", "type": "str"},
            {"name": "pz_name", "type": "str"}, {"name": "pz_value", "type": "text"},
        ],
        "coverage_start": None,
        "coverage_end": "2026-11",
        "provider": "工信部公告批次导入",
        "provided_date": None,
        "target_table": "miit.ods_pz_detail_info",
        "parser": None,
        "cadence": "batch",
        "latest_batch": None,
        "latest_data_month": "2026-11",
        "status": "registered",
        "consumed_by": [
            _reader("miit.params_search", "tools/miit_tools.py", "tool"),
        ],
        "notes": "785,436 行明细 + 3,459 行基础信息。",
    },
]

# 2026-12-01 补卡：资源信息跟进表（腾讯文档）里每日在生产、此前未登记的 10 张表。
# 仅登记，不代表已接入读取或采集；状态统一 registered（未取数、未核权限）。
CARDS.extend([
    {
        "card_id": "price_monitor_ledger",
        "name": "品牌价格权益主台账（price_monitor.ledger）",
        "caliber": "品牌/车型价格与权益活动台账；按采集批次记录，口径以门户原文为准。",
        "caliber_kind": "price_benefit",
        "fields": [
            {"name": "brand", "type": "str"}, {"name": "model", "type": "str"},
            {"name": "price", "type": "text"}, {"name": "benefit", "type": "text"},
            {"name": "period", "type": "str"}, {"name": "collected_at", "type": "str"},
        ],
        "coverage_start": None,
        "coverage_end": None,
        "provider": "腾讯云 price-monitor 每日定时任务（server_daily_dispatch.py）",
        "provided_date": "2026-12-01",
        "target_table": "price_monitor.ledger",
        "parser": None,
        "cadence": "daily",
        "latest_batch": None,
        "latest_data_month": None,
        "status": "registered",
        "consumed_by": [],
        "producer": "systemd timer price-monitor-daily.timer → daily_run.py → batch_run.py → price_runner.py",
        "producer_schedule": "每日 08:30 触发；目标日=昨天；69 品牌按序采集，典型 11:45~12:20 完成；12:30 本地只读核对",
        "output_target": "82.157.138.187:3306 / price_monitor.ledger（服务器本机容器 price-mysql，说明称仅监听 127.0.0.1）",
        "owner": "腾讯云 82.157.138.187 /opt/price-monitor（维护人未注明）",
        "producer_note": "说明口径：文件锁防重；done_brands.txt 断点续跑，最多 3 轮；搜索降级 SearXNG→AnySearch(80/日)→Tavily→Exa(3/日)；DeepSeek deepseek-flash 抽取 28 字段；完成后 export_delivery.py 出 XLSX+CSV 到 /opt/price-monitor/output/，并写 SUCCESS.json/summary.json。",
        "notes": "权威源=腾讯云 MySQL price_monitor.ledger（data-api 实测 storage_table 一致）。经 18815 rights data-api 实测：12,817 行；as_of 2026-11-30、最新采集日 2026-12-01；134 品牌/2,163 车型；最近一次跑批 69/69，完成于 2026-12-01T12:04:24。146 public.rights_record 只是 271 行旧副本（2026-09-29 单批导入，monitor_date 2009-01~2026-09-21），不能替代本表。说明称仅监听 127.0.0.1，但 82.157.138.187:3306 实测可连通（MySQL 1045）。看板 http://82.157.138.187/price/。",
    },
    {
        "card_id": "price_monitor_search_log",
        "name": "品牌价格权益搜索日志（price_monitor.search_log）",
        "caliber": "每次搜索的词、引擎、结果与时间，属采集过程日志。",
        "caliber_kind": "price_benefit",
        "fields": [
            {"name": "keyword", "type": "str"}, {"name": "engine", "type": "str"},
            {"name": "result_count", "type": "int"}, {"name": "searched_at", "type": "str"},
        ],
        "coverage_start": None,
        "coverage_end": None,
        "provider": "腾讯云 price-monitor 每日定时任务（server_daily_dispatch.py）",
        "provided_date": "2026-12-01",
        "target_table": "price_monitor.search_log",
        "parser": None,
        "cadence": "daily",
        "latest_batch": None,
        "latest_data_month": None,
        "status": "registered",
        "consumed_by": [],
        "producer": "price_runner.py（单品牌 3 类查询逐条写日志）",
        "producer_schedule": "随采集批次写入：每日 08:30 起，每品牌 3 类查询、每类间隔约 60 秒",
        "output_target": "82.157.138.187:3306 / price_monitor.search_log（服务器本机容器 price-mysql）",
        "owner": "腾讯云 82.157.138.187 /opt/price-monitor（维护人未注明）",
        "producer_note": "记录每次搜索的词、引擎、结果数与有效性；SearXNG 为主，AnySearch/Tavily/Exa 为降级；说明未给行数与字段名。",
        "notes": "采集过程日志，非业务台账；说明未给行数。实测：82.157.138.187:3306 可连通并返回 MySQL 1045；缺 PRICE_MONITOR_MYSQL_USER/PASSWORD，未取到行数与最后写入时间。",
    },
    {
        "card_id": "price_monitor_keyword_dict",
        "name": "品牌/权益关键词配置（price_monitor.keyword_dict）",
        "caliber": "采集使用的品牌/权益关键词字典，非观测数据。",
        "caliber_kind": "price_benefit",
        "fields": [
            {"name": "brand", "type": "str"}, {"name": "keyword", "type": "str"},
            {"name": "category", "type": "str"},
        ],
        "coverage_start": None,
        "coverage_end": None,
        "provider": "腾讯云 price_monitor（关键词配置表）",
        "provided_date": "2026-12-01",
        "target_table": "price_monitor.keyword_dict",
        "parser": None,
        "cadence": "irregular",
        "latest_batch": None,
        "latest_data_month": None,
        "status": "registered",
        "consumed_by": [],
        "producer": "price_runner.py 采集时读取（写入方说明未写明）",
        "producer_schedule": "随采集任务维护，无固定 cron（说明未写明维护方式）",
        "output_target": "82.157.138.187:3306 / price_monitor.keyword_dict（服务器本机容器 price-mysql）",
        "owner": "腾讯云 82.157.138.187 /opt/price-monitor（维护人未注明）",
        "producer_note": "说明仅称“品牌/权益关键词配置、规模小”，未给字段、行数与维护方式；配置表，探测只取行数、不判时效。",
        "notes": "未实测：缺 PRICE_MONITOR_MYSQL_USER/PASSWORD；18815 data-api 无该表端点。说明未给字段名与行数。",
    },
    {
        "card_id": "bci_comment_item",
        "name": "口碑逐条评论（bci.comment_item）",
        "caliber": "抖音/小红书/微博逐条评论与口碑原文。",
        "caliber_kind": "reputation",
        "fields": [
            {"name": "platform", "type": "str"}, {"name": "model", "type": "str"},
            {"name": "content", "type": "text"}, {"name": "published_at", "type": "str"},
        ],
        "coverage_start": None,
        "coverage_end": None,
        "provider": "旧电脑 workbuddy 口碑采集",
        "provided_date": "2026-12-01",
        "target_table": "bci.comment_item",
        "parser": None,
        "cadence": "daily",
        "latest_batch": None,
        "latest_data_month": None,
        "status": "registered",
        "consumed_by": [
            {"consumer": "reputation_monitor_dashboard", "module": "192.168.3.146:8020", "kind": "dashboard"},
        ],
        "producer": "旧电脑（口碑采集）",
        "producer_schedule": "08:30 采集；09:00/10:00 巡检；16:00 总结",
        "output_target": "192.168.3.146 / vectordb.bci.comment_item",
        "owner": "旧电脑任务（维护人未注明）",
        "notes": "消费方＝口碑采集监控看板 http://192.168.3.146:8020/（/api/summary、/api/tasks、/api/trend），不进竞品/预测链路；仓库代码无读取方。数字口径：实测 2026-12-01 为 28,666 条（抖音 24,449 / 微博 2,438 / 小红书 1,779），与用户表里的 88,348 不一致；**以实测 28,666 为准，88,348 疑为含去重前或跨库累计**。",
    },
    {
        "card_id": "bci_comment_task",
        "name": "口碑采集任务（bci.comment_task）",
        "caliber": "口碑采集任务表，记录任务下发与执行状态。",
        "caliber_kind": "reputation",
        "fields": [
            {"name": "task_id", "type": "str"}, {"name": "platform", "type": "str"},
            {"name": "status", "type": "str"}, {"name": "scheduled_at", "type": "str"},
        ],
        "coverage_start": None,
        "coverage_end": None,
        "provider": "旧电脑 workbuddy 口碑采集",
        "provided_date": "2026-12-01",
        "target_table": "bci.comment_task",
        "parser": None,
        "cadence": "daily",
        "latest_batch": None,
        "latest_data_month": None,
        "status": "registered",
        "consumed_by": [
            {"consumer": "reputation_monitor_dashboard", "module": "192.168.3.146:8020", "kind": "dashboard"},
        ],
        "producer": "旧电脑（口碑采集）",
        "producer_schedule": "08:30 采集；09:00/10:00 巡检",
        "output_target": "192.168.3.146 / vectordb.bci.comment_task",
        "owner": "旧电脑任务（维护人未注明）",
        "notes": "消费方＝8020 看板：/api/tasks 直接返回本表 platform/status/comment_count/series_name/req_time/fin_time/error；/api/summary 的 tasks_today、last_task 同源。不进竞品/预测链路。",
    },
    {
        "card_id": "bci_daily_plan",
        "name": "口碑每日采集计划（bci.daily_plan）",
        "caliber": "每日采集计划表，非观测数据。",
        "caliber_kind": "reputation",
        "fields": [
            {"name": "plan_date", "type": "str"}, {"name": "platform", "type": "str"},
            {"name": "target_count", "type": "int"},
        ],
        "coverage_start": None,
        "coverage_end": None,
        "provider": "旧电脑 workbuddy 口碑采集",
        "provided_date": "2026-12-01",
        "target_table": "bci.daily_plan",
        "parser": None,
        "cadence": "daily",
        "latest_batch": None,
        "latest_data_month": None,
        "status": "registered",
        "consumed_by": [],
        "producer": "旧电脑（口碑采集）",
        "producer_schedule": "08:30 生成当日计划",
        "output_target": "192.168.3.146 / vectordb.bci.daily_plan",
        "owner": "旧电脑任务（维护人未注明）",
        "notes": "只写不读，产出未消费：每日 08:31 批量生成 133 条计划（status=executed），本仓库无写入/读取代码，旧电脑 workbuddy 任务未开放源码；本地任务、定时脚本、导出目录均未发现导出文件或推送。需向旧电脑维护方确认是否存在未开放的内部消费。",
    },
    {
        "card_id": "bci_report",
        "name": "口碑日报（bci.report）",
        "caliber": "每日口碑汇总报告，派生自 comment_item。",
        "caliber_kind": "reputation",
        "fields": [
            {"name": "report_date", "type": "str"}, {"name": "platform", "type": "str"},
            {"name": "summary", "type": "text"},
        ],
        "coverage_start": None,
        "coverage_end": None,
        "provider": "competitor_insight 报告服务（Web 生成）",
        "provided_date": "2026-12-01",
        "target_table": "bci.report",
        "parser": None,
        "cadence": "daily",
        "latest_batch": None,
        "latest_data_month": None,
        "status": "registered",
        "consumed_by": [
            {"consumer": "competitor_insight.report_api", "module": "competitor_insight/server/report_api.py", "kind": "service"},
        ],
        "producer": "competitor_insight（report_service）",
        "producer_schedule": "按需生成（Web /api/bci/report）",
        "output_target": "192.168.3.146 / vectordb.bci.report",
        "owner": "竞品洞察（competitor_insight）",
        "notes": "8020 五个接口均不直接读本表；写入方 `competitor_insight/server/report_service.py`（`PostgresReportStore.ensure_report`，created_by=web），读取与导出走 `app.py` 的 `GET /api/bci/report/*`、`/export`（HTML 下载），不是无人消费。",
    },
    {
        "card_id": "bci_mp_article",
        "name": "公众号文章同步结果（bci.mp_article）",
        "caliber": "146 通过 we-mp-rss 采集的公众号正文，同步回写 bci。",
        "caliber_kind": "document",
        "fields": [
            {"name": "mp_id", "type": "str"}, {"name": "mp_name", "type": "str"},
            {"name": "title", "type": "str"}, {"name": "url", "type": "str"},
            {"name": "publish_time", "type": "timestamptz"}, {"name": "digest", "type": "text"},
            {"name": "fetched_at", "type": "timestamptz"},
        ],
        "coverage_start": None,
        "coverage_end": None,
        "provider": "146 we-mp-rss + 旧电脑 RPA 任务",
        "provided_date": "2026-12-01",
        "target_table": "bci.mp_article",
        "parser": None,
        "cadence": "daily",
        "latest_batch": None,
        "latest_data_month": "2026-11",
        "status": "registered",
        "consumed_by": [
            {"consumer": "reputation_monitor_dashboard", "module": "192.168.3.146:8020", "kind": "dashboard"},
        ],
        "producer": "旧电脑 RPA + 146 we-mp-rss",
        "producer_schedule": "RPA 09:00/12:00；146 定时拉取补抓",
        "output_target": "192.168.3.146 / vectordb.bci.mp_article",
        "owner": "旧电脑任务（维护人未注明）",
        "notes": "2026-12-02 实测：vectordb、user_insight_loader 两账号 SELECT 均已通，61 行；latest publish_time 2026-11-30 17:31、fetched_at 2026-12-01 13:15，按日更判健康。此前「vectordb 缺 SELECT」已解除，2026-12-02 由 postgres 补授 loader（ACL 已含 user_insight_loader=r），consumed_by 不变。",
    },
    {
        "card_id": "mp_backfill_task",
        "name": "公众号补抓任务队列（mp_task.mp_backfill_task）",
        "caliber": "RPA 写入的公众号 URL 任务队列，146 拉取后补抓正文。",
        "caliber_kind": "document",
        "fields": [
            {"name": "url", "type": "str"}, {"name": "mp_name", "type": "str"},
            {"name": "title", "type": "str"}, {"name": "source", "type": "str"},
        ],
        "coverage_start": None,
        "coverage_end": None,
        "provider": "腾讯云 MySQL mp_task（旧电脑 RPA 写入）",
        "provided_date": "2026-12-01",
        "target_table": "mp_task.mp_backfill_task",
        "parser": None,
        "cadence": "daily",
        "latest_batch": None,
        "latest_data_month": None,
        "status": "registered",
        "consumed_by": [],
        "producer": "旧电脑 RPA（任务表写入）",
        "producer_schedule": "RPA 上午 09:00、中午 12:00（资源表口径）",
        "output_target": "82.157.138.187:3306 / mp_task.mp_backfill_task（只读账号 mp_backfill_writer）",
        "owner": "旧电脑 RPA（维护人未注明）",
        "producer_note": "本《品牌价格权益每日定时任务说明》未覆盖本表；口径取自《资源信息跟进表》第 5 行：腾讯云 mysql / mp_task，RPA 9:00、12:00 写入，146 拉取后由 we-mp-rss 写 SQLite articles。",
        "notes": "未实测：缺 MP_TASK_MYSQL_PASSWORD（连接页密码打码，未落入仓库）；已知 host 82.157.138.187:3306、库 mp_task、用户 mp_backfill_writer。",
    },
    {
        "card_id": "mp_articles_sqlite",
        "name": "公众号正文 SQLite（we-mp-rss articles）",
        "caliber": "146 上 we-mp-rss 采集的公众号正文库（SQLite）。",
        "caliber_kind": "document",
        "fields": [
            {"name": "title", "type": "str"}, {"name": "url", "type": "str"},
            {"name": "content", "type": "text"}, {"name": "published_at", "type": "str"},
        ],
        "coverage_start": None,
        "coverage_end": None,
        "provider": "146 we-mp-rss",
        "provided_date": "2026-12-01",
        "target_table": "sqlite://146/we-mp-rss/articles",
        "parser": None,
        "cadence": "daily",
        "latest_batch": None,
        "latest_data_month": None,
        "status": "registered",
        "consumed_by": [
            {"consumer": "we_mp_rss_ui", "module": "192.168.3.146:8002", "kind": "ui"},
        ],
        "producer": "146 we-mp-rss",
        "producer_schedule": "随 mp_backfill_task 拉取执行",
        "output_target": "146 本地 SQLite articles（we-mp-rss）",
        "owner": "146 任务（维护人未注明）",
        "notes": "消费方＝8002 we-mp-rss 自身页面（仅前端展示，接口需登录）；随后同步到 bci.mp_article。不进竞品/预测链路。",
    },
])

CARDS.extend([
    {
        "card_id": "external_obs_raw",
        "name": "外部变量原始观测层（external_data.observation_raw）",
        "caliber": "外部变量 vintage 原始观测，只增不改；消费端按 retrieved_at 取最新。",
        "caliber_kind": "external",
        "fields": [
            {"name": "variable_id", "type": "str"}, {"name": "period", "type": "str"},
            {"name": "value", "type": "double"}, {"name": "unit", "type": "str"},
            {"name": "source_id", "type": "str"}, {"name": "published_at", "type": "str"},
            {"name": "retrieved_at", "type": "str"},
        ],
        "coverage_start": "2006-01",
        "coverage_end": "2026-11",
        "provider": "146 底座采集（external-vars）",
        "provided_date": "2026-12-01",
        "target_table": "external_data.observation_raw",
        "parser": None,
        "cadence": "daily",
        "latest_batch": None,
        "latest_data_month": "2026-11",
        "status": "registered",
        "consumed_by": [
            {"consumer": "CHRONOS-010/tools/oil_panel_eastmoney.py", "module": "oil_panel", "kind": "script"},
        ],
        "producer": "146 底座采集（external-vars）",
        "producer_schedule": "批次采集；retrieved_at 2026-10-28 ~ 2026-11-30",
        "output_target": "192.168.3.146 / vectordb.external_data.observation_raw",
        "owner": "底座窗（表注释）",
        "notes": "14,541 行；发布期 2006-01 ~ 2026-11-27；已有读取方 tasks/CHRONOS-010/tools/oil_panel_eastmoney.py（油价面板）。",
    },
    {
        "card_id": "cpca_maker_rank",
        "name": "乘联会厂商排名（external_data.cpca_maker_rank）",
        "caliber": "乘联会厂商批发/零售排名，按 maker+caliber+period 去重。",
        "caliber_kind": "wholesale",
        "fields": [
            {"name": "maker", "type": "str"}, {"name": "caliber", "type": "str"},
            {"name": "period", "type": "str"}, {"name": "value", "type": "double"},
            {"name": "unit", "type": "str"}, {"name": "source_id", "type": "str"},
            {"name": "retrieved_at", "type": "str"},
        ],
        "coverage_start": "2025-09",
        "coverage_end": "2026-09",
        "provider": "146 底座采集（乘联会）",
        "provided_date": "2026-12-01",
        "target_table": "external_data.cpca_maker_rank",
        "parser": None,
        "cadence": "monthly",
        "latest_batch": None,
        "latest_data_month": "2026-10",
        "status": "registered",
        "consumed_by": [],
        "producer": "146 底座采集（external-vars）",
        "producer_schedule": "批次采集；仅 2026-11-16 一次 retrieved_at",
        "output_target": "192.168.3.146 / vectordb.external_data.cpca_maker_rank",
        "owner": "底座窗（表注释）",
        "notes": "40 行；实测 period 仅 2025-09（20 行）与 2026-09（20 行），表注释写“2026-09、2026-10 两月”与实际不一致，按实测归档；不改原表注释，待原维护方修正。仓库内未发现代码读取方。",
    },
])

CARDS.append({
    "card_id": "sales_model_xl16888",
    "name": "车主之家车型销量榜（第三方行业销量）",
    "caliber": (
        "第三方整理的车型级月度销量，单位辆；粒度=源站车型（车系）×自然月，"
        "唯一键 (model_id, period)。来源未声明销量口径，按月度总量与乘联会零售、"
        "上险月度合计比对推断为零售（retail_inferred），不是来源声明；"
        "来源自述不含进口车型，按车系聚合（部分车系合并燃油/新能源/经典款）。"
    ),
    "caliber_kind": "retail_inferred",
    "fields": [
        {"name": "model_id", "type": "str", "required": True},
        {"name": "period", "type": "month", "required": True, "format": "YYYY-MM"},
        {"name": "model_name", "type": "str", "required": True},
        {"name": "sales_volume", "type": "int", "required": True},
        {"name": "maker_name", "type": "str", "required": False},
        {"name": "price_text", "type": "str", "required": False},
        {"name": "energy_type", "type": "enum", "required": False,
         "values": ["纯电", "插电混动", "增程", "油电混动", "轻混", "新能源(未细分)", "未标注"]},
        {"name": "unit", "type": "str", "required": True},
        {"name": "source_name", "type": "str", "required": True},
        {"name": "source_url", "type": "str", "required": True},
        {"name": "source_collected_at", "type": "ts", "required": True},
    ],
    "coverage_start": "2022-01",
    "coverage_end": "2026-10",
    "provider": "采集：xl.16888.com 车主之家车型销量排行榜（第三方整理，非乘联会官方直发）",
    "provided_date": "2026-12-07",
    "target_table": "external_data.xl16888_model_sales_monthly",
    "parser": None,
    "cadence": "monthly",
    "latest_batch": "xl16888-20261207-9febaea7f5d2",
    "latest_data_month": "2026-10",
    "status": "active",
    "consumed_by": [],
    "producer": "scripts/collect_xl16888_sales.py（采集）+ ops/import_xl16888_sales.py（入库）",
    "producer_schedule": "手动/按需运行，无定时任务；数据按月发布",
    "output_target": "192.168.3.146 / vectordb.external_data.xl16888_model_sales_monthly",
    "owner": "本机数据管道（DATA-001）",
    "producer_note": (
        "采集：..\\Scripts\\python.exe scripts\\collect_xl16888_sales.py --start YYYY-MM --end YYYY-MM；"
        "默认输出 data/xl16888/xl16888_<起>_<止>.csv，已采月份自动跳过（--no-resume 重采）。"
        "入库：..\\Scripts\\python.exe ops\\import_xl16888_sales.py --apply（缺省 dry-run）。"
        "失败重跑同一命令即可续采；整月抓取成功才追加，不会落半截月份。"
    ),
    "notes": (
        "2026-12-07 入库 33,420 行 / 1,136 车型 / 58 个月（2022-01~2026-10，连续），"
        "合计 106,710,033 辆，批次 xl16888-20261207-9febaea7f5d2；"
        "原始 33,471 行中 51 行完全重复键已去重。"
        "销量口径：来源未声明，按月度总量与乘联会零售差 0.26%~2.30%、"
        "与上险月度合计中位比值 1.0001，执行方推断为零售（retail_inferred），不是来源声明。"
        "能源类型：来源无字段，仅按车型名明确后缀推断，29,860 行为未标注，不能当完整能源分类。"
        "指导价 1,880 行 0.00-0.00 视为缺失，原文保留。"
        "当前无消费方；2022 年同车同月噪声大（前期报告 ±10% 内 18.9%），建议只作参考/交叉校验。"
    ),
})

# 生产侧字段：已有卡尽量回填，无法确认的留空并注明；output_target 默认与 target_table 一致。
_CARD_DEFAULTS = {
    "bci_archive": {
        "producer": "本机 competitor_insight 服务",
        "producer_schedule": "按分析任务生成，无固定 cron",
        "owner": "本机业务",
    },
    "sales_model_energy": {
        "producer": "业务 Excel + 本机 ops/import_monthly_model_sales.py",
        "producer_schedule": "月度人工导入；无定时任务证据",
        "owner": "业务 / 本机数据组",
    },
    "sales_model_legacy": {
        "producer": "业务 Excel（乘用车-新车明细板块外部目录）",
        "producer_schedule": "月度人工导入；无定时任务证据",
        "owner": "业务",
    },
    "sales_model_retail_sync": {
        "producer": "forecast-engine pipeline.sync_legacy_from_energy（派生写入）",
        "producer_schedule": "随主表导入触发",
        "owner": "本机 pipeline",
    },
    "sales_model_detail": {
        "producer": "业务 Excel（月度报告用上险数据）+ 本机导入",
        "producer_schedule": "月度人工导入；无定时任务证据",
        "owner": "业务",
    },
    "sales_province_retail": {
        "producer": "业务 Excel（月度销量-省份）+ market.db 导入",
        "producer_schedule": "月度人工导入；无定时任务证据",
        "owner": "业务",
    },
    "sales_gasgoo": {
        "producer": "146 底座 external-vars（gasgoo 采集）",
        "producer_schedule": "批次采集（2026-10 回填）；无固定 cron 证据",
        "owner": "底座窗",
    },
    "koubei_autohome": {
        "producer": "口碑采集（autohome_koubei_runs）",
        "producer_schedule": "最后采集 2026-11-04；频率无代码证据",
        "owner": "采集任务（维护人未注明）",
    },
    "koubei_dongchedi": {
        "producer": "口碑采集（dongchedi_koubei_runs）",
        "producer_schedule": "最后采集 2026-11-04；频率无代码证据",
        "owner": "采集任务（维护人未注明）",
    },
    "reputation_tags": {
        "producer": "",
        "producer_schedule": "",
        "owner": "",
        "producer_note": "无法确认：只记录“批次导入”，无机器、任务、来源信息",
    },
    "policy_event": {
        "producer": "CHRONOS-007/009 采集与人工整理",
        "producer_schedule": "事件驱动/人工，无固定 cron",
        "owner": "本机政策任务",
    },
    "policy_document": {
        "producer": "CHRONOS-007 自采（loader 账号入库）",
        "producer_schedule": "2026-11 回溯批次；无固定 cron 证据",
        "owner": "本机政策任务",
    },
    "policy_record": {
        "producer": "业务政策台账（外部系统，market_data MCP 读取）",
        "producer_schedule": "",
        "owner": "业务 / 平台",
        "producer_note": "无法确认：外部系统维护，更新时间表不在本仓库",
    },
    "user_research": {
        "producer": "ops/import_user_insight.py 批次导入",
        "producer_schedule": "批次导入（2026-10）",
        "owner": "本机 ops",
    },
    "miit_params": {
        "producer": "工信部公告批次导入",
        "producer_schedule": "",
        "owner": "",
        "producer_note": "无法确认：只知批次导入，无入口脚本/频率记录",
    },
}
for _card in CARDS:
    for _key, _value in _CARD_DEFAULTS.get(_card["card_id"], {}).items():
        _card.setdefault(_key, _value)
    _card.setdefault("producer", "")
    _card.setdefault("producer_schedule", "")
    _card.setdefault("output_target", _card.get("target_table") or "")
    _card.setdefault("owner", "")
    if not _card["producer"]:
        _card.setdefault("producer_note", "未回填：原卡无生产侧记录，需生产方补充")
