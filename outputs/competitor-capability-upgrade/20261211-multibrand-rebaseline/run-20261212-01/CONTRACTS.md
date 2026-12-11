# S1 数据契约（CONTRACTS）

> 位置：`outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/run-20261212-01/CONTRACTS.md`
> 上游：`../../REQUIREMENTS.md` §6.1（14 单元）、§6.2（降级字段字典）、§6.3（三条硬规则）；`EXECUTION-PLAN.md` S1 / T1.1
> 冻结口径：2026-12-12。本文件**不重新定义需求**，只把 14 个单元落到“谁实现、样例里跑到哪一步、取不到时写哪个标识”。
> 标注原则：`离线样例` 列只写本 run 产物里**实际能查到**的状态；未执行的写“未接”，不写“已完成”。

## 1. 单元契约表

| # | 单元 | 输入字段 | 来源系统（实现位置） | 必填/可选 | 取不到时行为 | 输出标识 | 离线样例（run-20261212-01）现状 |
|---|---|---|---|---|---|---|---|
| 1 | 车型/款型映射 | model_name, series_name, brand_name, trim, series_id, min_price, updated_at | `utils/vehicle_model_mapping.py`、`miit.autohome_newcar_specs` | 必填 | 不猜；该车不进品牌级聚合与横向比较 | `matched=false`、`how=unmatched`、`conflicts[]` | **未接**：矩阵 `models[].name/trim` 已冻结进 fixtures，映射脚本不在离线链路（0 DB） |
| 2 | MIIT 参数查询 | car_id / pz_name 关键词（续航、电池、整备质量、长宽高、轴距、雷达、仪表、语音、悬架） | `miit.ods_pz_detail_info`、`miit.ods_pz_base_info`、`miit.autohome_newcar_specs`；离线由 fixtures 快照替代 | 必填（P0 产品维度） | 降级为 `na`，不中断；记录已尝试层 | `status=na`、`source_tier=missing`、`missing_reason`、`source_attempts[]` | **已接**：158 格中 `na` 30 格、`missing` 30 格、`missing_reason` 30 格；`source_attempts` 18 处 |
| 3 | 销量查询 | 车型名/series_id、month | `external_data.xl16888_model_sales_monthly`（`retail_inferred`）；矩阵 `sales_comparability` | 可选（背景） | 不阻断 Q1–Q4；标样本小/口径断点 | `single_source`、`source_tier=P1`、`first_month`、`sample_small` | **已接（快照）**：月销量 4 格 `single_source/P1`；`sales_comparability.status=aligned`、`month=2026-10` |
| 4 | 价格-懂车帝 | 车型名、`buyprice`、`raw_json->buy_car_info.price`、购车时间、城市、配置 | `public.dongchedi_koubei` | 必填（Q3） | 该列空；写 n=0；不中断 | `price_basis=dongchedi_owner_price`；注“非发票核验” | **已接（回执）**：`price-receipts.json` 银河TT n=132/中位 14.00、A06 n=156/12.99、N7 n=37/14.00；Ray7 n=0（回执 `R-PRICE-DCD-8757-…-0rows`） |
| 5 | 价格-汽车之家 | 车型名、`buyprice`、购车时间、城市、配置 | `public.autohome_koubei` | 可选（交叉验证） | 空列，不中断 | `price_basis=user_submitted_price` | **已接（回执）**：银河TT n=171/14.99、A06 n=200/13.19、N7 n=200/13.99；Ray7 n=0 |
| 6 | 价格-16888 编辑行情 | 车系、款型、月份、城市、`deal_price_wan`、`guide_price_wan`、`discount_wan`、`discount_desc`、`qc_flag` | `vectordb.public.terminal_price_4d_landing`（146，loader 只读） | 可选（出量/区间） | 空列 + 标不可比；不中断 | `price_basis=editor_market_price`、`confidence=C`、`p0_eligible=false` | **已接（回执）**：A06 n=150/14.04、N7 n=183/13.49；银河TT n=0（`…-0rows`）；矩阵内 `p0_eligible` 32 处、`confidence` 34 处 |
| 7 | 价格-政策监测/权益台账 | 报价/优惠事件、活动文本、as_of | `policy_monitor.website/wechat_vehicle_discount_events`、`price_activity_ledger` | 可选 | 只保留活动文本；不中断 | `confidence=C`；不进数值分位数 | **已接（回执）**：`editor_market_policy` Ray7 n=9、TT n=11、A06 n=2、N7 n=1；矩阵「价格权益」4 格 `single_source/P2` |
| 8 | Web 精读/搜索（P2） | 车型+维度关键词、目标 URL/正文 | `tools/search_layer.py`（agent_reach→tavily→searxng→firecrawl→deepseek） | 仅当 P0/P1 未命中且该维度进 MVP | 单格 3 次上限即停；降级 P2；不中断 | `source_tier=P2`、`downgraded=true`、`downgrade_reason`、`source_attempts[]` | **未接**：本 run 0 联网（`run-log.txt`：`db_calls=0 net_calls=0`）；`downgraded` 14 处来自快照内既有降级格 |
| 9 | 品牌级聚合 | 车系值、n、价格带 | 矩阵（纯函数，不取证） | 必填（Q2 摘要） | n<3 只给区间，不给单点 | `n`、`p25/p50/p75`、`sample_insufficient` | **未接**：离线链路用“同维其余车型中位”做单点对比，未产出品牌级 n/p25/p75 |
| 10 | 矩阵组装 | cells、evidence、dimensions、models、trim_selection | `utils/benchmark_matrix_writer.py`、`utils/benchmark_contract.py` | 必填 | schema/字段缺失 → 组装失败（**中断**） | `contract_version`；等级由台账派生 | **部分接**：本 run 用冻结矩阵，未重新组装；`validate_matrix` 已执行并返回 0 项问题 |
| 11 | 报告生成 | 矩阵、结论、回执 | `utils/report_parts.py::assemble_parts`、`scripts/build_delivery_report.py` | 必填 | 七段不齐/结论无回执/占位符 → **中断交付** | `report_passed`、`report_problems[]`、`conclusions_checked` | **已接**：`REPORT.md`/`REPORT.html` 已生成；`stage-validation.json` 的 `report_passed=true`、`report_problems=[]` |
| 12 | validate 门禁 | `benchmark-matrix.json` + `REPORT.md` | `utils/benchmark_validation.py::validate_matrix`、`utils/benchmark_report_harness.py::evaluate_report_draft` | 必填 | 任一失败 → `SystemExit`，**中断** | `stage-validation.json` | **已接**：`matrix_issues=[]`、`report_passed=true`；附加 `judgment_gates` 2 条（仅在 `--assert-milestone` 输出为补充信息，不参与判定） |
| 13 | HTML 同源渲染 | 同一报告/矩阵 | `utils/same_source_report.py::compare_rendered_with_figures` | 必填 | 不生成 HTML；禁止手改；交付不完整 | manifest 记 matrix/report/html 三个 SHA256 | **已接**：`md-html-number-diff.json` `passed=true`，`md_total=html_total=2791`，两侧差集为空 |
| 14 | 决策建议 | 归因标签、证据 | 矩阵（规则 + 人工复核） | 必填（Q4） | 证据不足则该条不写，标“证据不足”；不中断 | 每条带 receipt + 置信度 + 生效前提 | **已接（判定层）**：`judgments.json` 64 条判定、`lead-matrix.json` 15 条领先/落后可追到回执 |

补充硬规则（不得在业务代码另设）：单格库内/知识库/联网各 1 次、重试 2 次（`utils/benchmark_cell_state.py`，`DEFAULT_MAX_CALLS=3`、`DEFAULT_MAX_RETRIES=2`）；格等级只能由台账派生（`utils/benchmark_contract.py`）；价格三列源内统计、跨源只并列（`utils/price_normalization.py`）。

## 2. 降级字段字典（本 run 实际出现次数）

统计对象：`run-20261212-01/benchmark-matrix.json`（158 格 / 1,175 条证据）与 `price-receipts.json`。

| 字段/标记 | 本 run 实际值 | 出现位置 | 不得怎么用 |
|---|---|---|---|
| `status=na` | 30 格 | 矩阵 cells | 不得当 0 或“无此配置” |
| `missing_reason` | 30 格（键出现 186 次，含嵌套） | 矩阵 cells | 不得用自由文本替代枚举 |
| `source_tier=missing` | 30 格 | 矩阵 cells | 不得当 P2 参与领先判定 |
| `source_attempts[]` | 18 处 | 矩阵 cells | 缺证明的降级不接受 |
| `downgraded` | 14 处 | 矩阵 cells | 不得写成 P0/P1、不得支撑强结论 |
| `p0_eligible=false` | 32 处 | 价格块（editor 列） | 不得充指导价/发票价 |
| `confidence=C` | 34 处 | 价格块（权益台账/编辑行情） | 不进数值分位数 |
| `price_basis` | 52 处 | 价格块 | 不得跨列合并中位 |
| `estimate=true` | 4 处 | 价格块 | 不得并入成交价 |
| `unclassified` / `skipped` | 4 / 57 处 | 价格块 | 不计样本、不当未分类 |
| `sales_comparability.status=aligned` | `month=2026-10` | 矩阵顶层 | 不得跨月比 |

## 3. 维度去重契约（T1.2）

产物：`dimension-map.json`（每次离线运行由 `scripts/run_benchmark_offline.py` 重算，源头是 `utils/benchmark_dimension_map.py`）。

- **32 个维度名 → 28 个唯一 id**（上限 28），4 个合并组，每组写合并理由（`groups[].basis`）：

| 唯一 id | 合并的维度名 | 合并理由（摘要） |
|---|---|---|
| `CLTC纯电续航` | CLTC纯电续航、CLTC续航 | 同一 CLTC 工况续航；「CLTC续航」3 格为 `na`、日产N7 615km 与「CLTC纯电续航」同值，旧写法重复维 |
| `百公里电耗` | 百公里电耗、电耗 | 同一 CLTC 工况电耗；「电耗」4 格全为 `na`，旧写法遗留空维 |
| `悬架形式` | 悬架形式、后悬架 | 样例中逐车取值完全相同（五连杆/五连杆/五连杆/多连杆），前悬架另立一维不并入 |
| `车机系统` | 车机系统、智能座舱 | 同为座舱软件维度，「智能座舱」4 格全为 `na`；座舱芯片（硬件）另立一维不并入 |

- **同维同车多格收敛**：158 格 → 111 格，丢弃 47 格。取舍顺序 = `confirmed` > 有值 > 等级高 > 写法干净（无 `●`/换行）> 稳定排序。丢弃明细按唯一 id 记在 `dimension-map.json` 的 `cells.dropped_by_dimension`，**数值冲突 0 条**（`cells.conflicts=[]`）。
- **边界**：矩阵快照的维度名不改写（矩阵是冻结输入）；去重只发生在判定层与展示层；`utils/benchmark_contract.py::DIMENSION_ALIASES` 仍然只服务校验器的规则维度识别，两者不互相覆盖。
- **消费者**：`scripts/build_judgment_table.py`（判定表按唯一 id 聚合，替换原先手写的两行别名）、`scripts/run_benchmark_offline.py`（C6 契约门禁）。

## 4. P0 锚点（T1.3）

产物：`fixtures/known-good.json`（由 `scripts/build_s1_contracts.py` 生成，**冻结不随运行重算**）。

- 60 条锚点、15 个维度：车长/车宽/车高/轴距、电池能量、整备质量、激光雷达/毫米波雷达/摄像头数量、仪表屏、语音、悬架形式、CLTC纯电续航、百公里电耗、座舱芯片；每条带 `canonical`、`model`、`value`、`unit`、`status`、`source_tier`、`receipt_id`、`as_of`，只取 `confirmed` 格。
- 用途：S3 换真源后用它检测值漂移（`EXECUTION-PLAN` T3.1“`known-good.json` 值零变化，变化需逐条说明”）。
- 已接线：`scripts/run_benchmark_offline.py` 的 C6 逐条比对锚点与（去重后的）矩阵，漂移即退出码非 0；第二跑池子未生成锚点时在 `actual.note` 写明“只做维度去重断言”，不静默放行。

## 5. 本契约未覆盖 / 待接线（如实列出）

1. 单元 1（车型映射）、8（Web 精读）、9（品牌级聚合）在样例阶段**未执行**，原因分别是：需要 DB 映射表、需要联网分层检索、离线链路用池内中位替代品牌 n/p25/p75。三者都不是“已完成”。
2. 单元 10（矩阵组装）本 run 只跑了校验 `validate_matrix`，未重新组装矩阵：矩阵由上游 DB 链路冻结成 fixtures。
3. `judgment_gates` 仍有 2 条（结论[2]、结论[3] 的数字未逐格落到回执），本次不作为里程碑判定项，S3 换真源时一并处理。
