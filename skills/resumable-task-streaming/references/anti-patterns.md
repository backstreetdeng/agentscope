# 反向约束：不采纳 + 原因

以下每一条都来自抓包或由抓包直接推导。**不要因为 AutoInsight 这么做就跟着做。**

## A1. 只有秒级时间戳，没有耗时字段（已知问题）

**不采纳**：事件 `createdAt` 只有 `HH:MM:SS`，没有日期、时区、毫秒；运行态只有 `startedAt`，没有 `endedAt/durationMs`。

**证据**：
- 345 条持久事件，`createdAt` 全部匹配 `^\d{2}:\d{2}:\d{2}$`，仅 134 个不同值（`evidence/events_pages.json`，复算见 `verify_evidence.js`）。
- `running0` 字段：`state/offset/lastSeq/startedAt/partialText/partialThinking/awaiting/turnId`；`running1` 完成态没有结束时间。

**原因**：
- 算不出单步、单工具、单次模型调用的耗时，无法做 SLA、瓶颈定位、超时预算。
- 跨天/跨时区无法排序；同一秒内多条事件只能靠 seq。
- 前端只能用本地时钟估算，时钟漂移会污染统计。

**替代**：
- 事件：`createdAt` 用 ISO8601 UTC 毫秒。
- 步骤/工具：`startedAt / endedAt / durationMs`，服务端计时。
- 运行态：`endedAt / durationMs`，与 `state` 一起返回。

## A2. 证据条数塞在文案里（已知问题）

**不采纳**：工具结束事件用 `summary: "命中 10 条"` 表达结果规模。

**证据**：`events_pages.json` seq=100，`skill.tool.end.data.summary = "命中 10 条"`；同事件只有 `status/result_ref`，没有 `count`。

**原因**：
- 不可机读；覆盖判定、回执校验、看板聚合只能靠正则猜文案。
- 中英文/单复数/“约 10 条”“10+ 条”一变就解析失败。
- 文案是展示层，不应承担事实层职责。

**替代**：
```json
{
  "status": "completed",
  "count": 10,
  "resultRef": {"method":"GET","url":"/api/v1/skills/tools/kb_search/results/rs_ae75"},
  "errorCode": null,
  "retryable": false,
  "durationMs": 1720
}
```
`summary` 可保留，但只能做展示；验收器读 `count/resultRef/status`。

## A3. 没有空闲心跳（已知问题）

**不采纳**：长连接空闲期完全不发字节，也没有 `: ping` 注释帧。

**证据**：
- `raw_sse.txt`：3,694 个 `data:` 帧，**0 个**注释/心跳行。
- 执行轮 SSE 最大静默 7,827ms（`log2.jsonl:690`，`sinceLastMs=7827`）。
- 响应头有 `cache-control: no-cache, no-transform`，但未见 `X-Accel-Buffering`。

**原因**：
- nginx/网关/企业代理常按 30–60s 空闲断链；断链后客户端只看到“卡住”。
- 客户端无法区分“模型在思考”与“连接已死”，只能靠超时硬判。
- 移动网络/NAT 回收长连接后，服务端可能还以为在推。

**替代**：
- 服务端每 15s 发 `: ping`（注释帧），不占 `seq`。
- 响应头显式：`Cache-Control: no-cache, no-transform`、`X-Accel-Buffering: no`、`Connection: keep-alive`。
- 客户端 45s 可疑、60s 无字节判死并重连；重连前先读 `running`。

## A4. 字节偏移 + 完成态 offset=0（双游标冲突）

**不采纳**：实时流用 `stream?after=<字节偏移>`，运行态同时返回 `offset` 与 `lastSeq`；完成后 `offset=0`、`lastSeq=345`。

**证据**：
- `log3.jsonl:20`：`state=running, offset=7413, lastSeq=339`。
- `log3.jsonl:122`：前端重连用 `stream?after=7591`（字节偏移，不是 seq）。
- `log3.jsonl:649`：`state=completed, offset=0, lastSeq=345`。

**原因**：
- 两个游标两张皮：offset 只对当前执行轮有效，完成后归零；lastSeq 是任务级持久游标。调用方很容易拿 offset 当“已读位置”，结果完成态误判为 0。
- 字节偏移无法跨编码/压缩/重放稳定；换连接、换代理可能对不上。
- 无法用 `Last-Event-ID` 做浏览器原生重连。

**替代**：
- 唯一游标 `seq`；SSE 每帧 `id: <seq>`；重连 `Last-Event-ID` 或 `after_seq`。
- `running` 只返回 `lastSeq`；如必须保留 `offset`，标注 deprecated，且不得作为客户端状态。

## A5. 把业务 key 当幂等键

**不采纳**：`skill.tool.start/end` 的 `key` 看起来像 ID，但同一个 key 会重复出现。

**证据**：
- 22 组重复逻辑 key；`skill.research.sources|benchmark-sources` 31 次、`skill.interaction|progress` 61 次、`skill.step.start|plan` 5 次。
- 唯一 key 的工具 start/end 各 77 个，但按事件计数是 78/79——重复 key 造成的“看似丢一对”。

**原因**：用 key 做幂等会吞掉重跑/重试事件；用 key 做状态机会把两次 attempt 混成一次。

**替代**：幂等键用 `seq`（或 `eventId`）；`key` 只做逻辑分组；重跑加 `attempt` 或 `runId`。

## A6. 快照一次返回 2.39MB

**不采纳（作为常态接口）**：`session` 一次返回 `chatHistory + events + artifacts`，本次 345 条事件、8 条对话、1 个产物，响应约 2.39MB。

**证据**：`session_full.txt` 顶层含 `chatHistory(8)/events(345)/artifacts(1)`；`status` 记录响应长度 2,388,483 字节。

**原因**：
- 冷启动可用，但每次刷新都拉全量会放大带宽与内存。
- 事件越多越慢，无法做增量。
- 与 `events?after_seq` 分页职责重叠。

**替代**：
- `session` 只返回轻量元数据 + 最近 N 条 + `lastSeq`；历史走 `events` 分页。
- 支持 `session?since_seq=<seq>` 做增量；超过阈值强制分页。

## A7. `type` 与 `data.object` 冗余

**不采纳**：持久事件同时有顶层 `type` 和 `data.object`，值相同。

**证据**：`events_pages.json` 第 1 条：`type:"chat.message.user"`，`data.object:"chat.message.user"`。

**原因**：两处写入容易漂移；消费方不知道以哪个为准。

**替代**：只保留 `type`；如为兼容保留 `object`，在契约里声明 `type` 为唯一权威，`object` 只读镜像。

## A8. 缺 attempt/runId，重跑会覆盖状态

**不采纳**：步骤只靠 `key` 标识，重跑时 `step.start` 再次出现，没有 `attempt`。

**证据**：`step.start|plan` 出现 5 次、`step.end|plan` 4 次；另有 1 次 `step.error`（key=`workflow`）；第二轮 `chapter-c1` 重跑。

**原因**：状态机无法区分“第一次失败后重试”与“同一 key 的重复投递”；前端进度条可能回退或卡住。

**替代**：`(runId, stepKey, attempt)` 唯一；`step.start/end` 都带 attempt；重跑发新 attempt，不覆盖旧记录。

## A9. 用 query 参数而不是 Last-Event-ID

**不采纳（作为唯一手段）**：SSE 用 `?after=7591`，请求头没有 `Last-Event-ID`。

**证据**：`log3.jsonl:22/122` 的 `sse_open.headers` 只有 `Accept: text/event-stream`、`Authorization`，无 `Last-Event-ID`。

**原因**：浏览器原生 `EventSource` 自动重连只会带 `Last-Event-ID`，不会改 query；只能自己实现重连。自己实现没问题，但不要把它当成“标准续流”。

**替代**：SSE 帧写 `id: <seq>`；同时支持 `Last-Event-ID` 与 `after_seq` 两种入口，二选一即可。

## 不要误伤：这些不是反模式

- **增量不落库**：这是优点，不是缺点。实时 delta 只走流、终态落库，避免库膨胀。
- **session 快照**：冷启动有用，问题只在“当轮询接口用”。
- **presence 上报**：端点本身合理，问题在语义未定义。
- **工具 start/end 成对**：结构合理；问题只在 key 非唯一。

## 使用方式

新模块接入前，把本文件当 checklist 过一遍：
1. 有没有把耗时/条数/错误码写进文案？
2. 有没有用字节偏移或本地内存当游标？
3. 有没有心跳与判死？
4. 有没有用业务 key 做幂等？
5. 有没有把快照当轮询？
6. 重跑有没有 attempt/runId？

六项全过，再谈 UI 和性能。
