# 多品牌竞品对标专题 · 需求文档（重定基线）

> Status: **DRAFT**（基线已重定；待确认 10 项见 §9）
> 版本：v1.0　｜　日期：2026-12-11
> 边界：本任务只写文档；不改代码、不跑取证、不写库（任务交接消息 2026-12-11 明确）。
> 上游基线：[20261210-multibrand/README.md](../20261210-multibrand/README.md)

## 0. 一句话

在 15 万级纯电轿车市场，回答 Ray7 相对银河TT、长安启源A06、日产N7“哪些维度可比、谁领先、差距来自产品还是价格、下一步补配置/调价/维持”，并把“不可比”和“待核”写到结论里，而不是用价格管线补丁把缺口盖住。

## 1. 基线重定：这份文档替换什么

| 资产 | 现状 | 本专题怎么用 |
|---|---|---|
| [README.md](../20261210-multibrand/README.md)（P2-3 方案） | 四问方向有效；阶段与成本已被实际执行证伪（四次 run 全部 blocked） | 四问、三档标签、成本口径沿用；阶段划分由本方案与 [IMPLEMENTATION-PLAN.md](IMPLEMENTATION-PLAN.md) 替换 |
| [l0-sample.md](../20261210-multibrand/l0-sample.md) | 只证明“版面能排出来”，不是结论；价格数字与矩阵不同源（见 §5.5） | 仅作版式参考；数字一律重新取证或按契约复核，不继承 |
| [PRICE-RECLASSIFICATION.md](../20261210-multibrand/PRICE-RECLASSIFICATION.md) | 三源三列口径有效，已过单测与 validate | 作为价格数据契约（§6） |
| [16888 文件体检](../20261210-multibrand/16888-hangqing-file-healthcheck.md)、[入库核对](../20261210-multibrand/16888-vectordb-import-check.md)、[RUNBOOK](../20261210-multibrand/XL16888-RUNBOOK.md) | 事实与边界清楚 | 作为 editor 列的能力上限：只覆盖 A06 单月、N7 三个月 |
| 取证 DAG、矩阵契约、格状态机、validate 门禁 | 已有实现且可复用 | 不动内核；只在其上加“专题层”的映射、聚合与报告 |

**明确一句**：价格管线不是专题目标，只是 Q3 的一个输入。本专题不再为“把价格列补满”新开采集或继续修 16888 归一。

## 2. 读者、场景与看完要做的决定

| 项 | 结论 | 依据 |
|---|---|---|
| 主读者 | Ray7 车型经理（产品定义/改款）、市场与定价负责人 | **执行方设定**：四问中的 Q4 是“补配置/调价/维持”，只有这两类角色能拍板；理由是可行动项落在他们手上 |
| 次读者 | 品牌/传播（只读第 5 章“对 Ray7 的含义”） | 同上 |
| 使用场景 | 季度改款/权益决策会前 1 周；20–30 分钟单次阅读；会中被追问“依据哪张表/哪条回执” | 执行方设定：结论必须能当场下钻 |
| 看完要做的决定 | ① 改款清单里补哪些配置（选装/标配）；② 终端权益/价格是否调整；③ 哪些点维持并强化传播 | 任务交接消息（2026-12-11）要求回答“补配置还是调价还是维持” |
| 细节深度 | 结论页 1 页 + 每条结论 1 行证据；正文 8–12 页；方法进附录，不占正文 | 执行方设定：读者是决策者不是评审专家；但每条结论要抗质询 |
| 不服务的读者 | 外部媒体、消费者、投资机构 | 价格三列含内部采集口径，不对外 |

**判定“写得够不够”的标准**：读者不翻附录，只读结论页，也能说出“哪一维落后、差多少、是产品还是价格、下一步做什么、这条结论的样本量是多少”。

## 3. 必答问题与判定标准

### 3.1 四问与回答深度

| # | 问题 | 必须回答到什么程度 | 输出物 |
|---|---|---|---|
| Q1 | 跨品牌在哪些维度可比 | 给出**逐维度三档标签**（可比/待核/不可比）+ 每档理由 + 回执；不得只给一个总数 | 可比维度清单（含去重后的唯一维度名） |
| Q2 | 谁领先 | 只对“可比”维度出领先矩阵；每个判定带差异率与档位；不允许综合得分 | 维度 × 竞品 的 领先/持平/落后 矩阵 |
| Q3 | 差距来自产品还是价格 | 每个“落后”维度给归因标签；关键输入缺失时只能给“待核 + 缺什么 + 缺多少样本” | 归因标签表：产品/价格/双差/无差/待核 |
| Q4 | 对 Ray7 的决策含义 | 3–5 条，每条=动作 + 依据维度 + 回执 + 置信度 + 生效前提 | 决策建议清单 |

### 3.2 定义：什么叫“可比”

维度 d 判为**可比**，当且仅当同时满足：

1. **一概念一维度**：同一指标只有一个维度名（去重后）。当前矩阵存在 `CLTC续航` 与 `CLTC纯电续航`、`电耗` 与 `百公里电耗`、`悬架形式` 与前/后悬架、`智能座舱` 与 `座舱芯片/车机系统` 四组重复（见 §5.5），未去重前不得判“可比”。
2. **覆盖**：4 车中 ≥3 车有值，且同层级（款型对款型，或车系对车系）。
3. **口径一致**：单位一致、计量基准一致（CLTC 对 CLTC、指导价对指导价、标配对标配）。
4. **证据**：每格 `status ∈ {confirmed, single_source}` 且 `source_tier ∈ {P0,P1}`；P2 单源最多进“待核”。

否则：
- **待核**：满足 1/2，但 3 或 4 有 1 项不满足（含 P2 单源、样本存疑）。
- **不可比**：<2 车有值，或口径冲突（如 WLTC 对 CLTC、指导价对成交价、发票对自报）。
- **去重未完成**：该概念整体标“待核（映射未完成）”，不得进“可比”，也不得被当成“不可比”而跳过。

### 3.3 定义：什么叫“领先”

在可比维度、**同价位带 14.99–15.38 万**内（矩阵 `trim_selection.aligned_price_band` 当前字段值为 `15.38-15.38万`，其 note 写明 14.99 与 15.38；本专题按 14.99–15.38 使用，属执行方设定）：

1. **方向**：续航/电池/功率/算力/雷达数/屏尺寸/语音区域 = 越高越好；电耗/价格/整备质量 = 越低越好；车机系统、悬架形式、芯片型号 = 只能判“同/异”，不判强弱。
2. **有差异门槛**：数值型差异率 `r = |v_R − v_i| / max(|v_R|, |v_i|)`；`r ≥ 5%` 才计“有差异”，`5%–15%` 为小档、`>15%` 为大档（档位边界沿用 MKT-001 G7 的 `<5%/5–15%/>15%`，见 `forecast-engine/share-files/TASKS.md` MKT-001 行；`r` 的具体定义为执行方设定）。计数型差 ≥1 个即算有差异。
3. **单竞品判定**：对竞品 i 分别为 领先/持平/落后/不可判。
4. **维度总判定**：对 ≥2 个竞品领先且对任一无落后 = **领先**；对 ≥2 个落后且无领先 = **落后**；其余 = **混合/无差异**。
5. **禁止**：不得用三车中位数当唯一基准（n=3 时中位数就是其中一个竞品）；中位数只作摘要。

### 3.4 定义：什么叫“差距来自价格”

**产品差距**：在维度 d 上按 §3.3 判为“落后”。
**价格差距**：同一价格列、同一配置水平下，Ray7 价格比竞品高，且差异率 ≥5%，方向为“Ray7 更贵”。

| 归因标签 | 条件 |
|---|---|
| 产品差距 | 产品落后 且 价格差不显著（<5%）或价格不可判 |
| 价格差距 | 产品不落后 且 价格差显著（Ray7 更贵 ≥5%） |
| 双差 | 两者都成立 |
| 无差 | 两者都不成立 |
| **待核** | 关键输入缺失（如 Ray7 成交样本 n=0），**禁止默认归为价格差距** |

硬约束：三列价格不合并、不跨源算中位；只能用同一列内比较（[PRICE-RECLASSIFICATION.md](../20261210-multibrand/PRICE-RECLASSIFICATION.md) §一至三）。

### 3.5 决策规则

| 动作 | 允许触发条件 | 禁止 |
|---|---|---|
| 补配置 | 产品落后 ≥5% 且该配置可在改款/选装内解决 | 用“竞品都有”当唯一理由，不给成本与优先级 |
| 调价格/权益 | 价格差显著（Ray7 更贵 ≥5%）且产品不落后 | 在 Ray7 价格 n=0 时给“调价”结论 |
| 维持并强化传播 | 产品领先或无差异，且传播点有回执支撑 | 把“不可比”维度包装成领先 |

### 3.6 本专题不回答的问题

- 综合得分排名、跨口径加权总分（README 已明确不做）。
- 品牌级“均价”单点（品牌值只给中位数 + P25/P75 + 车系数）。
- 未来销量预测、份额预测（属 CHRONOS 线）。
- 竞品未上市车型、未入池车型（eπ007、星海S7 等）的推断值。

## 4. 交付形态

任务交接消息（2026-12-11）已定：**Markdown 主文 + 同源 HTML，不做 PPTX**。

| 项 | 规定 |
|---|---|
| 文件 | `REPORT.md` + `REPORT.html`，同一矩阵、同一生成器 |
| 章节骨架 | 沿用现有七段门禁：结论先行 / 目标与竞品池 / 数据与口径 / 分维度判读 / 档位判断 / 参考来源 / 数据缺口（`utils/benchmark_validation.py:1441-1449`）。四问作为“分维度判读”下的二级小节，不改门禁代码 |
| 同源校验 | MD 与 HTML 的数字集合必须逐项一致（脚本比对 0 差异），并在 manifest 记 matrix/report/html 三个 SHA256 |
| 不做 | PPTX、手工第二套数字、另存后继续改 HTML |
| 如要汇报 | HTML 打印 PDF，不新做版式 |

**为什么把同源写成硬门禁**：这两份文件至少出现过两次不一致。第一次由用户报告（17:18 版本：MD 写银河TT n=96 中位 14.25、落地价留空；HTML 写 n=132 中位 14.00 且四车补估算落地价）——该版已被覆盖、未纳入 Git，无法逐字复核，只能按用户报告采用；第二次是可复核的：20:31 由一次未落盘的临时脚本重生成，数字虽然对齐到 132/14.00 + 估算，但格式被写坏——备份的 §3 配置表整行是 Python list 字面量（`['高通骁龙8295P', …]`），§2.5 标题黏在上一段引用块里。两次都说明“同源”只是人工声明，没有渲染机制。修复与验证见 [SAME-SOURCE-FIX.md](SAME-SOURCE-FIX.md)。

## 5. 数据现实：哪些能做结论、哪些只能给区间、哪些不可比

### 5.1 四车价格样本现状（同一列内）

| 车型 | 款型指导价（万） | 懂车帝 invoice（n/中位） | 汽车之家 user（n/中位） | 16888 editor | 月销量（辆） |
|---|---|---|---|---|---|
| Ray7 | 15.38 | **0 / 无样本** | **0 / 无样本** | **0 行** | 2（2026-10，首月） |
| 银河TT | 14.99 | 132 / 14.00 | 95 / 15.39 | **0 行**（政策监测仅 2 条报价 + 2 条优惠） | 10,483 |
| 长安启源A06 | 14.99 | 156 / 12.99 | 200 / 13.19 | 150 行 / 仅 2026-12 单月 / 14.04 | 4,194 |
| 日产N7 | **无款型价**（车系区间 11.99–15.89） | 37 / 14.00 | 200 / 13.99 | 183 行 / 2026-09、10、12 / 13.49 | 1,322 |

来源：价格与样本 [l0-sample.md](../20261210-multibrand/l0-sample.md) §2.2–2.5、[PRICE-RECLASSIFICATION.md](../20261210-multibrand/PRICE-RECLASSIFICATION.md) §二；16888 可用行 [16888-vectordb-import-check.md](../20261210-multibrand/16888-vectordb-import-check.md) §四；16888 覆盖月份 [16888-hangqing-file-healthcheck.md](../20261210-multibrand/16888-hangqing-file-healthcheck.md) §九；月销量取矩阵 `月销量` 格（`external_data.xl16888_model_sales_monthly`，`retail_inferred`，2026-10，`single_source`）。

### 5.2 能做结论的维度（同口径、同层级、P0/P1、≥3 车）

| 维度 | 覆盖 | 证据 | 快照现值（以实施方案复核为准） |
|---|---|---|---|
| 车长/车宽/车高/轴距 | 4/4 | MIIT P0 | 4960/1900/1455/2920 等，可直接比 |
| 电池能量 | 4/4 | MIIT P0 | 62.98 / 63.8 / 80.02 / 71 kWh |
| 整备质量 | 4/4 | MIIT P0 | 1855 / 1895 / 1908 / 1977 kg |
| 激光雷达/毫米波/摄像头 | 4/4 | MIIT P0 | 四车均 1/3/11，判“无差异” |
| 前/后悬架 | 4/4 | MIIT P0 | Ray7/银河TT/A06 双叉臂+五连杆，N7 麦弗逊+多连杆；只判结构差异 |
| 仪表屏尺寸 | 4/4 | MIIT P0 | 8.8 / 10.2 / 10.17 / 10.25 英寸，Ray7 落后 13.5%–14.1% |
| 语音控制项与唤醒区域 | 4/4 | MIIT P0 | Ray7 双区域，其余四区域；N7 另有车外语音 |
| CLTC 纯电续航 | 4/4 | MIIT P0（去重后） | 702 / 640 / 800 / 615 km，Ray7 对 A06 落后 12.3% |
| 百公里电耗 | 4/4 | MIIT P0（去重后） | 9.8 / 11 / 11.4 / 13.2，Ray7 越低越好，领先 10.9%–25.8% |
| 指导价（车系区间） | 4/4 | MIIT P0 | 12.38–15.38 / 13.99–19.59 / 10.99–15.99 / 11.99–15.89 万，仅作价格带定位 |

依据：矩阵 `runtime/skill-runs/skill-20261210-090629-a78db1ae/outputs/benchmark-matrix.json`（cells=158 / evidence=1163，本机只读计数）；续航/电耗去重理由见 §5.5。

### 5.3 只能给区间或标“待核”

| 维度/列 | 现状 | 只能怎么用 |
|---|---|---|
| 懂车帝 invoice | 3 车 n=37–156；Ray7 n=0 | 3 车给中位 + P25–P75；Ray7 写“无样本”；不得算四车均值 |
| 汽车之家 user | 3 车 n=95–200；Ray7 n=0 | 仅交叉验证；不得与 invoice 合并 |
| 16888 editor | A06 单月 150 行、N7 三个月 183 行；Ray7/银河TT 0 | 只给区间与行数/文章数/城市数；不给月度趋势；跨品牌不可比 |
| 座舱芯片 | 4/4 型号（P0） | 只能判“型号不同”；无统一算力口径，不判强弱 |
| 车机系统 | 4/4 名称（P2 单源） | 判“同/异”；不得写成 P1/P0 |
| 芯片总算力 | 2/4（A06 128、N7 200 TOPS） | 不得补推 Ray7/银河TT；跨品牌不判领先 |
| 辅助驾驶芯片 | 2/4（A06/银河TT 地平线 J6M；N7 高通 8650P） | 不可比 |
| 指导价（款型级） | 3/4；N7 款型价缺失 | 款型级价差标待核；价格带定位可用车系区间 |

### 5.4 必须标“不可比”

| 维度 | 现状 | 结论写法 |
|---|---|---|
| 驱动形式 | 4 车均 na（款型级独立字段缺失，禁止用款型名/功率推断） | 不可比，写 missing_reason |
| 智能座舱（聚合维度） | 4 车均 na | 不可比；拆成座舱芯片/车机系统/HUD/仪表屏后才可用 |
| 政策事件 | 4 车均 na | 不可比；只进“数据缺口” |
| 口碑 | 矩阵 4 格 na（数据源侧有表且健康，但本轮未接 4 车口碑格） | 不可比；本轮不补，见 §7 |
| 电机功率 | 仅 Ray7（180 kW） | 不可比；不得横向排序 |
| 落地价 | 源内无真实字段（懂车帝仅 price，汽车之家无落地价） | 只作独立 `estimate` 三档；不得并入成交价、不得称真实落地价 |
| 价格权益活动 | 文本，C 置信度 | 只作活动文本参考，不进数值分位数 |
| 月销量排名 | 同一口径 2026-10，但 Ray7 首月 2 辆、2026-06 起口径断点 | 只作背景；不得算排名/环比 |

### 5.5 输入快照的三处缺陷（会直接影响结论，必须先修）

1. **维度重复**：32 个维度里，`CLTC续航`（4 车 na）与 `CLTC纯电续航`（4 车 confirmed）、`电耗`（4 车 na）与 `百公里电耗`（4 车 confirmed）、`悬架形式` 与 前/后悬架、`智能座舱`（4 车 na）与 座舱芯片/车机系统，是同一概念的两次落格。若不去重，Q1 会同时出现“na”和“confirmed”，可比数被虚增。
2. **值不干净**：Ray7 的 model 级 `指导价` 格 value 为 `15.38万\n计算器`（矩阵原文），带着页面控件文本；现有 validate 没有拦住（[PRICE-RECLASSIFICATION.md](../20261210-multibrand/PRICE-RECLASSIFICATION.md) §五记录 `report_passed=true`）。
3. **价格三列不在矩阵里**：`l0-sample.md` 旧头部曾写“数据源：同一份 benchmark-matrix.json”，但矩阵顶层无三列价格结构，维度只有 `指导价`、`价格权益`；三列价格实际来自 `ops/backfill_price_dimensions.py` 的库内查询结果。20:31 后已改为单一数据字典 `sample-data.json`，仍不是矩阵产物；真实值必须在 P2 Wave 2 从库内替换。修复记录见 [SAME-SOURCE-FIX.md](SAME-SOURCE-FIX.md)。

**要求**：实施方案第一阶段必须把这三处修成“可复现的样例快照 + 契约”，再谈真实源替换。

## 6. 工具与数据契约

任务交接消息（2026-12-11）明确：正确顺序是**任务定义 → 数据契约 → 样例跑通 → 真实数据接入**；真正的阻塞不是缺数据，而是每个单元没有定义“要哪些字段、从哪取、取不到怎么办”。本节即该契约。

### 6.1 契约表

| # | 单元 | 输入字段 | 来源系统 | 必填/可选 | 取不到时行为 | 输出标识 |
|---|---|---|---|---|---|---|
| 1 | 车型/款型映射 | model_name, series_name, brand_name, trim, series_id, min_price, updated_at/launch_date | `utils/vehicle_model_mapping.py`；`miit.autohome_newcar_specs` | 必填 | 不猜；该车不进品牌级聚合与横向比较，写冲突 | `matched=false`,`how=unmatched`,`conflicts[]` |
| 2 | MIIT 参数查询 | car_id / pz_name 关键词（续航、电池、整备质量、长宽高、轴距、雷达、仪表、语音、悬架） | `miit.ods_pz_detail_info`、`miit.ods_pz_base_info`、`miit.autohome_newcar_specs` | 必填（P0 产品维度） | 降级为 na，不中断；记录已尝试层 | `status=na`,`source_tier=missing`,`missing_reason`,`source_attempts[]` |
| 3 | 销量查询 | 车型名/series_id、month | `external_data.xl16888_model_sales_monthly`（`retail_inferred`）；矩阵 `sales_comparability` | 可选（背景） | 不阻断 Q1–Q4；标样本小/口径断点 | `single_source`,`source_tier=P1`,`first_month`,`sample_small` |
| 4 | 价格-懂车帝 | 车型名、`buyprice`、`raw_json->buy_car_info.price`、购车时间、城市、配置 | `public.dongchedi_koubei` | 必填（Q3） | 该列空；写 n=0；不中断 | `price_basis=dongchedi_owner_price`；注“非发票核验” |
| 5 | 价格-汽车之家 | 车型名、`buyprice`、购车时间、城市、配置 | `public.autohome_koubei` | 可选（交叉验证） | 空列，不中断 | `price_basis=user_submitted_price` |
| 6 | 价格-16888 编辑行情 | 车系、款型、月份、城市、`deal_price_wan`、`guide_price_wan`、`discount_wan`、`discount_desc`、`qc_flag` | `vectordb.public.terminal_price_4d_landing`（146，`user_insight_loader` 只读） | 可选（出量/区间） | 空列 + 标不可比；不中断 | `price_basis=editor_market_price`,`confidence=C`,`p0_eligible=false`；报行数/文章数/城市数 |
| 7 | 价格-政策监测/权益台账 | 报价/优惠事件、活动文本、as_of | `policy_monitor.website/wechat_vehicle_discount_events`、`price_activity_ledger` | 可选 | 只保留活动文本；不中断 | `confidence=C`；不进数值分位数 |
| 8 | Web 精读/搜索（P2） | 车型+维度关键词、目标 URL/正文 | `tools/search_layer.py`（agent_reach→tavily→searxng→firecrawl→deepseek） | 仅当 P0/P1 未命中且该维度进 MVP | 单格 3 次上限即停；降级 P2；不中断 | `source_tier=P2`,`downgraded=true`,`downgrade_reason`,`source_attempts[]` |
| 9 | 品牌级聚合 | 车系值、n、价格带 | 矩阵（纯函数，不取证） | 必填（Q2 摘要） | n<3 只给区间，不给单点 | `n`,`p25/p50/p75`,`sample_insufficient` |
| 10 | 矩阵组装 | cells、evidence、dimensions、models、trim_selection | `utils/benchmark_matrix_writer.py`、`utils/benchmark_contract.py` | 必填 | schema/字段缺失 → 组装失败（**中断**） | `contract_version`；等级由台账派生 |
| 11 | 报告生成 | 矩阵、结论、回执 | `utils/report_parts.py::assemble_parts`、分章稿 | 必填 | 七段不齐/结论无回执/占位符 → **中断交付** | `report_passed`,`report_problems[]`,`conclusions_checked` |
| 12 | validate 门禁 | `benchmark-matrix.json` + `benchmark-report.md` | `utils/benchmark_validation.py::validate_matrix`、`utils/benchmark_report_harness.py::evaluate_report_draft` | 必填 | 任一失败 → `SystemExit`，**中断** | `stage-validation.json` |
| 13 | HTML 同源渲染 | 同一报告/矩阵 | 现有报告样式与渲染器 | 必填 | 不生成 HTML；禁止手改；交付不完整 | manifest 记 matrix/report/html 三个 SHA256 |
| 14 | 决策建议 | 归因标签、证据 | 矩阵（规则 + 人工复核） | 必填（Q4） | 证据不足则该条不写，标“证据不足”；不中断 | 每条带 receipt + 置信度 + 生效前提 |

补充硬规则：
- **格预算**：单格库内/知识库/联网各 1 次、重试 2 次，触顶冻结并写缺口（`utils/benchmark_cell_state.py:10-36`）。契约不得在业务代码另设更高预算。
- **证据等级**：格等级只能由台账派生（`utils/benchmark_contract.py`），写入方不得手写 P0/P1/P2。
- **价格三列**：`utils/price_normalization.py:1-44` 已冻结“源内统计、跨源只并列”；落地价只认源内字段。

### 6.2 降级字段字典（这些是契约行为，不是事后补丁）

| 字段/标记 | 现取值示例 | 契约含义 | 出现位置 | 不得怎么用 |
|---|---|---|---|---|
| `status=na` | `CLTC续航` 四车 na | 该格无可用值（无源/预算耗尽） | 矩阵 | 不得当 0 或“无此配置” |
| `missing_reason` | `该维度不适用（na）`、`无可用回执`、`占位符不按真实值计（原始值：na）` | 缺口原因枚举 | 矩阵 cells | 不得用自由文本替代枚举 |
| `source_tier=missing` | 同上 | 无可用回执，不默认 P2 | 矩阵 | 不得当 P2 参与领先 |
| `source_type=missing` | 同上 | 来源类型未知 | 矩阵 | 不得计入 confirmed |
| `downgraded` + `downgrade_reason` | 车机系统、HUD | P0/P1 穷尽后的 P2 降级 | 矩阵 | 不得写成 P0/P1；不得支撑强结论 |
| `source_attempts[]` | 三层检索记录（skipped/no_field/empty/hit） | 降级证明 | 矩阵 | 缺证明的降级不接受 |
| `placeholder_downgraded` | 驱动形式 na | 占位符不按真实值计 | 矩阵 | 不得从款型名/功率推断 |
| `p0_eligible=false` | 16888 行 | editor 列不能作 P0 锚 | 价格表 | 不得充指导价/发票价 |
| `confidence=C` | 权益台账 | 活动文本置信度 | 价格表 | 不进数值分位数 |
| `price_basis` | `dongchedi_owner_price`/`user_submitted_price`/`editor_market_price` | 价格列身份 | 价格表 | 不得跨列合并中位 |
| `estimate=true` | 估算落地价（§2.5 三档） | 估算值，独立字段 | `sample-data.json`、`model_config/landing_price_params.json` | 不得并入成交价、不得称“真实落地价” |
| `unclassified` / `skipped` | 未分类 0%；Ray7 skipped 7 行 | 无法归类 / 无价格字段 | 价格表 | 不计样本、不当未分类 |
| `first_month` / `sample_small` | Ray7 月销量 2 | 首月/样本过小 | 矩阵 | 不得做趋势/排名 |
| `sales_comparability.status=aligned`+`month` | 2026-10 | 共同可得月 | 矩阵 | 不得跨月比 |
| `missing_reason="无可用回执：DAG-EV-018…槽位不符"` | 续航旧格 | 回执未支撑当前值/槽位不符 | 矩阵 | 不得保留旧值当有效 |

### 6.3 契约的三条硬规则

1. **能降级的不中断，必填的必须中断**：产品参数缺失可 na；矩阵 schema、报告七段、validate 失败必须中断。
2. **降级必须可见**：任何占位/估算/P2 单源都带字段级标识；没有标识的“值”按伪值处理。
3. **不得用下游补丁替代上游契约**：价格列缺失不得用估算值冒充成交价；维度重复不得靠在报告里手工换名补。

## 7. 不再做的事

1. **不为补 Ray7 成交样本新开采集管线**。唯一例外：Q3 只剩“Ray7 成交价”一项、且现有脚本一次可跑通、单次成本 ≤¥2、不新增账号/反爬，才单独立项确认。
2. **不为银河TT 补 16888 编辑行情**：该文件 0 行（[体检 §九](../20261210-multibrand/16888-hangqing-file-healthcheck.md)），补它等于新采集器；RUNBOOK 已写明“0 个脚本可产出优惠明细”。
3. **不做落地价估算并入成交价**：估算只能单列并标 `estimate`，参数与档位必须可追溯；不得称“真实落地价”，不得与成交价混算。
4. **不引第四价格源、不跨源合并中位数**（三列契约已冻结）。
5. **不扩品牌池/不拉 eπ007、星海S7**：直到四问闭环；未入池车型标“待核”，不推断。
6. **不重跑整轮 DAG**：实测单轮 ¥22.8–33.7（[01-cost-attribution.md](../20261210-stage-isolation/01-cost-attribution.md) §1），只定向补格。
7. **不做 16888 车系前缀归一/腾势N7 合并**：只记录排除规则（`腾势N7` 21 行、`城市前缀+日产N7` 315 行），除非它改变 Q3。
8. **不为让矩阵好看而补 na 格**：前层命中即止，P2 降级必须有 `source_attempts` 证明。
9. **不改 validate/七段门禁来适配专题**：本轮只写文档；如确需，另立提案。
10. **不做综合得分排名**、不做品牌均价单点、不做销量排名。

## 8. 验收标准

| # | 二值标准 |
|---|---|
| AC-1 | 报告含七段且每段非空；`evaluate_report_draft.passed=true` |
| AC-2 | `validate_matrix` 返回空列表；`stage-validation.json` 中 `report_passed=true`、`report_problems=[]`、`matrix_issues=[]` |
| AC-3 | 每条结论有 receipt_id 且能在 evidence 台账解析；正文无 `[待补充]`/`TODO`/`N/A`；正文 ≥1,200 字（去空白） |
| AC-4 | MD 与 HTML 的数字集合逐项一致（比对 0 差异），manifest 记录 matrix/report/html 三哈希 |
| AC-5 | 维度去重完成：一概念一维度，映射表落盘；否则 Q1 不得出“可比” |
| AC-6 | 价格三列只在本列统计；跨列只描述；落地价只作独立 `estimate`，不并入成交价 |
| AC-7 | Ray7 不出现确定性“价格劣势”表述；只能“待核 + 缺样本数” |
| AC-8 | 每个“待核/不可比”都有 `missing_reason` 或降级字段，且取值来自契约枚举 |
| AC-9 | 样例快照 SHA256 固定；真实源替换有逐格 diff 清单，可回滚 |
| AC-10 | 成本台账记录实际 token/费用；单专题 ≤¥5（不含整轮重跑） |

## 9. 假设与待确认点

| # | 待确认点 | 默认取值 | 依据 | 若用户不同意会怎么变 |
|---|---|---|---|---|
| 1 | 主读者是谁 | Ray7 车型经理 + 市场/定价负责人 | 执行方设定（§2） | 若面向管理层汇报：加 1 页执行摘要、压缩方法附录；若对外：删价格三列与内部口径 |
| 2 | 差异门槛 5% | 5% 为“有差异”，5–15%/ >15% 分档 | MKT-001 G7 档位规则 | 若改绝对阈值（如 0.5 万/1 英寸）：改 §3.3，重算领先矩阵，报告档位表述同步 |
| 3 | 同价位带 | 14.99–15.38 万 | 矩阵 `trim_selection.aligned_price_band` | 若扩到 12–16 万：N7 款型价缺失影响更大，Q3 价格侧更多“待核” |
| 4 | N7 款型指导价 | 标待核，仅用车系区间定位 | 矩阵与 gaps 均写明未落盘 | 若用户提供款型价：补 1 格 P0/P1 后重跑 Q2/Q3 |
| 5 | 月销量是否进必答 | 不进，只作背景 | 首月 2 辆 + 2026-06 口径断点 | 若要“销量领先”：需 3 个共同月且 Ray7 有可比样本，否则只能标不可比 |
| 6 | 口碑/政策是否进 MVP | 不进 | 矩阵 4 格全 na；不服务四问核心 | 若要进：口碑可低成本从 `public.*_koubei` 接；政策仍需车型级事件，成本另算 |
| 7 | 16888 是否作成交价 | 否，只作 editor 区间/出量 | 体检证明是编辑行情、非发票 | 若当成交价：违反三列契约，报告不得写“发票价” |
| 8 | 报告章节 | 沿用七段骨架，四问作二级小节 | `benchmark_validation.py:1441-1449` | 若要独立九章：需改报告门禁（代码变更），另立提案 |
| 9 | HTML 样式 | 复用现有报告样式 | README §三 | 若要新设计：加设计步骤与验收，不影响数据链路 |
| 10 | 落地价 | 独立 `estimate` 三档，不并入成交价 | PRICE-RECLASSIFICATION §四（20:32 更新） | 若不要估算：回退为留空 + 原因文本，删除 §2.5 估算表 |

## 10. 追溯清单

| 事实/结论 | 来源 | 核对方式 |
|---|---|---|
| 四问与三档标签 | [README.md](../20261210-multibrand/README.md) §一、§五 | 原文 |
| 价格三列与样本 n | [l0-sample.md:36-79](../20261210-multibrand/l0-sample.md#L36-L79)、[PRICE-RECLASSIFICATION.md](../20261210-multibrand/PRICE-RECLASSIFICATION.md) §二 | 原文 + 矩阵/库表名 |
| 16888 覆盖与可用行 | [体检](../20261210-multibrand/16888-hangqing-file-healthcheck.md) §九、[入库核对](../20261210-multibrand/16888-vectordb-import-check.md) §四 | 原文 |
| 矩阵规模 158/1163、32 维、4 车、重复维度、`计算器` 值 | `runtime/skill-runs/skill-20261210-090629-a78db1ae/outputs/benchmark-matrix.json` | 本机只读计数与逐格读取 |
| MD/HTML 分叉历史 | `evidence/pre-fix/l0-sample.md/html`（修复前备份）、SAME-SOURCE-FIX §1 | 原文与哈希对照 |
| 七段门禁与报告门禁 | `utils/benchmark_validation.py:1441-1449`、`utils/benchmark_report_harness.py:139-178` | 代码 |
| 格预算与三层检索 | `utils/benchmark_cell_state.py:10-36` | 代码 |
| 价格三列冻结口径 | `utils/price_normalization.py:1-44` | 代码 |
| 成本口径 ¥25/M、2,712 token/格 | [README.md](../20261210-multibrand/README.md) §四、`outputs/decisions/monitor-2026-12-10.md:465` | 原文 |
| 整轮成本 ¥22.8–33.7 | [01-cost-attribution.md](../20261210-stage-isolation/01-cost-attribution.md) §1 | 原文 |
| MD/HTML 分叉与修复 | [SAME-SOURCE-FIX.md](SAME-SOURCE-FIX.md)、`temp/../pre-fix` 备份 | 修复记录与哈希 |
| 样例单一数据源 | `outputs/.../20261210-multibrand/sample-data.json`、`scripts/build_multibrand_sample.py`、`utils/same_source_report.py` | 代码 + 运行输出 |
| AutoInsight 成品结构 | [AUTOINSIGHT-TEARDOWN.md](AUTOINSIGHT-TEARDOWN.md) | 实测统计与行号 |
| 深度研报阶段/指标 | [DEEP-RESEARCH-CAPABILITY-PLAN.md](DEEP-RESEARCH-CAPABILITY-PLAN.md) | 方案 |
| 数据源健康度 | `DATA-STATUS.md` | 生成文件 |
