# CHRONOS-016：全国多因素预测实验（2026-12）

## 状态

**进行中**（2026-12-10 立项；第一阶段 12/10—12 完成；12/11 完成回测、筛选/显著性、交付包与 Chronos-2 回归；编号已按 B0/N1/N2/N3/N4 修订；生产替换仅写方案）。
本任务不替换生产 M2 链路，只做实验、回测和影子运行准备。

- 数据截止：2026-11；全国口径 `four_class_v2`（total/ice/bev/phev 含增程/hev）；主验收步长 h1。
- 实验目录：`forecast-engine/experiments/2026-12-national-multifactor/`（用户 2026-12-10 决定②）。
- 开工 Git commit：`eaa4910`（2026-12-10 20:13）。
- 写入方：TRAE。

## 编号映射（2026-12-11 修订）

原按任务书 A0~A3 替换的 N1—N4 在 12-11 批次出现层序错位：实际跑成的「N3」是 N2+可用政策乘数。
按 2026-12-11 Agent Inbox 排期（本轮对话指示）统一改为下列口径；历史名称保留可追溯，但不再使用：

| 编号 | 含义 | 状态 |
|---|---|---|
| N0 | 全国季节性朴素基线（去年同月） | 已回测 |
| B0 | 全国 LightGBM 历史销量基线（月份/季节/滞后/滚动/同比） | 已回测；旧称「N1」 |
| N1 | B0 + 政策/购置税 | 原判「窗内无事件」已被 12/12 核查推翻：`public.policy_record` 窗内新生效 275 条、覆盖 31 省，但尚未重跑（本轮不改预测，数值仍等于 B0，标「未验证」） |
| N2 | N1 + 全国月度汽油价格 | 已回测；政策层未重跑，与油价单独回测逐格相同，只解释为油价敏感性 |
| N3 | N2 + 终端成交价/优惠 | 外部数据未到位，不跑（12/12 核查：terminal_price 无 SELECT 权限、miit 仅单批快照） |
| N4 | N3 + 其他补充外部变量 | 外部数据未到位，不跑 |
| C1 | Chronos-2 同口径对照（生产原样，不重训） | 已回测 |
| C2 | 现有省级路由下钻对照（生产原样，只读；本轮为份额法近似） | 近似回测 |

**作废记录（2026-12-11）**：早批次「N3 = N2 + 政策乘数」按旧表编号，评估窗无政策事件、与旧 N2 逐格相同，
该列作废，不作为政策效应证据。旧产物 `backtest_national_N2_N3_20261211.*` 已改名 `deprecated_*` 保留追溯；
新口径产物为 `backtest_national_B0_N1_N2_20261211.*`，全国基线另见 `backtest_national_N0_B0_20261211.*`。

N* 为从 B0—N4 中按稳定性与数据可用性选出的最简单方案，不新起算法（对应原 A4 选择规则）。

## 背景与边界

- 现有生产链：全国 M2 LightGBM 分位数（`models/m2_lgbm_quantile.py`）+ 事件修正 + 对账，
  入口 `run_forecast.py`；省级为全国锚 × 省份额路由（`province/routing.py`，routing-v4-four-class）。
- 本任务新增的是**统一特征口径、滚动回测和可比较的基准**，不是重建工程。
- 不做：重构 Chronos-2；改生产默认参数/接口；把实验结论直接替换生产；用随机切分代替时间回测。
- N4 的终端价格数据由其他智能体采集，我方不启动采集（用户 2026-12-10 决定③）；
  该项标 P1/外部依赖，不阻塞 N0—N3 与省级基线。
- TFT/TimesFM 仅在现有环境可直接运行时补充基准；依赖安装需授权，当前标阻塞。

## 12/10—12/31 步骤

### 第一阶段：审计与冻结（12/10—12）——已完成

- [x] T001 现状审计报告：工程结构、CHRONOS-001~015、模型/数据现状、与 V1.1 差距
- [x] T002 全国数据质量报告（179 月覆盖、恒等式、缺失、异常与归因）
- [x] T003 Chronos-2 保护方案：备份清单、隔离边界、回归清单与判据
- [x] T004 实验编号设计（N/P/C）并回写 V1.1 任务书
- [x] T005 预测目标与数据口径冻结说明（`outputs/freeze_spec_20261211.md`：数据源与 sha256、四类口径、PHEV 含增程、禁止拼接、视界/起点定义）

### 第二阶段：全国基线与回测（12/13—16）

- [x] T101 全国数据快照与字段字典（数据截止 2026-11，记录 sha256）
- [x] T102 N0 季节性朴素基线滚动回测（h1 主验收，≥12 起点）
- [x] T103 B0 LightGBM 历史销量基准滚动回测（特征严格 shift，防泄漏）
- [x] T104 C1 Chronos-2 同口径对照（生产模型原样；2026-12-11 补跑，权重/参数未改）
- [x] T105 统一回测框架与逐起点明细（WAPE/MAE/RMSE/Bias）

### 第三阶段：政策与油价（12/17—21）

- [x] T201 政策事件表字段补齐（subsidy_amount/rate/cap、状态机、available_at）——12/12 实装：
  `policy_features_{national,province}_month_20261212.csv` + 清洗日志；金额仍为文本解析的最大档（无标准档位），
  2024~2025 类型按名称正则补齐；N2 回测已完成（见 12/12 记录）
- [x] T202 B0/N1/N2 回测（新口径：B0=历史销量；N1=B0+政策（评估窗无事件，未验证）；N2=N1+全国油价；与 N0 同窗）
- [x] T203 全国油价序列：发改委汽油月末有效价（元/吨），无现成 92# 元/升月均价，已说明并采用可用口径
- [x] T204 旧「N3」（N2+可用政策乘数）作废：编号错位且评估窗无事件；新 N3（终端价格）未跑，外部数据未到位（12/12 已核查数据源，见 T301）
- [x] T205 政策/油价缺口报告（写入 N2/N3 报告与进度记录）

### 第四阶段：终端价格与补充基准（12/22—25）

- [ ] T301 N3/N4 终端价格可用性评估——**权限已开通，12/13 核验**：`terminal_price_4d_landing` 123,818 行
  （城市×月×车系×款型，330 城/4,614 车系/17 个月，单源 16888_hangqing），价格字段齐全（指导价/优惠/成交价，万元）；
  但 2024-12~2025-11 仅 366 行、6 个不连续月、8 城、15 车系，**N3 不能进回测**；连续数据自 2026-07 起，
  且无省字段、优惠缺失 57%、车系名与 miit 匹配率 9.4%。可用于 2026-07 起截面/影子监控。见
  `outputs/n3n4_terminal_price_assessment_20261213.md`；**外部数据依赖仍在（用户决定③）**
- [ ] T302 终端成交价口径与月度原型——12/13 完成：`deal_price_wan` 认定为**裸车成交价**
  （`deal/guide` p50=1.00、>1 仅 0.32%；`landing/deal` 100% >1、中位 +11.7%），优惠率统一为
  `1−deal/guide`，弃用 `discount_wan`；有效过滤 123,818→123,251（qc 异常 379、指导价 0 值 188）；
  四类映射 ICE 66.28%/BEV 20.19%/PHEV 13.37%/HEV 0（“混动(油电/插电未细分)” 11,087 条无法拆，
  HEV 不可识别）；月度 `month×class4` 汇总已出（未加权、仅覆盖已采城市），可用月 2026-07~11，
  11 个月标薄。产物 `outputs/terminal_price_caliber_20261213.{md,json}`、
  `terminal_price_monthly_by_class_20261213.csv`
- [ ] T303 上传零售销量源核查——12/13 完成：`xl16888` 33,471 行、车型×月×全国、2022-01~2026-10
  连续 58 月、1,135 车型；与现有物化表四类合计 MAPE 6.25%、最大 30.02%（仅可交叉校验）；
  与终端表车型名匹配 13.2%；无省市、无款型、无 car_id → 只能做车系级权重与 2026-06~10 全国明细补充。
  见 `outputs/retail_sales_source_check_20261213.md`
- [ ] T302 TFT 低成本基准——**阻塞：依赖安装待授权**；TimesFM 已完成真实权重验证（12/11），TFT 未动

### 第五阶段：筛选与汇总（12/26—28）

- [x] T401 N* 候选筛选与稳定性分析（多窗口、分能源类别；12/11 完成，见 `model_selection_significance_20261211.md`）
- [x] T402 全国 vs 省级汇总差异分析（2026-12-11 已与 CHRONOS-017 联合产出，覆盖/口径差 0，模型差 −16.21%；已改为「分配一致性 + 独立误差」两层）
- [x] T403 防未来信息泄漏复核（available_at <= 起点；代码级检查通过，见回归记录 R5）

### 第六阶段：影子运行与验收（12/29—31）

- [ ] T501 影子运行方案与运行记录（与生产链路并行，不替换；方案已写入交付 manifest，未启动并行）
- [x] T502 全国预测交付 + 接口字段映射文档（7860/8808 调用方；12/11 产出交付包与字段草案，不实现服务）
- [x] T503 Chronos-2 回归验证并出具报告（R1/R2/R3/R5 通过；R4 已于 12/11 在 7860 重启后补验）
- [x] T504 只读预测结果查询接口 v1（`/forecast/v1/*`，读交付 CSV/JSON；多视界 h1/3/6/12 + IP 白名单鉴权；契约测试 19/19；7860 重启后冒烟通过）

## 交付物

- 审计报告：`outputs/audit_current_forecast_engineering_20261210.md`
- 全国数据质量报告：`outputs/data_quality_report_national_20261210.md`
- 全国审计明细：`outputs/data_quality_national_20261210.json`
- Chronos-2 保护方案：`outputs/chronos2_protection_plan_20261210.md`
- 后续实验产物按 run_id 写 `experiments/2026-12-national-multifactor/{backtests,reports,logs}/`。
- 多视界交付（2026-12-11）：`outputs/delivery_national_multihorizon_20261211.{csv,json}`、
  CHRONOS-017 `outputs/delivery_province_multihorizon_20261211.{csv,json}`；生成脚本
  `experiments/2026-12-national-multifactor/backtests/stage2g_multihorizon_delivery.py`。
- 接口实现与验证：`outputs/api_forecast_verification_20261211.md`；Chronos-2 复核：
  `outputs/chronos2_regression_20261211.md`。
- 12/31 验收归档：`outputs/acceptance_1231_20261211.md`；Harness 对照评估：
  `outputs/harness_assessment_20261211.md`（只评不做）；口径冻结：`outputs/freeze_spec_20261211.md`；
  运行态证据：`outputs/runtime_checks_20261211.md`、影子比对 `outputs/shadow_compare_20261211.{json,md}`。
- Harness 最小件：`harness/run_manifest.py`、`harness/gates.py`、`harness/regression.py`、
  `harness/README.md`；生成物 `outputs/run_manifest_<run_id>.json`（016/017 各一份）。

## 验收

- 每个实验记录 run_id、代码版本、配置、训练窗口、回测起点、特征版本、WAPE/MAE/RMSE/Bias 和逐起点明细。
- 同目标、同起点、同步长可比较；N2 相对 B0 的增益必须有独立窗口证据，无增益如实保留 B0。
- 不出现随机切分、未来信息、重复调参测试窗。
- 生产三情景 CSV、Chronos-2 输出和 7860/8808 接口无非预期变化。

## 进度记录

- 2026-12-10：立项并完成 T001—T004。证据：审计脚本
  `experiments/2026-12-national-multifactor/audit/data_quality_audit.py`；
  全国 179 月连续、缺 0、四类恒等式差 0、分省加总与全国 59 个月逐月差 0；
  Git commit `eaa4910`；Chronos-2 权重与生产产物 sha256 已登记在保护方案。
- 2026-12-11：完成 T101/T102/T103/T105（T104 C1 本轮未跑）。统一回测脚本
  `experiments/2026-12-national-multifactor/backtests/rolling_backtest.py`；
  协议：时间滚动起点 12 个（2024-12~2025-11），h=1/3/6/12，无随机切分，
  N0 与 N1 同起点同目标月，特征严格取目标月之前、递归多步。
  run_id `bt-20261211-091005`，数据 sha256 `8b36d696...`，基准 commit `adf5a79`。
  h=1 主验收（12 起点）：total N0 12.10% → N1 9.65%（−2.45pp）；
  bev 18.98→9.89（−9.09pp）、hev 20.90→11.79（−9.11pp）、ice 18.61→14.35（−4.26pp）；
  phev 12.90→13.30（+0.40pp，未改善）。
  多步（同一批起点）：total h3 11.68→13.49、h6 14.58→16.48、h12 25.23→25.53，
  N1 因递归误差累积在 total/ice/phev 多步劣于 N0；h1 与 h≥3 结论分开使用。
  产物：`outputs/backtest_national_N0_N1_20261211.{csv,json,md}`；
  日志 `experiments/2026-12-national-multifactor/logs/rolling_backtest_20261211.log`。
  未改生产代码、未训练生产模型、未替换链路。
- 2026-12-11（补充批次）：完成 T104 C1、T202/T203/T204 N2/N3、T205 缺口报告、T402 汇总差异。
  脚本 `experiments/2026-12-national-multifactor/backtests/stage2b_n2n3_mvp.py`（复用统一回测框架）。
  N2 按 Agent Inbox 指示为「N1 + 全国油价」；油价口径为发改委汽油最高零售价月末有效价（元/吨），
  数据无现成 92# 元/升月均价，已在该报告注明；预测期油价随机游走持平，无未来信息。
  N2 vs N1 同窗（12 起点，2024-12~2025-11）：total h1 9.65%→11.04%（+1.39pp，未改善），
  h3 13.49→11.67（−1.82pp），h6 16.48→18.85（+2.37pp），h12 25.53→34.05（+8.52pp）；
  仅 bev h1 改善 0.71pp；油价特征整体不稳定，保留 N1 为全国基线。
  N3 = N2 + 可用政策乘数；可用事件仅 2024-08~11（12 条），评估窗无事件，N3 与 N2 逐格相同，
  差值 0.00pp，标「未验证/不可识别」，不据此判断政策效果。
  C1 Chronos-2 生产原样（零样本，权重/参数未改）同窗：h1 9.23%、h3 10.18%、h6 14.16%、h12 25.36%；
  相对 N1 为 −0.42/−3.31/−2.32/−0.17pp，相对 N2 为 −1.81/−1.49/−4.69/−8.69pp。
  T402：2026-12 全国 N2 2,198,595 辆，31 省 P1 加总 1,842,258 辆，差 −356,337 辆（−16.21%）；
  覆盖 31/31、口径最大差 0，差异全部归模型误差；需先做全国-省级协调，不直接采信任一侧。
  产物：`outputs/backtest_national_N2_N3_20261211.{csv,json,md}`、
  `outputs/backtest_national_C1_20261211.{csv,json,md}`、
  `outputs/aggregate_national_vs_province_20261211.{csv,json,md}`。
  run_id：N2/N3 `bt-20261211-091824`、C1 `bt-20261211-092653`、汇总 `bt-20261211-092833`。
  未改生产代码、生产表与 Chronos-2 默认参数。
- 2026-12-11（编号修订批次）：按 2026-12-11 Agent Inbox 排期（本轮对话指示）把全国基线改称 **B0**（旧 N1），政策层改称 **N1**（=B0+政策，
  评估窗无事件、数值与 B0 相同、标未验证），油价层改称 **N2**（=N1+油价）。早批次「N3=政策」作废。
  已重命名旧产物为 `deprecated_backtest_national_N0_N1_20261211.*`、
  `deprecated_backtest_national_N2_N3_20261211.*`，并以新口径重新产出
  `backtest_national_N0_B0_20261211.*`、`backtest_national_B0_N1_N2_20261211.*`。
  后续新增：省级分组稳定性、全国-省级协调校准、Chronos-2 省层、政策补数可行性、B0 起点敏感性，
  结论与产物见下一轮进度记录。
- 2026-12-11（12/22—25 排期批次）：完成协调校准、B0 起点敏感性、政策补数可行性评估。
  脚本 `experiments/2026-12-national-multifactor/backtests/stage2c_groups_coord_sensitivity.py`。
  - 协调 A（滚动 12 月份额 × 全国 B0 预测）：省级 h1 WAPE 12.72%、MAE 8,036、Bias 2.28%，
    优于 P1 13.88% 与 P0 14.44%；份额和为 1，省加总恒等于全国 B0，聚合一致性由构造保证。
  - 协调 B（A × 更早起点的实际/预测比中位数）：h1 WAPE 14.53%，比 A 差，偏差修正未带来净收益。
  - 2026-12：全国 B0 2,248,364、N2 2,198,595、省级 P1 1,842,258；校准前差 −356,337（−16.21%），
    A 校准后差 +49,769，B 校准后差 +24,313；A 为可部署方案，B 需监控比值漂移。
  - B0 起点敏感性（h1 total）：base12 9.65%、去前 3 起点 9.21%、去后 3 起点 8.53%、
    去首尾 6 起点 7.36%、24 起点窗口 8.59%；区间 7.36%~9.65%，极差 2.29pp，不是单一窗口偶然。
  - 政策补数可行性（T201/T205）：只评估公开渠道，不采购、不入库。国家层面购置税/以旧换新/油价
    可取到发布日、生效起止与强度字段；地方补贴/消费券无稳定历史归档，无法构建全国月度强度面板；
    N1 政策层继续标未验证。明细 `outputs/policy_data_feasibility_20261211.{md,csv}`。
  产物：`outputs/coordination_national_province_20261211.{csv,json,md}`、
  `outputs/backtest_national_B0_origin_sensitivity_20261211.{csv,json,md}`、
  `outputs/policy_data_feasibility_20261211.{md,csv}`。
  run_id：协调 `bt-20261211-094339`、敏感性 `bt-20261211-094346`、N0/B0 `bt-20261211-093948`、
  B0/N1/N2 `bt-20261211-094007`。
  未改生产代码、生产表与 Chronos-2 默认参数。
- 2026-12-11（12/26—28 与 12/29—31 批次）：完成模型筛选/显著性、两层汇总复核、交付包、
  Chronos-2 回归。脚本 `stage2e_selection_significance.py`、`stage2f_delivery_package.py`。
  - 筛选：全国 h1 B0 9.65%、h3—h12 N0 11.68/14.58/25.23；N2 仅 h3 接近、h6/h12 过冲不推荐；
    N1 与 B0 逐格相同、政策层未验证。省级 h1 A 12.72%、h3/h6 P1 13.75/16.69、h12 P0 26.07；
    A 的 h1 优势在去前 3 起点时翻转为 P1 11.10% 优于 A 11.98%，不能据此单独判优。
  - 显著性：B0−N0 h1 −2.44pp（p=0.17）；A−P1 h1 −1.16pp（p=0.62，起点不稳）；
    A−P1 h3/h6 分别 +2.25/+2.30pp；P1−P0 h12 +2.39pp（bootstrap 1.56~3.29）；
    B−A h12 −13.70pp（−15.69~−11.89）；Chronos2−P1 h1 −2.10pp（p=0.092）。n=12，功效低。
  - 分组：A vs P1 h1 东北 +4.40pp、东部 −2.26、中部 +0.14、西部 −1.43；A 不是全国一致改进。
  - 汇总复核：A 的省加总=全国 B0 是构造恒等，报告已改为「分配一致性 + 独立回测误差」两层，
    不再把 0 差当验证；A 锚定 B0，A−N2 +49,769 是 B0 与 N2 的模型差。
  - 交付包：`delivery_national_20261211.{csv,json}`、`delivery_province_20261211.{csv,json}`、
    `delivery_manifest_20261211.md`、`api_forecast_field_draft_20261211.md`；只定义字段，不改服务。
  - Chronos-2 回归：R1 67/67 OK；R2 权重/数据/生产 CSV/可用性哈希与基线一致；
    R3 重跑 `run_forecast.py`/`run_province.py` EXIT=0，三情景 CSV 逐字节一致，仅 meta `generated_at` 变化；
    R4 7860/8808 未运行，按保护规则未重启，标未验证；R5 代码级泄漏检查通过。
  产物：`outputs/model_selection_significance_20261211.{csv,json,md}`、
  `outputs/chronos2_regression_20261211.md` 及交付包四类文件。
  run_id：筛选/显著性 `bt-20261211-095752`、协调重跑 `bt-20261211-095431`、交付 `bt-20261211-100051`。
  未改生产代码、未改 Chronos-2 参数与服务接口、未提交 Git。
- 2026-12-11（接口闭环批次）：完成只读预测结果查询接口 v1。
  新增 `integrations/forecast_results_api.py`，在 `app.py` 的 `do_GET` 增加
  `/forecast/v1/` 与 `/api/forecast/v1/` 前缀分发；只读交付 CSV/回测 JSON，
  不重算预测、不写库、不改 Chronos-2 参数、不改已有接口契约。
  路由：`/forecast/v1/meta`、`/forecast/v1/national`、`/forecast/v1/province`
  （单省/31 省批量）；字段含预测月、层级、省份、能源类型、预测值、模型与版本、
  数据截止、实验编号、回测 WAPE/MAE/RMSE/Bias/窗口、风险与适用边界；
  错误码 400/404/409/422/503，缺失不返回 200 空值。
  验证：`tests/test_forecast_results_api.py` 契约测试 10/10 OK；
  `temp/20261211-forecast-v1-api/verify_7861.py` 在 7861 起真实 `AgentDemoHandler`
  临时实例，10/10 请求通过后立即 shutdown，实测 7861 已关闭；7860/8808 未占用、未重启。
  产物：`outputs/api_forecast_verification_20261211.md`。
  未验证（启动前）：7860 仍旧进程，新路由需重启后才生效；接口无鉴权，继承内网边界。
  未提交 Git。
  同日补充：按用户授权启动 7860 并验证。启动前检查 7860 无监听、月报专用浏览器未运行；
  `start_agent.ps1 -NoOpen` 健康检查通过，但因执行会话回收子进程，改用 WMI `Win32_Process.Create`
  持久启动（未改预测逻辑），当前 PID 42136。接口 4/4 200（health、meta、national b0、province 广东），
  页面 `#forecast-engine` 已渲染且文本含「数据截止 2026-11」；
  证据 `outputs/api_live_7860_20261211.json`、`outputs/screenshots/forecast-engine-7860-20261211.jpg`。
  服务保持运行；7861 临时实例已关闭。
- 2026-12-11（多视界与鉴权批次）：交付扩展到 2026-12 起 h1/3/6/12。
  - 脚本 `stage2g_multihorizon_delivery.py`（复用 `rolling_backtest` 的 fit/predict/naive，不改模型参数）：
    全国 N0=去年同月（h1/3/6/12 → 2026-12/2027-02/2027-05/2027-11，锚值 2,328,503 / 1,149,328 /
    1,511,151 / 1,686,499）；B0/N1 递归（h1 2,248,364、h3 1,303,001、h6 1,719,145、h12 1,787,493，
    N1 因政策层无事件与 B0 相同）；N2 仅沿用既有 h1 2,198,595，h≥3 不生成。
    省级 P1 递归（h1—h12）、P0 去年同月、A=滚动 12 月份额×全国锚（h1 B0、h3—12 N0）；
    A 省加总 h1 = 2,248,364（与锚一致），东北三省与受限省推荐回退 P1/P0。
  - 每行新增 `generation_method`、`uncertainty`、`anchor_model`、`anchor_value`、`independent_P0_value`；
    原 h1 交付文件保留不动，新增 `delivery_*_multihorizon_20261211.{csv,json}`。
  - 接口：`horizon` 支持 1/3/6/12；`backtest.horizon` 与 `by_horizon` 对应；`recommendation` 按视界
    （B0 h1=b0 推荐、h≥3 转 shadow；N0 h≥3 推荐）；新增 IP 白名单鉴权 `check_access`，
    默认 loopback+RFC1918，`AUTH=off` 可关，`ALLOWED_IPS` 可覆盖，拒绝返回 403 `ip_not_allowed`。
  - 验证：契约测试 19/19；7860 重启（旧 42136 停止，WMI 持久启动，主进程 44728、服务 46464）后冒烟
    meta/national h1·h3·h12/province h1·h6·h12 全 200，N2 h3 显式 404；Chronos-2 复核 R1 67/67、
    R2 全一致、R3 EXIT=0 且三情景哈希不变、R4 覆盖 7860。
  - 未验证：非白名单来源的真实 403（仅单测覆盖）；8808 未运行。
  - Git 提交：`bff0909`（分支 `feature/user-insight-t0-t4`，只含 CHRONOS-016/017 任务线；
    `outputs/` 交付文件与运行时 meta/events 文件按规则不入库）。
- 2026-12-11（h12 核查 + 页面接入）：
  - h12 核查：全国 N0 h12=1,686,499 与 2026-11 实际相同，是 `predict_naive` 的
    `values[origin+k-12]` 在 h12 时取到截止月的定义性结果（目标月 2027-11），
    非兜底、非索引错位；h1/h3/h6 分别对应 2025-12/2026-02/2026-05 实际，四行索引无重复。
    证据脚本 `temp/20261211-forecast-v1-api/verify_n0_h12.py`，结论写入接口验证文档第 8 节。
    未重新生成交付（无缺陷，避免无意义 run_id 漂移）。
  - 页面：`pages/forecast-engine.html` 新增 `#nf-multihorizon` 只读区块（不改既有区块/交互）；
    `assets/forecast-engine.js` 新增 `renderMultiHorizon()`，全国按推荐组合取 B0 h1 / N0 h3—12，
    省级展示 A（h1/3/6）与 P0（h12），列出预测月、视界、模型、数据截止、回测 WAPE、
    生成方式/不确定性、推荐/参考与受限标注；CSS 增加 shadow/受限徽章与说明行。
  - 验证：7861 临时实例 24/24（`verify_page_7861.py`）；契约+Chronos-2 共 86 项全过
    （接口 19 + Chronos-2 67）；7860 重启（主 9996 / 服务 41712）后接口冒烟与
    无头 Chromium 渲染 PASS（全国 4 行、省级 31 行、上海“受限 · 仅参考”），
    截图 `outputs/screenshots/forecast-engine-multihorizon-20261211.png`；
    R2 九项哈希不变、R3 两链路 EXIT=0 且三情景哈希不变。
  - 验证方法说明：Browser Use 复用旧标签页同 hash 导航未重载文档，首轮看到旧页面；
    改用 `?v=...#forecast-engine` 后 Playwright 渲染通过，属方法问题。
- 2026-12-11（12/31 验收归档 + 口径收紧 + Harness 评估）：
  - 验收归档：`outputs/acceptance_1231_20261211.md`，按 V1.1 要求 16 项 + 任务验收条款
    映射为 24 项：完成 15、部分完成 3（口径冻结文档、政策层无事件、403 实测）、未完成 6
    （N3、TFT/TimesFM、影子运行、8808、省级字段字典、P2 增强）。
  - 口径收紧：N0 的 h≥3 在接口由 `recommended` 改为 `shadow`，风险说明与 applicability
    明写「季节朴素水平参照，非模型增益（h12 WAPE 25.23%）」；meta 增加 `combination_note`；
    页面 `#nf-mh-note`/`#nf-mh-limit` 同步；交付 manifest 的“推荐组合”改为“参考组合”。
    仅改展示口径与文案，未改预测计算、交付数值与生产数据。
  - Harness 评估：`outputs/harness_assessment_20261211.md`，只读方案文档后给出可落地项、
    重复项、最小新增组件（run_manifest / gates / regression）与五步实施顺序，未实施。
  - 测试：接口契约 19/19；7860 重启（主 38012 / 服务 18908，重启前确认月报浏览器未运行）后
    meta 返回 combination_note、N0 h3 `recommendation=shadow`，Playwright 渲染 PASS
    （h3 行标“参考 · shadow”，限制定性文案可见，全国 4 行 / 省级 31 行 / 上海受限）。
  - 未提交 Git：本轮页面/接口/测试改动与文档留在工作区，待授权后按任务线提交。
- 2026-12-11（T005 + 字段字典 + 8808/403/影子/TimesFM）：
  - T005 口径冻结：`outputs/freeze_spec_20261211.md`（数据源与 sha256、四类定义、PHEV 含增程、
    禁止跨 2022-03 拼接、视界/起点/回测窗口、受限省规则）。
  - 省级字段字典：CHRONOS-017 `outputs/province_field_dictionary_20261211.md`（CSV/接口字段、
    类型、空值、受限标记、推荐不一致与回退规则）；017 T003 已勾选。
  - 8808：按 `scripts/restart_7860.ps1` 口径启动，`/health` ok，`/province/forecast`（广东 phev h12）
    返回点值与 P10-P90，`/province/availability` 返回 cells；保持运行（监听 PID 5024）。
  - 403 实测：沙箱把 loopback 源地址归一为 127.0.0.1，换地址无效；用临时 7861 实例
    仅设 `ALLOWED_IPS=10.255.255.0/24` 实测 HTTP 403 `ip_not_allowed`，临时进程已回收，
    7860 默认配置未改。
  - 影子并行（2026-12）：生产 2,053,654 vs 推荐 B0 2,248,364（+194,710，+9.48%）、
    P1 1,842,258（−211,396，−10.29%）；`outputs/shadow_compare_20261211.{json,md}`；
    只观察方向，不改生产、不改页面默认展示。
  - TimesFM：transformers 5.21.0 + torch 2.14.1 随机权重前向通过（[2,32] → mean[2,8]，0.017 s），
    无本地预训练权重，精度未验证；TFT 未动。
  - 验收归档更新：完成 19 / 部分 3 / 未完成 2；`outputs/runtime_checks_20261211.md` 记录运行态证据。
- 2026-12-11（Harness 最小件落地）：
  - 新增 `harness/run_manifest.py`：从既有交付/回测 JSON 生成 manifest（run_id、git/head commit、
    模型版本/特征/参数哈希、config_sha256、训练/测试区间与回测窗口、逐视界指标、
    产物路径 + sha256 + 字节数、环境版本）；默认落
    `share-files/tasks/<task>/outputs/run_manifest_<run_id>.json`。
  - 新增 `harness/gates.py`：G1 截止一致、G2 指标齐全、G3 A 加总=全国锚、G4 产物区分度、
    G5 口径冻结可追溯（文档 token + 数据 sha 前缀）、G6 受限省标记、G7 产物哈希唯一；
    退出码 0/1/2，`--tasks-dir` 可校验副本。
  - 新增 `harness/regression.py`：R2 十项哈希基线 + R1 接口契约 19 项 + R4 页面 HTTP 冒烟
    + 8808 health；报告落 `outputs/regression/`（git 忽略）；服务未运行记 skip。
  - 回填验证：016/017 manifest 均生成（7/6 个产物、20/14 个特征、config_sha 各不同）；
    gates 全 7 项 PASS；构造坏样例（省级交付 `data_cutoff` 改 2026-10）后 G1 FAIL、退出码 1；
    regression 4/4 PASS（哈希 10 项、契约 19/19、页面标记、8808 health）。
  - 说明：`harness/README.md` 记录输入、输出、退出码与典型用法；未改预测逻辑与生产链路，未装新依赖。
- 2026-12-11（TimesFM 真实权重）：
  - 网络：huggingface.co 直连超时；hf-mirror.com 可用但 Windows 证书吊销检查离线（curl 需 `-k`）。
  - 2.5-200m（925MB）下载后键布局不兼容（google-research 命名，333 参数 0 命中），判为随机初始化弃用；
    2.0-500m（1.995GB）813/813 键完全匹配。
  - 真实推理：全国 179 月输入，h1(2026-12)=2,253,044，加载 1.53 s、前向 0.138 s；
    vs 季节朴素 2,328,503 −3.24%，vs B0 2,248,364 +0.21%；单点、未滚动回测，不作精度结论。
  - 产物：`outputs/timesfm_real_20261211.md`、`outputs/timesfm_real_20261211.json`；
    脚本 `temp/20261211-timesfm/run_timesfm_real.py`；权重在 `temp/20261211-timesfm/weights20/`（未入库）。
  - 验收：A09 完成，新增 A25（TFT）未完成；总数 25 项 = 完成 20 / 部分 2 / 未完成 3。
- 2026-12-11（TimesFM 同窗回测）：
  - 协议与 `rolling_backtest.py` 一致：12 起点 2024-12~2025-11、h1/3/6/12、数据截止 2026-11；零样本、不微调；
    direct=单次前向取第 k 步，rec=逐步递归（与 B0 对齐）。
  - 结果（WAPE%）：direct 8.33/10.79/15.72/20.44；rec 8.33/11.60/14.88/16.97；
    N0 12.10/11.68/14.58/25.23；B0 9.65/13.49/16.48/25.53。池化 WAPE rec 12.72%（N0 15.48、B0 15.84），
    Bias rec +4.2%（N0 +8.46、B0 +10.28）。h1/h3/h12 优于 N0 与 B0，h6 略逊 N0（14.88 vs 14.58）。
  - 结论：**留作 shadow 候选，不进推荐组合**（单窗、零样本、单变量、无显著性检验；长视界 Bias 仍 +16.97%）。
  - 耗时：加载 1.43 s；direct 前向合计 1.65 s（12 次）；rec 合计 16.18 s（144 次）；脚本 20.5 s（CPU）。
  - 产物：`outputs/backtest_national_timesfm_20261211.{json,md}`、`_detail.csv`、`run_manifest_bt-timesfm-*.json`；
    脚本 `experiments/2026-12-national-multifactor/backtests/stage3a_timesfm_backtest.py`。
  - 门禁：gates 7/7 PASS；regression 4/4 PASS（R1 19、R2 10 项哈希、R4 页面、8808 health）。
- 2026-12-12（N2 政策实装回测）：
  - 特征：省×月 + 全国×月；事件 1,184→去重 1,167（17 组）、苏州→江苏 2 条、available_at=发布日；
    金额多档文本取最大档归一为元（1,094 条多档），类型按名称正则分 5 类+其他。
  - 全国特征 12 维：pol_new、pol_active、pol_provinces、pol_with_subsidy、pol_subsidy_max_wan、
    pol_subsidy_sum_wan、tradein/coupon/tax/purchase/nev、pol_national_events；B0 基线 14 维 + 政策 12 维。
  - 结果（WAPE%）：N2 9.83/11.38/18.02/24.71（池化 15.54），N1 9.65/13.49/16.48/25.53（15.84），
    N0 12.10/11.68/14.58/25.23（15.48）；N2−N1 池化 −0.30pp，bootstrap CI [−1.19, +0.71]、DM p=0.86；
    h3 −2.11pp（CI 不含 0，DM p=0.49）、h6 +1.54pp 劣化、h12 −0.82pp（DM 不可执行）；政策特征重要度 1.4%。
  - 结论：**不带来可主张增益，不进推荐组合**，保留为解释变量/影子监控；n=12 功效不足，不作“无效”定论。
  - 产物：`outputs/backtest_national_N2_policy_20261212.{json,md}`、`_detail.csv`、
    `policy_features_{national,province}_month_20261212.csv`、`policy_events_clean_20261212.csv`、
    `policy_cleaning_log_20261212.json`、`run_manifest_bt-n2-policy-*.json`；
    脚本 `stage3d_build_policy_features.py`、`stage3e_policy_n2_backtest.py`。
  - 门禁：gates 7/7 PASS；regression 4/4 PASS。
- 2026-12-11（TimesFM 显著性与省层）：
  - 显著性：DM（HLN 修正）逐视界仅 h1/h3/h6 可执行，p 0.55~0.99 均不显著；h12 因 n=12、h=12
    使 HLN=0，**判定不可执行**，只报 bootstrap CI；池化按起点聚合后 rec vs N0 −2.76pp
    CI [−5.14,−0.12] p=0.56，rec vs B0 −3.12pp CI [−6.94,+0.42] p=0.64。n=12 功效不足。
  - 省层（direct，31 省×12 起点）：池化 overall WAPE 16.82%（P1 17.73、P0 17.64），h1 12.61、
    h3 13.19、h6 17.05、h12 26.12；可用 27 省中 16 更好、3 更差（北京/浙江/海南）、8 居中；
    受限 4 省单列（西藏/宁夏/青海 更低、上海更差，仅参考）。
  - 结论：**仍只作 shadow，不进推荐组合**；省层无足以改变去留的例外（省层样本仅 36~47 月上下文）。
  - 耗时：省层加载 1.51 s、372 次前向 52.0 s、脚本 74.7 s（CPU）。
  - 产物：`outputs/significance_timesfm_20261211.{json,md}`；
    `CHRONOS-017/outputs/backtest_province_timesfm_20261211.{json,md}`、`_detail.csv`、
    `run_manifest_bt-timesfm-prov-*.json`；脚本 `stage3b_timesfm_significance.py`、
    `stage3c_timesfm_province.py`。
  - 门禁/回归：gates 7/7 PASS；regression 4/4 PASS。
- 2026-12-11（修正轮：七项核对与重跑，只读）：
  - 触发：上一版 CO2/政策结论存在事实错误与判据问题；本轮按要求逐项核对，沿用 CHRONOS-016/017 目录与
    `rolling_backtest.py` 同窗协议（12 起点 2024-12~2025-11、h1/3/6/12），只读数据、不写库、不改生产链路与
    Chronos-2 生产参数。
  - Item1 Chronos-2 协变量：本机安装包实测支持 past-only/known-future（含分类，须 numpy str），
    `cross_learning` 为顶层参数，上下文 8192、预测上限 1024；协变量是 input dict 键而非顶层参数；
    生产 `models/m3_chronos.py` 仍为 `(1,1,history)` 单变量、5 条序列独立，未用协变量。
    产物 `outputs/corr_item1_chronos_covariate_20261211.{json,md}`（含 raw_probe 签名/源码行号/生产调用原文）；
    脚本 `stage4a_chronos_covariate_probe.py`。
  - Item2 政策事件窗：全国 21 个事件（购置税 7、以旧换新 7、新能源补贴 7）；购置税 +16.75pp（同向 85.7%，
    p=0.266），以旧换新 −4.30pp（p=0.380）；省级 onset 604 个（2023 135/2024 166/2025 160/2026 143），
    P1 6/6 窗：以旧换新 −4.31pp（p=0.034）、地方购车补贴 −1.42pp（p=0.161）、消费券 −2.47pp（p=0.120）。
    P0 事件窗受 2022 疫情低基数污染，−40pp 级结果不作证据。
    产物 `corr_item2_policy_event_study_20261211.*`；脚本 `stage4b_policy_event_study.py`。
  - Item3 显著性：全国 h1 N2 9.83 vs N1 9.65（+0.18pp），DM p=0.924，MDD 1.63pp，4/6 窗胜率 44.4%/57.1%；
    省级 h1 A 12.72 vs P1 13.88（−1.16pp），origin-level DM p=0.880，h3/h6 反而 +2.25/+2.30pp；
    0.18pp/1.16pp 均未达显著，只能写方向性。
    产物 `corr_item3_dm_windows_20261211.*`；脚本 `stage4c_dm_rolling_windows.py`。
  - Item4 油价分层：训练起点统一 2022-01；h1 total lag6 8.21（B0 8.75）、ice lag3 11.42（14.13）、
    phev lag3 10.52（11.17）、hev lag3 13.95（15.49）、bev 同期 8.27（8.70）；同期版对 total/ice 有害
    （+2.73/+2.15pp）；DM 全部不显著（ice lag3 p=0.370）。
    产物 `corr_item4_oil_lag_stratified_20261211.*`；脚本 `stage4d_oil_lag_stratified.py`。
  - Item5 基线：h1 P0 14.44、P1 13.88、池化 LGBM 13.94（vs P1 p=0.989）、C2_indep 11.75、
    C2_cross 10.80（vs P1 p=0.563）；池化未解决样本不足，Chronos cross 方向性最好但不显著；
    Chronos 为 direct 多步、P1 为递归，h≥3 协议有差异。详见 017。
  - Item6 数据缺口：购置税 17 条、国家以旧换新 7 条可回溯；31 省 p92 月均价 2021-01~2026-11 无缺失；
    NDRC 调价 224 条（169 条 verified）；2023 前省级地方补贴 0 条，是唯一真实缺口。
    判定不挂全局阻塞。产物 `corr_item6_data_gap_verify_20261211.*`；脚本 `stage4f_data_gap_verify.py`。
  - Item7 MinT：全样本省合计 h1 A 12.42 最优（P1 14.05、MinT_OLS 13.49、WLS 13.58）；底层 h1 A 17.28
    优于 MinT（19.79/19.71）；高 NEV 分化 10 省 A 16.38 vs WLS 14.10（−2.28pp），低分化省 A 10.11 最优；
    A/MinT 省加总=全国调和值（残差 0），MinT 全国锚调整 OLS +1.64%/WLS +2.04%。
    结论：按省分化程度选择调和方式，不全局切换。详见 017。
  - 汇总 `outputs/correction_round_summary_20261211.md`；运行清单 `outputs/correction_round_manifest_20261211.json`
    （7 脚本 + 19 产物哈希 + 数据哈希 + git HEAD + 环境）；gates 7/7 PASS；未改生产代码/参数/接口，未提交 Git。
  复现命令：`python -B experiments/2026-12-national-multifactor/backtests/stage4a_* .. stage4g_*`。

- 2026-12-11（Item8：Chronos-2 cross-learning + 政策/油价协变量组合，只读）：
  - 组合：31 省同 batch（cross_learning=True），6 协变量（购置税/以旧换新/地方补贴哑变量+强度、
    油价 3/6 月滞后 MA）；政策按起点前已发布信息构造，已公告未来生效进入 known-future。
  - h1 WAPE：total C2_cov 11.39 vs C2_cross 11.79 / A 12.72 / P1 13.88；ice 14.80 vs 14.81/17.52/17.78；
    nev 13.97 vs 14.31/14.88/16.02。total 全视界优于 A/P1，相对 C2_cross 改善
    0.40/0.48/0.42/1.05pp（h1/3/6/12），但 DM 均不显著（vs A p=0.84/0.58/0.34，h12 不可执行）。
  - 分层：ice h1/h3/h6 比 C2_cross 改善 0.01/0.55/0.50pp，h12 反而 +0.89pp；nev h1/h3 改善
    0.34/0.52pp，h6 恶化 0.42pp，h3/h6 差于 A/P1，触发停止准则（≥2 视界未同时优于 A/P1 且 DM 不显著）。
  - 判定：total 层为 shadow 候选，不替代 A 交付层；生产链路与 Chronos-2 生产参数未动、未写库。
    产物 `outputs/corr_item8_combo_20261211.{json,md,_detail.csv}`；脚本 `stage5a_chronos_covariate_combo.py`。

- 2026-12-11（Item9：C2_cov total 24 起点功效检验，只读）：
  - 起点扩至 2023-12~2025-11（24 个，目标月截至 2026-11），协变量/模型与 Item8 完全一致。
  - WAPE：C2_cov 12.45/13.80/14.81/18.87；C2_cross 12.83/14.62/15.20/19.19；
    A 11.63/13.46/14.99/19.20；P1 16.38/15.79/16.61/20.90；N0_prov 14.56/13.42/15.24/19.12。
  - DM vs A p=0.924/0.966/0.981/0.951，vs P1 0.584/0.729/0.729/0.673，vs C2_cross 0.528/0.505/0.635/0.673；
    起点胜率 vs A 54/38/46/54%，4/6 窗胜率 43-79%；vs C2_cross 6 窗胜率 94.7/94.7/73.7/63.2%。
  - 冲突：late12 复现 Item8（C2_cov 11.39 vs A 12.72）；early12 A 10.55 vs C2_cov 13.51，
    因 Chronos 早期上下文仅 24~35 月、A 只需 12 月份额。
  - 判定：无显著领先且 A 在 h1/h3 更优 → 归档，不再扩展 C2_cov 线；生产链路/参数未动、未写库。
    产物 `outputs/corr_item9_cov_power24_20261211.{json,md,_detail.csv}`；脚本 `stage5b_cov_power_24origins.py`。

- 2026-12-11（V1.1 通宵轮，文件后缀 20261214；按用户 2026-12-14 Agent Inbox 六项 + 两项补充）：
  - 计划：`PLAN_20261214.md`（六项 + TFT/终价补充，含验收判据、依赖、产物、阻塞处理；顺序调整为 1→2→3→5→6→4）。
  - 政策历史（Item1）：2023 年前省级补贴本地记录 0，判定不可重建（policy_record/policy_events 均自 2023-01 起，
    公开入口评估见 `policy_data_feasibility_20261211.md`）；2023—2026 省×月活动面板 1,457 格
    （31 省×47 月，新增 618 格、存续 1,204 格）落 `policy_features_province_month_active_20261214.csv`；
    事件窗重跑两口径：以旧换新 6/6 窗 available_at −4.31pp（39 事件，p=0.034）、
    policy_start_date −5.87pp（38 事件，p=0.0025）；3/3 窗 −6.44/−8.27pp；地方购车补贴 −1.42/−2.04pp。
    产物 `policy_history_reconstruct_20261214.{json,md,_detail.csv}`；脚本 `stage6a_policy_history_reconstruct.py`。
  - 影子周期化（Item2）：`stage6b_shadow_cycle.py`，固定 schema v1 + `shadow_index.csv`；
    2026-12 复跑与 v1 一致：生产 2,053,654 / B0 2,248,364（+9.48%）/ P1 1,842,258（−10.29%）；
    脚本可指定任意月/视界；**未接定时任务**（待授权）。
  - 省级 P2（Item3，产物归 017）：31 省×四类可行性 + 季节朴素最小基线；可用 9 燃油/4 纯电/13 插混/8 混动，
    34 格 2026-12 预测；四类之和=省总量、预测之和=总量预测差均 0。详见 017。
  - 页面/API 口径（Item5）：修正 API 中过时的「政策层无可用事件」表述（政策已可识别、N1 未重跑）；
    页面注明 A 为分配层、非精度升级；7861 临时实例 Playwright 6/6 PASS，接口契约 24/24；
    截图 `outputs/screenshots/page_sync_20261214.png`；证据 `outputs/page_api_sync_20261214.md`；7860 未重启。
  - 阻塞（Item6）：`outputs/blockers_20261214.md`——TFT（146 SSH 不可达/无私钥，出同窗方案与解锁条件）、
    N3 终端价（同 1 导入日批量入库，2026-07 前每月≤370 行，完整月仅 5 个）、2023 前省级补贴（外部台账）。
  - 补充：终端价归因脚本 `stage6d_terminal_price_provenance.py`，
    产物 `terminal_price_coverage_20261214.{json,md}`：99.27% 行来自 2026-07 及以后；
    imported_at 仅 1 个导入日（2026-12-11），月份差异来自抓取覆盖演进；最早连续规模起点 2026-07。
  - 验收：`acceptance_1231_20261214.md` 27 项 = 完成 25 / 阻塞 2（A08 N3、A25 TFT）。
  - 测试：4 个新脚本 py_compile PASS；工件断言 PASS（pre-2023=0、面板 1,457、−4.31/−5.87、一致性 0）；
    gates 7/7、manifest 待本轮收口后重跑。
  - 未改生产链路、未写库、未改 Chronos-2 参数、未重启 7860/8808；提交 42321f3（20 文件，仅任务线，未 push）。

- 2026-12-11（队列 A：TFT on 146，skill 经堡垒机 GateShell，probe/身份核验通过）：
  - 环境：conda `tft`（Python 3.11.18，torch 2.6.0+cu124，pf 1.2.0），V100-32G，训练/推理全在 146；
    数据 2022-01~2026-11（全国 59 月、31 省×59 月，四类合计与省总量逐格差 0），本机仅回传结果与统计。
  - 协议：12 起点 2024-12~2025-11，encoder 12，直接多步 1~12，30 epoch，seed 42；
    协变量=日历+已公告全国购置税/以旧换新，未用省级补贴（避免未来信息）。
  - WAPE%（h1/3/6/12）：全国 TFT 11.94/10.50/13.55/21.03 vs B0 9.65/13.49/16.48/25.53、
    N0 12.10/11.68/14.58/25.23；省级 TFT 11.04/13.25/16.54/24.86 vs A 12.72/16.00/18.99/26.45、
    P1 13.88/13.75/16.69/28.45、N0_prov 12.10/11.68/14.58/25.23。
  - DM（逐起点绝对误差差，n=12）：省级 vs A p=0.88/0.75/0.64、vs P1 p=0.62/0.94/0.97；
    全国 vs B0 p=0.71/0.71/0.63；h12 HLN<=0 不可执行。逐起点胜率：省 vs A 75/67/67/58%，vs P1 67/58/58/58%。
  - 判定：无显著领先；全国 h1 不及 B0，省级 h1 方向最优但胜率不稳 → 不替换交付层，仅影子候选。
    训练总耗时约 7 分钟（12+12 个模型）。
  - 产物 `outputs/tft_compare_20261214.{md,json}`、`outputs/tft_protocol_20261214_predictions.csv`、
    `outputs/tft_protocol_20261214_meta.json`（含数据/预测 SHA256）；本机脚本 `stage6e_tft_compare.py`；
    146 侧 `src/tft_protocol_20261214.py`。只读数据、未写库、未改生产链路。

- 2026-12-11（队列 B：城市→省字典 + 车系名归一，产物后缀 20261214；只读、不入库）：
  - 城市→省：政策库 `policy_lib_region` 只有省/全国两级（无市级），首版仅命中 2/330，弃用；
    改用 cpca 0.5.5 行政区划快照（`CHRONOS-016/data/adcodes_cpca_0.5.5.csv`，temp 离线安装，
    字典本身可独立复用）。规则：city_exact > city_prefix > county_prefix > province_exact >
    province_prefix，后缀剥离一次即停；同层多省=歧义不落字典。结果：**330/330 城、123,818/123,818 行
    （2026-07~11 79,933/79,933）全部命中**；方法分布 city_prefix 322、county_prefix 6、city_exact 2。
    特殊判定：`海南 → 青海海南藏族自治州`（该城市 186 行，与果洛/玉树等州量级一致），已在 JSON rules 标注。
    产物 `outputs/city_province_dict_20261214.csv`、`city_province_match_20261214.{json,md}`；
    脚本 `stage6f_city_province_dict.py`。
  - 车系名归一：terminal `series` → xl16888 `车型`。规则 NFKC+去空格+大写，剥离
    4S店/最高/最低/(进口)/(国产) 等噪声，优先级 exact > exact_clean > model_prefix（最长唯一）>
    model_prefix_reverse（唯一，标近似）；新能源词冲突不自动匹配。结果（2026-07~11）：
    车系 3,594 个命中 768（21.37%），**行数 35,655/79,933（44.61%）**；全表 4,614 个命中 857（18.57%），
    行数 62,287/123,818（50.31%）。未命中主要是皮卡/微卡/商用车（乐福 2,530、金刚炮 800、
    长安星卡 613、宝典 356 等），xl 零售表不含该类销量权重。
    产物 `outputs/series_model_norm_20261214.{csv,json,md}`；脚本 `stage6g_series_model_norm.py`。
  - 车系映射含四类口径：纯电动→bev；插电混动/增程式→phev_incl_erev；燃油车(推断)→ice；
    混动(油电/插电未细分)→hev_or_phev（不计入四类）。
  - 测试：py_compile 3/3 PASS；字典 330 行、省名去后缀与 `province_monthly_five_class.csv` 一致；
    产物 SHA256 互不相同。未写库、未改生产、未接外部服务器（cpca 仅从 PyPI 离线安装到 temp）。

- 2026-12-11（队列 C：全国×月×四类加权成交价与优惠率原型；只读、不入库）：
  - 口径：终端行为城市级，汇总全国；先按 (月, xl车型) 求均价/优惠率，再按该月销量加权；
    并列行级未加权与车型级未加权；优惠率=discount_wan/guide_price_wan（仅 discount 非空行）。
  - 覆盖：2026-07 23 城/5,597 行/匹配 49.33%；08 32 城/19,818/53.45%；09 39 城/30,456/42.99%；
    10 25 城/18,057/44.41%；11 28 城/6,005/25.40%。终端城市覆盖不是全国普查（48 城）。
  - 关键结果（加权指导价，万元）：燃油 23.24/19.80/22.10/25.30；纯电 12.87/15.52/13.76/13.72；
    插混含增程 46.67/29.49/33.57/21.98（对应 07/08/09/10）。加权优惠率燃油约 20.4%→19.6%→
    20.3%（07—10），纯电 13.1%→6.7%，插混 5.8%→3.5%。**2026-11 无销量权重（xl 截止 2026-10），
    加权值 NA，只给未加权**，不与 7—10 月直接比较。
  - hev 无法从 xl「混动(油电/插电未细分)」拆出，四类中 hev 缺失，混动单列不计入；已在产物标注。
  - 产物 `outputs/national_energy_price_20261214.{csv,json,md}`；脚本
    `stage6h_national_weighted_price.py`。测试：20 行、5 个月、11 月全部 no_weight，断言 PASS。

- 2026-12-11（队列 F：影子运行周期化；只出方案，未改定时任务）：
  - 复用 `stage6b_shadow_cycle.py`（schema v1 + `shadow_index.csv`），新增 2027-02 h3 运行；
    连跑两次数值一致、索引按 month+horizon 替换（仍 2 行），幂等验证通过。
  - 2027-02 h3：生产全国 1,459,182 / B0 1,303,001（−10.70%）；省级生产 1,459,182 /
    A 1,149,327（−21.23%）/ P1 1,383,111（−5.21%）。
  - 方案 `outputs/shadow_cycle_schedule_plan_20261214.md`：Windows 计划任务命令、4 个标准
    目标月（2026-12/2027-02/2027-05/2027-11）、退出码与重试、stale 判定、回滚、授权清单。
  - **未创建/修改任何计划任务或生产配置**（待用户授权）；只读数据、未写库。

- 2026-12-11（队列 G：接口与页面增补；非生产只读）：
  - 接口 `integrations/forecast_results_api.py` 新增：
    `GET /forecast/v1/province/energy`（124 格：31 省×四类，tier=可用 34/受限 82/不可用 8，
    仅可用格给 2026-12 点值，`production=false`）；
    `GET /forecast/v1/shadow`（TFT shadow_only、MinT_WLS shadow_only_h3_h6、RULE_mix rejected +
    2 条影子索引）；`/forecast/v1/meta` 增加 `extra_capabilities` 与 `CHRONOS-017-P2`。
  - 页面 `pages/forecast-engine.html` 多视界区块新增两个折叠区；`assets/forecast-engine.js`
    新增 `renderExtraCandidates()` 渲染能源四类表与影子候选/索引表，并在说明中标注非生产、
    不替换默认模型。受限省仍按交付 tier（27 可用/4 受限）显示，能源格按各自 tier 标注，两者不混用。
  - 契约测试 `tests/test_forecast_results_api.py` 新增 4 项（meta 扩展、能源四类全量/筛选、
    shadow），**23/23 PASS**；`node --check assets/forecast-engine.js` PASS。
  - 隔离实例 7861 验证（未动 7860/8808）：HTTP 200；meta extra 两项为 true；
    `province/energy?energy=bev` 31 格；shadow 3 候选+2 索引。浏览器渲染 PASS：多视界区显示
    「数据截止 2026-11」，能源四类（燃油 9/纯电 4/插混 13/混动 8 省表）与 TFT/MinT 表均渲染，
    无「暂不可用」。验证后已停止 7861 进程。

- 2026-12-11（队列 I：政策面板整理为可复用特征产物；只读、不入库）：
  - 输入 `policy_features_province_month_active_20261214.csv`（1,457 格）+ 事件表 1,167 条；
    重算生效期 active 与面板 **1,457/1,457 格一致（差异 0）**，保留面板为权威计数。
  - 新增列：`active_events_effective`、`active_events_avail_gated`、`lookahead_gap`、
    `feature_available_at`、`provenance_events`、`count_match`、`available_at_rule`、`as_of`、
    `feature_version`。发现 **163 格（11.19%，200 个事件月）面板 active 含当月尚未发布的事件**；
    无前视建模应使用 `active_events_avail_gated` 或按 `feature_available_at ≤ 预测起点` 过滤。
  - 产物 `outputs/policy_features_province_month_v2_20261214.csv`、
    `policy_events_feature_v2_20261214.csv`（含 available_ym/active_from/to）、
    `policy_feature_dictionary_20261214.json`、`policy_feature_pack_20261214.md`；
    脚本 `stage6k_policy_feature_pack.py`。
  - 测试：1,457 行×31 省、事件 1,167 条、对账 1,457/1,457，断言 PASS；未写库、未改生产。

- 2026-12-12（授权放行：7860 重启、影子计划任务、政策前视复验；只读）：
  - 7860 重启（重启前确认月报专用 Chrome profile 无进程）：`/forecast/v1/meta`、
    `/forecast/v1/province/energy?energy=bev`、`/forecast/v1/shadow` 均 200；页面多视界、
    能源四类、影子候选三处渲染 PASS。
  - 计划任务 `\FORECAST_ShadowCycle`：每月 2 日 09:00，包装脚本 `scripts/run_shadow_cycle.ps1`
    （按已出方案固定 2026-12/h1）；手动触发 Last Result=0，`shadow_index.csv` 仍 2 行（幂等），
    下次执行 2027-01-02 09:00。
  - 前视复验（stage6l）：全国政策特征本就按发布月生成，复算最大差 1.5e-11；N2 重跑池化
    −0.30pp、p=0.8595，逐条预测最大差 4.7e-10。事件窗以旧换新 6/6：available_at −4.31
    （p=0.034）、policy_start_date −5.87（p=0.0025）、active_avail_gated **−4.02（p=0.047）**；
    3/3 为 −6.44/−8.27/−6.06。方向与 5% 显著性未变；−5.87 属生效月口径、含前视，撤下为主结论。
  - 产物 `policy_lookahead_recheck_20261212.{json,md}`、`policy_event_onsets_compare_20261212.csv`、
    `policy_n2_gated_recheck_20261212_detail.csv`、
    `policy_features_national_month_avail_gated_20261212.csv`；验收 v3 更新为完成 33/待授权 0/阻塞 1。

- 2026-12-13（N4 落地：上险车型权重物化 + 变体归并 + 加权价格重算；只读生产、未改 retail_monthly）：
  - 输入：`share-files/月度报告用上险数据国产+进口2012-2026.5-发送版(1).xlsx`（311,991 行）
    与 `...2026.6-2026.11-月报版-全量含进口.csv`（14,750 行），18 列同结构，**无省/市/款型**。
  - 物化（stage6i）：`data/insurance_model_energy_monthly_202201_202611.csv`，65,250 行 /
    59 月（2022-01~2026-11）/ 1,668 车型；粒度 `(月, 车型, 五类能源, 进口国产) → 销量`。
    2012-2021 共 204,159 行按硬性规则不进生产，只记 meta。校验：全国月度合计 vs
    `retail_monthly.csv` MAPE **0.0009%**（阈值 0.01%），月最大差 196 辆。
  - 归并（stage6j）：整名→去噪（4S店/最高/最低等）→剥离插混/增程/纯电/HEV 后缀回基名→品牌前后缀，
    显式后缀决定能源类，同 `(月,车型,类)` 权重只计一次。逐月覆盖（乘用车口径）57.5→57.5、
    52.0→52.7、49.7→50.8、48.1→49.8、31.6→32.6（%）**提升 0.8~1.7pp**；全样本覆盖
    42.0%（非乘用车 14,914 行无上险权重，按 trim 关键字剔除并单独计数）。
    能源冲突（同旧定义：终端 energy_est=新能源但取类为燃油）**4.71%→1.63%**；
    新定义（后缀类在当月无销量）0.74%，均 ≤5%。
  - N4 重算：`outputs/n4_insurance_weight_20261213.{csv,json,md}`，2026-07~11 × 四类加权
    指导价/成交价/优惠率，**2026-11 首次有权重**（旧 xl 截止 2026-10）。同车型对照中位权重比
    0.95~1.00、相关 0.87~0.96；剔除 >10 倍离群后价差 +2.32/−0.08/+0.01/−3.61%。
    旧口径 2026-10 的 −8.49% 未原样复现：根因是同车型被多个终端车系各赋一次全量销量
    （途岳/途岳4S店）与 AMG/M 衍生车系在 xl 中带全系销量（奔驰GLC AMG 64 vs 7,696），
    属旧权重缺陷而非插混命名；按车型去重后全量对照 +0.95%。
  - 省级：上险两文件无省字段，省级车型权重缺维，写成数据需求
    `outputs/province_sales_data_requirement_20261213.md`（规格/验收/降级路径），不硬做。
  - 回测可用性：**2024-2025 仍不可回测**——终端表该期仅 366 行/6 个不连续月/8 城/15 车系，
    有销量权重也不足以支撑滚动回测；仅可用于 2026-07 起的截面描述与影子监控。
  - 未改生产代码/接口、未重启 7860/8808、未改 `retail_monthly.csv`。






