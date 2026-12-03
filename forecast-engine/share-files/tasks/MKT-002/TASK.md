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
