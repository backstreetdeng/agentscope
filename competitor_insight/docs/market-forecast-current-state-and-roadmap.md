# 市场预测板块：现状与落地路线

> 文档性质：内部现状说明 + 落地路线，不是对外材料。
> 编写日期：2026-11-16。适用对象：市场预测板块（`/#forecast-engine`）及 `forecast-engine/` 引擎。
> 数据快照：`forecast-engine/share-files/月度销量-省份.xlsx`，SHA256 `078af48f…746bb1`，截止 2026-09。
> 标注约定：**【实测】** 本次或前序会话实际运行/读取得到；**【估算】** 由已知公式或样本外推；**【未核实】** 代码或文档未给出证据，需要补证。

---

## 0. 结论先行

### 0.1 一句话结论

**三条链路都能跑出数，但没有一条达到“可交付业务使用”。** 页面 Chronos-2 / SARIMAX 在真实数据上的短期（h1–6）表现优于季节 naive，但区间覆盖不达标；引擎 LightGBM M2 在真实数据上总量和纯电/插混反而不如 M1 季节基线；分省份额法在仅 6 个月样本上明显优于省级 naive，但样本不足以支撑业务验收。全部输出当前都是 `real_unvalidated`。

### 0.2 四层各一句结论

| 层 | 一句结论 |
|---|---|
| 数据层 | 唯一真源是用户提供的省份工作簿（177 月 × 31 省 × 四类动力，2012-01~2026-09），派生为两份 CSV + meta；主库 `market.db` 仍是模拟占位，真实数据只在每次任务的私有副本中入库；vectordb 的销量表颗粒度与口径均不匹配，不能作为预测输入。 |
| 模型层 | 实际在跑 6 类模型：Chronos-2、SARIMAX、LightGBM M2、M1 季节基线、M3 Chronos（仅回测/未启用集成）、分省份额法与省级季节基线；真实数据下 SARIMAX 12 个月 WAPE 13.43%、Chronos 12.72%，均优于季节 naive 14.21%，但引擎 M2（MAPE 18.46%）劣于 M1（17.09%）。 |
| 参数与维度层 | 支持 5 档动力、31 省、三情景、固定 P10/P50/P90；但目标年 2027、分位、回测窗口、LGBM 超参、份额阻尼与上限、春节表、SARIMAX 阶数均硬编码；批发/上险、增程独立、车型级、分省×动力独立预测均不支持。 |
| 现状与卡点 | 8 个页签中只有“指标查询”接近内部可用（只读）；其余均只能演示。最大卡点不是界面，而是年度区间口径未定、模型精度未过门槛、数据与工程链未固化。 |

### 0.3 最关键的三个卡点

1. **年度区间不可用**：当前年度 P10/P90 是 12 个月度分位数的直接加总（完全相关假设），未做年度覆盖率校准；引擎 M2 总量区间覆盖率实测 98.6%，说明区间过宽而不是可靠。
2. **模型选择没有业务结论**：真实数据下 M2 在总量、纯电、插混上均不如 M1；广东插混到底用 M1、M2、Chronos 还是 SARIMAX 尚未定；页面只并列展示，不自动选优。
3. **数据与工程链未固化**：主库仍是模拟数据、`load_wide()` 不按 source 过滤、目标年写死 2027、`events.csv` 系数无评审记录。任何一条都会让结果“能跑但不能审计/不能复用”。

### 0.4 当前能交付 / 不能交付

| 能力 | 当前状态 | 判定 |
|---|---|---|
| 内部查看全国历史零售（总量/纯电/插混/普混/燃油） | 指标查询页签可读，带来源与截止月 | 有条件可用（内部） |
| 全国 2027 情景预测（base/bull/bear） | 可出数，年度区间未校准 | 只能演示 |
| 全国历史回测（Chronos/SARIMAX/引擎 M1/M2） | 可出数，协议与数字可追溯 | 内部证据，不可作为验收 |
| 分省总量拆分与分省回测 | 可出 31 省份额与 6 个月回测 | 只能演示 |
| 假设推演（改事件系数） | 内存重算，可看 delta | 只能演示 |
| 对外发布任何数字 | 全部 `external_citation_allowed=false` | 禁止 |

---

## 1. 数据层

### 1.1 数据链路

```
用户工作簿（唯一真源）
  forecast-engine/share-files/月度销量-省份.xlsx
        │
        ├─ data/build_retail_from_workbook.py
        │     → data/retail_monthly.csv（全国 5 序列）
        │     → data/retail_monthly.meta.json
        │
        └─ data/build_province_from_workbook.py
              → data/province_monthly_real.csv（31 省 × 4 动力）
              → data/province_monthly_real.meta.json
                        │
        ┌───────────────┴────────────────┐
        │                                │
  页面 Chronos/SARIMAX            引擎（每次任务私有副本）
  直接读工作簿（只读）            复制 forecast-engine → runtime/forecast-engine-runs/<run_id>/engine
  不入库                          → 首次调用 ingest CSV 到副本内 market.db
                                  → worker 子进程执行工具，输出单一 JSON
```

关键设计：**源工作簿、源 CSV、源数据库都只读**；引擎每次任务复制一份私有副本，副本内重新建库，不写回源目录。

### 1.2 源数据覆盖与口径

| 项目 | 事实 | 标注 |
|---|---|---|
| 时间范围 | 2012-01 至 2026-09，共 177 个月 | 【实测】meta 与 CSV |
| 地区 | 31 个省级单位；代码要求工作簿恰好 31 省，否则拒绝生成“31 省份合计” | 【实测】`chronos2_data.py` |
| 动力 | 源数据 5 类：传统燃料、纯电动、常规混合动力、插电式混合动力、燃料电池；预测只用前 4 类，四类合计不含燃料电池 | 【实测】`ENERGIES` / `FORECAST_ENERGIES` |
| 全国序列 | `31省份合计 × 四类合计（不含燃料电池）` | 【实测】`FOUR_TYPES` |
| 口径 | 代码、页面、meta 均标注“零售”，单位“辆”；工作簿字段只有“数量”，本身无口径字段 | 【未核实】工作簿原始口径 |
| 分省粒度 | 省 × 月 × 4 动力，无“total”列，`ingest_province` 用四类求和生成 total | 【实测】CSV 头与入库逻辑 |
| 缺失处理 | 已出现月份中缺失的省/动力组合按 0；整月缺失拒绝按 0，直接报错 | 【实测】`ProvinceWorkbook.series` |
| 快照属性 | 当前工作簿是最终快照，不是 point-in-time；无法还原当时修订版本 | 【实测】代码无修订版本字段 |

### 1.3 派生文件与状态

| 文件 | 内容 | 规模 | 数据状态 | 谁在读 |
|---|---|---|---|---|
| `data/retail_monthly.csv` | 全国 `total/bev/phev/hev/ice` | 177 行 × 5 序列 + ym | `real_unvalidated`（meta source=`PROVINCE_WORKBOOK_V1`） | 引擎 ingest、指标查询、回测 |
| `data/retail_monthly.meta.json` | 来源、构建时间、工作簿与 CSV 哈希 | 1 份 | — | `ingest.py`、`forecast_engine_web.status()` |
| `data/province_monthly_real.csv` | 31 省 × 月 × 4 动力 | 5,487 行（177 × 31） | `real_unvalidated`（source=`PROVINCE_WORKBOOK_BY_PROVINCE_V1`） | `ingest_province.py`、分省回测、分省拆分 |
| `data/province_monthly_real.meta.json` | 来源、哈希、缺失处理说明 | 1 份 | — | 分省入库选择 |
| `data/province_monthly.csv` | 分省模拟占位 | — | `SAMPLE_PROVINCE_PLACEHOLDER` | 仅在真实 CSV/meta 缺失时回退 |
| `data/events.csv` | 7 条事件 × 三情景系数 | 7 行 | 调研假设，无 `evidence_url` | 引擎预测、假设推演、explain |
| `outputs/forecast_{base,bull,bear}.csv` | 引擎三情景输出 | 生成物 | — | `run_province.py`、本地脚本 |
| `outputs/chronos-002|003/<run_id>/manifest.json` | Chronos/SARIMAX 预测与回测证据 | 每任务 1 份 | 内部证据 | 页面恢复、复核 |

### 1.4 SQLite `market.db` 实际内容

表结构见 `forecast-engine/db/schema.sql`：`indicators`、`events`、`metric_dict`、`forecast_runs`。

| 表/来源 | 主库 `forecast-engine/db/market.db` 实际 | 说明 |
|---|---|---|
| `indicators`（全国） | 345 行 = 69 月 × 5 序列，`source=SAMPLE_PLACEHOLDER` | 【实测】2026-11-16 只读盘点；主库仍是模拟数据 |
| `indicators`（分省） | 10,695 行 = 31 省 × 69 月 × 5 序列，`source=SAMPLE_PROVINCE_PLACEHOLDER` | 【实测】同上 |
| `events` | 0 行 | 事件实际从 `data/events.csv` 读取，DB 事件表未使用 |
| `metric_dict` | 2 行（NEV 渗透率、零售总量） | 口径字典 |
| `forecast_runs` | 主库未见真实预测档案 | 真实运行写入任务私有副本的 `market.db`，主库不落 |

**为什么主库是模拟数据但页面能出真实数**：`ForecastEngineSession.prepare()` 复制引擎时排除 `market.db`，worker 首次执行时用 `data/retail_monthly.csv`（真实）在副本内重新 ingest，所以页面看到的是真实数据；主库本身没有重灌。这个差异是当前最容易误解的地方。

### 1.5 数据状态标签的含义

| 标签 | 触发条件 | 含义 | 页面文案 |
|---|---|---|---|
| `synthetic` | source 含 `SAMPLE` 或 `PLACEHOLDER` | 模拟占位，禁止引用 | “模拟数据” |
| `real_unvalidated` | 非模拟 source | 真实来源，但未通过业务验收 | “真实数据待验收” |
| `exploratory_snapshot` | 油价试验专用 | 探索性快照，非因果结论 | “内部试验” |

所有路径统一设置 `external_citation_allowed=false`，这是硬开关，不是提示。

### 1.6 为什么 vectordb 的销量表不能当预测输入

`competitor_insight/docs/vectordb-schema-current-state.md` 已记录本库结构与已知坑，其中 §6 第 7 条明确：本库的销量表都不是市场预测的全国/分省序列。

| 表 | 颗粒度 | 不能用的原因 |
|---|---|---|
| `public.new_car_monthly_sales*` | 跟踪车型/车系 × 月 | 不是全市场总量；车型覆盖范围不等于乘用车零售全量；聚合口径与乘联会不一致 |
| `public.sales_import` | 车型 × 月导入明细 | `metric_definition`、`source_caliber` 为空，批发/零售/合格证未标注 |
| `staging.sales_monthly` | 品牌 × 月，24 行 | 行数太少，无法覆盖 177 月 × 31 省 |

结论：**预测线不连 vectordb**。强行把车型级数据聚合为全国序列，会引入不可复现的口径混合；预测需要的“31 省 × 4 动力 × 177 月连续零售”只存在于工作簿派生 CSV。

### 1.7 数据截止时点对结论的影响

| 影响 | 说明 | 标注 |
|---|---|---|
| 2026 年只有 1–9 月 | 2026Q4 与 2026 全年无法核验；任何“2026 年全年”说法都是预测不是实际 | 【实测】 |
| 引擎预测窗口 | 数据截止 2026-09，引擎默认预测到 2027-12，实际是 15 个月预测（2026-10~2027-12） | 【实测】`horizon_months` |
| 页面年度展示 | 只展示 2027 年 12 个月加总，不展示 2026Q4 | 【实测】payload 与 JS |
| 回测乐观偏差 | 工作簿是最终修订值，回测时无法还原“当时能看到的数据”，存在修订导致的前视偏差 | 【未核实】偏差幅度 |
| 事件覆盖 | `events.csv` 只覆盖 2026-01~2027-12，2028 及以后没有系数 | 【实测】 |
| 春节特征 | `CNY` 表只到 2028 年；预测 2027 可用，2028 之后需维护 | 【实测】`build_features.py` |

---

## 2. 模型层

### 2.1 模型清单

| 代号 | 模型 | 服务对象 | 输入 | 输出 | 训练方式 | 回测协议 | 当前状态 |
|---|---|---|---|---|---|---|---|
| C1 | Chronos-2（本地权重） | 页面“销量预测/历史回测” | 工作簿单省/全国 × 单动力历史 | 月度 P10/P50/P90，1–24 月 | 零样本推理，不再训练 | 12 起点 × 12 月；另算最近 12 起点 × 1–6 月参考窗口 | 可用，`real_unvalidated` |
| S1 | SARIMAX `(0,1,1)(0,1,1,12)` | 页面“销量预测/历史回测” | 同上，至少 48 个月 | 月度预测均值 + 条件 80% 区间 | 每次调用按给定历史拟合 | 12 起点 × 12 月 | 可用，`real_unvalidated` |
| S2 | SARIMAX + 广东油价 | 页面“SARIMAX + 广东油价（内部试验）” | 广东插混 + 92 号油价月均价 | 同 S1 + 基准对照 | 同 S1，油价滞后 1 月为主、3 月敏感性 | 12 起点 × 12 月共同窗口 | 仅试验，限制广东/插混/≤12 月 |
| E1 | LightGBM 分位数 M2 | 引擎“引擎情景预测” | 全国 5 序列全部滞后/滚动/日历特征 | 月度 P10/P50/P90，递归多步 | 全历史拟合，每个动力 × 3 个分位模型 | 12 起点 × 6 月 | 可用，但精度未过门槛 |
| E0 | M1 季节 naive + 年化漂移 | 引擎“引擎回测”基线 | 单序列历史 | 点预测，无区间 | 无训练 | 12 起点 × 6 月 | 可用，当前优于 M2 总量 |
| E2 | M3 Chronos（引擎内） | 回测对照、可选集成 | 单序列历史 | P10/P50/P90 | 零样本 | 12 起点 × 6 月 | `USE_M3_ENSEMBLE=False`，未启用 |
| P1 | 分省份额法 | 分省拆分、分省回测 | 31 省总量历史 + 全国预测 | 31 省份额与总量 | 滚动 12 月均值 × 阻尼趋势 | 最近 6 月 × h=1 | 可用，样本不足 |
| P0 | 省级季节基线 | 分省回测对照 | 单省历史 | 点预测 | 上年同月直接外推 | 最近 6 月 × h=1 | 对照项 |

### 2.2 各模型职责与关键实现

**Chronos-2（C1）**
- 模型目录 `forecast-engine/_models/amazon__chronos-2`，显式路径，不下载。
- `status()` 以 `model.safetensors` 与 `config.json` 存在判断可用。
- 历史少于 30 个月拒绝；回测要求至少 `24 + 12 + 12 - 1` 个月。
- 输出后处理：每月下限 1 辆。
- **【未核实】** 实际权重版本：README 记录 `chronos-forecasting 1.5.3` 不含 `Chronos2Pipeline`，会降级使用 `amazon/chronos-bolt-base`；当前目录名是 `amazon__chronos-2`，但页面输出的 `model_revision='unknown'`，无法仅凭目录名确认是 Chronos-2 还是 Bolt-base。

**SARIMAX（S1/S2）**
- 固定阶数 `(0,1,1)(0,1,1,12)`，固定 `scale = 最近 min(60, n) 个月均值`，`maxiter=100`。
- 至少 48 个月；恒定序列拒绝。
- 区间是 statsmodels 的条件预测区间，不是校准后的分位区间。
- 油价试验只允许广东 + 插电式混合动力 + horizon ≤ 12；油价滞后 1 月为主试验、3 月仅敏感性；未来油价保持起点最近水平；标签 `exploratory_snapshot`。

**LightGBM M2（E1）**
- 全局模型：`total/bev/phev/hev/ice` 各训练 3 个分位数模型（0.1/0.5/0.9），特征含全部序列的滞后（跨序列信息）。
- 固定超参：`n_estimators=250, learning_rate=0.05, num_leaves=7, min_child_samples=8, subsample=0.9, colsample_bytree=0.9, random_state=42`。
- 递归多步：每一步把 P50 写回历史，再预测下一步。
- 区间校准：以 12 阶季节残差标准差为基准，`band = 1.2816 × sigma × 1.25`，并随 horizon 线性放宽 `×(1+0.25k)`；下界截 1。
- 对账：`reconcile()` 用 total 的 P50 按比例缩放四个动力，保证分动力加总等于总量。

**M1（E0）**
- `pred = max(y[t-12] × drift, 1)`，`drift = (y[t-1]/y[t-13])^(1/12)`；递归多步。
- 无预测区间，因此不参与覆盖率比较。

**M3（E2）**
- 引擎内 Chronos 封装，零样本；`USE_M3_ENSEMBLE=False`，当前不进入预测，只在回测中可作对照。
- 旧模拟数据的“M3 在燃油上最优、集成在插混上最优”结论**不能**用于真实数据。

**分省份额法（P1）**
- `share = 省总量 / 全国总量`；对目标月之前最近 12 个月取均值，再用近 6 月/前 6 月变化的一半（`damp=0.5`）做阻尼趋势，单省变化上限 `±10%`，最后归一化。
- 省总量 = 全国预测 × 省份额；分省加总恒等于全国。
- 省内动力结构用最近 12 个月均值静态拆分（`run_province.py`），不是分省×动力独立预测。

### 2.3 实测精度

#### A. 引擎 M1/M2（全国，MAPE，12 起点 × h=1..6）

数据：真实全国零售，177 月，截止 2026-09；协议：最近 12 个起点，逐月评估前 6 个月；指标：MAPE（逐点相对误差均值）。来源：`forecast-engine/README.md` 已知问题 5 + 本次代码核对。

| 序列 | M1 季节基线 | M2 LightGBM | M2 相对 M1 |
|---|---:|---:|---:|
| 总量 | 17.09% | 18.46% | 差 1.37pp |
| 纯电 | 14.48% | 19.94% | 差 5.46pp |
| 插混（含增程） | 23.54% | 33.49% | 差 9.95pp |
| 普混 | 17.18% | 15.35% | 好 1.83pp |
| 燃油 | 33.91% | 31.83% | 好 2.08pp |

M2 总量 P10–P90 覆盖率 **98.6%**（目标 80% ± 10），说明区间过宽，不是精度高。**【实测·README 记录】**

#### B. 页面 Chronos-2 / SARIMAX（全国四类合计，WAPE，12 起点 × 12 月）

数据：真实工作簿，177 月，截止 2026-09，`31省份合计 / 四类合计（不含燃料电池）`；协议：12 个起点各预测未来 12 个月；指标：WAPE、区间覆盖率。来源：`outputs/chronos-002/chronos-8eccd…/manifest.json`、`outputs/chronos-003/sarimax-223f0…/manifest.json`，本次直接读取。**【实测】**

| 预测期 | Chronos WAPE | SARIMAX WAPE | 季节 naive WAPE | Chronos 覆盖 | SARIMAX 覆盖 |
|---|---:|---:|---:|---:|---:|
| h=1 | 8.22% | **7.04%** | 11.04% | 66.7% | 91.7% |
| h=3 | 9.70% | **8.20%** | 12.10% | 75.0% | 83.3% |
| h=6 | 11.13% | **10.99%** | 12.39% | 66.7% | 75.0% |
| h=12 | **20.94%** | 25.83% | 22.81% | 50.0% | 50.0% |
| 12 月合并 | 12.72% | 13.43% | 14.21% | 66.0% | 75.0% |

补充：Chronos 另有一个“最近 12 起点 × 1–6 月”的参考窗口，WAPE 13.71%、naive 17.03%、覆盖率 62.5%。**该窗口与上表 h1–6 的起点集合不同，不能混用**；SARIMAX 实现没有这个参考窗口。

#### C. 分省份额法（MAPE，最近 6 月 × h=1）

数据：真实分省，31 省，截止 2026-09；协议：最近 6 个月，逐省单步；指标：省平均 MAPE。来源：`forecast-engine/README.md` 分省维度 + `eval/backtest_province.py`。**【实测·README 记录，本次未重跑】**

| 层级 | 省数 | 份额法 MAPE | 省级季节基线 MAPE |
|---|---:|---:|---:|
| 大省（份额 ≥ 5%） | — | 4.06% | 27.62% |
| 中部（2%–5%） | — | 7.65% | 31.56% |
| 小省（< 2%） | — | 8.97% | 未记录 |
| 全省平均 | 31 | **7.27%** | **29.39%** |
| 广东 | 1 | 3.94% | 未记录 |

样本仅 6 个月、h=1，且分省数据未验收，**不得单独对外引用**。

#### D. 模拟占位数据下的旧数字（禁止引用）

| 项目 | 数值 | 状态 |
|---|---:|---|
| M2 总量 MAPE | 6.65% | 模拟占位数据 |
| M2 区间覆盖率 | 86.1% | 模拟占位数据 |
| M3 Chronos-Bolt 总量 | 7.21% | 模拟占位数据 |
| M2+M3 集成总量 | 6.75% | 模拟占位数据 |

README 已明确：6.65% 与 86.1% 不可与真实数据结论比较，不得对外引用。

### 2.4 精度结论

1. **短期（h1–6）页面模型能打过 naive**：SARIMAX 比 naive 好 36%/32%/11%（h1/h3/h6），Chronos 好 26%/20%/10%。
2. **h12 明显退化**：Chronos 20.94%、SARIMAX 25.83%，SARIMAX 已劣于 naive 22.81%；12 个月点预测不宜单独使用。
3. **区间覆盖全部不达标**：目标 80% ± 10（70%–90%）；SARIMAX 12 月合并 75.0% 勉强在区间内，但 h1 91.7% 偏高、h12 50% 偏低；Chronos 各期 50%–75%，整体偏低；引擎 M2 98.6% 过宽。
4. **引擎 M2 不优于 M1**：真实数据总量、纯电、插混都更差；只在普混、燃油上略好。因此“引擎情景预测”目前的主模型选择缺乏数据支持。
5. **分省份额法方向正确**：7.27% vs 29.39%，但只有 6 个月、单步，不能证明多步与全年可用。

### 2.5 隔离运行机制

| 机制 | 实现 | 作用 |
|---|---|---|
| 任务私有副本 | `ForecastEngineSession.prepare()` 复制 `forecast-engine/`，排除 `__pycache__`、`*.pyc`、`market.db`、`outputs` | 不写源目录、不污染主库 |
| 首次入库 | 副本内首次调用写 `.initialized`，用 `data/retail_monthly.csv` 建库 | 每次任务用同一份 CSV 快照 |
| 子进程执行 | `scripts/forecast_engine_worker.py` 读取 `request.json`，stdout 只输出一个 JSON | 数值不经 LLM，不污染主进程 |
| 调用预算 | 单任务最多 8 次工具调用或 175 秒；回测子进程 300 秒超时 | 防止页面任务失控 |
| 证据落盘 | `request.json`、`tool-<seq>.json`、`web-job.json`、`worker-error.txt`、私有 `market.db` | 可复核、可恢复 |
| 页面任务 | `ForecastWebJobs` 只允许 4 个工具；`explain_forecast` 复制父任务快照 | 预测与解释在同一数据版本内 |
| Chronos/SARIMAX | 互斥 busy 锁；结果写 `outputs/chronos-002|003/<run_id>/manifest.json` | 重启后可按 run_id 恢复 |

---

## 3. 参数与维度层

### 3.1 支持矩阵

| 维度 | 当前支持 | 硬编码/限制位置 | 能否真正调整 | 数据限制 |
|---|---|---|---|---|
| 动力形式 | `total/bev/phev/hev/ice` 5 档；页面 Chronos 另有“四类合计” | `COLS`、`FORECAST_ENERGIES` | 不能增删档位 | 插混含增程，工作簿无独立增程列；燃料电池不入预测 |
| 省份 | 31 省 + `31省份合计`；Chronos/SARIMAX 可选任意省；引擎预测仅全国；分省拆分 31 省 | `ALL_PROVINCES`、`province_monthly_real.csv` | 不能选“大区”或自定义省组 | 31 省齐全；无城市/大区 |
| 预测期长 | Chronos/SARIMAX 1–24 月；油价试验 ≤12；引擎固定 2026-10~2027-12（15 月） | `chronos2_forecast.validate`、`run_forecast.end_ym` | 页面可调 1–24；引擎不可调 | 引擎只支持 2027 年展示 |
| 分位数 | 固定 P10/P50/P90 | `QUANTILES=(0.1,0.5,0.9)` | 不能改分位 | — |
| 起点/cutoff | Chronos/SARIMAX 可选 ≤ 数据最新月；引擎固定最新月 | `cutoff` 校验、`load_wide()` | 页面可调；引擎不可调 | 回测起点由数据长度决定 |
| 回测窗口 | Chronos 12×12（另 12×6 参考）；SARIMAX 12×12；引擎 12×6；分省 6×1 | `H=6`、`N_ORIGINS=12`、分省 `[-6:]` | 不能从页面调 | 分省只有 6 个月 |
| 外生事件 | `events.csv` 7 条，base/bull/bear 三组系数 | `data/events.csv`、`events/adjust.py` | 只能通过 `adjust_scenario` 改单条 base，且只在内存 | 无 `evidence_url`、无评审记录；只覆盖 2026–2027 |
| 口径 | 仅零售（retail），单位辆 | `metric='retail'` | 不支持批发/上险 | 工作簿无口径字段 |
| 情景 | `base/bull/bear` 固定三条 | `SCENARIOS` | 不能自定义情景集 | 情景语义未评审 |
| 目标年/展示年 | 2027 | `end_ym="2027-12"`、payload 断言、前端文案 | 不能切 2028 | 2028 数据不存在，需业务先定 |
| 模型选择 | 页面可在 Chronos/SARIMAX/油价间切换；引擎 M1/M2 只并列展示 | `USE_M3_ENSEMBLE=False`、页面无自动选优 | 不能自动路由 | 精度门槛未定 |
| 频率 | 月度 | 全链路 | 不支持周/季 | 源数据为月度 |

### 3.2 硬编码清单

| 位置 | 硬编码值 | 影响 | 改动成本 |
|---|---|---|---|
| `run_forecast.py` | `MODEL_VERSION="M2LGBM-Q-v0.1"`、`SCENARIOS`、`USE_M3_ENSEMBLE=False` | 版本与情景固定；M3 不启用 | 低 |
| `run_forecast.py` | `end_ym="2027-12"` | 引擎只能预测到 2027 | 中（需改 payload 与前端） |
| `scripts/forecast_engine_worker.py` | `forecast_payload` 只取 2027-01~2027-12，且断言恰好 12 个月 | 换成 2028 会直接报错 | 中 |
| `assets/forecast-engine.js` | 指标卡与表头写死“2027 年” | 目标年不可配 | 低 |
| `models/m2_lgbm_quantile.py` | `QUANTILES`、LGBM 超参、`1.2816×sigma×1.25`、`×(1+0.25k)` | 区间宽度与模型容量固定 | 中（需回测调参） |
| `features/build_features.py` | `CNY={2021..2028}` | 2029 起春节特征缺失 | 低 |
| `eval/backtest.py` | `H=6`、`N_ORIGINS=12` | 引擎回测协议固定 | 低 |
| `eval/backtest_province.py` | `sh.index[-6:]` | 分省只回测 6 个月 | 低 |
| `province/share_method.py` | `damp=0.5`、`cap=0.10` | 份额趋势强度固定 | 中（需验证） |
| `integrations/sarimax_forecast.py` | `(0,1,1)(0,1,1,12)`、`scale` 最近 60 月、`maxiter=100` | 模型规格固定 | 中 |
| `integrations/chronos2_forecast.py` | 模型目录、最少 30 月、`horizon 1–24` | 权重版本与范围固定 | 中 |
| `integrations/sarimax_forecast.py` | 油价试验仅广东/插混/≤12 月 | 不可扩展到其他省/动力 | 高（需新数据） |
| `events/adjust.py` | `SCOPE_MAP`：all/nev/bev/phev/hev/ice | 事件作用域固定 | 低 |

### 3.3 受数据限制、无法真正调整的维度

| 维度 | 现状 | 缺口 |
|---|---|---|
| 增程独立 | 插混 = 插混 + 增程 | 工作簿无增程列，无法拆 |
| 车型/品牌/价格带 | 不支持 | 只有省×动力总量；vectordb 的车型表口径不符 |
| 批发/上险 | 不支持 | 只有零售；公开可采的拆分有限 |
| 分省×动力独立预测 | 不支持 | 只有静态省内结构；份额法只拆总量 |
| 年度区间口径 | 只有“月度分位加总”一种 | 业务未选 A/B/C |
| 自动模型路由 | 不支持 | 无验收门槛与策略 |
| 事件系数自定义 | 只改单条 base，不持久化 | 无评审流程与证据字段 |

### 3.4 事件系数（`events.csv`）

| event_id | 期间 | 作用域 | base | bull | bear | 说明 |
|---|---|---|---:|---:|---:|---|
| `nev_tax_half_2026_27` | 2026-01~2027-12 | nev | 0.99 | 1.00 | 0.97 | 新能源购置税 2026–2027 减半，相对免税期轻度负向 |
| `tax_last_train_2027h2` | 2027-07~2027-12 | nev | 1.04 | 1.06 | 1.03 | 2028 恢复全额购置税，末班车前置 |
| `tradein_2027` | 2027-01~2027-12 | all | 1.015 | 1.02 | 1.005 | 以旧换新 2027 延续假设 |
| `l3_gb44721_202707` | 2027-07~2027-12 | bev | 1.04 | 1.05 | 1.03 | L3/L4 国标 2027-07 实施 |
| `replacement_cycle_down` | 2027-01~2027-12 | all | 0.975 | 0.99 | 0.95 | 换购周期下行 |
| `oil_price_high` | 2027-01~2027-12 | ice | 0.92 | 0.95 | 0.85 | 油价高位，燃油负向 |
| `oil_price_high_bev` | 2027-01~2027-12 | bev | 1.03 | 1.05 | 1.01 | 油价高位，纯电使用成本优势 |

规则与风险：
- 系数作用于分动力所有分位数，随后 **total = 四分量之和**，保持恒等式。
- 同一月份多条事件连乘，没有交互项、没有去重、没有置信度。
- `evidence_url` 全空；`note` 是假设描述，不是证据。
- `adjust_scenario` 只改 `mult_base`，只在本次任务内存中生效；`assumption_persisted_to_source=False`，不写回 CSV，也没有“谁/何时/依据”的审计记录。

---

## 4. 现状与卡点

### 4.1 逐页签真实度

| 页签 | 页面 key | 数据与模型 | 当前真实度 | 能演示 | 能交付业务 | 主要阻断 |
|---|---|---|---|---|---|---|
| 销量预测 | `chronos` | 工作簿 + Chronos-2 | 真实数据，未验收；权重版本未核实 | 是 | 否 | 无业务验收；区间覆盖不足 |
| 历史回测 | `chronos-backtest` | Chronos / SARIMAX / 油价 | 真实 12×12，有 WAPE/覆盖 | 是 | 否（内部证据） | 覆盖不达标；无验收门槛 |
| 引擎情景预测 | `forecast` | 真实 CSV + M2 + 对账 + 事件 | `real_unvalidated`，目标年写死 2027 | 是 | 否 | M2 不如 M1；年度区间未校准 |
| 引擎回测 | `engine-backtest` | 真实 CSV + M1/M2，12×6 | 页面展示 MAPE/覆盖 | 是 | 否 | 指标口径为 MAPE，与其他页 WAPE 不可直接比 |
| 分省回测 | `province-backtest` | 真实分省 + 份额法，6×1 | 7.27% vs 29.39%，样本 6 月 | 是 | 否 | 样本不足；分省未验收 |
| 假设推演 | `scenario` | 内存事件系数 + M2 重算 | 可算 delta，不落盘 | 是 | 否 | 系数未评审；无审计留痕 |
| 指标查询 | `indicator` | 真实 CSV 全国历史 | 只读查询，带截止月 | 是 | **有条件（内部）** | 数据未验收；无批发/上险 |
| 预测依据 | `explain` | 引擎修正链 + 父任务快照 | 仅同一任务内可用 | 是 | 否 | 无跨任务追溯 |
| 预测助手 | 非页签 | 本机分析 + DeepSeek 白名单 | 与数值链路分离 | 是 | 否 | 不在本次四层范围；不产生数值 |

### 4.2 能演示 vs 能交付

**能演示（当前）**
- 选省、选动力、选截止月、选 horizon，跑 Chronos/SARIMAX 预测与回测。
- 看全国 2027 三情景、分动力区间、NEV 渗透率、事件修正链。
- 看分省份额与 6 个月分省回测。
- 改单条事件系数看 delta。

**能交付业务使用（当前）**
- 仅“指标查询”可作为内部只读数据查询，且必须保留“真实数据待验收”标识。
- 其余全部不能：没有精度门槛、没有年度区间口径、没有评审记录、没有发布授权。

### 4.3 卡点分类

#### 数据缺口

| 编号 | 卡点 | 证据 | 影响 |
|---|---|---|---|
| D1 | 截止 2026-09，2026 只有 9 个月 | meta / CSV | 2026 全年与 Q4 无法核验；预测起点固定 |
| D2 | 工作簿是最终快照，非 point-in-time | 代码无修订字段 | 回测存在修订前视偏差 |
| D3 | 只有零售，无批发/上险 | `metric='retail'` | 无法回答渠道/上险口径问题 |
| D4 | 无车型/品牌/价格带 | 数据只有省×动力 | 无法做产品线级预测 |
| D5 | 分省只有 4 动力总量，增程不独立 | 工作簿字段 | 增程策略无法单独评估 |
| D6 | 事件无 `evidence_url`，无评审记录 | `events.csv` | 系数不可审计 |
| D7 | 主库仍是模拟数据 | `market.db` 只读盘点 | 直接连主库的消费者会拿到模拟值 |

#### 精度不足

| 编号 | 卡点 | 证据 | 影响 |
|---|---|---|---|
| P1 | M2 总量/纯电/插混劣于 M1 | 18.46 vs 17.09；19.94 vs 14.48；33.49 vs 23.54 | 引擎主模型选择缺乏依据 |
| P2 | 区间覆盖不达标 | M2 98.6%；Chronos 66.0%；SARIMAX 75.0% | 区间不能用于风险承诺 |
| P3 | h12 误差显著恶化 | Chronos 20.94%；SARIMAX 25.83% vs naive 22.81% | 12 个月点预测不可单用 |
| P4 | 分省仅 6 月、单步 | `[-6:]`、h=1 | 无法证明全年/多步 |
| P5 | 指标口径不统一 | 引擎 MAPE，页面 WAPE，M1 无区间 | 跨页签不可直接比较 |
| P6 | 分动力 Chronos/SARIMAX 精度未测 | 现有 manifest 只有全国四类合计 | 无法判断纯电/插混谁更优 |

#### 口径未定

| 编号 | 卡点 | 为什么必须先定 | 当前默认 |
|---|---|---|---|
| C1 | 年度区间 A/B/C | 决定年度 P10/P90 是否可用、如何展示 | 月度分位直接加总，未校准 |
| C2 | 广东插混模型策略 | 不同模型差异大；不能自动选优 | 页面并列展示，不选 |
| C3 | 事件系数与情景语义 | 系数直接决定 2027H2 | 7 条调研假设，未评审 |
| C4 | 目标年与预测期 | 2027 是否唯一交付年；2028 是否要 | 只做 2027 |
| C5 | 对外口径 | 零售/批发/上险 | 零售 |
| C6 | 增程是否必须独立 | 影响动力分类与产品决策 | 并入插混 |

#### 工程未接线

| 编号 | 卡点 | 证据 | 影响 |
|---|---|---|---|
| E1 | `load_wide()` 不按 source 过滤 | `ingest/ingest.py` 查询只按 metric/province；`sort_values("collected_at")` 因 SELECT 未取该列而无效 | 同库同时存在模拟与真实数据时，pivot 会因重复索引失败 |
| E2 | 主库未重灌真实数据 | 主库 indicators 仍是 `SAMPLE_PLACEHOLDER` | 本地脚本与页面数据不一致 |
| E3 | 目标年 2027 写死 | `end_ym`、payload 断言、前端标题 | 无法切 2028 或自定义期末 |
| E4 | 回测无持久化记分卡 | 引擎回测只写 `web-job.json`；无 scorecard 表 | 重启后结果不可查，无法做月度对比 |
| E5 | `events` 表空，CSV 为真源 | schema 有表但未写入 | 库内无法审计事件 |
| E6 | 指标不统一 | MAPE/WAPE/覆盖率混用 | 用户无法横向比较模型 |
| E7 | 模型路由无门槛 | 页面只并列；`USE_M3_ENSEMBLE=False` 无启用条件 | 谁都不敢选，永远停在演示 |
| E8 | 分省拆分只拆全国 P50，不拆动力 | `province_forecast.py` | 省×动力结构是静态历史，不是预测 |
| E9 | `validate_vs_national` 不区分 source | 同库比较 national 值 | 主库重灌分省会与模拟全国对比失败 |
| E10 | 无定时刷新/月度回测任务 | README 待做项 | 数据会持续停在 2026-09 |

---

## 5. 推进路线

> 原则：先冻结口径，再补工程，再冲精度，最后业务交付。每一阶段都有可量化验收；未过验收不进入下一阶段。

### 5.1 阶段总览

| 阶段 | 目标 | 主要交付 | 验收标准（量化） | 依赖 |
|---|---|---|---|---|
| A. 口径冻结 | 把“算给谁、算到哪年、怎么算年度区间”定死 | 业务决策记录 + 配置项 | 6 项口径全部有签字结论；文档与代码配置一致 | 业务 |
| B. 工程加固 | 让结果可复现、可审计、可切年 | source 过滤、主库刷新、参数化目标年、WAPE、记分卡、事件表 | 下述 B1–B6 全部通过 | 无（可并行） |
| C. 精度达标 | 让模型真正优于 naive 且区间可用 | 重训/重校准/路由策略 | 下述 C1–C5 全部通过 | A + B |
| D. 业务交付 | 把内部结果变成可签字使用的产品 | 页面标识、审计、月度记分卡 | 业务签字 + 连续 3 个月记分卡 | C |

### 5.2 A. 口径冻结（必须先做）

| 决策项 | 需要业务回答 | 建议落地方式 |
|---|---|---|
| 年度区间 | A 月度分位加总 / B 相关性折中 / C 其他 | 选定一种，写入 `interval_method` 与页面文案；未选前年度区间不得用于承诺 |
| 广东插混 | M1 / M2 / Chronos / SARIMAX / 分车型 | 允许按动力路由；先定“总量用谁、插混用谁” |
| 事件系数 | 7 条逐条确认或删除 | 每条补 `evidence_url`、评审人、日期；无证据的降级为情景假设 |
| 目标年 | 2027 唯一 / 2028 也要 | 参数化 `target_year`，页面跟随后端 |
| 对外口径 | 零售 / 批发 / 上险 | 明确一个主口径；其他口径标“不可用” |
| 增程 | 是否独立 | 若必须独立，需补数据；否则页面明示“插混含增程” |

**阶段 A 验收**：6 项均有书面结论；`events.csv` 每条有评审记录；年度区间方法在页面与 payload 一致；未决项在页面显式标注“未定”。

### 5.3 B. 工程加固（不依赖业务口径）

| 编号 | 工作项 | 验收标准 |
|---|---|---|
| B1 | `load_wide()` 增加 source 参数/过滤，并删除无效的 `collected_at` 排序 | 同一 DB 同时存在真实与模拟全国数据时，指定 source 能正常返回；有单元测试覆盖 |
| B2 | 主库重灌真实 CSV，或明确“主库只读模拟、运行时只用副本”并在文档/页面标注 | 主库 `indicators` 的 source 与页面显示一致；无混源 |
| B3 | 参数化目标年与期末（`end_ym`、payload、前端） | 能跑 2027 与 2028 两个期末；2028 无数据时给出明确错误而不是断言崩溃 |
| B4 | 引擎回测增加 WAPE 与季节 naive WAPE | 回测输出同时含 MAPE、WAPE、naive WAPE、覆盖率；与页面 Chronos/SARIMAX 可比 |
| B5 | 回测记分卡落盘（建议新表或固定 JSON 目录） | 服务重启后能按 run_id 查看历史回测；至少保留 12 个月 |
| B6 | `events` 表与 `events.csv` 同步，或删表并说明 CSV 为唯一真源 | 二者不再出现“表空但系统有事件”的矛盾 |
| B7 | `validate_vs_national` 增加 source 约束 | 分省入库只与同 source 的全国数据比较 |

**阶段 B 验收**：B1–B7 全部有测试或可复现命令；页面与本地脚本使用同一数据源；切换目标年不需要改代码。

### 5.4 C. 精度达标（核心门槛）

**评估协议统一**（先统一再谈精度）：
- 全国：至少 24 个滚动起点 × h=1..6；主指标 WAPE；同时报 MAPE 与区间覆盖率。
- 全国 12 个月：单独报 h12，不与 h1–6 混合。
- 分省：至少 12 个起点 × h=1；报 31 省平均与分层。
- 所有对比必须使用同一数据快照、同一截止月、同一 naive 定义（上年同月）。

| 编号 | 门槛 | 当前值 | 目标 |
|---|---|---|---|
| C1 | 全国总量 h1–6 WAPE 相对 naive | SARIMAX 0.64–0.89；Chronos 0.74–0.90 | ≤ 0.90，且绝对值 h1–3 ≤ 10%、h6 ≤ 13% |
| C2 | 全国总量 h12 WAPE | Chronos 0.92×naive；SARIMAX 1.13×naive | ≤ 1.05×naive 且 ≤ 25% |
| C3 | 分动力 | 仅引擎 M2 有数据；纯电/插混明显差 | 至少 3/4 动力 ≤ 1.10×naive；无一项 > 1.25×naive |
| C4 | 区间覆盖 | M2 98.6%；Chronos 66.0%；SARIMAX 75.0% | 各 horizon 70%–90%，整体 75%–85% |
| C5 | 分省份额法 | 7.27% vs 29.39%，仅 6 月 | 12 起点 × h1：≤ 0.5×省级 naive，且整体 ≤ 10%；三个层级均改善 |
| C6 | 维度组合 | 部分组合不可用 | 见 5.5 必须支持清单，全部有数且无静默回退 |

**阶段 C 验收**：C1–C6 全部通过；未通过项必须在页面标注“未达标”，不得用“内部参考”掩盖。

### 5.5 必须支持的维度组合（交付前）

| 组合 | 最低要求 |
|---|---|
| 全国 × 5 动力 × h1–12 × base/bull/bear | 每格有 P10/P50/P90、来源、截止月、模型版本、naive 对比 |
| 31 省 × 总量 × h1–6 | 每省有数，分省加总 = 全国；无省份静默回退 |
| 31 省 × 4 动力 × h1–3 | 若业务确认需要；当前只有静态结构，需新增方法 |
| 历史回测 × 全国 × 5 动力 × h1–12 | 至少 24 起点；WAPE、覆盖率、naive 同表 |
| 分省回测 × 31 省 × h1 | 至少 12 起点；分层与明细都有 |
| 事件推演 × 7 条 × base/bull/bear | 每次调整有 run_id、输入哈希、审计记录 |

### 5.6 D. 业务交付

| 交付项 | 验收 |
|---|---|
| 页面数据状态 | 每页显示 source、截止月、`real_unvalidated`；“对外引用”按钮/文案不可用 |
| 模型路由 | 按 A 阶段结论固定；页面显示“为什么用这个模型” |
| 月度记分卡 | 每月自动或半自动回测，保留 12 个月；误差恶化 > 5pp 触发复核 |
| 审计 | 每次预测/回测/推演有 run_id、输入 SHA256、模型版本、事件链 |
| 业务签字 | 预测体系负责人 + 业务负责人共同确认 2027 基准情景 |

### 5.7 达到“真能用”还差什么

- 差一份**业务签字的年度区间口径**（当前是技术默认，不是业务选择）。
- 差一份**模型路由决策**（总量、纯电、插混、普混、燃油分别用谁）。
- 差**12 个月以上、24 起点**的稳定回测（当前引擎 12×6，分省 6×1）。
- 差**区间校准**（当前三种模型覆盖率分别过高/过低）。
- 差**事件系数评审与证据**（当前 7 条全是假设）。
- 差**数据工程固化**（source 过滤、主库刷新、目标年参数化、记分卡）。
- 差**分省×动力**能力（当前只有静态结构，不是预测）。
- 差**数据新鲜度机制**（当前会一直停在 2026-09）。

---

## 6. 附录

### 6.1 事实索引

| 主题 | 文件 | 关键位置/事实 |
|---|---|---|
| 引擎预测入口 | `forecast-engine/run_forecast.py` | `MODEL_VERSION`、`end_ym="2027-12"`、`USE_M3_ENSEMBLE=False` |
| M1 基线 | `forecast-engine/models/m1_baseline.py` | 季节 naive × 年化漂移 |
| M2 分位数 | `forecast-engine/models/m2_lgbm_quantile.py` | 0.1/0.5/0.9、LGBM 超参、band 校准 |
| 特征 | `forecast-engine/features/build_features.py` | `CNY` 2021–2028、lag1/2/3/6/12、roll3/12 |
| 对账 | `forecast-engine/reconcile/reconcile.py` | 按 total P50 缩放四动力 |
| 事件 | `forecast-engine/events/adjust.py`、`data/events.csv` | 7 条系数、作用域、连乘 |
| 引擎回测 | `forecast-engine/eval/backtest.py` | `H=6`、`N_ORIGINS=12`、MAPE/覆盖 |
| 分省回测 | `forecast-engine/eval/backtest_province.py` | 最近 6 月、h=1、三层分档 |
| 份额法 | `forecast-engine/province/share_method.py` | `damp=0.5`、`cap=0.10` |
| 全国入库 | `forecast-engine/ingest/ingest.py` | meta 驱动 SOURCE、无 source 过滤的 `load_wide` |
| 分省入库 | `forecast-engine/ingest/ingest_province.py` | 真实优先、回退模拟、source 过滤 |
| 数据库 | `forecast-engine/db/schema.sql`、`db.py` | 4 张表、`market.db` |
| Worker | `scripts/forecast_engine_worker.py` | 私有副本初始化、工具分支、payload 2027 |
| 隔离运行 | `integrations/forecast_engine_runtime.py` | 复制、8 次/175 秒、子进程 |
| 页面任务 | `integrations/forecast_engine_web.py` | 4 工具、status、证据 |
| 回测任务 | `integrations/engine_backtest.py` | 12×6、300 秒、落盘 |
| Chronos 数据 | `integrations/chronos2_data.py` | 工作簿只读、31 省、四类合计 |
| Chronos 预测 | `integrations/chronos2_forecast.py` | 模型目录、1–24 月、12×12 |
| SARIMAX | `integrations/sarimax_forecast.py` | `(0,1,1)(0,1,1,12)`、油价限制 |
| 分省拆分 | `integrations/province_forecast.py` | 全国 P50 × 份额、目标年=最后月年+1 |
| 页面 | `pages/forecast-engine.html` | 8 个页签、口径说明 |
| 前端逻辑 | `assets/forecast-engine.js` | 2027 文案、渲染、轮询 |
| 精度记录 | `forecast-engine/README.md` | M1/M2 真实回测、分省回测、旧模拟数字 |
| 库现状 | `competitor_insight/docs/vectordb-schema-current-state.md` | §5 表清单、§6.7 销量表不能用于预测 |

### 6.2 未核实清单

| 项 | 为什么未核实 | 影响 |
|---|---|---|
| Chronos 实际权重版本 | `model_revision='unknown'`；目录名为 `amazon__chronos-2`，README 记录 1.5.3 会降级 Bolt-base | 精度数字对应的模型不确定 |
| 工作簿原始口径 | 工作簿只有“数量”，无零售/批发字段 | “零售”是代码与页面声明，不是源字段 |
| 2012–2015 数据质量 | 未逐月与原发布源核对 | 早期样本可能影响模型训练 |
| 2026 年是否存在口径调整 | 工作簿无修订说明 | 2026 年趋势可能被口径变化污染 |
| 分省×动力历史完整性 | 只验证了 31 省 × 177 月矩形与四类求和 | 省×动力异常值未审计 |
| 分省 6 个月回测的层级明细 | 本次未重跑；README 只记录整体与部分层级 | 小省基线数字缺失 |
| 引擎回测最新重跑结果 | README 记录 2026-11-16，本次未在真实副本重跑 | 数字可信但未二次复现 |
| vectordb 表行数 | 引用现状文档，本次未重查 | 不影响“不能用于预测”的结论 |

### 6.3 复现方式

```bash
# 1) 只读检查主库当前数据状态（不会改库）
python - <<'PY'
import sqlite3
c = sqlite3.connect('forecast-engine/db/market.db')
for row in c.execute("select source, count(*) from indicators group by source"):
    print(row)
PY

# 2) 引擎真实回测：必须在私有副本内跑，否则主库是模拟数据
#    复制 forecast-engine 到临时目录，排除 market.db，再执行：
cd <临时副本>/forecast-engine
python ingest/ingest.py          # 用真实 retail_monthly.csv 建库
python eval/backtest.py          # 12 起点 × h1–6，M1/M2
python eval/backtest_province.py # 最近 6 月 × h=1，份额法

# 3) 页面 Chronos/SARIMAX 回测
#    在页面“历史回测”选 31省份合计 / 四类合计 / 截止 2026-09 / 12 个月
#    结果写入 outputs/chronos-002|003/<run_id>/manifest.json
```

### 6.4 指标定义

| 指标 | 定义 | 注意 |
|---|---|---|
| MAPE | 逐点 `abs(pred-actual)/actual` 的均值 | 小实际值会放大；零实际值需排除 |
| WAPE | `sum(abs(pred-actual)) / sum(actual)` | 对总量更稳健；页面 Chronos/SARIMAX 用此 |
| 区间覆盖率 | 实际值落在 P10–P90 的比例 | 目标 80% ± 10；过高说明区间过宽 |
| naive | 季节 naive，上年同月 | 引擎 M1 是“季节 naive × 漂移”，不是纯 naive |
| `real_unvalidated` | 真实来源但未业务验收 | 不等于“可对外” |
| `synthetic` | 模拟占位 | 禁止引用 |

---

## 7. 一页纸行动清单

| 优先级 | 行动 | 负责方 | 完成判据 |
|---|---|---|---|
| P0 | 定年度区间 A/B/C | 业务 + 预测负责人 | 书面结论，页面与 payload 一致 |
| P0 | 定广东插混模型策略 | 业务 + 预测负责人 | 明确“总量/插混分别用谁” |
| P0 | 评审 7 条事件系数 | 业务 + 分析师 | 每条有证据/评审人/日期 |
| P1 | 修 `load_wide` source 过滤 | 工程 | 混源测试通过 |
| P1 | 统一 WAPE 口径 | 工程 | 引擎与页面同表可比 |
| P1 | 目标年参数化 | 工程 | 2027/2028 均可跑 |
| P1 | 主库真实数据重灌或明确副本策略 | 工程 | 页面与主库 source 一致 |
| P2 | 12 个月分省回测 | 预测 | 12 起点 × h1，分层达标 |
| P2 | 区间重校准 | 预测 | 各 horizon 70%–90% |
| P2 | 分动力 Chronos/SARIMAX 回测 | 预测 | 5 序列都有 WAPE |
| P3 | 月度记分卡与审计 | 工程 + 预测 | 连续 3 个月可查 |
| P3 | 模型路由与页面解释 | 产品 + 预测 | 用户能看到“为什么用这个模型” |
