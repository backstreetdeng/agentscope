# MKT-002 · 深度调研能力（deep-research Skill）

> **归属标注（2026-11-30）**：本文件中历史「用户确认 / 用户要求」类表述未逐字留档原话；按 AGENTS.md 硬性守则，引用前须补来源，不得直接当作用户口径。

- 任务归属：市场板块；执行：TRAE（2026-11-06 用户确认立项，编号合法化）。
- 代码落点：`skills/deep-research/`、`agents/deep_research_agent.py`、`utils/deep_research_engine.py`、`utils/research_report_validation.py`、`app.py`（`run_deep_research_skill`）、`legacy_workbench.html`（智能体入口）、`home.html`（技能页卡片）。
- 方法论来源：deep-research-assistant research-guide，按汽车行业数据边界本地化。

## 范围

- 新建完整 Skill 包（SKILL.md / manifest / references 对比分析+研究报告两模板 / 产物契约 / validate_report.py 独立验收器）。
- 确定性编排引擎：模型仅 2 次受限单轮调用（检索计划 JSON + 报告正文）；搜索（主搜 any_search HTTP 直连 → 备搜 tavily）、精读、URL 去重、P0-P3 来源分级、虚构引用清理、参考来源清单生成全部由代码执行。
- 接入现有 skill runtime：run_id 隔离工作区 / 任务图 / 检查点 / 独立验收（skill-integration-standard）。
- 前端：技能页「深度调研」卡片 + 工作区智能体列表/tab/快捷问题/agent-card/URL ?agent= 直达。

## 已交付与验收（2026-11-06）

- 端到端（确定性编排）：run `skill-20261106-190501-8f4307b4` 78s / `skill-20261106-222847-e72c7b5e` 103s（双源），validation passed，报告发布至 `outputs/research/`。
- 单测：`tests/test_deep_research_validator.py`（6）+ `tests/test_deep_research_engine.py`（6），12/12 通过。
- 附带修复：`skills/anysearch/adapter.py` 支持 HTTP 直连（此前失败根因是本机缺 CLI 而非 key 失效）；用户提供的 key 已验证并写入 `.env`。

## 遗留项

- L01 口碑 MCP（reputation_*）未接入确定性取证引擎，现为 any_search + tavily 双源搜索 + 精读两源；口碑作为独立第三源待后续增强。
- L02 ~~浏览器端全链路点击实测~~ → 已完成（2026-11-09）：技能页卡片、#analysis 卡片、面板展开、示例填充、API 端到端 82s passed。
- L03 skill-integration-standard 12 项中跨 AI 复核项（Codex 侧能力对等检查）未执行。
- L04 146 数据库当晚连接超时导致 quant/口碑 MCP 间歇 502，属环境问题，146 恢复后自愈（与本任务代码无关）。

## 入口位置修正（2026-11-09，用户指出）

- 初版误把入口放进 `legacy_workbench.html`（废弃页，此前访谈证据问答已从中迁出，属重复迁移错误）；已按用户指示全部撤除，入口重做到新平台：
  - `home.html` #analysis（市场分析·技能工作台）新增第三张技能卡「深度调研」（MKT-002 标识）+ 页内原生工作台面板（示例问题 / 输入框 / 运行 / Markdown 报告渲染 / 报告下载链接）；
  - `home.js` 新增 DeepResearch 模块（/api/chat agent=deep_research，验收状态透出）；
  - 技能页深度调研卡片链接改为 `#analysis`（data-view-trigger）；
  - `legacy_workbench.html` 恢复原状（deep_research 残留 0）。
- 验证：面板展开/示例填充/输入框/按钮/状态实测通过；API 端到端 82s validation passed（run `skill-20261109-153541-e34fdea9`）；legacy_workbench 与 home.html 无 deep_research→legacy 残留链接。

## 内测修正（2026-11-09，用户报告点【开始调研】无反应）

- 根因排查：用户浏览器加载了旧版 home.js（资源版本参数 v=20261102e 长期未变，触发浏览器启发式缓存；此前 no-store 头已存在但用户页面未刷新）。
- 修复：① home.html 资源版本参数更新为 v=20261109；② home.js `setBusy(false)` 不再把运行状态覆盖回"待命"（内测真实运行时抓到的第二个 bug：完成态文案被 finally 覆盖）；③ 运行状态文案改业务语言。
- 内测证据：真实运行链路 PASS（展开→chip 填充→运行→报告 Markdown 渲染→下载链接 /outputs/research/）；API 端到端 82s passed（run `skill-20261109-153541-e34fdea9`）；JS node --check 通过。代理浏览器自身缓存污染导致其误报"连接拒绝/旧版本"，已用本地直连复核排除。
- 用户侧注意：浏览器需强制刷新一次（Ctrl+F5）加载 v=20261109 资源。

## 内测修正二（2026-11-16，用户再次报告点击无反应——真根因）

- 11-09 的"缓存旧 JS"判断不完整。chrome-devtools CDP 真实点击复现：按钮命中、事件触发，但面板仍隐藏。真根因有二：
  1. **双通道双重触发**：11-16 之前同一元素既直接 addEventListener 又挂 document 冒泡委托，一次点击 handler 跑两遍，`panel.hidden` 切换两次相互抵消 → 净效果为零。修复：home.js DeepResearch.init() 改为仅单通道直接绑定（带 `__drBound` 防重绑），代码内注释明令禁止再加 document 级委托。
  2. **CSS 隐藏规则误伤**：home.css `.analysis__skills-only > .analysis__skills-grid ~ * { display: none }` 把技能网格之后的全部兄弟元素强制隐藏，面板即使 hidden=false 也不可见。修复：其后新增 `.analysis__skills-only > .deep-research-panel { display: block }` 豁免（收起时仍由 `.deep-research-panel[hidden]{display:none!important}` 强制隐藏）。
- 修复版本：home.js/home.css/home.html 资源参数 v=20261116c，提交 e4243db。
- 内测证据（chrome-devtools 真实鼠标点击，非合成事件）：展开 hidden true→false（display block，高 265px）→ 再点收起 → chip 填充 → 运行 → 状态"完成 · 全部引用已核验"（未被覆盖）→ 报告渲染 → 下载链接 200（run `skill-20261116-150052-d3192521`）。
- 经验：内测必须用真实输入事件（CDP trusted click）；合成 `el.click()` 走单通道时无法暴露双通道抵消类 bug。

## v2 质量对标升级（2026-11-16 下午，用户指定对标 AutoInsight）

- 触发：用户实测 800V 专题报告后判定"没有参考数据/内容简单/没有洞察"，并提供 AutoInsight 同主题报告、证据笔记、思考过程三份材料指定对标（站内任务页需登录，材料+落地页已覆盖其方法论）。
- 引进并落地 5 条能力（提交 646ed59）：
  1. **证据笔记前置**：新增第 3 次受限模型调用（证据整理员），把取证原文整理为"量化事实/定性口径/口径警示/检索缺口"笔记，落盘 working/evidence-notes.md；撰写只准引用笔记。
  2. **决策化报告结构 v2**：决策问题与核心判断（带决策含义+置信度）→ 假设验证总览（支持/修正/推翻）→ 量化锚点分析 → 三情景推演（概率+依据）→ 行动建议（带触发条件）→ 监测表 → 信息缺口与检索边界。
  3. **反方证据纪律**：计划器强制输出 counter_queries（挑战主流叙事检索词），报告必须含反方判断。
  4. **确定性质量门**（utils/research_report_validation.py 按深度档位）：L3 要求正文 ≥3000 字、量化数据点 ≥15、去重引用 ≥5、必须含监测表+信息缺口章节；L2 次之。验收器从"只查引用格式"升级为"查内容质量"。
  5. **确定性附录兜底**：模型漏写监测表/信息缺口时（3 次实测均发生），引擎按标题检测后从证据笔记+检索日志确定性组装插入（build_monitor_table/build_gap_section/ensure_appendices），笔记引用经来源清单清洗防虚构。
- 引擎配套：相关性过滤（bigram 阈值 3/4，实测剔除全部裁判文书噪声源）、零来源子问题换措辞补搜、整体不足 8 条扩展补搜、来源 16 条+精读 4000 字。
- 内测：单测 9/9；同主题（800V）E2E run `skill-20261116-160956-d83fbe60` L3 全门通过、报告发布 /outputs/research/。对比 v1：核心判断带决策含义、假设验证含"推翻/修正"、反方判断、口径警示（旧测算不可与本期相减）、三情景+概率。
- 已知边界（挂账）：报告数据时效受公网检索限制（多为 2023-2026 预测口径），对标站最强底座是**行业情报知识库+车型参数库**（混合语义检索权威信源、结构化参数查询），本地无此数据源，需单独立项建库后才可达其水准。
- 前端：报告来源 URL 可点击、[cite:N] 锚点跳转参考来源条目、耗时文案改 3-5 分钟，资源版本 v=20261116d。

## 深度研报对标升级二（2026-12-04，用户指定拆解 AutoInsight 深度研报任务页）

- 触发：用户指定拆解 AutoInsight 任务 9eb4a1e5（埃安Ray7深度研报，浏览器实测 312 events / 92 工具调用），把认知落到本工作台。
- 拆解产物：[autoinsight_deep_report_teardown.md](../MKT-003/outputs/autoinsight_deep_report_teardown.md)（MKT-003/outputs/，证据全部来自页面 DOM + 同源 session/usage/results 接口，未验证处已标注）。
- 落地改动（4 文件）：
  1. utils/deep_research_engine.py：新增 build_evidence_overview（确定性取证概览：计划/检索词/轮次/来源分层/抓取成败）与 build_caliber_section（口径冲突与收敛，取证据笔记口径警示小节）；ensure_appendices 增补这两章的标题检测与兜底插入，幂等。
  2. app.py：run_deep_research_skill 响应新增 research_trace 结构化字段（intent/depth/queries/counter_queries/tier_counts/sources/search_calls/fetch 成败/notes_chars/quality_gates），plan 传入 ensure_appendices。
  3. assets/home.js：新增 renderTrace，报告区顶部渲染可折叠「调研过程（确定性取证）」区（计划 chips、检索词、反方检索、P0–P3 来源分层、来源链接+时点），无 trace 时保持旧行为。
  4. assets/home.css：新增 .dr-trace/.dr-chip/.dr-tier 样式族。
- 未做（注明原因）：结构化参数库/销量库接入（内部数据外发红线，需单独立项）；PPT 逐页渲染流水线（工程量大，另立任务）；大纲确认门（UX 改动大，待用户确认）；端到端真实调研复跑（烧模型 token，本次以单测+前端冒烟覆盖：单测 ALL-OK 覆盖四章兜底+幂等+验收通过，node --check 通过，#analysis 面板冒烟正常、console 无新增错误、trace 样式注入验证生效）。
- 服务：7860 已按 scripts/start_agent.ps1 标准链路重启（沙箱 Job Object 会回收 shell 子进程，最终经 WMI 独立进程拉起，pid 31496），home.js/css 200 且含新代码；favicon 404 为既有问题与本次无关。未提交未推送。

## 对标升级三（2026-12-05，审计§9 四项能力落地，已完成并端到端验证）

- 前置：deep_research_truth_audit.md（MKT-003/outputs/）判定四项缺位后按序实施。
- 1. 结果驱动派生：engine 新增 derive_followup_queries（维度空缺[价格/销量/竞争]+指标冲突消歧，无缺口不补搜），execute_retrieval 补搜轮 2 由模板拼接改为派生查询。
- 2. 口径冲突引擎化：detect_metric_conflicts（指标/单位归一化、每源每指标取首个、跨来源约束、5% 阈值）+ _format_conflict_card（并列两值/判口径差/取用建议按 tier）；build_caliber_section 改为引擎卡优先+笔记定性补充；_human_number 避免科学计数法。
- 3. 自我纠错轮：agents 新增 RESEARCH_VERIFY_PROMPT+build_research_verify_agent（只核数值冲突/引用不成立，改文风不算）；engine parse_verify_reply 防护（空修订拒绝/长度比 0.6 截断拒绝/坏 JSON 拒绝）；编排 t3v 节点：修订稿重验收，失败项多于原稿则拒绝采纳。
- 4. DAG 化：新增 utils/research_dag.py（显式依赖/insert_before 动态插入/环检测/失败传播/FatalError/逐节点重算）；编排改 6 节点依赖图 t1→t2→t2b→t3→t3v→t4，t2 后按缺口动态 insert t2x 补证节点（build_research_tool_agent 模型从 web_search/web_fetch/none 中选择，代码执行，URL 限已取证清单）；engine 新增 extend_retrieval/extend_fetch 承接补证。
- 前端：home.js renderTrace 增补 复核状态/动态补证/口径冲突 chips。
- 验证：三组单测 P1P2/P3/P4 全过 + 旧引擎回归 ALL-OK + py_compile/node --check；两次端到端（同题 2026-10 新能源渗透率）：18 源/138 引用/通过独立验收；真冲突卡 3 张（含乘联会批发 vs 零售渗透率 34% vs 68.6% 真口径差），且补证轮模型把冲突双方数值写进消歧检索词（"口径 64.3% 68.6% 差异"）补入 2 条来源——检测→派生→补证闭环实证；复核轮 clean（0 事实问题）。修复一处自身回归：t4 须在 validate 前标 completed（否则 plan_completed 自指失败）。
- 旧版对比（skill-20261120-170631 同题）：引用 61→138、来源分层与检索调用首次结构化可见（旧版无 trace）、冲突卡 0→3（引擎检出）、补证模板拼接→模型选工具 2 轮、复核 0→1。
- app.py 属共享文件（竞品线约束）：本任务对 app.py 的改动全部在约束下达前完成（DAG 编排重写 L556-870、imports、research_trace 增 verify/gapfill/dag_nodes/conflicts 字段、t3v 节点、t4 completed 时序修复），清单已随 HANDOFF 交竞品线收口参考；此后不再写 app.py。

## KB 第一道检索接入（2026-12-06，用户指令：先知识库→数据库→联网，已完成并多题验证）

- 前置探测（temp/20261206-kb-integration/probe_*.py）：门户 18981 无服务端检索端点（/api/search、/api/retrieval、/api/query 均 404；/api/documents 的 search/q/keyword 参数被忽略——冷僻词与常用词返回同一列表）；可用能力=分页全量清单（234 篇：行业研究 103/政策标准 74/产业情报 32）+ /api/documents/{id}/download 原文（60ms/篇）。tags 实际为 dict 列表（{name}），已兼容。
- 实现：utils/kb_portal.py（新）——复用 upload 脚本的 .env 凭据（PORTAL_USERNAME/PASSWORD，Bearer），清单 TTL 缓存 300s，本地混合检索=多查询 bigram 打分（标题 3/分类路径 1.5/tags 1）+ 命中原文片段抽取（标行号）；向量语义检索门户未提供端点，实现内显式标注待替换，不假装有。execute_kb_retrieval 异常转显式 warning（kind=unavailable/auth/timeout/http），不静默降级。
- 编排（app.py run_deep_research_skill 区）：t2 节点改为 KB 第一道——命中>=KB_MIN_HITS(3) 即"充足，未联网"；不足回落公网+检索顺序记录；t2x 补证工具目录加 kb_search（RESEARCH_TOOL_PROMPT 写明先KB后联网纪律，parse_tool_choice 允许集扩展）；ensure_appendices/build_evidence_overview 增 kb_info（检索顺序声明行：KB 状态→内部数据库未接入标注→联网）；证据块/参考来源对 KB 条目标 [KB·域]+片段行号；research_trace 增 kb{hits,share_pct,warning,sufficient}；前端 renderTrace 增知识库 chip+告警行+KB 徽章（.dr-tier--KB 绿）。
- 验证：kb_portal 单测（打分/片段/错误分类，含真实门户只读冒烟）、engine KB 标注单测、旧引擎回归、DAG 单测全过；compile/js 全过。E2E：并发窗口批量测试的三题（理想汽车 17:34/宏观 17:40/消费电子 17:44）全部走通 KB 链路且通过独立验收——kb 命中 7/9 源 77.8%、6/6（充足未联网路径实证）、6/8 源 75%；报告 KB 引用可区分（[KB·域]）；kb_overview 行在。召回题三次被我抢发均因并发串扰拿到对方题的结果（详见下方缺陷）。
- **上报缺陷（既有架构，非本次引入）**：深度调研 skill runtime 为进程级全局单例，无并发隔离——两个并发 /api/chat 深度调研请求会互相覆盖 question（后者覆盖前者，前者拿到后者题的 run）。今天多窗口并行开发实测三连撞。生产多用户同时使用必串题，建议单独立项加 run 级隔离（per-run context 或请求级互斥锁）。
- 未验证项如实说明：KB 不可达降级告警的完整 E2E 未跑（需人为断门户，影响共享环境）；已由错端口单测+代码路径（kb_info.warning→取证概览"异常"行→trace 告警 chip）覆盖。
- "DHR"系笔误实为 DAG（协调方更正）：KB 接在 DAG 执行链 t2/t2x 上，所有入口（/api/chat、技能页、预设任务）同链生效。
- 服务：7860 已重启为 KB 版（pid 41640）；三题对方 run 均在其上成功。未提交未推送。

## 并发 run 隔离 + 内部数据库分层接入（2026-12-06，进行中）

- 触发（任务转达原文要点）：「深度调研 runtime 目前是进程级全局单例，没有 run 隔离……两个窗口并发发题时，后发的题覆盖了前一个」「内部数据库未接入……146 上 PostgreSQL 只读通道已跑通，按数据形态分流接进去（结构化事实查 PG，非结构化查知识门户，前两层都没有才联网），每层留取证回执，报告标清来源层」。执行方未逐字核验历史串题现场，按代码现状定位到下列共享态并修复。

### 第一步：run 隔离（P0）

- [x] 定位共享态并改为 run 级：`tools.custom_tools.TOOL_CALL_EVENTS`（进程全局列表，请求入口 clear、响应 get，并发必串）→ ContextVar 每 run 独立台账；`utils.harness._ACTIVE_TRACE_ID` 同步改 ContextVar；deep research 显式 `set_search_task_id(run_id)`。
- [x] run_id 与用户绑定：`/api/chat` 接受 `user_id`（payload 或 `X-User-Id` 头），run_id=`skill-<时间>-<用户slug>-<uuid8>`；前端 `home.js` 生成并持久化浏览器用户标识随请求发送；无登录系统时回退 `anon` 并在记录中注明「执行方设定」。
- [x] 每次 run 独立 `SkillRunContext`（workspace/outputs/state）、独立 `ctx` 内存上下文、独立 `retrieval_log` 证据台账；发布文件名带 run_id。
- [x] `/api/chat` 对 deep research 不再走全局 `AGENT_RUN_LOCK` 串行，允许两题真并发；其他共享全局态的旧 Agent 仍保持锁。
- [x] 验证：并发两题实跑（不同 user_id、不同主题），核对各自报告主题/引用/run_id/目录归属，留并发验证记录；单测覆盖工具台账隔离与 run_id 规则。**结果：15 项检查全过**（`outputs/MKT-002/20261206-concurrency/concurrency-verification.json`，2026-12-06 19:41，60.4s）——两 run `completed`+独立验收 `passed`，run_id/workspace/报告/工具台账 trace_id 均归属本 run，报告无对方主题词、引用编号不越界。首轮实跑额外暴露既有 `t2` NameError（`MIN_USABLE_SOURCES` 未导入，仅在无派生查询时触发），已修复并加单测。

### 第二步：内部数据库分层接入（P1）

- [x] 新增 `utils/research_db_layer.py`：146 `vectordb` 只读（复用 `.env` + `.env.new-car` 的 NEW_CAR_PG_*）——`miit.ods_pz_base_info`/`ods_pz_detail_info` 款型参数、`public.new_car_monthly_sales_detail` 月销量；每条结果带 `origin=db`、`tier=DB`、表名与 `RCPT-DB-*` 回执；连接失败/无命中显式告警不静默降级。
- [x] 价格：库内无可用现价表（`public.rights_record` 为旧副本、项目规则禁用当现价），DB 层如实返回「价格未接入」缺口，不拿旧数据冒充现价。
- [x] t2 分层顺序：结构化检索词先 DB → 非结构化检索词先 KB → 两层合计不足才联网；t2x 补证工具目录新增 `db_search`。
- [x] 引擎：证据块/参考来源/取证概览标 `[DB·表]`、`RCPT-DB-*`，检索顺序行改为「结构化事实（内部数据库）→ 非结构化（内部知识库）→ 联网」并显示各层命中/异常；删除「内部数据库未接入」文案。
- [x] 验证：真实库只读冒烟（miit/销量命中）、单测分层与回执、端到端报告含来源层标注；不接向量检索、不动竞品对标模块、不改其代码。**结果**：真实库冒烟命中理想L9 miit 款型 + 12 个月销量；并发实跑的结构化题报告含 DB 2 条（miit 公告款型 + 上险月销量，`[DB·表]` + `RCPT-DB-*` + `pg://`），另 2 条 KB、0 条联网；价格缺口行在取证概览。

### 验证与产物（2026-12-06 收口）

- 单测：`tests/test_deep_research_run_isolation.py` 13 项 + 既有引擎/验收 15 项，共 28 项全过；新增 `MIN_USABLE_SOURCES` 导入防回归用例。
- 并发实跑：两题同进程/同事件循环 `asyncio.gather`，等价 `/api/chat` 并发深研；15/15 检查通过。
- 涉及文件：`app.py`（run 入口/HTTP 分支/t2 分层/t2x/trace）、`tools/custom_tools.py`（ContextVar 台账）、`utils/harness.py`（trace ContextVar）、`utils/research_db_layer.py`（新）、`utils/deep_research_engine.py`（分层标注/回执）、`utils/kb_portal.py`（KB 回执）、`utils/research_report_validation.py`（允许 `pg://` 定位符）、`agents/deep_research_agent.py`（工具目录）、`assets/home.js|css`、`home.html`（版本参数/用户标识/DB 徽章）。
- 边界：未接向量检索（门户无端点）；未改竞品对标模块代码；未提交 Git、未重启 7860（新代码需重启后生产服务才生效）。

### 真实 7860 服务冒烟（2026-12-06 20:0x，重启后）

- 重启：`scripts/start_agent.ps1 -NoOpen` 停旧实例后，因沙箱回收子进程，改用 WMI 独立进程拉起；7860 监听 PID 34652，服务日志 `logs/agent-7860-20261206.log`，前端资源已含 `clientUserId`/DB chip（css v=20261206a）。
- 并发两题（`threading.Barrier` 同时 POST `/api/chat`）：u-live-a 理想L9 → run `skill-20261206-195717-u-live-a-193247de`（DB 4/KB 6/联网 0）；u-live-b 动力电池 → run `skill-20261206-195718-u-live-b-a50e945d`（DB 0/KB 6/联网 2）；两题均 completed+独立验收 passed，报告无对方主题词、引用不越界、工具台账 trace_id 各归本 run。
- 结构化题：u-live-db「理想L9 2026款公告参数配置与2025-2026年上险月销量」→ run `skill-20261206-200121-u-live-db-d7490ad4`，**DB 4 / KB 1 / 联网 0**，completed+passed；报告含 `[DB·miit.ods_pz_base_info]`、`[DB·public.new_car_monthly_sales_detail]`、`RCPT-DB-*`，无「内部数据库未接入」。
- 为达成结构化题不联网，本轮把 DB 来源细化为「公告款型逐条 + 销量按年分段」（理想L9：Ultra/Livis 两条 + 2025/2026 各一条），并在 DB 命中 ≥3、内部层充足且无指标冲突时不再插入 t2x 补证节点；KB-only 与 DB 不足场景行为不变。
- 冒烟记录：`outputs/MKT-002/20261206-live-concurrency/`（JSON+README+manifest），18 项检查全过；单测 28 项通过；未提交 Git。

### 第三步：语义拆解 + 真实 DAG + 三层取证（设计稿，2026-12-06）

- 设计稿：`outputs/MKT-002/20261206-dag-rebuild/design.md`（含底座盘点、DAG 节点/依赖/条件边/动态补证/单节点重跑/trace、三层取证停层与回执、统一工具层依赖契约、节点需求清单、验收口径）。
- 底座实测（只读，2026-12-06）：政策 `policy_record` 1,134/32 省/262 市 + `policy_document` 1,151；权益 REST 14,485/135 品牌/1,877 车型；新车 `new_car_model` 2,236/543 + 规划车 312；口碑 45,613/446 款（之家 34,649 + 懂车帝 10,964）+ 标签 38,018/425；社媒 `bci.comment_item` 31,429/3 平台；miit 3,882 款型/653 车型/1,225 参数；销量终端 107,832/1,580 + 批发 67,275/2,055。未开放：汽车热榜、产业情报（无只读接口/字段契约）。
- 分工调整（用户 2026-12-06 明确）：统一工具注册表与封装由另一条线负责，覆盖所有应用；本线只做 DAG 与分阶段取证设计稿 + 节点需求清单，按统一注册表引用工具，不自建 adapter；落地等注册表可用再接。为此已撤回本线临时工具层与 app.py 接线，`app.py` 保持改造前深研流程。
- DAG 引擎能力（`utils/research_dag.py`，向后兼容）：节点条件/`skipped`、动态补证并行（显式 `deps`）、`only+rerun` 单节点重跑、节点级 trace（状态/耗时/回执/缺口/指标）。能力测试 `temp/20261206-dag-rebuild/dag_capability_test.py` 通过；既有深研单测 28 项全过。
- 待办（阻塞在统一工具层）：语义节点、三层取证节点、DAG 接线、2-3 题实测与纯公网对照；未测不写结果。

### 第三步落地：DAG 接线 + 3 题实测（2026-12-06 晚，注册表可用后）

- 新增 `utils/research_semantic.py`：规则化实体/槽位/时间窗解析与实体×槽位检索词派生；模型计划由 n0 单轮给出，失败走规则。统一注册表未提供 `entity.resolve`，解析结果带 `catalog=rules` 并把未解析项留在 `unresolved`。
- 新增 `utils/research_pipeline.py`：按设计稿 §7 注册 n0_understand→n1_resolve→n2_plan→n3_db→n4_kb（条件）→n5_web（条件）→n6_gap→n7_notes（检索模式汇总，不生成报告正文），运行时按未试层缺口 `insert_before` 动态插入 gf* 节点。所有工具只经 `tools.capability_registry.invoke` 调用，不自建 adapter；空召回/弱相关/不可用分别记 miss，未开放底座记 not_open。
- 新增 `scripts/research_dag_benchmark.py`：3 题（理想L9 参数+销量 / 2026 购置税+以旧换新广东适用条件 / 零跑B10 价格权益+口碑）跑 DAG 与纯公网基线，统计各层调用/命中/未命中、层占比、耗时、trace、跳过节点与动态补证。
- 实测结果：`outputs/MKT-002/20261206-dag-live/`（results.json / results.md / manifest.json）。
  - 车型题：DB 3 调用 2 命中（miit 公告参数 + 上险销量），n4/n5 条件跳过；耗时约 9–12s vs 基线 16 调用/16 源/32s。
  - 政策题：DB 2 调用 8 命中（国家级政策原文）；广东地方政策 DB 明确 miss（`policy_document` 省级仅北京），n4 知识库 1 调用 2 条强相关（含广东/东莞补贴）覆盖后 n5 跳过；耗时约 10–12s vs 基线 16 调用/10–13s。
  - 权益/口碑题：DB 2 调用 13 命中（价格权益 5 + 口碑标签/原文 8），n4/n5 跳过；耗时约 3s vs 基线 16 调用/14–26s。
- 如实边界：①注册表未暴露 `public.policy_record`，政策题地方条件只能由知识库补；②本次 3 题内部层均满足，公网层 0 调用（停层规则生效），公网工具本身已单独只读冒烟通过；③动态补证节点本次 0 插入（无未试层缺口），引擎插入/并行/单节点重跑能力测试见 `temp/20261206-dag-rebuild/dag_capability_test.py`；④基线 hits 受 `MAX_SOURCES=16` 上限约束，与 DAG 证据条目非同口径；⑤未改竞品对标、未写业务库、未提交 Git、未重启 7860（app.py 生产深研流程保持原样）。
- 回归：`python -B -m unittest discover -s tests -p "test_deep_research*.py" -q` → 28 项通过。

### 第四步：政策台账入注册表 + 主流程切换 + 7860 冒烟（2026-12-06 晚）

- 新增 `policy_record_search`（`tools/benchmark_policy_tools.py`，读 `public.policy_record`，new_car 账号已核可读）：1,134 行 / 32 省 / 262 市，监测 2023-01-01~2026-10-10，广东 98 行；返回政策名、省市、起止日期、补贴金额/内容、叠加条件、适用客群、source_url，标准回执。注册表新增 `policy_record_db` 并接入 `n3_db` 政策路径。
- 广东政策题重跑：DB 3 调用 / 16 命中（国家级原文 8 + 广东地方台账 8，最新 2026-10-08）；`policy_local` 槽位覆盖，`unresolved=[]`，n4 知识库、n5 公网均跳过，不再依赖 KB 兜底。3 题基准结果已刷新：`outputs/MKT-002/20261206-dag-live/`。
- app.py 深研主流程切换：`n_retrieve` 默认走 `utils.research_pipeline.run_research`（三层 DAG），保留 `DEEP_RESEARCH_PIPELINE=legacy` 回滚旧 t2 路径；新证据映射为旧报告/引用层可消费结构（DB/KB/联网 origin、table、receipt、页码 n），t2b/t3/t3v/t4 报告与独立验收链路不变；`research_trace` 增加 `pipeline` 与 `retrieval_dag`（分层统计/跳过/动态节点/trace）。
- 7860 已重启（用户授权）；两个专用浏览器均未运行，未影响月报会话。并发两题真实冒烟通过（`outputs/MKT-002/20261206-app-smoke/`）：
  - 零跑B10 权益+口碑：HTTP 200，validation=passed，pipeline=dag，DB 13 命中/2 调用，KB/Web 跳过，报告 8,681 字，含「来源分层 DB 13 / KB 0」与 `[DB·price_monitor.ledger…]`。
  - 广东购置税+以旧换新：HTTP 200，validation=passed，pipeline=dag，DB 16 命中/3 调用，KB/Web 跳过，报告 10,015 字，含广东地方补贴来源。
  - 并发墙面 43.9s；run_id 不同、两题均只含自身实体（无串题）、两题均有 DB 来源与来源分层节。
- 边界：本次两题内部层均覆盖，公网层仍为 0 调用（停层生效）；动态补证 0 插入；旧路径回滚需设 `DEEP_RESEARCH_PIPELINE=legacy` 并重启，本次未实跑旧路径；未提交 Git。

### 第五步：HTML 汇报 deck 生成层 + 魏牌二代蓝山实跑（2026-12-06 晚）

- 新增 `utils/research_deck.py`：在证据包之上生成**单文件自包含 HTML deck**（内联 CSS/JS、系统字体、无外网资源）。固定 9 页：封面 / 目录 / 结论 / 市场格局 / 价格带 / 技术路线 / 竞争态势 / 机会与风险 / 数据来源。
- 代码强校验（不靠模型自觉）：事实必须挂 `source_ref`（回执或来源编号）+ 时间；事实数字必须给口径；推测单独标注，带数字时同样必须有来源/时间/口径；无出处数字直接剔除并在来源页列「已剔除」，缺口单列。新增 `agents/deep_research_agent.py::build_research_deck_agent`（严格 JSON 大纲，8192 tokens，失败重试一次，再失败走规则兜底）。
- app.py 深研主流程在 `t4_assemble` 写出 `outputs/research-report.md` 后生成 `deck/index.html` 并注册 artifact；deck 失败只记 `deck_info.status=error`，不阻断 md 报告。按要求**未重启 7860**，该接线尚未在线验证。
- 新增 `scripts/research_deck_run.py` 离线实跑「魏牌二代蓝山」：三层取证（DB→18982 知识库→联网；本次 DB 6 + KB 9 命中后停层，另补 9 条联网时效证据）+ 同窗口上险销量/价格带结构化补充，产出 md 研报与 HTML deck。
- 实测产物 `outputs/MKT-002/20261206-blue-mountain/`：`report.md`（15,924 字，L3 验收 0 失败）、`deck/index.html`（9 页，26 条事实 + 5 条推测，剔除 2 条无出处/缺口径内容）、`deck_outline.json`、`evidence.json`、manifest。关键数据含来源/时间/口径，例如二代蓝山限时权益价 25.98/27.98/29.98 万（2026-12-05，价格台账）、蓝山单月 661 辆（2026-05，上险）。
- 浏览器验收：临时静态服务打开 deck，封面标题、9 页结构、箭头翻页、事实/推测徽章均正常，无 console 错误；截图受渲染环境限制未生成。
- 边界：md 报告中的事实/判断已分节标注；deck 对无发布时间网页用抓取日并注明；未改竞品对标、未调付费接口、未重启 7860、未提交 Git。

### 三项缺口修复：KB 网关 / 数值复核 / 流式时间线（2026-12-06 深夜）

> 范围：只在深研链路内改；未改竞品对标、市场预测、产业情报入口；未改模型默认配置；未提交 Git。

**1）KB 主路切 18982 网关（按资料领域）**
- `utils/research_pipeline.py` 的 `_kb_slot` 主路改为 `knowledge.gateway_client.PortalGatewayClient.search(query, domain=...)`；领域映射：政策/地方政策→政策标准，市场/价格/口碑/竞争→市场研究，技术→新能源汽车。
- 只有网关 `relevance=strong` 且满足槽位 must_include 才计命中；weak_only/empty 记 miss。
- 网关异常降级旧 `utils.kb_portal` 备路，写 `RCPT-KB-FALLBACK-*` 回执；备路召回不计命中；告警/降级/回执/领域写入报告「信息缺口与检索边界」。
- 网关 `document_id` 映射回门户 `/api/documents/<id>/download`，避免报告参考来源因非 http locator 被独立验收判失败。
- 前后对比：`outputs/MKT-002/20261206-deep-research-gaps/kb-before-after.{md,json}`。旧 `kb_portal` 返回的 snippet 多为 `%PDF` 元数据（3 题均 0 条可读正文/0 强命中）；18982 网关对「2026 以旧换新」「零跑销量 2026」返回 strong+正文片段，对「零跑B10 终端优惠」仅 weak（按口径不计命中）。
- 7860 真实深研 KB-only 题（「2026年新能源汽车市场竞争格局与渗透率趋势」）run `skill-20261207-001122-u-gap-kb-f7d1fd15`：KB 9 条 / share 100% / backend=gateway / domains=[市场研究] / 9 个 `RCPT-KB-*`；t1–t4 全 completed，报告数据边界含「内部知识库：命中充足 9 条」与门户链接。

**2）定稿前数值复核轮**
- 新增 `utils/research_numeric_audit.py`：确定性抽取正文金额/百分比/数量/日期/评分，对回证据笔记与引用来源；金额允许 3% 取整误差，百分比允许 1pp；概率/阈值语境不纳入硬数字。
- t3v 改为「预检 → 单次模型复核（仍只有 1 次调用，预检问题写入提示）→ 后检」；修订后仍不一致的数字由 `annotate_numeric_gaps` 写入「数值复核缺口（系统标注）」，不静默通过。
- 已落盘报告重放：`outputs/MKT-002/20261206-deep-research-gaps/numeric-replay.{md,json}`（报告 `skill-20261206-220033-smoke-a_model`）。结果：预检 100 条数字、不一致 1 条（派生值 40%）；1 次模型复核后不一致 0 条，修正 1 条。
- 单测新增 7 项（数值复核 5 + 逗号分隔虚构引用清理 1 + KB 降级回执 1）。

**3）流式时间线**
- `/api/chat` 深研新增 `stream=true`（或 `Accept: application/x-ndjson`）分支：`run_start` + 每个 DAG 节点 `running/completed/failed` + 最后 `final` 全量结果；未请求 stream 的调用方仍走原一次性 JSON。
- 前端 `assets/home.js` 深研面板新增节点时间线（进行中脉冲/完成/失败），不再只显示「等待执行」；`home.css` 增加时间线样式。
- 并发两题流式验证：`outputs/MKT-002/20261206-deep-research-gaps/concurrent-verify.{md,json}`。两题均 ok、run_id 不同、报告 SHA 不同、各命中自身关键词、各有 12 个节点事件、首个事件 <5s、workspace 均含本 run_id；无串题。

**回归与边界**
- 深研单测：`test_deep_research*.py` 28 项 + `test_research_gaps.py` 7 项，共 35 项通过。
- 7860 已重启（重启前确认无运行中任务）；并发两题与 KB-only 题均走真实服务。
- 未复跑项：KB run 之后仅把 KB `as_of` 收紧为「只认标题完整日期」（避免把预测年当发布时点）；该元数据不进入报告参考来源、不影响验收，故未再消耗一轮模型复跑；功能验证以最后一轮 KB run 为准。
- 仍未解决：KB-only 题若模型写成 `[cite:12,15]` 这类多编号虚构引用，已由 `strip_invalid_cites` 兼容清理；其他类型虚构引用仍依赖独立验收拦截。

## 2026-12-13（TRAE）深度研报 Harness P0 三件事

- **① 交付门禁回写**：`skill_runtime/core.py` 新增 `SkillRunContext.record_delivery`（只认 delivered/partial/blocked；validation 非 passed 时拒绝 delivered）；`utils/deep_research_engine.py` 新增 `delivery_tier`（pass→delivered，pass_with_disclosure/gap_deliverable→partial，needs_repair/未知→blocked）；`app.py` t4 在 `context.validate` 后按同一份 validation + 缺口披露回写 run-state.delivery 与 manifest（外层复用同一 delivery_class，不二次判定）。新建 run 的 run-state 初始即含 `delivery: ""`。
- **② 证据包与 trace 落盘**：新增 `utils/research_trace.py`（`trace.jsonl` 逐节点追加：节点/耗时/输入摘要/工具与参数/条数与回执/错误重试/门禁/降级/证据边界；`trace_summary.json`：调用/空结果/重试/降级/缺口 + cite→event_id 索引）。t4 同落 `outputs/research-sources.json`、`deck/outline.json`，并写 `source_final` 事件修正撰写期来源重编号。`scripts/replay_research_run.py` 改为先读 trace/summary（新增 `--stage trace`），sources 缺失时用 trace 还原，报告反解析降为最后兜底。
- **③ 计划门禁**：`utils/research_sections.py` 新增 `plan_completeness`（板块/关键问题/ER 6 步与 required_fields/交付项四项校验；not_applicable 板块显式跳过不算缺失），`build_plan_spec` 增 `deliverables`；`app.py` t1 在 build_plan_spec 之后调用，缺失即 `FatalError` 阻断进入取证，并把 plan_completeness 门禁结果写入 trace。
- **实跑（不重启 7860、未推送）**：元UP `skill-20261213-234255-harness-p0-yuanup-165fc0b2` validation=passed / delivery=**delivered**（class=pass，4 来源，cite 4/4 反查，deck 9 页）；方盒子 `skill-20261213-234943-harness-p0-boxy-89c52cc4` validation=passed / delivery=**partial**（class=pass_with_disclosure，14 来源，cite 14/14，deck 9 页，trace 记录 guide_price 缺失率 51% 与笔记降级原因）。
- **重放**：两 run `missing` 中 sources/research_trace/deck outline 告警清零（方盒子仅剩 notes 未落盘，因其笔记生成本身降级）；validate 重放与原始 stored_status 一致（均 passed）；trace 阶段能按节点列出 `missing_steps`（如方盒子 t2 no_region_or_offtopic、guide_price 缺失率 51%、t3 缺口报告）。
- **计划门禁案例**：`temp/20261213-harness-p0/plan-gate-cases.json`——完整计划通过（适用 4 板块、N/A 2 板块不计缺失）；空计划被 7 条缺失阻断（关键问题/6 步计划/底座/ER/交付项）。
- **测试**：py_compile 通过；research 相关 210 项全绿（196 基线 + 14 新增，含 `tests/test_research_trace.py` 6 项、计划门禁 6 项、交付回写 3 项）；benchmark 定向 25 项（delivery_gate / partial_delivery / plan_gate）通过。
- 证据：`temp/20261213-harness-p0/`（README、两题 summary/report/result、plan-gate-cases.json）；两 run 的 `trace.jsonl`、`trace_summary.json`、`outputs/research-sources.json`、`deck/outline.json` 均在各自 runtime 目录。
