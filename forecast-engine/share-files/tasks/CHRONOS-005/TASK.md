# CHRONOS-005：分省×动力数据接入与回测（阶段 0/2）

状态：T001 已完成（2026-11-17）；T002/T003 部分完成（2026-11-18，七字段 2024-01~2026-10 已接入并替换原来源）；T004–T006 未开始。
建立：2026-11-17，对应 `market-forecast-status-and-next-steps.md` 卡点 1（分省×动力完全缺失）、5（无独立增程）、8（上险明细时效落后）。
前置：CHRONOS-004 的 T001（source 过滤）与 T006（口径标签）；业务按七列（年、月、省份、新能源类型、进口国产、车型系别、数量）提供文件。
允许写入：`forecast-engine/data/`（新派生 CSV + meta）、`scripts/validate_province_powertrain_file.py`、`ingest/ingest_province.py`（兼容扩展）、`eval/backtest_province_powertrain.py`、`integrations/` 分省预测与回测路由、分省回测页签、`tests/`。
禁止：改 market.db 表结构；改源文件；用静态份额反推省×动力并冒充实测；无数据时编造序列。

## 现状依据

- `province_monthly_real.csv` 共 5,487 行（177 月 × 31 省），只有 `bev/phev/hev/ice` 四列、无 total；能做省总量拆分，不能做省×动力预测。
- 全国四动力与上险文件 173 个月逐月一致，总差 1,088 辆全部为燃料电池；若七列文件同源，分省×动力加总应能对上全国四类。
- 现有 `eval/backtest_province.py`：最近 6 月、h=1，份额法 7.27% vs 省级 naive 29.39%，样本不足，不能外推。
- 上险明细（311,991 行、2012-01~2026-05）无省份、无独立增程，只能作全国车型级结构底稿，不能替代七列文件。

## 步骤

| 编号 | 依赖 | 工作 | 验收 |
|---|---|---|---|
| T001 | 无 | 七列验收脚本：字段齐全、2012-01~最新无缺月、31 省、四动力、分省×动力加总=全国（剔除燃料电池，容差 0）、进口国产/车型系别枚举、重复行、缺失组合按零规则；无真实文件时用合成 fixture 跑单测，页面/CLI 明确空态 | 脚本输出 JSON 报告；fixture 单测通过；缺字段/缺月/加总不符各有明确失败样例 |
| T002 | T001 + 业务文件 | 派生 `province_powertrain_monthly.csv`（`ym,province,bev,phev,hev,ice`）+ meta（source/source_url/sha256/data_cutoff/tolerance）；ingest 扩展动力维度，不改 market.db 表 | 行数 = 月数×31×4（零值行显式写入不省略）；meta 校验通过；指纹与源文件一致 |
| T003 | T002 | 一致性校验：四动力合计 vs `province_monthly_real.csv` 逐省逐月差=0；分省加总 vs `retail_monthly.csv` 全国逐月差=0（剔除燃料电池） | 校验报告 0 差异；不一致处列出省/月/差值 |
| T004 | T002、CHRONOS-004 T003 | 分省×动力回测 `eval/backtest_province_powertrain.py`：12 起点 × h1–6；基准为省级季节 naive 与“份额法×全国动力预测”；指标 MAPE/WAPE/有效样本，按 31 省×4 动力与大中小省分层 | 回测产物 JSON+md；12×6 全覆盖；每省每动力给出 n/WAPE；不自动选模型 |
| T005 | T004 | 页面接入：分省回测页签增加动力选择器（31 省 × 4 动力），显示 data_status 与样本数；无派生数据时明确空态“缺七列数据” | 隔离端口 headless 验收出数；空态文案可见；零 4xx/5xx |
| T006 | T002 | 月度滚动：新月份文件到达后的校验→派生→重算→留档流程，不覆盖旧版本 | 用两份不同截止文件各跑一遍，旧版本可追溯；页面显示数据截止月 |

## 验收标准

- T001 可独立验收；T002 起需业务文件，未到位前不得用模拟或静态份额冒充。
- 分省×动力加总与全国四类逐月差=0 是准入硬条件，不满足不进入 T004。
- 所有输出标 `real`（数据为真实来源；模型精度仍待业务验收）。

## 阻塞

- 业务七列文件未到：T002–T006 等；T001 不等。

## 执行记录

- 2026-11-17 T001 完成：新增 `scripts/validate_province_powertrain_file.py`（只读验收，输出 JSON；退出码 0 通过 / 2 不通过 / 3 缺文件；缺文件时明确 `missing_input`，不派生、不回测）与 `tests/test_province_powertrain_validation.py` 9 项（合成 fixture 覆盖完整网格、缺列、缺月、加总不符、重复行、未知进口国产、CLI 三种退出码）。
- 校验口径：月份自 2012-01 至数据截止月连续；31 省；四动力枚举；分省×动力逐月加总与 `retail_monthly.csv` 完全一致（容差 0）；燃料电池行单独计数、不参与加总；进口国产仅 国产/进口；缺失组合按零规则显式补零。
- 验证命令：`python -m unittest tests.test_province_powertrain_validation`，9 项通过。
- 2026-11-18 业务批准把基准截止月推到 2026-10，并接入同一工作簿第二个「七字段」sheet（2024-01~2026-10，54,989 行；31 省 × 5 动力，含进口国产与车型系别）。`read_workbook` 支持双 sheet：七字段按 年月×省份×动力 求和后覆盖五字段同月，分段不重复计数。
- 派生口径：2012-01~2023-12 保留原全国/分省序列（不截断历史）；2024-01~2026-10 用七字段聚合替换。`retail_monthly.csv` 178 行，`province_monthly_real.csv` 5,518 行（178 月 × 31 省）。
- 验收：分段运行 `python scripts/validate_province_powertrain_file.py --input <七字段导出> --start-ym 2024-01` 全项 pass，退出码 0；默认全历史口径仅 `months`/`national_totals` 因 2012-01~2023-12 不在七字段文件内失败（退出码 2），属预期历史缺月。分省加总与全国逐月差 0（容差 0）。
- 引擎：截止月 2026-10，预测窗口 2026-11~2027-10；`DATA_STATUS_REAL` 由 `real_unvalidated` 改为 `real`。
- 未完成：T002 原定独立长表 `province_powertrain_monthly.csv`（现由 `province_monthly_real.csv` 四动力列承担）、T004–T006。
