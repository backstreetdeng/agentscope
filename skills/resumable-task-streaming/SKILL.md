---
name: resumable-task-streaming
description: >
  长任务流式执行与断线续看的可复用协议：任务记录与执行轮解耦，实时 SSE 增量与
  持久 seq 事件双通道，运行态快照（state / lastSeq / partialText）支撑中断恢复，
  前端按递增 seq 续传与补历史，并给出心跳、轮询降级、幂等与验收规程。
  触发场景：长耗时任务（市场预测、情报采集、竞品对标）需要进度事件、断线续看、
  关页继续跑、跨端恢复、事件回放或 SSE/轮询降级时。
  来源：AutoInsight 生产站点 2026-12-03 抓包（任务 c9142026），证据与判定见
  evidence/README.md。状态：研究样例，协议可复用，落地参数需在本项目复验。
---

# 长任务流式执行与断线续看（Resumable Task Streaming）

## 0. 适用边界

**适用**：单次执行超过 30 秒、包含多步骤/多工具调用、需要边跑边看、允许用户关页或切端后继续的任务。典型：市场预测（取数→特征→模型→回测→报告）、情报采集（多来源抓取→清洗→入库）、竞品对标（识别→分板块取证→成稿）。

**不适用**：1 秒内完成的同步问答；纯后台批处理且无人观看；只需要一个最终文件、不需要过程事件的导出任务（直接轮询任务状态即可）。

**本文只复用协议与工程做法，不复用 AutoInsight 的业务语义、模型路由、积分与权限设计。**

## 1. 一页结论：值得照搬的 8 条

1. **任务与执行解耦** `[实测]`：任务记录先建，执行轮是一次独立的流式调用；任务状态落库，浏览器关掉不影响执行。抓包中同一任务跨多个浏览器会话持续运行；重开时 `running` 报告 `offset=7413`，前端随后以 `stream?after=7591` 续流，最终 `state=completed`。
2. **双通道事件** `[实测]`：实时流只发增量（`skill.thinking.delta`、`skill.report.chapter_delta`），持久历史只存终态/聚合事件（`start/end/chapter/artifact`），持久层没有 delta。实时观看与事后回放解耦，库不会被 token 级增量撑爆。
3. **统一事件信封** `[实测]`：线上 SSE 帧是 `{"object","data"}`；落库时补 `id / seq / type / createdAt`，且 `type == object`。客户端只需一套解析器。
4. **运行态快照** `[实测]`：`GET running` 返回 `state / awaiting / lastSeq / offset / partialText / partialThinking / startedAt / turnId`。断线重连先读它，能拿到“权威游标 + 半截正文 + 半截思考”，不用重放全部历史。
5. **seq 游标，而不是字节偏移** `[推断]`：AutoInsight 用字节偏移（`stream?after=7591`），只在当前执行轮内有效，完成后 `offset` 归零、`lastSeq=345` 仍保留，存在双游标语义冲突。**本项目统一用递增 seq**：SSE 每帧带 `id: <seq>`，重连用 `Last-Event-ID` 或 `after_seq`，补历史用 `events?after_seq`。字节偏移不照搬。
6. **快照 + 分页补历史** `[实测]`：`GET session` 一次返回 `chatHistory + events + artifacts`；`GET events?after_seq=<seq>&limit=100` 分页返回 `items + has_more`，345 条事件 seq 从 1 到 345 连续无断号。冷启动用快照，增量用分页。
7. **幂等键是 seq，不是业务 key** `[实测]`：`key` 会重复（`skill.research.sources|benchmark-sources` 出现 31 次、`skill.interaction|progress` 61 次）；只有 `seq` 唯一且连续。客户端按 seq 去重，key 只做分组/配对。
8. **代理层显式禁缓冲** `[实测]`：响应头 `cache-control: no-cache, no-transform`，经 nginx 返回 `text/event-stream`；抓包未见 `X-Accel-Buffering`。落地时必须显式加 `X-Accel-Buffering: no`，否则 nginx 可能攒包导致“看似卡死”。

## 2. 最小协议（本项目落地版）

> 下列路径是参考映射，按现有路由改名即可；字段名保持语义一致。`[推断]` 标记的是本项目设计选择，不是 AutoInsight 实测。

| 动作 | 方法与路径 | 关键字段 | 判定 |
|---|---|---|---|
| 建任务 | `POST /tasks` | `title`、`agent_type`、`model_code`、`system_prompt`；字符串字段传 `null` 会被 422 拒 | 端点与校验 `[实测]`；201 响应体未留档，`[推断]` |
| 启动执行轮 | `POST /tasks/{id}/runs`（或现有 `/chat/completions`） | 返回 `runId / turnId`，响应 `text/event-stream` | `[实测]`（AutoInsight 用 `/api/v1/chat/completions`） |
| 实时流 | `GET /tasks/{id}/stream?after_seq=<seq>` | SSE；每帧 `id: <seq>`、`data: {...}` | seq 版为 `[推断]` 设计；AutoInsight 用 `after=<字节偏移>` `[实测]` |
| 补历史 | `GET /tasks/{id}/events?after_seq=<seq>&limit=100` | `items[]`、`has_more`；按 seq 升序 | `[实测]` |
| 运行态 | `GET /tasks/{id}/running` | `state / awaiting / lastSeq / partialText / partialThinking / startedAt / turnId` | `[实测]`（无 `endedAt/durationMs`，见反向约束） |
| 快照 | `GET /tasks/{id}/session` | `chatHistory + events + artifacts` | `[实测]`；2.39MB/345 事件，冷启动慎用 |
| 在场 | `POST /tasks/{id}/presence` | `{"visible":true/false}` | `[实测]` 端点存在；多端语义 `[推断]` |

**状态机**：`queued → running → awaiting? → completed | failed | cancelled`。`awaiting=true` 表示等用户输入（字段实测，语义推断）。终态条件必须同时满足：`state` 属于终态 **且** `lastAppliedSeq >= lastSeq`；只看 `state` 会在最后几条事件上过早收口。

**游标规则（硬约束）**：
- `seq` 按任务单调递增，**永不重置**；跨 turn 连续（抓包中两轮用户消息共用一个 1..345 序列）。
- 客户端只持久化 `lastAppliedSeq`，不持久化字节数。
- 收到 `seq <= lastAppliedSeq` 直接丢弃；收到 `seq == lastAppliedSeq+1` 按序应用；出现空洞先记 `gap`，用 `events?after_seq=lastAppliedSeq` 补齐后再放行后续 live 帧。
- 重连前先读 `running`，以服务端 `lastSeq/state` 为准；不要相信浏览器内存里的游标。

## 3. 客户端接入规程

```
冷启动:
  running = GET /running
  if running.state in {completed, failed, cancelled}:
      events = GET /events?after_seq=running.lastSeq&limit=N  # 只为补齐尾部
      render(session.artifacts or events)
  else:
      lastApplied = 0
      backfill = GET /events?after_seq=0 分页直到 has_more=false   # 首屏历史
      openStream(after_seq=lastApplied)

openStream(after_seq):
  es = SSE(GET /stream?after_seq=after_seq)
  on frame(seq, type, data):
      if seq <= lastApplied: return
      if seq > lastApplied + 1: scheduleBackfill(lastApplied); buffer(frame); return
      apply(frame); lastApplied = seq
      if type in {run.completed, run.failed, run.cancelled}:
          latest = GET /running
          closeWhenCaughtUp(lastApplied >= latest.lastSeq)

断线:
  退避 0.5s → 1s → 2s → 4s → 8s（上限 15s，带抖动）
  重连前 GET /running：
    - state 未终态：若 partialText 非空，用 partialText 重置可见正文（约定它覆盖到 running.lastSeq），
      再 openStream(after_seq=running.lastSeq)
    - state 终态：补 events 到 lastSeq 后收口
```

**心跳与判死** `[推断]`：服务端每 15s 发 `: ping`；客户端 45s（3 次未收到）判连接可疑，60s 无任何字节判死并重连。60s 参数来自前序观察，本次抓包未复现，落地前需压测确认。

**降级轮询** `[推断]`：SSE 连续失败 3 次或环境不支持流式时，`running` 期间每 1.5s 调 `events?after_seq`；空闲时每 20s 调一次全局 `running`。参数取自 AutoInsight 前端口径，本次日志未复现；落地时做成配置项。

**多端/隐藏页** `[实测端点 + 推断语义]`：可见页持有 SSE；`presence.visible=false` 时断开 SSE、改为 20s 轮询，回到可见再重连。服务端对同一 `(taskId, runId)` 建议单飞（single-flight），避免多标签页重复放大。

## 4. 事件与数据契约

### 4.1 事件分类（来自抓包 345 条事件的 17 类）

| 家族 | 代表类型 | 用途 |
|---|---|---|
| 对话 | `chat.message.user` | 用户轮次，seq 跨轮连续 |
| 步骤 | `skill.step.start/end/error` | 阶段边界，必须成对；`key` 为逻辑步骤名 |
| 工具 | `skill.tool.start/end` | 工具调用，`key` 形如 `research-c1.tool-11` |
| 思考/生成 | `skill.thinking.start/end`、`skill.report.chapter` | 终态落库；`*.delta` 只走实时流 |
| 交互 | `skill.interaction` | 进度/确认等 UI 信号，`key` 会重复 |
| 研究/报告 | `skill.research.*`、`skill.report.outline/chapter` | 过程产物与章节 |
| 交付 | `skill.artifact` | 最终产物引用 |

### 4.2 最小字段

```json
{
  "eventId": "uuid",
  "taskId": "uuid",
  "runId": "uuid",
  "turnId": "uuid",
  "seq": 123,
  "type": "tool.end",
  "stepKey": "research-c1",
  "toolCallId": "research-c1.tool-11",
  "attempt": 1,
  "data": { "status": "completed", "count": 10, "resultRef": "rs_ae75", "durationMs": 1720 },
  "createdAt": "2026-12-03T11:16:35.123Z",
  "schemaVersion": 1
}
```

- `type` 只保留一个字段；不要同时存 `object` 与 `type`（AutoInsight 两者冗余，见反向约束）。
- `key` 只做分组；`eventId/seq` 才是唯一键。
- 工具结果必须结构化：`status / count / resultRef / errorCode / retryable / durationMs`，**不得把“命中 10 条”写进 `summary` 当唯一证据**。
- 时间统一 ISO8601 UTC 毫秒；每个事件带 `createdAt`，步骤/工具带 `startedAt / endedAt / durationMs`。

## 5. 反向约束：不采纳 + 原因

> 完整清单与证据行号见 [references/anti-patterns.md](references/anti-patterns.md)。以下三条是已知问题，必须优先避免。

1. **不采纳：只有秒级时间戳，没有耗时字段** `[实测]`
   证据：345 条事件 `createdAt` 全为 `HH:MM:SS`（仅 134 个不同值），无日期/时区/毫秒；运行态只有 `startedAt`（完成态连 `startedAt` 也不返回），无 `endedAt/durationMs`。
   原因：无法算步骤/工具耗时，无法做 SLA、瓶颈与超时分析；跨天还会排序歧义。
   替代：`createdAt` 用 ISO8601 UTC 毫秒；步骤/工具补 `startedAt/endedAt/durationMs`；运行态补 `endedAt`。

2. **不采纳：证据条数塞在文案里** `[实测]`
   证据：`seq=100` 的工具结束事件只有 `"summary": "命中 10 条"`，没有结构化 count。
   原因：不可机读；覆盖判定只能靠正则猜，回执/验收无法复用。
   替代：`data.count` + `data.resultRef` + `data.status`；文案只做展示。

3. **不采纳：没有空闲心跳** `[实测]`
   证据：`raw_sse.txt` 3694 个 data 帧、0 个注释/心跳行；执行轮 SSE 最大静默 7827ms。
   原因：nginx/网关/代理容易按空闲超时断链；客户端无法区分“模型慢”与“连接死”。
   替代：每 15s `: ping`；客户端 45s 可疑、60s 判死重连；响应头加 `X-Accel-Buffering: no`。

其余不采纳项（字节偏移双游标、key 当幂等键、2.39MB 快照、type/object 冗余、缺 attempt、query 游标替代 Last-Event-ID）见 [references/anti-patterns.md](references/anti-patterns.md)。

## 6. 复用到其他模块

| 模块 | 直接复用 | 需要改造 |
|---|---|---|
| 市场预测 | 任务/执行解耦、seq 事件、运行态快照、断线续传、artifact 交付 | 事件类型映射为 `data/fit/backtest/report`；指标用 `count/mape/n/horizon` 等结构化字段；长任务补 `step` 心跳 |
| 情报采集 | 双通道、分页补历史、幂等 seq、presence 多端 | 每个来源一个 step/tool；结果带 `source/url/count/errors`；去重键用 `(taskId, source, urlHash)`，不要用 `key` |
| 竞品对标 | 现有 DAG 节点直接产出 step/tool 事件；`receipt_id` 放 `data` | 把字节偏移/前端内存游标换成 seq；工具结果按槽位结构化，不用“命中 N 条”判覆盖 |

**迁移顺序**：先加 `seq` 与 `id: <seq>`（不影响旧字段）→ 再把客户端游标切到 seq → 最后删掉字节偏移与 `offset=0` 语义。不要第一天就删旧字段。

## 7. 验收清单（可执行）

- **T1 建任务**：非法 `model_code/system_prompt=null` 返回 422；合法请求返回任务 id。
- **T2 事件连续性**：一次运行内 `seq` 从 1 连续递增，无重复、无断号；重复投递同一 seq 两次，客户端只应用一次。
- **T3 断线续传**：运行中杀掉客户端，30s 后重开；从 `lastAppliedSeq` 续上，最终正文与不中断运行一致，无重复段落。
- **T4 终态收口**：`state=completed` 但 `lastAppliedSeq < lastSeq` 时不得显示“完成”；补齐尾部事件后才收口。
- **T5 心跳**：服务端空闲 30s 仍能收到 `: ping`；客户端 60s 无字节触发一次重连，不产生重连风暴。
- **T6 降级**：禁用 SSE 后 3 次失败内切到 1.5s 轮询；恢复后切回 SSE；同一标签页只有一条活跃流。
- **T7 结构化结果**：工具结束事件带 `count/resultRef/status/durationMs`；前端不解析 `summary` 文案。
- **T8 时间可算**：任取一个步骤，能用 `startedAt/endedAt` 算出 `durationMs`，跨天/跨时区排序正确。
- **T9 快照成本**：冷启动 `session` 响应体积有上限；超过阈值时改用 `events` 分页，不把快照当轮询接口。

## 8. 证据与判定

- 原始证据、文件哈希、机制台账与“未证实项”见 [evidence/README.md](evidence/README.md)。
- 逐条机制的实测/推断标注与行号见 [references/protocol.md](references/protocol.md)。
- 反向约束与证据见 [references/anti-patterns.md](references/anti-patterns.md)。
- 抓包方法与局限见 [references/capture-method.md](references/capture-method.md)。
- 复算脚本：`node evidence/analysis/verify_evidence.js`（只读，输出 `verification-output.txt`）。

## 9. 研究边界

- 抓包只覆盖一个任务、一次执行轮、一个账号环境；没有服务端代码、没有压测、没有多端并发实验。
- `201 成功建任务`、`1.5s 轮询`、`20s 全局 running`、`60s 判死`、`杀浏览器` 五个点未在本次日志中留下直接证据，分别标为 `[推断]`；落地前按第 7 节复验，不得当成已实测结论引用。
- 证据已做最小脱敏（账号邮箱/姓名/user_id 替换），其余字节未改；`log.jsonl`（capture1 输出）因含登录请求未收入包内。
