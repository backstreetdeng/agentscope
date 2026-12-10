# 深度调研执行计划（2026-12-10 压测收口版）

规则：今日内按 P0→P2 顺序连续执行；每步状态 ∈ {已完成/进行中/未开始/未闭环}；验收必须可机器验证（单测数、run_id、行号、产物路径）；用户明确不做：历史回放接口、共享模块抽取（不动这两块代码）。计划由每日 20:00 巡检任务核对。

## P0（用户可感知，必做）

### P0-1 4 源门槛按题型分档（quick_fact 档）
- 状态：进行中（代码+单测完成，同题复跑运行中）
- 目标：单指标快问 intent=quick_fact → ≥2 源且权威结构化源 ≥1；普通 L1/L2 仍 4 源、L3 5 源；不足仍如实披露，不虚构引用。
- 验收标准：单测覆盖「quick_fact 2 源过 / 1 源拦 / 非权威拦 / 普通 L1 3 源拦 / L3 4 源拦」；同题复跑 validation=passed 且报告含分档依据行。
- 证据：[research_report_validation.py:35-71](../../../utils/research_report_validation.py)（quality_profile 分档+权威源判定）；[deep_research_agent.py:24-28](../../../agents/deep_research_agent.py)（intent 枚举+快问指引）；[deep_research_engine.py:162-166](../../../utils/deep_research_engine.py)（parse_plan 白名单）；app.py:1201/1224（intent 注入）；单测 15 项过（tests/test_deep_research_validator.py，新增快问档 6 项）；复跑 run_id 待填。
- 附带：快问档字数门槛 400（>300 硬下限，非无意义）。

### P0-2 写作规则进提示词（结论先行/置信度/假设验证/触发规则/查过未采用）
- 状态：已完成
- 目标：结论先行+置信度列、假设验证表、三情景可检验触发规则、「查过但未采用」来源清单进报告管线。
- 验收标准：提示词含四要素文本；取证概览含「查过但未采用」确定性行；编译+既有单测全过。
- 证据：[deep_research_agent.py:66-76](../../../agents/deep_research_agent.py)（quick_fact 结构+三情景触发规则；结论先行/假设验证表为既有 L68-69 保留）；[deep_research_engine.py:845-851](../../../utils/deep_research_engine.py)（查过未采用）；报告「检索分层」行改为 KB 先行口径（engine:839）。定向单测 42 项过。

### P0-3 并发隔离：三窗口同时发题压测
- 状态：未开始
- 目标：3 个并发 run 同时发题，run 目录/来源/报告互不串。
- 验收标准：3 个 run_id 各自独立、报告内容与各自题面一致、无跨 run 来源污染；证据=3 个 run 目录 trace 对照。
- 前置事实：app.py:619-626 文档串声明「run_id 绑用户+uuid，ContextVar 并发不串」——本项以实跑证实或证伪。

### P0-4 KB 域标签映射
- 状态：未开始
- 目标：KB 引用带业务域标签（市场/技术/口碑/政策），报告来源清单可按域读。
- 验收标准：KB hit 增加 domain 字段，实跑命中带标签；单测覆盖映射函数。
- 边界：门户 /api/search/knowledge 不返回 business_domain，需本地映射（关键词规则）。

## P1（质量增强）

### P1-1 作图：只渲染有真实数据支撑的图表
- 状态：未开始
- 目标：对比矩阵/份额/时间序列三类，数据可回溯到来源编号；无数据不配图。
- 验收标准：报告产出 visual JSON 块且每个 series 能映射到 [cite:N]；生成 PNG/或结构化图表描述；无数据场景 0 图。
- 依赖：P0-1 复跑产物作为数据源样本。

### P1-2 覆盖度→数据边界声明（不做交付拦截）
- 状态：进行中（引擎已有 data_boundary 字段，报告侧待验证）
- 目标：覆盖不足时报告写明确数据边界声明；不新增 needs_repair 触发点。
- 验收标准：低覆盖 run 的报告含「数据边界」声明段落；validation 逻辑无新增拦截项（diff 证明）。
- 证据：research_trace 已有 data_boundary 字段（12-10 smoke run 实证）；待补报告展现验证。

## P2（收口记录，已完成项归档）

### P2-1 检索层序改回用户口径（KB→DB→web）
- 状态：已完成
- 验收标准：同题 KB 调用数>0、DAG 顺序 n4_kb→n3_db→n5_web、skip_ledger 带 executed 字段、厚度门触发必真实调用公网。
- 证据：`temp/20261210-deep-research-e2e/layer_compare_result.json`——同题 node_order=[…n4_kb,n3_db,n5_web…]、kb.calls 0→1、web 复核 3 次调用、两题 skip_ledger executed=true；单测 8 项（tests/test_research_layer_order.py）；改点：research_pipeline.py:424-442（_should_run_kb）、:1582-1600（n5_web 厚度强制）、:1703-1713（DAG 边序）、app.py:992-1032（内联路径换序）、:1939-1945（executed 字段）。
- 数据：同题改前（180739 run）validation=failed/1 源 → 改后 validation=passed/4 源（DB1+P1×3）。

## 明确不做（用户 2026-12-10 定）
- 历史回放接口
- 共享模块抽取（板块裁剪/预算/覆盖拦截跨线复用）

## 巡检说明
每日 20:00 本机定时任务读取本文件，逐条核对状态与代码/Git 事实一致性，输出「已勾/未动/偏离」三类；任一 P0/P1 项卡住超 2 天单独标红。只核对不改代码、不改计划。
