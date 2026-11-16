# vectordb 库现状（192.168.3.146）· 取数前必读

> 核对时间：2026-11-16（只读盘点；bci/quant 行数另用 `user_insight_loader` 复测）。对象数、行数、权限均来自当次实测；明细逐表见
> `outputs/db-inventory/20261116/146服务器vectordb库Schema与表用途说明_v2_20261116.xlsx`，
> 原始说明为 `D:\work\2026\07_数据库\146服务器vectordb库Schema与表用途说明.xlsx`。
> 复跑：`outputs/db-inventory/20261116/01_collect_db_inventory.py` → `02_build_workbook.py`。

## 1. 连接与账号边界

- 连接：`postgresql://vectordb@192.168.3.146:5432/vectordb`（PostgreSQL 12.22，库约 2.0 GB；该机只有 `postgres` / `vectordb` 两个库）。口令从 `.env` / `.env.new-car` 读取，**不要写进代码或文档**。
- 两个角色：`vectordb`（只读，可查全部 schema 目录与大部分业务表，**18 张表无 SELECT**，清单见 §6.1）；`user_insight_loader`（`bci.*` 属主，可读写 `bci.*` 与 `user_insight.*`，bci/quant 的实测计数即用它；但它对 `public.*` 无 SELECT）。
- 应用侧有两条连接：业务/定量走 `USER_INSIGHT_LOADER_*`（`server/db.py`），口碑/目录走 `NEW_CAR_PG_*`（`analysis_service._connect(catalog=True)`，角色 `vectordb`）。下方“无 SELECT”只针对 `vectordb`，不代表业务读路径读不到；反过来 loader 也读不到口碑表。
- 一律 `SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY`，不建表、不改表、不写数据。

## 2. Schema 总览（7 个 / 126 个对象）

| Schema | 业务定位 | 普通表 | 视图 |
|---|---|---|---|
| user_insight | 用户洞察：深访、题库、标签、证据、定量 | 9 | 0 |
| bci | 竞品洞察：档案、评论采集、报告版本、车型日历 | 10 | 0 |
| public | 混合区：口碑、口碑标签、新车/销量、政策权益、RAG 向量库 | 33 | 2 |
| miit | 工信部公告参数、参数管道、款型维表 | 5 | 0 |
| policy_monitor | 官网/公众号监测：文章、优惠事件、采集运行 | 18 | 1 |
| policycrawlerdb | 政策库系统（来源/正文/版本/补贴规则/追踪） | 44 | 0 |
| staging | 数据集导入暂存与冲突处理 | 4 | 0 |
| 合计 | | **123** | **3** |

## 3. 用户洞察线在用的表（`customer_insight/*.py` 实查）

| 表 | 用途 | 关键字段 | 行数 | 更新粒度 |
|---|---|---|---|---|
| user_insight.interview | 深访项目与受访者主表 | interview_id, project_id, respondent_code, vehicle_model, purchase_type, city, metadata, created_at | 63 | 按项目批次导入（`ops/import_user_insight.py`，幂等） |
| user_insight.question | 85 题题库（分类/章节/优先级） | question_id, category, section, priority, question_text | 85 | 静态 |
| user_insight.answer | 逐题回答文本 + 向量 | answer_id, interview_id, question_id, answer_text, embedding(1024) | 5,355 | 同上，`created_at` 为导入时刻 |
| user_insight.evidence | 原话证据（音频时间段/说话人/引文） | evidence_id, answer_id, interview_id, question_id, start_sec, end_sec, speaker_label, quote_text, created_at | 81,437 | 同上，时间轴指录音内秒数 |
| user_insight.tag | 标签抽取结果（值、校验、置信） | tag_id, interview_id, tag_name, tag_value, extraction_status, trust_status | 5,355 | 同上；标签值可被人工修正 |
| user_insight.tag_evidence | 标签↔原话证据映射 | tag_evidence_id, tag_id, question_id, speaker_label, time_range_text, quote_text | 45,244 | 同上 |
| user_insight.quant_question | 定量问卷题号 | question_id, column_index, question_text, sheet_name | 1,283（精确；loader 可读） | 静态/批次导入 |
| user_insight.quant_sample | 定量样本与答案（会话/购买类型/城市/画像列） | sample_id, respondent_seq, purchase_model, purchase_type, price_band, city, birth_year, age_band, gender, answers_num, answers_text | 1,380（精确；loader 可读） | 批次导入；画像卡用 age_band/gender/city/price_band/purchase_type 列，题目数据取 `answers_text->>'Qx_y'` |
| user_insight.retrieval_run | 检索运行日志 | run_id, query_summary, status, answer_preview, created_at | 0 | 实测无记录 |

要点：定性线（interview/answer/evidence/tag/tag_evidence）**按人、按题、按证据三层关联**，引用原话必须落到 `evidence.evidence_id` 或 `tag_evidence.tag_evidence_id`（档案线两类都收，来源类型分开存）；`tag.embedding` 与 `answer.embedding` 维度均为 1024，检索走 pgvector。

## 4. 竞品洞察线在用的表（`competitor_insight/*` 实查）

| 表 | 用途 | 关键字段 | 行数 | 更新粒度 |
|---|---|---|---|---|
| bci.archive | 单人档案头（模板版本、revision、覆盖率） | archive_id, interview_id, template_id, template_version, revision, status, coverage_required, model, generated_at, updated_at | 33 行 / 30 人（实测） | 页面生成/重跑即时写入；现行代码原地覆盖、revision 不变，status/generated_at/updated_at 一并刷新（历史多版本行见 §6.8） |
| bci.archive_field | 档案的 43 维字段长表 | archive_id, dimension_id, group_id, fill_mode, value_text, value_json, source_ref, no_data_reason, review_status, updated_at | 1,419（实测，= 33 行档案 × 43 维） | 随档案生成；重跑先删后插 |
| bci.archive_run / archive_run_item | 档案生成批次与逐人结果 | run：run_id, mode, status, total, done, failed, error_text；item：run_id, interview_id, status, error_text, updated_at | 31 / 63（实测） | 每次生成任务追加（item 一人一行，按 run+interview 覆盖） |
| bci.comment_task / comment_item | 评论采集任务与评论条目 | task_id, platform, note_id, body, likes, captured_at | 99 / 4,487（实测） | 按采集任务 |
| bci.vehicle_calendar | 车型上市/节点日历 | series_name, stage, event_date, first_seen, updated_at | 53（实测） | 人工或采集更新 |
| bci.report / bci.report_version | 报告头与版本（正文、HTML、指纹、失效标记） | report：report_id, title, model_keys, model_key, sample_scope, created_by, legacy, created_at；report_version：report_version_id, report_id, version_no, version_label, parent_version_id, revision_kind, patch, content, html, data_fingerprint, source_snapshot, status, stale_reason, generated_at, deleted_at | 3（1 条 legacy）/ 21（6 条已软删） | 首次生成建 report 头，之后不再新增；每次生成/改稿新增一行 version，不覆盖；删除只置 `deleted_at` |
| bci.daily_plan | 每日选题计划 | plan_date, series_name | 8（loader 实测） | 人工/计划写入 |

## 5. 口碑、标签与车型数据（public / miit）

| 表 | 用途 | 关键字段 | 行数 | 更新粒度 |
|---|---|---|---|---|
| public.autohome_koubei | 汽车之家认证车主口碑 | koubei_id, series_id_input, carname, specname, bought_date, average_score, satisfied, dissatisfied, content_full, collected_at | 34,649 | 采集批次（`autohome_koubei_runs` 12 批） |
| public.dongchedi_koubei | 懂车帝口碑（含 10 项分维评分） | gid, input_key, carname, posttime, score_json, content, collected_at | 10,964 | 采集批次（`dongchedi_koubei_runs` 43 批） |
| public.new_car_reputation_review_tag | 口碑逐条标签（一级/二级/三级） | model, direction, source, review_key, primary_label, secondary_label, tertiary_label, taxonomy_code, import_batch | 38,018（精确） | 批次导入；**当前只有 1 个 `import_batch`、无时间列**，只能 `max(import_batch)` 取最新，做不了批次趋势；`direction` 仅 positive(26,068) / negative(11,950) |
| public.new_car_reputation_summary | 车型×方向标签汇总（提及数/份额） | model, direction, rank, primary_label, mention_count, mention_share | 1,763 | 随批次重算 |
| public.new_car_reputation_taxonomy_summary | 同上，按分类体系聚合 | model, direction, taxonomy_version, mention_share | 3,481 | 随批次重算 |
| public.new_car_model / planned_new_car | 在库新车与规划车型 | model_style_id, model, series, energy_type, launch_date / source_batch, market_status | 2,236 / 312 | 批次导入 |
| public.new_car_monthly_sales / _by_energy | 新车月度销量（总量/分能源） | model, sales_month / model_key, energy_type, sales_month | 107 / 19,349 | 按月导入 |
| public.sales_import | 车型×月销量导入明细（中文列，含企业/商标/技术类型/细分/级别/销量） | 销售日期, 产品型号, 企业名称, 技术类型, 通用名称, 车型级别, 销量, metric_definition, source_caliber | 22,502（精确） | 批次导入；`metric_definition` / `source_caliber` 为空，口径（批发/零售/合格证）未标注 |
| public.policy_record / rights_record | 政策与权益监测记录 | monitor_date, province/brand, policy_name, start/end_date, updated_at | 1,085 / 271（估） | 按监控日（`monitor_date`） |
| public.tech_data | 工信部公告明细宽表（中文列名） | 款型ID, 产品型号, 企业名称, 续航, 电池 | 2,455 | 批次导入 |
| miit.ods_pz_detail_info / ods_pz_base_info | 公告参数明细/基础（按 `model_name + type_name` 关联） | model_name, type_name, car_id, pz_name, pz_value | 785,436 / 3,459 | 批次导入（`create_time` 为源文件时间） |
| miit.vehicle_spec_master | 款型维表（跨源口径对齐） | spec_id(PK), series_id, model_name, spec_name, energy_type_db, energy_class, data_source, last_updated_at | 2,595（估） | 扫描更新（first_seen_at/last_updated_at） |
| miit.miit_vehicle_params_full | 公告参数宽表（67 列） | id, 款型/参数列 | 2,088（估） | 批次导入；2026-11-04 另有备份表 |

## 6. 已知坑与常见误判

1. **无 SELECT 权限的 18 张表**（`vectordb` 账号口径）：`bci.*` 10 张、`miit.miit_vehicle_params_full`、`miit.miit_vehicle_params_full_backup_20261104`、`miit.vehicle_spec_master`、`public.market_dataset_meta`、`public.policy_record`、`public.rights_record`、`user_insight.quant_question`、`user_insight.quant_sample`。这份清单只针对 `vectordb`：`bci.*` 已用 loader 实测（§4），`user_insight.quant_question` / `quant_sample` 也是 loader 实测 1,283 / 1,380（§3）；其余仍只有 `reltuples` 估算，引用时必须标“估算”。
2. **备份/冗余表，别当主表**：`public.chunks_bak`、`chunks_260622_0_bak`、`chunks_backup_p1_20260621_2317`、`documents_bak`、`documents_260622_0_bak`、`documents_backup_p1_20260621_2317`、`miit.miit_vehicle_params_full_backup_20261104`。主表是 `public.chunks`(29,150) / `public.documents`(186)。
3. **空壳/未启用**：实测 0 行的有 `public.ods_pz_base_info`（空壳，真实数据在 `miit.ods_pz_base_info`）、`user_insight.retrieval_run`、`policycrawlerdb.policy_lib_collection_run / extraction_run / review_task / search_request / search_result / source_checkpoint / field_evidence / collection_task`、`article_assets`、`keyword_sets`、`tracking_assemble_runs`；`public.market_dataset_meta` 只有 `reltuples` 估算 0（两个账号都无 SELECT，未核实）。`bci.daily_plan` 经 loader 实测 8 行，不是空表。
4. **注释几乎为零**：126 个对象中仅 `miit.vehicle_spec_master` 有表注释（125 个没有），不能靠 `COMMENT` 判断用途。
5. **字段口径坑**：`bci.archive_field.purchased_model_owned` 指**当前车**、不是前车（前车数据不在库内）；`bci.archive` 现行代码重跑原地覆盖、revision 不变，**旧字段值不保留**，`archive_run*` 只记批次与逐人成败、没有字段快照，追溯不回旧值；`bci.archive.status` 只是生成标记（ready/partial/failed/stale），当前 30 partial + 3 stale、无 ready，不能当质量结论；`tag_value` 可被人工修正，与 `tag_evidence` 复算结果不一致属正常；`public.tech_data` 列名是中文且带“_修正”列；`public.new_car_reputation_*` 的 `model` 与 `miit.vehicle_spec_master.model_name` **不是同一套标识**，跨表必须走既有别名映射。
   报告线补充：同一 `model_key` 在 `bci.report` 可能同时有 `legacy=true`（历史五车合报）与 `legacy=false`（现行一车一份）两份头，取数必须带 `legacy=false`；版本列表、导出、指纹去重都必须带 `deleted_at is null`。`data_fingerprint` 只由数据算（档案 revision/updated_at、模板版本、样本量），大纲与渲染器版本存在 `report_version.content` 的 `outline_version` / `renderer` 顶层字段、**不进指纹**，所以大纲升级只提示“可重新生成”，不会把旧报告判成数据过期。
6. **3 个视图不是普通表**：`policy_monitor.wechat_vehicle_discount_business_view`(1,754，去重后的优惠事件)、`public.online_patch_sales`(24，基于 `staging.sales_monthly`)、`public.online_patch_tesla_china`(1，基于 `staging.sales_conflicts`)；视图行数随基表变，`reltuples` 对视图无意义。
7. **本库的销量表都不是市场预测的全国/分省序列**：`public.new_car_monthly_sales*` 是跟踪车型（车系）级、`public.sales_import` 是车型级且口径未标注、`staging.sales_monthly` 是品牌级 24 行。市场预测线的销量与分省数据不在本库：来源是工作簿 `forecast-engine/share-files/月度销量-省份.xlsx`（31 省份合计×四类动力，2012-01~2026-09），生成 `forecast-engine/data/retail_monthly.csv` 与 `province_monthly_real.csv`，再入本地 SQLite `forecast-engine/db/market.db`（`indicators` / `events` / `metric_dict` / `forecast_runs`）；预测相关代码不连本库。不要拿上面任一张表当全国零售总量或分省零售去接预测或回测。
8. **bci.archive 存在历史多版本行**：2026-11-09 之前的重跑会递增 revision，库里仍留 `R004`(rev2)、`R046`(rev2 `stale` + rev3 `partial`)。因此「已归档人数」必须 `count(DISTINCT interview_id)`，不能 `count(*)`；取最新字段要按 `revision = max(revision)` 关联，否则 `archive_field` 会因多版本重复计数（当前 33 行 / 30 人，见 §4）。

## 7. 取数前 6 条

1. **先按身份选连接**：loader 能读写 `bci.*` / `user_insight.*`（quant 精确行数靠它），`vectordb` 只能读目录与大部分 public/miit/policy 表（例外见 §6.1）；不要把“vectordb 无 SELECT”当成“业务读不到”，也别用 loader 去查口碑。
2. 一切表名写全 `schema.table`，不信 `search_path`；先确认表在 §2 的 7 个 schema 内。
3. 先看 §6 的备份/空壳清单，再决定聚合范围；`*_bak`、`*backup*` 默认排除。
4. 行数分“精确/估算”，报告里逐条标注；估算值不要直接做同比、占比分母。
5. 用 `*_runs`、`import_batch`、`generated_at` 这类现成批次字段做时间过滤，不要用 `collected_at` 猜业务时点。
6. 只读执行；需要写路径时走 `user_insight_loader` 对应服务，不在盘点/分析脚本里写库。

## 8. 常用查询（可直接复制）

```sql
-- ① 全库对象与行数（免权限，估算口径）
SELECT n.nspname, c.relname, c.relkind, c.reltuples::bigint AS est_rows
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r','v','m') AND n.nspname NOT IN ('pg_catalog','information_schema')
ORDER BY 1,2;

-- ② 当前账号读不了的表（决定是否需要申请权限）
SELECT n.nspname||'.'||c.relname AS obj
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind IN ('r','v') AND n.nspname NOT IN ('pg_catalog','information_schema')
  AND NOT has_table_privilege(c.oid,'SELECT') ORDER BY 1;

-- ③ 某表字段与注释
SELECT a.attname, format_type(a.atttypid,a.atttypmod) AS type,
       col_description(a.attrelid,a.attnum) AS comment
FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
JOIN pg_namespace n ON n.oid=c.relnamespace
WHERE n.nspname='user_insight' AND c.relname='tag' AND a.attnum>0 AND NOT a.attisdropped
ORDER BY a.attnum;

-- ④ 用户洞察：按车型看标签分布（定性线）
SELECT tag_name, tag_value, count(*) AS n
FROM user_insight.tag t JOIN user_insight.interview i USING (interview_id)
WHERE i.vehicle_model = '零跑B10'
GROUP BY 1,2 ORDER BY n DESC LIMIT 30;

-- ⑤ 口碑覆盖度：分源条数与最新采集时间
SELECT source, count(*) AS n, max(collected_at) AS last_collected
FROM public.autohome_koubei GROUP BY 1;
```

相关任务与设计文档：[customer_insight/TASK.md](../customer_insight/TASK.md)、[competitor_insight/HANDOFF.md](HANDOFF.md)、[report-output-design.md](report-output-design.md)。
