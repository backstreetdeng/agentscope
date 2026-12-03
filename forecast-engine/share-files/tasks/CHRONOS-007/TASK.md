# CHRONOS-007：外生变量数据线（阶段 1：数据字典与采集）

状态：T001 已完成（2026-11-18，含解释力验证）；T002/T006 本轮完成规划文本；T003–T005 可独立开工；T008 政策台账、T009 有/无外因回测开关、T010 政策事件库重建已完成（2026-11-19，T010 于 2026-11-23 迁至 `external_data`）。**本轮不改生产模型**。
建立：2026-11-18，承接 D001「外生变量作为独立线路推进，不作为年度区间前置条件」。
前置：CHRONOS-005（分省×动力数据）、CHRONOS-006（D001 口径与事件体系）。
允许写入：本任务目录、`competitor_insight/docs/exogenous-variable-data-sources.md`、`forecast-engine/data/events.csv`（仅新增来源列，不改系数、不改 `evidence_url`）、`forecast-engine/data/events-review.md`。
禁止：本轮改 M2/`interval_method`；把未评审事件改成 `reviewed`；把情景假设写成已发布政策；用七字段表冒充车型级数据。

## 背景与边界

- 七字段分省表（`月度销量-省份.xlsx` 第二 sheet）的 `车型系别` 只有 9 个车系国别类别（自主/日系/德系/韩系/其他/英系/合资自主/美系/法系），**不是车型**，且该表无车型字段。因此无法按“车型系别首次出现月”派生上市事件。
- 车型级上市事件改由 `月度报告用上险数据国产+进口2012-2026.5-发送版(1).xlsx`（`数据源` sheet，311,992 行，含 `车型`/`品牌`/`新能源类型`/`数量`）派生。该表**无省份维度**，故 `覆盖省份数` 留空并注明原因，不估算。
- `outputs/launch_events.csv` 是**车型级近似版**（首次出现月近似上市月），保留不删；款型级来源核查见 T007。

## 步骤

| 编号 | 可开工条件 | 工作 | 交付 | 状态 |
|---|---|---|---|---|
| T001 | 立即 | 派生车型级「新车上市事件表」：车型、上市月、覆盖省份数、上市首月/次月销量、动力类型；并验证其对全国销量异常波动的解释力 | `tools/derive_launch_events.py`、`outputs/launch_events.csv`、`outputs/launch_events_validation.json` | 已完成 |
| T002 | 立即 | 政策 / 购置税与补贴 / 价格指数 / 新车节奏四类数据的来源清单：数据源、更新频率、可回溯性、落表方式、自动或人工 | `competitor_insight/docs/exogenous-variable-data-sources.md` 第二节 | 已完成（规划） |
| T003 | T002 | 价格指数月度序列入库（统计局 CPI 交通工具 + 终端折扣率），先做与季节基线的增量信息检验，不建模 | `data/price_index_monthly.csv` + 检验记录 | 待开工 |
| T004 | T002 | 新车上市前瞻日历：抓取工信部《道路机动车辆生产企业及产品公告》批次，按公示月落 `launch_calendar`，补足“提前可知”属性 | `data/launch_calendar.csv` + 抓取脚本 | 待开工 |
| T005 | T002 | `events.csv` 7 条未评审事件补来源与生效区间；只新增 `source_name`/`source_url`/`source_status` 列，评审状态与系数不变 | `events.csv`、`events-review.md` | 已完成 |
| T006 | T001–T005 | 外生变量进模型的分步方案与每步验证点；本轮只出方案，不改生产代码 | 同文档第三节 | 已完成（规划） |
| T007 | 立即 | 核查 3.146 `miit.vehicle_spec_master`（款型级 `launch_date`）能否替代车型级近似表：结构、覆盖、关联可行性、解释力验证 | 本节执行记录 | 已完成：覆盖不足，不可用 |
| T008 | T002/T005 | 政策台账表：事件名/文件与文号/机构/发布日/生效区间/覆盖范围/方向/系数与区间/依据/`evidence_url`/评审状态/最后核对日；先填置信度最高的 3 条，无依据标 unreviewed | `data/policy_ledger.csv` | 已完成（2026-11-19） |
| T009 | T008 | 「有外因 vs 无外因」一键对照：同一滚动起点与判据，看 h=6/12 的 WAPE 是否下降；无已评审事件则如实报「基线不变」 | `tools/exog_backtest.py`、`outputs/exog_backtest.{csv,md}`、`exog_backtest_summary.json` | 已完成（2026-11-19） |
| T010 | T008 | 政策事件库重建（结构与口径，不含采集）：按 L1–L4 分级设必填字段，落自有库 `public`，3 条已知政策样例，并说明事件如何接到情景系数 | `policy/001_policy_event_ddl.sql`、`policy/policy_event_sample.csv`、`policy/policy_event_coefficient_sample.csv`、`policy/load_policy_event.py`、`policy/policy-event-spec.md` | 已完成（2026-11-19） |

## 验收标准

- T001 必须明确回答“这张表值不值得当外生特征用”，并给出可复算的相关系数与命中率，不接受只给结论。
- 来源清单每条必须写清更新频率与可回溯性；不能自动抓的必须写“人工台账”，不得写“预计可自动获取”。
- `events.csv` 只补来源，不改 `mult_*` 与 `evidence_url`；未评审事件不得因本轮改动进入 base P50。
- 所有数字标注口径、样本区间与数据源文件。

## 执行记录

- 2026-11-18 T001 完成：`tools/derive_launch_events.py` 从车型级上险数据派生 2,477 条车型记录（其中 1,890 条为真实上市，587 条首次出现于 2012-01 记为左截断存续车型），窗口 2012-02~2026-05。`覆盖省份数` 因源表无省份维度留空并标注原因。
  - 验证（口径：环比减去同月份历史中位数的季节调整环比，top 10% 为异常月，18 个月）：上新首月销量占全国比均值仅 0.079%；与异常幅度相关系数 −0.021（上市车型数 0.009、近 6 月新车型销量占比 −0.095、近 3 月上市数 −0.124）。18 个异常月中 11 个上行月仅 4 个上新强度高于中位数，7 个下行月 1 个。
  - 稳健性（同比口径，17 个异常月）：相关系数 −0.070，异常月中上新强度高于中位数的仅 6/17，接近抛硬币。
  - 结论：**这张表当前形态不值得当总量外生特征**（首月上量太小、与异常波动无相关）；保留为车型上市台账，转「上市前瞻日历 + 爬坡曲线」口径后（T004）再验。
- 2026-11-18 T002/T006 完成规划：`competitor_insight/docs/exogenous-variable-data-sources.md`，来源清单 13 条（自动 5 / 半自动 3 / 人工台账 5），进模型分 4 步，每步给验证点。
- 2026-11-18 T005 完成：`events.csv` 新增 `source_name`/`source_url`/`source_status` 三列；购置税与 GB 44721 补官方原文链接，2027 以旧换新标“情景假设（未发布）”，周期与油价标“情景假设”；`evidence_url` 保持为空，7 条仍为 `unreviewed`。
- 2026-11-19 T007 阻塞：`miit.vehicle_spec_master` 结构可从 `pg_catalog` 读到（16 列，PK `spec_id`，含 `launch_date date`、`series_id`、`model_name`、`spec_name`、`brand`、`factory`、`energy_type_db`、`first_seen_at`），但表属主为 `postgres`、`relacl` 为空，现有两个账号 `vectordb` 与 `user_insight_loader` 的 `has_table_privilege(...,'SELECT')` 均为 false，`SELECT count(*)` 报 `InsufficientPrivilege`。表注释写明“2026年款型主表”，`reltuples` 估算 2,595 行，与可读的 `public.new_car_model`（2,236 行，`launch_date` 仅 2026-01~2026-10）互相印证——即便授权，也大概率只有 2026 款型，无法支撑 2012–2026 的历史解释力验证。
  - 可读替代源实测：`public.new_car_model` 2,236 行/仅 2026；`public.planned_new_car` 312 行/仅 2027–2028 规划；`bci.vehicle_calendar` 163 行/2026-01~2026-11 且 `first_seen` 为 2026-11 抓取；`miit.ods_pz_base_info` 3,459 行但只有 `create_time`，无上市时间。均不能替代历史款型上市序列。
  - 下一步需业务在库侧授予 `SELECT`（或导出款型级历史上市清单）；在授权前不做第 4 步验证，也不用近似值凑。
- 2026-11-19 T007 结案：授权后复查，`count(*)=2,595`，`launch_date` 覆盖 **2026-01-01 ~ 2026-11-06**，按年分组只有 2026，共 611 个 `series_id` / 612 个 `model_name`；`data_source` 为 20261102_全量 2,531 + 20261112_11月新增 64。**只有 2026，不构成历史款型上市序列，第 2 步的两条月度序列与解释力验证不做，避免用 10 个月数据凑历史结论。**
  - 关联键（可比口径：上市日 ≤2026-05-31 的 1,306 个款型、382 个车型 vs 销量表 2026-01~05 的 1,088 个车型，均做去空格/大写归一）：`model_name` 精确匹配 240/382 = **62.8%**；加 `brand` 后 169/382 = **44.2%**。未匹配多为动力分列（如 `CAYENNE新能源`）与命名差异。`series_id` 在该表与 `model_name` 1:1（382=382，无一对多），且无外部映射表，**不能直接当关联键**。
  - 数据质量：`energy_type_db` 有 1,992/2,595（76.8%）为“未采集”，动力类型须退回 `energy_type_ods`。
  - 结论：该表**不能作为历史外生特征源**，只适合当 2026 在售款型清单/增量维护底表。款型级历史需业务提供 2012–2025 上市清单。

## T008/T009 政策台账与有/无外因回测（2026-11-19）

- 台账 `data/policy_ledger.csv`（21 字段），先填 3 条：购置税 2026-2027 减半、2027H2 末班车、以旧换新 2027。
  - 来源核验（官方原文，2026-11-19 实读）：
    - 财政部 税务总局 工业和信息化部公告 2023 年第 10 号，成文 2023-06-19：2024-01-01~2025-12-31 免征（乘用车≤3 万元/辆），**2026-01-01~2027-12-31 减半**（乘用车减税额≤1.5 万元/辆）。https://www.gov.cn/zhengce/zhengceku/202306/content_6887734.htm
    - 《2026 年汽车以旧换新补贴实施细则》，商办消费函 2025 年第 467 号，成文 2025-12-30：置换更新购新能源按车价 8% 补贴、最高 1.5 万元；燃油 2.0L 及以下同享。https://www.gov.cn/zhengce/zhengceku/202512/content_7053324.htm
  - **事实修正**：政策原文无「2027 下半年退坡」表述；2027H2 冲量是由「2028-01 起恢复全额」派生的情景，台账单独一行并标「窗口为派生」，不得写成政策原文。
  - 评审状态：**3 条全部 unreviewed，0 条 reviewed**。卡点不是找不到文件（2 条有官方原文），而是系数缺历史弹性依据、缺评审人签字；以旧换新 2027 是规则尚未发布，只能作情景。
- 回测 `outputs/exog_backtest.md`：基线全国 M2（近 6 月均值 × 全历史同月序占比），滚动起点全样本。
  - 严格模式（只用 reviewed）：受影响起点 0 个，两版 WAPE 逐格相同（总量 h6 12.54%、h12 15.67%，Δ=0.00pp）→ 按约定如实报「**当前无可用外因，基线不变**」。
  - 机制自检（unreviewed 系数，**不作结论**）：受事件影响的 10 个起点上，总量 h6 20.01→19.37、h12 32.13→31.43；插混 h6 33.17→31.84、h12 54.81→53.26（约 0.2pp）。量级说明 0.99 系数不足以改变判断，也证明开关确实生效。
  - 未用 12 月季节 naive 作基线：它在 h=6 与 h=12 上评估同一组（目标月, 去年同期）对，两视界数字必然相同，无法回答视界差异。
  - 事件窗口止于 2027-12、数据止于 2026-10，实际命中目标月仅 2026-01~2026-10，故 h=6/12 各 10 个受影响起点。
- 待办：系数评审需历史同类事件弹性（如 2025-12 免税末班车的实测量级）与评审人；在此之前台账不进生产、不改 `interval_method`。

## T010 政策事件库重建：结构与口径（2026-11-19，不含采集）

- 换个库的原因（实测，不是推断）：`external_data` 对 `user_insight_loader` 的 `has_schema_privilege` 为 USAGE=false、CREATE=false，既读不到也建不了；`policycrawlerdb` 非用户维护。`public` 两者均为 true，故落自有 `public`。
- 结构：`public.policy_event`（事件主表，24 列 + 6 条 CHECK）、`public.policy_event_coefficient`（事件 × base/bull/bear，`layer` 只允许 `powertrain`）、`public.policy_event_feed`（视图，列名与 `data/events.csv` 对齐）。DDL：`policy/001_policy_event_ddl.sql`，可重复执行。
- 分级必填差别化（约束强制）：L1 文号必填；L2 通告编号可空但发布主体/原文链接必填；L3/L4 不要求文号，靠发布主体 + 原文链接。共性必填：发布主体、发布日期、原文链接、tier、覆盖范围（地域/动力/是否限车型）、影响方向、是否纳入预测。
- 「未明确」显式标注：`start_rule=from_publish`（发布之日起实施）、`end_rule=open_ended`、`start_rule/end_rule=derived`（派生窗口）；强度 `multiplier` 为空时必须 `strength_status=unset`，有依据才填 `assumed/estimated` 并写 `basis`。
- 约束实测拦截 7 类非法行（L1 缺文号、结束早于开始、全国带行政区划、限车型无说明、已评审无评审人、空乘数配 assumed、无结束月却标 explicit_date），全部拒绝且未留脏数据。
- 样例已入库（`python policy/load_policy_event.py`，可重复执行）：3 事件 / 9 系数；`policy_event_feed` 0 行（全部 `unreviewed` + `included_in_forecast=false`），为预期状态。
  - `nev_tax_half_2026_27`（L1，公告2023年第10号，2026-01-01~2027-12-31，nev，negative，official_text，0.99/1.00/0.97）
  - `tax_last_train_2027h2`（L1 同公告派生，2027-07-01~2027-12-31，nev，positive，official_derived，1.04/1.06/1.03）
  - `tradein_2027`（L1，商办消费函2025年第467号，2027-01-01~2027-12-31，all，positive，scenario_assumption，1.015/1.02/1.005）
  - 文号与发布日已按官方原文复核（2023-06-19、2025-12-30），未凭记忆填写。
- 接预测的口径：沿用 `events/adjust.py` 现状——系数只乘 `bev/phev/hev/ice` 分量，`total` 由分量加总重算；新能源结构类用 `scope=nev`，总量类用 `scope=all`（四类同乘，等价总量变动且不破坏恒等式）；不设 `total` 层。生效月含当月，结束月含当月、次月失效；无结束月输出 `9999-12`。
- 采集范围已写死在 `policy/policy-event-spec.md` 第 4 节（5 类采、5 类不采，每周个位数到十几条），本轮不写爬虫。
- 产物：`policy/001_policy_event_ddl.sql`、`policy/policy_event_sample.csv`、`policy/policy_event_coefficient_sample.csv`、`policy/load_policy_event.py`、`policy/policy-event-spec.md`。

## T011 周度增量采集 + 历史回溯 + 政策评估（2026-11-19）

- 口径变更：**外因相关对象统一放 `external_data`，不再新开 schema**（原 `forecast` 方案作废）。
  授权脚本改为 `policy/collect/sql/000_authorize_external_data.sql`；迁移 `010_migrate_public_to_external_data.sql`；
  采集表 `020_policy_collect.sql`。T010 里「落 public」是当时 `external_data` 无权限下的临时落点，已被本条取代。
- 长期守则：**缺少 DDL 权限时，先出授权语句交用户执行，不得自行降级到有权限的 schema 绕开。** 每次建表适用。
- 迁移阻塞（未解决）：`external_data.policy_event` 是旧 anysearch 表（12 列 / 104 行 / owner=postgres），
  `user_insight_loader` 无 owner 权限改名。010 在该冲突点抛错并整体回滚，核对 public 三表仍在、external_data 未变，
  证明失败不留半套。需超级用户先执行
  `ALTER TABLE external_data.policy_event RENAME TO policy_event_legacy_anysearch;` 后重跑 010 + 020。
  到账前采集以 CSV 模式（`--database off`）产出，不阻塞。
- 白名单 12 条：启用 4（中国政府网部门文件标题检索 + 京/沪/粤政务公开），禁用 8 均写明原因
  （JS 渲染、403/404、无发布日期、无稳定栏目）。L3 协会/官媒、L4 车企公告本轮未能接入稳定来源。
- 一条命令：`python policy/collect/policy_collect.py --since 7d`；回溯 `--backfill 2022-01-01`；`--database auto|off`。
  产物 `policy/outputs/weekly/<run_id>/{candidates.csv,review_queue.csv,summary.json,REVIEW.md}`。
- 实测：最近 7 天 27 候选、通过 0；最近 1 个月通过 0；2022-01-01~2026-11-19 抓取 1,206 条、通过 39 条
  （ready 20 / pending 19），**0.67 条/月、8.1 条/年，58 个月中 29 个月为 0**。
  → 「每周个位数到十几条」在本白名单下**不成立**；原因是来源覆盖不足（8/12 不可用、L2 无历史归档、L1 只搜标题），
  不是过滤太松。收紧过滤后接受数 58→40→39，每条被拒原因都在 `candidates.csv` 的 reason 列。
- 去重：`url_key=sha1(规范化URL)` 唯一；有文号再算 `doc_key=sha1(规范化文号)` 二次去重（非唯一索引）；
  同文号不同标题只标 pending 交人工，不合并。文号/链接查不到留空并标注，不编造。
- 失败台账：`policy/collect/state/failures.csv` + 每次 `summary.json`；采集/解析/来源不可达均计入，不静默丢弃。
- 评估（`python policy/collect/evaluate_density.py` → `policy/outputs/evaluation/EVALUATION.md`）：
  - 密度：0.67 条/月、8.1 条/年，29/58 个月 0 条（未达「一年十几条」）。
  - 覆盖：58 个月均有政策生效（受国六/充电等 open-ended 影响）；**新开始生效**只有 13 个月
    （原文直述 15、自发布 6、派生 5、原文未写 19，后两类不进无前视回测）。
  - 可量化：连续数值 12 条（补贴万元 5、税率 4、积分比例 1、指标 1 等）/ 0-1 21 条 / 无法量化 6 条。
  - 结论：**当情景系数**，不当训练特征。候选为购置税、以旧换新、国六、汽车下乡、双积分五组。
  - 历史政策一律以**真实发布日期**切分；派生窗口（5 条）与发布日期不可考（19 条）单独标出，不参与回测。
- 产物：`policy/collect/{policy_collect.py,evaluate_density.py,sources.json,sql/*}`、
  `policy/outputs/weekly/20261119T170233/`、`policy/outputs/evaluation/`、`policy/policy-event-spec.md` 第 1/7/8/9 节。

## T010 附：政策三表迁移 public → external_data（2026-11-23，已完成）

- 前置（用户/postgres 执行，共两条元数据操作）：
  `ALTER TABLE external_data.policy_event RENAME TO policy_event_legacy_anysearch;`（2026-11-20 前后完成，104 行完好）
  `ALTER INDEX external_data.policy_event_pkey RENAME TO policy_event_legacy_anysearch_pkey;`
  （第二次冲突点：表改名不连带索引，同名索引阻塞 SET SCHEMA，首次执行已整体回滚、未留半套）
- 迁移执行（事务内一次提交，脚本见 `policy/backup/20261119_pre_migration/` 旁的 mig_exec 临时脚本，校验逐项留痕）：
  1) `policy_event` / `policy_event_coefficient` SET SCHEMA external_data；2) `policy_event_feed` 视图在 external_data 重建；
  3) 行数 3/9/0 与指纹逐项一致（event md5=bbb9cb9577bdc1977ba75b662a274bba、coef md5=92093c0f824bcd99575fa057be04fc5d）；
  4) 索引 2=2、约束 24=24 与迁移前留底逐条一致；5) 7 类非法行 CHECK 回归 7/7 拦截；
  6) 临时置 reviewed 后新旧 feed 逐行一致（比对后回滚）；7) 视图定义语义一致；8) `GRANT SELECT` 授 vectordb。
- 收尾：核对全过后删除 `public.policy_event_feed` 旧视图（定义原文在留底可重建）；public 已无任何 policy_event 对象；
  legacy 表 104 行未动；vectordb 只读验证通过。
- 留底与回滚路径：`policy/backup/20261119_pre_migration/`（4 份 CSV、视图定义原文、结构与约束清单、行指纹）；
  反向恢复 = 用留底 CSV 在 public 重建 + 视图定义执行。
- 引用更新：`policy/001_policy_event_ddl.sql`、`policy/load_policy_event.py`、
  `CHRONOS-009/collect/verify_exo.py` 及 CHRONOS-009 三个 DDL/注释、`exog-roadmap.md`、`TASKS.md`、
  本文件第 43 行步骤 6、`data-dictionary.md` 均已改为 `external_data.`；
  `sql/010_migrate_public_to_external_data.sql` 标记作废（其 public 前缀为自身逻辑，保留仅作历史参考）；
  带日期的历史执行记录按口径不回改。
