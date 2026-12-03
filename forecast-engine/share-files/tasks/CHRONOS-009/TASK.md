# CHRONOS-009：外因第一批三类数据（购置税/补贴、以旧换新、限购路权 + 油价序列）

状态：T001–T012 全部完成（2026-11-19 立项）。
建立：2026-11-19，用户当晚任务：「先窄后宽，只做这三类，不铺开，把数据尽可能挖全挖透并结构化落地」。
前置：CHRONOS-007（外生变量数据线、政策台账与采集器、external_data 权限）、CHRONOS-005（分省销量底表）。
承接关系：CHRONOS-007 解决「要有哪些外因」，本任务解决「外因具体有哪些条、每条什么幅度、跨哪些省市和月份」。

## 边界

- **只做四组**：①购置税与新能源补贴退坡（国家层，2014–2026）②以旧换新与地方置换补贴/消费券（2024 至今，能到省就到省）③限购/牌照/路权（京沪广深杭津等重点城市，含历次调整）④发改委成品油调价连续变量。
- **新表只落 `external_data`**，表名前缀 `exo_`。
- **禁止读写** `policy_event`、`policy_event_coefficient`、`policy_event_feed` 三张表（`public` 与 `external_data` 两个 schema 下都算），它们正在做 schema 迁移。本任务只对 `public.*` 三表做只读查询时需在记录里写明。
- 不为了凑条数放宽准入；拿不到的写清卡在哪一层 + 需要什么条件 + 替代口径，不猜。
- 本轮只出数据与结构，不改生产模型、不动系数表、不改 `interval_method`。

## 编号与命名

- 任务号：`CHRONOS-009`（当前最大为 CHRONOS-008）。
- 表：`external_data.exo_policy_measure`（事件主表）、`exo_policy_value`（幅度参数）、`exo_policy_region`（分省/市适用性）、`exo_series_point`（连续变量点）、`exo_evidence`（多源证据）、`exo_collect_run`（采集台账）、视图 `exo_policy_month_region`（月×省展开）。
- 事件 ID 规则：`{geo}_{instrument}_{window}`，如 `cn_purchase_tax_nev_exempt_2014_2017`、`gd_tradein_replace_2024`。

## 步骤

| 编号 | 工作 | 交付 | 状态 |
|---|---|---|---|
| T001 | 数据字典与 DDL | `data-dictionary.md`、`schema/001_exo_policy_ddl.sql` | 完成 |
| T002 | 证据核验采集器（gov.cn 检索 + 原文抓取 + Wayback 回补 + 失败台账） | `collect/fetch_evidence.py`、`data/exo_evidence.csv`、`data/exo_collect_log.csv` | 完成 |
| T003 | 类1 购置税与新能源补贴退坡 | `collect/seeds/c1_tax_subsidy.csv` → 库内 17 条（purchase_tax 9 + subsidy 8） | 完成 |
| T004 | 类2 以旧换新与地方置换补贴 | `collect/seeds/c2_*.csv` → 库内 46 条 trade_in | 完成 |
| T005 | 类3 限购/牌照/路权 | `collect/seeds/c3_restriction.csv` → 库内 31 条（restriction 27 + road_access 4） | 完成 |
| T006 | 油价调价连续变量 | `collect/build_oil_series.py`、`data/exo_series_point.csv` → 库内 612 点（306 窗口 × 2 油品） | 完成 |
| T007 | 内在逻辑与传导路径 + 对照样本 | `analysis/transmission.md` | 完成 |
| T008 | 入库 + 月×省展开视图 + 验收自检 | `collect/load_exo.py`、`collect/verify_exo.py` | 完成 |
| T009 | 系数标定与回测（只读，不接生产） | `outputs/calibrate_exo.py`、`outputs/{event_coefficients,multipliers,insufficient_samples}.csv`、`outputs/README.md`、`outputs/002_exo_event_coefficient_ddl.sql` | 完成 |
| T010 | 外因系数落库 + 三情景接入（旁路，可回滚） | `outputs/p1/`：`load_p1.py`、`build_scenarios.py`、`scenario_forecast_*.csv`、`changelog_*.csv`、`multiplier_snapshot.csv`、`README.md` | 完成 |
| T011 | 分组互斥（overlap_group / policy_tier / is_primary） | `outputs/p1/{overlap_groups.csv,exclusion_meta.json}`、DDL 加列、`build_scenarios.py` 规则化 | 完成 |
| T012 | 油价 → 燃油车（及新能源替代）系数标定 | `outputs/p1/oil/`：`calibrate_oil.py`、`update_oil_coefficient.py`、`oil_coefficients.csv`、`oil_summary.json`、`README.md` §9 | 完成（判定 no，不接生产） |

## 验收标准

1. 每条记录具备：生效起止、适用地区、适用对象（车型范围/动力类型）、幅度或规则、来源 URL、抓取时间、文号（国家部委级必填）。缺项必须写明缺哪层，不允许留空不解释。
2. 状态分档：`verified_official`（原文可读且字段逐项对上）/ `cross_checked`（原文不可达，两源以上交叉一致）/ `pending_verification`（单一非官方源）/ `uncertain`（口径冲突或日期不明）。**状态不确定的单独标注，不猜。**
3. 目标粒度「月 × 省 × 生效区间 × 幅度」：能到省的填充 `exo_policy_region`；到不了省的写 `geo_scope_note` 说明原因并给替代口径（全国统一政策 + 分省适用性规则）。
4. 采集途径穷举并留痕：政府公报/部委官网、地方政府文件库、gov.cn 检索、搜索引擎快照、Wayback、第三方转载交叉验证。失败也要进台账，不静默丢弃。
5. 每类完成后单独报进度（条数、时间覆盖、省份覆盖、还缺什么）。
6. 只读核对：`external_data.policy_event*` 三表行数不变（开工时 3/9/0，2026-11-23 已从 public 迁至 external_data）。

## 执行记录

- 2026-11-19 立项与只读探测：`external_data` 当前账号 `user_insight_loader` 的 USAGE/CREATE 均为 true（CHRONOS-007 T011 的权限阻塞已解除）；旧 anysearch 表已改名为 `external_data.policy_event_legacy_anysearch`；`public.policy_event`/`public.policy_event_coefficient`/`public.policy_event_feed` 分别为 3/9/0 行，本任务不写这三张表。
- 2026-11-19 gov.cn 检索接口 `https://sousuo.www.gov.cn/search-gov/data` 实测可用（返回 `pcode` 文号 + `pubtimeStr` 发布日期 + `url`），选作主检索通道。
- 2026-11-20 类3 完成：31 条（北京5、上海7、广州4、深圳3、杭州3、天津3、海南2、贵阳2、国家2），31/31 原文 HTTP 200；贵阳 2019 取消限购为唯一「反向」样本。
- 2026-11-20 油价序列 T006 完成：发改委「新闻发布」栏目 `xwdt/xwfb/index[_N].html` 翻页至 2017-12（第 40 页 404，栏目上限），共 227 条成品油公告 → 225 个去重窗口；2017-12 以前该栏目无归档，退东方财富 `RPTA_WEB_YJ_BD`（332 行，含每次调整后最高零售价）。两者按生效日对齐：169 个窗口金额一致（verified_official），2 个冲突（2018-05-12 增值税口径差、2019-04-13 二手涨跌符号异常，标 uncertain 并保留一手值），93 个仅二手（cross_checked）。序列 2013-03-27 ~ 2026-11-13，612 点；含 40 个搁浅窗口（幅度 0）与 5 个临时调控（应调≠实调，note 记应调）。
- 2026-11-20 验收自检 `collect/verify_exo.py` 全项通过：measure 94 条（purchase_tax 9 / subsidy 8 / trade_in 46 / restriction 27 / road_access 4），值 256 条（247 verified + 9 derived，0 pending），证据 318 条全 HTTP 200，月×省视图 21477 行覆盖 31 省，`public.policy_event*` 仍为 3/9/0。
- 2026-11-23 系数标定 T009 完成（只读，不接生产、不改路由、未写库）：① 报废补贴翻倍（2024-07-25）总量 +19.4%（CI +9.6%~+30.1%）、NEV +18.0%、燃油 +13.6%，**唯一可用系数**；② 2026-01 购置税减半在边界月 NEV 相对总量 -18.9%（CI -33.0%~-1.9%），扣掉末班车透支后净效应约 -9%，2 月起测不到持续性；③ 2025-12 末班车 +10.1%（CI -0.1%~+21.2%），换 2019-2024 基线后点估计归零，判不可用；④ 2025H2 省级置换降档/暂停 staggered DiD 总量 -4.1%（CI -8.3%~+0.4%），事件研究 leads 在 -35pp~+63pp 间跳动、平行趋势不成立，判不可用。发现两条硬约束：31 省 2025 置换细则生效月几乎全为 2025-01-01（无省间错时，无法按「生效月」做 DiD）；2026 年燃油序列自 3 月起同比稳定 -40%，疑口径变化，凡以 ICE 为对照的系数只作参考。落库 DDL 已给未执行。
- 2026-11-23 T010 P1 落库与三情景接入完成（旁路，可回滚，不改生产默认行为）：`002_exo_event_coefficient_ddl.sql` 已在 `external_data` 执行，建 `exo_event_coefficient`（14 行）与 `exo_event_multiplier`（59 行），version=`p1-2026-11-23`。真标定 13 行（报废翻倍 2024-08..11 三 scope × 4 月 = 12 行 + 减半 2026-01 边界月 1 行），派生 44 行（减半前瞻 2026-11..2027-12 十四个月 × 三 scope），blocked 2 行（末班车、省级降档，数值全 NULL），未标定 4 条事件写 NULL + `usable='unset'`，**没有任何 1.0 占位**。三情景接入沿用「事件→生效区间→乘数」，scope 区分总量类与新能源结构类，NEV 乘数打到 bev/phev 后重算 total；防重复计算规则：同 (event,month) 有分量级行时丢弃派生的 total 行（否则 −16.9% 双打）。结果（2027 年 1-10 月合计 p50）：base NEV −11.00%/总量 −6.55%，bull 0%，bear NEV −20.00%/总量 −11.91%。受保护表 3/9/0 前后一致（现位于 `external_data`，`public` 下已无）。发现：生产 `events.csv` 7 行 `evidence_url` 全空，`adjust.py` 默认跳过，故现有 `forecast_*.csv` 是零事件修正基线，本次接入不重复；但其中 `nev_tax_half_2026_27`（0.99/1.00/0.97）与 P1 的 0.89 冲突，若补 `evidence_url` 会双打，已写入口径说明。
- 2026-11-23 T011 分组互斥完成（只加结构，不改数字）：两张表各加 `overlap_group / policy_tier / is_primary / overlap_note` 四列（`add column if not exists`，连跑两次验证可重复执行；表主即 `user_insight_loader`，ALTER 不需新授权，未建到别的 schema）。14 条系数归 7 组，逐行归组理由写进 `overlap_note` 并导出 `overlap_groups.csv`。规则两条写进 `build_scenarios.py`：R1 政策层级（同组+同月/窗口重叠+口径重叠，mandatory>subsidy>guidance>market）；R2 分量优先（total 是分量加总，同月有分量时让位，防 NEV 被 0.89×0.9342 双打）。口径重叠定义为受影响动力分量集合有交集。实跑分类：系数层 生效3/被互斥2/被跳过9，乘数层 生效12/被互斥12/被跳过35，全部写入 `exclusion_meta.json`。三情景产物 SHA256 与加分组前逐字节一致（base −11.00%、bull 0、bear −20.00%），差别只在留痕：原先静默过滤，现在每条被压掉的都记录压制者与依据。
- 已知缺口：①2013-03~2017-12 油价一手公告栏目不可达，仅二手；②国家部委级的 10 条以「检索解析 URL」入库的 measure，`source_url` 由 primary 证据回填（已在 load_exo 内实现）；③类2 省级资金月度执行进度未纳入；④底表无价格带维度，购置税减半的「上限 1.5 万」无法做高价段/低价段三重差分。
- 2026-11-23 T012 油价系数标定完成：判定 **`no`**（不接生产、不生成乘数、三情景产物未动）。数据：NDRC gasoline 306 窗口（2013-03..2026-11，40 搁浅 / 5 临时调控）+ FRED 布伦特日频（1987-05..2026-11-17）+ `retail_monthly.csv`；主样本 2013-04..2025-11（N=152），止于 2025-11 避开末班车、减半与 2026-03 起 ICE 断点。① 事件研究：阈值 350 元/吨（非零月度净调价 75 分位，≈0.25 元/升），12 个事件（间隔≥7 月）、70 个窗口月，累计 **+0.15pp**，CI [−4.43,+4.73]，leads p=0.61；逐月 −0.65/−1.24/+0.53/+1.50。② IV：布伦特 t/t−1 变动，一阶段 **F=68.6**（非弱工具），份额 −1.00pp/千元吨，CI [−2.72,+0.72]，p=0.26；销量 −0.181 log pt，p=0.08。③ 水平效应：12 月移动均值 0–6 月滞后，−0.079pp/1% 油价，CI [−0.254,+0.095]，N=135。④ 广东案例（2020-08..2026-02，n=66）滞后 0–3 月全不显著，不外推。触发事前判据 **F3（符号为正）+ F4（CI 覆盖 0 且过宽）**，F1/F2 未触发。入库：同 version（`p1-2026-11-23`）、同 `grp_oil_continuous`/`market`，把 1 行 `not_calibrated` 占位替换为 6 行（3 方法 × 份额/销量，`scope='ice'`，全部 `usable='no'`），系数表 14→19，乘数表 59→59，油价乘数 0；受保护表 3/9/0 不变。三情景产物 SHA256 未变（未重跑）。
- 2026-11-26 系数唯一真值源硬门落地（路线图 #3，三改一不改）：① 预测侧读系数统一先过 `events/coefficient_source.py`：`version == active_version`（`config/coefficient_source.json`）且 `usable ∈ (yes,conditional)`，跳过行写 `data/events.gate.json` 与 `exclusion_meta.json.gate`（表名 / 行 id / 原因）；接入点为 `events/adjust.py:load_events` 与 `build_scenarios.py` 读表处，分组互斥 R1/R2 一行未改。② `events/export_events.py` 从 `external_data.exo_event_multiplier` 导出 `data/events.csv`，首行「自动生成，勿手改」，手改会被下次导出整表覆盖；`evidence_url` 一律留空（是否纳入生产仍由政策评审决定，属路线图 #4，本次不接）。③ 老表 `policy_event_coefficient` 系数列标记弃用、`policy_event_feed` 读路径删除（`001` 已改、新增 `002_deprecate_policy_event_coefficient.sql`）；**002 已由用户于 2026-11-26 在 postgres 下执行**（表注释 DEPRECATED、feed 已删、fact 已建，行数 3/9/19）。验收：注入 version 不符 / `usable=no` 各一行 → 均被跳过且 meta 留痕；三情景 SHA256 逐字节不变（生产 `55155235…` 三份一致，P1 `3CFD…`/`4167…`/`3243…`）；events.csv 手改后被重导出覆盖。离线导出回落 `multiplier_snapshot.csv`（单版本，缺 version 列时按 active_version 补齐）。
- 2026-11-26 库恢复后真库回归（全过）：`exo_event_multiplier` 59 行；`export_events.py --source db` 59 行，与快照导出**逐字节一致**（45 conditional / 12 yes / 2 no，同为 `53C8708B…`，导出已加固定排序）；`build_scenarios.py` 真库模式三情景 SHA 仍 `3CFD…/4167…/3243…`（系数层 生效3/被互斥2/硬门拦截14，乘数层 进入12/被互斥12/被跳过33）；真库注入 version 不符 + `usable=no` 各一行（multiplier_id 178/179），导出 61 行、生产预测两条均被跳过且 `data/events.gate.json` 留痕，生产三情景 SHA 仍 `55155235…`，删除后 61→59、无残留；`verify_exo.py` 全部通过（受保护 `policy_event` 3 / `policy_event_coefficient` 9 / `policy_event_fact` 3）；运行时代码无 `policy_event_feed` 引用（仅 2 处注释）。P1 快照已按真库重写：`multiplier_snapshot.csv` 59×16、`coefficient_snapshot.csv` 19×11（新增 version 列）。

- 2026-11-26 执行方决策（关闭待议；原话未留档）：外因 2 条——报废翻倍 +19.4%（2024-08..11）、2026-01 购置税减半 −11%（边界月）——**不进 base**，维持零事件修正基线。系数仍保留在 `exo_event_multiplier`（usable=conditional），硬门放行，但 `events.csv` 的 `evidence_url` 保持留空、`adjust.py` 不消费。此条自即日关闭，不再列为待议项；如需启用须另行决策并重跑三情景。
