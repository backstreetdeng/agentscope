# 文档 vs 代码 事实核对审计（2026-11-30）

- 方式：以文档为清单向下验证；只读，未改任何代码/配置/数据。
- 基线：工作区当前状态（git 未提交改动不视为已生效；产物按磁盘实际文件与 forecast_runs 实际行核对）。
- 结论先行：**"三情景完全相同"、"评审门"、"竞品对标的 DAG 运行载体"三处仍存在文档与事实不一致；另发现市场战略 agent 调用根本不存在的工具名。** 单测通过不作为证据，以下判定均来自代码路径与落盘数据。

---

## A 类：文档有、代码无（按对外结论影响排序）

| # | 声称原文（文件:行） | 对应代码/事实 | 判定 | 影响对外结论？ |
|---|---|---|---|---|
| A1 | "本 Skill …运行载体为竞品对标研究引擎（utils/benchmark_research_dag.py）"（skills/competitor-benchmarking/SKILL.md:16） | 只有网页流式入口走 DAG（app.py:5193、5234-5245）。定时/自动化入口 `automation/executor.py:57-60` 调 `run_agent_once("competitor_benchmark")`（app.py:5416），该分支**不调用** `run_benchmark_evidence`，只跑 ReAct。另 DAG 工具白名单只有 miit/reputation/web，不含 sales/policy（agents/benchmark_agent.py 的 `build_benchmark_dag_tools`）。 | 部分不成立 | **是**：定时生成的竞品报告没有 DAG 账本，证据强度与网页手动生成不同，外部无任何标识。 |
| A2 | "web_search_local… web_search_exa… web_search_tavily… web_reader_local… web_reader_firecrawl"（agents/market_strategy_agent.py:47-56）；首页同样展示这些插件（home.html:1799/1807/1823） | 工具注册表里实际是 `any_search`、`tavily_search`、`agent_reach_search`、`web_fetch`、`playwright_scraper`、`firecrawl_scraper`（tools/custom_tools.py:159/242/378/461/628/723）。`web_search_*`/`web_reader_*` 全仓仅出现在测试样例、文档和上述提示词，未注册。 | 不成立（吹牛） | **是**：市场战略 agent 每轮先尝试 3 个不存在的搜索工具，再回落；最容易的结果是直接告诉用户"无法获取外网资料"，而页面工具清单显示这些"插件"可用。 |
| A3 | "验收：scripts/validate_matrix.py 通过才算交付…报告另过七段结构门禁（缺段/空段即不通过）"（SKILL.md:91） | `benchmark_report_check` 只在报告生成后计算 `passed` 并打标签（app.py:4962、5362）；流式入口无论 passed 与否都照常输出最终答案（app.py:5356-5390）。定时入口虽把状态写成 `failed_acceptance`，但仍保存并交付 answer.md（automation/executor.py:87 起）。 | 名不副实 | **是**：不达标的报告仍会到达用户，只是带一行提示；"不通过"≠"不交付"。 |
| A4 | "来源为空一律标 unreviewed，不参与 base P50；上述 7 条均不进入默认 base 预测"（forecast-engine/data/events-review.md:3、28） | 当前 events.csv 中 **57/59 行 evidence_url 非空**，按 `is_reviewed` 全部进入 base（events/adjust.py:61-86、136-142）；且这 57 条是 `export_events` 用 `config/evidence_map.json` + 政策库**自动回填**的链接（events/export_events.py:15-16、45、139-175）。events-review.md 表里的事件 id（如 `nev_tax_half_2026_27`）与当前 CSV 的 id 已不一致。 | 不成立（文档已过期） | **是**：文档说"7 条未评审不生效"，实际 57 条已自动标 reviewed 并进入生产 P50。 |
| A5 | "L2：≤10 次检索、≤28 研究节点"（SKILL.md:34） | 网页入口实际传 `max_nodes=24`、`max_waves=4`（app.py:5242-5244）；DAG 默认 28（utils/benchmark_research_dag.py:238），但被入口覆盖。检索次数没有程序化上限，只有提示词约束。 | 数字不符 | 中：预算/覆盖度声明不可信，实际节点更少。 |
| A6 | "FAILURE_PATTERN 覆盖 `web_search_*`/`web_reader_*`"（tasks/MKT-001/TASK.md:35） | 实际覆盖集合是 `any_search/tavily_search/agent_reach_search/web_fetch/playwright_scraper`（utils/benchmark_research_dag.py:31-50）。 | 不成立（同名工具本就不存在） | 低：效果等价，但说明核对是按假想工具名做的。 |
| A7 | AGENTS.md 硬性守则"任务索引同步、用户归属可追溯"（AGENTS.md:17-28） | 全仓仅 `scripts/workspace_hygiene.py:18-56` 检查根目录文件归类；**没有**脚本校验 TASKS.md 与各 TASK.md 一致，也没有扫描"用户口径/用户要求"出处。 | 无对应检查点 | 中：流程约束靠自觉，实际已出现 A4/A6 这类过期文档。 |

---

## B 类：名不副实（行为与描述不一致）

| # | 声称 | 实际行为 | 差在哪 | 影响 |
|---|---|---|---|---|
| B1 | 三情景 base/bull/bear 基于不同系数（CHRONOS-009 TASK、场景文档） | 代码已能区分（adjust.py:122-194；run_forecast.py:102，59 条中 57 条过门）。国家三份 CSV 已于 2026-11-30 16:11 重跑且确实不同（12 个月 total_p50 合计：base 18,332,136 / bull 19,634,336 / bear 17,266,698）。但**对外档案仍相同**：`forecast_runs` 中 data_cutoff=2026-10 的 base/bull/bear 总量均为 98,171,684（created 2026-11-26，未随 16:11 重跑更新）；`outputs/province_forecast_{base,bull,bear}.csv` 三个 SHA256 完全一致、停留在 2026-11-26。 | 代码修了，DB 档案与省层产物没重算，且文件与库不一致 | **是**：页面若读 DB/省层，三列数字仍相同；若读国家 CSV，则与历史档案对不上。 |
| B2 | "`evidence_url` 非空 = 已评审"（events-review.md:3） | `export_events` 自动从政策库回填 evidence_url（export_events.py:15-16、139-175），`is_reviewed` 只判断字段非空（adjust.py:61-86）。页面也据此显示 `reviewed`（integrations/forecast_engine_web.py:38）。 | "有原文链接"被当成"已人工评审" | **是**：57 条系数未经人工复核即进入 base P50，页面还标成 reviewed。 |
| B3 | "两层保证：分省加总==全国；省内五类和==省总量"（run_province.py:4） | 只计算并打印（run_province.py:79-103），无论 `ok`/`row_diff` 是否通过都写 CSV（:91）；没有 assert/raise/阻断。 | 保证=打印，不是门禁 | **是**：分省恒等破了也照常出数，外部无告警。 |
| B4 | "模型仅 2 次受限单轮调用"（tasks/MKT-002/TASK.md:11-14） | 引擎有规划、笔记、成文 3 次模型调用；同一文档 :58 也写"新增第 3 次"（utils/deep_research_engine.py）。 | 文档内部矛盾 | 低：配额/合规描述失真。 |
| B5 | "单元格 confirmed = ≥3 独立来源；`validate_matrix.py` 通过才算交付（含证据一致性）"（SKILL.md:91、106） | `validate_matrix` 只校验 schema/P0/价格阶梯（utils/benchmark_validation.py）；不统计每格来源数，"≥3 独立来源"只写在提示词。 | 质量门槛没有代码实现 | **是**：矩阵可标 confirmed 而实际单一来源。 |
| B6 | "模型只提问与解读，工具回执才是证据"（SKILL.md:16） | 最终报告由 ReAct 模型在 DAG 之外撰写（app.py:5270-5390）；DAG 对结构化 DB 行是直接接纳，不经模型（benchmark_research_dag.py:584-627）。 | 表述过强 | 中：报告结论并非全部可回溯到账本。 |
| B7 | "预算耗尽必须显式声明，不得静默降级"（SKILL.md:78） | DAG 异常被 `except` 成 `evidence_gaps` 后仍继续出报告（app.py:5246-5248）；DAG 失败本身不阻断交付。 | 降级只进 gaps，不阻断 | 中：报告可在无 DAG 证据下生成。 |

---

## C 类：代码有、文档无（黑箱/未声明的行为）

| # | 位置 | 实际行为 | 风险 |
|---|---|---|---|
| C1 | utils/benchmark_research_dag.py:584-627 | `structured_candidates` 对回执不可读、非 dict、字段不全、接纳异常共 6 处 `continue`，**不写 gap、不计数**。 | 证据被静默丢弃，"缺口"清单少报。 |
| C2 | utils/benchmark_research_dag.py:333-353 | `emit_node` 推送台账失败 `except Exception: pass`。 | 页面节点流可少节点而无人知。 |
| C3 | forecast-engine/run_forecast.py:136-138 | 控制台只打印 `len(log)`；`frame.attrs["skipped_unreviewed"]`、`["excluded"]`（adjust.py:192-194）没有进入预测输出、页面或报告。 | 被评审门/互斥压掉的系数外部不可见。 |
| C4 | forecast-engine/events/export_events.py:211-228、237-245 | 库不可达自动回落 `multiplier_snapshot.csv`，只打印一行，返回 0；若快照模式再遇证据解析失败，全部 evidence_url 留空，三情景将再次全同，仍返回 0。 | 一次静默回落即可让情景失效。 |
| C5 | integrations/forecast_engine_web.py:33-35 | 事件缺 event_id 或 mult 解析失败直接 `continue`，不计数。 | 页面事件列表少行，外部无感。 |
| C6 | automation/events.py:113-122 | 发布日期解析失败 `except ValueError: pass`，该文档被当作"近期"继续建事件。 | 过期/脏日期文档可能触发事件。 |
| C7 | forecast-engine/data/events.gate.json | 评审门跳过明细只写这个文件；全仓没有消费者（页面/报告/告警均不读）。 | 门禁结果等于写了没人看。 |

---

## 专项：自动降级但不上报（本次新增标准）

| # | 降级点 | 触发条件 | 外部能否知道 | 影响 |
|---|---|---|---|---|
| S1 | 情景系数被门跳过（adjust.py:136-142） | `usable` 非 yes/conditional，或 evidence_url 为空 | **不能**。只进 `frame.attrs`；控制台只报 `len(log)`；gate 明细无人读 | 三情景数字相同而页面三列照常展示 |
| S2 | 评审门被自动满足（export_events.py:139-175 + adjust.py:61-86） | 政策库能解析出 url_key | **不能**。页面显示 reviewed；无"自动回填"标识 | 未评审系数进入生产 P50，对外数字被静默改写 |
| S3 | 政策采集 `db_skipped`/`db_off`（CHRONOS-007 policy_collect.py:495-510；入口 :888-889 无非零退出） | 目标表不存在或显式 --database off | 仅 `summary.json`/`REVIEW.md` 有 `database` 字段；脚本恒 exit 0，调度看不出失败 | 政策数据永远只落 CSV，DB 消费者拿不到且不报错 |
| S4 | export_events 库不可达落快照（export_events.py:214-218） | 数据库连接失败 | 仅 stdout 一行"库不可达回落"；exit 0 | 用旧快照生成新预测，档案无痕迹 |
| S5 | 分省恒等只打印（run_province.py:79-103） | 恒等不成立 | 不能。`ok=False` 也写文件 | 分省数与全国数打架，页面照常展示 |
| S6 | DAG 结构化候选静默丢弃（benchmark_research_dag.py:595-626） | 回执不可读/字段不全 | 不能，未进 gaps | 证据缺口被低估，矩阵"证据不足"格可能本可补 |
| S7 | 台账推送吞异常（benchmark_research_dag.py:352） | event_sink 抛错 | 不能 | 页面任务图少节点，看似正常结束 |
| S8 | 日期解析失败当近期（automation/events.py:121-122） | published_at 格式异常 | 不能 | 过期文档被当成新事件 |
| S9 | 省层产物未随国家层重跑（outputs 实际文件） | 国家层重跑后未跑 run_province | 不能。文件时间戳/内容不提示 | 省层三情景继续相同（当前实况） |

---

## 已核对为真 / 已修复（避免误伤）

- `events/adjust.py` 的分组互斥（R1/R2/is_primary）已在生产链路中实现并被 `run_forecast.run_pipeline` 调用（adjust.py:6-16、99-111、149；run_forecast.py:102），不是只存在于 CHRONOS-009 脚本。
- 竞品对标 SKILL.md 当前的检索/精读工具名（any_search/tavily/agent_reach/web_fetch/playwright）与实际注册一致；用户此前指出的 `web_search_local` 问题已在 2026-11-30 修复：`market_strategy_agent.py`、`home.html`、相关测试与设计文档均已替换为实际注册名。
- `SCOPE_MAP` 缺 `nev_share` 导致的静默丢行已改为未知 scope 直接 `ValueError`（adjust.py:87-96）。
- 政策采集已把数据库结果写入 summary/REVIEW（只要有人读），但**退出码仍恒为 0**（见 S3）。
- 深度调研的检索/精读失败会写 log（utils/deep_research_engine.py:238-244），不是静默。

---

## 建议修复优先级（待确认后执行，当前不动代码）

1. **P0 情景可信度**：重跑 `run_province.py` 三个情景并覆盖旧产物；在预测输出/页面加"被跳过系数 N 条、已排除事件 M 条"的可视化；`forecast_runs` 重写前不得展示三列。
2. **P0 评审语义**：把 `reviewed` 从"evidence_url 非空"改为独立人工评审字段；`export_events` 自动回填只能标 `auto_linked`，不得等同 reviewed；同步更新 events-review.md。
3. **P1 竞品 DAG 一致性**：定时入口补 DAG，或明确标注"定时报告无 DAG 账本"；补齐 DAG 的 sales/policy 工具或下调 SKILL 声明。
4. **P1 交付门禁**：`validate_matrix`/七段门禁失败时阻断交付或强制二次确认；A3 的"通过才算交付"要么改代码要么改文案。
5. **P1 工具名**：修正 market_strategy_agent.py 与 home.html 的工具清单；同时修正 MKT-001 的 FAILURE_PATTERN 说明。
6. **P2 静默失败**：DAG 结构化丢弃进 gaps；run_province 恒等失败即 raise；export_events 回落返回非 0 或写显式告警文件；events.gate.json 接入页面。
7. **P2 流程守则**：为 TASKS.md 索引一致性、用户归属出处增加脚本检查（当前无）。

---

## 审计边界（未覆盖/未验证）

- 未逐一读 CHRONOS-011/012/014/015 全部交付物；抽查的 013/014/015 文档中"28 个月结构窗"等旧表述已删除，与代码窗口（58/24）无明显冲突。
- 未连生产 PostgreSQL 验证 `external_data.policy_document` 是否真实存在；仅依据采集脚本与 summary 判定"DB 路径未生效/未报错"。
- 未重跑单测与 forecast 全链路；B1 的"重跑后会不同"来自代码阅读与 2026-11-30 国家 CSV 实际差异，省层未重跑。

---

## 复核更正（2026-11-30 修复阶段发现）

- 审计 A4/B2 依据 `events-review.md` 的描述，把 `is_reviewed` 理解为"evidence_url 非空"。实际代码在 `forecast-engine/events/adjust.py` 中要求 **evidence_tier = T1（链接 + 引文 + 可复算）**，并明确"不再用 evidence_url 兜底"；当前 events.csv 的 57 条均为 T2（quote/recalc 为空），因此**全部被撤回，没有进入 base P50**。
- 更正后的事实：三情景在当前证据水平下按定义为同一组数（`events.gate.json` 显示 59 条被跳过）；2026-11-30 16:11 出现的 18.33M/19.63M/17.27M 三份不同文件来自已被证据门重建撤回的旧口径，不是当前生产口径。
- 因此"评审门形同虚设"的判定不成立；真正的问题是**没有任何系数达到 T1**，以及旧产物/档案没有随证据门重建一起刷新。
- B1 中的 98,171,684 是 `data_cutoff=2026-10` 下 **5 次重复运行 × 19,634,337** 的汇总，不是单次档案值；单次运行三情景均为 19,634,337，自始相同。台账"没有记录差异"不是写错，而是本来就没有差异。
