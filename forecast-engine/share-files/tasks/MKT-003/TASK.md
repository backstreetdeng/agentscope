# MKT-003 竞品分析能力升级（用户洞察智能体）

> **归属标注（2026-11-30）**：本文件中历史「用户确认 / 用户要求」类表述未逐字留档原话；按 AGENTS.md 硬性守则，引用前须补来源，不得直接当作用户口径。

**任务目标**：参照专业汽车情报平台的分析方法论，把现有竞品分析从「信息检索 + 内容总结」升级为**多源数据驱动、证据可追溯、分析逻辑完整、能形成专业研究交付物**的工作流。

**任务来源**：用户 2026-11-16 提供的《TRAE 开发任务书：用户洞察智能体竞品分析能力升级》。
**任务编号**：MKT-003（2026-11-16 用户确认新建；不并入 MKT-001，不新建 BCI 系列）。
**收敛策略**：2026-11-16 用户确认——**先共用数据与证据层**，两个入口（`/#benchmark` 竞品对标、BCI 竞品洞察四 tab）暂不合并，页面合并留待后续评估。

## 边界

- 不重建 Agentic RAG（`customer_insight/retrieval_service.py` 混合检索保持原状）。
- 不重建 BCI 数据层与四个 tab。
- 不新增固定车型/固定结论的演示流程；不使用虚假进度制造自主执行假象。
- 内部销量、访谈、问卷禁止传入任何联网工具。
- 不改动市场预测、Chronos-2、月报、周报链路（月报红线继续有效）。
- 未经授权不提交、不推送、不部署。

## 审查结论（2026-11-16）

完整报告：[review-and-gap-analysis.md](../../../outputs/competitor-capability-upgrade/20261116-review/review-and-gap-analysis.md)

**核心判断**：现有资产已覆盖任务书约 60% 要求，不是从零建设。主要缺口为四类：

| # | 缺口 | 性质 |
|---|---|---|
| 1 | 执行过程不可见（3–5 分钟取证期零反馈） | 体验阻断，违反任务书第六节 |
| 2 | 无统一 Entity/Fact/Claim 图谱；四套车型标识靠手工别名 | 结构缺陷，影响匹配准确性 |
| 3 | 终端成交价、竞品动态、行业知识库缺失 | 数据缺失 |
| 4 | 两套竞品实现并行（MKT-001 与 BCI） | 重复建设风险 |

## 阶段与步骤

### 阶段一（P0，验收完成）

| # | 步骤 | 产出 | 状态 |
|---|---|---|---|
| P0-1 | 竞品对标流式化：任务清单 + 工具调用 + 思考过程 + 报告实时推送 | `/api/benchmark/stream`（NDJSON）+ 前端工作台 | 完成（2026-11-16：首个事件 1.8s；浏览器实测 2.5s 出进度条、9s 出 7 项任务、37 次工具可见、无空白、控制台 0 报错） |
| P0-2 | 接入 BCI 已有能力：口碑摘要/主题树/对比、访谈战胜战败、问卷竞争对比 | `agents/benchmark_agent.py` 增挂工具 + prompt 引导 | 完成（2026-11-27：访谈 `interview_evidence_search`/`battle_search` + 问卷 10 个定量工具接入；连接不可用或依赖缺失时显式返回 `not_connected`，不静默跳过） |
| P0-3 | 报告结构专业化：结论先行 → 数据口径 → 分维度判读 → 档位判断 → 证据索引 → 数据缺口 | `skills/competitor-benchmarking/references/report-standard.md` | 完成（2026-11-27：七段结构、证据要求、结论表达规范、自检清单；已接入 SKILL.md、manifest 与 agent/runtime 提示词） |
| P0-4 | So What 强制证据回溯 | `utils/benchmark_validation.py` 增加校验 + 单测 | 完成（2026-11-27：`validate_so_what` 校验回答所以呢/证据有效/数字一致；`check_report_conclusions` 在报告产出后自动标出失败项，stream final 返回 `report_check` 并在页面展示；单测 26 项通过） |

**阶段一验收**：真实目标车型 + 2 款竞品跑通；页面全过程可见；报告通过独立验收器；原有洞察问答无回归。

验收结论（2026-11-27 复验，真实车型零跑B10 + 铂智3X + 海狮05 EV，7861 临时实例）：① 七段报告 ✓（程序门禁：1–7 段齐全且非空）；② 三源状态如实显示 ✓；③ So What 逐条校验 ✓（5/5）；④ 页面校验区可见 ✓。矩阵 skill 验收 `validate_matrix.py` / `skill_validate_run` 均 passed（10 维度 / 3 车型 / 30 格 / 5 条 So What / 6 条缺口 / 4 条待核）；800V 已取到厂商官方配置页出处（`R-CFG-B10-oem`，leapmotor.cn，`oem_config`/P1），无官方证据的铂智3X 芯片型号、Momenta、禾赛激光雷达及 B10 8650 算力均进 `pending_verification`，结论未引用。证据与截图见 `temp/20261127-mkt003-acceptance/`。

### 阶段二（P1）

| # | 步骤 | 状态 |
|---|---|---|
| P1-1 | 车型主数据映射层（`car_id` ↔ `model_style_id` ↔ 口碑 model ↔ 问卷 purchase_model）+ 一致性报告 | 待办 |
| P1-2 | 统一证据契约（收敛 `evidence_gate` 与 MKT-001 lineage） | 待办 |
| P1-3 | 价格维度补齐（指导价标准化 + rights 权益价 + 终端价标注媒体口径） | 待办 |
| P1-4 | 结论下钻到原始证据 | 待办 |
| P1-5 | 历史任务列表与复用 | 已完成 |

### 阶段三（P2）

| # | 步骤 | 状态 |
|---|---|---|
| P2-1 | 行业知识库常驻采集（盖世 / 42号车库 / EET-China） | 已由 MKT-001 Phase 2/3 交付（跨任务复用；方案见 MKT-001 S8） |
| P2-2 | 竞品事件监测与自动任务创建 | 已由 MKT-001 Phase 2/3 交付（跨任务复用） |
| P2-3 | 多品牌专题研究 + PPTX 报告 | 待办 |
| P2-4 | 成本测算模型（3/5 年持有），需业务确认口径 | 待办 |

## 执行记录

- 2026-11-16（TRAE）：任务立项。完成现有系统能力审查（只读代码审查，覆盖 competitor_insight / customer_insight / agents / mcp.market_data / tools / 任务状态），产出《现有竞品分析能力审查与差距分析报告》，判定项均附文件路径证据。用户确认任务编号 MKT-003 与「先共用数据与证据层」策略。阶段一启动：后端新增 `stream_benchmark_query` 与 `POST /api/benchmark/stream`（NDJSON，事件类型 start/round/task_update/reasoning_*/tool_start/tool_result/final/error，超时 900s，复用 `agent.reply_stream` 与 Skill 任务图），解决"点击开始对标后页面无任何反馈"的阻断问题。
- 2026-11-16（TRAE）：P0-1 完成——前端 `pages/benchmark.html` 改为过程工作台（进度条 + 分析任务清单 + 取证与工具流水 + 思考过程折叠 + Markdown 报告 + 工具审计折叠），`assets/benchmark.js` 改为 NDJSON 流式消费（ReadableStream 逐行解析、任务状态图标、工具行内更新、轻量 Markdown/表格渲染），`assets/benchmark.css` 补齐浅色主题样式。验证：`temp/20261116-mkt003-stream/probe_stream.py` 实测首个事件 1.8s 到达、90s 内 37 次 tool_start / 5 次 task_update / 15 轮；浏览器实测 2.5s 出进度条、9s 出 7 项任务（1 running + 6 pending）、工具计数 27→37、页面无空白、控制台 0 error。服务已重启加载新代码（重启前核验月报专用 Chrome 主进程数为 0，符合月报浏览器保护规则）。
- 2026-11-27（TRAE）：阶段一 P0-2/P0-3/P0-4 完成。
  - P0-2：`agents/benchmark_agent.py` 新增三源工具分组：口碑（MCP 插件注入）、访谈（`interview_evidence_search`、`battle_search`）、问卷（`quant_*`、`competitor_compare` 等 10 个工具）。`_DataSourceGuardTool` 把连接类异常转为 `{"status":"not_connected", ...}` 回执，依赖缺失时挂载 `_NotConnectedTool`，保证不可用数据源显式进入报告缺口而非静默跳过。`stream_benchmark_query` 的 `start` 事件新增 `data_sources` 接线状态。
  - P0-3：新增 `skills/competitor-benchmarking/references/report-standard.md`（七段结构、证据要求、结论表达规范、自动校验口径、交付自检），并接入 `SKILL.md` 2.4、`manifest.json` references、`BENCHMARK_PROMPT` 与竞品对标 runtime 约束。
  - P0-4：`utils/benchmark_validation.py` 新增 `validate_so_what`（回答所以呢 / 有效回执 / 数字可溯源到矩阵或可复算差值）与 `check_report_conclusions`（Markdown 报告结论段逐条检查）。`validate_matrix` 默认纳入 So What 校验；`app.benchmark_report_check` 在报告产出后读取 `outputs/benchmark-matrix.json` 复核，stream `final` 与同步返回均带 `report_check`，`assets/benchmark.js` 在报告下方标出未通过项。单测 `tests/test_benchmark_validation.py` 26 项通过；`test_benchmark_research_dag`、`test_dual_engine_coexistence` 回归 10 项通过。
- 2026-11-27（TRAE）：阶段一运行态验收（7860 未运行，自起 7861 临时实例，跑完关停；未触碰用户进程/月报浏览器）。真实车型零跑B10 + 铂智3X + 海狮05 EV，NDJSON 与页面双通道取证，证据在 `temp/20261127-mkt003-acceptance/`（run-0x-events.jsonl、page-acceptance-run*.json、screenshots-run*/、check-so-what.log、server-7861-run*.log）。验收中发现并修复 5 处阻断：
  1. 对标 Agent 走 `deepseek-v4-flash`（max_tokens=4096），一次性写约 10.7KB 矩阵 JSON 被截断，模型拆块重写又撞 32 轮上限，两轮均无报告。改为 `build_benchmark_agent` 内 `route_model(config, complex_task=True)`（deepseek-v4-pro，8192），修复后 24 轮 / 61 次工具 / 266s 完成，矩阵 15KB 正常落盘、skill 验收 passed。
  2. 结论校验器只认 `R\d{2,}`/`DAG-EV-*`，真实回执写法（`R-P0-B10-540/610`、`miit:78452`、`P0-B10-RANGE`、`RCPT-*`）全部误判"缺少证据"。改为通用 slug + 矩阵逐字命中（另保留 `RCPT-` 支持）。
  3. "分维度判读"章节被当作结论段，描述性条目误入校验。改为排除"分维度/维度判读"标题。
  4. 回执编号内数字、`kWh/100km` 单位分母、车型名数字（海狮05）被当成正文数据核对。已按"回执逐字剔除 / `100km` 单位剔除 / 中文紧邻且无单位量词的名称数字剔除"处理。
  5. 页面只收到 `start.data_sources` 却不展示三源状态。新增工作台三源状态条（口碑/访谈/问卷：已接入 / not_connected，缺源按 not_connected 显示）。
  - 复验：`tests/test_benchmark_validation.py` 32 项通过；`test_benchmark_research_dag`、`test_dual_engine_coexistence` 10 项通过；独立空泛结论用例（2 实 1 空）被判 PASS（空泛条被单独标出，实条未误伤）；最终页面轮 ④ 校验区显示"结论 4/5 条通过"，未通过项为"正文称全系 800V、矩阵无 800V 记录 → 数字查无出处"，属真实口径缺口，未改判据救数。
  - 遗留：结论校验仍依赖模型每轮自定义回执命名（已兼容 4 种写法，建议后续在提示词固定命名规则）；七段结构目前只有提示词约束、无程序化缺段门禁；页面初始化会请求 `/api/intelligence/rights-overview` 与口碑加载接口，插件未就绪时返回 502（既有行为，不影响对标主链路，本轮页面控制台 0~1 条该类 502）；`tool_result` 事件 `name` 为空但 `id` 正常，行渲染不受影响。
  - 注：`utils/benchmark_validation.py` 与 `tests/test_benchmark_validation.py` 在本轮复核期间另有写入方加入 `RCPT-*` 支持，已按叠加方式保留，未回退对方改动。
- 2026-11-27（TRAE）：按 A 方案补配置维度 + 七段程序门禁，并完成运行态复验。
  - 契约：`assets/matrix-schema.json` 的 `dimensions.category` 增加 `config`；单元格新增 `evidence_origin`（miit/oem_config）与 `source_url`；新增顶层 `pending_verification`（claim/model/reason/as_of）。
  - 校验：`validate_config_evidence` 限定配置证据来源（官方配置页 P1 / 工信部公告 P0），媒体 P2/P3 判不通过；待核项缺 `claim` 判不通过；`check_report_conclusions` 命中 `pending_verification.claim` 标"引用了待核卖点（无官方证据）"。
  - 门禁：新增 `check_report_sections`（七段齐全且每段非空），`app.benchmark_report_check` 的 `passed` 纳入结构判定，`assets/benchmark.js` 校验区展示"缺少章节/章节为空"。
  - 文档与提示词同步：`BENCHMARK_PROMPT`、`SKILL.md`、`report-standard.md`（§1 第 7 段含待核、§2 第 6/7 条、§4 校验表、§5 自检）、`evidence-rules.md` 第 6 节、`benchmark-matrix.md` 默认维度与清单。
  - 复验（真实验收，7861 临时实例，跑完关停）：run_id `skill-20261127-203140-af0d3dbc`，5 分 37 秒 / 56 次工具；报告七段齐全，自动校验"结论 5/5 条，七段结构齐全"；800V 出处 = 零跑官方配置页 `R-CFG-B10-oem`（`oem_config`/P1/`source_url` leapmotor.cn）；4 条无官方证据卖点进 `pending_verification` 且结论未引用。单测 39 项全过（新增配置来源、待核引用、缺段/空段 7 项）。截图 `temp/20261127-mkt003-acceptance/screenshots/04-check-area.png`。
  - 中断记录：02:19 那轮（`skill-20261127-021941-812a336b`）在证据阶段被环境终止，无矩阵/报告产物，非验收结果；本轮已将页面等待拉齐服务端 900s 并加超时保底取证。
- 2026-12-11（TRAE）：完成深度调研「任务契约 + 工具数据契约」与五场景离线夹具，未改生产代码。产出 `outputs/deep-research-contract.md`（三类题型的输入/输出/合格判定/可交付边界；db_search、kb_search、unified_search、unified_fetch 的入参/出参/来源/失败/可观测/消歧条款；契约缺口 4 项）与 `tests/fixtures/deep_research_contract/`（5 个 scenario JSON、`reference_runner.py`、README）。`reference_runner.py --self-check` 通过；未提交、未推送。`app.py`、`utils/research_pipeline.py`、`utils/deep_research_engine.py` 由另一会话修改，本轮未触碰。
- 2026-12-11（TRAE）：M3.5-A2 + B 完成。A2：`RESEARCH_PLAN_PROMPT` 增 issues（6 字段、2-5 条、按枚举/因果/事实分型规则），`parse_plan` 规整、`understand.plan_issues` 透传、`research_argument.build_issue_tree_with_meta` 确定性校验（缺字段/非法 slot 整体回落规则模板并标 degraded；枚举缺 universe 补守卫）；真实模型三题均 `tree_source=model/degraded=false`，枚举/因果/构造充电桩三棵树原文不同，构造题规则树仅 1 条 tech 的套错已消除。B：`build_hypotheses/evaluate_ach/render_falsification_section` + `n6b_ach` 节点（n6_gap→n6b_ach→n7_notes），反方回执写入 `counter_evidence`，注入反证必出「该判断被削弱/否证」显式结论，结果新增 `ach`/`falsification_section` 并追加到报告骨架。测试 `tests/test_research_argument.py` 17 项通过；图-码一致 11 节点；对照证据 `temp/20261211-deep-research-rollout/contrast_a2_rules.json`、`contrast_a2_model.json`。已知基线失败：`test_deep_research_run_isolation.py` 的 overview 断言与另一会话修改后的 `deep_research_engine.py` 文案不一致（非本轮引入）。未推送。
- 2026-12-11（TRAE）：M3.5-C 完成。新增 `n7b_judgments` 节点（`n6b_ach → n7b_judgments → n7_notes`），把 ACH 后的假设形成结构化判断：判断句、原始判断、修正痕迹、支撑证据编号（ER/issue/[cite:N]/回执）、反方证据、置信度及依据（层级/独立来源数/交叉验证/ACH 状态/否证/计分）、反事实、可行动含义；削弱封顶 0.50、否证封顶 0.25、无证据封顶 0.40，被削弱/否证不得高置信；无实际证据回执标「无证据判断」降级，进 `judgment_validation.degraded` 而非字段失败。结果新增 `judgments/judgment_validation/judgment_section`，有报告骨架时追加「## 核心判断（结构化）」。真实因果题复跑（模型 issue 树、5 条证据、6 条反方回执）：J2 机制判断 中 0.65→低 0.25，ACH unresolved→refuted，留「原判断→修正为」痕迹；字段校验 passed、4 条无证据降级。测试：`tests/test_research_argument.py` 22 项通过，图-码一致 12 节点；`test_deep_research_run_isolation` 过期 overview 断言按真实期望修正（保留命中数/表名/来源分层/未接入四条严格断言，未删未放宽），13 项通过；research/deep_research 全量回归全绿。证据 `temp/20261211-deep-research-rollout/judgment_c_result.json`。未推送。
- 2026-12-11（TRAE）：C2 顺序与回执绑定修正。DAG 改为 `n6_gap → gf 补证 → n6c_bind → n6b_ach → n7b_judgments → n7_notes`，`_n6_gap` 动态插入目标改为 `n6c_bind`，gf 新增证据进入 ACH 与判断；新增 `n6c_bind` 对无回执判断按 ER/关键词定向补查（公网优先、知识库其次，最多 5×2×2，领域词放宽 off_topic 但不放宽字段门槛），`bind_log` 记补查次数/层级/失败原因，仍无回执才标无证据并写「已补查 N 次仍无回执」。同题因果复跑（模型树）：证据 5→14 条、降级判断 4→0、5 条判断全部绑定回执，`n7b_judgments` trace 列 14 个回执编号；J3 机制判断注入反证后 中 0.65→低 0.25 且留修正痕迹；J5 仅绑定反向回执，依据写「仅有反向回执，未形成正向支撑」并保持低置信。测试 25 项通过（新增 gf→判断证据穿透、补查/降级落账、DAG 顺序 3 项），mock 目标改为 `utils.research_pipeline.invoke` 以真正离线；全量 research/deep_research/benchmark 回归绿，图-码一致 13 节点。未推送。
- 2026-12-11（TRAE）：完成 AutoInsight 新版 agent 任务页黑盒拆解（任务 9eb4a1e5 Ray7 / 5ef6f51f 方盒子），产出 `outputs/autoinsight-teardown-task9eb4a1e5.md`。含生命周期、同源接口、20s 轮询事件流、取证次数、md/PPT 交付链、计费与「同题对标」：它 82 次工具（取证 58）vs 我们 7 检索/9 证据；11,757 字/4 图/25 处来源 vs 我们 4,686 字（判断稿 2,372）/0 真图/3–4 回执。结论：论证结构不缺（可证伪 issue 树 + ER + 反方 + 降级条件），缺 WEB 原文穿透与逐车 12 个月时序的取证量，其次是成稿引用密度与可视化。只读采集，未改对方数据、未提交。
- 2026-12-11（TRAE）：M3.6 同题对标三件事完成（不推送）。① 数据新鲜度：`utils/research_factsheet.sales_12m` 改为明细上险（完整口径至 2026-05）+ xl16888（2026-06~10）逐月时序，逐月标 `source_table/caliber_break`，每车带 `latest_month/timeline_status`；`factsheet_builder` 去掉写死 `SALES_MONTH` 与无条件 `GAP-SALES-STALE`，新增覆盖/最新月匹配；报告口径与逐车表头全部动态月。同题复跑最新月 2026-05→2026-10（钛7 2026-10=23,663，零跑B10=9,399）。② 取证量：`_web_fetch` 默认 8 条可配（`RESEARCH_WEB_FETCH_LIMIT`，封顶 20）、URL/标题去重、成功/空/失败/超限逐条记账；逐车时序加 300 车型预算并记录跳过/缺失/落后。③ 成稿密度：正文只写真实回执（0→42 处）、图表按 `chart_basis` 计数（3 张有数据支撑）、独立来源 92（去重回执），低于阈值进「交付披露」不返工。测试 `tests/test_research_sales_freshness.py` 36 项通过；research 相关 7 个测试全绿；证据 `temp/20261211-sales-freshness/run-after/`、`temp/20261211-sales-freshness/factsheet/`。诚实边界：KB 本次 empty（5 个查询均 0 命中，网关可达但无结果），记缺口，未用联网冒充；独立来源是回执数，不是外部站点数。
- 2026-12-11（TRAE）：M4 交付物完成（不推送）。① 正文穿透去重实现：新增 `utils.research_pipeline.fetch_web_bodies`（去重/上限/逐条记账唯一实现），DAG `_web_fetch` 改为调用它；五步稿 STEP3 补齐公网 `locator` 并调用同一实现（不复制逻辑），本次 6/6 成功、0 空 0 失败，报告新增「6.1 公网原文摘录」按回执可回溯。② `utils/report_pptx.build_pptx_from_pages` 逐页渲染：一页=一章节，标题判断句（含数字或结论性谓语），证据行+引用+有数据才画图；五步稿落 `report.pptx` 7 页、重开校验 7 页、2 张原生图、0 非判断标题、0 无数据页；深研 `build_research_deck` 同时产出 `deck.pptx`（6 页）。③ 新增 5 项运行时门禁：正文穿透记账、PPTX 页数=章节数、可重新打开、标题判断句、图表页可回溯引用。同题复跑（`temp/20261211-sales-freshness/run-after/`）：md 7,838 字 / 内联引用 48 / 图 3 / pptx 7 页 / 独立来源 95 / 最新月 2026-10，validation 19 项全过；回归 `test_report_pptx`、`test_research_layer_order`、`test_research_pipeline_harness`、`test_deep_research_engine`、`test_research_sales_freshness` 全绿。边界：页 0/4/5/6 只有证据行+引用、无图表（已在验收中列明）；KB 仍 0 命中。
- 2026-12-12（TRAE）：M5 收口（不推送）。① 三题端到端（`temp/20261212-m5/`，直调 `app.run_deep_research_skill`）：首轮三题均 `validation failed`，定位并修复 4 处管线缺陷后复测——方盒子 `skill-20261212-003300-m5-boxy-2c4dad99` validation passed / `pass_with_disclosure`（14,764 字、12 去重来源 DB0/KB6/WEB6、12 内联引用、deck 9 页、最新月 2026-11-20、430s）；政策因果 `skill-20261212-003301-m5-policy-16a5e8b4` passed / `gap_deliverable`（12,216 字、15 来源 DB5/KB5/WEB5、117 内联引用、387s）；元UP `skill-20261212-003303-m5-yuanup-b997cc87` failed / `needs_repair`（1,333 字、4 来源），失败项为「缺结论摘要章节」与「实体不符：未覆盖元UP」，根因是库内无元UP车型级月销（数据侧）+ 缺口报告模板不写「该实体 N 项无数据」（app.py 一侧，另一会话在改，本轮让出）。② 三并发零串题（`temp/20261212-m5/triple/concurrency.json`、`check_isolation.py`）：3 个 run_id 与工作区唯一、`delivery_url` 各自独立、每题计划检索词只含本题、报告跨题实体零泄漏、墙钟 429s；已知缺陷=元UP 报告正文未出现「元UP」。③ 修复：`_run_section_skeleton` 保留五步稿真实 URL（首轮 6 条参考来源缺 URL 直接验收失败）、`_skeleton_runner` KB 分支补 `locator`/`as_of`、`n6_gap` 口径冲突同步落冲突卡、`parse_task_spec`+骨架触发改为「品类/价格带 + 枚举或找空位意图」才算市场枚举题（因果题不再被 `sales_12m` 缺失率 100% 误降级，口径与既有 `_router_needed` 一致）。④ 同题对标与 KB 诊断落 `outputs/m5-closeout-20261212.md`：AutoInsight 11,757 字/4 图/25 处来源/82 次工具，我们产品路径 14,764 字/0 图/12 引用（五步稿本体 48 处/3 图/95 回执），差距按决策价值排序=①车型级价格销量数据缺口②五步稿证据未进产品路径③降级声明与正文冲突④情景与监测阈值表缺失⑤口碑强相关召回为 0；KB 五连 0 命中判定为机制/运维主因——首轮三题 18982 网关进程未启动（WinError 10061）全部降级且备路不计命中，网关启动后宽口径 6 词全部 5/5 命中、同题 DAG 命中 6 条，语料真实缺口是「单车月销明细」；残留机制问题是「车主口碑」长查询 0 strong（5 weak）与「方盒子SUV」复合词 0–1 strong 而「方盒子」5 strong。回归：research 相关 6 个测试文件全绿，未删测试/未加 skip/未放宽断言。
- 2026-12-13（TRAE）：线上生效验证 + deck 解析重试/降级 + 缺口报告数值预检（不推送、未重启 7860）。
  - ① 线上验证（7860 PID 78688，启动 2026-12-13 21:25:40，晚于 research 代码 mtime 12-12 01:04 → 已加载 12-12 修复）：`scripts/run_deep_research_probe.py` 实跑「元UP 最近销量怎么样」得 `skill-20261213-212831-probe-20261207-2dfe43cb`（223.8s）：validation=passed / delivery=pass，正文 5,851 字、27 处内联引用（3 个独立编号）、3 条来源（DB 0 / KB 0 / P1 3）、「元UP」出现 23 次、「元PLUS」0 次。与基准 `skill-20261212-011441-yuanup-fix-eddf54fa`（5,362 字 / 27 引用 / 4 来源 / passed）同量级且实体一致；不是旧行为（旧为 1,333 字 / needs_repair / 正文无元UP）。
  - ② 线上与基准唯一差异（DB 命中 0 vs 1）已定位，非进程未加载：`extract_entities("元UP 最新月销量 数据")` 返回空 —— 12-12 正则仍要求品牌锚定，派生检索词退化成「上险 销量 2026」，库里 1,918 款含 `元UP`（2026-10 上险 28,514）却被写成「库内无该车型」。修复：`utils/research_semantic.py` 新增裸车型名兜底 `_BARE_MODEL_RE`（仅在无品牌车型命中时启用，排除 SUV/EV/DM 等通用词与 款/辆/台/个/次/代/级/万 量词后缀）。离线复跑同题 `skill-20261213-214839-rerun-yuanup-d9766c5d`（211.6s）：5,783 字 / 48 引用 / 4 来源（DB 1）/ validation passed / delivery pass / deck 9 页，「28,514」出现 10 次、无「元PLUS」。
  - ③ 方盒子 deck：`app.py` t4 提纲改为最多 2 次调用，JSON 解析失败或传输中断都重试（第二次回传失败原因并收紧 JSON 约束）；`utils/research_deck.parse_outline_text` 兜底增强（去任意位置围栏、逐 `{` 配对抽取跳过前言花括号、`strict=False` 容忍字符串内换行、去尾逗号）；两次仍失败则 `deck_info.status=degraded` 并写入交付 answer（"汇报 deck 未生成（已重试 N 次）"），不再静默丢。复跑 `skill-20261213-214249-rerun-boxy-5f68fe64`（349.9s）：16,066 字 / 77 处内联引用 / 11 条来源（DB0/KB0/P1 9）/ validation passed / deck ok（attempts=1，本次提纲一次成功、未触发重试）：index.html 9 页 / 1 张表 / 11 条来源行，deck.pptx 6 页 / 0 张原生图（缺口报告无图表依据）、dropped 0。
  - ④ 缺口报告 t3v：原 `skipped_gap_report`（完全不核）改为确定性预检 `audit_numeric_claims(..., cited_only=True)`（只核对带 [cite:N] 的数字，不调模型、不阻断交付），不一致写「数值复核缺口」并记 trace；方盒子本次 verify=gap_report; issues=34; numeric 58→24。
  - ⑤ 测试：research 相关 109 项全绿（含新增 `tests/test_research_deck_outline.py` 8 项、`tests/test_research_gap_entity_disclosure.py` 新增裸车型名 2 项）；`py_compile` 通过；`workspace_hygiene` 仅 6 项既有基线杂物。
  - 遗留：②③④的新改动需下次重启 7860 才在线上生效（本轮按保护规则未重启，重启前已确认月报 Chrome 未运行/本轮也未操作）；线上元UP 该次 DB=0 属修复前行为，重启后预期回到 DB=1。证据 `temp/20261213-research-deck/`、`outputs/MKT-002/skill-20261213-212831-probe-20261207-2dfe43cb/`。

