# P1：外因系数落库与三情景接入（口径说明）

执行日期 2026-11-23。本目录是 CHRONOS-009 T010 的全部产物。
**一句话**：真正实测、能直接进模型的只有 **2 个事件**；乘数表 59 行里只有 13 行是真标定，
44 行是折算出的派生值，2 行是「判不可用」的显式封锁记录，另有 4 条事件写空值待标定。
其余一律为 `NULL`，**没有任何一行用 1.0 冒充"确认无影响"**。

---

## 1. 落库

DDL：`outputs/002_exo_event_coefficient_ddl.sql`，脚本：`outputs/p1/load_p1.py`（version=`p1-2026-11-23`）。

| 表 | 行数 | 用途 |
|---|---|---|
| `external_data.exo_event_coefficient` | 14 | 逐事件 × 口径 × 方法的点估计、CI、样本量、可用性判定 |
| `external_data.exo_event_multiplier` | 59 | 给预测引擎消费的 `scope × effective_month × base/bull/bear` |

重跑幂等：先按 `version` 删本版行再插，不碰其他 version。

受保护表未动，实测前后均为 **3 / 9 / 0**：
`external_data.policy_event`、`policy_event_coefficient`、`policy_event_feed`
（`public` 下已无这三表——迁移仍卡在索引改名，等 DBA）。

## 2. 哪些是真标定：三分清单

### 2.1 真标定（`provenance=calibrated`，13 行）

| 事件 | 生效区间 | scope | base | bull | bear | 依据 |
|---|---|---|---|---|---|---|
| `cn_tradein_scrappage_boost_202407` | 2024-08..2024-11 | total | 1.1945 | 1.3500 | 1.1005 | 实测 +19.4%，CI +9.6%~+30.1% |
| 同上 | 同上 | nev | 1.1800 | 1.3177 | 1.0918 | 实测 +18.0%，CI +8.8%~+27.6% |
| 同上 | 同上 | ice | 1.1363 | 1.2568 | 1.0348 | 实测 +13.6%，CI +3.4%~+22.9% |
| `cn_purchase_tax_nev_half_2026` | 2026-01 | nev_level | 0.8106 | 0.9810 | 0.6700 | 实测边界月 −18.9%，CI −40.1%~−1.9%（**含末班车透支镜像**） |

报废翻倍逐月展开为 4 个月 × 3 scope = 12 行，减半边界月 1 行，合计 13 行。
报废翻倍这组 `forward_applicable=false`——它是 2024 年的历史窗口，**只能回测，不能外推到 2026-2027**。

### 2.2 派生（`provenance=derived`，44 行）

购置税减半的前瞻部分。**它们的点值不是实测出来的**，来源写死在 `basis` 列：

- 2026-11..2027-12 共 14 个月 × 3 scope（nev_level / total / nev_share）= 42 行；
- 2026-01 边界月折算出的 total 与 nev_share 两行。

折算公式：
- `total = 1 + s·(nev_level − 1)`，`s = 0.5985`（2025-11 NEV 份额 1,223,886 / 2,044,961）
- `nev_share = nev_level / total`

前瞻点值 `nev_level = 0.89`，即 **净效应 −11%**：把 2026-01 观测到的 −18.9% 加回约 +10 个百分点的
末班车透支镜像。这是"净效应 + 弱先验"，**不是 2026-11 之后重新测出来的数**——
2026-02 起月度口径就测不到持续负向了（见 `outputs/README.md` §2.2）。

### 2.3 封锁（`provenance=blocked`，2 行，数值全 NULL）

| 事件 | 为什么不用 |
|---|---|
| `cn_purchase_tax_nev_exempt_final_month_202512` | +10.1% 但 CI 跨 0；基线换成 2019-2024 后点估计归零（−0.2%），对基线选择敏感 |
| `prov_tradein_replace_cut_2025h2` | 事件研究 leads 在 −35pp~+63pp 间跳动，平行趋势不成立；且停补时点是资金耗尽的内生结果 |

这两行以 `effective_month=NULL, base/bull/bear=NULL, usable='no'` 落库，是**显式的"不许用"记录**，
不是缺失值。引擎读到时应当忽略，而不是补 1.0。

### 2.4 未标定（`usable='unset'`，4 条事件 / 4 行 coefficient，0 行 multiplier）

| 事件 | scope | 为什么空着 |
|---|---|---|
| `cn_nev_subsidy_retreat_2014_2019` | nev_level | 历史样本与现行口径不可比，本轮未标定 |
| `cn_tradein_2026` | total | 省级细则未落地，只有全国文本 |
| `class3_restriction` | total | 本轮未标定（样本清单见 `analysis/transmission.md` S11-S16） |
| `oil_price_ndrc` | ice | 连续变量，需月度油价变动序列与交互项，本轮未标定 |

表里 `point_est / ci_low / ci_high` 全为 `NULL`。**空值 = 没测出来，不是没影响。**

### 2.5 关于「121 行」

上一版 `outputs/multipliers.csv` 有 121 行，容易被误读成 121 条实测系数。本版的映射是：

| 上一版 121 行的成分 | 本版去向 |
|---|---|
| 报废翻倍逐月展开（3 scope × 4 月） | 12 行 `calibrated`（真标定） |
| 减半 2026-01 边界月 | 1 行 `calibrated` + 2 行 `derived` |
| 减半 2026-02..2027-12 的先验外推 | 42 行 `derived`（**非实测**） |
| 两条不可用事件 | 2 行 `blocked`（数值全 NULL） |
| 其余按月 × scope 铺开的组合 | **不再落表**——没有系数就不生成行，避免出现"看起来有值其实是默认值" |

合计 59 行。按行数算，**真标定占 22%（13/59）**；按"能影响 2026-11 之后预测的行"算，
13 行 calibrated 里只有 0 行前瞻生效（报废翻倍是历史窗口），前瞻区间 **100% 是派生值**。
这一点是本产物的核心，不应被含糊掉。

## 3. 三情景接入

脚本：`outputs/p1/build_scenarios.py`。只读 `external_data.exo_event_multiplier`，
消费 `forward_applicable=true` 且 `usable in ('yes','conditional')` 的行。

结构与 `events/adjust.py` 一致：`scope` 决定打到哪些动力分量 → 按 `effective_month` 逐月乘 →
最后 `total = bev + phev + hev + ice` 重算，保持恒等式。

| scope | 打到哪些分量 |
|---|---|
| `nev` / `nev_level` | `bev`, `phev` |
| `ice` | `ice` |
| `total` | 四个分量全打 |
| `nev_share` | **不参与水平量缩放**（份额口径，供只读份额的消费方用） |

**防重复计算**：同一 (event, month) 同时存在 `nev_level` 和派生的 `total` 行时，只取
`nev_level` 并重算 total；否则 NEV 会被 0.89 × 0.9342 打两次（−16.9%），实测已验证并修正。
因此 59 行乘数里只有 14 行真正进入计算。

### 3.1 bull / bear 怎么取

| 用途 | base | bull | bear | 依据 |
|---|---|---|---|---|
| 2026-01 边界月（`calibrated`） | 0.8106 | 0.9810 | 0.6700 | **实测 95% CI 上下界** |
| 2026-11 起前瞻（`derived`） | 0.89 | 1.00 | 0.80 | **不是实测区间**：bull 取"政策净效应被完全对冲"（乘数 1.0），bear 取 −20%（≈ 实测边界月 −18.9% 的一半，扣除透支后仍偏保守） |

前瞻行的 bull/bear 是**情景假设**，不是置信区间。这一条在表里由
`provenance=derived` + `note` 字段同时标注，避免与 `calibrated` 混淆。

### 3.2 结果（2027 年 1-10 月合计，p50，辆）

| 情景 | NEV | 变化 | 总量 | 变化 |
|---|---|---|---|---|
| 生产基线 | 9,562,766 | — | 16,059,217 | — |
|**P1 base** | 8,510,862 | −11.00% | 15,007,313 | −6.55% |
|**P1 bull** | 9,562,766 | 0.00% | 16,059,217 | 0.00% |
|**P1 bear** | 7,650,213 | −20.00% | 14,146,664 | −11.91% |

（2027 全年只取到 10 月，因为模型预测窗口是 2026-11..2027-10；表里 2027-11、2027-12
两行在预测窗口外，已记入 `scenario_summary.csv` 的 `missed_outside_window=2`。）

### 3.3 与生产 `events.csv` 的关系

`forecast-engine/data/events.csv` 里已有一行 `nev_tax_half_2026_27`
（`mult 0.99 / 1.00 / 0.97`，2026-01..2027-12）。两点必须说清：

1. **它当前没有生效**。`adjust.py` 只应用 `evidence_url` 非空的行，而这张表 7 行全部为空，
   所以现有 `forecast_{base,bull,bear}.csv` **实际是零事件修正的模型基线**。本次 P1 不与生产重复。
2. **0.99 与 P1 的 0.89 冲突**。0.99 是方案阶段的粗设，0.89 是实测净效应。
   若将来有人给那行补上 `evidence_url`，0.99 会叠加在 P1 之上造成重复打折。
   **建议**：接入 P1 时把 `nev_tax_half_2026_27` 的 `evidence_url` 保持为空，或直接由 P1 替它。

## 4. 回滚

P1 全程走旁路，不覆盖生产文件、不改 `adjust.py`/`run_forecast.py`/`data/events.csv`。

```sql
delete from external_data.exo_event_multiplier  where version = 'p1-2026-11-23';
delete from external_data.exo_event_coefficient where version = 'p1-2026-11-23';
```

再删掉本目录即可完全回到接入前。生产 `outputs/forecast_*.csv` 从未被修改。

## 5. 复现

```
python outputs/p1/load_p1.py          # 建表 + 写入系数（连库）
python outputs/p1/build_scenarios.py  # 读库生成三情景（连库）
python outputs/p1/build_scenarios.py --no-db   # 改用本目录的 multiplier_snapshot.csv
```

`multiplier_snapshot.csv` 是建库内容的完整导出（含 blocked/unset），可离线复核。

## 6. 产物清单

| 文件 | 内容 |
|---|---|
| `scenario_forecast_{base,bull,bear}.csv` | 三情景预测，列结构与生产 `forecast_*.csv` 一致 |
| `scenario_summary.csv` | 2027 年合计口径的前后对比 |
| `changelog_{base,bull,bear}.csv` | 逐月 × 分量 × 分位数的修正链（before / factor / after / provenance） |
| `multiplier_snapshot.csv` | 本版全部 59 行乘数，含 `provenance` / `usable` / `forward_applicable` |
| `load_p1.py` / `build_scenarios.py` | 落库与接入脚本 |

## 7. 已知限制

1. **购置税减半只有 1 个月可测**（2026-01）。2026-11 之后的前瞻乘数 0.89 是"净效应 + 弱先验"，
   不是持续效应的实测值。
2. **2026 年燃油序列 3 月起同比稳定 −40%**，疑口径断点。凡以 ICE 为对照的系数（含减半 −51%）
   只作参考，`usable=no`。
3. **没有价格带维度**，减半的 1.5 万上限无法做高价段/低价段三重差分。
4. 报废翻倍 `+19.4%` 的归因不排他（同期省级置换细则 + 价格战），作为总量级系数使用可以，
   不宜拆成单个政策的精确贡献。
5. 2027-11、2027-12 有乘数但无预测值（预测窗口到 2027-10），待模型延长窗口后自动衔接。

## 8. 分组互斥（P1.1，2026-11-23）

只加结构、不改数字：三情景产物的 SHA256 与加分组前**逐字节一致**。

### 8.1 字段

两张表各加 4 列，`alter table ... add column if not exists`，可重复执行（已连跑两次验证）：

| 列 | 含义 |
|---|---|
| `overlap_group` | 互斥分组 = 作用人群 × 生效区间 |
| `policy_tier` | `mandatory` / `subsidy` / `guidance` / `market`，组内优先级 |
| `is_primary` | 同一 (事件, 区间, 口径) 下的代表口径；稳健性变体为 false |
| `overlap_note` | 为什么归这一组（逐行写明三维度） |

权限：两张表 owner 都是 `user_insight_loader`，ALTER 属表主权限，**不需要新授权**，
也没有建到别的 schema。若 DBA 要复核，语句就是 DDL 文件里那两段 `alter table ... add column if not exists`
和 `do $$ ... add constraint ... $$`。

### 8.2 三个判定维度怎么落到组上

| 维度 | 落点 | 说明 |
|---|---|---|
| 作用人群 | `overlap_group` 前半段 + `scope` 推导 | nev / all / ice / prov / city / oil |
| 生效区间 | `effective_start..effective_end`（系数）/ `effective_month`（乘数） | 窗口重叠才算冲突 |
| 影响口径 | `scope` 对应的受影响动力分量集合 | `{bev,phev,hev,ice}` / `{bev,phev}` / `{ice}`；**交集非空即同口径** |

7 个组、14 条系数：

| 组 | 人群 | 区间 | 行数 | 层级 |
|---|---|---|---|---|
| `grp_nev_tax_202512` | 新能源购车者 | 2025-12 | 2 | mandatory |
| `grp_nev_tax_2026on` | 新能源购车者 | 2026-01..2027-12 | 3 + 1 | mandatory + subsidy |
| `grp_all_tradein_2024h2` | 全市场 | 2024-08..11 | 3 | subsidy |
| `grp_prov_tradein_2025h2` | 省域全市场 | 2025-08..2026-10 | 2 | subsidy |
| `grp_nev_subsidy_2014_2019` | 新能源购车者 | 2014-09..2019-12 | 1 | subsidy |
| `grp_city_restrict` | 限购城市全市场 | 2011-01 起 | 1 | mandatory |
| `grp_oil_continuous` | 燃油车购车者 | 2013-03 起 | 1 | market |

逐行说明见 `overlap_groups.csv`（`overlap_note` 列）。两条跨政策归组需要解释：
- `cn_tradein_2026` 落进 `grp_nev_tax_2026on`：虽然口径是总量，但它的主作用面与购置税减半相同，
  都改变新能源到手价；组内 mandatory（减半）压 subsidy（以旧换新）。
- `oil_price_ndrc` 单列 `market` 层级：它不是政策工具，按低于 guidance 的第四档参与互斥，
  这是对「强制性 > 补贴性 > 引导性」的补充，规则文本已写进代码常量 `TIER_RANK`。

### 8.3 规则

```
R1 政策层级：同组 + 同月（或窗口重叠）+ 口径重叠 -> mandatory > subsidy > guidance > market，只取一条
R2 分量优先：同组同月，total 是 nev/ice 分量之和；分量口径存在时 total 让位（会计恒等，不是政策排序）
同层级内：is_primary=true 优先 -> event_id 字典序，保证结果确定
```

R2 存在的理由：`total` 与 `nev_level` 同时乘上去会重复计数（NEV 被 0.89 × 0.9342 打两次，−16.9%）。

### 8.4 本次实跑的分类（`exclusion_meta.json`）

| 层 | 生效 | 被互斥 | 被跳过 |
|---|---|---|---|
| 系数（14） | 3 | 2 | 9 |
| 乘数（59） | 12 | 12 | 35 |

被互斥的 2 条系数：`nev_half_2026` 的稳健性变体（同口径非代表）、`scrappage` 的 `total`
（R2，让位于 `nev` + `ice`）。被互斥的 12 条乘数：2026-11..2027-10 每月一条 `total`，
均被同月 `nev_level` 按 R2 压制。被跳过的 35 条：14 条份额口径、15 条历史/边界月、2 条 blocked、4 条窗口外。

### 8.5 三情景结果是否变化

**不变。** `scenario_forecast_{base,bull,bear}.csv` 与 `scenario_summary.csv` 的 SHA256 与加分组前完全一致：

```
base 3CFD239727C7EE366657C548414CB7400B35D88AE085084188CC0E5F7518BD42
bull 41671FEB0C985C57C8252E7E0A6A4F27A611D9AB1DCCDCE10D2590A1C1AD7B41
bear 324315E477EA4C006BB1C102DEC209A9034789CF4763FE5DCD5A79135968CB5D
```

原因：上一版 `build_scenarios.py` 里已经有一版「同月有分量口径就丢 total」的临时过滤，分组互斥把它
改写成显式规则 R2，判定结果相同。base −11.00% / 总量 −6.55%，bull 0%，bear −20.00% / −11.91%，一格没动。
差别只在**留痕**：以前是静默过滤，现在每条被压掉的都在 `exclusion_meta.json` 里写明压它的那条和依据。

### 8.6 回滚

```sql
alter table external_data.exo_event_coefficient
    drop column if exists overlap_group, drop column if exists policy_tier,
    drop column if exists is_primary, drop column if exists overlap_note;
alter table external_data.exo_event_multiplier
    drop column if exists overlap_group, drop column if exists policy_tier,
    drop column if exists is_primary, drop column if exists overlap_note;
```

列留空也不影响旧版读取路径（都是可空列，`is_primary` 有默认值 false）。

## 9. 油价 → 燃油车系数标定（T012，2026-11-23）

脚本：`oil/calibrate_oil.py`；入库：`oil/update_oil_coefficient.py`；产物在 `oil/`。
**结论：可用性 `no`。** 触发两条事前判据：**F3 符号与经济含义相反**、**F4 CI 覆盖 0 且过宽**。
不给生产系数、不生成乘数、三情景产物一格未动。

### 9.1 数据

| 来源 | 覆盖 | 用途 |
|---|---|---|
| `external_data.exo_series_point`（`ndrc_oil_retail_adjust`，gasoline） | 306 个窗口，2013-03-27..2026-11-13；含 40 个搁浅、5 次临时调控 | 国内零售价与调价幅度 |
| FRED `DCOILBRENTEU` 日频（`oil/brent_daily.csv`） | 10,305 个交易日，1987-05-20..2026-11-17 | IV 工具变量 |
| `data/retail_monthly.csv` | 2012-01..2026-10，179 月 | 燃油 `ice` 销量与份额 |
| `data/passenger-forecast/gd-oil/广东油价_月均价_按生效天数加权.csv` | 82 月，2020-01..2026-10 | 广东案例（不外推） |

主样本 **2013-04..2025-11（N=152）**：止于 2025-11 是为了避开 2025-12 购置税末班车、
2026-01 减半和 2026-03 起 ICE 序列的 −40% 口径断点。稳健性样本延到 2026-02 并加政策哑变量。
控制项：月份 FE、年份 FE、春节（正月初一所在月）、2015-10..2017-12 购置税优惠、2020-02..05 疫情。

### 9.2 三条识别策略

**① 调价窗口事件研究。** 阈值 **350 元/吨**：取非零月度净调价 |Δ| 的 75 分位后四舍五入；
按汽油 1 吨≈1380 升折算约 **0.25 元/升、3.2% 油价**，低于此幅度的冲击落在月度份额波动（约 2-3pp）里不可识别。
事件间隔 ≥7 个月，避免 ±3 月窗口重叠；12 个事件、70 个窗口月，事件平均 |Δ|=672 元/吨。
窗口 −3..+3（−1 为基准），leads 取 −3、−2 做平行趋势联合检验；HAC(6)。

逐月路径（燃油份额，pp）：

| k | −3 | −2 | 0 | +1 | +2 | +3 | 累计 0..3 |
|---|---|---|---|---|---|---|---|
| 系数 | −0.15 | +0.95 | −0.65 | −1.24 | +0.53 | +1.50 | **+0.15** |
| p | 0.79 | 0.32 | 0.43 | 0.22 | 0.53 | 0.06 | — |

累计 CI **[−4.43, +4.73]**；leads 联合 F=0.49、p=0.61（平行趋势未拒）。销量口径累计 +0.161 log pt，
CI [−0.252, +0.574]。**符号为正**：油价上行后燃油份额反而略升，与油耗成本逻辑相反——这是 F3 的来源。
逐月路径非单调、k=+3 才勉强接近显著，更像噪声而非真实响应。

**② IV：布伦特变动 + 机械滞后。** 内生变量为月度零售价变动（元/吨），工具为布伦特月均价变动 t、t−1
（对应发改委 10 个工作日调价机制的机械滞后），避免「销量差 → 国内油价」的反向因果。
一阶段 **F=68.6**（p<0.001），**非弱工具**，故 F2 不成立。

| 因变量 | 点估计 | 95% CI | p | N |
|---|---|---|---|---|
| Δ 燃油份额（pp / 1000 元/吨） | **−1.00** | [−2.72, +0.72] | 0.26 | 151 |
| Δ log 燃油销量（log pt / 1000 元/吨） | −0.181 | [−0.383, +0.021] | 0.08 | 151 |

1000 元/吨≈0.72 元/升≈9.3% 油价。方向正确但不显著。

**③ 水平效应。** 油价 12 个月移动均值取对数，0–6 月分布滞后，月份 FE + 年份 FE + 春节，HAC(12)。
选 12 个月是因为它抹平调价节奏与季节，代表购车者面对的「持续性价格水平」；取 0–6 月滞后是因为
购车决策到上牌约 1–3 个月、口碑与换购扩散再延伸到半年。

| 因变量 | 合计（每 +1% 油价） | 95% CI | N |
|---|---|---|---|
| 燃油份额（pp） | **−0.079** | [−0.254, +0.095] | 135 |
| log 燃油销量 | −0.0045 | [−0.0120, +0.0031] | 135 |

方向与 IV 一致、量级也接近（约 −0.1pp/1% 油价），但各滞后项高度共线（12 月均值相邻月相关系数 >0.95），
合计的标准误很大。**只能当旁证，不能单独作为系数。**

**④ 广东案例（不外推）。** 92# 月均价与广东 ICE 销量，2020-08..2026-02，n=66，Δlog 销量对 Δp 滞后 0–3 月：
系数 +0.007 / +0.062 / −0.179 / +0.220，p=0.87/0.61/0.43/0.21，全部不显著。仅说明省级层面同样测不出，
**不作为其他省份或全国的系数依据**。

### 9.3 事前判据与判定

| 判据 | 事前定义 | 本次结果 |
|---|---|---|
| F1 平行趋势不成立 | leads 联合 p<0.05 且 leads 平均幅度 > 累计效应的 50% | 未触发（p=0.61） |
| F2 弱工具 | 一阶段 partial F<10 | 未触发（F=68.6） |
| F3 符号相反 | 主估计（事件研究份额）点估计 >0 | **触发**（+0.15pp） |
| F4 CI 覆盖 0 且过宽 | CI 含 0 且半宽 > max(50%|点估计|, 5pp) | **触发**（CI 半宽 4.58pp，是点估计的 31 倍） |

**判定 `usable='no'`。** 三条方法不能互证：事件研究符号相反，IV 与水平效应同向但 CI 都跨 0。
按冻结判据「任一成立即判 no 或 unset」（用户 2026-11-27 硬性要求：判据先冻结、不得为救数调整），判 no，理由写明 F3 + F4。
方法级强弱（供下一轮参考）：事件研究 no；IV conditional（工具强、方向对、不显著）；
水平效应 conditional（同向、共线严重）。这些不进 `usable`，只在 `usability_note` 里留档。

### 9.4 入库（单一真值源）

`update_oil_coefficient.py` 在**同一个表、同一个 version（`p1-2026-11-23`）**里，
把原 `method='not_calibrated'`、`usable='unset'` 的 1 行占位替换为 **6 行**（3 方法 × 份额/销量）：

- `scope` 一律 `ice`（DDL 允许值；受影响分量=燃油），dv 写在 `method` 后缀与 `window_text` 里；
- `overlap_group='grp_oil_continuous'`、`policy_tier='market'` 保持不变，`is_primary=true` 只给事件研究份额行；
- 6 行 `usable` 全部 `no`，防止引擎误消费；`usability_note` 写清触发判据与方法级强弱；
- 系数表 14 → 19 行；**乘数表 59 → 59 行，油价行 0 条**；受保护表 3/9/0 前后一致。

因为 `build_scenarios.py` 只消费 `forward_applicable=true` 且 `usable in ('yes','conditional')` 的乘数，
油价没有乘数行，**三情景预测不受影响**。本轮没有重跑 `build_scenarios.py`（遵守「不动已有情景产物」），
四份产物的 SHA256 保持：

```
base 3CFD239727C7EE366657C548414CB7400B35D88AE085084188CC0E5F7518BD42
bull 41671FEB0C985C57C8252E7E0A6A4F27A611D9AB1DCCDCE10D2590A1C1AD7B41
bear 324315E477EA4C006BB1C102DEC209A9034789CF4763FE5DCD5A79135968CB5D
```

### 9.5 为什么没有乘数

油价是连续变量：乘数必须是「某条价格路径 × 系数」。在 `usable=no` 的情况下生成乘数，
等于把不成立的估计包装成可用参数。只有在系数转为 yes/conditional 且给定价格情景后，
才应新增 `effective_month` 维度的乘数行。

### 9.6 回滚

```sql
-- 删掉本次 6 行，恢复 unset 占位
delete from external_data.exo_event_coefficient
 where event_id = 'oil_price_ndrc' and version = 'p1-2026-11-23'
   and method in ('event_study_window_share','event_study_window_level',
                  'iv_brent_lag_share','iv_brent_lag_level',
                  'level_ma12_lag06_share','level_ma12_lag06_level');
insert into external_data.exo_event_coefficient
  (event_id, event_name, scope, method, usable, usability_note, version,
   overlap_group, policy_tier, is_primary, overlap_note)
values ('oil_price_ndrc','油价（发改委零售价）→ 燃油车油耗成本','ice','not_calibrated','unset',
        '连续变量，需月度油价变动序列与交互项，本轮未标定。','p1-2026-11-23',
        'grp_oil_continuous','market',true,
        '人群=燃油车购车者，区间=连续，口径=燃油水平量；非政策工具，按最低层级 market 参与互斥；本轮未标定。');
```
更稳妥：`python outputs/p1/load_p1.py`，按 version 先删后插，恢复 14 行原状。

### 9.7 产物

| 文件 | 内容 |
|---|---|
| `oil/oil_coefficients.csv` | 6 行系数（点估计 / CI / N / usable / note） |
| `oil/event_study_path.csv` | 事件研究逐月路径（份额 + 销量） |
| `oil/events_selected.csv` | 选中的 12 个调价事件 |
| `oil/iv_results.csv` | 一阶段 F、二阶段系数、CI |
| `oil/level_lag.csv` / `level_total.csv` | 0–6 月滞后与合计 |
| `oil/gd_case.csv` | 广东案例 |
| `oil/oil_monthly_panel.csv` | 月度面板（价格、布伦特、销量、份额） |
| `oil/oil_summary.json` | 判据、判定、全部数字 |
| `oil/calibrate_oil.py` / `update_oil_coefficient.py` | 分析 / 入库脚本 |
| `oil/brent_daily.csv` | FRED 原始日频（可复核） |

### 9.8 限制

1. **事件研究窗口覆盖过密**：12 个事件共 70/152 个月落在窗口内，识别力弱；年份 FE 又吸收了大部分宏观冲击，
   剩下的价格变动很小。
2. **2013-03..2017-12 的调价为二手数据**（一手公告栏目不可达），早期事件（2013-04、2014-12、2015-08、2016-12、2017-11）
   的幅度可能有误差。
3. **油价与新能源替代同步发生**：2019 年后 NEV 份额上升由补贴、牌照、产品周期共同驱动，油价只是其中一个弱因素，
   单变量难以分离。
4. **2026 年 ICE 序列口径断点**未纳入主样本；稳健性样本（到 2026-02）累计 +0.27pp、CI [−4.27,+4.81]，结论不变。
5. **广东只有销量、没有分省油价机制差异**，且 82 个月里 2020-2021 疫情与 2022 油价冲击重叠，只能作案例。
