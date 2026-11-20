# CHRONOS-009：外因第一批三类数据（购置税/补贴、以旧换新、限购路权 + 油价序列）

状态：进行中（2026-11-19 立项）。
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

## 验收标准

1. 每条记录具备：生效起止、适用地区、适用对象（车型范围/动力类型）、幅度或规则、来源 URL、抓取时间、文号（国家部委级必填）。缺项必须写明缺哪层，不允许留空不解释。
2. 状态分档：`verified_official`（原文可读且字段逐项对上）/ `cross_checked`（原文不可达，两源以上交叉一致）/ `pending_verification`（单一非官方源）/ `uncertain`（口径冲突或日期不明）。**状态不确定的单独标注，不猜。**
3. 目标粒度「月 × 省 × 生效区间 × 幅度」：能到省的填充 `exo_policy_region`；到不了省的写 `geo_scope_note` 说明原因并给替代口径（全国统一政策 + 分省适用性规则）。
4. 采集途径穷举并留痕：政府公报/部委官网、地方政府文件库、gov.cn 检索、搜索引擎快照、Wayback、第三方转载交叉验证。失败也要进台账，不静默丢弃。
5. 每类完成后单独报进度（条数、时间覆盖、省份覆盖、还缺什么）。
6. 只读核对：`public.policy_event*` 三表行数不变（开工时 3/9/0）。

## 执行记录

- 2026-11-19 立项与只读探测：`external_data` 当前账号 `user_insight_loader` 的 USAGE/CREATE 均为 true（CHRONOS-007 T011 的权限阻塞已解除）；旧 anysearch 表已改名为 `external_data.policy_event_legacy_anysearch`；`public.policy_event`/`public.policy_event_coefficient`/`public.policy_event_feed` 分别为 3/9/0 行，本任务不写这三张表。
- 2026-11-19 gov.cn 检索接口 `https://sousuo.www.gov.cn/search-gov/data` 实测可用（返回 `pcode` 文号 + `pubtimeStr` 发布日期 + `url`），选作主检索通道。
- 2026-11-20 类3 完成：31 条（北京5、上海7、广州4、深圳3、杭州3、天津3、海南2、贵阳2、国家2），31/31 原文 HTTP 200；贵阳 2019 取消限购为唯一「反向」样本。
- 2026-11-20 油价序列 T006 完成：发改委「新闻发布」栏目 `xwdt/xwfb/index[_N].html` 翻页至 2017-12（第 40 页 404，栏目上限），共 227 条成品油公告 → 225 个去重窗口；2017-12 以前该栏目无归档，退东方财富 `RPTA_WEB_YJ_BD`（332 行，含每次调整后最高零售价）。两者按生效日对齐：169 个窗口金额一致（verified_official），2 个冲突（2018-05-12 增值税口径差、2019-04-13 二手涨跌符号异常，标 uncertain 并保留一手值），93 个仅二手（cross_checked）。序列 2013-03-27 ~ 2026-11-13，612 点；含 40 个搁浅窗口（幅度 0）与 5 个临时调控（应调≠实调，note 记应调）。
- 2026-11-20 验收自检 `collect/verify_exo.py` 全项通过：measure 94 条（purchase_tax 9 / subsidy 8 / trade_in 46 / restriction 27 / road_access 4），值 256 条（247 verified + 9 derived，0 pending），证据 318 条全 HTTP 200，月×省视图 21477 行覆盖 31 省，`public.policy_event*` 仍为 3/9/0。
- 已知缺口：①2013-03~2017-12 油价一手公告栏目不可达，仅二手；②国家部委级的 10 条以「检索解析 URL」入库的 measure，`source_url` 由 primary 证据回填（已在 load_exo 内实现）；③类2 省级资金月度执行进度未纳入。
