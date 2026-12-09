# 抓包方法与局限

## 1. 目标与环境

- 目标：弄清 AutoInsight 的任务执行、流式事件、断线续看、运行态与历史回放机制。
- 站点：`https://car.autoinsight.site`（生产）。
- 任务：`c9142026-aae6-4975-85ea-39a6594e7390`（竞品对标，目标车型埃安 Ray7）。
- 时间：2026-12-03，约 18:25–19:20（Asia/Shanghai）。
- 环境：Windows + Chrome 155 + `playwright-core` 持久化上下文（复用登录态），CDP `Network` 域。
- 原则：只读观察；除抓包脚本自身发起的探测外，不修改任务数据；不在文档中保留可用凭据。

## 2. 做法

### 2.1 网络记录

- `page.on('request'/'response')` 记录 `/api/v1/` 请求、方法、状态、content-type、脱敏后的头、POST body。
- CDP `Network.requestWillBeSent` 标记 SSE 请求；`Network.dataReceived` 记录每个字节块与相邻间隔（`sinceLastMs`）。
- CDP `Network.eventSourceMessageReceived` 尝试解析 SSE 事件（本次站点用 `fetch` 流，未触发 EventSource 事件，最终以自建 `fetch` reader 为准）。
- 对非流式响应读取 body 落盘；SSE 响应不读 body，避免和页面争抢流。

### 2.2 主动探测

在登录态下用页面内 `fetch` 调：

- `GET /api/v1/tasks/{id}/session`：会话快照。
- `GET /api/v1/tasks/{id}`：任务行。
- `GET /api/v1/tasks/{id}/running`：运行态。
- `GET /api/v1/tasks/{id}/events?after_seq=0&limit=200`：历史事件形状。
- `GET /api/v1/tasks/{id}/stream?after=0`：自建 reader 采集原始 SSE 60–90s，记录每个 chunk 的到达时间。
- `POST /api/v1/tasks/`：建任务分支（成功/校验失败）。
- `POST /api/v1/tasks/{id}/presence`：页面可见性上报。

### 2.3 为什么能证明“续流”

- 打开任务时 `running` 返回 `state=running, offset=7413, lastSeq=339`。
- 页面随后发起 `GET /stream?after=7591`（前端自己的流），说明它从接近当前偏移的位置续接，而不是从 0 重放。
- 最终 `running` 返回 `state=completed, offset=0, lastSeq=345`，任务正常收尾。
- 同一任务在多个独立浏览器会话之间持续运行，证明任务不依赖页面生命周期（“杀进程”动作本身未做专门实验）。

## 3. 文件说明

| 文件 | 内容 | 用途 |
|---|---|---|
| `capture.js`（输出未收录） | 首次登录、探测 session/task/running/events、自建 SSE 30s | 方法参考；其 `log.jsonl` 含登录请求，已排除 |
| `capture2.js` | 页面内发送“继续”，抓 `chat/completions` SSE 字节节奏 | 证明执行轮是 POST SSE；测静默间隔 |
| `capture3.js` | 打开运行中任务，抓 `running`、`stream?after=0`、`events` | 证明续流、运行态字段、双游标 |
| `capture4.js` | 分页拉 `events`、拉 `session`、探测 `todos/running`、自建 SSE 90s | 证明分页、快照结构、终态 |
| `capture5.js` | 单独发 `POST /tasks/`（无头探测） | 建任务端点/字段校验；成功响应未落盘 |

## 4. 脱敏与完整性

- 请求头 `Authorization/Cookie/Set-Cookie` 在采集时已截断为 `前 10 字符...<redacted len=N>`。
- 证据入库时替换了账号邮箱、显示名、user_id 三处 PII；其余字节未改。
- `log.jsonl`（capture1 输出）包含明文登录请求，**未收入包内**。
- 所有证据文件 SHA256 见 `evidence/README.md`。

## 5. 局限（必须知道）

1. **只有一个任务、一个账号、一个浏览器**；没有多端并发、慢客户端、断网、代理超时实验。
2. **没有服务端代码**；`seq` 分配、事务、单飞、背压均为推断，不能当成实现事实。
3. **五个点未留直接证据**：
   - 建任务成功 201（只留下 422 校验失败分支）；
   - SSE 不可用时 1.5s 轮询；
   - 全局 `running` 20s 轮询；
   - 客户端 60s 无字节判死；
   - 专门“杀浏览器”实验（跨会话存续是实测，杀进程动作不是）。
   以上在正文均标为 `[推断]`，落地前按 `SKILL.md` 第 7 节复验。
4. **时间字段受限**：事件 `createdAt` 只有 `HH:MM:SS`，无法用抓包时间反推服务端耗时；本包不提供任何耗时结论。
5. **抓包脚本自身会产生流量**：`x-capture-trace: self-attach` 的流是观测工具发的，不是产品行为；不要把它算成产品缺陷。

## 6. 复现步骤（谨慎）

前提：你有权访问目标站点与账号；生产抓包可能产生任务与积分消耗，先确认。

1. 安装 `playwright-core`，使用独立 profile 目录，不要提交 profile。
2. 运行 `node capture3.js`，等待登录态可用。
3. 打开目标任务，记录 `running` 与 `stream` 请求。
4. 用 `verify_evidence.js` 复算事件数、seq 连续性、静默间隔、快照结构。
5. 结束后删除 profile 与临时任务；不要把 token、cookie、账号信息写入任何文档。

不建议在未授权环境重放建任务/发消息请求；如需复验 201，请在测试环境做。
