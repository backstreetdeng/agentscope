# MKT-001 Phase 2/3 交付报告

交付日期：2026-11-27｜执行：TRAE｜验收依据：[Phase2-3-立项卡.md](Phase2-3-立项卡.md) 第 4 节（已冻结）

## 1. 结论

- **Phase 2 已可交付**：三源采集、结构化抽取、去重、文件入库、只读检索工具全部跑通；PostgreSQL 落库因 B-01 未授权，**按规则不绕过**，台账显式 `db_skipped=true`。（2026-11-29 已切换 PostgreSQL 主存，见第 7 节）
- **Phase 3 已可交付**：事件扫描、幂等任务创建、dry-run、无头真实执行、矩阵验收、失败台账全部跑通；调度器默认关闭，真实执行需 `--execute --enable`（B-02）。
- 本次未完成：7 天生产观察、知识库入 PostgreSQL、自动调度常驻部署。

## 2. 验收自检（按立项卡 4.3）

| 项 | 标准 | 实测 | 判定 |
|---|---|---|---|
| P2 三源增量 | 3 源各 ≥1 次成功增量 | 盖世 10、42 号 9、EET 1（40 条中 1 条汽车电子） | PASS |
| P2 去重 | 第 2 次增量新增=0 | 第 2 次 added=0，duplicate_url=19 | PASS |
| P2 字段完整率 | ≥98% | 9 个必填字段 20/20=100% | PASS |
| P2 合规抽检 | 20 篇 robots/公开页面/无登录内容 | 三源 robots 均放行；20/20 为公开 URL；无登录/验证码绕过 | PASS |
| P2 检索抽检 | 20 条可回源、事实一致 | 20/20 条按标题召回命中，URL/发布时间/来源 100% 齐全 | PASS |
| P2 业务增量 | 1 个真实任务 ≥5 条知识库证据 | 真实任务仅命中 1 条 `RCPT-KB-001` | **未达标** |
| P3 幂等 | 同一事件 10 次只建 1 个任务 | 单测 10 次一致；真实事件复扫命中「已处理」 | PASS |
| P3 交付质量 | 矩阵通过 validate_matrix | 45 格/4 条 So What/8 条缺口；failures=[] | PASS |
| P3 报告校验 | 结论全部通过 So What 检查 | 4/4 通过（修复 `RCPT-*` 回执识别后复检） | PASS |
| P3 预算/开关 | 默认关闭、日上限、需授权 | 默认 off；无 `--enable` 返回 blocked；默认单轮/单日 3 条 | PASS |
| P3 失败处理 | 失败可重试、连续失败熔断 | 失败累计计数；3 次熔断转人工；单测覆盖 | PASS |
| P3 触发准确性 | 7 天 dry-run 漏触发 0、重复 0 | 仅跑 1 轮：21 个事件，20 个低置信转人工，1 个触发；7 天观察待做 | PARTIAL |
| 回归 | Phase 1 测试全过 | 56 项相关测试通过（含知识库/自动化/矩阵/双引擎） | PASS |

## 3. 关键交付物

| 交付物 | 路径 |
|---|---|
| 采集器/抽取/存储/检索 | `knowledge/`（`collect.py`、`extract.py`、`store.py`、`db.py`、`search.py`、`sources.json`、`schema.sql`） |
| 合规核验表 | `knowledge/COMPLIANCE.md` |
| 知识库数据（20 篇；2026-11-29 增至 24 篇） | 主存 `knowledge.documents`（PostgreSQL）；本地镜像 `data/knowledge/documents.jsonl`、`data/knowledge/runs/*.json` |
| 检索工具 | `tools/knowledge_tools.py`，已挂入 `agents/benchmark_agent.py` |
| 事件/规则/执行/调度 | `automation/`（`events.py`、`rules.py`、`executor.py`、`scheduler.py`） |
| 真实自动任务 | `runtime/auto-benchmark/tasks/auto-7017b0b4ae92/`（`answer.md`、`result.json`、`task.json`） |
| 真实任务矩阵 | `runtime/skill-runs/skill-20261127-014526-af081c06/outputs/benchmark-matrix.json` |

## 4. 运行方式

```powershell
# Phase 2：采集（PostgreSQL 主存；断库时回退文件并标 db_skipped）
python -m knowledge.collect --limit 10 --since-days 30

# Phase 2：把本地 JSONL 存量回灌 PostgreSQL（按 doc_id 幂等 upsert）
python -m knowledge.collect --backfill-jsonl

# Phase 3：只预演，不调用模型
python -m automation.scheduler --once --max-tasks 3 --since-days 30

# Phase 3：真实执行（需显式授权开关）
python -m automation.scheduler --once --max-tasks 1 --execute --enable

# 查看状态
python -m automation.scheduler --status
```

## 5. Blocker（需用户处理）

| 编号 | 事项 | 影响 | 下一步 |
|---|---|---|---|
| B-01 | `knowledge` schema DDL/写权限 | 知识库只能落文件，不能算生产入库 | **已解除（2026-11-29）**：用户以 postgres 执行 DDL/GRANT 并核验通过；已切换 PostgreSQL 主存，见第 7 节 |
| B-02 | 调度器部署/启用 | 不能自动定时触发 | 授权后注册系统计划任务，设置 `AUTO_BENCHMARK_ENABLED=1` |
| B-04 | EET-China 汽车电子入口 | 该源产出率 1/40 | 核验可用的汽车电子 RSS/栏目页后替换入口 |

## 6. 未达标项与建议

**P2 业务增量未达标（1 条 < 5 条）**：当前知识库仅 20 篇，目标车型「阿维塔06T」只有 1 篇直接文章。
建议先把单源上限提到 30–50 篇并补入汽车电子定向源，再重跑一个真实任务复核；在语料扩大前，
该项按未达标处理，不调整阈值。

**7 天生产观察**：日更稳定性与 dry-run 触发准确性需要连续观察，当前仅完成单轮加速自检。

## 7. 2026-11-29 更新：知识库切换 PostgreSQL 主存（B-01 解除）

用户以 postgres 执行 `knowledge/schema.sql` 并核验通过（schema/表属主 `vectordb`，`USAGE/CREATE` 与 DML 权限均为 TRUE）后完成切换：

| 项 | 实测 | 判定 |
|---|---|---|
| 存量回灌 | `--backfill-jsonl`：20 篇 added=20；重复执行 updated=20、无重复行 | PASS |
| 主存数据 | `knowledge.documents` 24 行（42how 13 / gasgoo 10 / eet-china 1），正文最长 7636 字符，全文不截断 | PASS |
| 运行台账 | `knowledge.collect_runs` 3 行，`db_skipped=false`；回灌与真实采集各留痕 | PASS |
| 真实采集入库 | 42 号车库新增 4 篇直接写库，台账 added=4、db_skipped=false | PASS |
| 检索回源 | `knowledge_search` 返回 `store=postgres`、`db_status=ok`，total=24，命中项均带 URL/发布时间/摘要片段 | PASS |
| 断库兜底 | DB 不可用时回退 `documents.jsonl` 并显式返回 `db_status=blocked` | 代码保留，未做故障演练 |
| 遗留 | EET-China 1 篇正文仍为 4000 字符（源站超时，B-04）；P2 业务增量需扩语料后复跑 | — |

代码：新增 `knowledge/db.py`（upsert/检索/台账），`search.py`、`collect.py` 改为 DB 优先、文件回退；`tests.test_knowledge` 改用 DB 桩，55 项相关测试通过。
