# 竞品对标专题 · 任务级可执行计划（EXECUTION-PLAN）

> 日期：2026-12-11　｜　上游：[REQUIREMENTS.md](REQUIREMENTS.md)、[IMPLEMENTATION-PLAN.md](IMPLEMENTATION-PLAN.md)、[DEEP-RESEARCH-CAPABILITY-PLAN.md](DEEP-RESEARCH-CAPABILITY-PLAN.md)、[AUTOINSIGHT-TEARDOWN.md](AUTOINSIGHT-TEARDOWN.md)
> 本文件只补“实施计划”这一层的缺口：阶段级计划已有，**任务级（前置/输入/输出/验收命令/成本/降级）此前为空**。不重写需求与方案。

## 0. 一句话回答

- **能力建设方案**：有 → [DEEP-RESEARCH-CAPABILITY-PLAN.md](DEEP-RESEARCH-CAPABILITY-PLAN.md)（采集分级、REA 取舍、五阶段、J/D/U 指标、成本、git 举证）。
- **具体实施计划**：**半成** → [IMPLEMENTATION-PLAN.md](IMPLEMENTATION-PLAN.md) 只到“阶段（P1–P4）+ 阶段验收”，缺任务级拆解、缺可直接执行的命令、缺逐任务成本与降级；且它假设的 `--fixture` 离线模式**当前代码里不存在**（`utils/benchmark_stage_cli.py` 只有 `status` / `run --stage`）。本文件把这一层补齐。

## 1. 现有产物分层

| 文件 | 层 | 结论 | 缺口 |
|---|---|---|---|
| `20261116-review/review-and-gap-analysis.md` | 诊断 | 能力审查与差距分析（11-16 口径） | 早于 12 月管线改造，结论部分过时 |
| `20261201-baseline/BASELINE.md` | 诊断 | 基线、改动边界、真实调用链 | 只到 12-01 状态 |
| `20261201-autoinsight-method-study/autoinsight-method-and-playbook.md` | 拆解 | 方法论与差距、打法 | 早于本轮两页实测 |
| `20261202-credibility-conflict-gap.md` | 诊断 | 可信度与冲突处置落差 | 改造清单未落到任务 |
| `20261209-harness-audit/HARNESS-PREAUDIT.md`、`AUDIT.md` | 诊断/验收 | Harness 前置审计 | 未转成门禁任务 |
| `20261209-mkt001-vs-mkt003/20261209-mkt001-step2-implementation-spec.md` | **具体实施（旧口径）** | 第②步实现规格 | 只覆盖 MKT-001 第②步，非本专题 |
| `20261210-stage-isolation/02-stage-isolation-design.md`、`03-chaptered-report-design.md` | 能力建设（设计） | 阶段化与分章装配设计 | 设计，不含任务与验收 |
| `20261210-multibrand/`（README、PRICE-RECLASSIFICATION、16888 两份体检、XL16888-RUNBOOK） | 运营/验收 | 价格口径与数据源操作手册 | 只覆盖价格一件事 |
| `20261211-multibrand-rebaseline/REQUIREMENTS.md` | 需求与范围 | 读者/四问/契约/不再做 | — |
| `20261211-multibrand-rebaseline/AUTOINSIGHT-TEARDOWN.md` | 拆解 | 静态成品 + 两页实时拆解 + 差距表 | — |
| `20261211-multibrand-rebaseline/DEEP-RESEARCH-CAPABILITY-PLAN.md` | **能力建设方案** | 合格线、采集分级、REA、五阶段、指标、成本 | 未拆到任务 |
| `20261211-multibrand-rebaseline/IMPLEMENTATION-PLAN.md` | **具体实施（阶段级）** | P1–P4、六条跑通判据、validate 三处口径、风险回滚、成本 | **任务级为空** |
| `20261211-multibrand-rebaseline/SAME-SOURCE-FIX.md` | 运营与验收 | 同源修复与证据 | — |
| `outputs/decisions/2026-12-10.md`、`monitor-2026-12-10.md`、`orphan-recovery-2026-12-10.md` | 运营 | 当日决定、预算监控、孤儿恢复 | 单日记录 |

> `.claude/artifacts/` 不存在；本主题无第二套任务状态。

## 2. 任务级计划

约定：所有产物落在 `outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/run-20261212-01/`（下称 `RUN`）；样例 fixture 放 `RUN/fixtures/`。成本按 ¥25/M token、实测 2,712 token/格（¥0.068/格）估算；离线任务为 ¥0。

### S0 冻结合格线（0.5 天，¥0）　—— **已交付 2026-12-12**：[run-20261212-01/ACCEPTANCE.md](run-20261212-01/ACCEPTANCE.md)、[thresholds.json](run-20261212-01/thresholds.json)、`baseline-lines.json`

| 字段 | T0.1 写死验收线 | T0.2 冻结阈值 |
|---|---|---|
| 前置 | 拆解 §1/§14、能力方案 §1 | T0.1 |
| 输入 | `AUTOINSIGHT-TEARDOWN.md` 的 37,336 字 / 38 判断 / 89 来源 / 9 图；能力方案 §1 的 30k 字 / 24 判断 / 60 来源 / 6 图 | T0.1 的数值 |
| 输出 | `RUN/ACCEPTANCE.md`（MVP 线 = 实测 80%：24,000 字 / 19 判断 / 48 来源 / 5 图；硬伤 vs 披露的定义） | `RUN/thresholds.json`（`diff_threshold_pct=5`、档位 5–15 / >15、`n<30` 只给区间、价格带 14.99–15.38 万、判定词表） |
| 验收 | `..\Scripts\python.exe -B -c "s=open(r'RUN\ACCEPTANCE.md',encoding='utf-8').read(); assert '19 条判断' in s and '48 条来源' in s and '5 张图' in s"` | `..\Scripts\python.exe -B -c "import json;d=json.load(open(r'RUN\thresholds.json',encoding='utf-8'));assert d['diff_threshold_pct']==5 and d['sales_min_n']==30"` |
| 成本 | ¥0 | ¥0 |
| 降级 | 用户不同意 80% → 改 60%（15 判断/36 来源/4 图）并重算 S4 成本；阈值不改 | 阈值缺项 → 从需求 §3 抄，不现场发明 |

### S1 契约与映射（1 天，¥0）　—— **已交付 2026-12-12**：[run-20261212-01/CONTRACTS.md](run-20261212-01/CONTRACTS.md)、[dimension-map.json](run-20261212-01/dimension-map.json)、[fixtures/known-good.json](run-20261212-01/fixtures/known-good.json)

| 字段 | T1.1 契约表 | T1.2 维度去重 | T1.3 P0 锚 |
|---|---|---|---|
| 前置 | S0 | T1.1 | T1.2 |
| 输入 | 需求 §6 的 14 单元；矩阵 `runtime/skill-runs/skill-20261210-090629-a78db1ae/outputs/benchmark-matrix.json` 的 `dimensions` | 同一矩阵的 32 个维度名 | 矩阵中 10 个 P0 维度当前值（尺寸/电池/整备质量/雷达/仪表屏/语音/悬架/续航/电耗/座舱芯片） |
| 输出 | `RUN/CONTRACTS.md`（单元/输入字段/来源系统/必填可选/取不到行为/输出标识） | `RUN/dimension-map.json`（32→唯一 id，至少合并 4 组：CLTC续航、电耗、悬架、智能座舱） | `RUN/fixtures/known-good.json` |
| 验收 | `..\Scripts\python.exe -B -c "s=open(r'RUN\CONTRACTS.md',encoding='utf-8').read();assert s.count('|')>0 and s.count('missing_reason')>=1 and s.count('p0_eligible')>=1"` | `..\Scripts\python.exe -B -c "import json;m=json.load(open(r'RUN\dimension-map.json',encoding='utf-8'));assert len(m['map'])==32 and len({v for v in m['map'].values()})<=28"` | `..\Scripts\python.exe -B -c "import json;d=json.load(open(r'RUN\fixtures\known-good.json',encoding='utf-8'));assert len(d)>=10"` |
| 成本 | ¥0 | ¥0 | ¥0 |
| 降级 | 字段取不到 → 写 `missing_reason`，不删单元 | 无法合并的维度 → 保留双 id 并标 `duplicate_of` | 锚值不确定 → 标记 `unverified`，Wave 1 后再锚 |

> S1 实测（2026-12-12）：三项验收命令逐条退出码 0 —— T1.1 `CONTRACTS.md`（14 单元 + 降级字段实际计数）；T1.2 `dimension-map.json`（32→28，4 组，158→111 格，冲突 0）；T1.3 `known-good.json`（60 条锚点/15 维）。
> 代码落点：`utils/benchmark_dimension_map.py`（唯一映射源）、`scripts/build_s1_contracts.py`（产物生成）；消费方 `scripts/build_judgment_table.py`（原来的两行手写别名已删除）与 `scripts/run_benchmark_offline.py`（新增 C6 门禁，含 known-good 零漂移比对）。

### S2 样例离线跑通（2 天，¥0–0.3）

| 字段 | T2.1 离线运行器（唯一新增代码） | T2.2 矩阵快照 | T2.3 价格样例 | T2.4 六条跑通 |
|---|---|---|---|---|
| 前置 | S1 | S1 | S1 | T2.1–T2.3 |
| 输入 | `RUN/fixtures/*`；`utils/report_parts.py::assemble_parts`、`utils/benchmark_validation.py::validate_matrix`（2723）、`utils/benchmark_report_harness.py::evaluate_report_draft`（139） | 上述矩阵 JSON（cells=158/evidence=1175） | `../20261210-multibrand/sample-data.json` + `PRICE-RECLASSIFICATION.md` §二 | `RUN/stage-validation.json`、报告 md/html |
| 输出 | `scripts/run_benchmark_offline.py`（只读文件，0 DB / 0 联网；产出 `stage-validation.json`、`benchmark-matrix.json`、`benchmark-report.md/html`；必须支持 `--assert-milestone`；2026-12-12 已交付并实跑） | `RUN/fixtures/benchmark-matrix.json` + `SHA256SUMS` | `RUN/fixtures/price-receipts.json`（每车按源分列，跨源不合并） | `RUN/run-log.txt`、`RUN/md-html-number-diff.json` |
| 验收 | `..\Scripts\python.exe -B scripts\run_benchmark_offline.py --fixtures RUN\fixtures --out RUN` 退出码 0 | `Get-FileHash` 与源一致；`SHA256SUMS` 命中 | `..\Scripts\python.exe -B -c "import json;d=json.load(open(r'RUN\fixtures\price-receipts.json',encoding='utf-8'));assert '不合并' in d['rule'] and len(d['models']['Ray7']['columns'])>=3"` | 见下“六条判据” |
| 成本 | ¥0 | ¥0 | ¥0 | ¥0–0.3（仅渲染重试） |
| 降级 | 装配硬依赖 DB → `miit_dsn=None` 并记录被跳过的规则名；**不删规则、不降阈值** | 快照被改动 → 重取并记录 run_id | 库值与样例冲突 → 留到 Wave 2 处理，不在样例阶段调和 | 任一条不过 → 只修 fixture/契约，不上线 |

**六条判据的机器断言**（全部通过才进 S3）：

```powershell
# 1 离线：日志中 DB/网络计数为 0
Select-String RUN\run-log.txt -Pattern "db_calls=|net_calls=" | % { if ($_.Line -notmatch "db_calls=0.*net_calls=0") { throw "非离线" } }
# 2 门禁
..\Scripts\python.exe -B -c "import json;d=json.load(open(r'RUN\stage-validation.json',encoding='utf-8'));assert d['report_passed'] and not d['report_problems'] and not d['matrix_issues']"
# 3 四问有答案：七段齐全 + 档位三档标签 + 判定词出现
#    断言对象是交付物 REPORT.md（skill 阶段七段 benchmark-report.md 是过程件，不在本 run 落盘）
#    “参考来源”段在交付报告里的标题是「九、证据索引」，check_report_sections 认这个别名；不要按字面串查。
..\Scripts\python.exe -B -c "from utils.benchmark_report_harness import evaluate_report_draft; import json;s=open(r'RUN\REPORT.md',encoding='utf-8').read();d=evaluate_report_draft(s,json.load(open(r'RUN\benchmark-matrix.json',encoding='utf-8')));assert d['passed'],d['problems'];assert s.count('待核')>=1 and (s.count('可比')>=1 or s.count('不可比')>=1)"
# 4 降级字段各 ≥1 次
..\Scripts\python.exe -B -c "import json;m=json.load(open(r'RUN\benchmark-matrix.json',encoding='utf-8'));s=json.dumps(m,ensure_ascii=False);miss=[k for k in ['missing_reason','p0_eligible','confidence'] if k not in s];assert not miss,miss"
# 5 确定性：连跑两次矩阵 SHA256 相同
..\Scripts\python.exe -B scripts\run_benchmark_offline.py --fixtures RUN\fixtures --out RUN-check; (Get-FileHash RUN\benchmark-matrix.json).Hash -eq (Get-FileHash RUN-check\benchmark-matrix.json).Hash
# 6 同源
..\Scripts\python.exe -B -c "import json;d=json.load(open(r'RUN\md-html-number-diff.json',encoding='utf-8'));assert d['passed'] and not d['md_only'] and not d['html_only']"
```

### S3 真实源逐项替换（3 天，¥0.9–2.5）

| 波次 | 前置 | 输入（表/字段/接口） | 输出 | 验收 | 成本 | 降级 |
|---|---|---|---|---|---|---|
| T3.1 Wave 1 产品参数 | S2 全过 | `miit.ods_pz_detail_info`、`miit.ods_pz_base_info`、`miit.autohome_newcar_specs`；字段：指导价、长宽高、轴距、电池容量、整备质量、雷达数、仪表屏、语音、悬架、CLTC 续航、电耗 | `RUN/wave1-diff.json`、更新后的矩阵 | `validate_matrix` 空列表；`known-good.json` 值零变化（变化需逐条说明） | ¥0.3–0.8 | 查不到 → `missing_reason` + `na`，不中断 |
| T3.2 Wave 2 价格三列 | T3.1 | `public.dongchedi_koubei`、`public.autohome_koubei`、`xl.16888.com/style-1.html`、`vectordb.public.terminal_price_4d_landing`（146 行，loader 只读）、`policy_monitor.*` | `RUN/wave2-diff.json` | 三列不合并断言；Ray7 `n=0` 时结论不得翻成“价格劣势” | ¥0.4–1.2 | 16888 前缀误配 → editor 列置空标“不可比” |
| T3.3 Wave 3 座舱/HUD | T3.1 | `tools/search_layer.py` 三层梯子（库→知识库→联网） | `RUN/wave3-diff.json` | 无 P2 冒充 P0；新增格均有 `source_attempts` | ¥0.2–0.5 | 预算耗尽即停，格保持 `na` |

> 顺序理由：Wave 1 是 4/4 P0 且直接决定“产品差距”是否成立；Wave 2 决定价格差距但 Ray7 必然待核；Wave 3 只影响两个弱维度。

> **T3.1 实测（2026-12-13）**：参数 28 字段 + 月销量 1 字段，29×4=116 格命中 107（92.24%）；逐格 diff 19 格变化（值变化 2 / 由缺转有 14 / 由有转缺 2 / 新增 1）；离线 M1 仍 exit 0，真源管线 `milestone_passed=true`。详见 [S3-WAVE1.md](S3-WAVE1.md) 与 `wave1-diff.json`。

> **波次定义（2026-12-13 任务单）**：波2=口碑免费三段（知识库 → bci 社媒 → 垂媒认证口碑），波3=价格三源；与早期表格 T3.2/T3.3 的命名顺序不同，以本条为准。
> **波2 实测**：口碑 4 格中 3 格由缺转有（988 条），Ray7 标 `tier_exhausted_free_only`；三级命中 0/4、2/4、3/4 车；网关起来后第①级仍 0/4（4 条 strong 为「口碑」关键词伪相关，已按车系名过滤）；M1 exit 0。详见 [S3-WAVE2.md](S3-WAVE2.md) 与 `wave2-diff.json`。
>
> **波3 实测**：价格三源分列，2026-10 月内切片 + 最近月回退；覆盖 3/4、3/4、2/4 车（落地价 2/4），16 格 diff（新增 2、值变化 7、值相同 1、仍缺 6、由有转缺 0）；落地价全标 `estimate=true`，跨月/小样本价格判定降为待核。新增 4 维度后契约 `MAX_CANONICAL` 28→32（36→32，合并组 4、锚点 60 不变）。M1 exit 0。详见 [S3-WAVE3.md](S3-WAVE3.md) 与 `wave3-diff.json`。
>
> **S4 实测（2026-12-13 先行版，已被 2026-12-14 结论层取代）**：领先矩阵 68 行、可判定 60、待核 8（全部价格行，跨月/小样本）；16 条差距归因 16/16，落矩阵字段；建议 6 条均「有效证据」，待核 8 条列待验证线索；判定词白名单校验通过，M1 exit 0。详见 [S4-SUMMARY.md](S4-SUMMARY.md)。
> **S4 实测（2026-12-14，按需求 §3.2/§3.4 收紧）**：RUN `run-20261212-01` 补齐 `comparability.json`（33 个分析维度：可比 18 / 待核 7 / 不可比 8，逐维理由 + 回执）、`attribution.json`（8/8 落后行：产品差距 7 / 待核 1，五标签词表齐全）、`recommendations.json`（5 条：补配置 3 / 维持传播 1 / 补样本 1）；`not_admitted_rows=3`（价格行按 Q1 不采信）。波3 真源快照同判据重算，`not_admitted_rows=4`（含月销量，按 §5.4 标不可比）。`build_s4_lead.py --verify` 与 `--assert-milestone` 均 exit 0。

### S4 领先矩阵与归因（1.5 天，¥0.2–0.6）

| 任务 | 前置 | 输入 | 输出 | 验收 | 成本 | 降级 |
|---|---|---|---|---|---|---|
| T4.1 可比判定 | S3 | 去重维度 + 证据等级 | `RUN/comparability.json` | 每维标 可比/待核/不可比 + 理由 | ¥0 | 证据不足 → 待核，不猜 |
| T4.2 单竞品与总判定 | T4.1（可在 S2 样例上先跑先行版，S3 后重跑） | 同价位带款型值 + 5% 门槛 | `RUN/lead-matrix.json`（维度×4 车：领先/持平/落后/不可判 + verdict） | 每条判定可追到 `model+dimension+receipt` | ¥0.1–0.3 | 无 receipt → 不可判 |
| T4.3 归因与建议 | T4.2 | 落后维度 + 同列价格差 | `RUN/attribution.json`、`RUN/recommendations.json` | 五标签齐全；建议挂维度 id 与 receipt | ¥0.1–0.3 | 价格不可比 → 归因“待核”，不归“价格” |

### S5 同源交付与验收（1 天，¥0）

| 任务 | 前置 | 输入 | 输出 | 验收 | 降级 |
|---|---|---|---|---|---|
| T5.1 报告装配 | S4 | 矩阵 + 判定 + 建议 | `RUN/benchmark-report.md`、`.html`、`RUN/md-html-number-diff.json` | `..\Scripts\python.exe -B -m unittest discover -s tests -p "test_same_source_report.py"` 全过；diff `passed=true` 且差集空 | 不同源 → 阻断交付，回退上一版 |
| T5.2 归档 | T5.1 | 全部产物 | `RUN/manifest.json`（三哈希、成本、fixture 版本）、`RUN/S5-ACCEPTANCE.md`（AC 勾选；计划原写 `acceptance.md`，与 S0 的 `ACCEPTANCE.md` 在 Windows 上同名冲突，故改此名） | `..\Scripts\python.exe -B scripts\workspace_hygiene.py` 无新增根目录杂项；manifest 三哈希可复算 | 缺哈希 → 重新生成，不手填 |

> **S5 实测（2026-12-14）**：`stage-validation.json` 新增 `delivery_lines`（`scripts/check_delivery_lines.py::evaluate` 输出，J/S/F = 64/95/9 对 19/48/5，`backfill_degraded=[]`），并作为 `milestone-m1.json` 的 C7；`thresholds.json` 的 `gate_mount` 已改为「已接线」，阈值未改。`manifest.json` 记录 matrix/REPORT.md/REPORT.html 三哈希（SHA256）、成本 0、fixture 版本，`finalize_delivery.py --verify` exit 0。`S5-ACCEPTANCE.md` 记录 V1–V6 命令与退出码（全部 0，回归 5/5）。

### S6 单板块打穿（后续 2 天，¥1–3，本两周不做）

座舱板块从“7 维中的 1 维”扩成深度研报章节：输入 `miit.autohome_newcar_specs` 座舱 5 字段 + `tools/search_layer.py`；输出 `RUN/deep-dive-cockpit.md`；验收 J≥19、D≥80%、无依据项显式标“不可比”；降级：知识库零命中时只留 P0 字段并声明缺口。

## 3. 阶段顺序（做完才能开始）

1. **S0 必须先做**：没有 19/48/5 这组数字，后面所有“够不够”都没有判定物。
2. **S1 再 S2**：契约定义“取不到怎么办”，样例才有降级字段可测；反过来先跑样例，会把缺失当 bug 反复修。
3. **S2 全绿才进 S3**：样例是唯一能在 0 成本下暴露链路缺陷的阶段；带着缺陷换真源，失败无法归因（是源的问题还是链路的问题）。
4. **S3 按 Wave 1→2→3**：影响面从 4/4 P0 递减；Wave 2 必然带“待核”，必须在产品侧判定成立之后做，否则结论会混。
5. **S4 依赖 S3 完成**：领先矩阵是数据产物，不是推导产物；数据没换完就出判定，会在 Wave 2 后大面积翻转。
6. **S5 最后**：同源与 manifest 是交付门禁，前面任何一步改动都会让哈希失效。

## 4. 两周里程碑 M1

**交付物**：`RUN/` 下四车（Ray7 / 银河TT / A06 / N7）样例离线跑通全链路，并先跑出一版**样例判定矩阵**——`stage-validation.json` 三项全绿、MD/HTML 数字差集为空、`lead-matrix.json` 至少一条“领先/落后”判定能追到 receipt（真源版判定在 S3 后重跑覆盖，不在 M1 判定范围内）。

**判定成没成（一条命令，退出码 0 即成功）**：

```powershell
..\Scripts\python.exe -B scripts\run_benchmark_offline.py --fixtures outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\fixtures --out outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01 --assert-milestone
```

`--assert-milestone` 等价于：S2 六条断言全过 + S1 契约门禁（C6：32 维 → ≤28 唯一 id、known-good 零漂移）+ `lead-matrix.json` 中至少 1 条 `verdict ∈ {领先,落后}` 且其 `receipt` 指向的文件存在。工期预算：S0 0.5 天 + S1 1 天 + S2 2 天 + T4.1/4.2 先行版 1.5 天 ≈ 5 天，两周内留出返工与诊断余量。

### M1 实测状态（2026-12-12 复跑）：**已达成**

T2.1 的离线运行器此前不存在（做 J 时跳过 S2），本轮按 T2.1 补齐 `scripts/run_benchmark_offline.py`，并用它跑生产链路，不打桩、不手填通过条件。首跑在 C1/C2 未过，两处都不是阈值问题，按原定义分别修掉：

- **C1（断言对象错位）**：首跑拿 skill 阶段的七段 `benchmark-report.md` 去跑 `evaluate_report_draft`，真正交付的却是八板块 `REPORT.md`——门禁验的不是交付物。现在运行器不再生成七段副本，`stage-validation.json` 直接断言 `REPORT.md`；八板块标题补齐七段语义（结论先行/目标与竞品池/数据与口径/分维度判读/档位判断/参考来源/数据缺口），7 条结论改写成“对象+数值+回执”形态。`benchmark-report.md` 在 skill 流水线（`app.py` 的 `assemble_parts` 装配、`benchmark_stage_cli` 校验）里仍是七段**过程件**，不是本轮交付物，已在运行器文档注明。
- **C2（同源）**：不再豁免那批 token，也不靠“图里不画数字”换同源。规则改为：图可以画轴刻度、数值标签与图例，但**图内每个数字都必须能在该图的 MD 数据块里找到同名同值**（构建期硬断言，违反直接抛错）；MD/HTML 的逐数字对齐只统计图外文本，图内数字由图数据表规则单独担保。读者在 HTML 里能从图上读数，两侧可见数字仍然一致。

**判定命令（原文）与退出码**

```powershell
..\Scripts\python.exe -B scripts\run_benchmark_offline.py --fixtures outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\fixtures --out outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01 --assert-milestone
# 退出码：0
```

链路（均为生产脚本，0 DB / 0 联网）：fixtures 快照 → `build_judgment_table.py` → `build_delivery_report.py`（迭代回填计数至不动点）→ `count_delivery_lines.py` → `check_delivery_lines.py` → `stage-validation.json` / `lead-matrix.json` / `md-html-number-diff.json`。

| 条件 | 实际值（`milestone-m1.json`，run-01 四车默认池） | 结果 |
|---|---|---|
| C1 `stage-validation.json` 三项全绿 | `report_passed=true`；`report_problems=[]`；`matrix_issues=[]`；`judgment_gates=2 条`（补充信息，不参与 C1/M1 判定，见下方 warning 记录；断言对象：`REPORT.md`） | 过 |
| C2 MD/HTML 数字差集为空 | `md_total=2791`、`html_total=2791`、`md_only={}`、`html_only={}` | 过 |
| C3 至少一条领先/落后可追到回执 | 15 条（判定行 85，合格 64；回执可在证据台账/来源索引/回执文件定位） | 过 |
| C4 J≥19 / S≥48 / F≥5 | J=64（合格 / 85 判定行）、S=95、F=9 | 过 |
| C5 非空白 ≥30,000 | 35,689 | 过 |
| C6 S1 契约（2026-12-12 新增） | `dimension_count=32`、`canonical_count=28`、`groups=4`、`anchors_checked=60`、`issues=[]` | 过 |

> **样本分母（2026-12-13 按落盘产物复核，不用文档自述）**：run-01（四车默认池）矩阵 158 格 / 1,175 证据，J=64 合格 / 85 判定行，S=95 索引行，F=9，非空白 35,689；run-02（新池：海狮06 / 宋Ultra / 小鹏MONA L03 + 目标车 Ray7）矩阵 131 格 / 420 证据，J=54 合格 / 74 判定行，S=86，F=9，非空白 36,727，`judgment_gates=[]`。分母取自各自 `REPORT-LINES.json`、`stage-validation.json`、`milestone-m1.json`。
>
> **`judgment_gates` 2 条：warning，不计入通过**（2026-12-13 记录；不改写成“已清零”）：run-01 的 `stage-validation.json` 仍有 2 条「结论[2]/结论[3] 数字 10、6 未落到具体回执（粒度到数字）」。按执行方设定，这两条**不作为 M1 通过条件**（C1 只断言 `report_passed` / `report_problems` / `matrix_issues`），但原样保留为 warning 落盘，不把判定改成通过、不删字段；run-02 已为 `[]`。后续修法是给比较句里每个数字补回执粒度，属报告生成侧改动，另起任务。
>
> 图内数字规则（显式，不是过滤）：图中可以画数字，但**图里出现的每个数字都必须能在该图的 MD 数据块（数据表 + 纵轴刻度行 + 图例）里找到同名同值**，构建期硬断言，违反直接抛错；MD/HTML 的逐数字对齐则只统计图外文本（`compare_rendered_with_figures`），避免同一份数字被计两次。
>
> 首跑→复跑的量化变化：C1 由 `report_passed=false`（缺 6 段 + 7 条结论不合规）转为三项全绿；C2 由 `html_only` 85 个 token 转为空集；J 81 → 77 → 64（板块一 4 条结论一度改为摘要式、计数掉到 77；最终落盘按“七要素齐全才计 J”得 qualified 64，见 `REPORT-LINES.json`。旧文写的 81 把 17 条分板块判断一并计入，已按实测改）。

### 满载对齐进度（2026-12-12，M1 之后）

满载目标是 J 38 / S 89 / F 9。当前 J 64（已超，合格 / 85 判定行）、S 95（已超）、F 9（达成）。

- S 81 → 95：政策台账按“一篇文章一条来源”去重后由 5 条增至 7 条；月销补 2026-08/09 两月（TT / A06 / N7 各 2 条）；口碑按平台补 6 条均分回执。没有把一条来源拆成两条。
- F 7 → 9：新增“价格三源分列对比”（同车不跨源合并，0 样本留空）与“2026-08~10 月销时序”（Ray7 仅 2026-10 有记录，按留空处理，不做插值）。
- 补不到的部分（已在报告里写明）：埃安 Ray7 口碑两平台均 0 条（`public.dongchedi_koubei` / `public.autohome_koubei` 过滤 `carname ILIKE '%Ray7%'` 均为 0 行），与价格零样本同源——新车终端样本近零；因此口碑不出判定，只披露其余三车均分。

## 5. 第二跑：复用验证（2026-12-12）

第一跑冻结后，用同一条流水线换了竞品池，验证“换池不改代码”是否成立。详细清单见 [REUSE-CHECKLIST.md](REUSE-CHECKLIST.md)。

- 池子来源：`scripts/select_competitor_pool.py` 按规则（2026-10、入门价 10–15 万、分级含 SUV、款型级能源类型、纯电优先取指导价中位）从 629 个销量候选里选出 39 个合格项，取前 3：海狮06、宋Ultra、小鹏MONA L03；目标车仍为 Ray7。
- 新池竞品的矩阵格：`scripts/build_pool_matrix.py` 从 `miit.ods_pz_detail_info` 生成（16 个维度 confirmed、其余 na 并写原因），`so_what` 与 `competitor_recommendation` 按新池重算，`validate_matrix` 0 失败。
- 改造：新增 `utils/benchmark_pool.py`，`collect_price_receipts` / `check_config_parity` / `build_judgment_table` / `build_delivery_report` / `run_benchmark_offline` 全部支持 `--pool`；`build_delivery_report.py` 去掉了竞品名与手写数字（结论行、图、缺口表都由数据派生）。
- 第二跑结果（`run-20261212-02`）：`--assert-milestone` **exit 0**、`milestone_passed=true`、`delivery_gate.passed=true`；J=54（合格 / 74 判定行，矩阵 131 格 / 420 证据）、S=86、F=9、非空白 36,727；MD/HTML 数字差集为空（2,575 vs 2,575）。
- 第一跑复现：不传 `--pool` 时回落默认四车池，重跑 `run-20261212-01` fixtures 同样 exit 0、门禁 PASS，证明改造没有破坏历史口径。
- 仍需人介入的 3 处：车系名消歧映射（188/629 车系 miit 未命中）、业务洞察文字、目标车与竞品池是否同质（本轮目标车为轿车、竞品为 SUV）。

## 6. 本计划不做

- 不重跑整轮 DAG、不改 `validate_matrix` 阈值、不新增数据库表、不接第四价格源。
- 不把 PPTX / HTML 之外的新交付形态纳入本轮。
- S6 只列接口与验收，不在两周内实施。
