---
name: competitor-benchmarking
description: >
  市场板块【竞品对标】能力：围绕上市新车与发布会竞对态势，自主识别目标车型
  并建立多维竞品池，融合款型配置信息（P0）、库内月销量（P1）、库内政策库（P2）、
  汽车情报知识库（P2）、联网实时抓取（P1/P2）数据底座，经交叉校验后交付精准
  对标矩阵与战略 So What。
  触发场景：目标车型对标（S1）/ 发布会竞对态势（S2）/ 工信部公告批次巡检（S3）。
  任务归属：MKT-001。状态：已接入（2026-11-02 对齐 docs/skill-integration-standard.md 12 项全部满足）。
---

# 竞品对标（Competitor Benchmarking）

## 0. 运行边界

- 本 Skill 为**语义层规则**，运行载体为竞品对标研究引擎（`utils/benchmark_research_dag.py`，机制复制自月报 ResearchDAG、独立演进，月报零改动）：模型只提问与解读，工具回执才是证据；模型文字不是完成证据。
- 内部销量等业务数据禁止传入任何联网搜索/精读工具。
- L1 快问快答直接答复，不产出矩阵。
- 引用体系：所有事实带 `receipt_id`（回执 ID），不用无回执的陈述锚定结论。

## 1. 任务类型路由

| 输入 | 任务类型 | 默认深度 |
|---|---|---|
| 指定目标车型（新车/改款/竞品） | S1 对标 | L2 |
| 发布会事件 / 竞对动作 | S2 态势 | L2 |
| 工信部公告批次 | S3 巡检 | L1（预警）→ 需要时升级为 S1 |

深度分级与预算：

| 深度 | 范围 | 预算上限 |
|---|---|---|
| L1 | 单一事实核验 | ≤3 次检索 |
| L2 | 标准对标（矩阵 10–14 维度，含月销量与政策事件） | ≤10 次检索、≤28 研究节点 |
| L3 | 深度对标（多维 + 格局分析） | Phase 1 不启用 |

## 2. 四段工作流

### 2.1 接收与路由

1. 识别输入类型（S1 / S2 / S3）与目标对象。
2. 校准深度（L1–L3），据此设定矩阵维度数与取证预算。
3. 建立任务图初始节点（目标、成功标准、依赖）。

### 2.2 迭代取证循环（核心引擎）

```
竞品池假设 → 三源取证 → 交叉验证 → 池修正 →（循环或终止）
```

**工具优先级（严格遵守）：**

1. `miit_*`（P0）：硬参数唯一锚——纯电续航、整备质量、能耗、电池能量
1.1 关键配置/卖点（800V、快充倍率、座舱芯片、智驾硬件等）：证据只认工信部公告与厂商官方配置页；
    取不到官方证据的卖点只能进 `pending_verification` 与报告「待核」，结论不得引用（见 [references/evidence-rules.md](references/evidence-rules.md) 第 6 节）
1.2 `benchmark_monthly_sales`（P1，库内业务数据）：车型月销量唯一来源，读
    `public.new_car_monthly_sales_detail`（上险零售口径，覆盖 2022-01~2026-05、1,580 款车）；
    矩阵/报告统一写「YYYY-MM 销量（批次 YYYYMMDD）」，禁止无月份的“最新月销量”；
    库内截止 2026-05 是口径与入库节奏，不得写成“落后/缺失”；
    旧表 `public.new_car_monthly_sales` 的 2026-06~08（仅 8 款车，批次 20260928）保留为补充月：
    最新月来自旧表时 note 必须写「旧表《典型车型上市后销量》，口径待核，非明细表」，
    批次写 20260928、as_of 写该月；明细表与旧表批次不得混写。明细表月份 note 带「同月多行已SUM聚合」。
    未覆盖车型返回 `status=no_data`，名称不唯一返回 `status=ambiguous`（附候选名），
    矩阵标 `na` 并写明缺口，不得用联网数字替代。
1.3 政策库（P2，库内数据）：`policy_search_policies` / `policy_get_policy_detail` /
    `policy_compare_regions`，只接受车型/品牌定向且未过期的政策（结束时间不早于销量截止月
    2026-05），引用政策记录编号、可用来源链接与生效日期；只有通用/区域性补贴或仅有已过期
    品牌政策时，政策格全部标 `na`，写「该维度当前无有效车型级证据」，不得用同一条通用政策填多款车。
1.4 `benchmark_policy_documents`（P2，库内自采政策）：读 `external_data.policy_document`，
    覆盖国家级（行业级）与省级（地方级）政策原文，返回 `evidence_layer`、`model_level=false`、
    原文链接与发布日期。只用于报告「行业级政策背景」或「数据与口径」，**不得写入矩阵「政策事件」
    单元格，也不得据此断言某款车可享受**；引用须带 `receipt_id` + 链接 + 发布日期。
2. `knowledge_search`（WeKnora 原文 chunk）/ `reputation_*`（P2）：定性口碑、评测、技术拆解；
   知识库原文 chunk 参与四级证据评定（有效/辅助/待验证线索/无效），不因来源是知识库默认压成辅助级
3. `interview_evidence_search` / `battle_search`（访谈，P2）：用户动机、战胜战败归因；只作定性线索，注明人数，不做比例外推
4. `quant_*` / `competitor_compare`（问卷，P2）：关注度、满意度、战胜原因与竞品对比；必须带 n、作答人数与门槛
5. `searxng_search` → `any_search` → `tavily_search` → `agent_reach_search`（P1/P2）：上市权益、变动售价、交付周期、OTA 动态；搜索工具依次尝试，全部无效则声明无法获取，不循环重试。
   联网优先站点与汽车之家、盖世同级：`autohome.com.cn` / `gasgoo.com` / `cnevpost.com`。
   cnevpost 是英文源，中文问法召不回时补英文车型名查询（如 `Leapmotor B10 cnevpost`）；
   它只补背景、事件与海外口径，不取配置参数、不取中文口碑。
6. 拿到 url 后再精读：`web_fetch` → `playwright_scraper`；两者都拿不到正文时由调度器自动降级 `firecrawl_scraper`，不要直接首选 Firecrawl

**执行剧本（强制）**：13 阶段、板块问法阶梯、三源切换、预算记账与分章对应见
[references/execution-playbook.md](references/execution-playbook.md)。以下五条不按剧本走即判流程不完整：

1. **取证图先冻结**：识别与 6 板块取证节点、依赖在开跑前一次性声明，执行只走拓扑排序，
   节点内不再由模型选工具；判定与写作阶段保留 ReAct。
2. **识别先于板块**：竞品池必须由“同级别 + 价格带重叠 + 竞争属性”三条线索反查并锁定，
   每台车有回执（receipts）与入选依据；池未锁定不得进板块深挖。
3. **一板块一证据包，板块内强弱递进**：`配置打底 → 联网追变量 → 知识库补解释 → 定向补洞 → 写缺口`；
   不允许整篇只有配置表或只有新闻。
4. **0 命中换问法再换源**：联网 0 命中转知识库时，必须把开放问题改成二选一（“宁德时代还是中创新航”）
   或量化问题（“充电功率多大、30-80% 多长时间”）；同 query 不重复，同一事实最多换 2 次源。
5. **预算按板块计**：单板块联网 5 次；超限记 `budget_skip`（已用/上限/原查询词），
   重复调用记 `duplicate_skip`，配置复用记 `cache_reuse`，均不得静默。
   硬约束板块因预算耗尽未覆盖，写缺口并判覆盖不达标，不得用“预算到了”当完成理由。
6. **摘要先于分章，一章只吃本包**：全部板块取证完才写摘要与判定矩阵；每章只消费本板块证据包
   + 全局判定矩阵；有取证但不单独成章的板块（如智能座舱）必须声明“并入第 X 章 / 进附录”。
7. **洞察写法按研究笔记档案**：每板块先写 2–4 条待验证判断，检索后逐条判 `成立/推翻/部分成立`；
   表格第一列是版本名；每条论断以 `（来源：…，YYYY-MM-DD）` 或 `（推断）` 结尾；
   数据边界声明放在结论之前；章末写“对竞品的直接冲击”；检索统计连“查询 0 次”的源也列出。
   细则见 [references/execution-playbook.md](references/execution-playbook.md) §6.3。
8. **来源分层、问法有模板**：工信部公告/款型库只出硬参数；垂直媒体只出价格与配置；
   公众号只做长文解读；12365auto 投诉单列一类，必须带车型+故障+编号；
   联网聚合只负责发现线索，参数必须回落到前四类，纯线索只能进「待核」。
   查询一律 `车型 + 年份 + 具体指标`，禁止“帮我分析一下 X”这类泛问。
   细则见 [references/execution-playbook.md](references/execution-playbook.md) §8。

口碑、访谈、问卷工具返回 `status=not_connected` 时，按“未接入”写入数据缺口，不得静默跳过或用其他来源顶替。

**每轮显式产出**：已验证事实（带 `receipt_id`）+ 缺口清单 + 下轮理由。

**终止条件**（满足其一）：核心维度 ≥3 独立来源；剩余缺口可忽略；预算耗尽（必须显式声明，不得静默降级）。

### 2.3 冲突处理

- 来源一致 → 带 `source_tier` 综合进矩阵。
- 冲突 → 三型分治（口径 / 时效 / 立场，规则见 [references/evidence-rules.md](references/evidence-rules.md)），双边呈现，禁止武断站队。
- 数据不足 → 标记 `insufficient`；**缺口即发现，不算失败**。

### 2.4 交付

- 报告结构：七段固定结构（结论先行 → 目标与竞品池 → 数据与口径 → 分维度判读 → 档位判断 → 证据索引 → 数据缺口），见 [references/report-standard.md](references/report-standard.md)。
- 报告必须分章写入 `working/report-parts/`，用 `scripts/assemble_report.py` 合并为
  `outputs/benchmark-report.md`；深度门禁（章节/表/场景/判定/派生复算）不过不交付。
- 对标矩阵：模板与验收清单见 [references/benchmark-matrix.md](references/benchmark-matrix.md)，契约见 [assets/matrix-schema.json](assets/matrix-schema.json)。
- 战略 So What：规则见 [references/so-what.md](references/so-what.md)；每条必须四要素齐全并引用有效回执。
- 验收：`scripts/validate_matrix.py` 通过才算交付（含 So What 证据与数据一致性校验）；报告另过七段结构门禁（缺段/空段即不通过）。失败项结构化反馈进入修复循环。

## 3. 信源分级与标注纪律

| 层级 | 工具前缀 / 来源 | 用途 |
|---|---|---|
| P0 | `miit_*`（款型配置信息） | 硬参数唯一锚 |
| P1（库内） | `benchmark_monthly_sales`（`public.new_car_monthly_sales_detail`） | 月销量唯一来源，带批次与截止月份 |
| P2（库内） | `policy_*`（库内政策库） | 购置税/补贴/限购等政策事件与出处 |
| P1/P2 | `web_*`（联网检索与精读） | 市场动态、价格、OTA |
| P2 | `reputation_*` / 知识库 | 定性口碑、技术拆解；WeKnora 原文 chunk 参与四级证据评定 |
| P2 | `interview_*` / `battle_search` | 用户动机与战胜战败原话，只作定性线索 |
| P2 | `quant_*` / `competitor_compare` | 问卷关注度、满意度与竞品对比，须带 n 与门槛 |
| P3 | 一般网络参考 | 仅作线索，不进矩阵 |
| — | 门户「问资料」/「智能体助手」生成式回答 | 只作线索导航，不进证据包、矩阵与结论 |

源层级（P0–P3）与证据四级（有效 / 辅助 / 待验证线索 / 无效）是两套口径：知识库原文 chunk 的源层级仍记 P2，但证据等级按内容逐条评定，不默认压成辅助级；生成式回答固定不进证据包。细则见 [references/evidence-rules.md](references/evidence-rules.md) 第 8 节。

单元格标注状态：`confirmed`（≥3 独立来源）/ `majority` / `disputed` / `single_source` / `insufficient` / `na`。互相引用不算独立来源。

## 4. 红线规则

1. 硬参数（续航/整备质量/能耗/电池能量）不用申报值以外来源替代；宣传值仅作佐证并标注口径。
2. 价格阶梯分列（指导价/先享价/限时价/经销商价），不合并为单值。
3. 禁止编造数据；缺失标 `na`。
4. 推断与事实分离：事实进矩阵，判断进 So What 且必须带置信度。
5. 同工具同参数不重复调用（引擎签名去重兜底，规划器不得故意绕过）。
6. 完成证据 = 任务图 + 回执 + 验收器通过，不是模型陈述。
