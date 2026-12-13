# 技术总监巡检 · 开发链路准入/准出与卡点判定

> 来源：用户 2026-12-11 会话要求「建一个技术总监巡检机制，盯开发链路有没有卡在半路」，并明确「不要改 `utils/` 下 benchmark 相关代码（`evidence_contract.py`、`benchmark_validation.py`、`benchmark_stage_cli.py` 那套）」。
> 本文件只定义判定口径与巡检用法，不新增任务编号、不复制任务状态；任务状态的唯一入口仍是 [TASKS.md](../forecast-engine/share-files/TASKS.md) 与各任务 `TASK.md`。
> 配套脚本：[scripts/dev_pipeline_inspector.py](../scripts/dev_pipeline_inspector.py)（只读）。

## 1. 角色

| 项 | 定义 |
| --- | --- |
| 角色 | 技术总监巡检（只读监工），不是执行者 |
| 职责 | 读计划、产物、测试日志、Git 历史，判断每个开发任务停在链路哪一环、卡了多久、下一步该谁做什么 |
| 权限 | 只读。不写文件、不跑测试、不改代码、不改 TASKS.md/HANDOFF.md、不提交 |
| 输出 | 只在有卡点时给四要素：卡在哪个环节 / 卡了多久 / 下一步做什么 / 需要谁提供什么 |
| 不负责 | 推进任务本身。巡检提醒不等于执行；发现卡点仍由当前值班 AI 推进 |

用户 2026-12-11 要求「不要每次都推一条进展正常」，因此无卡点时脚本不输出任何内容（静默）。

## 2. 环节准入 / 准出

链路：`design → plan → tdd → verify → code-review → commit → finish`。
每条判据都可用文件、字段或命令直接核对，不写「基本完成」「大致可用」。

| 环节 | 准入（开始前必须已有） | 准出（完成的唯一凭据） | 不合格形态 |
| --- | --- | --- | --- |
| **design 设计** | 需求原话（可追溯出处）+ 验收方姓名/角色 + 影响面初判（涉及的目录与调用方清单） | 设计稿落盘，路径为 `.claude/artifacts/designs/<task>.md` 或任务目录 `design*.md` / `*设计*.md`，且正文含四项：验收判据、要改的文件清单、不做什么的边界、回滚方式 | 只有结论没有判据；判据写成「效果明显」这类不可判定措辞 |
| **plan 计划** | 设计稿已存在（或用户明确豁免设计）；验收判据可机器验证 | 计划文件（`.claude/artifacts/plans/<task>.md`、任务目录 `*plan*.md` / `*方案*.md`）内每个工作项都带 `- 状态：` 行，状态取值 ∈ {已完成, 进行中, 未开始, 未闭环, 未完全闭环}，且每项写明验收证据（命令、产物路径或单测项数） | 计划只有标题没有状态；验收写「基本可用」；列了任务但没有任何一条能对应到文件或测试 |
| **tdd 实现+测试** | 计划项已拆到可执行粒度；目标实现文件路径已确定 | 实现文件存在 **且** 对应 `tests/test_*.py` 用例存在 **且** 该用例有跑绿记录（日志含 `N passed` 且无 `failed`）。先写失败测试再实现，顺序不做机器校验但要在任务文件留痕 | 计划项标「进行中」但实现文件不存在；有实现无测试；测试红 |
| **verify 验证** | 目标用例全绿；验收命令已写死 | `.claude/artifacts/verify/<task>.md` 含：实际执行的命令、执行时间、结果 `PASS/FAIL`、产物路径；或任务 TASK.md 的验收段有同等四项 | 只写「已自测」不给命令与输出；验证结果是红的却标通过 |
| **code-review 评审** | 验证通过；diff 完整（含已暂存、未暂存与相关未跟踪文件） | `.claude/artifacts/reviews/<task>.md` 或 TASK.md 评审段，逐条列出问题与处理结论（改了什么/为什么不改） | 只写「已评审」不列问题；评审结论不落到文件 |
| **commit 提交** | 评审结论已闭环；提交内容可按语义拆分 | `git log` 中存在语义化提交（`feat|fix|docs|refactor|test|chore`），该提交不含 vault/IDE 自动备份提交，且 TASK.md 记录提交哈希 | 自动备份提交混进功能代码；产物落盘但长期无提交 |
| **finish 收口** | 提交哈希存在 | `TASKS.md` 索引行状态与该任务 `TASK.md` 一致，且写明遗留项或「无遗留」；HANDOFF 需要交班时同步 | 索引与任务文件不一致（AGENTS.md 视为未完成交付）；收口不写遗留项 |

## 3. 巡检脚本判定什么

脚本只做「可机器识别的事实」，不猜测。默认阈值：`--stall-hours 12`、`--gap-hours 24`、`--active-days 7`。

| 卡点类型 | 对应环节 | 判定规则 |
| --- | --- | --- |
| 计划项标进行中但无实现 | tdd | 计划项状态非「已完成」，正文引用的实现文件（`.py/.js/.ts/.ps1`）全部不存在 |
| 计划项标进行中但无测试 | tdd | 该项正文既无 `tests/` 路径，也无「单测/测试 + 项数」证据 |
| 计划项未启动 | tdd | 计划项状态「未开始」，且计划文件自最近一次修改/提交起已超 `stall-hours` |
| 测试红 | tdd | 近期测试日志（文件名含 test/pytest/unittest/回归）最后一屏出现 `N failed` 或 `FAILED (` |
| 产物落盘但没有提交 | commit | 任务最新产物 mtime 晚于最后一次触及该任务的提交，且已超 `stall-hours`；被 `.git/info/exclude` 或 `.gitignore` 忽略的生成物不计 |
| 自动备份提交混进功能代码 | commit | 最近 200 条提交中，标题命中 `vault backup/obsidian/auto commit/…` 却改动了 `utils|agents|tests|scripts|…`；或语义化提交里夹带 `.obsidian|runtime|backup|logs|temp` |
| 设计有、计划没有 | plan | 存在近期设计稿（`active-days` 内）且该任务没有任何计划文件，已超 `gap-hours` |
| 计划全完成但没提交 | commit | 计划项全部「已完成」，但计划文件之后无提交，已超 `stall-hours` |
| 验证通过但没提交 | commit | 验证件结论为 PASS，但之后无提交，已超 `stall-hours` |

每条输出都带四要素：卡在哪一环、卡了多久、下一步做什么、需要谁提供什么。
`--json` 额外给出 `active_tasks`，逐个列出每个活跃任务按证据已走到的最远环节（`stage`），便于核对「现在停在哪一环」；人读输出默认只列卡点，避免刷屏。

## 4. 用法

```powershell
# 只在有卡点时输出；无卡点静默、退出码 0
..\Scripts\python.exe -B scripts/dev_pipeline_inspector.py

# 无卡点也回一行（人工核对用）
..\Scripts\python.exe -B scripts/dev_pipeline_inspector.py --verbose

# 机器可读
..\Scripts\python.exe -B scripts/dev_pipeline_inspector.py --json

# 调整窗口
..\Scripts\python.exe -B scripts/dev_pipeline_inspector.py --stall-hours 24 --gap-hours 36 --active-days 14
```

退出码：`0` 无卡点，`1` 有卡点，`2` 无法巡检（不是 Git 仓库）。

## 5. 定时巡检

- Schedule：工作日 09:00 / 12:00 / 15:00 / 18:00（`0 9-18/3 * * 1-5`，`Asia/Shanghai`），名称为「技术总监巡检」。
- 每次运行只调脚本：有卡点才按四要素汇报；无卡点不输出、不通知；脚本自身报错（退出码 2）单独报一次。
- 该 Schedule 只做只读巡检，不推进任务、不改共享状态；AGENTS.md「不创建定时自动化代替一次任务的持续跟进」仍然有效——任务推进由当前值班 AI 负责。
- 自测夹具：`temp/20261211-dev-pipeline-inspect/`（`build_fixtures.py` 生成 `stalled` 与 `healthy` 两个独立仓库，可随时重建）。

## 6. 已知边界

- 不跑测试：测试红来自日志，近期没有测试日志就不判定，不会凭空说红。
- 只判有产物的环节：没有设计稿/计划/验证件的任务不臆测它卡在哪。
- 生成产物若被 Git 忽略（如 `forecast-engine/outputs/` 走 `.git/info/exclude`），不要求提交。
- 45 天以前的自动提交历史不再作为卡点上报，避免历史噪音。
- 巡检是旁路信号：结论落在本次输出，不写入 TASKS.md/HANDOFF.md，避免与值班 AI 的写入冲突。
