# 落地手册：把协议接进现有模块

目标：不改业务逻辑，只加一层“可恢复的执行通道”。按顺序做，每步可独立验收。

## 0. 先定契约（半天内可完成）

冻结以下字段，后续不再改名：

```json
{
  "eventId": "uuid",
  "taskId": "uuid",
  "runId": "uuid",
  "turnId": "uuid",
  "seq": 1,
  "type": "tool.end",
  "stepKey": "research-c1",
  "toolCallId": "research-c1.tool-11",
  "attempt": 1,
  "data": {
    "status": "completed",
    "count": 10,
    "resultRef": "rs_ae75",
    "errorCode": null,
    "retryable": false,
    "durationMs": 1720
  },
  "createdAt": "2026-12-03T11:16:35.123Z",
  "schemaVersion": 1
}
```

硬约束：
- `seq` 任务级单调递增，永不重置；唯一索引 `(taskId, seq)`。
- `type` 唯一权威；不要同时写 `object` 与 `type`。
- 时间一律 ISO8601 UTC 毫秒。
- 工具/步骤结果必须有 `status/count/resultRef/durationMs`；文案不参与验收。

## 1. 服务端：事件存储

### 1.1 表

```sql
CREATE TABLE run_event (
  task_id      TEXT NOT NULL,
  seq          BIGINT NOT NULL,
  event_id     TEXT NOT NULL,
  run_id       TEXT NOT NULL,
  turn_id      TEXT NOT NULL,
  type         TEXT NOT NULL,
  step_key     TEXT,
  tool_call_id TEXT,
  attempt      INT  NOT NULL DEFAULT 1,
  data         JSONB NOT NULL,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  duration_ms  INT,
  schema_version INT NOT NULL DEFAULT 1,
  PRIMARY KEY (task_id, seq),
  UNIQUE (event_id)
);
CREATE INDEX ON run_event (task_id, run_id, type);
```

### 1.2 追加事件

```python
def append_event(task_id, run_id, turn_id, type, data, **cols):
    with db.transaction():
        seq = db.scalar(
            "SELECT COALESCE(MAX(seq),0)+1 FROM run_event WHERE task_id=%s FOR UPDATE",
            task_id,
        )
        db.execute("INSERT INTO run_event(...) VALUES (...)", seq=seq, ...)
    hub.publish(task_id, {"seq": seq, "type": type, "data": data, ...})
    return seq
```

注意：
- **先提交再发布**；否则客户端收到 live 帧、回查历史时可能查不到。
- 同一 `(taskId, seq)` 冲突时按幂等处理：查已有 event 返回，不重复 publish。
- 事件表 append-only；修正用 `*_updated` 新事件，不改历史。

### 1.3 运行态

```sql
CREATE TABLE run_state (
  task_id     TEXT NOT NULL,
  run_id      TEXT NOT NULL,
  turn_id     TEXT NOT NULL,
  state       TEXT NOT NULL,          -- queued/running/awaiting/completed/failed/cancelled
  awaiting    BOOLEAN NOT NULL DEFAULT false,
  last_seq    BIGINT NOT NULL DEFAULT 0,
  partial_text     TEXT NOT NULL DEFAULT '',
  partial_thinking TEXT NOT NULL DEFAULT '',
  started_at  TIMESTAMPTZ,
  heartbeat_at TIMESTAMPTZ,
  ended_at    TIMESTAMPTZ,
  duration_ms INT,
  PRIMARY KEY (task_id, run_id)
);
```

每写一条事件，同一事务更新 `last_seq`（或由事件表 MAX 派生）；`partialText` 定期 checkpoint，不要求每条 delta 都写。

## 2. 服务端：SSE 网关

```python
async def stream(task_id, after_seq):
    headers = {
        "Content-Type": "text/event-stream; charset=utf-8",
        "Cache-Control": "no-cache, no-transform",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    }
    async with sse_response(headers) as resp:
        last_ping = now()
        async for ev in merge(backfill(task_id, after_seq), hub.subscribe(task_id)):
            if ev.seq <= after_seq:
                continue
            await resp.send(f"id: {ev.seq}\nevent: {ev.type}\ndata: {json(ev)}\n\n")
            after_seq = ev.seq
            if now() - last_ping > 15:
                await resp.send(": ping\n\n")
                last_ping = now()
```

要求：
- 回放 + 订阅之间不能有缝：先订阅、再回放，按 seq 去重。
- 慢客户端要有背压：缓冲区超限直接断开，让客户端重连续传，不要无限堆积。
- 同一 `(taskId, runId)` 单飞；多标签页由前端选主或共享 BroadcastChannel。

## 3. 客户端：游标与恢复

```ts
const KEY = `cursor:${taskId}`;

async function boot(taskId: string) {
  const running = await api.getRunning(taskId);
  let lastApplied = Number(localStorage.getItem(KEY) || 0);

  if (isTerminal(running.state)) {
    await backfill(taskId, lastApplied, running.lastSeq);
    return done();
  }

  if (running.partialText && lastApplied < running.lastSeq) {
    render.replaceText(running.partialText);   // 约定覆盖到 lastSeq
    lastApplied = running.lastSeq;
  }

  await backfill(taskId, lastApplied, running.lastSeq); // 补齐可见历史
  openStream(taskId, lastApplied);
}
```

要点：
- `localStorage` 只存 `lastAppliedSeq`，不存字节数。
- 收到 `seq <= lastApplied` 直接丢；`seq > lastApplied+1` 先补洞。
- 重连前必须再读 `running`；不要用本地状态覆盖服务端终态。
- 页面隐藏时断流、可见时重连；`presence` 只做提示，不作为唯一判据。

## 4. 模块映射

### 4.1 市场预测（forecast-engine）

| 现有阶段 | 事件 | 结构化结果 |
|---|---|---|
| 取数/特征 | `step.start/end`、`tool.start/end` | `rows`, `date_range`, `source`, `durationMs` |
| 模型拟合 | `step.*` | `model`, `horizon`, `mape`, `n`, `durationMs` |
| 回测 | `step.*`、`interaction` | `fold`, `mape`, `coverage`, `wape` |
| 报告 | `report.chapter`、`artifact` | `artifactId`, `format`, `bytes` |

复用：任务/执行解耦、seq 游标、运行态快照、artifact 事件。
改造：预测指标必须结构化，不能只写“效果不错”；长任务每个阶段发心跳。

### 4.2 情报采集

| 现有动作 | 事件 | 结构化结果 |
|---|---|---|
| 来源开始 | `step.start(source)` | `source`, `url`, `attempt` |
| 抓取 | `tool.start/end` | `count`, `urlsRef`, `errors[]`, `httpStatus`, `durationMs` |
| 清洗/入库 | `step.*` | `inserted`, `updated`, `skipped`, `dedupeKey` |
| 汇总 | `artifact` | `artifactId`, `rows`, `sources` |

复用：双通道、分页补历史、幂等 seq、presence。
改造：去重键用 `(taskId, source, urlHash)`，不要用 `key`；失败源单独事件，不阻塞其他源。

### 4.3 竞品对标

| 现有 DAG | 事件 | 结构化结果 |
|---|---|---|
| 识别/锁池 | `step.*`、`tool.*` | `models[]`, `receipts[]` |
| 分板块取证 | `step.start(board)`、`tool.*` | `receipt_id`, `source`, `count`, `status` |
| 验收 | `interaction`/`step.error` | `passed`, `blocked`, `gaps[]` |
| 成稿 | `report.chapter`、`artifact` | `artifactId`, `chapters`, `bytes` |

复用：已有 DAG 的 step/tool 语义直接映射；`receipt_id` 放 `data`。
改造：把“命中 10 条”改成 `count=10 + resultRef`；把字节偏移/前端内存游标换成 seq。

## 5. 迁移步骤

1. **加字段**：`seq/runId/turnId/attempt/createdAt(ms)/durationMs`，旧字段保留。
2. **加索引**：`(task_id, seq)` 唯一；`event_id` 唯一。
3. **加 SSE `id:`**：先双写 `id` 与旧 query 游标。
4. **客户端切 seq**：新客户端只读 `after_seq`；旧客户端继续用旧路径。
5. **观测一周**：对比 `gap/duplicate/reconnect`；无异常后删旧游标。
6. **补终态**：`endedAt/durationMs` 写入运行态；补历史数据只在报表层估算，不回填事件。

不要第一天删旧字段；不要为了“统一”重写历史事件。

## 6. 测试矩阵

| 编号 | 场景 | 通过标准 |
|---|---|---|
| T1 | 建任务参数非法 | 422；合法返回 id |
| T2 | 运行 1 万条事件 | seq 连续；重复投递不重复应用 |
| T3 | 运行中杀客户端 30s 后重开 | 从 lastSeq 续上；正文无重复/缺口 |
| T4 | 终态但尾部未到 | 不显示完成；补齐后收口 |
| T5 | 空闲 30s | 收到心跳；60s 判死只重连一次 |
| T6 | 禁用 SSE | 3 次失败内切轮询；恢复后切回 |
| T7 | 工具结束 | 有 count/resultRef/status/durationMs |
| T8 | 跨天运行 | 时间排序正确；durationMs 可算 |
| T9 | 快照超阈值 | 自动改分页；P95 体积达标 |
| T10 | 多标签页 | 单飞；重复流为 0 |

## 7. 上线前检查

- [ ] SSE 帧带 `id: <seq>`，且与事件表 seq 一致。
- [ ] `running.lastSeq` 与事件表 MAX(seq) 同源。
- [ ] 心跳 15s；`X-Accel-Buffering: no`。
- [ ] 工具结果有 count/resultRef/status/durationMs。
- [ ] 时间 ISO8601 UTC 毫秒。
- [ ] 重跑有 attempt/runId。
- [ ] 幂等键是 seq/eventId，不是 key。
- [ ] `session` 不返回全量 345 条级历史（或明确标注冷启动专用）。
