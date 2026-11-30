# 证据门重建与止损（2026-11-30 晚）

## 结论

- 57 条 11-30 自动回填的 `evidence_url` 已全部**降级为 T2、撤出模型**；三情景回到无差异（base/bull/bear 逐字节相同），这是正确状态。
- 止损后 `outputs/forecast_*.csv` 已恢复到事件调整前版本（旧文件在 `temp/backup/forecast_outputs_before_20261130/`），重算逐字节一致（`55155235…`），修正条数 0。
- 新门按四级证据分级，**只有 T1 进模型**；分级由字段自校验得出，`quote` 为空时不可能到 T1。
- **T1 实际 0 条**。原因不是没找链接，而是政策原文只能证明“事件存在、税率 5%”，推不出“销量乘数 0.89/0.80”。

## 一、分级分布（59 行）

| 分级 | 行数 | 事件 | 说明 |
|---|---:|---|---|
| T1 已核验 | **0** | — | 无一条同时具备 链接可开 + 原文支撑句 + 复算过程 |
| T2 有出处待核 | **57** | 购置税减半 45 行；2024 报废加力 12 行 | 链接均 200 可开、确为原文，但 `quote`/`recalc` 为空 |
| T3 出处存疑 | 0 | — | 无 |
| T4 无出处 | 2 | 末班车、省级置换退坡 | 真值源判 `usable=no`，无出处不启用 |

字段设计：`url_reachable`（能否打开）、`quote`（原文支撑句逐字摘录）、`recalc`（从表述到系数的复算过程）。
三者齐一才 `T1`；缺 `quote` 或 `recalc` 一律 T2；打不开/跳首页 T3；无链接 T4。台账 `config/evidence_review.json`。

## 二、抽查结果（10 行，2026-11-30）

命令：`python events/verify_evidence.py --sample 10 --include-t2`

| 指标 | 结果 |
|---|---|
| 抽查行数 | 10 行（分层抽样，覆盖 2 个唯一链接） |
| 链接可打开 | 10/10（2/2 唯一链接，均为 gov.cn 原文，非首页） |
| 找到 quote 并复核通过 | **0/10**（10 行全部无 quote，无从比对） |
| 自动降级 | 0 条（本就在 T2） |

审计日志：`forecast-engine/temp/evidence_audit_20261130.jsonl`。

## 三、自检机制（门可证伪）

`events/verify_evidence.py`：
- 默认抽 10% 的 T1（至少 10 行），重开链接逐字找 `quote`；
- 找不到 quote、链接失效、缺 `recalc` → 自动降级 T2（链接不可用则 T3），写回台账；
- 每次审计逐行落 `temp/evidence_audit_YYYYMMDD.jsonl`，可追溯。
- 建议挂到现有定时任务，每周一次：`python events/verify_evidence.py`。T1 为空时该命令会报告“无可抽查”，本身即是一条监控信号。

## 四、文档纠偏

`data/events-review.md` 有两条错：① 写“7 条均不进入 base”，而当天 57 条实际进了；② 事件 id 停留在旧命名。
已重写为当前分级状态 + 勘误；`scenario-evidence-repair-20261130.md` 顶部加“已被取代”说明。

## 五、要拿到 T1，需要补什么

1. `quote`：政策原文里真正支撑幅度的那句话（不是标题、不是“政策存在”）。
2. `recalc`：样本区间、对照组、弹性口径、置信区间，能从句子复算到 0.89。
3. 评审人 + 日期写进台账，再由 `verify_evidence.py` 抽查回原文核对。

> 提醒：如果 `recalc` 建立不起来（政策原文不含销量弹性），这些系数就应长期停在 T2，
> 不要为了“让三情景有差异”而补假证据。三情景无差异是当前证据水平的真实反映。

## 六、三情景重新定位（2026-11-30）

三情景是**政策敏感性工具**，不是政策预测：乘数是假设值，由使用者给，系统不自己拍。

- 无 T1 系数时：三情景同值，接口/页面返回“当前无经核验的政策系数，情景差异需由使用者指定假设。”
- 使用者给定假设时（`agent/tools.adjust_scenario`）：产出带 `assumption_mode=user_supplied`、`disclaimer=假设推演，非预测输出`、
  `specified_by`、`policy_reference`（文号 + 链接 + 证据等级），`assumption_verified=false`。
- API 契约保留（`base|bull|bear` 三个键不变），只增加语义字段与标注；`bull` 的说明固定为“政策不落地”，不是乐观市场。
- 规范文本在 `forecast-engine/events/scenario_semantics.py`，展示层 `integrations/forecast_labels.py` 同步，单测保证一致。

## 七、每周自检任务

- Windows 计划任务 `CHRONOS_EvidenceWeekly`：每周一 09:00 执行 `scripts/run_evidence_weekly.cmd`，
  日志 `forecast-engine/temp/evidence_weekly.log`；下次运行 2026-12-07 09:00。
- T1 为空时日志会有 `[SIGNAL] 无可抽查：T1 池为空`，不静默跳过。
- 推理链断点的完整说明见 [从税率 5% 到销量乘数 0.89](file:///e:/AI/data/envs/helloagent/myproject/forecast-engine/share-files/deliverables/policy-coefficient-inference-gap-20261130.md)。

## 八、页面横幅与升级规则（2026-11-30 接 B 方案）

- 页面（`pages/forecast-engine.html` + `assets/forecast-engine.js`）顶部横幅直接显示
  “自 X 月 X 日起 T1 持续为空 N 天：当前无经核验的政策系数，情景差异需由使用者指定假设。”
- 强度随天数升级：≤7 天 notice（浅蓝）、8~30 天 warning（琥珀）、>30 天 critical（红框加粗）；
  状态名从“待补检”改为“**当前无经核验的政策证据**”，并在 `scripts/forecast_engine_monthly.py`
  生成的月报首段强制写入该状态。
- 状态文件 `forecast-engine/config/evidence_state.json` 记录 `t1_empty_since`；
  有 T1 时自动清空、横幅消失。
- 有 T1 但三情景仍相同 → `run_forecast.py` 对省层产物做硬错误（原本的安全网保留）。
- 页面“乐观情景 · Bull”已改为“Bull · 政策不落地”，结果行标签同步。
