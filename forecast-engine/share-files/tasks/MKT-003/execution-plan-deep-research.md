# 深度调研执行计划（2026-12-10 压测收口版）

## 判定逻辑改造（用户 2026-12-11 四条，已完成）
门禁只拦硬伤（虚构引用/结构缺失/数值自相矛盾/实体不符），证据薄一律降为报告内披露：validation.py:127-237 拆 full/compat 入口；实体顶替禁令 agent 提示词 :94-98 + required_entities 硬伤校验；取证盘点分层记账 engine build_inventory_section（报告新增「取证盘点（分层记账）」小节）；置信度按最强层级+多源一致分档（提示词规则 7；P1 多源一致可中）。单测 69 项全过（薄证据不拦/虚构成分仍拦/实体缺失拦/零命中落账）。元UP 复跑 run `skill-20261211-202902-yuanup-rerun-e2d9115b`：validation=passed、无元PLUS 替代、盘点含 KB/DB 零命中记账、web 3 调用 3 命中、置信度低（有据：零车型级证据+无交叉一致，非无脑）；遗留：DAG 路径 layer_stats.db.calls 记 0 与 db_info 调用 1 次两处不同源（小记账不一致）；gapfill 0 轮（web 已命中 3 条，无未解析槽位）。

## 主线题端到端（用户 2026-12-11 定向收口，已完成）
- 题面：8-12万纯电SUV三车对比（多来源/口径分歧/需补证）；run_id `skill-20261211-105658-l2-e2e-b44f535d`，290s，validation=passed。
- 四项验收：①来源 9 条（DB1+P1×8）≥L2 档 4 ✅；②报告「四、冲突与分歧点」真处理口径冲突（B10 双数字 9399 零售 vs 7741 上险，判口径差、统一取上险口径），但引擎 detect_metric_conflicts 一处误报（价格 0.6 vs 10.98 spread 1730%，单位归一漏洞）未进报告 ⚠️；③visual 0 块、0 违规（无数据不配图纪律成立，但也没有给决策者图表）；④结论先行+逐判断置信度+置信度封顶说明 ✅、监测表/缺口边界 ✅；假设验证表与三情景为 report 模板章节，comparison 模板未含（结构差异，非执行缺失）。
- 附带修复：限流事故显式报错（app.py:1276-1281/1401-1407，KeyError('report'/'body')→FatalError 可读信息）。
- quick_fact 分档保留为防误拦兜底，不再投入复跑调优（用户 2026-12-11 定）。


规则：今日内按 P0→P2 顺序连续执行；每步状态 ∈ {已完成/进行中/未开始/未闭环}；验收必须可机器验证（单测数、run_id、行号、产物路径）；用户明确不做：历史回放接口、共享模块抽取（不动这两块代码）。计划由每日 20:00 巡检任务核对。

## P0（用户可感知，必做）

### P0-1 4 源门槛按题型分档（quick_fact 档）
- 状态：未完全闭环（机制+单测闭环；同题复跑未拿到「intent=quick_fact 且 validation passed」完整样本）
- 目标：单指标快问 intent=quick_fact → ≥2 源且权威结构化源 ≥1；普通 L1/L2 仍 4 源、L3 5 源；不足仍如实披露，不虚构引用。
- 验收标准：单测覆盖「quick_fact 2 源过 / 1 源拦 / 非权威拦 / 普通 L1 3 源拦 / L3 4 源拦」；同题复跑 validation=passed 且报告含分档依据行。
- 证据（已完成部分）：[research_report_validation.py:35-77,190-206](../../../utils/research_report_validation.py)（分档+权威源判定）；[deep_research_agent.py:24-28,67-69](../../../agents/deep_research_agent.py)（intent 枚举+快问结构，结论摘要标题已对齐验收）；app.py:1201/1224（intent 注入）；单测 15 项过（快问档 6 项）。
- 复跑实录（同题「零跑B10 最新月销多少」）：run A `skill-20261210-205754-quickfact-rerun-f26dff1b`——intent=quick_fact 生效、报告含「质量门 快问档（≥2 源，其中权威结构化源 ≥1）」行，validation failed 因快问结构标题缺「结论摘要」（当轮已修 prompt）；run B `skill-20261210-210203-quickfact-rerun-027bca24`——citation 独立验收**通过**（4 源），但 t1 模型同题判成 report/L2（波动）且暴露 t3v NameError（plan 降级路径，已修 app.py:1343-1349）；run C 被验证超时中断成孤儿 run（runtime/skill-runs/skill-20261210-210950-quickfact-rerun-d109c5cc，status=running 为遗留态）。
- 剩余边界：①t1 对该题的 quick_fact 判定存在模型波动（可考虑加确定性规则：单实体+单指标词→quick_fact）；②t3v 修复后需一次干净回归；③孤儿 run 目录待清理。

### P0-2 写作规则进提示词（结论先行/置信度/假设验证/触发规则/查过未采用）
- 状态：已完成
- 目标：结论先行+置信度列、假设验证表、三情景可检验触发规则、「查过但未采用」来源清单进报告管线。
- 验收标准：提示词含四要素文本；取证概览含「查过但未采用」确定性行；编译+既有单测全过。
- 证据：[deep_research_agent.py:66-76](../../../agents/deep_research_agent.py)（quick_fact 结构+三情景触发规则；结论先行/假设验证表为既有 L68-69 保留）；[deep_research_engine.py:845-851](../../../utils/deep_research_engine.py)（查过未采用）；报告「检索分层」行改为 KB 先行口径（engine:839）。定向单测 42 项过。

### P0-3 并发隔离：三窗口同时发题压测
- 状态：未完全闭环（首轮被测试叠加的第 4 条管线污染）
- 目标：3 个并发 run 同时发题，run 目录/来源/报告互不串。
- 验收标准：3 个 run_id 各自独立、报告内容与各自题面一致、无跨 run 来源污染；证据=3 个 run 目录 trace 对照。
- 首轮实录（temp/20261210-deep-research-e2e/concurrency_result.json）：3 题并发+第 4 条管线叠加 → 2 题因模型限流失败（KeyError('report')，错误传播健壮性问题，非串题）；成功题（元UP 价格对比）run_id/目录独立、报告含元UP、零跨题污染（cross 全 False）。app.py:619-626 per-run ContextVar 设计与成功样本一致。
- **干净复测收口（2026-12-11，HTTP 3 并发真实多用户形态，clean_concurrency_result.json）**：3/3 落地、run_id/目录全唯一、trace.question 零覆盖、跨题实体零污染；db-metric passed(5,122字/3源)、compare passed(6,542字/9源)、policy needs_repair(8,221字/5源，验收如实拦截非串题)；墙钟 248.8s。代码审计：深度调研不进 AGENT_RUN_LOCK（app.py:3775-3777，无排队）、run_id uuid8 后缀防撞（app.py:388-396）、ContextVar 隔离（harness.py:40-56、pipeline.py:80）、工具调用有超时/预算/重试分类（harness_runtime.py:71,120-133）但 t1/t3/t3v 大模型调用无重试——一次限流=该题失败（写入侧已改 FatalError 显式报错）。结论：无串题、无排队；风险仅剩限流失败率与无重试。

### P0-4 KB 域标签映射
- 状态：已完成
- 目标：KB 引用带业务域标签（市场/技术/口碑/政策），报告来源清单可按域读。
- 验收标准：KB hit 增加 business_domain 字段，实跑命中带标签；单测覆盖映射函数。
- 证据：[kb_portal.py:75-89](../../../utils/kb_portal.py)（infer_business_domain 规则）+ 两条命中装配点（:288-290 语义接口、:407-408 本地兜底）；单测 9 项过（tests/test_kb_portal_rerank.py，新增域标签 3 项：规则命中/兜底综合/语义 hit 带标签）。

## P1（质量增强）

### P1-1 作图：只渲染有真实数据支撑的图表
- 状态：已完成（单测闭环；实跑报告含图待下一次标准档 run 采样）
- 目标：对比矩阵/份额/时间序列三类，数据可回溯到来源编号；无数据不配图。
- 验收标准：模型只被允许输出带 sources+数值序列的 visual 块；引擎确定性移除违规块；pptx 对合法块渲染原生图表、违规/无数据为 0 图。
- 证据：[deep_research_engine.py:654-688](../../../utils/deep_research_engine.py)（sanitize_visual_blocks，接入 build_report_markdown:1032）；写作提示词图表纪律（deep_research_agent.py 硬规则 6）；[report_pptx.py:174-201](../../../utils/report_pptx.py)（原生图表渲染+同规则校验，native_charts 计数）；单测：engine 4 项（保留合法/删无 sources/删虚构引用/删非数值）+ pptx 1 项（合法块→native_charts=1），45 项过。
- 纪律说明：无数据场景 0 图由 sanitize 保证（装饰图被移除，不留占位）。

### P1-2 覆盖度→数据边界声明（不做交付拦截）
- 状态：已完成
- 目标：覆盖不足时报告写明确数据边界声明；不新增 needs_repair 触发点。
- 验收标准：取证概览含「数据边界声明」行（来源<4 / 某层零命中 / 数据时点），validation 逻辑零新增拦截（research_report_validation.py 本轮仅加分档，未加覆盖拦截，diff 可证）。
- 证据：[deep_research_engine.py:896-915](../../../utils/deep_research_engine.py)（边界声明确定性生成）；validation 无新增拦截项。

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
