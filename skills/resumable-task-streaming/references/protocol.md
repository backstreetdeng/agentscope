# 协议与机制台账

本文件回答两件事：AutoInsight 到底怎么做的（只写抓包能证明的），以及本项目应该怎么落地（明确标为推断/设计）。

判定只有两种：**实测** = 在 `evidence/` 原始文件里能直接复算；**推断** = 由实测事实推导、来自前序观察、或本项目设计选择，本次抓包没有直接证据。

## 1. 机制台账

| # | 机制 | 判定 | 证据 | 说明 |
|---|---|---|---|---|
| M1 | 任务是持久实体，执行轮是独立流式调用 | 实测 | `log2.jsonl:180` POST `/api/v1/chat/completions` → 200 `text/event-stream`；`log3.jsonl:20` 同一 task 仍在 running | 建任务与执行解耦；关页面不等于停任务 |
| M2 | 建任务走 `POST /api/v1/tasks/`，字段校验严格 | 实测 | `log4.jsonl:2` `create_res` 422：`model_code`、`system_prompt` 传 null 被拒 | 成功 201+id 的响应体未落盘，见 M3 |
| M3 | 建任务成功返回 201 + 任务 id | 推断 | 任务 id 存在于 URL 与 `session`；成功响应未归档 | 前序会话记录为 201；本次只留失败分支 |
| M4 | 执行轮用 POST + SSE | 实测 | `log2.jsonl:180` 响应 200 `text/event-stream; charset=utf-8`；799 个字节块、734,437 字节 | 不是 WebSocket；是 HTTP 流 |
| M5 | SSE 线上帧只有 `{"object","data"}` | 实测 | `raw_sse.txt` 3,694 个 data 帧；帧内无 `seq` | 见 `evidence/analysis/verification-output.txt` |
| M6 | 落库事件补 `id/seq/type/createdAt`，`type == data.object` | 实测 | `events_pages.json` 第 1 条：`id/seq/type/data{object,data}/createdAt` | 事件信封规范化 |
| M7 | 实时流只发 delta，持久层只存终态/聚合 | 实测 | `raw_sse.txt` 仅 `thinking.delta`(1257)、`report.chapter_delta`(2431)、`thinking.end`(1)、`step.end`(1)、`report.chapter`(1)；345 条持久事件中 delta 类型 0 条 | 双通道的核心 |
| M8 | 断线续流用 `stream?after=<字节偏移>` | 实测 | `log3.jsonl:122` 前端 `stream?after=7591`；`log3.jsonl:20` `offset=7413` | 字节偏移只在当前执行轮有效 |
| M9 | 历史补录用 `events?after_seq=<seq>&limit=100` | 实测 | `log4.jsonl:3-6` 四次分页：0→100→200→300，`has_more` 最后为 false | 345 条，seq 1..345 连续 |
| M10 | `session` 一次返回 `chatHistory+events+artifacts` | 实测 | `session_full.txt`：`sessionId/title/projectId/expertRef/agent/chatHistory(8)/events(345)/artifacts(1)` | 响应约 2.39MB；磁盘 3.93MB（UTF-8） |
| M11 | `running` 返回运行态快照 | 实测 | `log3.jsonl:20`：`state=running, offset=7413, lastSeq=339, awaiting=false, startedAt=..., partialText, partialThinking, turnId`；`log3.jsonl:649` 完成态 `offset=0, lastSeq=345` | 断线恢复的权威来源 |
| M12 | `partialText/partialThinking` 用于恢复半截输出 | 字段实测 / 用途推断 | `running0.partialText` 以“已从上次中断处继续”开头 | 服务端应约定 partialText 覆盖到 `lastSeq` |
| M13 | 同一任务多轮，seq 跨 turn 连续 | 实测 | 345 条事件含 4 条 `chat.message.user`；8 条 chatHistory；seq 仍 1..345 | 游标必须是任务级，不是单轮流 |
| M14 | `key` 不是唯一键，会重复 | 实测 | 22 组重复逻辑 key；`research.sources|benchmark-sources` 31 次、`interaction|progress` 61 次 | 幂等键必须用 seq/eventId |
| M15 | 工具 start/end 可按 key 配对 | 实测 | 唯一 key：start 77、end 77，互不缺失 | 但计数 78/79 是因为重复 key，不是丢事件 |
| M16 | 工具结果条数只在文案里 | 实测 | `events_pages.json` seq=100：`summary="命中 10 条"` | 反模式，见 anti-patterns |
| M17 | 事件时间只有 `HH:MM:SS` | 实测 | 345 条 `createdAt` 全部匹配 `^\d{2}:\d{2}:\d{2}$`；仅 134 个不同值 | 无日期/时区/毫秒 |
| M18 | 运行态有 `startedAt`，但没有 `endedAt/durationMs` | 实测 | `running0` 字段清单；完成态 `running1` 无结束时间 | 只能算“已跑多久”，算不了单步耗时 |
| M19 | 运行时空闲无心跳 | 实测 | `raw_sse.txt` 注释/心跳行 0；执行轮 SSE 最大静默 7,827ms（`log2.jsonl:690`） | 长静默断链风险为推断 |
| M20 | 代理层返回 `no-cache, no-transform` | 实测 | `log3.jsonl` STREAM_RES 头：`cache-control: no-cache, no-transform`，`server: nginx` | 未见 `X-Accel-Buffering` |
| M21 | 完成态 `offset` 归零，`lastSeq` 保留 | 实测 | `running1`：`offset=0, lastSeq=345` | 双游标语义冲突；不照搬 |
| M22 | 前端在 running 时按偏移续流并在完成后停止 | 实测 | `log3.jsonl:122` after=7591；`log3.jsonl:478/631` sse_close；`log3.jsonl:649` running1 completed | 重开续上的直接证据 |
| M23 | 存在 `presence` 可见性上报 | 实测 | `log2.jsonl`、`log3.jsonl` 的 `POST /presence {"visible":true/false}` | 多端/后台语义为推断 |
| M24 | 错误事件带 `key/name/message` | 实测 | `events_pages.json` seq=3 `skill.step.error`：“积分不足…” | 无 `error_code/retryable` |
| M25 | 同一逻辑步骤可重跑 | 实测 | `step.start|plan` 5 次、`step.end|plan` 4 次；另有 1 次 `step.error`（key=`workflow`）；第二轮 `chapter-c1` 重跑 | 需要 `attempt/runId` 区分 |
| M26 | 1.5s 轮询降级 | 推断 | 本次日志未复现；来自前序前端观察 | 落地做成配置并复验 |
| M27 | 全局 `running` 20s 轮询 | 推断 | 同上 | 同上 |
| M28 | 客户端 60s 无字节判死 | 推断 | 本次最长静默 7.8s，未触发 | 建议 45s 可疑、60s 判死 |
| M29 | 杀掉浏览器后任务继续跑 | 推断（跨会话存续为实测） | 多次独立浏览器会话之间任务持续 running；未专门做 kill 实验 | 结论方向可信，但“杀进程”动作未留证 |

## 2. 推荐协议（seq 版）

### 2.1 写入路径

```
POST /tasks/{id}/runs
  → 201 {runId, turnId}
  → 服务端创建 run，state=queued
  → 执行器逐事件 append:
       BEGIN
         seq = next_seq(task_id)          -- 任务级单调递增，事务内分配
         INSERT run_event(..., seq)
       COMMIT
       hub.publish(task_id, event)
```

要求：
- `seq` 在事务内分配，提交后再 publish；否则客户端可能先看到事件、后补历史时查不到。
- 同一 `(taskId, seq)` 唯一索引；重复写入直接幂等返回。
- 事件表 append-only；修正用新事件（`*_updated`），不要原地改历史。

### 2.2 读取路径

```
GET /tasks/{id}/events?after_seq=<seq>&limit=100
  → {items:[{eventId,seq,type,data,createdAt,...}], has_more, nextSeq}

GET /tasks/{id}/stream?after_seq=<seq>
  → Content-Type: text/event-stream
  → Cache-Control: no-cache, no-transform
  → X-Accel-Buffering: no
  → : ping                                     每 15s
  → id: 124
    event: tool.end
    data: {"type":"tool.end","seq":124,...}
```

- SSE 的 `id` 必须等于 `seq`，这样浏览器 `EventSource` 自动重连带 `Last-Event-ID`；用 `fetch` 流则显式传 `after_seq`。
- 不接受“先 `after=0` 全量拉一遍再重连”的客户端；首次就应从 `running.lastSeq` 或 `events` 分页结果接上。
- 服务端对同一 `(taskId, runId)` 做单飞；多标签页共享一个流或由前端选主，避免 N 倍放大。

### 2.3 运行态快照

```json
{
  "taskId": "...",
  "runId": "...",
  "turnId": "...",
  "state": "running",
  "awaiting": false,
  "lastSeq": 339,
  "partialText": "已从上次中断处继续…",
  "partialThinking": "…",
  "startedAt": "2026-12-03T11:15:11.904Z",
  "heartbeatAt": "2026-12-03T11:16:40.000Z",
  "endedAt": null,
  "durationMs": null
}
```

- `lastSeq` 是持久事件游标；不要再用 `offset`。
- `partialText` 约定为“截至 lastSeq 的可见正文”；客户端重连时可直接用它重置缓冲，避免半句重复。
- `heartbeatAt`/`endedAt`/`durationMs` 是补齐项；AutoInsight 没有。

## 3. 事件状态机

```
queued
  ├─ run.start ─────────────→ running
  │                            ├─ awaiting=true ──→ awaiting ──→ running
  │                            ├─ run.completed ──→ completed
  │                            ├─ run.failed ─────→ failed
  │                            └─ run.cancelled ──→ cancelled
  └─ run.failed ────────────→ failed
```

步骤/工具必须成对：
- `step.start(stepKey, attempt)` ↔ `step.end(stepKey, attempt, status)` / `step.error(...)`
- `tool.start(toolCallId, attempt)` ↔ `tool.end(toolCallId, attempt, status, count, resultRef, durationMs)`

终态判定：`state ∈ {completed, failed, cancelled}` **且** `lastAppliedSeq >= lastSeq`。两个条件缺一不可；抓包中 `state` 与 `lastSeq` 是分两次读取的，单看任意一个都会误判。

## 4. 客户端伪代码

```ts
type Cursor = { taskId: string; lastAppliedSeq: number };

async function attach(taskId: string, cursor: Cursor) {
  const running = await getRunning(taskId);
  if (isTerminal(running.state)) {
    await backfill(taskId, cursor, running.lastSeq);
    return finish();
  }
  if (running.partialText && cursor.lastAppliedSeq < running.lastSeq) {
    resetVisibleText(running.partialText);      // 约定覆盖到 lastSeq
    cursor.lastAppliedSeq = running.lastSeq;
  }
  const es = openSSE(`/tasks/${taskId}/stream?after_seq=${cursor.lastAppliedSeq}`);
  es.onmessage = e => {
    const ev = JSON.parse(e.data);
    if (ev.seq <= cursor.lastAppliedSeq) return;                // 幂等丢弃
    if (ev.seq > cursor.lastAppliedSeq + 1) {                   // 空洞
      buffer(ev); void backfillThenFlush(taskId, cursor);
      return;
    }
    apply(ev);
    cursor.lastAppliedSeq = ev.seq;
    persist(cursor);
  };
  es.onerror = () => reconnectWithBackoff(taskId, cursor);
}
```

`backfill` 用 `events?after_seq=<lastAppliedSeq>&limit=100` 循环到 `has_more=false`；补完后按 seq 合并缓冲，再重新打开 live 流。

## 5. 超时与降级参数

| 参数 | 值 | 判定 | 说明 |
|---|---|---|---|
| 服务端心跳 | 15s | 推断 | 低于常见 30–60s 网关空闲阈值 |
| 客户端可疑 | 45s | 推断 | 连续 3 次心跳未到 |
| 客户端判死 | 60s | 推断 | 前序观察；本次未复现 |
| 重连退避 | 0.5/1/2/4/8s，上限 15s + 抖动 | 推断 | 避免重连风暴 |
| SSE 失败切轮询 | 连续 3 次 | 推断 | 与 AutoInsight 1.5s 轮询配合 |
| 运行中轮询 | 1.5s | 推断 | 仅降级时 |
| 空闲全局轮询 | 20s | 推断 | 仅降级时 |
| 事件分页 | 100 条/页 | 实测 | AutoInsight 用 100 |
| 单飞 | 每 (taskId,runId) 1 条 | 推断 | 防多标签页放大 |

## 6. 观测指标

- `stream_connect_total / stream_reconnect_total`：重连率异常说明心跳或代理有问题。
- `stream_gap_total`：客户端发现 seq 空洞的次数。
- `event_duplicate_dropped_total`：按 seq 丢弃的重复事件数。
- `backfill_events_total / backfill_duration_ms`：补历史成本。
- `heartbeat_miss_total`：心跳丢失。
- `run_duration_ms`、`step_duration_ms`、`tool_duration_ms`：反向约束补齐后的核心收益。
- `poll_fallback_total`：降级触发次数。

## 7. 已知缺口

- 没有服务端源码，无法确认 `seq` 分配、事务边界、单飞与背压实现。
- 没有多端并发、慢客户端、代理超时、断网恢复的实验数据。
- 只有一个任务、一个账号、一个浏览器环境；结论按“协议级”使用，不要外推到容量与性能。
