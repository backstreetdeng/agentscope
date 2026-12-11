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
| `REPORT-LINES.json` | 对 REPORT.md/HTML 的计数器结果（J=81 / S=81 / F=7 / 非空白 32,578） | 可重建 |

重建命令：

```powershell
..\Scripts\python.exe -B scripts\collect_price_receipts.py --out outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01
..\Scripts\python.exe -B scripts\check_config_parity.py --out outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01
..\Scripts\python.exe -B scripts\build_judgment_table.py --matrix runtime\skill-runs\skill-20261210-090629-a78db1ae\outputs\benchmark-matrix.json --thresholds outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\thresholds.json --price-receipts outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\price-receipts.json --out outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01
..\Scripts\python.exe -B scripts\build_delivery_report.py --run outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01 --matrix runtime\skill-runs\skill-20261210-090629-a78db1ae\outputs\benchmark-matrix.json --counts outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\REPORT-LINES.json
..\Scripts\python.exe -B scripts\count_delivery_lines.py --report outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\REPORT.md --html outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\REPORT.html --json outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\REPORT-LINES.json
..\Scripts\python.exe -B scripts\check_delivery_lines.py --counts outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\REPORT-LINES.json --thresholds outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\thresholds.json
```

边界：本轮未改 `utils/evidence_contract.py`、`utils/benchmark_validation.py`、`utils/benchmark_stage_cli.py`；门禁接线留到 T5.2。
