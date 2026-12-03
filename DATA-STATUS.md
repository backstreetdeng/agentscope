# 数据源状态（自动生成，勿手改）

> 本文件由 `python scripts/data_pipeline.py status --write` 从
> `external_data.data_source_card` + 实际表探测 + `consumed_by` 汇总生成；
> `run --apply` 与 `refresh` 入库后自动重跑。手写一定会过时，过时就会变成新的坑。

**判表原则：看口径与覆盖，不看「谁的时间戳更新」。**
2026-08 截止的 8 款车表，覆盖窄、口径链依赖派生；2026-05 截止的 1,580 款车明细表，
覆盖宽、口径链完整（上险/零售）。前者时间新但不能替代后者；批发口径与零售/上险不可互换。

生成时间：2026-12-02 00:54　｜　共 27 张在用数据源卡（弃用卡已排除）

| 名称 | 口径 | 覆盖车型数 | 时间范围 | 最新月 | 应到月 | 落后月数 | 状态 | 被谁消费 | 最后更新 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 乘联会厂商排名（external_data.cpca_maker_rank） | 批发 | 12 | 2025-09~2026-09 | 2026-09 | 2026-11 | 2 | 过期 | 无 | 2026-12-01T15:30 |
| 业务政策台账（policy MCP） | 政策 | 32 | 2023-01~2026-10 | 2026-10 | 2026-11 | 1 | 过期 | market_data.policy_read | 2026-12-02T00:54 |
| 车型月销量（盖世批发口径） | 批发 | 2055 | 2024-01~2026-10 | 2026-10 | 2026-11 | 1 | 过期 | 无 | 2026-12-01T15:30 |
| 车型级上险明细（19 列，含属性与分段字段标记） | 上险/零售 | 1580 | 2022-01~2026-05 | 2026-05 | 2026-11 | 6 | 过期 | benchmark_monthly_sales、forecast_engine.ingest.detail、data_pipeline.matrix | 2026-12-01T15:30 |
| 车型×能源月度销量（标准 5 字段） | 零售 | 1224 | 2025-01~2026-05 | 2026-05 | 2026-11 | 6 | 过期 | market_data.monthly_sales_read、forecast_engine.ingest.detail | 2026-12-01T15:30 |
| 重点车型上市后销量（宽表：月份×车型） | 上险/零售 | 8 | 2025-01~2026-08 | 2026-08 | 2026-11 | 3 | 过期 | benchmark_monthly_sales、market_data.monthly_sales_read、forecast_engine.ingest.detail | 2026-12-01T15:30 |
| 重点车型总量表派生同步（零售明细 → 8 款车型总量） | 上险/零售 | 8 | 2025-01~2026-08 | 2026-08 | 2026-11 | 3 | 过期 | benchmark_monthly_sales、market_data.monthly_sales_read | 2026-12-01T15:30 |
| 分省零售（省份×月份×动力，含七字段明细） | 零售 | - | 2012-01~2026-10 | 2026-10 | 2026-11 | 1 | 过期 | forecast_engine.agent_tools、forecast_engine.ingest.province | 2026-12-01T15:30 |
| 公众号正文 SQLite（we-mp-rss articles） | 文档 | - | - | - | - | - | 归属待定 | we_mp_rss_ui | 2026-12-01T15:30 |
| 公众号补抓任务队列（mp_task.mp_backfill_task） | 文档 | - | - | - | - | - | 归属待定 | 无 | 2026-12-01T15:30 |
| 品牌/权益关键词配置（price_monitor.keyword_dict） | 价格权益 | - | - | - | - | - | 归属待定 | 无 | 2026-12-01T15:30 |
| 品牌价格权益主台账（price_monitor.ledger） | 价格权益 | - | - | - | - | - | 归属待定 | 无 | 2026-12-01T15:30 |
| 品牌价格权益搜索日志（price_monitor.search_log） | 价格权益 | - | - | - | - | - | 归属待定 | 无 | 2026-12-01T15:30 |
| 口碑每日采集计划（bci.daily_plan） | 口碑 | - | 2026-12~2026-12 | 2026-12 | - | - | 无人使用 | 无 | 2026-12-01T15:30 |
| 竞品洞察档案与报告 | 档案 | 30 | 2026-11~2026-11 | 2026-11 | - | - | 健康 | competitor_insight.archive_store | 2026-12-01T15:30 |
| 口碑逐条评论（bci.comment_item） | 口碑 | - | - | - | - | - | 健康 | reputation_monitor_dashboard | 2026-12-01T15:30 |
| 口碑采集任务（bci.comment_task） | 口碑 | 3 | 2026-12~2026-12 | 2026-12 | - | - | 健康 | reputation_monitor_dashboard | 2026-12-01T15:30 |
| 公众号文章同步结果（bci.mp_article） | 文档 | - | 2026-11~2026-11 | 2026-11 | - | - | 健康 | reputation_monitor_dashboard | 2026-12-02T00:54 |
| 口碑日报（bci.report） | 口碑 | - | 2026-11~2026-11 | 2026-11 | - | - | 健康 | competitor_insight.report_api | 2026-12-01T15:30 |
| 外部变量原始观测层（external_data.observation_raw） | 外部变量 | 67 | 2026-11~2026-11 | 2026-11 | - | - | 健康 | CHRONOS-010/tools/oil_panel_eastmoney.py | 2026-12-01T15:30 |
| 汽车之家认证车主口碑 | 口碑 | 396 | 2026-07~2026-11 | 2026-11 | 2026-11 | 0 | 健康 | market_data.reputation_read、competitor_insight.analysis_service | 2026-12-01T15:30 |
| 懂车帝口碑 | 口碑 | 154 | 2026-07~2026-11 | 2026-11 | 2026-11 | 0 | 健康 | market_data.reputation_read | 2026-12-01T15:30 |
| 工信部公告参数与款型维表 | 配置 | - | - | 2026-11 | - | - | 健康 | miit.params_search | 2026-12-01T15:30 |
| 自采政策原文库（国家级 + 省级） | 政策 | - | 2022-01~2026-11 | 2026-11 | 2026-11 | 0 | 健康 | benchmark_policy_documents | 2026-12-01T15:30 |
| 政策事件库（购置税/补贴/以旧换新/限购） | 政策 | - | 2026-11~2026-11 | 2026-11 | - | - | 健康 | forecast_engine.events_export | 2026-12-01T15:30 |
| 口碑逐条标签与车型汇总 | 口碑 | 425 | ?~2026-11 | 2026-11 | - | - | 健康 | market_data.reputation_read、competitor_insight.analysis_service | 2026-12-01T15:30 |
| 深访与问卷（用户研究） | 定性 | 22 | 2026-10~2026-10 | 2026-10 | - | - | 健康 | competitor_insight.archive_api、customer_insight.retrieval_service | 2026-12-01T15:30 |

## 每日在生产、此前未登记（2026-12-01 补卡）

来源：腾讯文档《资源信息跟进表》；仅登记，不代表已接入读取，未取数、未核权限。

| 任务 | 时间 | 产出落点 | 生产方 |
| --- | --- | --- | --- |
| 品牌价格权益采集 | 08:30 采集；11:45~12:20 完成；12:30 本地核对 | `mysql.price_monitor.ledger`（+search_log/keyword_dict） | 腾讯云（systemd timer） |
| 抖音/小红书/微博口碑采集 | 08:30 采集；09:00/10:00 巡检；16:00 总结 | `vectordb.bci.comment_item / daily_plan / report` | 旧电脑 |
| 公众号采集 | RPA 09:00/12:00；146 定时拉取 | `mysql.mp_task.mp_backfill_task` → SQLite `articles` → `vectordb.bci.mp_article` | 旧电脑 + 146 |


> 非健康卡逐张处置（现象 / 根因 / 解除动作 / 归谁）：`forecast-engine/share-files/deliverables/非健康数据源卡处置清单-2026-12-01.md`


## 状态说明

- **健康**：可探测、未落后应到月、有消费方、口径已标注。
- **过期**：实际最新月落后「应到月」（月度数据应到上一个月）。
- **归属待定**：表不可探测（无 SELECT/不存在）或口径未标注，无法判断能否使用。
- **无人使用**：没有登记任何消费方——数据进来了没人读，需要接线或明确弃用。
- **最后更新**：数据源卡元数据最后更新时间（入库或改卡），不是数据月份；数据最新到哪个月看「最新月」。

## 需要处理

- **过期**｜乘联会厂商排名（external_data.cpca_maker_rank）（`external_data.cpca_maker_rank`）：落后应到月 2 个月。卡上说明：40 行；实测 period 仅 2025-09（20 行）与 2026-09（20 行），表注释写“2026-09、2026-10 两月”与实际不一致，按实测归档；不改原表注释，待原维护方修正。仓库内未发现代码读取方。
- **过期**｜业务政策台账（policy MCP）（`policy_record`）：落后应到月 1 个月。卡上说明：2026-12-02 实测：vectordb、user_insight_loader 两账号 SELECT 均已通，1,134 行；latest monitor_date 2026-10-10、updated_at 2026-10-12，落后应到月 2026-11，按月度新鲜度判过期。cadence 由 batch 调整为 monthly 以纳入新鲜度账；consumed_by 不变。2026-12-02 由 postgres 补授 loader，ACL 已含 user_insight_loader=r。
- **过期**｜车型月销量（盖世批发口径）（`external_data.car_model_sales`）：落后应到月 1 个月。卡上说明：67,275 行。批发口径，仅作渠道先行指标，不得作为销量口径使用；当前无任何业务读取方（仅新鲜度探测会读 max(period)）。反例：领克900 2026-01 批发 2,826 vs 零售 934。
- **过期**｜车型级上险明细（19 列，含属性与分段字段标记）（`public.new_car_monthly_sales_detail`）：落后应到月 6 个月。卡上说明：与 public.new_car_monthly_sales 重叠 2025-01~2026-05 共 83/83 格一致、与 by_energy 19,349/19,349 格一致，确认同为上险零售口径。覆盖 1,580 车型、2022-01~2026-05；旧表 8 款车的 2026-06~08 由旧表批次 20260928 补足（口径待核、非明细表）。派生聚合只处理 2025-01 起。
- **过期**｜车型×能源月度销量（标准 5 字段）（`public.new_car_monthly_sales_by_energy`）：落后应到月 6 个月。卡上说明：19,349 行 / 1,224 车型；由 ops/import_monthly_model_sales.py 发布。
- **过期**｜重点车型上市后销量（宽表：月份×车型）（`public.new_car_monthly_sales`）：落后应到月 3 个月。卡上说明：历史遗留、非主源：8 款车型是明细表同名子集，2025-01~2026-05 重叠 83/83 格一致；2026-06~08 共 24 行为本表独有，作为这 8 款车的补充月保留可用（批次 20260928，口径待核、非明细表）。引用补月必须写死旧表来源与旧表批次，不得与明细表批次混写。
- **过期**｜重点车型总量表派生同步（零售明细 → 8 款车型总量）（`public.new_car_monthly_sales`）：落后应到月 3 个月。卡上说明：历史遗留、非源表：与 sales_model_legacy 指向同一张表，是宽表的派生同步器；2026-06~08（批次 20260928，口径待核、非明细表）作为 8 款车补充月保留可用，引用时必须注明旧表来源与旧表批次。
- **过期**｜分省零售（省份×月份×动力，含七字段明细）（`forecast-engine/db/market.db#indicators`）：落后应到月 1 个月。卡上说明：五字段 sheet 自 2017-02；七字段明细（省份×能源×进口国产×系别×是否增程式）自 2022-01，69,126 行、58 个月、31 省、省×月 1,798 组，到 2026-10，已落库 public.forecast_province_powertrain_monthly（含 series_origin / is_erev；loader 可读，vectordb 未授权）。CHRONOS-013/014 实读 WorkBuddy 外部路径的同名文件，不依赖 share-files。2026-11-30 已把含车型系别 CSV 移入 processed/20261130/；两份 xlsx 仍被 five_class --build 与 build_*_from_workbook.py 直接读，暂留落地区。本卡登记结构，自动入库待接（province 走独立脚本）。
- **归属待定**｜公众号正文 SQLite（we-mp-rss articles）（`sqlite://146/we-mp-rss/articles`）：未配置：远程 SQLite（146/we-mp-rss/articles），请设置 WE_MP_RSS_SQLITE_PATH 指向 146 上的 articles 库。卡上说明：消费方＝8002 we-mp-rss 自身页面（仅前端展示，接口需登录）；随后同步到 bci.mp_article。不进竞品/预测链路。
- **归属待定**｜公众号补抓任务队列（mp_task.mp_backfill_task）（`mp_task.mp_backfill_task`）：未配置凭据：缺少 MP_TASK_MYSQL_PASSWORD。卡上说明：未实测：缺 MP_TASK_MYSQL_PASSWORD（连接页密码打码，未落入仓库）；已知 host 82.157.138.187:3306、库 mp_task、用户 mp_backfill_writer。
- **归属待定**｜品牌/权益关键词配置（price_monitor.keyword_dict）（`price_monitor.keyword_dict`）：未配置凭据：缺少 PRICE_MONITOR_MYSQL_USER/PRICE_MONITOR_MYSQL_PASSWORD。卡上说明：未实测：缺 PRICE_MONITOR_MYSQL_USER/PASSWORD；18815 data-api 无该表端点。说明未给字段名与行数。
- **归属待定**｜品牌价格权益主台账（price_monitor.ledger）（`price_monitor.ledger`）：未配置凭据：缺少 PRICE_MONITOR_MYSQL_USER/PRICE_MONITOR_MYSQL_PASSWORD。卡上说明：权威源=腾讯云 MySQL price_monitor.ledger（data-api 实测 storage_table 一致）。经 18815 rights data-api 实测：12,817 行；as_of 2026-11-30、最新采集日 2026-12-01；134 品牌/2,163 车型；最近一次跑批 69/69，完成于 2026-12-01T12:04:24。146 public.rights_record 只是 271 行旧副本（2026-09-29 单批导入，monitor_date 2009-01~2026-09-21），不能替代本表。说明称仅监听 127.0.0.1，但 82.157.138.187:3306 实测可连通（MySQL 1045）。看板 http://82.157.138.187/price/。
- **归属待定**｜品牌价格权益搜索日志（price_monitor.search_log）（`price_monitor.search_log`）：未配置凭据：缺少 PRICE_MONITOR_MYSQL_USER/PRICE_MONITOR_MYSQL_PASSWORD。卡上说明：采集过程日志，非业务台账；说明未给行数。实测：82.157.138.187:3306 可连通并返回 MySQL 1045；缺 PRICE_MONITOR_MYSQL_USER/PASSWORD，未取到行数与最后写入时间。
- **无人使用**｜口碑每日采集计划（bci.daily_plan）（`bci.daily_plan`）：没有登记任何消费方。卡上说明：只写不读，产出未消费：每日 08:31 批量生成 133 条计划（status=executed），本仓库无写入/读取代码，旧电脑 workbuddy 任务未开放源码；本地任务、定时脚本、导出目录均未发现导出文件或推送。需向旧电脑维护方确认是否存在未开放的内部消费。
