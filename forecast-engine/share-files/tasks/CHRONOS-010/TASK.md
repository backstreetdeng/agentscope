# CHRONOS-010 内因收口（P0）

## 目标

把分省 × 五类动力预测从「脚本 + CSV」收口成可被上层系统调用的能力，并把
「哪些格可信、哪些不可信」一次性说清楚。判据沿用 CHRONOS-008（样本 12/12/8/6、
近 24 月月均 ≥300 辆、WAPE ≤30/30/40/50%），**未调整**；生产默认行为未改。

## 交付物

### 1. 对外入口（省 × 动力 × 视界）

| 形态 | 用法 |
|---|---|
| Python | `forecast-engine/province/forecast_service.py` → `forecast_cell(省, 动力, 视界)` |
| CLI | `python -m province.forecast_service --province 上海 --powertrain phev --horizon 12` |
| HTTP | `python api/province_forecast.py --port 8808`；`GET /province/forecast?province=上海&powertrain=phev&horizon=12` |

输出：`prediction.point`、`interval`（P10–P90，生产路由回测相对误差分位）、
`caliber`（model_version、route、training_window、criteria、sample_check、
backtest_check、annual_check、status、reference_value、reference_reason）。

### 2. 短期可用率清单

- `outputs/availability_production_five_class.csv`：155 格逐格（31 省 × 5 动力）
- `outputs/availability_production_five_class.md`：分动力汇总 + 与年度 149/151 对照 + 参考值清单
- `outputs/availability_summary.json`：机器可读汇总

口径：生产路由 + 生产窗口（58 月；ice@h12 与小省@h12 用 24 月），与
`annual_routing.py` T012 协议一致，h 由「仅 12」扩到 1~12。

### 3. h12 四格复核

- `outputs/h12_recheck.csv` / `outputs/h12_recheck.md`
- 纯电吉林、插混上海、插混江西、插混海南，五类口径全部仍不达标，均标「参考值」；
  插混上海必须用新值 142.99%（旧 97.59% 是四类含增程口径，作废）。

## 关键结论

| 指标 | 数值 |
|---|---|
| 年度加总可用 | 149/151（与 T016 一致） |
| 逐月 h=12 可用 | 144/151 |
| 短期（h1&h3）可用 | 89/151 |
| 参考值格 | 66/155 |
| 研究口径对照（hybrid） | 短期 121/151、h12 148/151 |

生产窗口（58 月）对近端增程/插混份额稀释明显，增程短期可用格由研究口径的
18 格降到 0 格。这是生产现状的真实反映，未改生产默认值，作为内因收口的待办暴露。

## 复现

```bash
cd forecast-engine
python share-files/tasks/CHRONOS-010/tools/rebuild_five_class_backtest.py   # 清单 + 区间带
python share-files/tasks/CHRONOS-010/tools/recheck_h12_cells.py             # 四格复核
python -m province.forecast_service --list                                  # 清单查询
python api/province_forecast.py --port 8808                                 # HTTP 入口
```

数据源：`data/province_monthly_five_class.csv`（58 个月）、
`outputs/province_forecast_base.csv(+.meta.json)`、CHRONOS-008 的
`annual_routing_five_class.csv` / `hybrid_scorecard_five_class.csv`。

## 2026-11-23 整体收口（T1–T4）

只读核对与对照复验，未改生产默认值、未动路由开关、未覆盖既有产物。

| 项 | 产物 | 结论 |
|---|---|---|
| T1 生产链自检 | `outputs/closure_selfcheck.md/.json` | 29/29 通过；开关默认开、meta 齐全、五类恒等式与内存重跑偏差 0.000 辆；HTTP 抽查 12 格（含参考值）点位最大差 0.04 辆 |
| T2 窗口复验（生产锚 M2 P50） | `outputs/closure_window_reverify.md/.csv`、`closure_window_reverify_cells.csv`、`closure_window_matrix.csv` | 11 个建议组合 9 通过、2 不通过（插混 h12、油电混动 h3）；生产锚下生产策略 419/620，按通过项切换 532/620（+113） |
| T3 对外口径页草案 | `outputs/caliber_overview.md` | 数据/模型/修正三层、参考值三态与发布规则、当前误差水平 |
| T4 现状总账 | `outputs/closure_summary.md`、`closure_ledger_620.csv` | 620 格：可用 441 / 参考 163 / 不可用 16；未接入项 3 条（外因 2 条、分省油价、h12 四格） |

T2 的 9 个通过项等批准后再切；插混 h12 与油电混动 h3 维持生产窗口。
生产锚复验说明现行可用性清单（季节 naive 锚 441）对 h12 插混/增程偏乐观。

复现：

```bash
cd forecast-engine
python share-files/tasks/CHRONOS-010/tools/closure_selfcheck.py          # T1 + T4 总账
python share-files/tasks/CHRONOS-010/tools/closure_window_reverify.py    # T2 生产锚复验
```


## T2 第①②步：9 项影子跑（2026-11-25，只跑不切）

**结论：9 项全部触发 1pp 硬门槛，按规则全部回退，净增 0，本次切换不可执行。**
生产配置未改、`window_route_table.csv` 未动，产物在 `outputs/shadow_9switch/`。

- 面板 2022-01~2026-10（58 月），滚动起点 34 个；生产路径与 T2 逐格一致（341 格最大差 0.00）。
- ① 9 项同时启用：可用 419 → **530/620**，新增 114 格、掉出 3 格、净增 **+111**（T2 单独启用为 +113，差额来自归位缩放耦合）。
- ② 原 419 格逐格比：**31 格变差 >1pp**（门槛要求 0），其中 24 格单独切换时也已超线；违反格覆盖全部 9 个组合 → 全部回退，可用回到 419。
- 最大变差：增程上海 h6 +16.55pp（31.50→48.06）、插混浙江 h6 +12.04、增程上海 h3 +10.50。
- 新增 114 格 WAPE：min 16.95 / median 26.71 / p90 32.06 / max 38.82，均在各自视界门槛内；集中在增程（h1/h3/h6 共 69 格）与插混 h3/h6（31 格）。
- 复现：`python share-files/tasks/CHRONOS-010/tools/shadow_window_switch.py` → `shadow_switch_report.py`
- 注意：T2 的通过判据是「可用数增加 + 均 WAPE 不恶化」，掩盖了逐格尾部恶化；逐格 1pp 门槛比它严格得多，两者结论相反属正常。

## h12 四格界面标注（2026-11-26 已落地，2026-11-26 二次修订）

- 新增页面：`GET /province/cells`（`api/province_forecast.py`，默认端口 8808）。5 个动力 tab × 31 省 × h1/h3/h6/h12，数值为该格回测 WAPE。
- 不满足判据的格统一灰底小标「参考值」，数值照常显示；点击后在底部说明行给出统一文案：
  `该格历史回测误差 XX%，超出判据阈值，仅供方向参考，不作承诺`，XX 取该格自己的 WAPE。
- 无逐省特例：判定沿用 `available_cells()` 的 `usable_h*`，文案由 `reference_error_pct` 统一拼装；可用格只显示「满足判据，可正常使用」。
- 接口侧：`forecast_cell` 新增 `caliber.reference_error_pct`（float|null），`reference_reason` 同步改为上述统一句；误差原本已在 `caliber.backtest_check.value` 与 `/province/availability` 的 `wape_h*` 中暴露，前端无需额外字段。
- **口径统一（2026-11-26）**：可用性表改读 `availability_production_five_class_m2.csv`（生产 M2 P50 锚），对外 **419** 格；620 格中 201 参考值（h1 39 / h3 63 / h6 53 / h12 46）。
  - **2026-11-26 晚更新**：落地方案 F_C 后对外改为 **444** 格，服务改读 `availability_production_five_class_fc.csv`；419 表保留为回落基线。
- 441→419 的差已查清：**不是 n_eff（620 格全等），是回测锚**。季节 naive 锚 vs 生产 M2 锚导致 72 格翻转（47 格 naive 可用→M2 不可用、25 格反之），净 +22。台账见 `outputs/availability_419_vs_441.csv`。
- 四格自身 WAPE 随口径变为 M2 值：纯电吉林 61.69、插混上海 96.90、插混江西 61.16、插混海南 53.91（原 T6 naive 口径为 64.40 / 142.99 / 59.37 / 54.13），四格仍全部为参考值。

## v3 格级例外影子验证（2026-11-26，未落配置）

**① 过、② 不过 → 配置未改。** 详见 `outputs/shadow_9switch_v3/shadow_v3_report.md`。

- **纠错**：上一轮「31 格越线」是报表层低估——未切换的 ICE/HEV 被 `shadow_cell()` 直接沿用了生产值。真实重算为 **116 格**（HEV 66、ICE 19、BEV 19、PHEV 8、EREV 4）；生产基准未变。
- 单个格钉回 58 不足以归零：同省同视界 5 个动力共用一次归位缩放，兄弟动力换了窗就会把已钉格再次拖过 1pp。实测钉 116 格后仍有 90 格越线。
- 只能整组（省×视界，5 动力）回退：71 组、334 格，越线归零，可用 **446**（419+27），比 530 少 84。
- 成本：334 条例外换 +27 格，不建议按此落 v3。备选：不切 / 接受 446 / 先评估缩放口径变更（需重新冻结）。

## 2026-11-26 执行方决策（两项，均关闭待议；原话未留档）

1. **外因 2 条不进 base**：报废翻倍 +19.4%（2024-08..11）、2026-01 减半 −11%（边界月）——维持零事件修正基线（`events.csv` evidence_url 留空、`adjust.py` 跳过）。T4 总账里「未接入 3 条」中的外因 2 条**自此关闭**，不再作为待议项；如需启用须另行决策并重跑三情景。剩余未接入：分省油价（P2，系数已判 no，仅上下文）、h12 四格（标注已完成）。
2. **窗口切换挂起，不落 v3，维持 419**。结论归档 `outputs/shadow_9switch_v3/shadow_v3_report.md`：真实越线 **116 格**（此前 31 为报表层低估，未切换动力被强制沿用生产值）；**格级钉回无效**（同省同视界 5 动力共用一次归位缩放，兄弟换窗会把已钉格再拖过 1pp）；只能整组回退 71 组 / 334 例外，可用只剩 **446（−84）**。将来若走「改缩放口径」，必须**重新冻结判据后再全量验证**，不得用本轮数据定阈值。

## 增程 h12 诊断（2026-11-26，只诊断不修）

结论：换 M2 锚掉出的 27 格，**主因是锚不是格**。全国增程 h12 锚误差 naive 30.09% → M2 54.09%（偏差 +16.63%），其中合并插混 h12 外推 45.51%、份额拆分再叠 8.6pp；27 格份额 CV 中位 0.177、naive 均 WAPE 37.38%，本身可预测。与「增程短期可用塌陷」**不是同一机制**（h12 走 abs 路径、短期走 share 路径），但同源：增程无独立模型，寄生在合并插混总量 × 份额外推上。建议维持现状（0 损失），若要修先做「省实测份额替代全国外推」（1–2 天），再评估独立建模（3–5 天，需重新冻结判据）。详见 `outputs/erev_h12/erev_h12_diagnosis.md`。

## 归位缩放口径改造方案（2026-11-26，只读方案轮，未改代码）

方案与影响面见 `outputs/renorm_plan/renorm_plan.md`，机器可读 `summary.json`。

- **组内归一化（share 组内单独归一、abs 不参与）不可行**：9 项全切越线 116→189；不切窗口只改口径，原 419 格就有 162 格变差 >1pp。原因是归位因子承担水平校准（h12 中位 1.181、p90 1.387），拆掉即把误差集中砸向一组。
- **可行方案 E**：把因子拆成「省×视界水平系数 f0（生产基准冻结）」+「share 组吸残差」。生产窗口逐格与现口径一致（5.8e-11）；9 项全切越线 116→81、牵连 85→38（HEV 66→0）、整组回退后可用 446→481、例外 334→219；闭合逐格 5.8e-11 辆、0 负值。
- 仍不达 530（差 49 格），牵连无法归零（闭合约束下只能转移）；待拍板：是否落 E、9 项窗口接受 481 还是只切逐组合通过子集、h12 水平系数根因是否单独立项。
- 复现：`python share-files/tasks/CHRONOS-010/tools/renorm_probe.py`。

## 增程方案 C / A 全量回测（2026-11-26，未改生产默认）

判据先冻结后跑：`outputs/erev_ab/C_protocol.md`、`A_protocol.md`；生产基线逐格复现最大差 **0.000**。

**基线纠错**：增程 h12 实际是 **3 格可用**（上海/云南/甘肃），不是 0；h1/h3/h6 分别为 6/1/2。

| 方案 | 增程 h1/h3/h6/h12 | 增程合计 | 全国可用 | 冻结判定 |
|---|---|---|---|---|
| 生产 | 6/1/2/3 | 12 | 419 | — |
| **C** 省实测份额拆 h12 | 6/1/2/**20** | 29 | **436（+17）** | G3 不过：6 个插混 h12 变差>1pp（3 格掉出） |
| **A** 增程独立 LGBM | **26/14/23/20** | **83** | **483（+64）** | A4 不过：94 个非增程格变差>1pp（12 格掉出） |
| A_fam（家族总量固定） | 26/14/24/20 | 84 | 460（+41） | 57 格>1pp，全是插混（phev 71→40） |
| C_all（全视界重拆） | 20/8/13/20 | 61 | 459（+40） | 43 格>1pp（全插混） |

- 锚：生产拆分 **54.09%** → C 实测份额 **46.87%** → oracle（目标月真份额）**45.51%**；
  A 独立模型 **43.64%**；季节 naive **30.09%**。C 把 8.6pp 里约 7.2pp 拿回，但地板仍是合并插混总量 45.51%。
- A 分段：后 17 个起点（增程历史 30~58 月）h12 锚 33.6% vs 生产 67.7%；前 17 个起点（13~29 月）
  53.7% vs 40.5%——**卡在 58 个月样本长度**，池化后被前半段拖累。
- 两条都**未过冻结判据**，但增量真实；h12 都被合并插混总量锁在 20/31。
  要再往上必须动合并插混 h12 总量或改五类归位缩放口径，二者都要新开冻结件。
- 待用户决定：是否接受对应代价落 C / A / A_fam，或先攻合并插混总量。
- 详见 `outputs/erev_ab/erev_c_backtest.md`、`erev_a_backtest.md`；
  复现 `python share-files/tasks/CHRONOS-010/tools/erev_ab_backtest.py`。

## 方案 F：合并插混 h12 总量地板（2026-11-26，未改生产默认）

诊断：45.51% 是合并插混总量（phev+erev）M2 P50 的 h12 锚误差，不是份额。按起点年拆，
h12 偏置 2023 −55.2% / 2024 −24.0% / 2025 +59.7%（组间标准差 59.4pp），是**结构漂移**不是稳定趋势；
锚对比 h12：季节 naive **31.65%** < M2 45.51% < 阻尼趋势 49.85% < 对数趋势 81~101%。
外生：唯一提前知道的拐点是 2026-01 NEV 购置税减半（已按执行方设定不进 base：仅 1 个月可测、属边界月 + 弱先验），
且解释不了 2023–24 低估；无可用领先序列，外生抬地板当前不成立。

冻结件 `outputs/erev_ab/F_protocol.md`；h12 锚改 M2 × 季节 naive 等权几何混合（50/50，先验固定）。

| 变体 | h12 锚 | 增程 h12 | 插混 h12 | 全国可用 | 守卫>1pp |
|---|---|---|---|---|---|
| 生产 | 45.51% | 3 | 19 | 419 | — |
| **F（50/50）** | **37.21%** | **4** | **25** | **426（+7）** | 14（13 纯电+1 增程） |
| F70（M2 0.7） | 40.54% | 4 | 23 | 424 | 1（上海增程） |
| F30（M2 0.3） | 34.40% | 4 | 26 | 427 | 26 |
| F_naive | 31.65% | 4 | 28 | 429 | 29 |
| **F_C（F + 省份额拆分）** | 37.21% | **24** | **23** | **444（+25）** | 15（13 纯电+2 插混） |

- 地板能抬 8.3pp，但**单抬地板只多 7 格且几乎全在插混**；增程 h12 只 3→4，瓶颈仍是拆分。
- 增程 h12 要到 24，必须 F_C（总量+拆分一起动）；代价是 2 个插混 h12 掉格（江苏、安徽）。
- F 按冻结判据不过 F4（14 格 >1pp），但 13 格是纯电 h12 的 1.0~1.7pp 归一化位移，不是目标动力变差；F 零掉格。
- F70 只差 1 格过 F4，但锚只抬到 40.54%；这是「守判据」与「抬地板」的取舍，不擅自改主口径。
- 详见 `outputs/erev_ab/phev_floor_diagnosis.md`、`phev_floor_backtest.md`；
  复现 `python share-files/tasks/CHRONOS-010/tools/phev_floor_backtest.py`。

## F_C 落地（2026-11-26，生产已切 routing-v3-floor-fc）

- E（abs 冻结 f0 + share 组吸残差）+ F_C 跑过：E 消除了 13 格纯电 h12 位移（bev 守卫=0），
  但 F4 仍不过（444 格、7 格 >1pp：5 燃油 + 2 插混），故按规则走兜底落 **F_C**，不改归位语义。
- 生产 `province/routing.py` 已切 `routing-v3-floor-fc`：h12 合并插混锚 = sqrt(M2 P50 × 起点月实际)，
  拆分改省实测份额（Beta-Binomial，m0=24000）；h1/h3/h6 不动。旧版归档 `outputs/archive/routing-v2-five-class/`。
- 620 格总账：**419 → 444**（+25）。h1/h3/h6 不变，h12 109→134；增程 h12 3→24、插混 h12 19→23。
- 掉格 2：**江苏插混 h12 44.42→50.18、安徽插混 h12 49.80→50.73**，服务已标参考值。
- 位移 13 格（纯电 h12 +1.0~1.5pp，均仍可用）记入 `outputs/erev_ab/prod_ledger_fc.csv`。
- 服务改读 `outputs/availability_production_five_class_fc.csv`（444 表）；419 M2 表保留为回落基线。
- 产物：`province_forecast_{base,bull,bear}.csv/.meta.json`、`fc_landing.md`、`fc_flips.csv`、`fc_summary.json`。
- 复现：`python .../tools/phev_floor_backtest.py` → `build_availability_fc.py` → `python run_province.py`。

## 2026-11-27 分排量构成层接入（文档补记）

- 已把 `CHRONOS-012/data/displacement_2022_2026_long.csv`（2022-01~2026-10，31 省 × 5 动力 × 8 排量段）作为**构成层**接入生产：近 12 个月实测「省 × 动力 × 排量段」份额，省该动力近 12 月量 <300 回落全国份额；不改五类水平锚、不改路由、不改 F_C 拆分。
- 产物：`outputs/province_forecast_displacement_{base,bull,bear}.csv`、`outputs/erev_ab/displacement_summary.json`、`displacement_620_compare.csv`；复现 `python share-files/tasks/CHRONOS-010/tools/integrate_displacement.py`。
- 校验：排量级预测逐格求和 == 五类预测，最大绝对误差 7.3e-12（三情景一致）；份额留出 MAE 2.50pp（18,249 点）；620 格接入前后均为 444、逐格 WAPE 不变（构成层不改变总量）。
- 边界：分排量只增加排量维度，不抬 620 格；若要抬格须另做排量级水平模型（ICE/HEV 有 4%~6% 覆盖率缺口需显式建模），本次未做。
- 同期归档：419↔441 锚对账见 `outputs/availability_419_vs_441.csv`（差因是回测锚、非 n_eff；72 格翻转、净 +22）；F_C 落地见上一节。

## 分省油价正式可估性检验（2026-11-26，判据 oil-prov-1 先冻结后跑）

- 冻结件 `outputs/erev_ab/oil_protocol.md`；结果 `outputs/erev_ab/oil_estimability.md`、`.json`；脚本 `tools/oil_estimability.py`。
- **D1 不过**：全仓库只有广东 1 省有独立月度油价（66 个月，原任务限定只做案例），没有 31 省 × ≥24 月、有时变差异的省级面板 → 省级不可估。
- **D2 不过**：全国价格挂到 31 省 × 50 月面板上，省 FE + 月 FE 后残余标准差 ≈0，无法识别省级差异；Brent 一阶段 F=86 只能识别全国效应。
- 全国口径（2022-01~2026-02，50 月）补跑：D3 符号过（水平/差分/IV 全负）、D6 前趋势过（leads p=0.646）；
  **D4/D5/D7 不过**：仅一阶差分显著（−18.99pp/log油价，CI [−30.16,−7.83]），水平与 IV 的 CI 均覆盖 0，份额半宽 11.2~23.7pp >5pp，同向显著 1/3。
- 反证：差分显著性换起点后不稳（2022-07/2023-01/2023-07 p=0.12~0.16，系数 −15.5~−66.4），方向对、量级不可估。
- **收口：油价不进模型；定为解释性上下文**（可讲方向，不引用弹性数值、不推省级差异、不进情景修正）；未来若拿到省级独立价格面板，按原判据重跑，不另立标准。
- 至此 T4 总账「未接入 3 条」全部关闭：外因 2 条（2026-11-26 决策关闭）、分省油价（本节关闭）、h12 四格（标注已完成）。

### 修订 A（2026-11-26，数据事实更正后重跑，结论未变但证据更强）

- 更正：仓库已有 23 省 × 165 月省级 92# 油价（`data/passenger-forecast/prov-oil/prov_oil_monthly.csv`
  5115 行、`prov_oil_events.csv` 2944 条），第一版「仅广东一省」作废；辽宁仅元/吨且无法可靠换算，剔除；
  8 省无采集（内蒙古/吉林/黑龙江/西藏/陕西/甘肃/新疆）。
- 判据不变、D1 改用真实覆盖，开跑前冻结在 `oil_protocol.md`「修订 A」；脚本 `tools/oil_estimability_panel.py`。
- 结果：D1 过（23 省、19 省有 36 月且连续 ≥24 月、双向 FE 残余 1.58%）；D2 过；D3/D4/D7 过
  （双向 FE −6.30、差分 −9.68、IV −7.81 pp/log 油价，均显著为负）；**D5 不过**（半宽 5.68~7.31pp>5pp）、
  **D6 不过**（leads p=0.000，剔 2026 事件/样本仍不过）。
- 反证：方向在核心 19 省、剔 2026、剔稀疏省均稳；剔海南后双向 FE/IV 掉到 p≈0.06~0.08。
- 结论：**油价仍不进模型，定为解释性上下文**；要进模型须先解决精度与前趋势，按原判据重跑。
- 产物：`outputs/erev_ab/oil_estimability_panel.md`、`.json`。

### 公告油价采集线收口（2026-11-27）

- 决策：公告线停采。东财分省油价按层记录：**① 原始观测已入库**——3.146 `external_data.observation_raw`，`prov_oil_92/95/0` 各 3,872 行、31 省 × 125 调价日、2021-01-01~2026-11-27、元/升、`period=省份|调价日`，与 `data/passenger-forecast/prov-oil/` 对账 **1,309 个重叠省月，价差中位数 0**；**② 未做**——月度生效天数加权聚合、并入模型面板；**③ 净数据瑕疵**——湖南 124/125、云南 70/125 带 8 位小数（入库带入，非导出问题），甘肃 124 行缺 1，修约放读取层 `round 2` 位、不回改 `observation_raw`；**④ 定位不变**——油价不进模型，仅解释性上下文。
- 本目录定位为**对账/抽检与交叉验证源**（当前可用数据即本目录 CSV），README 顶部按上述四层标注。
- 收口覆盖率：25 省 91.90%、剔除薄省 22 省 87.22%、12/12 完整 84.30%、未覆盖 6 省 8.10%（内蒙古/吉林/黑龙江/甘肃/新疆/西藏，**不再追**）。

### 修订 B（2026-11-27，直读 146 库 observation_raw 重跑，结论仍为不进模型）

- 数据源切换：脚本 `tools/oil_panel_eastmoney.py` 由读 xlsx 副本改为**直读 146 库 `external_data.observation_raw`**
  （`prov_oil_92/95/0`，run_id=`prov_oil_backfill_20261127_171656`，11616 行；读取层 `round(2)` 修约 196×3 格，
  不回改表；xlsx 副本降级为 `--from-xlsx` 回落）。修掉三处脚本错误：`load_exo` 路径、`coverage` 布尔歧义、
  全国表 `ym` 格式（`2026-03-01`→`2026-03`，此前导致 Brent 合并全 NaN、IV/事件研究退化为 n=0）。
- 月度聚合：调价日阶梯 → 月内生效天数加权均价，31 省 × 71 月（2021-01~2026-11），
  产物 `outputs/erev_ab/prov_oil_monthly_v2.csv`；无缺省需 carry-forward（ffill_days 全 0）。
- **对账（`oil_reconcile_v2.csv`，1,352 个重叠省月）**：价差中位数 −0.006 元；444 个省月 |差|>0.15 元——
  抽上海 2026-09 证实**两源调价阶梯逐点一致**（8.05→8.25→8.57），差异全部来自聚合口径：
  本地 CSV 存月末生效价（依据调价日 09-24 → 8.57），本表为月内天数加权均价（8.24）。
  建模用加权均价口径正确（销量摊在全月），本地口径仅适合"当前价"展示。**东财源质量确认可用。**
- 重跑 D1–D7（判据不动，窗口 2022-01~2026-02）：**D1 过**（31 省、1,550 省月、31 省均 ≥36 月且连续 ≥24 月、
  literal_31=true，较修订 A 的 23 省显著改善）；**D2 过**；**D3 过**（三设定全负：
  双向 FE −6.88 p=0.012、差分 −10.31 p=0.001）；**IV 不过 D4**（−0.35，CI [−6.69, +5.98]，p=0.91，
  一阶段 F=17993 但二阶段不显著）；**D5 不过**（半宽 5.40pp>5pp、相对 78%）；**D6 不过**
  （6 事件，leads F=55.1、p=0.000，与修订 A 一致）；**D7 过**（2/3 同向显著）。
- **结论：维持不进模型，定为解释性上下文**。与修订 A 相比：覆盖 23→31 省后水平/差分设定更显著，
  但 IV 失去显著性（修订 A 为 −7.81 显著）、精度与前趋势两条依旧不过——**数据增强未能解决识别设计问题**，
  与预期一致（前趋势是设计问题，不是数据量问题）。产物 `outputs/erev_ab/oil_panel_v2.json`。
- 停采原因：山东 2013-2021 旧文下架、陕西 2023-07 前无归档、6 省站点不可达或无栏目；东财序列已覆盖 31 省 2021+ 原始观测，公告线边际收益低。
- 保留：`temp/prov-oil/` 脚本作对账工具；**抽检锚点：黑龙江 92# 9,660 元/吨**。
- 影响：oil-prov-1 可估性结论（D5/D6 不过、油价不进模型）不变；原始观测已入库也不改变“解释性上下文”定位。

## 增程短期（h1/h3/h6）塌陷诊断（2026-11-26，判据 erev-short-1 先冻结后跑，判否收口）

- 冻结件 `outputs/erev_ab/erev_short_protocol.md`；结果 `outputs/erev_ab/erev_short_diagnosis.md`、`.json`；脚本 `tools/erev_short_diagnosis.py`。基线复现 6/1/2 与 444 表一致。
- 门槛归因：样本量不是瓶颈（30/31 省增程月均 ≥300，n_eff 全 34）；失败在 WAPE——h1 中位 33.5%（限 30）、h3 43.1%（30）、h6 53.8%（40）。
- 误差分解：族总量项中位 |log| 0.223 > 拆分项 0.160，59.4% 的格族总量项更大（h6 0.278 vs 0.167）→ **主因是合并插混族总量外推，不是拆分**。
- oracle 上界：只修拆分 45 格；只修族总量 **87 格（29/29/29）** → 天花板高，但现有候选碰不到。
- 候选：W24 增程 59 格但打坏其他动力 24 格、新格余量 0.04pp；S 41 格（坏 37 格）；W24_S 50 格（坏 35 格）。**L2/L3 全不过，判否**。
- 收口：增程 h1/h3/h6 保持 6/1/2，生产路由不动；根因与 h12 地板同源（族总量结构漂移），未来要抬须做族总量短视界模型并解决归一化耦合，重冻判据再跑。

## 族总量短视界 + E 归位统一联合测试（2026-11-27，判据 erev-family-1 先冻结，判否）

- 冻结件 `outputs/erev_ab/erev_family_joint_protocol.md`；结果 `erev_family_joint.md`、`.json`、`_cells.csv`；脚本 `tools/erev_family_joint.py`。基线复现 444（增程 6/1/2/24）。
- 候选 J1（生产份额拆分）/J2（省实测拆分）× E 范围（h≤6 / 全视界）。J2 最好：增程短期 9→44（20/4/20）、总数 444→471，但守卫集 **78 个已可用燃油格恶化 >1pp**（G3 限 2）、新增格最小余量 0.06pp（G5 需 ≥1）；J1 另因 h3=0 不过 G1。**全部不过，不落生产。**
- `E_all` 与 `E_short` 结果相同：h12 只有 ice 一个 share 动力，E 退化为生产同款等比例归位，无增量。
- 关键反证：新族锚（M2 合并插混 P50 × 省 58 月族比率）比生产族水平更差（中位 |log| h1 0.317 vs 0.184、h3 0.395 vs 0.223、h6 0.498 vs 0.278），且系统性低 23%~44%；省比率是静态值，遇政策断点严重失真（上海 2023 插混牌照退出后 h1 高估 8.3 倍）。增程格上升是「下调族水平抵消增程份额高估」，不是族总量变准；误差经 E 全部压给燃油。
- 结论：短视界族总量须先做出**比生产族水平更准**的模型；E 的解耦能力确认有效，但改动本身要更准，否则残差被 ice 全量吸收。

## 176 个参考值格归因（2026-11-27，ref-class-1）

- 冻结件 `reference_cell_classification_protocol.md`；结果 `reference_cell_classification.md`、`.json`、`reference_cells.csv`；脚本 `tools/reference_classify.py`。
- 总数 176：**样本不足 16（9%）｜归一化位移 25（14%）｜锚误差 34（19%）｜精度不达标 101（57%）**。
- 动力：增程 91 + 插混 49 = 140（80%），纯电 26、油混 9、燃油 1。
- 集中点：样本不足→西藏 12/青海 4（hev 8、bev 4、erev 4）；归一化位移→插混 16、h12 11 格、湖北 4；锚误差→插混 18/增程 9/纯电 7，辽宁 5、海南 5、黑龙江 4；精度→增程 72（h3 28、h6 27、h1 17），黑龙江 7、内蒙古 6、吉林 6。
- 含义：主攻增程/插混的族总量与份额；样本不足 16 格基本无解，对外可按「体量不足」标注。

## 分层调和（MinT/OLS）替换按比例归位（2026-11-27，判据 recon-1 先冻结，判否写死）

- 冻结件 `outputs/erev_ab/recon_protocol.md`；结果 `recon_min_t.md`、`.json`、`_cells.csv`；脚本 `tools/recon_min_t.py`。基线复现 444（6/1/2/24）。
- 结构：省总量 → 五类动力；`ỹ = S(SᵀW⁻¹S)⁻¹SᵀW⁻¹b`；W 用同视界、此前起点的相对误差因果估计（<6 起点回退 OLS）。
- R_OLS：总数 400、增程 4/0/1/7、恶化 145；R_WLS：总数 **452**、增程 4/2/2/**29**、恶化 **89**；R_MinT：424、6/1/2/28、恶化 167。**三者 H2（零恶化）全不过；WLS 短期还降到 8<9，H3 不过。**
- 结论写死：归位方式不是瓶颈，冲突来自基础预测本身；不再尝试同类归位/调和方法。若必须改基础预测，先定保护优先级、显式取舍，不再找零代价归位。生产保持 routing-v3-floor-fc（444）。

## 省层生产口径切回四类（2026-12-04，用户指令）

用户原话：「省份生产也按四类来吧，保证全国和省份口径一致」。即省层生产口径从五类
（ice/bev/phev不含增程/erev/hev）切回四类（ice/bev/phev含增程/hev），与全国 M2 一致；
不拆增程与插混。旧五类产物保留追溯，不删除。

步骤与状态：
- [x] 1. 四类可用性回测：`tools/build_four_class_backtest.py`（新文件，判据冻结于文件头：
      WAPE≤30/30/40/50、样本 12/12/8/6、近24月月均≥300、窗口 58/24、季节 naive 锚；
      phev=phev_incl_erev 合并序列，naive 锚下 F_C 混合退化为起点月实际值，无需合并步骤）。
      结果：124 格（样本达标 121），可用 **407/496**，h1/h3/h6/h12 = 104/89/97/117；
      分动力 h12：ice 31 / bev 29 / phev 28 / hev 29；恒等式 vs 省总量差 0。
      产出 `outputs/availability_production_four_class.csv/.md`、
      `interval_bands_four_class.json`、`availability_summary_four_class.json`。
- [x] 2. `province/routing.py`：四类（PTS=ice/bev/phev/hev）、`routing-v4-four-class`、
      caliber=four_class_v2；phev 用 phev_incl_erev；h12 保留 F_C 混合锚；
      移除增程份额外推、Beta-Binomial 拆分、A0（EREV_SHARE_FIX）开关与 erev_handling。
      `ras_reconcile.py` PTS 同步四类。
- [x] 3. `run_province.py`（PTS4 统一、门禁文案）；`province/forecast_service.py`
      （PTS/LABEL/ALIAS 四类，erev 查询显式报错并提示并入插混；改读四类 availability/bands）。
- [x] 4. `api/province_forecast.py`（cells 页 4 tab）、`integrations/province_availability_web.py`
      （读四类表、PT_LABELS 四类）、`integrations/forecast_snapshot.py`（CLASSES 四类、
      usable≥4=point 档）、`pages/forecast-engine.html`、`assets/forecast-engine.js` 文案。
- [x] 5. 重跑三情景：行和差 8.7e-11、分省加总差 2.3e-10、无负值，meta=routing-v4-four-class；
      冒烟：forecast_cell（上海 phev h12=6969 参考值/abs、吉林 bev h12 带区间）、erev 报错、
      「插电式混合动力」别名、available_cells=124、availability_web payload（496/407）、
      snapshot_job（point 25/interval 5/total_only 1）、_cells_html 无 erev。
      旧五类产物自动归档 `outputs/archive/routing-v3-floor-fc/`。
- [x] 6. TASKS.md 索引、HANDOFF.md 已更新；CHRONOS-008 TASK.md 已加交叉备注。
- **遗留（既有，非本次引入）**：三情景 sha256 门禁在 run_province.py main() 拦截——
  全国 `forecast_{base,bull,bear}.csv` 本就逐字节相同（HEAD 哈希已证），根因是
  2026-11-26 零事件基线决策（购置税减半不进任何情景）后情景无系数来源；
  恢复情景区分须重开事件系数，属对外口径决策，报用户。门禁本身保持 fail-loud。
- 边界：不重启 7860/8808（页面/接口生效需重启，交付时说明）；未经授权不提交。

