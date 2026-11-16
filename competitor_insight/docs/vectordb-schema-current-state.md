# vectordb 库现状（192.168.3.146）· 取数前必读

> 核对时间：2026-11-16（只读盘点）。对象数、行数、权限均来自当次实测；明细逐表见
> `outputs/db-inventory/20261116/146服务器vectordb库Schema与表用途说明_v2_20261116.xlsx`，
> 原始说明为 `D:\work\2026\07_数据库\146服务器vectordb库Schema与表用途说明.xlsx`。
> 复跑：`outputs/db-inventory/20261116/01_collect_db_inventory.py` → `02_build_workbook.py`。

## 1. 连接与账号边界

- 连接：`postgresql://vectordb@192.168.3.146:5432/vectordb`（PostgreSQL 12.22，库约 2.0 GB；该机只有 `postgres` / `vectordb` 两个库）。口令从 `.env` / 项目配置读取，**不要写进代码或文档**。
- 只读账号 `vectordb`：可查全部 schema 目录与大部分业务表；**18 张表无 SELECT**，其行数只能取 `pg_class.reltuples`（见 §6）。
- `bci.*` 全部 10 张表的属主是 `user_insight_loader`（写档案用的角色），`vectordb` 读不到；盘点/报表若需 bci 行数，需 DBA 授权或改用 loader 账号（只读事务）。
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
| user_insight.interview | 深访项目与受访者主表 | interview_id, project_id, respondent_code, vehicle_model, purchase_type, city, created_at | 63 | 按项目批次导入（`ops/import_user_insight.py`，幂等） |
| user_insight.question | 85 题题库（分类/章节/优先级） | question_id, category, section, priority, question_text | 85 | 静态 |
| user_insight.answer | 逐题回答文本 + 向量 | answer_id, interview_id, question_id, answer_text, embedding(1024) | 5,355 | 同上，`created_at` 为导入时刻 |
| user_insight.evidence | 原话证据（音频时间段/说话人/引文） | evidence_id, answer_id, start_sec, end_sec, quote_text, created_at | 81,437 | 同上，时间轴指录音内秒数 |
| user_insight.tag | 标签抽取结果（值、校验、置信） | tag_id, interview_id, tag_name, tag_value, extraction_status, trust_status | 5,355 | 同上；标签值可被人工修正 |
| user_insight.tag_evidence | 标签↔原话证据映射 | tag_id, question_id, time_range_text, quote_text | 45,244 | 同上 |
| user_insight.quant_question | 定量问卷题号 | question_id, column_index, question_text, sheet_name | 1,283（估） | 待确认（无 SELECT 权限） |
| user_insight.quant_sample | 定量样本与答案（会话/购买类型/城市） | sample_id, purchase_model, purchase_type, price_band, answers_num, answers_text | 1,380（估） | 待确认（无 SELECT 权限） |
| user_insight.retrieval_run | 检索运行日志 | run_id, query_summary, status, answer_preview, created_at | 0 | 实测无记录 |

要点：定性线（interview/answer/evidence/tag/tag_evidence）**按人、按题、按证据三层关联**，引用原话必须落到 `evidence_id`；`tag.embedding` 与 `answer.embedding` 维度均为 1024，检索走 pgvector。

## 4. 竞品洞察线在用的表（`competitor_insight/*` 实查）

| 表 | 用途 | 关键字段 | 行数 | 更新粒度 |
|---|---|---|---|---|
| bci.archive | 单人档案头（模板版本、revision、覆盖率） | archive_id, interview_id, template_id, template_version, revision, model, generated_at | 30（估） | 页面生成/重跑即时写入；重跑原地覆盖同 revision |
| bci.archive_field | 档案的 43 维字段长表 | archive_id, dimension_id, fill_mode, value_text, source_ref, review_status, updated_at | 1,419（估） | 随档案生成 |
| bci.archive_run / archive_run_item | 档案生成批次与逐人结果 | run_id, interview_id, status, error | 19 / 63（估） | 每次生成任务追加 |
| bci.comment_task / comment_item | 评论采集任务与评论条目 | task_id, platform, note_id, body, likes, captured_at | 97 / 4,238（估） | 按采集任务 |
| bci.vehicle_calendar | 车型上市/节点日历 | series_name, stage, event_date, first_seen, updated_at | 42（估） | 人工或采集更新 |
| bci.report / bci.report_version | 报告头与版本（含 data_fingerprint、stale 标记） | report_id, model_key, version_no, status, generated_at | 2 / 16（估） | 每次生成新版本，不覆盖 |
| bci.daily_plan | 每日选题计划 | plan_date, series_name | 0（估） | 估算 0，无 SELECT 权限未核实 |

## 5. 口碑、标签与车型数据（public / miit）

| 表 | 用途 | 关键字段 | 行数 | 更新粒度 |
|---|---|---|---|---|
| public.autohome_koubei | 汽车之家认证车主口碑 | koubei_id, series_id_input, carname, specname, bought_date, average_score, satisfied, dissatisfied, content_full, collected_at | 34,649 | 采集批次（`autohome_koubei_runs` 12 批） |
| public.dongchedi_koubei | 懂车帝口碑（含 10 项分维评分） | gid, input_key, carname, posttime, score_json, content, collected_at | 10,964 | 采集批次（`dongchedi_koubei_runs` 43 批） |
| public.new_car_reputation_review_tag | 口碑逐条标签（一级/二级/三级） | model, direction, source, review_key, tertiary_label, import_batch | 38,018 | 批次导入（`import_batch`，无时间列） |
| public.new_car_reputation_summary | 车型×方向标签汇总（提及数/份额） | model, direction, rank, primary_label, mention_count, mention_share | 1,763 | 随批次重算 |
| public.new_car_reputation_taxonomy_summary | 同上，按分类体系聚合 | model, direction, taxonomy_version, mention_share | 3,481 | 随批次重算 |
| public.new_car_model / planned_new_car | 在库新车与规划车型 | model_style_id, model, series, energy_type, launch_date / source_batch, market_status | 2,236 / 312 | 批次导入 |
| public.new_car_monthly_sales / _by_energy | 新车月度销量（总量/分能源） | model, sales_month / model_key, energy_type, sales_month | 107 / 19,349 | 按月导入 |
| public.policy_record / rights_record | 政策与权益监测记录 | monitor_date, province/brand, policy_name, start/end_date, updated_at | 1,085 / 271（估） | 按监控日（`monitor_date`） |
| public.tech_data | 工信部公告明细宽表（中文列名） | 款型ID, 产品型号, 企业名称, 续航, 电池 | 2,455 | 批次导入 |
| miit.ods_pz_detail_info / ods_pz_base_info | 公告参数明细/基础（按 `model_name + type_name` 关联） | model_name, type_name, car_id, pz_name, pz_value | 785,436 / 3,459 | 批次导入（`create_time` 为源文件时间） |
| miit.vehicle_spec_master | 款型维表（跨源口径对齐） | spec_id(PK), series_id, model_name, spec_name, energy_type_db, energy_class, data_source, last_updated_at | 2,595（估） | 扫描更新（first_seen_at/last_updated_at） |
| miit.miit_vehicle_params_full | 公告参数宽表（67 列） | id, 款型/参数列 | 2,088（估） | 批次导入；2026-11-04 另有备份表 |

## 6. 已知坑与常见误判

1. **无 SELECT 权限的 18 张表**（行数只能估算）：`bci.*` 10 张、`miit.miit_vehicle_params_full`、`miit.miit_vehicle_params_full_backup_20261104`、`miit.vehicle_spec_master`、`public.market_dataset_meta`、`public.policy_record`、`public.rights_record`、`user_insight.quant_question`、`user_insight.quant_sample`。引用这些行数时必须写“估算”。
2. **备份/冗余表，别当主表**：`public.chunks_bak`、`chunks_260622_0_bak`、`chunks_backup_p1_20260621_2317`、`documents_bak`、`documents_260622_0_bak`、`documents_backup_p1_20260621_2317`、`miit.miit_vehicle_params_full_backup_20261104`。主表是 `public.chunks`(29,150) / `public.documents`(186)。
3. **空壳/未启用**（实测 0 行）：`public.ods_pz_base_info`（空壳，真实数据在 `miit.ods_pz_base_info`）、`user_insight.retrieval_run`；`policycrawlerdb.policy_lib_collection_run / extraction_run / review_task / search_request / search_result / source_checkpoint / field_evidence / collection_task` 与 `article_assets`、`keyword_sets`、`tracking_assemble_runs`。另有两张因无 SELECT 权限只知估算为 0、未能核实：`bci.daily_plan`、`public.market_dataset_meta`。
4. **注释几乎为零**：126 个对象中仅 `miit.vehicle_spec_master` 有表注释（125 个没有），不能靠 `COMMENT` 判断用途。
5. **字段口径坑**：`bci.archive_field.purchased_model_owned` 指**当前车**、不是前车（前车数据不在库内）；`bci.archive` 的 revision 重跑原地覆盖，历史字段值不保留（追溯看 `archive_run*`）；`tag_value` 可被人工修正，与 `tag_evidence` 复算结果不一致属正常；`public.tech_data` 列名是中文且带“_修正”列；`public.new_car_reputation_*` 的 `model` 与 `miit.vehicle_spec_master.model_name` **不是同一套标识**，跨表必须走既有别名映射。
6. **3 个视图不是普通表**：`policy_monitor.wechat_vehicle_discount_business_view`(1,754，去重后的优惠事件)、`public.online_patch_sales`(24，基于 `staging.sales_monthly`)、`public.online_patch_tesla_china`(1，基于 `staging.sales_conflicts`)；视图行数随基表变，`reltuples` 对视图无意义。

## 7. 取数前 5 条

1. 一切表名写全 `schema.table`，不信 `search_path`；先确认表在 §2 的 7 个 schema 内。
2. 先看 §6 的备份/空壳清单，再决定聚合范围；`*_bak`、`*backup*` 默认排除。
3. 行数分“精确/估算”，报告里逐条标注；估算值不要直接做同比、占比分母。
4. 用 `*_runs`、`import_batch`、`generated_at` 这类现成批次字段做时间过滤，不要用 `collected_at` 猜业务时点。
5. 只读执行；需要写路径时走 `user_insight_loader` 对应服务，不在盘点/分析脚本里写库。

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
