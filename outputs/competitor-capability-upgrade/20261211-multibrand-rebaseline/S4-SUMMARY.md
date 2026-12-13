# S4：可比性判定、归因与建议（确定性计算，0 模型调用、0 联网、¥0）

> 2026-12-14｜判据：`REQUIREMENTS.md` §3.2（三档可比）、§3.4（归因五标签）、§3.5（决策动作）、§5.3/§5.4（必须标不可比）
> 落点：`run-20261212-01/`（计划定义的 RUN，本次补齐三件）；`run-20261213-wave3/`（波3 真源快照，同判据重算）

## 1. 结论

- **逐维三档**（RUN，33 个分析维度 = 28 唯一 id + 语音区域数派生 + 3 个价格列 + 落地价）：**可比 18 / 待核 7 / 不可比 8**，每维均有理由与回执。
- **仅可比维度出领先/落后**：60 条判定行中 3 条价格行（`not_admitted_rows`）按 §3.2 不采信，不进入归因与建议。
- **归因覆盖 8/8 条「落后」**：产品差距 7、待核 1；价格差距 / 双差 / 无差为 0，并在文件里写明零值原因（Ray7 三列价格 n=0，§3.4 禁止归为价格差距）。
- **建议 5 条**：补配置 3（电池能量、仪表屏、语音区域）、维持并强化传播 1（续航 + 电耗）、补样本 1（价格三列）；调价建议 0 条（价格待核时禁止，§3.5）。
- 波3 真源快照按同一判据重算：可比 18 / 待核 7 / 不可比 8，`not_admitted_rows=4`（含月销量行），归因 10 条（待核 2），建议 5 条。

## 2. 三件产物

| 文件 | 任务 | 内容 | 判定方式 |
|---|---|---|---|
| `comparability.json` | T4.1 | 逐维 `label ∈ {可比,待核,不可比}` + `checks`（去重/覆盖≥3车/同层级/同基准/P0-P1）+ `reason` + 每车回执 + `not_admitted_rows` | 断言：标签合法、非可比必写理由、可比四项检查全过、可比/待核有回执 |
| `attribution.json` | T4.3 | 每条「落后」一个五标签 + `factors`（字段/车值/对手中位/差值/回执）+ 说明 | 断言：五标签词表齐全、覆盖数=落后行数、每条有字段依据与回执 |
| `recommendations.json` | T4.3 | 3–5 条：动作 + 依据维度 + 回执 + 置信度 + 生效前提 | 断言：条数 3–5、动作在白名单、字段非空、待核时不得给调价建议 |

关键数字（RUN）：

| 维度 | 标签 | 依据 |
|---|---|---|
| CLTC纯电续航 / 电池能量 / 百公里电耗 / 整备质量 / 车长宽高轴距 / 仪表屏 / 语音 / 激光雷达 / 毫米波雷达 / 摄像头 / 座舱芯片 / 前悬架 / 悬架形式 / 辅助驾驶系统 | 可比 | 4/4 车有值、P0/P1、同层级同基准 |
| 指导价 | 待核 | 矩阵 `trim_selection` 自述 N7 款型级指导价未落盘，与 15.69 格冲突，款型对齐未复核（§5.3） |
| 车机系统 / HUD / 芯片总算力 | 待核 | P2 单源 / 2-4 覆盖不足，只给数值不判强弱 |
| 懂车帝自报 / 汽车之家自报 / 编辑行情价 | 待核 | Ray7 该列 n=0；取样窗口跨月、6 家小样本 n=1–4 |
| 月销量 | 不可比 | 单月切片 + Ray7 首月 2 辆 < `sales_min_n=30` + 口径断点（§5.4 只作背景） |
| 电机功率 / 驱动形式 / 口碑 / 政策事件 / 辅助驾驶芯片 / 价格权益 / 落地价 | 不可比 | 覆盖 0–2 车、文本或 estimate，按 §5.3/§5.4 |

## 3. 验收命令与退出码

```powershell
# 1 S4 断言（RUN）
..\Scripts\python.exe -B scripts\build_s4_lead.py --run outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01 --verify
# 退出码：0（S4 验收通过）

# 2 全链路 + M1 七条断言（含新 C7 交付线门禁）
..\Scripts\python.exe -B scripts\run_benchmark_offline.py --fixtures outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\fixtures --out outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01 --assert-milestone
# 退出码：0（milestone_passed=true）

# 3 波3 真源快照重算与断言
..\Scripts\python.exe -B scripts\build_s4_lead.py --run outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261213-wave3 --price-receipts outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261213-wave3\price-receipts-wave3.json
# 退出码：0（S4 验收通过）
```

代码落点：`utils/benchmark_s4.py`（判据实现与断言）、`scripts/build_s4_lead.py`（CLI）；`scripts/run_benchmark_offline.py` 在生成 `lead-matrix.json` 后自动产出三件，重跑即可复现。

## 4. 与旧版先行实现的差异（同一任务线内的口径校正）

- 旧波3 的 `comparability.json` 只有两档（comparable / pending_review），且以判定表 68 行为单位；本版改为**逐分析维度三档 + 每档理由 + 回执**，并单独登记不可采信行。
- 旧版把 `月销量` 纳入领先矩阵并给出「落后」；按 §5.4「只作背景、不得算排名」，本版标 **不可比**，波3 的 4 条非可比领先/落后行全部登记为不采信，不再进入归因与建议。
- 旧版归因无五标签字段；本版每条落后必带一个标签，并把零值标签的原因写进文件，不删标签、不改判据。
- `lead-matrix.json` 未改写：它是离线运行器的 M1 产物，重写会改变冻结回归基线（`traceable_judgments`），属于改判据，本轮不做。

## 5. 缺口与边界

- S4 三件尚未写回 `REPORT.md` 正文（会改 J/S/非空白计数并触发基线重冻结），另起任务。
- Ray7 价格三列 n=0 是数据缺口，不是判定口径问题；补到同月同口径样本后重跑本脚本即可转正，无需改代码。
- 归因是矩阵字段间的算术关系，不宣称因果；因果结论需要实验或模型，本轮未调用。
