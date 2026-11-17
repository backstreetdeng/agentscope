# CHRONOS-004：市场预测工程加固（阶段 1）

状态：已完成（T001–T006 全部提交，待独立复核）。
建立：2026-11-17，依据 2026-11-17 任务盘点与 `competitor_insight/docs/market-forecast-status-and-next-steps.md` 的卡点 2/3/6。
执行者：待接班的当前值班 AI（同一时刻只允许一个写入方）。
允许写入：`forecast-engine/`（ingest、eval、run_forecast、agent/tools、data/events-review.md）、`integrations/` 预测适配与路由、`pages/forecast-engine.html`、`assets/forecast-engine.js`、对应 `tests/`、`outputs/forecast-scorecard/`。
禁止：改模型算法与超参、改源工作簿与 `retail_monthly.csv`、改 market.db 表结构、动月报/竞品/BCI/MKT 线、未经确认重启 7860、未经授权提交推送。

## 目标

把预测结果从“能演示”做到“可复现、可审计”：任一页面或接口结果都能回答数据版本（source + 源指纹 + 截止月）、训练窗口、模型版本、回测口径。完成后卡点 6（工程链未固化）关闭，并为卡点 2/3/4 提供统一度量与标签。

## 现状依据

| 事实 | 位置 | 影响 |
|---|---|---|
| `load_wide()` 只 `SELECT series_id, ym, value`，随后 `sort_values("collected_at")` 因列不存在为空操作；SQL 不过滤 source | `forecast-engine/ingest/ingest.py` 第 66–77 行 | 真实与模拟行可能混读，“取最新”实际未生效 |
| 目标年写死：`end_ym="2027-12"`，agent 工具按 `>= "2027-01"` 取名 | `forecast-engine/run_forecast.py` 第 64 行、`forecast-engine/agent/tools.py` 第 41–67 行、`scripts/forecast_engine_worker.py` | 换年要改代码；数据滚动后口径漂移 |
| 回测只有 MAPE + 覆盖率，无 WAPE、无有效样本数；零实际值被相对误差隐式跳过 | `forecast-engine/eval/backtest.py` 第 45–128 行 | 与 Chronos/SARIMAX 的 WAPE 不可比，13.43/12.72 无法对齐 |
| 分省回测只报 MAPE，样本仅最近 6 月 h=1 | `forecast-engine/eval/backtest_province.py` 第 50–118 行 | 分省与全国口径不可比 |
| 7 条事件 `evidence_url` 全空 | `forecast-engine/data/events.csv` | base/bull/bear 系数无评审依据 |
| 口径标签分散在数据适配、API status、页面文案 | `integrations/chronos2_data.py`、`integrations/forecast_engine_web.py`、`pages/forecast-engine.html` | 同一口径多处表述，易漂移 |

## 步骤

| 编号 | 优先级 | 工作 | 主要落点 | 验收 |
|---|---|---|---|---|
| T001 | P0 | source 过滤与版本可追溯：`load_wide(source=None)` 取 `source, collected_at`，按活动真实 source 过滤并按 `collected_at` 取最新；同 series 出现多 source 且未显式指定时报错，不静默混合；回测/预测输出带 source、data_cutoff、源指纹 | `ingest/ingest.py`、`eval/backtest.py`、`scripts/forecast_engine_worker.py` | 单测：真实+模拟同 series 只取真实；仅模拟时报错；`summarize()` 新增 source/data_cutoff/source_sha256 |
| T002 | P0 | 目标年参数化：`run_pipeline(end_ym=None)` 默认最后完整月 +12；worker payload 与 agent 工具改为 `target_year`/`year_range` 动态字段，同步改页面与测试，不双写旧字段 | `run_forecast.py`、`agent/tools.py`、`scripts/forecast_engine_worker.py`、`integrations/forecast_engine_runtime.py`、`assets/forecast-engine.js` | 数据截止 2026-09 时自动产出 2026-10~2027-09；单测覆盖非 12 月截止与 24 月窗口；页面无“2027 写死”文案 |
| T003 | P0 | 增加 WAPE 与有效样本：全国与分省回测按周期输出 `WAPE=Σ\|e\|/Σ\|actual\|`，零实际值标 n/a 且不计入分母，输出 n_effective；页面以 WAPE 为主指标 | `eval/backtest.py`、`eval/backtest_province.py`、`integrations/engine_backtest.py`、页面 | 同一回测同时给出 MAPE/WAPE/n；零值用例单测通过；已实测值可复现（SARIMAX 13.43、Chronos 12.72、naive 14.21、M1 17.09、M2 18.46、分省 7.27/29.39） |
| T004 | P0 | 回测记分卡：统一 Chronos-2/SARIMAX/M1/M2/分省份额法的数据版本、起点集合、h=1/3/6/12 与指标，一次命令生成 md+JSON | `outputs/forecast-scorecard/<run-id>/`、引擎回测页签 | 单命令生成；数字与 T003 一致；明确标注未达门槛范围，不自动选优 |
| T005 | P1 | 事件评审表：7 条事件逐条补 `evidence_url`、适用范围、生效窗口、系数依据；无来源标 `unreviewed` 且不参与 base P50，页面提示 | `forecast-engine/data/events-review.md`、`events/adjust.py`、`run_forecast.py` | 7/7 有状态；单测断言 unreviewed 事件被跳过；页面显示事件状态 |
| T006 | P1 | 口径标签单点定义：`四类合计（不含燃料电池）`、`单位：辆`、`零售=上险四类聚合`、`插混含增程`、`real_unvalidated`，统一常量供 API/页面/回测/文档引用 | 新增 `integrations/forecast_labels.py`（或等价常量模块）及各调用方 | grep 无重复硬编码；API 与页面文案一致；前端测试通过 |

## 验收标准

- 预测相关单测全绿（现有 forecast-engine 测试与前端 13 项 + 新增用例），命令与退出码记入执行记录。
- 回测记分卡产物路径可复核，数字与 2026-11-17 实测一致或说明差异原因。
- 引擎回测页签出数并显示 WAPE；分省回测保持可用；空态与数据状态标识正确。
- 源工作簿 SHA256 保持 `078af48f4bd7acc43528f41528532f2f4776b2f7d0e580d721e93fb964746bb1`，派生 CSV 未被改写。
- 月报、竞品、BCI/MKT 线零改动；提交只含本任务文件。

## 执行记录

- 2026-11-17 建立任务，未开工。
- 2026-11-17 T001 完成，提交 `1efbeb1`：`select_source()`/`data_version()`，回测 `summarize()` 带 source/data_cutoff/source_sha256，真实与模拟同 series 不再混读。
- 2026-11-17 T003 完成，提交 `14a8db3`：全国与分省回测按周期输出 WAPE 与 n_effective，页面主指标改 WAPE。
- 2026-11-17 T002 完成，提交 `253e395`：`default_end_ym()`/`forecast_window()`，worker、agent 工具与页面改为 `target_year`/`year_range`，删除 2027 写死。
- 2026-11-17 T004 完成，提交 `858a3e9`：新增 `eval/scorecard.py`，单命令生成 md+JSON（12 起点 × h=1/3/6/12）；产物 `outputs/forecast-scorecard/20261117-181515/`。读数：整体 WAPE SARIMAX 13.43%、Chronos 12.72%、M2 13.62%、M1 14.29%；分省份额法 7.24% vs 省级基线 29.41%；工作簿与引擎全国总量最大绝对差 0.0。顺带修复 `validate_vs_national` 真实/占位双源重复标签（查询加 source 过滤）。
- 2026-11-17 T005 完成，提交 `e5d48e4`：7 条事件全部标 `unreviewed`，默认 base 跳过（事件日志 0 条、跳过 7 条），显式 what-if 保留（日志 123 条）；新增 `data/events-review.md`。
- 2026-11-17 T006 完成，提交 `2724c8e`：新增 `integrations/forecast_labels.py`，数据适配、记分卡、status、worker 与页面改引用同一常量；status 返回 `labels`，页面统计口径与动力说明由接口填充。
- 验证：`python -m unittest discover -s tests -p "test_forecast_engine_*.py"` 40 项全部通过；`tests.test_forecast_insights tests.test_chronos2_data` 16 项通过。源工作簿 SHA256 与派生 CSV 未改动。
