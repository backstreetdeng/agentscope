# LLM 增强预测路线评估：增量条件、失败模式与最小验证

> 评估日期：2026-12-03｜性质：只读评估，未改生产代码、未改 forecast-engine 路由与默认配置、未入库、未动 CHRONOS-012 等既有产物。
> 评估对象：用 LLM 生成“市场情绪得分 / 政策冲击力度系数”，作为强特征喂给 TFT、LightGBM、Chronos-2。
> 结论口径：结论先行；证据落到文件与代码位置；外部实践单独标注来源与可复现性。

---

## 0. 结论

**一句话判断：这条路线在“LLM 只做事件结构化、系数由数据估计、且先证明结构化外因入模有效”的条件下才有增量；把 LLM 直接产出的情绪分或政策冲击系数当强特征，按现有证据更像伪增量，需用 Phase 1 的 C 对 B 实验证伪。**

三条依据：

1. **生产模型目前没有外因特征。** M2 只吃滞后、滚动、日历和春节特征 [build_features.py](../forecast-engine/features/build_features.py#L23-L39)；M3 Chronos-2 封装只传历史序列，没有传协变量 [m3_chronos.py](../forecast-engine/models/m3_chronos.py#L61-L109)。现有政策系数是模型跑完之后的事后乘数 [run_forecast.py](../forecast-engine/run_forecast.py#L125-L135)，不是模型特征。
2. **“政策冲击系数”这条识别路径已经大规模失败。** CHRONOS-012 A 批 8 个设计、B 批 B1–B5 全部判 `no`，新增可用系数 0 条；失败原因不是数据缺，是对照组不可信、前趋势已破 [A_batch_results.md](../forecast-engine/share-files/tasks/CHRONOS-012/outputs/A_batch_results.md#L8-L13) [B_batch_results.md](../forecast-engine/share-files/tasks/CHRONOS-012/outputs/B_batch_results.md#L8-L14)。LLM 不能凭空造出对照组，换谁来做识别都一样。
3. **真正的误差在结构层，不在总量。** 生产 M2 测试集 total WAPE 17.10%，但四分量合并 23.48%；验证集上 PHEV h=12 为 36.44%，而 Chronos-2 为 8.71% [report.md](../outputs/model-selection/20261130-ms01/report.md#L32-L40)。省级层面 140 个插混+增程格中 86.4% 的误差由“族份额”主导 [diag_140_results.md](../forecast-engine/share-files/tasks/CHRONOS-015/outputs/diag_140_results.md#L8-L13)。LLM 特征若只盯全国总量，天花板很低。

**建议：先跑 B 组（结构化外因入模），再跑 C 组（LLM 事件特征），C 只对 B 评估；第一阶段只做全国 NEV 份额，不铺平台。C 对 B 不通过就停，LLM 退回解释与情景分析。**

### 0.1 什么条件下有增量，什么条件下是伪增量

| 维度 | 有增量的条件 | 伪增量的典型做法 |
|---|---|---|
| LLM 角色 | 只抽取可核验的事件属性：类型、地区、能源、发布时间、生效时间、金额/税率、原文证据 | 让 LLM 直接给“影响 +5%”“情绪 72 分”并当特征 |
| 系数来源 | 由准实验/先验迁移估计，或人工情景假设；LLM 不产系数 | LLM 凭语义判断生成弹性/乘数 |
| 对照基线 | C 对 B（已有结构化外因） | C 对 A（无外因），把 B 的增益算到 LLM 头上 |
| 时间口径 | 每个预测起点只用当时可得信息；事件表按起点重建 | 用 2026-11 的完整事件表回测 2024 年，事后新闻解释事前预测 |
| 分省处理 | 全国共同事件强度 × 省级暴露权重，或 3–4 组分层收缩 | 给 31 省各估一个系数 |
| 评估 | 冻结判据、滚动起点、配对检验、安慰剂、消融 | 单次切分、只看平均、测试窗反复使用 |
| 目标层 | 结构/份额、事件受影响起点 | 全国总量（已被 M2 做到 17.10%，且外因回测增益仅 −0.04pp） |

### 0.2 需要拍板的事

1. **Phase 1 是否按本文协议开跑**：建议开。不新增采购、不建库、不接生产；使用现有模型路由与本地数据。
2. **主目标是否先做全国 NEV 份额**：建议是；省级族份额放到 Phase 2，Phase 1 不通过不跑 Phase 2。
3. 只有 Phase 2 扩省、Phase 3 接生产/改默认配置时，才需要再次确认。

---

## 1. 基线核对（不沿用过期结论）

### 1.1 特征与模型：外因没有进模型

| 层 | 现状 | 证据 |
|---|---|---|
| 特征工厂 | 只有 `month / month_sin / month_cos / cny / t` + 各序列 lag1/2/3/6/12 + roll3/roll12 | [build_features.py](../forecast-engine/features/build_features.py#L23-L39) |
| M2 LightGBM | 全局分位数回归，特征即上述集合，无政策、价格、宏观、事件 | [m2_lgbm_quantile.py](../forecast-engine/models/m2_lgbm_quantile.py#L21-L35) |
| M3 Chronos-2 | 零样本单序列；`predict_quantiles(inputs=ctx, ...)` 只传历史值，未传历史/未来协变量 | [m3_chronos.py](../forecast-engine/models/m3_chronos.py#L103-L109) |
| 事件层 | 模型输出后再乘事件系数；只有 `evidence_tier=T1` 才进 base | [adjust.py](../forecast-engine/events/adjust.py#L61-L70) [adjust.py](../forecast-engine/events/adjust.py#L127-L199) |
| 回测 | M1/M2/M3/ENS 滚动起点；指标只有 MAPE、WAPE、区间覆盖，无“有/无外因”模型内对照 | [backtest.py](../forecast-engine/eval/backtest.py#L45-L105) |

**含义**：任务书里的 B 组（结构化外因）在生产里尚未实现。此时直接做 C 组，C 相对 A 的任何改善都无法区分是“外因”还是“LLM 事件”带来的。

### 1.2 外因系数：可用的很少，且增益很小

| 事实 | 数字 | 证据 |
|---|---|---|
| 系数台账 | 19 行系数 / 59 行乘数，版本 `p1-2026-11-23` | [events.csv](../forecast-engine/data/events.csv#L2-L4) |
| 当前可用 | 2024-08 报废翻倍 +19.4%（历史，仅回测）；2026-01 购置税减半 `conditional`；2026 全年乘数只有先验 0.92–0.95 | [events.csv](../forecast-engine/data/events.csv#L19) [events.csv](../forecast-engine/data/events.csv#L49) [B_batch_results.md](../forecast-engine/share-files/tasks/CHRONOS-012/outputs/B_batch_results.md#L99-L108) |
| 严格口径回测（`policy_ledger.csv`） | 台账 3 条事件、reviewed 0 条，两版 WAPE 逐格相同，Δ=0.00pp | [exog_backtest.md](../forecast-engine/share-files/tasks/CHRONOS-007/outputs/exog_backtest.md#L5-L25) |
| 机制自检（不作结论） | 把未评审系数也乘进去，total h=6 仅 −0.04pp（12.54%→12.50%）；受影响起点 −0.64pp（20.01%→19.37%） | [exog_backtest.md](../forecast-engine/share-files/tasks/CHRONOS-007/outputs/exog_backtest.md#L31-L40) |
| 识别结果 | A 批 8 设计 + B 批 5 设计全部 `no`，新增可用系数 0 | [TASKS.md](../forecast-engine/share-files/TASKS.md#L31) |
| 失败主因 | 全国同步政策无干净对照；广东等单处理省前趋势在事件前 7 年就破；B1 的 −19%~−28% 是“精确的错数”，混合了趋势减速 | [A_batch_results.md](../forecast-engine/share-files/tasks/CHRONOS-012/outputs/A_batch_results.md#L51-L56) [B_batch_results.md](../forecast-engine/share-files/tasks/CHRONOS-012/outputs/B_batch_results.md#L41-L45) |

**含义**：政策乘数不是“还没做”，是“做了 13 个设计、0 个可用”。LLM 若用来生成系数，是在重复已失败的识别路径；LLM 若只用来抽取事件属性，才是补覆盖。

### 1.3 TFT-146 的真实结论：协变量增益窄、脆、不可外推

| 实验 | 结果 | 含义 |
|---|---|---|
| 季节朴素 vs TFT 单变量 | 测试窗 MASE 纯电 0.628、插混 0.717、常混 0.599；TFT 2.09→0.926 等仍输朴素 | 日历特征是 TFT 必配，但单变量 TFT 不稳定 |
| TFT + 总量 + 政策（BEV） | 4 折 MASE 0.846 vs 朴素 1.253 | 唯一稳定超越朴素的正结果 |
| 四类型复跑 | BEV 打平（1.246 vs 1.253）；燃油 TFT 基线 0.763 vs 0.837；PHEV、HEV 输朴素 | 正结果没有跨类型复现 |
| 渗透率协变量 | BEV 0.846→1.504 | “把答案的影子喂给模型”，共线直接吃掉增益 |
| Optuna 40 trials | 验证窗 0.921，测试窗 1.389（默认 1.120） | 18 个验证点撑不起超参排名，调参过拟合 |

来源：146 服务器交接文档《TFT 训练与验证实验总结》第 35–72、108–110 行（外部交接材料，未在本仓库复跑）。

**含义**：即使是有明确业务含义的协变量（总量、购置税、以旧换新），TFT 的增益也只在一个类型上出现，且被共线特征轻易抵消。LLM 情绪分若与趋势/渗透率高度相关，结果会重复渗透率协变量的失败。

### 1.4 结构误差：LLM 特征最该打的地方

| 事实 | 数字 | 证据 |
|---|---|---|
| 生产 M2 测试集 | total WAPE 17.10%；h=1 6.61% → h=12 32.71% | [report.md](../outputs/model-selection/20261130-ms01/report.md#L3) |
| 验证集结构对比 | M2 四分量 WAPE 23.64%，Chronos-2 14.12%；M2+M3 集成结构改善 24.87% | [report.md](../outputs/model-selection/20261130-ms01/report.md#L9-L16) |
| 分段最差（验证集） | ICE h=1：M2 19.76% vs Chronos 7.62%；PHEV h=12：36.44% vs 8.71% | [report.md](../outputs/model-selection/20261130-ms01/report.md#L32-L40) |
| 省级 140 格诊断 | 族层主导 121/140=86.4%；族层中位绝对对数误差 0.248 vs 拆分 0.127；族份额误差 0.224、省总量 0.117 | [diag_140_results.md](../forecast-engine/share-files/tasks/CHRONOS-015/outputs/diag_140_results.md#L8-L13) |
| 共同漂移 | 族份额误差的跨省共同分量解释方差 51%~67%；h=12 族份额误差 0.422 | [diag_140_results.md](../forecast-engine/share-files/tasks/CHRONOS-015/outputs/diag_140_results.md#L42-L56) |

**含义**：总量已经不难，难的是“动力结构/族份额”。如果 LLM 事件特征要证明价值，最合理的战场是结构层和事件受影响起点，而不是全国总量。

### 1.5 数据可用性：能回测的文本只有政策原文库

| 数据 | 覆盖 | 能否进 58 个月回测 | 证据 |
|---|---|---|---|
| 自采政策原文库 | 1,151 条（国家级 112 / 省级 1,039），2022-01-07~2026-11-19 | **能**，Phase 1 唯一足够长的文本源 | [DATA-STATUS.md](../DATA-STATUS.md#L39) [card_seed.py](../forecast-engine/ingest/card_seed.py#L356-L383) |
| 手工政策台账 | 回测用 `policy_ledger.csv` 3 条事件；生产系数表 19 行、2 个可用事件 id | 能，但覆盖面窄，作 B 组 | [events.csv](../forecast-engine/data/events.csv#L2-L4) [exog_backtest.md](../forecast-engine/share-files/tasks/CHRONOS-007/outputs/exog_backtest.md#L5-L10) |
| 品牌价格权益台账 | 12,817 行、134 品牌/2,163 车型，as_of 2026-11-30 | **待核**：历史覆盖未验证，暂不进 Phase 1 | [DATA-STATUS.md](../DATA-STATUS.md#L78) |
| 社媒/口碑 | 2026-07~2026-11（4–5 个月） | **不能**：不足以覆盖 58 个月，h=3/6 起点不足 | [DATA-STATUS.md](../DATA-STATUS.md#L35-L37) |
| MKT-004 热榜面板 | 2026-11 起 | **不能**：只能前向积累 | [TASKS.md](../forecast-engine/share-files/TASKS.md#L35) |
| 新车上市事件 | CHRONOS-007 T001 已验证 | **不重复**：当前形态不值得当总量外生特征 | [TASKS.md](../forecast-engine/share-files/TASKS.md#L26) |
| 分省油价 | 31 省 × 1,550 省月，2022-01~2026-02 | 解释性上下文；D5/D6 不过，不作强特征 | [HANDOFF.md](../forecast-engine/share-files/HANDOFF.md#L17-L22) |

**含义**：“市场情绪得分”当前不是“效果不好”，而是**没有可回测的历史文本**：社媒口碑只有 4–5 个月，热榜面板从 2026-11 才开始。要验证情绪特征，要么补历史，要么接受短窗验证（h=1 最多 4 个起点，h=3/6 不足），不能拿 58 个月回测的结论去套。

---

## 2. 判断：LLM 补了什么、重复了什么

| 问题 | 判断 | 依据 |
|---|---|---|
| LLM 事件抽取是否补了现有外因没覆盖的东西？ | **补覆盖**。政策原文库 1,151 条、省级 1,039 条，现有生产系数表只有 2 个可用事件 id；竞品降价、新车上市、地方刺激等类别没有进入预测特征 | [DATA-STATUS.md](../DATA-STATUS.md#L39) [events.csv](../forecast-engine/data/events.csv#L2-L4) |
| LLM 生成政策冲击系数是否重复造轮子？ | **重复且更危险**。现有 13 个识别设计 0 个可用；LLM 不能创造对照组，只会把“不可信的反事实”写得更像真的 | [A_batch_results.md](../forecast-engine/share-files/tasks/CHRONOS-012/outputs/A_batch_results.md#L111-L116) [B_batch_results.md](../forecast-engine/share-files/tasks/CHRONOS-012/outputs/B_batch_results.md#L41-L45) |
| LLM 情绪分是否已被现有外因覆盖？ | **没有，但当前不可验证**。口碑/热榜历史太短；且情绪分与趋势/渗透率极易共线，需先做残差化与消融 | [DATA-STATUS.md](../DATA-STATUS.md#L35-L37)；TFT-146 交接文档第 71–72 行 |
| 先做 LLM 还是先做结构化外因？ | **先 B 后 C**。生产 M2 现在没有任何外因；C 对 A 的增益会把 B 的功劳算给 LLM | [build_features.py](../forecast-engine/features/build_features.py#L23-L39) [m2_lgbm_quantile.py](../forecast-engine/models/m2_lgbm_quantile.py#L21-L35) |

**结论：补覆盖，不补识别。** 正确的分工是：
- LLM：把 1,151 条政策原文、以及后续竞品/价格文本，抽成可核验的事件属性；
- 规则层：按“月份 × 省份 × 能源”聚合，保留事件数、金额、有效天数、适用范围、置信度；
- 数值模型：LightGBM/Chronos-2/TFT 使用这些特征；
- 系数：由准实验/先验迁移估计，或人工情景假设；LLM 不产系数；
- 评估：C 对 B，不是 C 对 A。

---

## 3. 主要失败模式与对策

| # | 失败模式 | 本项目证据 | 对策 | 验收动作 |
|---|---|---|---|---|
| 1 | LLM 打分不可复现/漂移 | 模型版本、提示词、温度都会改变输出；现有 event 表没有 LLM 抽取字段 | 固定模型版本与提示词；温度 0；同一输入两次抽取一致率 ≥95%；结构化字段能用规则解析的不用 LLM；按内容哈希缓存 | 抽 100 条重跑，字段一致率 <95% 即失败 |
| 2 | 未来信息泄漏 | 现有 event 表是 2026-11 快照；用它回测 2024 年会带入事后修订；LEAF 基准显示无事实核查时 8.6% 事件含前视泄漏 | 三时间戳：`publish_time / observed_time / effective_start`；每个起点重建事件表；未来生效事件仅在起点前已公告时可用；事实核查模块强制引用原文 | 逐起点审计，`observed_time > origin` 的事件数必须为 0；100 条抽样引用可追溯率 100% |
| 3 | 与历史序列共线，增益被吃掉 | TFT-146 渗透率协变量把 BEV MASE 0.846→1.504；LLM 情绪常是趋势/销量的滞后影子 | 事件特征先对 A 组特征（滞后、趋势、渗透率）做残差化；VIF <5；消融必须显示“去掉事件特征后变差” | 残差与趋势/渗透率相关 <0.7；VIF ≥5 即回退重设计 |
| 4 | 单点系数覆盖不了分省异质性 | CHRONOS-012 A2/B3 省级 DiD 前趋势全破；广东是异质处理单位；31 省各估系数自由度不够 | 全国共同事件强度 × 省级暴露权重（NEV 份额、限购状态、收入）；最多 3–4 组分层收缩；不估 31 个系数 | 分组系数与全国系数对比；省级 guard set 恶化格数 ≤2 |
| 5 | 评估口径不严，自欺 | 2025-07~2026-10 测试窗已被模型选型消耗一次；58 个月、30 个开发起点，平均指标容易被单省/单月拉动 | 冻结判据后再跑；滚动起点；配对 block bootstrap；安慰剂（事件日期平移 ±3/6 月）；分 horizon/分动力报告；新测试窗从 2026-11 起 | 主判据、安慰剂、泄漏、共线四项全过才算通过；任一不过即停 |
| 6 | 目标选错：优化总量而非结构 | M2 total 17.10%（测试集），结构 23.48%；验证集 PHEV h12 36.44%；族份额主导 86.4% 的坏格 | 主目标用全国 NEV 份额；第二阶段用省级族份额；总量只作 guard，不作主判据 | 主目标 WAPE 改善；总量退化 >2% 即失败 |
| 7 | 把“未验证”说成“不可行” | 社媒口碑仅 4–5 个月，热榜 2026-11 起；这不等于情绪无效 | 明确写“当前无足够历史文本可回测”；给出补历史或短窗验证两条路，不直接判死 | 文档与汇报中逐条标注“已验证/未验证/不可回测原因” |

---

## 4. 分阶段路径（可立即开工）

### Phase 0：冻结协议（先写后跑，1 页）

冻结件必须写清：
- 目标变量、口径、样本期、预测起点、horizon；
- A/B/C/D 四组特征清单与特征个数；
- 参数个数、训练窗长度、残差自由度（线性稳健性模型事件特征 ≤3 个、训练窗 ≥24 个月，df>0；树模型另报有效样本/特征比与置换重要性）；
- 主判据、安慰剂、泄漏检查、共线检查、止损条件；
- 数据版本、特征版本、模型版本、随机种子。

冻结后不得因结果改阈值、切样本、换窗口。参照 CHRONOS-012 的做法：判据先冻结，跑后未改 [A_batch_results.md](../forecast-engine/share-files/tasks/CHRONOS-012/outputs/A_batch_results.md#L3-L4)。

### Phase 1：全国 NEV 份额的 A/B/C/D 最小验证

**目标**：全国月度 NEV 份额 = `(bev + phev) / total`，2022-01~2026-10（58 个月）。选它是因为政策事件直接作用于 NEV vs ICE，且 M2 结构误差显著大于总量误差。

**模型**：LightGBM 分位数 P50，沿用 M2 超参，不调参；另跑 Ridge/OLS 作稳健性。Phase 1 不跑 TFT/Chronos-2——样本短、协变量接线未做，先排除工程噪声。

**特征分组**：

| 组 | 特征 | 目的 |
|---|---|---|
| A | 现有 M2 特征（lag1/2/3/6/12、roll3/12、month sin/cos、CNY、t） | 基准 |
| B | A + 结构化外因：NEV 购置税率、以旧换新金额/哑变量、手工台账政策有效天数 | 证明“结构化外因入模”是否有用 |
| C | B + LLM 事件特征：国家级政策生效数、补贴金额合计、政策强度规则值、省级政策按销售份额加权的暴露度（最多 4 个） | 证明 LLM 抽取是否比手工台账多出增量 |
| D | C 逐类移除（政策数 / 补贴金额 / 省级暴露） | 哪类事件真正有用 |

**起点与视界**：分两段，避免复用已被模型选型消耗的测试窗。

- **1A 开发/验证**：2023-01~2025-06 共 30 个月度起点（最早起点至少 12 个月历史，满足 lag12/roll12；线性稳健性模型另要求训练窗 ≥24 个月）；h=1/3/6 为主。这一段只用于“是否值得建事件库”的 go/no-go，不宣称生产可替换。
- **1B 干净测试**：2026-11 之后新增实际值到位后，从 2026-11 起另开测试窗，只跑一次；h=12 需等满 12 个月，先作次要参考。
- **2025-07~2026-10 已被模型选型使用一次** [report.md](../outputs/model-selection/20261130-ms01/report.md#L24-L30)，本实验不得用它作为通过依据；最多做描述性复现，且必须在报告中标注“已见窗口，不作结论”。

**时点口径**：每个起点只用 `observed_time` 或 `publish_time` ≤ 起点月末的事件；未来生效事件仅在起点前已公告时可用。事件表按起点重建，不用 2026-11 快照回填。政策原文库当前字段只有 `publish_date`、没有 `observed_at` [card_seed.py](../forecast-engine/ingest/card_seed.py#L361-L366)，因此以 `publish_date` 作为可达时间，并按原文哈希冻结版本；后续修订不得回填到历史起点。

**指标**：份额 WAPE、MAE（百分点）、相对季节朴素份额的 MASE；分 horizon 报告。

**通过判据（冻结）**：

1. **主判据**：C 对 B，1A 的 30 个起点中，WAPE 中位相对改善 ≥8%，且 ≥60% 起点改善；1B 干净测试需同向且幅度不低于 1A 的一半。
2. **短视界**：h=1 相对改善 ≥5%（事件信息应最先在短期体现；h=1 不过，大概率是伪信号）。
3. **不退化**：任一 horizon 或任一动力序列相对 B 退化不超过 5%。
4. **安慰剂**：事件日期整体平移 ±3/6 个月，200 次抽样的中位改善 < 真实改善的 1/2；否则判伪。
5. **泄漏**：`observed_time > origin` 的事件数为 0；100 条抽样中事件类型/地区/日期/来源的人工核验准确率 ≥90%（日期/来源 ≥95%）。
6. **共线**：事件特征对 A 组残差化后，与趋势/渗透率相关 <0.7；VIF <5。
7. **统计**：按起点配对 block bootstrap 2,000 次，改善的 90% CI 不含 0；符号检验 p<0.10。

**不通过就停**：

- C 对 B 不过 → 停止 LLM 特征路线；事件库保留作情景/解释，不建平台、不接生产。
- B 对 A 不过、C 对 B 也不过 → 结构化外因和 LLM 事件都不进模型；LLM 只做解释。
- C 对 B 过、B 对 A 不过 → 增益来自 LLM 独有类别；可进 Phase 2，但仍需 guard set 与安慰剂复验。
- 1A 过、1B 干净测试不过 → 只保留研究结论，不接生产、不扩省；等下一段新增数据再验一次，不反复换窗口救结果。

**产物**：`outputs/llm-forecast-eval/<run-id>/` 下协议、逐格回测记录、指标表、安慰剂分布、泄漏审计、结论 md。只读，不写业务库。

### Phase 2：省级族份额（仅 Phase 1 通过后）

- 目标：省级 `(phev + erev) / total` 族份额，31 省 × 58 个月；这正是 CHRONOS-015 证明的误差主战场。
- 特征：C + 省级暴露权重（NEV 份额、限购状态、收入分组）；最多 3–4 组分层，不估 31 个系数。
- 基线：生产族份额模型（F_C / CHRONOS-015 设计），不是季节 naive。
- 起点：同样分 2A 开发/验证（2023-01~2025-06，30 个）与 2B 干净测试（2026-11 之后另开）；不使用 2025-07~2026-10 作为通过依据。
- 通过判据：同 Phase 1 的主判据与安慰剂；另加 guard set——现有 444 个可用格中，恶化 >1pp 的格数 ≤2；西藏 4 格样本不足，排除。
- 不通过：不扩到 31 省，保留全国层结论。

### Phase 3：Chronos-2 / TFT 协变量（仅 Phase 1/2 通过后）

- Chronos-2 原生支持 past-only、known future、categorical 协变量（Amazon Science / arXiv 2610.41956），但当前封装没有接线 [m3_chronos.py](../forecast-engine/models/m3_chronos.py#L103-L109)。Phase 3 先实现协变量透传，再在同一冻结协议下对照 LightGBM C 组。
- TFT 只在 146 环境做稳健性复验；不重复 Optuna 调参，不使用已消耗的 2025-07~2026-10 测试窗；用 2026-11 之后新增数据另开测试窗。
- 注意：AutoGluon 文档明确“协变量不一定有用，更多协变量不必然更准”，因此 Phase 3 的目标是验证，不是默认启用。

### Phase 4：生产与智能体（仅前三阶段通过后）

- 生产：事件库按起点快照、特征开关默认关闭、失败回退到现有 M2；监控预测偏差、区间覆盖、事件抽取质量。
- 智能体：LLM 负责事件链解释、情景推演、风险提示；没有 Phase 1/2 证据前，不得宣称“LLM 提升了预测准确率”。

---

## 5. TimeCopilot 经验取舍

已实际阅读 `D:\work\workspace\workbuddy\预测\timecopilot` 的 `SKILL.md`、`forecasting-workflow.md`、`model-licensing.md`、`select_forecast_model.py`。取舍如下：

| 机制 | 是否借鉴 | 理由 |
|---|---|---|
| Agent 层 / Forecaster 层分离 | **借鉴** | LLM 做数据体检、候选解释、结果说明；数值计算交给已验证模型 [SKILL.md 第 9–13、29–44 行] |
| 滚动交叉验证、先击败 SeasonalNaive | **借鉴** | 与本项目“滚动起点 + 季节朴素基线”一致；任何复杂模型先过朴素基线 [forecasting-workflow.md 第 92–109 行] |
| 候选池从简单到复杂 | **借鉴** | 先 LightGBM/统计基线，再 TFT/Chronos；不默认上最复杂模型 |
| 生产模式固定已验证模型 | **借鉴** | 研究可自动选型，生产固定模型，LLM 只做解释与监控 [forecasting-workflow.md 第 151–165 行] |
| 每次运行自动选模型 | **不借鉴** | 增加方差与调用成本；本项目样本短，自动选型容易过拟合验证窗（TFT-146 Optuna 已是反例） |
| LLM 直接产预测数值/特征分数 | **不借鉴** | TimeCopilot 明确禁止 LLM 凭印象给预测值；它不提供“LLM 事件特征”能力 [SKILL.md 第 11–13 行] |
| TimeGPT / 外部预测 API | **不借鉴为默认** | 商业依赖，不随 MIT 许可自动获得；本项目已有本地 Chronos-2/TFT，无需新增付费 API [model-licensing.md 第 69–79 行] |
| `select_forecast_model.py` 指标排序 | **可复用** | 只是客观排序，不替代建模与交叉验证；可作为 Phase 1 结果汇总工具 |

**一句话**：TimeCopilot 值得借的是“流程与纪律”，不是“包装层”。它的 LLM 是编排者/解释者，不是特征生成器；这恰好支持本项目“LLM 不产系数、只产可核验事件属性”的边界。

---

## 6. 外部证据（来源与可复现性）

| 来源 | 与本评估相关的结论 | 可复现性/适用边界 |
|---|---|---|
| Amazon Science《Introducing Chronos-2》及 arXiv 2610.41956 | Chronos-2 原生支持 past-only、known future、categorical 协变量 | 模型能力事实；本项目封装尚未接线，需自行实现并回测 |
| AutoGluon 1.5 Chronos-2 文档 | “协变量不一定有用，更多协变量不必然更准”；Chronos/Chronos-Bolt 不原生支持未来协变量 | 官方文档提醒；直接支持“先验证增量、不默认启用” |
| LEAF: A Living Benchmark for Event-Augmented Forecasting（arXiv 2605.16358） | 事件增强预测基准；无事实核查时 8.6% 事件含前视泄漏，加核查模块降到 1.6%；去掉核查会性能虚高 | 外部基准，非本项目数据；只借“事实核查 + 时点审计”机制，不借具体增益 |
| Agentic LLM Orchestration 硕士论文（Lund University） | LLM 作为编排者而非数值预测器；数值计算委托给已验证统计实现；只有在特定条件下 LLM 事件推理才产生可靠信号 | 外部研究；与 TimeCopilot 的 Agent/Forecaster 分工一致 |
| LLM-based Agents for Forecasting: Methods, Training, Evaluation（alphaXiv 2608.23058） | LLM 预测评估存在 feature leakage / lookahead bias 与数据污染两类泄漏 | 评估方法论参考；支持本项目的起点重建与冻结判据 |

**说明**：以上外部结果均不能直接当作本项目的增益证据；本项目结论以第 1 节的仓库内证据和第 4 节的冻结实验为准。

---

## 7. 附录：证据索引与开放项

### 7.1 关键文件索引

| 主题 | 文件 |
|---|---|
| 特征工厂 | [build_features.py](../forecast-engine/features/build_features.py#L23-L39) |
| M2 LightGBM | [m2_lgbm_quantile.py](../forecast-engine/models/m2_lgbm_quantile.py#L21-L35) |
| M3 Chronos-2 | [m3_chronos.py](../forecast-engine/models/m3_chronos.py#L61-L109) |
| 事件修正引擎 | [adjust.py](../forecast-engine/events/adjust.py#L61-L199) |
| 系数硬门 | [coefficient_source.py](../forecast-engine/events/coefficient_source.py#L56-L68) |
| 端到端管线 | [run_forecast.py](../forecast-engine/run_forecast.py#L117-L145) |
| 滚动回测 | [backtest.py](../forecast-engine/eval/backtest.py#L45-L105) |
| 模型选型结论 | [report.md](../outputs/model-selection/20261130-ms01/report.md#L3) |
| 政策系数 A 批 | [A_batch_results.md](../forecast-engine/share-files/tasks/CHRONOS-012/outputs/A_batch_results.md#L8-L13) |
| 政策系数 B 批 | [B_batch_results.md](../forecast-engine/share-files/tasks/CHRONOS-012/outputs/B_batch_results.md#L8-L14) |
| 140 格误差诊断 | [diag_140_results.md](../forecast-engine/share-files/tasks/CHRONOS-015/outputs/diag_140_results.md#L8-L13) |
| 有/无外因回测 | [exog_backtest.md](../forecast-engine/share-files/tasks/CHRONOS-007/outputs/exog_backtest.md#L5-L25) |
| 数据源状态 | [DATA-STATUS.md](../DATA-STATUS.md#L13-L41) |
| 任务索引 | [TASKS.md](../forecast-engine/share-files/TASKS.md#L19-L34) |
| TFT-146 交接 | 任务附件 `TFT_146实验总结_给Trae.md`（外部材料，未入库；本仓库未复跑） |

### 7.2 开放项（不阻塞 Phase 1）

1. 品牌价格权益台账的历史覆盖未验证；验证通过后，竞品降价特征可进 Phase 2。
2. 社媒/口碑历史只有 4–5 个月；要做情绪特征，需先补历史或接受短窗验证。
3. 2015-10 购置税减半 → 2022-06 的系数迁移路径（A 批建议）尚未跑；它是“政策系数”唯一可能干净的来源，但与 LLM 无关，应单独立项。
4. M2 区间覆盖率恒 100%（过宽无信息量），与本路线无关，但会干扰“特征是否改善不确定性”的判断；Phase 1 只看点误差，不看区间。

---

**最终建议**：把这条路线拆成两件事——**“LLM 事件结构化”值得做，且应先于“LLM 系数/情绪分”**；**“LLM 直接产强特征”目前是未验证，不能当默认方案，只有 Phase 1 的 C 对 B 通过冻结判据才成立**。先花最小成本跑完 Phase 1，再决定是否进入省级、Chronos-2/TFT 协变量和生产集成。
