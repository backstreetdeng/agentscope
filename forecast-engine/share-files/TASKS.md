# HelloAgent 研发任务索引 · V2.0

全项目复用此清单，当前值班 AI 负责维护；共同规则见 [AGENTS.md](../../AGENTS.md)，最近交接见 [HANDOFF.md](HANDOFF.md)。此处只列已纳入该研发清单的事项，不代表穷尽项目全部业务需求。

## 当前值班与交接

- 当前写入方：无（2026-11-17 预测线任务盘点收口后释放）；下一步按 CHRONOS-004 工程加固开工，接续顺序见任务索引。
- 交接状态：Chronos-2 可在主服务、独立预览及 CLI 内运行；按用户要求已启动仅本机监听的 7860 主服务并实测。业务精度和用户验收仍待完成。V2.0 规则终版已提交推送（`d078967`），本任务未提交。2026-11-02 用户确认市场板块新增竞品对标能力并立项 MKT-001（不沿用预测引擎前缀，MKT 系列自 001 起），需求文档 v0.1 待评审。
- 工作原则：同一时刻一个 AI 写代码及共享状态，文件不同也不自动构成并行许可；本记录不是操作系统锁。额度不足或用户需要切换时，接班方读取 TASK/HANDOFF 和 Git 后继续。

## 任务索引

| 任务 | 状态和验收范围 | 当前执行 / 下一步 | 任务文件 |
| --- | --- | --- | --- |
| CHRONOS-001 | 模型边界及本地 CPU 离线回归已验收；业务精度、网页/API/Agent 集成未验收 | 已完成本范围；后续实际需求由当前值班 AI 接续 | [TASK.md](tasks/CHRONOS-001/TASK.md) |
| CHRONOS-002 | 第一阶段功能开发及技术验证已归档；真实数据回测参考门槛未达，业务精度和用户验收未完成 | 保留历史记录和遗留问题，业务验收按后续安排继续 | [TASK.md](tasks/CHRONOS-002/TASK.md) |
| CHRONOS-003 | 第一阶段技术验证收口（2026-11-17）；SARIMAX 与油价试验结论已记录，真实业务精度未验收 | 不再承接新开发；剩余口径决策转 CHRONOS-006，历史记录与证据保留 | [TASK.md](tasks/CHRONOS-003/TASK.md) |
| CHRONOS-004 | 市场预测工程加固（阶段 1）：source 过滤、目标年参数化、WAPE、回测记分卡、事件评审、口径标签；待开工 | 下一步开工 T001 → T006，按 TASK.md 步骤表逐项验收 | [TASK.md](tasks/CHRONOS-004/TASK.md) |
| CHRONOS-005 | 分省×动力数据接入与回测（阶段 0/2）：T001 完成；T002/T003 部分完成（2026-11-18 七字段 2024-01~2026-10 已接入，截止月 2026-10） | 补 T002 独立长表口径确认，再开 T004–T006 | [TASK.md](tasks/CHRONOS-005/TASK.md) |
| CHRONOS-006 | 口径决策与业务交付（阶段 3/4）：年度区间 A/B/C、广东插混、增程、批发、point-in-time；待业务决策 | 先做 D001/D002 量化对比，再出决策记录与交付包 | [TASK.md](tasks/CHRONOS-006/TASK.md) |
| CHRONOS-007 | 外生变量数据线（阶段 1）：T001 上市事件表与验证已完成（结论：当前形态不值得当总量外生特征）；T002 来源清单 13 条（自动 5/半自动 3/人工 5）；T005 events.csv 补来源 | T003 价格指数入库、T004 上市前瞻日历可独立开工；不改生产模型 | [TASK.md](tasks/CHRONOS-007/TASK.md) |
| CHRONOS-008 | 分省 × 动力实测记分卡与训练窗口对照（只读）：T001 124 格记分卡已完成（34 个月明细）；T002 四窗口对照已完成（分省层 36/60/全历史与 h=12 取不到）；T004 新明细 58 个月验收通过（加总与全国差异 0）；T005 已入库 `public.forecast_province_powertrain_monthly` 69,126 行并提供一条命令增量维护 | T006 用 58 个月重跑分省记分卡（含增程单独一类），新旧并存 | [TASK.md](tasks/CHRONOS-008/TASK.md) |
| MKT-003 | 竞品分析能力升级（用户洞察智能体，参照 AutoInsight 方法论）；现有系统审查与差距分析报告已完成；阶段一 P0-1「竞品对标流式化」完成（首个事件 1.8s、任务清单与工具流水实时可见、浏览器实测通过）；P0-2/3/4 待办 | TRAE：阶段一 P0-2 接入 BCI 已有能力 → P0-3 报告标准 → P0-4 So What 证据回溯 | [TASK.md](tasks/MKT-003/TASK.md) |
| MKT-001 | 竞品对标能力（市场板块新增）；**已接入**（skill-integration-standard 12 项全部满足：S0–S8 完成，引擎/数据工具/规则库/agent+API+页面/skill runtime 隔离运行+run_id 恢复+回放/独立验收全部落地；双引擎共存冒烟 + 真实模型执行验收 PASS；月报 git 零改动已核查） | 已完成 | [TASK.md](tasks/MKT-001/TASK.md) |
| MKT-002 | 深度调研能力（deep-research Skill，2026-11-06 用户确认立项）：确定性编排（模型仅 2 次受限调用，代码取证+引用清理+独立验收），双源搜索 any_search→tavily，端到端 78s/103s 验收 passed，单测 12/12，技能页+工作区入口已接 | 已交付（遗留 L01–L04 见 TASK.md） | [TASK.md](tasks/MKT-002/TASK.md) |
| BCI-001 | 竞品洞察线首个任务（数据源筛选 tab）；四类数据源与模板选择器，浏览器验收 39/39 通过，2026-11-06 首批入库 | 测试通过（待上线）；后续阶段与遗留以 [competitor_insight/BOARD.md](../../competitor_insight/BOARD.md) 为准 | [TASK.md](../../competitor_insight/tasks/BCI-001/TASK.md) |
| BCI-002 | 深访用户洞察档案模板两份（新能源 v1：8 组 43 维；用户洞察档案），浏览器验收 39/39 通过，2026-11-06 首批入库 | 测试通过（待上线）；后续以 [competitor_insight/BOARD.md](../../competitor_insight/BOARD.md) 为准 | [TASK.md](../../competitor_insight/tasks/BCI-002/TASK.md) |

**竞品洞察线（BCI 系列）自 2026-11-06 起采用独立任务制**：任务、看板、规范、交接统一在 [competitor_insight/](../../competitor_insight/README.md)，任务总表为 [tasks/tasks.md](../../competitor_insight/tasks/tasks.md)；本清单只保留指针，具体阶段与遗留不在两处重复维护。

CHRONOS-001 的 T001、C001 已关闭；C002 的 GPU、并发、资源及精确 revision 未验证。历史结果见原 [TRAE_REPORT.md](tasks/CHRONOS-001/TRAE_REPORT.md) 和 [CODEX_REPLY.md](tasks/CHRONOS-001/CODEX_REPLY.md)，这些文件不再是强制交接材料。

## 本次规则调整（无新任务编号）

- [x] 核对现有规则、Git 状态及既有任务。
- [x] 统一 AGENTS.md 与 V2.0 单执行者、平等接力规则。
- [x] 更新兼容入口、共享索引及交接摘要，保留历史任务和报告。
- [x] 检查文档链接、现行规则冲突、暂存区及受保护文件，记录交接并释放写入。

开发任务开始前在对应 TASK.md 记录步骤，执行中逐步更新；未完成任务不得通过另起编号绕过。用户此前要求新建任务编号/目录先获明确确认，此规则继续有效。用户授权的当前任务可直接接续，不需另一 AI 重新分派。

原有市场预测功能保留，Chronos-2 是独立能力。用户确认省份销量为零售、单位辆、插混含增程，并同意已出现月份的缺失省份/类别按零处理；四类小计不含燃料电池。数据及精度边界见 CHRONOS-002。未经授权不提交、推送或部署。
