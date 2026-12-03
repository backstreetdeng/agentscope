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
