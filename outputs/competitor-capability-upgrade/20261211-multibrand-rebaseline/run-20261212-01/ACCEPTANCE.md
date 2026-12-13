# S0 · 合格线冻结（ACCEPTANCE）

> 日期：2026-12-12　｜　状态：已冻结，可判定
> 上游：[EXECUTION-PLAN.md](../EXECUTION-PLAN.md) §2 S0、[AUTOINSIGHT-TEARDOWN.md](../AUTOINSIGHT-TEARDOWN.md) §1
> 机读版：`thresholds.json`（同目录）；计数器：`scripts/count_delivery_lines.py`（只读，本轮新增）
> 边界：本轮**不修改** `utils/evidence_contract.py`、`utils/benchmark_validation.py`、`utils/benchmark_stage_cli.py`（另一会话在改），门禁接线留到 T5.2。

## 1. 三条硬线

| 线 | 目标值 | 达到即合格 | 低于即不合格 |
|---|---|---|---|
| J 判断条数 | **19** | 计数 ≥19 且每条经 §2 七要素校验为“合格判断” | <19，或“带了判定词但缺要素”的行只能计入 `near`，不得计入 J |
| S 来源条数 | **48** | 证据索引中字段齐全的条目 ≥48 | <48；索引行数够但字段不齐不算 |
| F 图表张数 | **5** | 独立图表块 ≥5，且每图一判断、图题含口径与单位 | <5，或图无数据源回执 |

辅助线（不单独判生死，但报告必须披露）：非空白字符 ≥**30,000**（成品 37,336 的 80%）。

**一句话口径（可被字面断言命中）**：本线冻结为 **19 条判断 / 48 条来源 / 5 张图**，辅助线 30,000 非空白字符，判定阈值 5%（`diff_threshold_pct`），成交样本 n<30 只给区间（`sales_min_n`）。

**这组数字怎么来的（避免误引）**：页面 A 实测为 **38 判断 / 89 来源 / 9 图 / 37,336 非空白字符**（拆解 §1）。19/48/5 是按“四车横向对标只有 4 个对象、单份交付不覆盖成品 8 个板块”折到的 **50%–56%**，即 19≈38×0.5、48≈89×0.54、5≈9×0.56。能力方案 §1 另有一组 24/60/6，那是“深度研报单板块”的线，与本组并存、适用对象不同，不要混用。

## 2. 一条“合格判断”必须带齐的七要素

判定单位：报告中的**一行**（表格数据行，或编号/项目符号结论行），同一行同时满足下列 7 项才算 1 条 J。

| # | 要素 | 可判定写法 | 缺失后果 |
|---|---|---|---|
| 1 | 对象 | 明确车型或车系（如“埃安 Ray7”） | 不计入 J |
| 2 | 维度 | 维度名可映射到 `dimension-map.json` 的唯一 id | 不计入 J |
| 3 | 基准 | 写出比较对象：竞品值、池内常规、同价位带水平（须出现“基准/对比/较/vs/同价位/池内/竞品”之一） | 计入 `near`，不计入 J |
| 4 | 判定词 | 只能是 领先 / 落后 / 持平 / 待核 四选一；**“可比/不可比”不算判定词**（那是可比性标签） | 该行不进 J 统计 |
| 5 | 幅度 | 数值 + 单位，或差值/区间（如“长 45mm”“低 6.4%”“12.99–14.99 万”） | 计入 `near` |
| 6 | 回执 ID | 能追到 `benchmark-matrix.json` 的 evidence 键（如 `DAG-EV-180`、`MIIT-PZ-79410-HUD`） | 计入 `near` |
| 7 | 时点 | 数据或采集月份（`YYYY-MM`） | 计入 `near` |

## 3. 一条“合格来源”必须带齐的字段

| # | 字段 | 可判定写法 | 缺失后果 |
|---|---|---|---|
| 1 | 来源类型 | 库表 / 接口 / 网页 / 文件 | 抽检不合格 |
| 2 | 来源标识 | `schema.table`、URL、或回执前缀 | 机器判定缺“标识” |
| 3 | 时点 | `YYYY-MM` 或“采集于 YYYY-MM-DD” | 机器判定缺“时点” |
| 4 | 口径 | 零售/批发/上险/自报/指导价/编辑行情/政策/公告/申报 之一 | 机器判定缺“口径” |
| 5 | 取值 | 该来源贡献的具体数值或区间 | 抽检不合格 |
| 6 | 回执或 URL | 与 §3 的 6 号要素对应 | 抽检不合格 |

机器门禁只判 2/3/4 三项（可正则化）；1/5/6 由 T5.2 人工抽检 5 条，抽检不合格按“低于线”处理。

## 4. 当前基线差距（四车样例，实测）

对象：`outputs/competitor-capability-upgrade/20261210-multibrand/l0-sample.md`（Ray7 / 银河TT / A06 / N7）。数据来自 `baseline-lines.json`，由计数器当场生成，非估算。

| 线 | 目标 | 当前合格数 | 差 | 当前近似数（有形式缺要素） | 差在哪（要素级） |
|---|---|---|---|---|---|
| J 判断 | 19 | **0** | **−19** | 10 行带“待核/领先/落后/持平”字样 | 无基准 9/10；无回执 8/10。根因：§6 只有“可比/待核/不可比”的**可比性标签**，没有“胜负 + 幅度” |
| S 来源 | 48 | **0** | **−48** | 索引表 17 行 | 无时点 17/17；无口径 17/17；无标识 4/17。索引条目只写“见矩阵 evidence / 源表”，无表名、无月份、无口径 |
| F 图表 | 5 | **0** | **−5** | 0 | 报告无任何图表块（`<figure>`/`![]` 均为 0），完全靠表格与文字 |
| 字数（辅助） | 30,000 | 5,328 非空白 | −24,672 | — | 1,620 汉字；是成品 37,336 的 14.3% |

读法：**这不是“差一点”，是三条线都没开始计数**——现有报告产出的是“可比性与证据索引”，不是“带胜负与幅度的判断”。所以 S2 的“样例全绿”只能证明链路通，不能证明达标；J/S/F 要到 S4 才会真正起量。

## 5. 判定方式（将来由什么命令判）

| 线 | 现在就能跑的命令 | 预期输入 | 判据（断言） | 接线时间 |
|---|---|---|---|---|
| J / S / F / 字数 | `..\Scripts\python.exe -B scripts\count_delivery_lines.py --report <报告.md> [--html <报告.html>] --json <run-id>\baseline-lines.json`（**已实现，只读**） | 报告 md；可选同源 html | 计数器输出 JSON，供下一行门禁断言 | 已可跑 |
| J / S / F 门禁 | `..\Scripts\python.exe -B scripts\check_delivery_lines.py --counts <run-id>\baseline-lines.json --thresholds <run-id>\thresholds.json`（**已实现，只读**） | 计数器 JSON + `thresholds.json` | 退出码 0 为合格；任一不足打印 `FAIL J/S/F: got < need` 并退出 1 | 已可跑（当前基线退出 1，预期） |
| 判断要素 1/2/6 | 复用现有 `validate_matrix`（逐格回执、维度口径） | `benchmark-matrix.json` | 回执 ID 必须能在矩阵 evidence 找到 | 不新增，沿用 |
| 判断要素 4 | 本文件 §2 词表 | 报告 md | 出现“可比/不可比”当判定词 → 不计 J | 已可跑（计数器） |
| 判断要素 7、来源 1/5/6 | 人工抽检 5 条 + `CONTRACTS.md` 字段表 | 报告 + 契约 | 抽检记录写入 `acceptance.md` | T5.2 |
| 汇总门禁 | `run-<id>/stage-validation.json` 新增 `delivery_lines` 字段 | 计数器 JSON | 三项全过才写 `report_passed=true` | T5.2（不改 utils 现有函数签名） |

**现阶段明确“待实现”的部分**：`stage-validation.json` 里的 `delivery_lines` 汇总字段尚未存在；计数器还没有接进 `_validate_stage`。这两处等 T5.2 与另一会话的改动合并后再接，避免本节与代码冲突。

## 6. 不合格的处置

低于任一硬线 → 该 run **不得标记交付**，按缺口类型走：

| 缺口 | 处置 | 禁止 |
|---|---|---|
| J 不够 | 补“胜负 + 幅度 + 回执”三件套；无数据支撑的维度只能出“待核”并计入 J（待核也是判定词） | 把“可比”改写成“领先”凑数 |
| S 不够 | 回矩阵补 evidence 时点与口径；索引条目不合并、不重复计数 | 用同一 URL 重复填 48 行 |
| F 不够 | 只在有判断的维度出图，一图一判断 | 为凑数画无结论装饰图 |

## 7. 本轮交付与复算方式

| 产物 | 路径 |
|---|---|
| 本文件 | `run-20261212-01/ACCEPTANCE.md` |
| 机读阈值 | `run-20261212-01/thresholds.json` |
| 基线计数 | `run-20261212-01/baseline-lines.json` |
| 计数器 | `scripts/count_delivery_lines.py` |
| 门禁 | `scripts/check_delivery_lines.py` |

复算（两条，第二条退出码 1 即证明门禁真的会拦）：

```powershell
..\Scripts\python.exe -B scripts\count_delivery_lines.py --report outputs\competitor-capability-upgrade\20261210-multibrand\l0-sample.md --json outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\baseline-lines.json
..\Scripts\python.exe -B scripts\check_delivery_lines.py --counts outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\baseline-lines.json --thresholds outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\thresholds.json
```

输出应与 §4 表一致（`qualified`：J=0、S=0、F=0；`index_rows=17`；`nonspace=5328`），门禁打印 `FAIL J: 0 < 19` / `FAIL S: 0 < 48` / `FAIL F: 0 < 5`。单测：`..\Scripts\python.exe -B -m unittest tests.test_count_delivery_lines`（4 条全过）。
