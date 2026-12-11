# run-20261212-01 · S0 合格线冻结

用途：把四车横向对标的合格线冻结成可判定的数字（J 判断 / S 来源 / F 图表），并记录当前基线与判定命令。
来源：[EXECUTION-PLAN.md](../EXECUTION-PLAN.md) §2 S0；参照拆解 [AUTOINSIGHT-TEARDOWN.md](../AUTOINSIGHT-TEARDOWN.md) §1。
被测基线：`outputs/competitor-capability-upgrade/20261210-multibrand/l0-sample.md`（只读，未改动）。

| 文件 | 说明 | 是否可清理 |
|---|---|---|
| `ACCEPTANCE.md` | 合格线定义、要素表、基线差距、判定方式 | 否（本轮交付） |
| `thresholds.json` | 机读阈值（19/48/5、词表、要素清单） | 否 |
| `baseline-lines.json` | 基线计数结果（由计数器生成） | 可重建 |

重建命令：

```powershell
..\Scripts\python.exe -B scripts\count_delivery_lines.py --report outputs\competitor-capability-upgrade\20261210-multibrand\l0-sample.md --json outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\baseline-lines.json
..\Scripts\python.exe -B scripts\check_delivery_lines.py --counts outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\baseline-lines.json --thresholds outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\thresholds.json
```

边界：本轮未改 `utils/evidence_contract.py`、`utils/benchmark_validation.py`、`utils/benchmark_stage_cli.py`；门禁接线留到 T5.2。
