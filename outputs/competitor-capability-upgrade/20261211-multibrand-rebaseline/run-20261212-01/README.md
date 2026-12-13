# run-20261212-01 · S0 合格线冻结与交付

用途：把四车横向对标的合格线冻结成可判定的数字（J 判断 / S 来源 / F 图表），
并交付可复跑的判断表、价格回执、配置持平核查、报告与图表。
来源：[EXECUTION-PLAN.md](../EXECUTION-PLAN.md) §2 S0；参照拆解 [AUTOINSIGHT-TEARDOWN.md](../AUTOINSIGHT-TEARDOWN.md) §1。
被测基线：`outputs/competitor-capability-upgrade/20261210-multibrand/l0-sample.md`（只读，未改动）。

| 文件 | 说明 | 是否可清理 |
|---|---|---|
| `ACCEPTANCE.md` | 合格线定义、要素表、基线差距、判定方式 | 否（本轮交付） |
| `thresholds.json` | 机读阈值（19/48/5、5% 判定阈、词表、要素清单） | 否 |
| `baseline-lines.json` | 旧基线（l0-sample）计数结果 | 可重建 |
| `JUDGMENTS.md` | 判断实跑结论：J 0→81、分布、价格四列、零样本市场信号、欠数据清单 | 否（本轮交付） |
| `judgments-table.md` | 64 条合格判断 + 30 条欠数据 + 价格回执表 + 零样本/覆盖缺口 | 可重建 |
| `judgments.json` | 同上机读版（rows / lacking / price_facts） | 可重建 |
| `judgments-lines.json` | 对判断表的计数器结果（J=63，S=F=0；上一轮留档） | 可重建 |
| `price-receipts.json` | 三列价格回执：源表、过滤条件、n、中位、窗口、时点、原始记录 SHA256，零样本附查询回执 | 否（本轮交付） |
| `parity-check.json` | 雷达/摄像头“假持平”回源核查（全库分布 + 同文件款型差异） | 否（本轮交付） |
| `source-index.json` | 报告证据索引候选（81 行六字段，含 4 条零样本查询回执） | 可重建 |
| `REPORT.md` | 交付报告：AutoInsight 八板块 + 64 条全量判断 + 81 行证据索引 | 否（本轮交付） |
| `REPORT.html` | 同源 HTML：7 张内联 SVG 图 + 全表 | 否（本轮交付） |
| `REPORT-LINES.json` | 对 REPORT.md/HTML 的计数器结果（qualified 判断 64 / 来源 95 / 图 9 / 非空白 35,689） | 可重建 |
| `CONTRACTS.md` | S1 数据契约：14 单元表（必填/可选、取不到行为、输出标识）+ 降级字段实际计数 + 去重与 P0 锚点说明 | 否（本轮交付） |
| `dimension-map.json` | S1 维度去重表：32 个维度名 → 28 个唯一 id、4 个合并组、同格去重 158→111 格、数值冲突 0 | 可重建 |
| `fixtures/known-good.json` | S1 P0 锚点 60 条（15 维），S3 换真源后用来检测值漂移；冻结不随运行重算 | 否（本轮交付） |
| `stage-validation.json` | 门禁结果：`report_passed=true`、`report_problems=[]`、`matrix_issues=[]`，并含 `delivery_lines`（T5.2 交付线门禁） | 可重建 |
| `lead-matrix.json` | 判定矩阵（64 行，15 条领先/落后可定位到回执）；M1 先行版，价格行按 Q1 不采信（见 `comparability.json.not_admitted_rows`） | 可重建 |
| `comparability.json` | S4 T4.1：33 个分析维度逐维三档标签（可比 18 / 待核 7 / 不可比 8）+ 每档理由 + 回执 | 可重建 |
| `attribution.json` | S4 T4.3：8 条「落后」逐条归因（产品差距 7 / 待核 1，五标签词表齐全）+ 字段依据与回执 | 可重建 |
| `recommendations.json` | S4 T4.3：5 条业务建议（补配置 3 / 维持传播 1 / 补样本 1），每条带维度、回执、置信度、生效前提 | 可重建 |
| `manifest.json` | S5 T5.2：matrix/REPORT.md/REPORT.html 三哈希 + 成本 + fixture 版本 + 交付线/同源快照 | 可重建（V4 复算校验） |
| `S5-ACCEPTANCE.md` | S5 验收：V1–V6 命令与退出码、AC-1–AC-10 勾选、剩余缺口（Windows 大小写不敏感，不能与 S0 的 `ACCEPTANCE.md` 同名并存） | 否（本轮交付） |
| `md-html-number-diff.json` | MD/HTML 数字同源差集（2,791 vs 2,791，差集为空） | 可重建 |
| `milestone-m1.json` | M1 七条断言（C1–C5 + S1 契约 C6 + 交付线门禁 C7）结果与判定命令退出码 | 可重建 |
| `run-log.txt` | 逐条命令、退出码与 `db_calls=0 net_calls=0` 声明 | 可重建 |

重建命令：

```powershell
..\Scripts\python.exe -B scripts\collect_price_receipts.py --out outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01
..\Scripts\python.exe -B scripts\check_config_parity.py --out outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01
..\Scripts\python.exe -B scripts\build_s1_contracts.py --matrix outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\fixtures\benchmark-matrix.json --out outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01
..\Scripts\python.exe -B scripts\run_benchmark_offline.py --fixtures outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\fixtures --out outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01 --assert-milestone
..\Scripts\python.exe -B scripts\build_judgment_table.py --matrix runtime\skill-runs\skill-20261210-090629-a78db1ae\outputs\benchmark-matrix.json --thresholds outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\thresholds.json --price-receipts outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\price-receipts.json --out outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01
..\Scripts\python.exe -B scripts\build_delivery_report.py --run outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01 --matrix runtime\skill-runs\skill-20261210-090629-a78db1ae\outputs\benchmark-matrix.json --counts outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\REPORT-LINES.json
..\Scripts\python.exe -B scripts\count_delivery_lines.py --report outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\REPORT.md --html outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\REPORT.html --json outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\REPORT-LINES.json
..\Scripts\python.exe -B scripts\check_delivery_lines.py --counts outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\REPORT-LINES.json --thresholds outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\thresholds.json --matrix outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\benchmark-matrix.json
..\Scripts\python.exe -B scripts\build_s4_lead.py --run outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01 --verify
..\Scripts\python.exe -B scripts\finalize_delivery.py --run outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01
```

边界：本轮未改 `utils/evidence_contract.py`、`utils/benchmark_validation.py`、`utils/benchmark_stage_cli.py`；T5.2 门禁已接线（`delivery_lines` + C7），阈值未改。S4 结论层尚未写回 `REPORT.md`（会改 J/S/非空白计数并触发基线重冻结，另起任务）。验收命令与退出码见 `S5-ACCEPTANCE.md` 与 `../S4-SUMMARY.md`。

已知不一致（2026-12-12 复核，未在本轮修）：`JUDGMENTS.md` 标题与结论写的 “J：0 → 81”，与 `REPORT-LINES.json` 当前 `judgments.qualified=64` 不一致（85 行判定里 21 行无基准、5 行无回执）。该文件是 S0 叙述稿，不是计数器产物；本轮只按计数器口径更新 README，未改写叙述稿，留待 S3 重跑判定表时一并校正。
