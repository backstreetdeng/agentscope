# S5 验收（run-20261212-01）

> 2026-12-14｜范围：S4 结论层三件 + S5 同源交付与归档（`manifest.json`、本文件）
> 全部命令离线执行：0 DB / 0 联网 / 0 模型调用 / ¥0；退出码为本次实跑记录，不是推断。
> 文件名说明：计划里的 `RUN/acceptance.md` 与 S0 已有 `RUN/ACCEPTANCE.md` 在 Windows 上大小写不敏感、无法并存，故 S5 验收落 `S5-ACCEPTANCE.md`，S0 合格线文件未改动。

## 1. 验收命令与退出码

| # | 命令 | 退出码 | 判定物 |
|---|---|---|---|
| V1 | `..\Scripts\python.exe -B scripts\run_benchmark_offline.py --fixtures outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\fixtures --out outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01 --assert-milestone` | **0** | C1–C7 全过；`milestone_passed=true` |
| V2 | `..\Scripts\python.exe -B scripts\build_s4_lead.py --run outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01 --verify` | **0** | 三档标签/五标签/建议字段/回执可回溯断言 |
| V3 | `..\Scripts\python.exe -B scripts\finalize_delivery.py --run outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01` | **0** | 写 `manifest.json`（三哈希 + 成本 + fixture 版本） |
| V4 | `..\Scripts\python.exe -B scripts\finalize_delivery.py --run outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01 --verify` | **0** | 三哈希复算一致；`delivery_lines.passed=true`；同源通过 |
| V5 | `..\Scripts\python.exe -B -m unittest discover -s tests -p "test_same_source_report.py"` | **0** | 8 tests OK（同源渲染） |
| V6 | `..\Scripts\python.exe -B scripts\run_benchmark_regression.py --out runtime\benchmark-regression\20261214-s4s5 --assert-baseline` | **0** | 5 例 PASS、0 项回归 |
| V7 | `..\Scripts\python.exe -B scripts\workspace_hygiene.py` | **1** | 既有根目录杂项未清（`.obsidian`、`.pytest_cache`、`DATA-STATUS.md`、`debug.log`、`model-spec-detail.html`、`start_agent.cmd.bak_20261118_113451`）；本轮未新增根目录文件，未清理需用户决定 |

## 2. 交付线门禁（T5.2 接线）

`stage-validation.json` 新增 `delivery_lines` 字段，内容来自 `scripts/check_delivery_lines.py::evaluate`
（CLI 与离线运行器共用同一判据，未改阈值）：

| 项 | 实际 | 目标 | 结果 |
|---|---|---|---|
| J 判断 | 64 | 19 | 过 |
| S 来源 | 95 | 48 | 过 |
| F 图表 | 9 | 5 | 过 |
| `backfill_degraded` | `[]`（字段存在） | 空 | 过 |
| 门禁退出码 | 0 | 0 | 过 |

同一结果作为 `milestone-m1.json` 的 **C7** 断言；`thresholds.json` 的 `gate_mount` 已由「待接线（T5.2）」改为「已接线」，阈值 `19/48/5`、`diff_threshold_pct=5`、`sales_min_n=30` 均未改。

## 3. AC 勾选（REQUIREMENTS §8）

| AC | 判据 | 状态 | 证据 |
|---|---|---|---|
| AC-1 | 报告七段非空、`evaluate_report_draft.passed=true` | 通过 | `stage-validation.json`：`report_passed=true`、`missing_sections=[]` |
| AC-2 | `validate_matrix` 空、三项全绿 | 通过 | `matrix_issues=[]`、`report_problems=[]` |
| AC-3 | 每条结论有 receipt 且可解析；正文无占位符；≥1,200 字 | **带保留通过** | C3 可追溯 15 条；正文 TODO/待补充/N/A 各 0 处；非空白 35,689。保留 2 条 `judgment_gates` warning（结论[2]/[3] 的 10、6 两个数字未落到回执粒度），不计入 M1，未改写为通过 |
| AC-4 | MD/HTML 数字一致；manifest 记三哈希 | 通过 | 2,791 vs 2,791、差集空；`manifest.json.artifact_hashes` 三哈希，V4 复算一致 |
| AC-5 | 维度去重完成、映射表落盘 | 通过 | `dimension-map.json`：32 名 → 28 id、4 组、同格 158→111、冲突 0（C6） |
| AC-6 | 价格三列不合并、落地价只作 estimate | 通过 | `comparability.json` 三列分列、`scope=price_column`；`落地价` 标 `不可比/estimate_only` |
| AC-7 | Ray7 不出现确定性「价格劣势」 | 通过 | Ray7 无价格判定行；归因价格行标「待核」；`recommendations.json` 调价动作 0 条 |
| AC-8 | 待核/不可比均有理由、na 有 `missing_reason` | 通过 | 33 维逐条 `reason`；矩阵 30 个 na 格 `missing_reason` 缺失 0 |
| AC-9 | 快照哈希固定、真实源逐格 diff 可回滚 | 通过 | `known-good.json` 60 锚点零漂移（C6）；波1–3 各有 `wave*-diff.json` |
| AC-10 | 成本台账、单专题 ≤¥5 | 通过 | `manifest.json.cost`：0 token / ¥0 / 0 DB / 0 联网，实际花费 0 |

## 4. 仍缺与需拍板

- **未写回报告正文**：S4 三件是独立结论层，`REPORT.md` 未嵌入其表格。写回会改变 J/S/非空白计数并触发回归基线重冻结，本轮不动；另起任务处理。
- **价格侧仍待核**：Ray7 三列 n=0，价格结论只能等补样本；本轮已按「待核 + 缺样本数」落盘，不出调价建议。
- **需用户拍板**：`judgment_gates` 2 条 warning 是否要在下一轮作为必过项（当前按 S4 计划只作补充信息，未改判据）。
- **需用户拍板**：`workspace_hygiene.py` 的 6 个既有根目录条目不在本任务线内（属其他任务/工具产物），本轮只证明「无新增」，未移动或删除。
