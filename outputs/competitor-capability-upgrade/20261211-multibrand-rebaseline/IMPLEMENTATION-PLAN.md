# 多品牌竞品对标专题 · 实施方案

> 版本：v1.0　｜　日期：2026-12-11
> 对应需求：[REQUIREMENTS.md](REQUIREMENTS.md)
> 边界：本任务只出方案；不改代码、不跑取证、不写库。
> 总体原则：**先样例跑通，再逐项换真源**；任何阶段不靠“整轮重跑”解决问题。

## 1. 目标与范围

把四车（Ray7、银河TT、长安启源A06、日产N7）在“可判定维度”上的对标做成一条**可复现链路**：

```
契约冻结 → 样例快照 → 离线全链路跑通及验收 → 逐项替换真实源（每步 validate）
        → 领先矩阵与归因 → Markdown 主文 → 同源 HTML → 验收归档
```

**In scope**：4 车、现有 32 维去重后的维度、价格三列、七段报告、同源 HTML、契约表。
**Out of scope**：新采集管线、第四价格源、品牌池扩展、整轮 DAG 重跑、PPTX、validate 代码改动。

## 2. 阶段总览

| 阶段 | 目标 | 主要交付物 | 硬门禁 | 成本（§8） |
|---|---|---|---|---|
| P1 | 契约冻结 + 样例跑通 | `CONTRACTS.md`、`fixtures/*`、样例 `report.md/html`、`stage-validation.json` | 样例 validate 全绿 + 六条“跑通”判据 | ¥0.5–1.9 |
| P2 | 真实源逐项替换（3 波） | 逐波矩阵、diff 清单、validate 记录 | 每波 validate 全绿 + 结论翻转需签认 | ¥0.9–2.5 |
| P3 | 领先矩阵与归因 | `lead-matrix.json`、`attribution.json` | 每条判定可下钻到 receipt | ¥0.2–0.6 |
| P4 | 同源交付与验收 | `REPORT.md/html`、`manifest.json`、AC 清单 | MD/HTML 数字集合 0 差异 + AC 全过 | ¥0 |

## 3. P1：契约冻结 + 样例数据跑通

### 3.1 P1.0 契约与去重（不取数）

| 交付物 | 内容 | 验收 |
|---|---|---|
| `CONTRACTS.md` | 需求文档 §6 契约表的机器可读版（YAML/JSON）：单元、字段、来源、必填、缺失行为、输出标识 | 14 个单元全覆盖；字段名与矩阵/表一致 |
| `dimension-map.json` | 32 维 → 唯一维度 id 的去重映射（至少处理 4 组重复：CLTC续航/CLTC纯电续航、电耗/百公里电耗、悬架形式/前后悬架、智能座舱/座舱芯片+车机系统） | 一概念一 id；保留原维度名与取舍理由 |
| `thresholds.json` | 5% 差异门槛、5–15%/>15% 档位、价格带 14.99–15.38 万、n<30 只给区间 | 与需求 §3、§5 一致 |

### 3.2 P1.1 固化样例快照（只读复制，不重新取证）

| 文件 | 来源 | 要求 |
|---|---|---|
| `fixtures/matrix-20261210.json` | `runtime/skill-runs/skill-20261210-090629-a78db1ae/outputs/benchmark-matrix.json`（cells=158/evidence=1163） | 字节复制；记录源 SHA256 与 run_id；只读 |
| `fixtures/price-20261211.json` | [l0-sample.md](../20261210-multibrand/l0-sample.md) §2.2–2.5（由 `sample-data.json` 渲染）+ [PRICE-RECLASSIFICATION.md](../20261210-multibrand/PRICE-RECLASSIFICATION.md) §二 | 每车每列：n、中位、P25/P75、时间窗、城市数、来源表名；落地价单列 `estimate` 三档；三列分列、不合并 |
| `fixtures/cells-expected.json` | 由 P1.0 映射对样例矩阵计算 | 三档标签、领先矩阵、归因标签的“金样”，供回归比对 |
| `fixtures/known-good.json` | 当前已确认的 P0 值（尺寸、电池、整备质量、雷达、仪表屏、语音、悬架、续航、电耗） | 作为“换真源后不得变化”的锚 |

> 说明：样例价格来自 l0 与重分类文档，不保证与库内当前值一致（二者已出现分叉）；样例只用于验证链路，真实值在 P2 Wave 2 以库为准替换，并列出差异。

### 3.3 P1.2 样例离线跑通

跑法：`--fixture fixtures/` 模式，只读文件；**0 次 DB、0 次联网、0 次取证模型调用**。链路必须完整经过：映射 → 价格标准化 → 矩阵组装 → 报告装配 → validate → HTML 渲染。

“跑通”六条判据（全部满足才算过）：

1. **离线**：运行日志中 DB/搜索工具调用计数为 0。
2. **门禁**：`stage-validation.json` 的 `report_passed=true`、`report_problems=[]`、`matrix_issues=[]`。
3. **四问有答案**：Q1 有三档清单；Q2 有领先矩阵；Q3 有归因标签（含“待核”）；Q4 有 3–5 条建议。每条带 receipt 或明确的“证据不足”。
4. **降级字段全覆盖**：样例中至少各命中 1 次 `missing_reason`、`source_tier=missing`、`downgraded/downgrade_reason`、`p0_eligible=false`、`confidence=C`、`estimate` 保留位、`unclassified/skipped`、`first_month/sample_small`，且都能被 `CONTRACTS.md` 解释。
5. **确定性**：同一 fixture 连跑两次，矩阵与报告 SHA256 相同（时间戳字段列入排除清单）。
6. **同源**：样例 MD 与 HTML 数字集合比对 0 差异。

未过的处理：只修 fixture/契约，不修 validate 阈值；修完重跑六条，不允许“跳过第 5/6 条先上线”。

## 4. P2：真实源逐项替换

顺序原则：**对必答问题影响大的先换**；每换一波跑一次 assemble+validate，并出逐格 diff。

| 波次 | 替换内容 | 影响 | 真实来源 | 缺失降级 | 验收 |
|---|---|---|---|---|---|
| Wave 1 | 产品参数：指导价、尺寸、电池、整备质量、雷达、仪表屏、语音、悬架、续航、电耗 | Q1/Q2/Q3 产品侧 | `miit.ods_pz_detail_info`、`miit.ods_pz_base_info`、`miit.autohome_newcar_specs` | na + `missing_reason`；不中断 | validate 全绿；`known-good.json` 值不得变化，变化需逐条说明 |
| Wave 2 | 价格三列：懂车帝、汽车之家、16888、政策监测/权益台账 | Q3 价格侧、Q4 | `public.dongchedi_koubei`、`public.autohome_koubei`、`vectordb.public.terminal_price_4d_landing`（146，loader 只读）、`policy_monitor.*` | 空列 + 固定原因；不中断 | validate 全绿；三列不合并断言通过；Ray7 仍为 n=0 时结论不得翻转成“价格劣势” |
| Wave 3 | 车机系统/HUD 缺失格（P2） | Q2 弱 | `tools/search_layer.py` 三层梯子 | P2 单源 + `source_attempts`；预算耗尽即停 | validate 全绿；无 P2 冒充 P0；新增格均有降级证明 |

**替换顺序理由**：Wave 1 是 4/4 P0 且直接决定“产品差距”成立与否；Wave 2 决定“价格差距”，但 Ray7 必然待核，优先级次于产品；Wave 3 只影响两个弱维度，放最后。

**每波 diff 清单要求**：新增/变更/删除格逐条列 `model/dimension/旧值/新值/旧 status/新 status/receipt`；若导致任一结论翻转，必须单列“翻转说明”，由需求方确认后才进报告。

**明确不换的**：月销量保留样例或标“不可比”（首月 2 辆 + 2026-06 口径断点，不服务四问）；口碑/政策不进本轮。

## 5. P3：领先矩阵与归因

| 步骤 | 输入 | 规则 | 输出 |
|---|---|---|---|
| 1 可比判定 | 去重后维度 + 证据等级 | 需求 §3.2 四条 | `comparability.json`（可比/待核/不可比 + 理由） |
| 2 单竞品判定 | 同价位带款型值 | 需求 §3.3（方向、5% 门槛、档位） | `lead-matrix.json`（维度 × 竞品：领先/持平/落后/不可判） |
| 3 维度总判定 | 单竞品矩阵 | ≥2 领先且无落后 = 领先；≥2 落后且无领先 = 落后；其余混合 | 同上，加 `verdict` |
| 4 归因 | 落后维度 + 同列价格差 | 需求 §3.4 五标签 | `attribution.json`（产品/价格/双差/无差/待核） |
| 5 决策建议 | 归因 + 可行动性 | 需求 §3.5 | `recommendations.json`（动作、依据维度、receipt、置信度、前提） |

验收：任一判定都能追到格与 receipt；`待核` 必须写明“缺哪一列/缺多少样本”；不出现“综合得分”。

## 6. P4：同源交付与验收

1. 由同一矩阵生成 `REPORT.md`（七段骨架，四问作“分维度判读”二级小节）。
2. 由同一报告与矩阵渲染 `REPORT.html`（复用现有样式）。
3. 数字集合比对：抽取 MD/HTML 中全部数值与单位，逐项比对，0 差异才可交付。
4. 写 `manifest.json`：matrix/report/html 三个 SHA256、fixture 版本、契约版本、成本台账、AC 勾选。
5. 同步 `forecast-engine/share-files/TASKS.md` 对应任务行（任务状态与产物路径）。

## 7. 依赖与顺序

| # | 依赖 | 是否阻塞 | 拿不到怎么办 |
|---|---|---|---|
| 1 | 矩阵快照文件（现有） | 阻塞 P1 | 文件缺失则 P1 不启动；不得用旧 run 记忆重造 |
| 2 | `.env.new-car` 只读账号（miit、口碑、政策） | 阻塞 Wave 1/2 | 缺权限先申请；不得降级到有权限 schema 建表 |
| 3 | 146 `user_insight_loader` 只读账号 | 不阻塞 | 拿不到则 editor 列留空并标“不可比”；不申请 DBA 改权限（`vectordb` 无 SELECT 已核实） |
| 4 | `tools/search_layer.py` 可用 key 与额度 | 不阻塞 Wave 3 | 额度不足则跳过 Wave 3，相关格保持 na，写缺口 |
| 5 | 现有报告渲染器与七段门禁 | 阻塞 P4 | 不得改门禁；改为二级小节映射 |
| 6 | 预算守卫 | 不阻塞 | 按实测 token 记账；预留与实际分开记（见 §9 风险 5） |

执行顺序：P1.0 → P1.1 → P1.2 → Wave 1 → Wave 2 → Wave 3 → P3 → P4。任何一步未过门禁，不进入下一步。

## 8. 成本估算

口径：¥25/M token；实测 65,088 token / 24 指标格 ≈ **2,712 token/格、¥0.068/格**（[README §四](../20261210-multibrand/README.md)、`outputs/decisions/monitor-2026-12-10.md:465`）。DB/SQL 替换不产生模型 token；只有取证与写报告产生。

| 阶段 | 模型调用 | token | 费用 | 推导 |
|---|---|---|---|---|
| P1 样例 | 报告 3–5 次；修 2–3 轮 | 9k–25k ×2–3 | **¥0.5–1.9** | README L0 档 ¥0.23–0.63/轮 |
| P2 Wave 1 | 0（确定性 SQL） | ~0 | **¥0** | 只读查询 + 矩阵写入 |
| P2 Wave 2 | 0（确定性 SQL） | ~0 | **¥0** | 同上；16888 只读 |
| P2 Wave 3 | 8 格上限，15–30 次取证 | 25k–50k | **¥0.6–1.3** | README L1 档；单格 3 层 ×2,712 token 上界 |
| P2 报告重生成 | 3 波各 3–5 次 | 27k–75k | **¥0.7–1.9** | 每波一次装配 |
| P3 归因 | 报告 3–5 次 | 9k–25k | **¥0.2–0.6** | 规则计算不计模型 |
| P4 HTML | 0 | 0 | **¥0** | 确定性渲染 |
| **合计** | — | — | **¥2.0–5.7（目标 ≤¥5）** | 不含整轮重跑 |

对照与边界：

- **整轮重跑**实测 ¥22.8–33.7/次（[01-cost-attribution.md](../20261210-stage-isolation/01-cost-attribution.md) §1），本方案通过“只换增量”避免。
- **158 格全量模型重算** = 158 × 0.068 ≈ **¥10.7**，所以不走“全部重算”。
- **4 个单品牌分开跑再合并** ≈ ¥6.5 + 人工合并（README §四），本方案更低且口径统一。
- 成本台账只记本地实测；DAG 70–90 次调用未记账，若某波被迫触发整轮 DAG，按 ¥23–34 单次重新审批。

## 9. 风险与回滚

| # | 风险 | 触发 | 处理 | 回滚 |
|---|---|---|---|---|
| 1 | 维度重复/口径漂移导致错误“领先” | 未去重就出 Q1/Q2 | P1.0 强制映射；P1.2 判据 3/6 | 回到上一版 `dimension-map.json` 与 fixture |
| 2 | MD/HTML 分叉（已发生） | 两文件数字不一致 | 单一生成器 + 数字集合比对；不一致阻断交付 | 保留上一版 HTML，重新生成，不手改 |
| 3 | Ray7 无成交样本 | Q3 价格侧无法完成 | 归因标“待核”，决策默认“维持 + 补样本条件” | 若后续补样本，只重跑 Wave 2，不重跑全链 |
| 4 | 16888 权限或车系前缀误配 | editor 列失真 | 只认精确车系 + loader 只读；排除规则落盘 | editor 列置空并标“不可比” |
| 5 | 预算守卫按预留判超额 | 预留 133,708+22,123 > 150,000，实际 65,088（`monitor-2026-12-10.md:486`） | 每阶段按实测记账；预留不超过实测 1.5×；人工放行留痕 | 保留已产出的中间件，下阶段改用实测预算 |
| 6 | DAG 整轮超时/方差 | 720s 打满（MKT-001 记录） | 不重跑整轮；只定向补格 | 恢复快照，不改已确认格 |
| 7 | 七段骨架与专题章节冲突 | 报告门禁失败 | 四问映射为二级小节，不改门禁 | 回退到上一版报告分章稿 |
| 8 | 样例与真实源结论翻转 | Wave 1/2 diff 出现翻转 | 单列“翻转说明”，需求方签认后才进报告 | 保留翻转前后两版矩阵与报告 |

**回滚机制**：所有产物写入独立 run 目录并附 `manifest.json`（fixture 版本、三哈希、成本台账）；全程只读库、无迁移、无写库；回滚 = 把 manifest 指回上一版冻结 fixture 重新生成，历史产物保留不删。

## 10. 验收证据清单

| 证据 | 路径（本次运行目录下） | 用途 |
|---|---|---|
| 契约 | `CONTRACTS.md`、`dimension-map.json`、`thresholds.json` | 证明降级有定义 |
| 样例 | `fixtures/*`、`fixtures/SHA256SUMS` | 证明可复现 |
| 门禁 | `stage-validation.json`（`report_passed`/`report_problems`/`matrix_issues`） | 证明 validate 过 |
| 矩阵 | `outputs/benchmark-matrix.json` + SHA256 | 证明结论来源 |
| 报告 | `outputs/benchmark-report.md`、`outputs/benchmark-report.html` | 交付物 |
| 同源比对 | `md-html-number-diff.json` | 证明 0 差异 |
| 逐波 diff | `wave1-diff.json`、`wave2-diff.json`、`wave3-diff.json` | 证明换源可追溯 |
| 成本 | `cost-ledger.json`（实际 token/费用） | 证明 ≤¥5 |
| 验收 | `acceptance.md`（AC-1…AC-10 勾选） | 收口 |

validate 判定口径（三处一致才算过）：

1. `_validate_stage` 不抛 `SystemExit`（`utils/benchmark_stage_cli.py:873-891`）；
2. `validate_matrix` 返回空列表——它聚合 schema、交付底线、板块覆盖、格、P0 锚、价格档、配置证据、P2 降级、口径、驱动形式、销量标签/可比性、政策、对比层级、同价位对齐、竞品池、竞品建议、格来源、证据门槛、So What 等规则（`utils/benchmark_validation.py:2723-2756`）；
3. 报告门禁 `evaluate_report_draft` 通过：七段齐全非空、结论有证据指针、无占位符、≥1,200 字（`utils/benchmark_report_harness.py:139-178`）。

## 11. 假设与待确认点（方案侧）

| # | 待确认点 | 默认取值 | 依据 | 若不同意会怎么变 |
|---|---|---|---|---|
| 1 | 样例矩阵取哪份 | `skill-20261210-090629-a78db1ae`（158/1163） | 它是 l0 样张的实际数据源（12-11 17:17 修改） | 若换快照：重做 P1.1/P1.2，`known-good.json` 全部重锚 |
| 2 | 样例模式实现方式 | 文件 fixture + 离线开关 | 避免样例阶段产生库/网依赖 | 若坚持直连库：P1 失去“离线可复现”，需加只读快照导出步骤 |
| 3 | 价格样例以谁为准 | 以 `sample-data.json` 为样例、库为真值 | 样例已改单一数据源并加同源门禁，但价格三列仍非矩阵产物 | 若先核库：P1.1 增加一次只读取数，样例与真值同源 |
| 4 | Wave 3 是否做 | 做，但只在预算内 | 只影响车机/HUD 两个弱维度 | 若不做：两维保持 na，Q1 可比数减少，报告写缺口 |
| 5 | 月销量是否替换 | 不替换 | 首月 2 辆 + 口径断点 | 若替换：需先解决口径断点与共同月，否则仍不可比 |
| 6 | 是否改 validate 代码 | 不改 | 本轮只写文档 | 若确需新增“维度去重”门禁：另立代码任务，P1 验收口径同步 |
| 7 | 报告章节 | 七段 + 二级小节 | 现有门禁固定 | 若独立九章：需改 `REPORT_SECTIONS`，属代码变更 |
| 8 | 成本上限 | ¥5 | 任务要求给出成本估算且不整轮重跑 | 若上限更低：砍 Wave 3、复用样例报告，只做 Wave 1/2 |
| 9 | 产物目录 | `outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/` | 与 20261210 并列，便于对照 | 若并入旧目录：与“重定基线”语义冲突，不建议 |
| 10 | 是否同步 TASKS.md | 同步对应任务行 | 项目硬性规则（任务索引同步） | 若本轮不建新任务号：在 MKT-001 行追加“专题重定基线”注记 |
