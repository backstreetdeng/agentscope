# benchmark-judgment-gates Implementation Plan

> Status: APPROVED
> Source: user request（2026-12-11 会话消息：把 AUTOINSIGHT-TEARDOWN §14 判断三件套落成硬门禁）+ `outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/AUTOINSIGHT-TEARDOWN.md` §13/§14/§15
> Mode: (default)
> Iterations: 1 / 3
> Author: TRAE
> Last updated: 2026-12-11

## Requirements summary

把 AutoInsight 两页共享的“判断三件套”变成 benchmark 报告的硬门禁，接入现有 validate 流程，不达标直接失败：
1. 比较类结论必须带参照对象与差值（不得只写“相对目标车高于”）；
2. 每个数字可追溯到回执编号（DAG-EV 体系）且该回执带 `retrieved_at`/`as_of`，校验粒度到数字；
3. 缺口必须显式成行：字段、影响的结论、状态（替代/缺席），不得静默留白或以一句“待验证”收尾。

## Acceptance criteria

- AC-1 `check_report_comparisons(report, matrix)`：正文（非表格行）每条含“高于/低于/持平”的句子，缺参照对象或缺差值即返回失败；带“X 高于 Y 0.39 万元”通过。
- AC-2 `check_number_traceability(report, matrix)`：结论段每个数字必须能在本条结论引用的回执事实里找到（或由这些回执的值复算），且每个被引回执必须有 `retrieved_at` 或 `as_of`；缺一即失败。
- AC-3 `check_explicit_gaps(report)`：`# 数据缺口` 段必须是表格，表头含 字段/状态/影响 三类列，每行状态只能是“替代/缺席”，字段与影响非空；散文式缺口段或“待验证”状态即失败。
- AC-4 `utils/benchmark_stage_cli.py` 的 `validate` 阶段把三项结果写入 `outputs/stage-validation.json.judgment_gates` 并在失败时 `SystemExit`。
- AC-5 单测 `tests/test_benchmark_judgment_gates.py` 三组先红后绿，`python -m unittest` 全绿。
- AC-6 现有 cockpit 报告（`runtime/skill-runs/skill-20261210-090629-a78db1ae/outputs/benchmark-report.md`）实跑：先记录失败清单；修数据缺口（不是改阈值）后复跑通过，输出真实命令与结果。

## RALPLAN-DR

### Principles

- 最小代码：复用既有 `_finding_numbers` / `_number_traceable` / `_derived_numbers` / `_conclusion_lines` / `_sections`，不新建解析框架。
- 外科手术式改动：只改 `evidence_contract.py`、`benchmark_validation.py`、`benchmark_stage_cli.py`、`benchmark_chapter_writer.py` 与新增测试；不碰矩阵既有校验。
- 门禁只收紧不放宽：新检查进入 validate 即阻断，不为让旧产物通过而降阈值。
- 判据可验证：每条 AC 对应具体函数返回值与测试断言，最终以真实命令输出为证。

### Decision drivers

- 接入点必须是现有 validate 链路（用户点名三个文件），不能再造第二套验收入口。
- 失败必须可定位到具体句子/数字/缺口行，便于“修缺口”而不是“关开关”。
- 旧产物（回归快照）不得因新增门禁被误伤，门禁只挂在报告定稿的 validate 阶段。

### Viable options

**Option A（选定）：报告级三函数 + validate 阶段挂载**
- 实现：`benchmark_validation.py` 新增 `check_report_comparisons` / `check_number_traceability` / `check_explicit_gaps`（聚合为 `check_report_judgment_gates`），`_validate_stage` 调用并落盘；`evidence_contract.py` 提供 `evidence_time_anchor`。
- Pros：不改 `evaluate_report_draft`，回归快照/草稿阶段不受影响；失败项可直接回指报告行；与用户点名的接入文件一致。
- Cons：草稿期不提前拦截，缺口要到 validate 才暴露。

**Option B：并入 `evaluate_report_draft` 全局生效**
- 实现：在 `benchmark_report_harness.evaluate_report_draft` 里调用三项检查。
- Pros：越早拦截越省成本。
- Cons：`evaluate_report_draft` 同时服务草稿轮次与 `app.benchmark_report_check` 回归快照，会让历史快照失败项凭空增加，违反“失败项不得增加”的既有回归契约。

（Option C「只写建议文档、不加门禁」被用户明确否定：要求硬门禁，故不列。）

### Implementation steps

1. `tests/test_benchmark_judgment_gates.py`（新建）先写三组用例：比较缺差值、数字缺回执/缺时间、缺口散文段/待验证状态；同时加两个正向用例。
2. `utils/evidence_contract.py:185-189` 附近新增 `evidence_time_anchor(record)`，并让 `validate_evidence` 复用它（行为不变）。
3. `utils/benchmark_validation.py:1499` 之后新增：`_receipt_facts(matrix)`（回执→数字/时间）、`check_report_comparisons`、`check_number_traceability`、`check_explicit_gaps`、`check_report_judgment_gates`。
4. `utils/benchmark_stage_cli.py:884-902` `_validate_stage`：调用 `check_report_judgment_gates`，把 `judgment_gates` 写入 `stage-validation.json`，失败并入 `SystemExit`。
5. `utils/benchmark_chapter_writer.py:210-289`：`_verdict_rows` 增算 `delta` 与目标车回执；`_fallback_part` 的“结论先行”写“低于/高于/持平 + 差值 + 双回执”；“数据缺口”兜底改为确定性缺口表（字段/状态/影响结论）。
6. 实跑 cockpit 报告：先用新门禁跑一遍记录失败；再用修好的确定性兜底重生成 `02-结论先行`、`10-数据缺口` 两段并重新装配；复跑门禁留证据。

### Workspace setup

- 已执行 `git status --short`：工作树含 deep-research 等无关改动，**不 stage、不提交**；本次只 `git add` 明确列出的文件。
- 当前分支 `feature/user-insight-t0-t4`，非 main；沿用当前 checkout，不新建 worktree（有未提交改动，切 worktree 反而丢上下文）。

### Open questions

- 矩阵表内“待验证”行是否也要强制挂缺口编号：本轮不做，先由缺口表 + 比较差值覆盖；如需要再开任务。

## Risks & mitigations

| Risk | Mitigation |
|---|---|
| 新门禁误伤历史回归快照 | 只挂 `_validate_stage`，不改 `evaluate_report_draft`；跑 `test_benchmark_regression_snapshots.py` 复核 |
| 数字容差（整数 0.5）把不同数当同值 | 沿用既有 `_number_traceable` 容差，与既有结论校验保持一致，不另立标准 |
| 回执时间字段缺失导致大面积失败 | 先跑真实报告统计；缺失即视为真实缺口，在证据台账补 `retrieved_at`（有 DAG 抓取时间）而不是放宽门禁 |
| 缺口表列名漂移 | 表头按关键词（字段/缺什么/维度、状态、影响）识别，状态枚举固定“替代/缺席” |

## Verification steps

- AC-1/2/3：`..\Scripts\python.exe -B -m unittest tests.test_benchmark_judgment_gates -v`
- AC-4：`..\Scripts\python.exe -B -m utils.benchmark_stage_cli run --run skill-20261210-090629-a78db1ae --stage validate`，查看 `outputs/stage-validation.json`
- AC-5：`..\Scripts\python.exe -B -m unittest tests.test_benchmark_validation tests.test_benchmark_report_harness tests.test_benchmark_regression_snapshots tests.test_benchmark_stage_cli -v`
- AC-6：门禁前后各跑一次，保存 JSON 输出与报告 diff 摘要
- 交付前：`..\Scripts\python.exe -B scripts/workspace_hygiene.py`

## ADR

- **Decision**: 在 `utils/benchmark_validation.py` 增设报告级三函数并由 `benchmark_stage_cli` 的 validate 阶段挂载；`evidence_contract` 提供回执时间锚点；报告兜底生成器同步补齐差值与缺口表。
- **Drivers**: 接入点必须沿用现有 validate 链路；失败可定位；不误伤回归快照。
- **Alternatives considered**: Option A 选定；Option B 因污染草稿/快照门禁被拒。
- **Why chosen**: 最小改动面，失败信息直接对应报告句子/数字/缺口行，符合“修缺口不改阈值”。
- **Consequences**: 报告兜底章节必须能产出合规结构，否则 validate 直接失败；历史 runtime 报告需重生成两章才可通过。
- **Follow-ups**: 判定矩阵“待验证”挂缺口编号；证据索引增加 retrieved_at 列。

## Review trail

- Planner draft v1: 三函数 + validate 挂载，列出 A/B 两方案。
- Architect challenge v1: steelman B（越早拦截）；指出 tension「早拦截 vs 快照稳定」，并指出兜底生成器不改则实跑必失败。
- Critic verdict v1: APPROVED，保留意见 2 条（整数容差可能掩盖邻近数值；缺口表列名靠关键词识别可能漂移）。
- Final iterations: 1 / 3
