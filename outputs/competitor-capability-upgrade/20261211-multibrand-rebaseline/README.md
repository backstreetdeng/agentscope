# 多品牌竞品对标专题 · 重定基线（2026-12-11）

## 用途

本目录放本轮专题的决策文档与修复记录；除已声明的渲染修复外不改代码、不跑取证、不写库。

| 文件 | 内容 | 状态 |
|---|---|---|
| [REQUIREMENTS.md](REQUIREMENTS.md) | 需求文档：读者/场景/决策、四问判定标准、交付形态、数据现实、工具与数据契约、不再做的事、验收与待确认点 | DRAFT |
| [IMPLEMENTATION-PLAN.md](IMPLEMENTATION-PLAN.md) | 实施方案（阶段级）：阶段、每阶段交付与验收（含 validate 判定）、依赖顺序、成本、风险与回滚 | DRAFT |
| [EXECUTION-PLAN.md](EXECUTION-PLAN.md) | 任务级可执行计划（补实施计划层）：产物分层、T0–T6 任务的前置/输入/输出/验收命令/成本/降级、阶段顺序理由、两周里程碑 M1 | 可执行 |
| [AUTOINSIGHT-TEARDOWN.md](AUTOINSIGHT-TEARDOWN.md) | AutoInsight 逆向拆解：静态成品统计（§1–§9）+ 两个实时页面拆解（§10–§15，含接口字段样例、题型模板清单、两页合并逐节差距表） | 实测 |
| [DEEP-RESEARCH-CAPABILITY-PLAN.md](DEEP-RESEARCH-CAPABILITY-PLAN.md) | 第三份文档：深度研报能力建设方案（采集分级 S1–S5、RPA 边界、公开/登录态接口实测、REA 选型、五阶段、J/D/U 指标、成本、git 举证、风险、待确认） | DRAFT |
| [SAME-SOURCE-FIX.md](SAME-SOURCE-FIX.md) | MD/HTML 分叉的诊断、改动清单、验证输出（373/373、差集为空）、哈希与回滚方法 | 已修复并自测 |
| `evidence/pre-fix/` | 修复前的 `l0-sample.md/html` 备份（含哈希），用于回滚与对比 | 只读 |

## 来源

- 上游方案与样张：`outputs/competitor-capability-upgrade/20261210-multibrand/`（README、`l0-sample.md/html`、`sample-data.json`、PRICE-RECLASSIFICATION、16888 两份体检、RUNBOOK）
- 同源渲染实现：`utils/same_source_report.py`、`scripts/build_multibrand_sample.py`、`tests/test_same_source_report.py`
- 矩阵快照：`runtime/skill-runs/skill-20261210-090629-a78db1ae/outputs/benchmark-matrix.json`（cells=158 / evidence=1163）
- 代码契约：`utils/benchmark_validation.py`、`utils/benchmark_report_harness.py`、`utils/benchmark_cell_state.py`、`utils/benchmark_contract.py`、`utils/price_normalization.py`、`utils/vehicle_model_mapping.py`
- AutoInsight 成品与执行记录：`temp/autoinsight-ray7-report.md`、`temp/autoinsight-ray7-process.md`、`forecast-engine/share-files/tasks/MKT-003/outputs/autoinsight_ray7_teardown.md`
- AutoInsight 实时证据：`temp/20261211-autoinsight-live/`（`pageA-rendered.txt`、`pageB-report.md`、`api-samples.json`，Authorization 记为 `<redacted>`）
- REA 评估：`temp/20261211-rea-eval/rea/`（README、`docs/reference/supported-targets.md`、`package.json`）
- 成本口径：`outputs/competitor-capability-upgrade/20261210-multibrand/README.md` §四、`outputs/competitor-capability-upgrade/20261210-stage-isolation/01-cost-attribution.md`
- 数据源状态：`DATA-STATUS.md`

## 重建与清理

- 重建样张：`python scripts/build_multibrand_sample.py`（生成 `l0-sample.md/html`，并强制数字同源）；只校验不写盘用 `--check-only`。
- 自测：`python -m unittest discover -s tests -p "test_same_source_report.py" -v`。
- 无需构建；文档为纯 Markdown，可直接阅读。
- 保留：作为专题重定基线的决策依据与修复记录，不随 20261210 目录清理；`evidence/pre-fix/` 保留到专题收口。
- 恢复：见 [SAME-SOURCE-FIX.md](SAME-SOURCE-FIX.md) §5（本目录不含数据库或运行态产物）。
