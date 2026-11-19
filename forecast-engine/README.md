# 乘用车销量预测引擎（MVP）

中国乘用车市场预测引擎：指标库 + 事件库 + L1/L2/L3 三层预测 + 回测框架 + Agent 工具层。

> **迁移/交接/集成到智能体系统：先读 [MIGRATION.md](MIGRATION.md)**（含系统设计洞见、
> 评测结果、迁移验收命令、新笔记本踩坑备忘、战略智能体集成契约）。

## 快速开始

```bash
cd forecast-engine
python data/make_sample_data.py      # 生成示例数据（结构真实，数值为模拟占位）
python ingest/ingest.py              # 建库入库 + 校验
python eval/backtest.py              # 滚动起点回测（M1基线 vs M2 LightGBM分位数）
python run_forecast.py               # 端到端：预测2026-10~2027-12，三情景输出
python run_province.py               # 分省下钻（需先运行 run_forecast.py）
python agent/tools.py demo           # 模拟网页智能体的4个工具调用
```

## 架构（对应七周路线的 W1-W4）

- data/retail_monthly.csv —— 原始数据（当前为模拟占位，替换乘联会真实数据即可）
- data/events.csv —— 事件库（购置税/以旧换新/L3国标/周期/油价，三情景系数）
- db/market.db —— SQLite：indicators / events / metric_dict / forecast_runs
- ingest/ingest.py —— W1：入库+口径校验（动力加总=总量恒等式）
- features/build_features.py —— W3：特征工厂（滞后/滚动/春节/日历）
- models/m1_baseline.py —— W2：季节naive基线
- models/m2_lgbm_quantile.py —— W3：LightGBM分位数（P10/P50/P90）
- eval/backtest.py —— W2：滚动起点回测（MAPE + 区间覆盖率）
- reconcile/reconcile.py —— W5-lite：分量对账到总量（middle-out）
- events/adjust.py —— W4：L2事件修正引擎（机械聚合，可审计）
- run_forecast.py —— 端到端预测入口
- run_province.py —— 分省下钻（份额法，31省×动力，加总恒等于全国）
- agent/tools.py —— 暴露给网页智能体的4个工具
- api/main.py —— FastAPI服务（可选）

## 数据口径（锁死）

- 指标：`retail`（乘联会零售口径），单位：辆
- 动力：`bev`(纯电) / `phev`(插混含增程) / `hev`(普混) / `ice`(燃油) / `total`
- 恒等式：bev + phev + hev + ice = total（入库时强校验）
- point-in-time：每行带 collected_at 时间戳与来源，禁止回填修订值

## 当前数据状态（重要）

`data/retail_monthly.csv` 默认由 `data/make_sample_data.py` 生成模拟占位数据（趋势/季节/政策
冲击结构按真实市场特征构造）。切换真实数据：

```bash
python data/build_retail_from_workbook.py   # 31省份合计×四类动力 -> 全国月度零售，2012-01 起
```

该脚本读取 `share-files/月度销量-省份.xlsx`，口径为零售，数据状态为「真实数据待验收」，
仍需业务验收后才能对外引用。**替换数据后无需改任何模型代码。**

## 验收标准（对齐方案）

- 全国月度总量回测 MAPE ≤ 10%（M2，h=1..6）—— 模拟占位数据下 6.65%（真实数据结论见已知问题 5，两者不可比）
- P10-P90 区间覆盖率 80% ± 10 —— 模拟占位数据下 86.1%（conformal带宽校准）
- 动力份额和 = 100%（对账保证）—— 恒等式入库+对账双重保证 ✅
- 每个预测可解释：数据截止日 / 模型版本 / 事件修正链 —— explain工具 ✅

## 已知问题 / 下一步

1. **年度区间偏宽**：annual P10/P90 目前=月度区间直接加总（完全相关假设），
   后续改为相关性折中（sum 与 sqrt-sum 之间）；
2. **真实数据替换（已完成，2026-11-18 起含七字段明细）**：`data/retail_monthly.csv` 为
   `share-files/月度销量-省份.xlsx` 31 省×四类动力合计的真实零售（2012-01~2026-10，178 月）；
   2012-01~2023-12 沿用原全国序列，2024-01 起由第二个「七字段」sheet 按省×动力聚合替换，
   由 `data/build_retail_from_workbook.py` 生成；来源与状态写
   `data/retail_monthly.meta.json`（`PROVINCE_WORKBOOK_V1`、`real`），`ingest.py` 据此标注。
   分省入库 `ingest/ingest_province.py` 优先读 `data/province_monthly_real.csv`
   （由 `data/build_province_from_workbook.py` 同口径展开，31 省 × 178 月），
   分省加总与全国逐月一致（容差 0），meta 缺失时才回退模拟占位 `province_monthly.csv`；
3. **W5-W7 待做**：Chronos-2 基础模型进集成 / 分省维度（份额法）/
   数据采集 Agent 定时任务 / 自动月度回测记分卡；
4. 事件系数（events.csv）目前来自调研假设，正式使用前应由分析师评审并补 evidence_url；
5. **真实数据回测结论（2026-11-16，引擎 M1/M2，12 起点 × h=1..6）**：
   总量 MAPE 为 M1 季节基线 **17.09%**、M2 分位数模型 **18.46%**，
   M2 未优于 M1（纯电 19.94% vs 14.48%、插混 33.49% vs 23.54%、
   普混 15.35% vs 17.18%、燃油 31.83% vs 33.91%）；M2 总量 P10–P90 覆盖率 98.6%。
   **验收标准里的 6.65% 与 86.1% 均来自模拟占位数据，与真实数据不可比，不得对外引用。**
   模型选择策略与年度区间口径均待业务确认，页面只并列展示、不自动选优。

## 分省维度（V2，已交付）

```bash
python data/make_province_sample.py   # 分省模拟数据（31省，占位；真实数据存在时不使用）
python data/build_province_from_workbook.py  # 分省真实数据（31省×四类动力，2012-01 起）
python ingest/ingest_province.py      # 分省入库（校验：分省加总=全国）
python eval/backtest_province.py      # 份额法回测
python run_province.py                # 2027分省预测（三情景）
```

- **方法**：省份份额（滚动12月均值×阻尼趋势）× 全国预测 —— 精度路由，
  把总量层精度传导到每个省，分省加总恒等于全国；
- **回测**（真实数据待验收，最近 6 个月，h=1）：全省平均 MAPE **7.27%** vs
  省级季节基线 29.39%；大省 4.06%、中部 7.65%、小省 8.97%（广东 3.94%）。
  样本仅 6 个月，且分省数据尚未通过业务验收，不得单独对外引用；
- 输出：`outputs/province_forecast_{base,bull,bear}.csv`
- 动力结构（**默认开启**）：分省×动力路由（燃油全份额、纯电/常规混动全绝对、
  插混 h≤6 份额 h=12 绝对；窗口默认 58 个月，燃油@h12 与小省@h12 用 24 个月），
  并生成 `outputs/province_forecast_{scenario}.meta.json` 记录模型/窗口/数据月数
  （`model_version=routing-v1`，便于追溯是路由版还是旧版产出）；
  回退：显式设 `FORECAST_PROVINCE_ROUTING=0`（或 false/off/no），回到静态结构近 12 月均值，
  不生成 meta，CSV 与接入前逐字节一致。增程因分省库无独立序列未接线（含在插混内）。

## 真实数据采集结论（2026-10-26 调研）

- **公开可采**：月度零售总量、NEV零售、常规燃油零售、渗透率（乘联会月报，
  各媒体转载）→ 已存 `data/cpca_real_anchors.csv`（含来源）；
- **公开不可采**：BEV/PHEV零售拆分、HEV零售（仅批发口径有拆分）→ 完整5序列
  需乘联会会员数据或人工逐月整理月报PDF；
- 真实锚点显示2026年市场比模拟假设更严峻（YTD -21%、9月渗透率67.1%），
  替换真实数据后预测结论会显著下修，代码无需改动。

## Chronos-2 集成状态（W5）

**已完成（2026-10-26）**。用户终端安装 chronos-forecasting 1.5.3（绕开Codex沙箱），
模型权重经 hf-mirror.com 下载，本地缓存离线推理。

- chronos-forecasting **1.5.3 不含 Chronos2Pipeline 类**（Chronos-2 需更新版本），
  当前自动降级使用 **amazon/chronos-bolt-base**（Apache-2.0，同族前代最强）；
  后续 `pip install -U chronos-forecasting` 后无需改代码自动切换 chronos-2；
- **回测对比**（模拟数据，12 origins × h=1..6）：

| 序列 | M1季节naive | M2 LightGBM | M3 Chronos-Bolt | M2+M3集成 |
|---|---|---|---|---|
| total | 5.07% | 6.65% | 7.21% | 6.75% |
| bev | 5.10% | 6.84% | 9.83% | 7.73% |
| phev | 8.80% | 7.71% | 9.77% | **6.61%** |
| ice | 15.03% | 11.16% | **5.98%** | 8.27% |

- **结论**：M3 零样本在急速下滑的 ice 序列上全场最优（5.98%），集成在 phev 上
  最优，无单一模型全面领先 —— 印证"集成+多样性"论断；
- `run_forecast.py` 中 `USE_M3_ENSEMBLE` 开关控制是否进集成（当前默认关闭，
  待真实数据回测后再定权重；原则：只在优于 M2 时进入）。
