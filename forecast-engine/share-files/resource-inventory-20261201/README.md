# 资源信息跟进表盘点与对账（2026-12-01）

来源：腾讯文档《资源信息跟进表》`DWUJIR1RnVkNxWU11`，登录态导出 xlsx 后读取，未改动文档。三页签为 **资源信息 / 数据库连接信息 / 数据库资源**；第三页签「数据库资源」在导出 xlsx 中 **0 行**，界面仅提示“请前往浏览器下载记录查看”，可能内容以附件/下载件形式存在，未读到单元格。资源信息页导出共 **21 行**：标题 1 + 表头 1 + 数据 5 + 序号占位 14（第 8–21 行只有序号）。

## 一、完整清单（5 行）

见同目录 `资源信息跟进表_20261201.csv`，字段：环境 / 系统 / 存储 / schema.表 / 定时 / 端口 / 文档路径。要点：

- 环境全部是 **旧电脑**（另一台每天跑定时的笔记本），不是本机。
- 行 1 只有服务启停，无数据表。
- 行 2 `price_monitor`：`ledger`（主台账）、`search_log`、`keyword_dict`；08:30 采集、12:30 核对；看板 `http://82.157.138.187/price/`。
- 行 3 `external_data` 12 张表；看板 `127.0.0.1:8777/index.html`。注意库内 `external_data` 实际有 37 张表，表内“12 个表”应是看板用到的子集，不能当全量。
- 行 4 `bci`（vectordb）：`comment_item / comment_task / daily_plan / report`；08:30 采集、09:00/10:00 巡检、16:00 总结；公众号订阅 `146:8002`、监控 `146:8020`。
- 行 5 公众号采集：任务 `mp_backfill_task`（腾讯云 mysql）→ 146 拉取 → we-mp-rss 写 SQLite `articles` → 同步 `bci.mp_article`；RPA 9:00/12:00。

数据库连接信息页只有一段连接串（host 82.157.138.187:3306 / db mp_task / user mp_backfill_writer / password `MpBf****`），无其他条目。

## 二、每日在跑与产出落点

| 任务 | 时间 | 产出落点 | 看板 |
|---|---|---|---|
| 品牌价格权益采集 | 08:30 采集，12:30 核对 | `price_monitor.ledger`（+search_log） | `82.157.138.187/price/` |
| 口碑采集 | 08:30；09:00/10:00 巡检；16:00 总结 | `bci.comment_item / daily_plan / report` | `146:8020` |
| 公众号 RPA | 09:00、12:00 | `mp_backfill_task` → SQLite `articles` → `bci.mp_article` | `146:8002` |
| 数据看板 | 未写明 | `external_data` 12 表 | `127.0.0.1:8777` |

其中最容易被当成“没有数据”的：`price_monitor.ledger`（每日价格权益）、`bci.comment_item`（逐条口碑）、`bci.mp_article`（公众号正文）、`mp_backfill_task`（RPA 任务队列）。

## 三、与现有登记对账

基准：19 张数据源卡（16 在用 + 3 弃用）、`DATA-STATUS.md`、`consumers.py` 的 `table` 声明。

### ① 表里有、我方已登记且一致

| 表 | 登记 | 一致性 |
|---|---|---|
| `external_data.policy_document` | `policy_document` 卡 + `benchmark_policy_documents` 消费 | 表存在、已登记；但不在 20261116 的 12 表清单内（后续新增），表名未列 |
| `external_data.policy_event` | `policy_event` 卡 | 同上，schema 级对上 |
| `external_data.car_model_sales` | `sales_gasgoo` 卡（无人使用） | 同上，schema 级对上 |

严格到表名：**0 张**能逐字对上；放宽到 schema：12 表中 **2 张**有卡（`car_model_sales`、`policy_event`），`policy_document` 属表外新增。

### ② 表里有、我方原先没登记（2026-12-01 已补卡）

以下 10 张已补正式源卡，统一 `status=registered`（**仅登记，未取数、未核权限**）：

| 表 | 卡 ID | 用途 |
|---|---|---|
| `price_monitor.ledger` | `price_monitor_ledger` | 品牌价格权益主台账（每日） |
| `price_monitor.search_log` | `price_monitor_search_log` | 搜索词/引擎/结果/时间 |
| `price_monitor.keyword_dict` | `price_monitor_keyword_dict` | 品牌权益关键词 |
| `bci.comment_item` | `bci_comment_item` | 逐条评论/口碑 |
| `bci.comment_task` | `bci_comment_task` | 采集任务 |
| `bci.daily_plan` | `bci_daily_plan` | 每日计划 |
| `bci.report` | `bci_report` | 日报 |
| `bci.mp_article` | `bci_mp_article` | 公众号文章同步结果 |
| `mp_task.mp_backfill_task` | `mp_backfill_task` | 公众号补抓任务队列 |
| SQLite `articles` | `mp_articles_sqlite` | 公众号正文 |

`external_data` 12 张逐张状态见下节。

**生产侧字段**：数据源卡新增 `producer / producer_schedule / output_target / owner / producer_note`。10 张补卡均已回填；已有卡除 `bci_archive`（本机服务，按任务生成）外，原卡没有生产侧记录，`producer` 留空并标 `producer_note=未回填`，不猜。

### ②-1 `external_data` 12 张逐张（以 20261116 schema 说明为准）

| # | 表 | 有卡/无卡 | 用途 |
|---|---|---|---|
| 1 | `observation_raw` | 无卡 | 外部变量原始观测层（vintage） |
| 2 | `variable_catalog` | 无卡 | 65 个变量目录与口径 |
| 3 | `source_registry` | 无卡 | 12 个数据源注册/信任分级 |
| 4 | `collection_run` | 无卡 | 采集运行台账 |
| 5 | `collection_log` | 无卡 | 采集逐源日志 |
| 6 | `car_model_sales` | **有卡** `sales_gasgoo` | 盖世车型月度批发销量 |
| 7 | `cpca_maker_rank` | 无卡 | 乘联会厂商排名 |
| 8 | `policy_event` | **有卡** `policy_event` | 政策事件流 |
| 9 | `quality_audit` | 无卡 | 质量审计 |
| 10 | `handoff_package` | 无卡 | CSV 包交接（降级备用） |
| 11 | `window_lease` | 无卡（0 行） | 源锁 |
| 12 | `window_note` | 无卡（0 行，已冻结） | 窗口笔记，已被提问板取代 |

注：`policy_document` 不在这 12 张内，是 11-16 之后新增的表（库内 external_data 现为 37 张），已有卡。

### ②-2 `external_data` 8 张无卡表盘点（2026-12-01，只读实测）

| 表 | 行数 | 最早/最后写入 | 判定 | 处理 |
|---|---:|---|---|---|
| `observation_raw` | 14,541 | retrieved 2026-10-28 ~ 2026-11-30；发布期 2006-01 ~ 2026-11-27 | **活数据**，逐日 vintage；无视图；`CHRONOS-010/tools/oil_panel_eastmoney.py` 在读 | **已补卡** `external_obs_raw` |
| `variable_catalog` | 67 | 无时间列 | 元数据/口径目录（SARIMAX 口径权威），非观测 | 不补数据源卡，属系统内部配置 |
| `source_registry` | 12 | last_success 2026-11-16 | 源注册/信任分级，内部配置 | 不补卡 |
| `collection_run` | 2 | 2026-11-03、2026-11-16 | 采集运行台账，内部 | 不补卡 |
| `collection_log` | 250 | ts 2026-10-28 ~ 2026-11-30 | 逐源采集日志，内部 | 不补卡 |
| `cpca_maker_rank` | 40 | retrieved 2026-11-16（单批） | **活数据但已过期**；2026-09/10 两月；无代码读取方 | **已补卡** `cpca_maker_rank`（状态过期） |
| `quality_audit` | 27 | 2026-10-30 ~ 2026-11-02 | 质量审计日志，内部 | 不补卡 |
| `handoff_package` | 1 | 2026-11-03 | CSV 包交接状态，内部且仅 1 行 | 不补卡 |

8 张均无视图依赖；代码层只有 `observation_raw` 有读取方。`window_lease / window_note` 已确认 0 行且冻结，未计入。

### ③ 我方登记了、表里没有（表外资产）

`public.new_car_monthly_sales_detail`、`public.new_car_monthly_sales`、`public.new_car_monthly_sales_by_energy`、`public.autohome_koubei`、`public.dongchedi_koubei`、`public.new_car_reputation_review_tag`、`policy_record`、`miit.ods_pz_detail_info`、`user_insight.interview`、`bci.archive`、分省零售 `market.db#indicators`，以及已弃用的 `policycrawlerdb.*`、`knowledge.documents`。

这些不是“不存在”，而是**该表只覆盖旧电脑的采集/看板资产，不覆盖我方销量、口碑、MIIT、研究档案等主数据**；不能拿它当全量数据目录。

## 四、结论

**以这份表为准，缺口已从“没登记”变为“登记了但未验证”：表内点名的 10 张采集/任务表已于 2026-12-01 全部补卡（status=registered，未取数、未核权限）；`external_data` 12 表中只有 2 张有卡（car_model_sales、policy_event），其余 10 张无卡；`policy_document` 是 11-16 后新增的表，已有卡但不在这 12 张内。反过来，我方 16 张在用卡里大多数（销量、口碑、MIIT、研究）不在这份表里。两边是互补关系，不是谁替代谁；下一步是逐表核权限/取数验证，而不是继续补卡。**

## 五、敏感信息处理

连接串中的密码在报告与 CSV 中均打码为 `MpBf****`；原始连接串仅存在于腾讯文档，本次未写入任何配置或代码。
