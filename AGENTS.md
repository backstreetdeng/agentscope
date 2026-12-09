# Project execution rules

## 简洁沟通（用户2026-11-05明确要求）

- 中文结论先行，默认最多5个重点，按实际需要灵活增减，不机械凑数；一般300字以内，用户要求详细内容时例外。
- 多事项优先用“序号｜优先级｜结论/下一步｜负责人”一张短表，不用长串编号、嵌套列表和重复背景。
- P0当前必须解决、P1本阶段推进、P2可延期；每项写明Codex、用户或WorkBuddy/数据支持。无用户操作则明确告知。
- 技术分析和修复由执行AI承担，不将其转成用户决策；主目标不被非阻塞资料治理拖住，详细证据放已有TASK文档。
- 简洁不省略失败和验收边界，不把“读过汇总”写成“核验过全部底表”。简单问题直接回答，不强制套表。

## 统一规则入口

- 全项目开发规则以本文件为准；Codex 和 TRAE 平等执行 V2.0 轮班接力。开工先看 [任务清单](forecast-engine/share-files/TASKS.md) 和 [交接摘要](forecast-engine/share-files/HANDOFF.md)，只按当前工作需要查看源码及历史证据。
- 项目实际根为当前 checkout 的 myproject 仓库根。Codex 桌面项目可将其设为 Primary；从父工作空间启动时按父 AGENTS.md 路由到本文件。文件不可见时明确报告，不能假称已读、已同步或已合并。
- 旧的 Codex / TRAE 专属文件仅作兼容入口或历史参考；职责、读写及验收以本文件 V2.0 为准，不执行与 V2.0 冲突的旧规则。

## 硬性守则（检查项）

- **开工前读复盘 + 交结果前五项自查（用户2026-11-30定，硬性，优先级高于下列各条）**：每次新任务开工第一步读 [复盘-2026-11-30](docs/lessons-2026-11-30.md)。交结果前逐项自查，**任一项不过，不得标记完成**：①**消费方**——产出的表/文件有没有代码或人在读，没有就是没接上；②**产出区分度**——多份产物 SHA256 是否真不同，相同说明改动没生效；③**依赖封闭**——脚本引用的路径是否在项目内，在项目外换个环境就断；④**标注一致**——数据源卡/文档写的口径与表里实际内容是否相符；⑤**归因可追溯**——凡写「用户要求/决定/口径」必须有原话或时间戳，没有就改写成「执行方设定 + 理由」。设立理由：下列规则条文早已足够，2026-11-30 仍然大面积失守，根因不是规则不够，是**否定式约束不产生动作、没有卡点就靠自觉**。因此本条改为清单+卡点，不再增加新的「不许」。
- **没试过不许说不行**：模型或方案在目标维度（如分省层跑 Chronos-2、SARIMAX）未实际跑过之前，只能标「未验证」，或先跑最小验证再给结论。
- **没检索不许说没有**：库里没有不等于世上没有；缺数据先检索、采集、回溯，再谈缺口，不得拿「没有」当不做的理由。
- **缺权限先要授权**：权限不足时出授权语句找用户要，不得自行降级到有权限的 schema 建表。
- **先计划、再执行、后复盘（ReAct 循环）**：动手或派活前先写下要验证的假设、通过判据、失败怎么算，事中不改判据；只看数字不看感觉，接近门槛但没到就是没到；结果出来后主动反证一次，确认改善不是数据泄漏、采集伪影（覆盖度/口径漂移）或口径变更造成的假象；偏差回写记录供下一轮复用，不是报完就算。
- **数据时限与分排量口径（用户2026-11-25定，硬性）**：2022 年以前的数据**只作参考与交叉校验，不进生产**（不参与拟合、不进份额分母、不进对外结论）——理由是五年规划周期内市场结构变化过大，历史数据对当前判断的价值有限。生产分排量序列只用数据平台导出并物化的 `forecast-engine/share-files/tasks/CHRONOS-012/data/displacement_2022_2026_long.csv`（2022-01~2026-10，58 个月）；中汽协 205 个月分排量表（2005-02~2022-02）**降级为交叉验证用途**。两套数据不同源（重叠月份额差 3.2pp、衔接处 −4.05pp 假断点），**禁止跨 2022-03 拼接**；确需合并必须先做口径标定并留记录。份额分母统一用分排量合计（ICE+HEV+PHEV+EREV），纯电无排量不进分母，增程按发动机排量计入。
- **数据获取原则：能采集的绝不花钱采购（用户2026-11-26定，硬性）**：能采集出来的数据绝对不花钱采购；提「采购」之前必须先证明公开渠道采不到，并列出已尝试的入口与失败原因。预算优先花在 AI 服务（会员、积分、更强的模型）上，不花在买数据上。已作废的采购项：城市级指标数据 90–120 万（配额、中签率、竞价价本就是各市逐月公告，改采集）。
- **任务索引同步（用户2026-11-26定，硬性）**：任何任务新建或状态变化，必须在同一轮内同步 `forecast-engine/share-files/TASKS.md` 索引（任务编号、名称、状态、关键产物、最后更新）；任务收口时更新状态行。索引与各任务 `TASK.md` 不一致，视为未完成交付，不得留到下一轮补。
- **自主判断优先，只上报三类事（用户2026-11-26定，硬性）**：不要什么都问用户，能自己判断的自己定——方案取舍、版本对比、参数选择、实现路径由执行 AI 评估后直接定，必要时在 TASK.md 留对比证据，但不把决策推回给用户。只有 **需要数据库/生产授权、花钱采购、对外承诺** 这三类事才上报请示；其余自主执行并留痕。
- **用户归属表述必须可追溯（用户2026-11-30定，硬性）**：文档、协议、TASK.md、产出说明里出现「用户口径」「用户要求」「按用户意见」「用户指定」「用户决定」这类归属表述，必须同时给出可追溯的原话或来源（哪次对话、哪个文件哪一行、哪份材料）；给不出就不能这么写，只能写「执行方设定，理由如下：……」并交代依据。反向同样成立：执行方自己的取舍（窗口、参数、阈值、样本、锚、口径）不得包装成用户指令；二手转述和无法确认的归属一律按错误归因处理。反例：CHRONOS-013 的 28 个月结构窗被写成「用户口径」，用户从未说过 28 个月。
- **冻结判据前先算自由度与可检验性（用户2026-11-27定，硬性）**：任何估计在冻结判据（protocol）之前，必须先算清**模型参数个数、可用样本数（尤其 pre 期数）、残差自由度**，并逐个确认前趋势/安慰剂/主效应检验都有正的残差自由度。**参数个数 ≥ 可用 pre 期数时，该检验不可执行**，必须在冻结件里直接标注「检验不可执行」并改设计，不得等跑完才发现、再用 `nan` 或秩亏结果冒充判定。冻结件（protocol）必须显式写明：参数个数、pre 期数、残差自由度，以及每个关卡的检验可行性。反例：A3 是 27 参数对 26 期 pre，跑完才发现前趋势检验饱和（CHRONOS-012 `outputs/A3_results.md`）。

- **数据任务开工先读 DATA-STATUS.md（用户2026-11-30定，硬性）**：凡涉及销量、车型、政策、口碑、知识库的数据任务，第一步先读项目根 `DATA-STATUS.md`，读完再决定用哪张表、要不要提示用户数据过期。该文件由 `python scripts/data_pipeline.py status --write` 从 `external_data.data_source_card` + 实际表探测 + `consumed_by` 机器生成，`run --apply`/`refresh` 入库后自动重跑，**不得手改**；手写文档一定会过时，过时就成了新的坑。理由是每个会话历史隔离、新窗口不继承任何上下文，指望它翻历史既不现实也不可能翻全，所以共识必须落在固定文件里。判表看口径与覆盖，不看谁的时间戳更新：2026-08 截止的 8 款车表不如 2026-05 截止的 1,580 款表；批发（`external_data.car_model_sales`）与零售/上险不可互换。读到「过期 / 归属待定 / 无人使用」必须在开工说明里点出。
- **并发改同一文件先重读（用户2026-11-30定，硬性）**：同一仓库可能有多窗口/多执行方并行改动，后写会静默覆盖先写，没有任何提示。改共享文件（尤其 `tools/`、`agents/`、`app.py`、`assets/home.js|css`、`forecast-engine/ingest/`）前必须重新 Read 最新内容再 Edit；改完立即复测；发现被覆盖先报告再重写，不得凭旧记忆直接覆盖。

## 数据库结构现状（取数前先读）

- 3.146 `vectordb` 库的 schema 总览、账号权限边界（18 张表无 SELECT、行数为估算）与已知坑，先读 [vectordb 库现状](competitor_insight/docs/vectordb-schema-current-state.md) 再写 SQL；全量逐表明细与复跑脚本见该文首段链接。
- 数据源实时状态（口径/覆盖/最新月/应到月/消费方）以 [DATA-STATUS.md](DATA-STATUS.md) 为准；`data_pipeline.py status` 与 `/api/data-status` 同源，卡片源文件见 `forecast-engine/ingest/card_seed.py`，消费方声明见 `forecast-engine/ingest/consumers.py`。

## 原型与真实口径（用户2026-11-11、11-12 三次强调）

- 交互原型里的车型、数字、人名一律是**示例**，只用于说明交互与排版；不得写进任何口径、约束、结论、差异分析或"总根因"。
- 原型示例车（如埃安RT、小鹏M03、深蓝L06、MG07）不得列为"缺失数据""待补样本""须业务确认靶心"；系统靶心一律是页面当前选中的在库车型（零跑B10、铂智3X、iCAR 超级V23、海狮05、钛3）。
- 报告或页面的空态原因只能写"该车型无样本""该题项未采集""数据源未接入"，不得写成"缺原型那款车"。
- 对外文档必须提到示例车名时，就地标注"原型示例，非口径"。

## Development code graph and change verification

- For structural code exploration, use the installed `codebase-memory` skill. The graph project is `market-agent-web`, rooted only at `E:/AI/data/envs/helloagent/myproject`; never index the parent Python environment or migration materials.
- Follow [docs/codebase-memory-workflow.md](docs/codebase-memory-workflow.md). Start with `list_projects` / `index_status`; refresh the index when relevant files are changed or coverage is stale. A ready index alone does not establish freshness.
- Before changing behavior, identify the target symbols, trace relevant callers and dependencies, check all evidence paths with `check_index_coverage`, and read material source. Read/grep any missing, partial, excluded, or uncertain coverage. Dynamic registration and frontend events require source checks.
- After changes, inspect the actual Git diff (including staged changes and relevant untracked files), use `detect_changes` with an explicit comparison baseline, and run the checks appropriate to the affected behavior. Report commands/results, known baseline failures, coverage gaps, and any tests not run. Do not represent unrelated existing edits as changes from the current task.
- Keep indexing exclusions in `.cbmignore`. Never index credentials, browser profiles, raw business data, generated reports, dependencies or backups. Do not export graph snapshots into Git by default.
- The wrapper `scripts/codebase_memory.ps1` provides development queries and fixed-root refresh. It is not registered as a business Agent tool. Do not add the graph as a production request dependency or expose source access to ordinary business users.
- Static relationships and zero callers are evidence to investigate, not proof of runtime behavior, full impact, or dead code. Architecture decisions belong in versioned repository documents as well as any graph notes.

## Complete Skill integration

- Read and follow `docs/skill-integration-standard.md` before adding or changing a Skill integration.
- A Skill is an executable package, not injected `SKILL.md` text. The web agent must receive package-relative access to its manifest, references, assets, scripts, declared dependencies, tools, isolated run workspace, persistent task graph, checkpoints, and validators.
- Do not mark a Skill as integrated until a real representative task produces its required artifact and passes independent acceptance gates.
- Preserve capability parity: if Codex can execute a packaged asset or script that the web agent cannot access, the web integration is incomplete.
- Never claim completion from model prose alone. Completion comes from persisted task state, observable tool evidence, required artifacts, and passing validators.

## Provider credentials

- 用户当前指定智能体界面只开放两个模型：`deepseek_flash`（deepseek-v4-flash）与百炼 `bailian_token_plan`（qwen3.8-flash，OpenAI 兼容地址 `https://maas.qianwenaiapi.com/compatible-mode/v1`）。默认全部走 `deepseek-v4-flash`；Pro 不得自动路由，仅 `model_routing.allow_complex_upgrade=true` 或显式 `requested='deepseek_pro'` 时可用。禁止继续调用 MiniMax。模型选择遵循 `utils/model_routing.py`，不得擅自回退到未授权提供方。
- 当前 `.env` 中 `DASHSCOPE_API_KEY` 存放的是用户提供的 DeepSeek 凭证，只允许发送到已核实的 `api.deepseek.com`。这是历史变量名，不代表凭证仍属于阿里云；不输出、不复制或提交真实值。

- Credential products are not interchangeable. A Zhipu Coding Plan credential is not a BigModel Open Platform API key and must not be sent to the standalone AgentScope web agent endpoint.
- Keep unavailable providers disabled and show the exact product-scope limitation. Enable a provider only after a compatible API credential passes a real preflight request.
- For Alibaba Cloud Model Studio, a workspace/pay-as-you-go API key paired with its workspace-specific `compatible-mode/v1` Base URL may be used by the web backend after a successful chat-completions preflight.
- The user has explicitly authorized a local webpage validation using an Alibaba Cloud Token Plan key (`sk-sp-`) and `qwen3.8-flash` over the OpenAI-compatible endpoint `https://maas.qianwenaiapi.com/compatible-mode/v1`. Keep it isolated to the local service, record the actual result, and do not claim production eligibility from this validation alone.

## Monthly-report browser session

- 用户2026-11-05明确：网页验收只使用 Codex 内置浏览器，不使用 Computer Use 操作用户的 Chrome、Edge、其他外部浏览器或 Windows 桌面，不抢焦点、不接管用户工作窗口。内置浏览器失败时记录限制并继续可用的接口/离线检查，不擅自切换到用户浏览器；既有月报会话仅按下列保护规则保留。

- Treat the visible Chrome profile at `runtime/monthly-report-browser-profile` as a durable business session after the user completes SMS authentication.
- Never close, kill, relaunch, or replace that dedicated browser merely to restart the web service, retry a tool call, diagnose a task, or end an agent turn.
- Before restarting port 7860, check whether the dedicated browser is running. If it is, preserve it and do not restart the owning service unless the user explicitly authorizes losing that live browser session.
- A browser profile directory or Cookies file existing on disk does not prove that the authenticated session is still valid. Verify the visible BI page without reading credentials.
- After a successful BI-page verification, persist only non-sensitive evidence: Windows account, dedicated profile path, verification time, BI URL, and report month. Never persist copied cookies, passwords, SMS codes, or tokens.
- On a later natural reopen, verify whether the same Windows account and profile return directly to the BI page. Report `login session not restored` when the site redirects to authentication; do not misreport that state as `cards not loaded`.
- Do not close a live dedicated browser merely to test persistence. Perform close/reopen verification only after the user explicitly approves that controlled test or when the browser has already been closed naturally.

## 根目录、文件落点与执行纪律

- 本项目根目录为 `E:/AI/data/envs/helloagent/myproject`。父目录是 Python 环境及其他项目所在位置，不得当作本项目根目录扫描、安装依赖或写入业务文件。
- 执行前确认工作目录、Git 状态和适用的 AGENTS.md；记录本任务改动边界，不覆盖、回退或顺带提交已有改动。
- 根目录仅保留入口、现有页面、依赖清单、项目说明及配置。新增脚本、截图、日志、备份和报告必须进入下表指定目录；现有入口迁移需先核对调用路径。
- 文件落点、清理分级和当前盘点见 [docs/directory-hygiene.md](docs/directory-hygiene.md)，后续任务开始前遵循此约定。
- Python 使用父环境的 `Scripts/python.exe`；执行命令显式指定工作目录，脚本根据自身位置解析项目根路径，禁止新增本机绝对路径。
- 常规启动使用 `start_agent.cmd` 或 `scripts/start_agent.ps1`；启动脚本可能重启服务，不作为整理文件时的验证手段。遵循上文月报浏览器保护规则。
- 一次性任务写入 `temp/<YYYYMMDD>-<task>/`；需复用的开发脚本放 `scripts/`，服务器发布/导入/修复放 `ops/`，测试放 `tests/`。脚本应说明输入、输出与副作用，默认不发布、不删除业务数据。
- 日志放 `logs/`，交付物放 `outputs/<task>/<run-id>/`，截图放同次输出的 `screenshots/`；运行状态和浏览器资料放 `runtime/`，稳定业务数据放 `data/`。不得仅因未被 Git 跟踪就视为垃圾。
- 用 Git 保存源码历史；确需文件备份时放 `backup/<YYYYMMDD>-<task>/`，附来源路径和恢复方法，不再在源文件旁生成 `.bak*`。
- 清理先列清单、核查引用与运行占用；归档使用显式路径、保留哈希清单且不覆盖目标。永久删除、业务数据/会话资料清理须获得针对该范围的明确授权。禁止直接执行 `git clean -fdx`、批量删除 runtime 或按文件年龄一刀切删除。
- 验证应与改动相称；目录整理核验清单、哈希和 Git 差异，行为变更再执行对应测试。交付时说明已整理项、保留项和待处理风险。
- 根目录白名单以 `docs/root-files.json` 为准。不得把单次任务的 `.log`、截图、脚本、报告、HTML 试稿或备份直接写入根目录；新增例外必须说明入口必要性并同步更新规则。
- 开始单次任务先确定 `task_id` 与输出位置。`outputs/`、`temp/`、`backup/` 的任务目录要写 `README.md` 或 `manifest.json`，记录用途、来源、重建命令、是否可清理和恢复方法；模板见 `docs/artifact-manifest-template.json`。未知用途文件标记待核实，不能靠后缀或日期删除。
- 新页面放 `pages/` 并接入路由；现有根目录页面按白名单保留，迁移必须同步修改调用方、测试和生成器。业务 Python 仍按现有模块分工，辅助脚本放 `scripts/`，不得将所有 `.py` 按扩展名混放。
- 每次任务交付前，从项目根目录执行 `../Scripts/python.exe -B scripts/workspace_hygiene.py`。发现新增根目录杂项时先归位；检查器只读，不会清理文件。引用与会话安全规则继续适用。

## 持续执行与结束门禁（轻量 Harness）

- 任务启动、子聊天返回、单项测试通过都不是整体完成。执行者按现有 TASK.md 的验收项持续推进；仍有可自主完成步骤时，不以“后续继续”结束开发回合。
- 用户授权后台执行时，协调聊天负责在当前活动回合内检查执行聊天的实际状态和结果。发现提前结束且有可执行剩余项，应续接同一聊天；不得只分配、不复核，也不得把 idle/completed 聊天状态当作业务完成。
- 部分受限只阻塞依赖它的步骤：例如不能安全重启主服务，仍应继续隔离预览、CLI回测、源码修复和隐私验证。记录具体失败证据、已尝试替代方案及真正需要的外部条件，不反复让用户催促。
- 结束前逐项核对：验收项及对应证据、尚未完成项、实际运行的进程/聊天、下一步及负责人。仅在授权范围完成、真实外部阻塞、用户要求暂停或实际额度/环境限制时结束；未完成须明确原因并保存检查点，不能宣称正在后台运行。
- 任务进度保存至既有 TASK.md / TASKS.md / HANDOFF.md；不为执行治理新增任务编号或重复管理平台。当前回合结束后不能保证继续监测，不声称有不存在的常驻看护；不创建定时自动化代替一次任务的持续跟进。

## Codex + TRAE 轮班接力 V2.0

- 两者均为平等开发者，可承担前端、后端、AgentScope、Workflow、Skill、MCP、模型及集成；不固定模块归属。优先 Codex，额度不足或用户需要切换时由 TRAE 继续，反向亦然。执行者直接开发、测试和修复，不因角色要求另一方逐项审查。
- 同一时刻仅一个 AI 负责项目代码和共享状态写入；当前执行者维护 TASKS.md / HANDOFF.md，其他 AI 不同时写入。交班先停止写入并释放，再由接班方接手；只读检查可进行。共享文档是协调记录，不是技术锁。
- 既有 [forecast-engine/share-files/TASKS.md](forecast-engine/share-files/TASKS.md) 和 [HANDOFF.md](forecast-engine/share-files/HANDOFF.md) 是全项目共用的状态入口；沿用原位置避免产生第二套清单。当前执行者更新进度、遗留问题及交班信息，不需重复创建任务目录或多轮分派。
- 已授权的项目任务在执行前，由当前执行者在该任务既有 TASK.md 中拆分具体步骤，标记待做、进行中、完成或阻塞；完成每一步及时记录结果、必要测试和下一步，执行较长步骤前记录当前进展。接班时直接读取该文件、交接摘要和相关 Git 状态，不依赖聊天记录。突发中断时 HANDOFF 可能尚未更新，结合已保存的 TASK.md 与代码状态核实。纯只读咨询不为形式建立任务；若必须新建任务编号或目录，仍先获得用户确认。
- 交接只记录当前任务/进度、已修改文件和 Git 提交或未提交状态、测试结果、未解决问题、下一步。接班以当前代码和交接记录为依据，按需核对 Git，不重做已完成工作或重复讨论既定架构。
- 除用户明确要求，不对每次交付强制跨 AI 审查。当前执行者验证自己的修改；关键里程碑、跨模块集成和正式发布前组织统一验收，业务功能由用户验收。测试未通过或证据不足不能标记相应范围验收通过。
- 新建任务编号/目录先经用户明确确认；同一既有任务可直接接续，不得靠拆号绕过未完成项。用户明确要求先确认的业务或重大决策遵照执行。
- 保持原有市场预测功能；Chronos-2 为新增独立能力。重大架构重构、数据库破坏性变更或删除既有功能前取得用户确认，普通实现由当前执行者判断。先检查 Git 状态，保护已暂存、未暂存及未跟踪成果。
- 保存历史任务、报告与既定验收范围；历史 V1 主从分工、固定文件写入方和强制互审已被 V2.0 取代。非必要不修改旧报告，不做大规模迁移、清理或重复安装。
- 未经授权不提交、推送或部署；不使用 `git add .` 混入其他工作。继续遵守上文凭据、浏览器、业务数据和目录规则。
