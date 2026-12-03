# 政策事件库：结构与口径（CHRONOS-007 T010）

只做结构与口径，不含采集实现。

## 1. 为什么换库

- 旧 `external_data.policy_event`（anysearch 来源，12 列、104 行）字段不足以支撑评审。
- `policycrawlerdb` 非用户维护，弃用。
- **2026-11-19 执行方设定口径：外因相关对象统一放 `external_data`，不再新开 schema（理由：旧表已在该 schema，避免再开新 schema 扩大权限面）。** 原 `forecast` 方案作废。
- 现状：三件对象仍在 `public`，等待迁移到 `external_data`：
  - `policy_event`（事件主表）
  - `policy_event_coefficient`（情景系数，一个事件 × base/bull/bear）
  - `policy_event_feed`（视图，列名与 `forecast-engine/data/events.csv` 对齐）
- 迁移阻塞点：`external_data.policy_event` 已被旧 anysearch 表占用（104 行，owner=postgres），
  `user_insight_loader` 无 owner 权限改名/删除。需超级用户先执行
  `ALTER TABLE external_data.policy_event RENAME TO policy_event_legacy_anysearch;`
  后重跑 `collect/sql/010_migrate_public_to_external_data.sql`（事务内核对，失败整体回滚）。

DDL 可重复执行，已建表并载入 3 条样例（3 事件 / 9 系数）；`feed` 当前 0 行——样例全部未评审、未纳入预测，这是预期结果。

## 2. 分级必填（由 CHECK 约束强制，不靠口头约定）

| 等级 | 来源 | 文号 | 发布主体 | 原文链接 |
|---|---|---|---|---|
| L1 | 国家部委 | **必填** | 必填 | 必填 |
| L2 | 省市地方 | 有则填，无则空 | **必填** | **必填** |
| L3 | 行业协会／官媒 | 不要求 | **必填** | **必填** |
| L4 | 企业公告 | 不要求 | **必填** | **必填** |

共性必填（所有等级）：`issuer`、`publish_date`、`url`（必须 http/https）、`tier`、`geo_level`、`powertrain_scope`、`direction`、`included_in_forecast`。

强制规则（已在库中实测拦截 7 类非法行）：
- L1 无文号 → 拒绝
- `effective_end < effective_start` → 拒绝
- `geo_level='national'` 却带 `geo_codes`（或省市不带）→ 拒绝
- `vehicle_limited=true` 但没写 `vehicle_note` → 拒绝
- `review_status='reviewed'` 但缺 `reviewed_by`/`reviewed_at` → 拒绝
- 系数为空却标 `strength_status='assumed'` → 拒绝
- 无结束月却标 `end_rule='explicit_date'` → 拒绝

允许「未明确」，但必须标注：
- 生效起止：`effective_start` 可空，但 `start_rule` 必须为 `from_publish`（发布之日起实施）；`effective_end` 可空，`end_rule='open_ended'`；由原文派生而非原文直述的窗口，`start_rule/end_rule='derived'`。
- 影响强度：`multiplier` 可空，但必须 `strength_status='unset'`；有依据才填 `assumed`（假设）或 `estimated`（测算），并在 `basis` 写清依据。

## 3. 覆盖范围字段

- 地域：`geo_level` ∈ national/province/city；`geo_codes` 为行政区划编码数组（全国必须为空）。
- 动力：`powertrain_scope` ∈ all / nev / bev / phev / hev / ice（对应 不限／新能源／纯电／插混含增程／常规混动／燃油）。
- 车型：`vehicle_limited` + `vehicle_note`（限定车型必须说明限哪些）。
- 方向：`direction` ∈ positive / negative / neutral / mixed。
- 是否纳入：`included_in_forecast` 默认 false，评审通过且要进预测时才置 true。

## 4. 采集范围（收紧，防越做越大）

**采**（必须能改变乘用车销量或动力结构，且能指到某个分量/总量口径）：
1. 购置税、补贴、以旧换新、报废更新等购买成本类；
2. 牌照、限行、路权、充电/停车等使用条件类；
3. 双积分、油耗/排放/智驾等国标（影响供给结构）；
4. 车企官方公告中的价格调整、权益变化、新车型上市（且影响动力结构）；
5. 协会/官媒发布的权威口径或明确年度目标。

**不采**：
1. 销量、上牌、库存等数据发布（属数据线，不是事件）；
2. 行业展望、研报、会议、人事；
3. 商用车为主、零部件为主、出口为主的政策；
4. 无官方原文的传闻与媒体转述；
5. 与乘用车无关的宏观政策。

量级预期：每周增量个位数到十几条。若某周明显超过，优先怀疑边界被放宽，而不是数据变多。

## 5. 三条样例（已入库，均未评审）

| event_id | 等级 | 方向 | 生效窗口 | 作用分量 | 来源状态 |
|---|---|---|---|---|---|
| nev_tax_half_2026_27 | L1（公告2023年第10号） | negative | 2026-01-01~2027-12-31（原文） | nev | official_text |
| tax_last_train_2027h2 | L1（同一公告派生） | positive | 2027-07-01~2027-12-31（派生） | nev | official_derived |
| tradein_2027 | L1（商办消费函2025年第467号，2027 未发布） | positive | 2027-01-01~2027-12-31（派生） | all | scenario_assumption |

对应系数：`0.99/1.00/0.97`、`1.04/1.06/1.03`、`1.015/1.02/1.005`（base/bull/bear），全部 `assumed` 并写了依据。

## 6. 怎么接到预测（生效月 → 乘在哪一层）

现状（`events/adjust.py`）：系数只乘在 `bev/phev/hev/ice` 四个分量上，`total` 随后按分量加总重算，恒等式始终成立。

因此本库把作用层固定为**动力分量**（`coefficient.layer` 只允许 `powertrain`），由 `powertrain_scope` 决定效果落点：

- **新能源结构类**（购置税、绿牌、双积分）→ `scope='nev'`：只乘纯电与插混，总量不变、结构变化；
- **总量类**（以旧换新、整体降价）→ `scope='all'`：四类同乘同一系数，因 `total=Σ分量`，等价于总量同比例变动，且不破坏恒等式；
- 单一动力政策 → `bev/phev/hev/ice`。

**不设 `layer='total'`**：引擎没有总量层入口，硬加会和恒等式冲突。任何"看起来只影响总量"的政策，都翻译成 `scope='all'`。

生效月口径：`effective_start` 所在月生效，`effective_end` 所在月仍生效，次月失效（与 `adjust.py` 的 `date_start <= ym <= date_end` 闭区间一致）；无结束月输出 `9999-12`。

`policy_event_feed` 只输出：已评审 + 已纳入 + 有生效月 + 三档系数齐全。缺系数的事件不会出现，因此不存在"空值被当成 1.0"的静默路径。

## 7. 权限与执行

- **守则（长期适用）**：缺少 DDL 权限时，先出授权语句交用户执行，不得自行降级到有权限的 schema 绕开。
- 2026-11-19 用户已授予 `external_data` 的 USAGE/CREATE 及表读写；迁移仍受旧 anysearch 表 owner 限制（见第 1 节）。
- 授权脚本：`collect/sql/000_authorize_external_data.sql`；迁移：`collect/sql/010_migrate_public_to_external_data.sql`；
  采集表：`collect/sql/020_policy_collect.sql`（均只碰 `external_data`）。
- 迁移前 `user_insight_loader` 可继续以 CSV 模式跑采集（`--database off`），不阻塞数据产出。

## 8. 下一步（等用户点头再做）

1. 用户在库侧处理旧 anysearch 表后执行 010/020，`external_data` 成为唯一对象位置；
2. 评审导入事件（补 `reviewed_by/at`、按需 `included_in_forecast=true`），确认 `feed` 出现行；
3. 用 feed 跑一次有/无外因对照（沿用 CHRONOS-007 T009 的严格模式），再决定是否进 base。

## 9. 采集流水线与实测（T011，2026-11-19）

- 一条命令：`python policy/collect/policy_collect.py --since 7d`（周度增量）；
  `--backfill 2022-01-01`（历史回溯）；`--database auto|off`。产物在 `policy/outputs/weekly/<run_id>/`。
- 白名单 12 条：启用 4 条（中国政府网部门文件检索 + 京/沪/粤政务公开），禁用 8 条均写明原因（JS 渲染、403/404、无发布日期、无稳定栏目）。
- 实测（2026-11-19）：
  - 最近 7 天：抓取 27 条候选，通过过滤 **0 条**；
  - 最近 1 个月：通过过滤 **0 条**；
  - 2022-01-01~2026-11-19 全回溯：抓取 1,206 条，通过过滤 **39 条**（ready 20 / pending 19），
    折合 **0.67 条/月、8.1 条/年**，58 个月中 **29 个月 0 条**。
  - 结论：**「每周个位数到十几条」在本白名单下不成立**。原因不是过滤太松，而是来源覆盖不足：
    8/12 来源不可用；L2 只能看到当前列表、无历史归档；L1 仅按标题检索，正文提及未计入。
- 去重：`url_key = sha1(规范化 URL)` 唯一；有文号时 `doc_key = sha1(规范化文号)` 二次去重，
  同文号不同标题只标记待人工、不合并。文号/链接查不到留空并标 `pending`，不编造。
- 失败台账：`state/failures.csv`（来源/阶段/错误）与每次运行 `summary.json`，不静默丢弃。
- 评估：`python policy/collect/evaluate_density.py`，结论见 `policy/outputs/evaluation/EVALUATION.md`。
