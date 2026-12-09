# INTEL-001 · 产业情报数据底座 MVP

> 立项：2026-12-04（用户确认编号 INTEL-001，目录 `forecast-engine/share-files/tasks/INTEL-001/`，A 方案）
> 规划依据：[docs/industry-intel-mvp-plan-20261204.md](../../../../docs/industry-intel-mvp-plan-20261204.md)
> 当前执行：TRAE（V2.0 轮班接力）
> 状态：2026-12-06 「明天可用」链路落地——语义槽位 + DAG 八节点 + 门禁 + 一句话查询 + 卡片真实状态 + 四源监控 + 08:30 调度；定位修订为「情报中心」（结构化+非结构化，按主题+来源聚合，统一条目 schema）；深度分级/EAFO/三线入库延后

## 1. 范围

只做 MVP 最小闭环：政策线（只落盘/只读，不写库）、情报线（车质网投诉 + CnEVPost 线索）、两个必做只读探测（召回中心 DPAC、出海源）。复用现有采集脚本与去重，不新建第二套采集器、不新建数据库、不做门户导入、不改竞品对标/市场预测代码。

## 2. 本轮只读核实结论（决定实现口径）

| 项 | 结论 | 证据 |
|---|---|---|
| `forecast_engine.events_export` | **不是表**，是导出管线标识（`forecast-engine/events/export_events.py`）；vectordb 无 `forecast_engine` schema、无同名表 | 实查 146 库 + 代码 |
| 该管线是否读 `policy_event` | **不读**，只读 `coefficient_source.json` 指定的 source_table、并从 `policy_document` 取证据 | `export_events.py:117/233` |
| `benchmark_policy_documents` | **不是表**，是工具函数名，实读 `external_data.policy_document` | `tools/benchmark_policy_tools.py:192` |
| `external_data.policy_document` | 1,151 行；national 112 / province 1,039；2022-01-07~2026-11-19（national 截止 2026-09-12） | 实查 2026-12-04 |
| `external_data.policy_event` | 39 行，全部 `unreviewed`、`in_forecast=0`；发布 2022-01-21~2026-09-12；全 national；**无生产读者** | 实查 2026-12-04 |
| 预测实际读什么 | `external_data.exo_event_multiplier`（59 行，version=`p1-2026-11-23`）；政策采集**不会自动进预测** | CHRONOS-009 |
| `public.policy_record` | 1,134 行、32 省、2023-01-01~2026-10-10（已过期） | 实查 2026-12-04 |
| `public.policy_documents` | 14 行，疑似遗留未登记 | 实查 2026-12-04 |

### 2.1 登记错误（只记录，不手改 DATA-STATUS.md）

1. 数据源卡 `policy_event` 的 `consumed_by=events_export` 不实：`export_events.py` 不读 `policy_event`。
2. `DATA-STATUS.md` 中 `policy_event` 的时间范围取 `updated_at`（2026-11）而非 `publish_date`（2022-01-21~2026-09-12）。
3. `policy_record` 的「覆盖车型数 32」实为省份数（32 省）。

处理方式：`DATA-STATUS.md` 由 `python scripts/data_pipeline.py status --write` 从 `external_data.data_source_card` 自动生成，**不手改**；上述错误待按 `card_seed.py` 生成链修正，本轮只记录于本文件与规划文档 §8。

## 3. 文件清单（本轮改/新增）

| 文件 | 动作 | 说明 |
|---|---|---|
| `docs/industry-intel-mvp-plan-20261204.md` | 修改 | 修正政策线证据表、消费回执口径，纳入召回/出海必做 |
| `forecast-engine/share-files/tasks/INTEL-001/TASK.md` | 新增 | 本文件 |
| `forecast-engine/share-files/TASKS.md` | 修改 | 新增 INTEL-001 索引行 |
| `scripts/industry_intel_mvp.py` | 新增 | MVP 串联脚本：政策线 + 情报线，产出 INDEX/台账/run json |
| `scripts/intel_source_probe.py` | 新增 | 只读源探测：DPAC 召回 + 海关总署 / NHTSA / EU Safety Gate |
| `forecast-engine/share-files/weknora-inbox/<YYYYMMDD>/` | 生成产物 | INDEX.md、leads.csv、policy-review.csv、mvp-run-*.json、probe-*.json |

不改：`collect_weknora_intel.py`、`policy_collect.py`、`weknora_intel_sources.json`、`DATA-STATUS.md`、`card_seed.py`、`consumers.py`、竞品对标与市场预测代码。

## 4. 实施步骤

- [x] S1 只读核实两张政策表与消费方（已完成，见 §2）
- [x] S2 修正规划文档政策线证据表与验收口径
- [x] S3 建任务目录与 TASK.md
- [x] S4 同步 TASKS.md 索引
- [x] S5 写 `scripts/industry_intel_mvp.py`（政策线 + 情报线 + L1/L2/L3 建议等级 + 产物）
- [x] S6 写 `scripts/intel_source_probe.py`（DPAC 召回、海关总署、NHTSA、EU Safety Gate）
- [x] S7 实跑只读探测并记录结果（见 §9.2）
- [x] S8 实跑一轮 MVP，校验产物（见 §9.1）
- [x] S9 召回线（总局主站路径）+ 出海线（仅 NHTSA）接入脚本并实跑（见 §9.3）
- [x] S10 按用户五步要求重做落地执行方案（[MVP执行方案-20261204.md](MVP执行方案-20261204.md)），含召回中心 jpaas 接口验证与原探测结论修正
- [x] S11 召回线代码切换到 jpaas 接口并实跑验证（见 §9.5）
- [x] S12 清洗与入库链路实操落地（§9.6），清洗标准判据落入执行方案 §5.1

## 5. 源清单与探测计划

| 源 | 主题 | 方式 | 状态 |
|---|---|---|---|
| 中国政府网部门文件检索 | 政策 | 复用 `policy_collect.py --since 7d --database off` | 已实测（2026-11-19） |
| 北京/上海/广东政务公开 | 政策 | 同上（html_list） | 已实测（2026-11-19） |
| 车质网 12365auto | 投诉线索 | 复用 `collect_weknora_intel.py --sources 12365auto` | 已实测（2026-12-03） |
| CnEVPost | 竞品线索 | 复用 `collect_weknora_intel.py --sources cnevpost` | 已实测（2026-12-03） |
| 市场监管总局缺陷产品召回中心 `dpac.samr.gov.cn` | 召回（必做） | 只读探测 | **不可用**：DNS 无法解析（curl 6），历史 https 握手 SSL EOF |
| 市场监管总局主站召回栏目 `www.samr.gov.cn` | 召回（替代路径） | 首页召回模块 + 公告详情 | **可用**：首页列出 5 条最新召回，详情页含召回编号/发布时间/数量 |
| 召回中心新域名 `www.samrdprc.org.cn` | 召回（**升级为主路径**） | `/zhxx/jdczh/jdczh/` 栏目 jpaas 接口 | **可用**（2026-12-04 验证：HTTP 200、success:true、page1=11-20 批 / page2=11-04 批，分页生效；需过滤 `/fzlm/` 侧栏链接。原「仅 VIN+验证码」结论只适用于 `/qczh/` 栏目） |
| 海关总署（汽车出口） | 出海（必做） | 只读探测 | **不可用**：HTTP 412（反爬）+ HTTPS 证书链不受信 |
| 中汽协 `caam.org.cn` | 出海（替代路径） | 只读探测 | **不可用**：http 超时、https 连接超时（当前网络不可达） |
| NHTSA（美国召回/缺陷） | 出海（备选） | 公开 API | **可用**：`api.nhtsa.gov` 返回 200/JSON（字段待人工确认） |
| ACEA `acea.auto` | 出海（替代路径） | 只读探测 | **不可用**：首页与出口事实页均 HTTP 520 |
| EAFO `alternative-fuels-observatory.ec.europa.eu` | 出海（替代路径） | 只读探测 | **页面可访问，结构化未验证**：未见 CSV/API 直链，数据在交互看板 |
| EU Safety Gate | 出海（必做） | 页面 + 公开接口 | **不可用**：页面为前端壳；`/public/api/notification/*` 返回 HTTP 460 未授权 |

探测规则：每源只发 1–2 个只读请求，记录 HTTP 状态、是否可解析、可用数据字段；失败写原因，不重试轰炸，不拿替代源冒充。

## 6. 验收

| # | 验收项 | 判据 |
|---|---|---|
| 1 | 产物齐全 | 当日 `INDEX.md`、`leads.csv`、`policy-review.csv`、`mvp-run-*.json` 均生成 |
| 2 | 分级 | 逐条给 L1/L2/L3，`final_tier` 由系统按 AI 规则自动写定；媒体转述不判 L1 |
| 3 | 探测留痕 | DPAC + 3 个出海源各有探测结论；未通写原因，不静默跳过 |
| 4 | 不写库 | 政策线 `--database off`；全程无写库操作 |
| 5 | 口径 | 政策不进预测：产物与文档均不写「政策自动进预测」 |
| 6 | 边界 | 未改共享采集脚本、未动其他任务在途改动、未提交/推送/部署 |

## 7. 不做（本轮）

- 不写 `external_data` / 不写 `public` / 不做门户导入
- 不新建采集器、数据库、页面卡、调度任务
- 不改竞品对标、市场预测代码
- 不提交、不推送、不部署
- 不把投诉算召回、不把未探测源写成可用

## 8. 进度记录

- 2026-12-04：完成 S1–S3；只读核实结论见 §2，登记错误见 §2.1。
- 2026-12-04：完成 S4–S8；脚本与实跑结果见 §9。
- 2026-12-04：完成 S9；召回线/出海线接入并实跑，见 §9.3。

## 9. 实跑结果（2026-12-04）

### 9.1 MVP 一轮（run_id `20261204T113356`）

产物目录：`forecast-engine/share-files/weknora-inbox/20261204/`

| 产物 | 结果 |
|---|---|
| `mvp-index.md` | 已生成（政策线 + 情报线计数与过滤原因） |
| `leads.csv` | 33 条（`12365auto` 25、`cnevpost` 8），等级（AI 判定）全 L2，`final_tier` 已回填 |
| `policy-review.csv` | 未生成（窗口内通过过滤 0 条） |
| `mvp-run-20261204T113356.json` | 已生成，含两条线 returncode 与统计 |
| `INDEX.md` | 采集器自身生成（同日全量重建，未覆盖） |

政策线（`--database off`，`db_off`，未写库）：抓取 37，窗口外 1002，通过 0，过滤 37（未命中纳入规则 21、申报征集名单 13、出口海外 3），失败 0。窗口 2026-11-28~2026-12-04 内无合格新政策，属真实结果，未凑条数。

情报线（7 天窗）：候选 49，抓取 49，合格 33；`cnevpost` 发现 19 / 合格 8（重复 URL 11）；`12365auto` 发现 30 / 合格 25（重复标题 3、非文章 2）。

副作用说明：复用 `policy_collect.py` 会追加其自身 state（`documents.csv`、`rejections.csv`）与本任务输出目录，未写数据库；未改采集脚本与源配置。

### 9.2 只读源探测（两轮）

产物：`outputs/probe-20261204T113346.json`（requests 版）、`outputs/probe-sources-20261204T114755.json`（curl/TLS 版）。

**召回：召回中心 `dpac.samr.gov.cn` 当前不可用，但总局主站路径可用。** 已试入口与失败类型：

| 入口 | 结果 | 失败/证据 |
|---|---|---|
| `https://dpac.samr.gov.cn/` | 不可用 | curl `(6) Could not resolve host`；此前 Python 为 SSL EOF |
| `https://dpac.samr.gov.cn/`（强制 TLS1.2） | 不可用 | 同上，DNS 不解析 |
| `https://www.dpac.samr.gov.cn/` | 不可用 | 连接被重置（10054） |
| `https://www.samr.gov.cn/` 首页召回模块 | **可用** | 200，匹配 5 条召回公告链接 |
| `https://www.samr.gov.cn/zw/zh/index.html` 召回栏目页 | 不可用 | 200 但列表由 JS 渲染，静态 HTML 未匹配到条目 |
| 召回公告详情页 | **可用** | 200；提取 `召回编号 E2026M0148V`、`发布时间 2026-11-20 11:50`、`共计 54 辆` |
| `https://www.samrdprc.org.cn/` 新域名 | 站点可用 | 200，含“召回”内容；非车辆召回结构化列表 |
| `/qczh/index.html` 汽车召回栏目 | 不可用（无列表） | VIN 查询 + 滑块验证码，不绕验证码 |
| `http://qxzh.samr.gov.cn/qxzh/qxxxcx/web.jsp` | 不可用 | 301 跳转后证书过期（curl 35 SEC_E_CERT_EXPIRED） |

**出海：无可用结构化源；仅 NHTSA API 可用（美国召回，不是中国出口）。**

| 入口 | 结果 | 证据 |
|---|---|---|
| 海关总署 `customs.gov.cn` / `stats.customs.gov.cn` | 不可用 | HTTP 412（反爬）；HTTPS 证书链不受信（curl 60 / requests SSLError） |
| 中汽协 `caam.org.cn` | 不可用 | http 超时、https 连接超时（当前网络不可达） |
| ACEA `acea.auto` | 不可用 | 首页与 `fact/eu-car-exports/` 均 HTTP 520 |
| EAFO 新域名 | 页面可访问，结构化未验证 | 两个数据页 200，未见 CSV/API 直链 |
| EU Safety Gate 检索页 | 不可用 | 200 但仅前端壳（约 2KB） |
| EU Safety Gate 公开接口 | 不可用 | `/public/api/notification/list`、`/search` 均 HTTP 460「not authorized」 |
| NHTSA `api.nhtsa.gov` | 可用（非中国出口） | 200/JSON，Tesla 2024 返回 5 条召回 |

结论：召回可用路径是**总局主站首页召回模块 + 公告详情**（限首页最新条目，需按日复查）；出海目前**没有可用的中国出口结构化数据源**，不拿他国数据代替、不估算；EU 结构化列表未取得。

### 9.3 召回线 + 出海线接入（run_id `20261204T142214`）

脚本改动：`scripts/industry_intel_mvp.py` 新增 `http_get`/`strip_tags`/`parse_recall_detail`/`run_recall`/`run_export`；`write_index` 扩为四线汇总；main 新增 `--skip-recall --skip-export --recall-max(默认5) --http-timeout(默认20)`，`--no-index` 时不重写索引。`py_compile` 通过。

实跑产物（`weknora-inbox/20261204/`）：

| 产物 | 结果 |
|---|---|
| `recall.csv` | 5 条，全 L1（召回编号+发布时间齐全），`final_tier` 由 AI 判定回填 |
| `mvp-detail-recall-*.json` × 5 | 每条详情页正文前 6000 字，编号/时间/数量/缺陷/措施可人工复核 |
| `export.csv` | 9 条全 L2（Polestar 2 → 5，XC40 → 4，Eletre → 0），口径列固定「美国 NHTSA 召回记录，非中国出口量」 |
| `mvp-run-20261204T142214.json` | 含召回/出海概况与产物路径 |
| `mvp-index.md` | 已补召回线/出海线两段（`--no-index` 运行后手工 Edit 插入） |

召回线结果：首页匹配 5 条链接全部解析成功——E2026M0148V 福特F-150（54辆，2026-11-20）、S2026M0151V 捷豹路虎（17辆）、S2026M0149V 奔驰（21639辆）、S2026M0144V 丰田（3085辆，2026-11-13）、S2026M0147V 林肯领航员（2779辆）。CSV 结构化字段目前稳定抽到编号/发布时间/数量/标题；生产者/缺陷/措施等字段正则未命中时留空，原文在详情 JSON 备查。

出海线结果：NHTSA 三组查询全部 OK。已核实接口行为——**对无召回记录的车型返回 HTTP 400 + 合法空 JSON**（`http_get` 已改为保留 HTTP 错误状态码与短 body），Lotus Eletre 2024 即此情况，按「OK 0 条」记录，不算失败也不算数据缺失未验证。

边界：全程只读 HTTP，未写库；未动政策线/情报线逻辑；`parse_recall_detail` 的 subject/defect/measure 抽取规则未对更多样本验证，标「未验证，靠详情 JSON 兜底」。

补充验证：`write_index` 四线渲染用 dummy 数据隔离测试通过（五段齐全；测试脚本用后即清，产物在回收站）。当日 `mvp-index.md` 的召回/出海段因此前 `--no-index` 运行为手工 Edit 插入，内容与渲染模板一致。

### 9.5 召回线切换到召回中心 jpaas 接口（run_id `20261204T145127`）

按用户指示把召回线从总局首页（仅 5 条限口径）切到已验证的 `samrdprc.org.cn` 汽车召回栏目 jpaas 接口（可翻全量历史）。改动：`run_recall` 重写（列表 paramJson 分页→`/zhxx/jdczh/jdczh/art/` 前缀过滤→URL 去重→详情逐条抓取，间隔 0.8s）；`--recall-max` 改 `--recall-pages`（默认 2 页=30 条）；总局首页降级为交叉验证（标题比对）；新增 `prod_date_range` 字段（参照文档句式）。

实跑（前 2 页）：30/30 条去重成功、详情 200；编号/发布时间/数量/生产日期区间均 29/30（唯一缺失为克莱斯勒牧马人行，详情请求 20s 超时，按设计降 L2，其完整正文有前次运行 `S2026M0122V.json` 留档）；交叉验证「首页 5 条，标题比对未覆盖 0 条」。`subject/defect/measure` 正文抽取 0/30（公告为叙述体、无固定标签句式），维持「未验证、靠详情 JSON 兜底」标注。

过程留痕：首次切换跑 `20261204T144839` 因链接正则 `[^"]+/` 不匹配根相对路径得 0 条（已修为 `[^"]*/`，run json 留档）；交叉验证初版按 URL 比对两站域名必然全不匹配（逻辑错误已修为标题比对）。详情 JSON 跨运行累积（当日 58 个），以最新 `recall.csv` 的 URL 列为准。

### 9.7 知识门户真实入库（2026-12-04，用户放行）

按《知识门户-批量入库与九域分类规范》批量入库 API 三步走（[scripts/intel_portal_upload.py](../../../scripts/intel_portal_upload.py)）：批次 `afbc87d0-df13-4572-9fe4-d10d4a73f5a1`（request_id 幂等持久化于 portal-batch-state.json）登记并上传 30/30 成功；轮询至分类全部完成。回读校验（[portal-upload-receipt.json](../../weknora-inbox/20261204/portal-upload-receipt.json) 逐条 verify 字段）：

- 条数 30/30 archived；sha256/字节数/文件名与源文件一致 30/30；
- 分类 `auto_applied` 30/30，目录归属全部落 `/产业情报/质量召回`（正中规范 §5.1 判定：召回公告→quality_recall，未误入政策域）；
- 解析 `engine_status=ready`、`full_complete=true`、可检索 30/30（首轮 23/30，7 篇 WeKnora 解析排队约 3 分钟后全部就绪）；
- 命名按上传文件名（`20261204-samrdprc-<标题slug>.md`）与登记完全一致。

边界：入库为写操作经用户放行执行；采集侧仍只读；未提交。

### 9.8 工作流化 + 网页监控（2026-12-04，三步收尾第 2/3 步）

**工作流**（[scripts/intel_workflow.py](../../../scripts/intel_workflow.py)）：单入口 `run/due/daemon/set/state`；频次按 §4（召回/情报日采、政策/出海周采）；到期判断以 state.json 为准；单步失败重试 2 次（间隔 20s）；幂等=采集 URL 去重+清洗确定性覆盖+入库 request_id/SHA256（重跑同批数据门户返回 duplicate，已实测）；台账 `forecast-engine/temp/intel-workflow/ledger.jsonl` + 状态 `state.json`。四源实跑全 success：召回 30/30/28（2 条为重采集文本漂移、门户按 SHA256 保留首版，属预期）、情报 27、政策 0（窗口无合格，真实结果）、出海 9。

**网页监控**：[integrations/intel_workflow_web.py](../../../integrations/intel_workflow_web.py) + app.py 路由 `GET /api/intel-workflow/status`、`POST /api/intel-workflow/toggle`（toggle/run/daemon_start/daemon_stop）+ 首页【产业情报数据底座】卡片右下【监控】按钮（[intel-workflow-monitor.js](../../../assets/intel-workflow-monitor.js)）弹窗：四信源最近执行/结果/条数/失败原因、逐源启停、立即执行、调度启停。7860 重启实测通过（内置浏览器点击验证+截图见对话）；调度守护进程经 UI 启动并存活（pid 34656，`daemon.pid` 防重复）。

### 9.4 落地执行方案重做（2026-12-04，按用户五步要求）

产出：[MVP执行方案-20261204.md](MVP执行方案-20261204.md)——①P0/P1/P2×层级源清单 ②逐源可用性探测结论（附证据） ③可用源采集方案（参照用户 `执行说明-召回中心汽车召回采集.md` 格式） ④基于实测数据密度的采集频次 ⑤清洗与入库流程（转 md→剔噪去重→门户上传目录命名规则）。

### 9.6 清洗与入库链路实操（2026-12-04，召回线 30 条实跑）

新增 [scripts/intel_clean_ingest.py](../../../scripts/intel_clean_ingest.py)：采集产物（recall.csv + 详情 JSON，按 URL 关联、跨运行取最新）→ 字段规范化（编号大写/数量去逗号/CSV 缺失以原文回填）→ 噪声剔除 R1–R6 → 编号级去重 → md 分层产出（front matter 元数据 + 清洗正文）→ 台账 + dry-run 清单。

可验证结果：

| 项 | 结果 |
|---|---|
| 条数 | 采集 30 → 保留 30、剔除 0（30 条全有原文且编号唯一） |
| 字段完整率 | 编号/时间/数量/生产者 30/30；缺陷 27/30；措施 21/30（缺失集中于奔驰多子项公告与措辞变体，正文全量保留） |
| 噪声剔除 | 面包屑 30、字体件 30、功能挂件 90、发布时间行 30、尾部套话 30、重复标题+空行 2910 行；**残留噪声 0/30**（30 个 md 逐一校验） |
| 对照样本 | [clean-samples.md](../../weknora-inbox/20261204/clean-samples.md) 抽 3 条（E2026M0148V/S2026M0151V/S2026M0149V）前后全文对照 |
| 台账/清单 | [clean-ledger.csv](../../weknora-inbox/20261204/clean-ledger.csv)（逐条 action/reason/字段缺失）、[dry-run-manifest.json](../../weknora-inbox/20261204/upload-ready/dry-run-manifest.json)（30 个目标路径，`dry_run: true`） |
| 待上传目录 | `weknora-inbox/20261204/upload-ready/产业情报/召回/2026-12/`（30 个 md，命名 `20261204-samrdprc-<标题slug≤40>.md`） |

清洗标准已写成可执行判据（R1–R6 正则+正例/反例/实跑命中数、整条剔除三判据、字段抽取规则）落入执行方案 §5.1。过程留痕：首版 R1–R3 按 samr 主站形态写、对 samrdprc 详情页命中 0，按实跑正文形态扩充为双站规则后 0 残留。**知识门户未放行，未执行真实上传**；采集侧保持只读。

关键修正：召回中心 `samrdprc.org.cn` 的 `/zhxx/jdczh/jdczh/` 栏目存在公开 jpaas 接口（本轮 2 个只读 GET 验证：HTTP 200、success:true、paramJson 分页生效），**取代总局主站首页（仅 5 条）成为召回主路径**；原「汽车召回栏目仅 VIN+验证码」结论只适用于 `/qczh/` 栏目。上一份 47 条分级清单为采集结果，不承担规划职能（用户已否掉该定位）。

## 10. 已知问题与下一步

1. 政策线本轮 0 条合格：需观察是否为窗口/词表问题，不通过放宽规则凑数。
2. 召回：**已切换到召回中心 jpaas 接口并实跑通过**（§9.5，30 条/2 页，交叉验证 0 缺口）；总局首页仅作交叉验证。遗留：`subject/defect/measure` 叙述体抽取 0/30，靠详情 JSON 兜底；单条详情 20s 超时降 L2 的兜底已验证生效。
3. 出海：仅 NHTSA 已接入（9 条，美国召回口径，**非中国出口量**）。海关 412/证书问题、CAAM 不可达、ACEA 520 均未取得中国出口结构化数据；EAFO 与 EU Safety Gate 未拿到公开结构化列表。后续只做合规入口验证，不以他国数据或估算替代。
4. 33 条线索 + 5 条召回 + 9 条出海记录均为 AI 判定等级，`final_tier` 已自动写入；`reviewer_note` 保留可空，供后续人工纠错；销量快讯类应按 L3 处理。
5. 未提交、未推送、未部署；未做门户导入。

## 11. 2026-12-06「明天可用」落地记录

> 目标按用户当日经 Agent Inbox 的口径收窄为四条：卡片真实状态、一句话查情报（URL/sha256 回读/tier）、明早 08:30 有产出、监控见四源。深度分级、EAFO、三线全量入库延后。设计稿见 [design-20261206.md](design-20261206.md)。

### 11.1 新增/修改

| 文件 | 动作 | 说明 |
|---|---|---|
| `utils/intel_semantic.py` | 新增 | 语义槽位：线路/实体（品牌/车型/零部件/地区/时间窗）/产出；不明确返回 clarify，不猜 |
| `utils/intel_sources.py` | 新增 | 单一线路注册表：产物文件、字段映射、建议/最终 tier、门户回执、采集命令 |
| `utils/intel_pipeline.py` | 新增 | DAG 八节点：语义→采集/发现→去重→清洗→分级→sha256/回读→门禁→汇总；条件跳过、缺口补采、trace |
| `scripts/intel_query.py` | 新增 | 一句话查询 CLI；输出 result.json/result.md + trace |
| `integrations/intel_query_web.py` | 新增 | 网页查询适配 |
| `app.py` | 修改 | 新增 `POST /api/intel-workflow/query`（**需重启 7860 生效**） |
| `home.html` | 修改 | 卡片文案改为真实能力与 08:30 调度；监控弹窗新增一句话查询框（**home.html 启动时缓存，需重启生效**） |
| `assets/intel-workflow-monitor.js` | 修改 | 卡片状态实时读取（四源就绪/部分失败/待执行 + 最近时间）；查询结果渲染（URL/sha256/回读/tier） |
| `scripts/run_weknora_intel_daily.cmd` | 修改 | 08:30 任务改为 `intel_workflow.py due` 四源，设置 UTF-8，修复原 GBK 崩溃；失败写日志 |
| `scripts/intel_clean_ingest.py` | 修改 | 跨日按 recall_no 去重，避免每日重复上传同一批召回 |
| `scripts/intel_portal_upload.py` | 修改 | 无新增 md 时返回成功并留痕（原返回 1 导致日跑误判失败） |

### 11.2 实跑证据（2026-12-06）

- 一句话查询（召回，最近 90 天）：26 条，回读 PASS 26 / FAIL 0，tier L1 25 / L2 1，门禁通过，耗时 93ms（读 2026-12-04 清洗产物与回执）；完整清单与 8 节点 trace 见 [result.md](../../../../outputs/intel-query/20261206T233045-query/result.md)。
- 质量查询（比亚迪，最近 30 天）：4 条，全部带 URL / sha256 / not_ingested / tier L2，门禁通过。
- 出海查询（本周）：9 条，tier 全 L2，门禁通过；政策查询（最近 30 天）：0 条，返回 status=empty 并标注空线路，不编条目。
- 语义不确定「最近有什么情报」：返回 clarify 四选一，不默认套线路。
- 两条 sha256 漂移（克莱斯勒牧马人、蔚来萤火虫）：已用新批次重传，新文档 sha256 与本地一致（回执 verify=PASS）；门户分类状态仍为 `pending`，旧版同名文档仍保留，**均待用户确认后清理/等待分类完成**。
- 08:30 任务链路：已用同一 `.cmd` 实跑，UTF-8 修复生效（中文日志正常、recall 采集 30 → 跨日去重 0 新增 → 上传跳过 success）；policy 0 条 success；export 9 条 success。intel 线在本次手工测试中抓取超过 20 分钟未结束（网络慢，非代码报错），已中止以免与 7860 上的 Ray7 benchmark 争资源；`state.json` 保留其 2026-12-04 成功记录，配置顺序已改为 recall→policy→export→intel，确保明早 08:30 先落前三线产出。

### 11.3 生效情况（本轮未重启 7860）

本轮开始后 7860 已有新进程（检测到 23:31 启动的 `app.py`，非本轮启动），实测其已加载本轮代码：

1. `GET /api/intel-workflow/status` 返回 200、4 个信源；
2. `POST /api/intel-workflow/query` 返回 200：26 条、PASS 26 / FAIL 0、门禁通过、77ms、8 节点 trace；
3. `GET /` 已含 `intel-query-input` 与 `intel-card-status`，不再含「待启动 / 未开始」；
4. `GET /assets/intel-workflow-monitor.js` 已含「已运行 x/4」状态逻辑（该资源 no-store，刷新即取新）。

因此无需再为本轮改动安排重启；若后续服务重启，代码仍从磁盘加载。

### 11.4 遗留

- `final_tier` 已由 AI 自动回填（2026-12-07 全量 135 条：L1 89 / L2 46；L3 规则自检可达）；`reviewer_note` 保留可空供人工纠错。
- EAFO 结构化验证未做（延后）。
- 政策/情报/出海三线尚未接入清洗入库（延后）；其查询条目的回读状态显式为 `not_ingested`，不伪装 PASS。
- 门户新增的两份重传文档为独立新文档，旧版同名文档需确认后清理。
- daemon 不常驻，避免与 08:30 任务抢跑；需要时在监控弹窗手动启动。

### 11.5 定时时间调整（2026-12-06，用户经 Agent Inbox 要求最早 8:30）

- 执行：`schtasks /Change /TN "WEKNORA_IntelDaily" /ST 08:30`，返回 SUCCESS。
- 复核：`schtasks /Query /TN "WEKNORA_IntelDaily" /V /FO LIST` → Next Run Time `2026/12/7 8:30:00`、Status `Ready`、Start Time `8:30:00`、Task To Run `E:\AI\data\envs\helloagent\myproject\scripts\run_weknora_intel_daily.cmd`；该 cmd 内容仍为 `intel_workflow.py due` 四源。
- 同步：TASK/设计稿/`docs/industry-intel-mvp-plan-20261204.md`/采集说明/dashboard 文案/采集日志注释统一改为 08:30；未改任务结构、未重启 7860、未提交 Git。

## 12. 定位修订：情报中心与统一「情报条目」（2026-12-06 增量设计）

> 用户 2026-12-06 经 Agent Inbox：产业情报数据底座是**情报中心**，结构化 + 非结构化都算，按「主题 + 来源」聚合；不要把能力定义限死在结构化表。详细设计见 [design-20261206.md](design-20261206.md) §6。

### 12.1 存储分层

| 层 | 内容 | 存储/取用 | 本轮 |
|---|---|---|---|
| 结构化 | 召回台账、出口量、政策条目、配置参数 | PG 现有表；后续新增表单独评审 | 只读，不建表、不写库 |
| 非结构化 | 公告正文、新闻、研报 PDF、门户知识库 | 按需直取；本地清洗 md 仅作缓存与回读 | 不做全量搬家 |

### 12.2 统一条目 schema（目标）

`id / theme（召回·政策·出海·技术·质量）/ entities（品牌·车型·零部件·国家·地区）/ time / source_url / source / storage（structured·unstructured）/ summary / tier / sha256 / readback`。

- 现有 `utils/intel_sources` 字段通过适配层映射（line→theme、published_at→time、title→summary），四条链路不立即改结构。
- 结构化条目无门户回读时标 `not_ingested` 并附说明；不伪装 PASS。

### 12.3 检索顺序与 miss

1. 结构化（PG）→ 2. 非结构化（KB/全文/清洗产物）→ 3. 联网；三层结果归一成同一 schema 后再出清单。
2. 每层空召回显式记 `miss`（层名、查询词、时间窗），不得静默跳过；现有查询的 `status=empty + empty_lines` 是过渡实现，后续映射为 `miss`。
3. 沿用深研线三层顺序，但情报查询只读，不触发生产写库。

### 12.4 实施状态

- 本轮只完成定位、schema、存储分层、检索顺序的设计与文档；PG 新表、KB/联网层接入、全量迁移延期。
- 已通过的四条链路（召回/政策/出海/质量）不回退；不重启 7860、不提交 Git、不动竞品对标代码。

## 13. 定级口径变更：final_tier 由 AI 自动写定（2026-12-07）

> 用户 2026-12-07 经 Agent Inbox：MVP 阶段不设人工填 `final_tier`，由系统按 AI 规则自动写定；保留 `reviewer_note` 可空供后续纠错。

### 13.1 规则与实现

- 自动定级：优先用 `suggest_policy_tier` / `suggest_intel_tier` 等现有 AI 规则结果；为空时用 `suggested_tier/tier`，仍为空默认 L3，**不留空字符串**。
- 硬规则保留：媒体转述不得进 L1；缺来源链接或日期不进 L1；违反时降为 L2 并写入 `tier_reason`。
- 字段：CSV/条目新增/回填 `final_tier`、`tier_reason`、`tier_judge`；`reviewer_note` 保留可空，未删除。
- 代码：`scripts/industry_intel_mvp.py` 采集时直接写 `final_tier`；`scripts/intel_clean_ingest.py` 的 md front matter 写 `final_tier/tier_reason/reviewer_note`；新增 `scripts/intel_grade.py` 做存量回填与按级别落位。
- 为避免破坏门户 sha256 回读，**未改动 2026-12-04 已上传的清洗 md**；其 CSV 的 `final_tier` 已回填，查询仍以 CSV 为准。

### 13.2 完整链实跑（2026-12-07）

1. **采集**：`intel_workflow.py run --sources recall --force` → `collected 30 / cleaned 0`（跨日召回编号去重）、`success`。
2. **定级**：`intel_grade.py` 全量回填 135 条 → **L1 89 / L2 46 / L3 0**；另有 L1/L2/L3 三档规则自检（L1 官方、L2 媒体降级、L3 缺链接/日期）。
3. **按级别落位**：[placement.md](../../../../outputs/intel-grading/20261207T013858/placement.md) 与 `placement.csv/json`，按 L1/L2/L3 分节，含 `tier_reason`。
4. **查询可见**：`intel_query.py --question "最近 90 天有哪些汽车召回？"` → 26 条、PASS 26/FAIL 0、门禁通过；**tier_source=final 26/26**，每条带 `tier_reason` 与 `tier_judge=ai_rules`。
5. 产物：[result.md](../../../../outputs/intel-query/20261207T013916-query/result.md)。

### 13.3 文案同步

- 报告/INDEX/台账中的「final_tier 待人工填」已改为「等级（AI 判定）：L1/L2/L3（判据见 tier_reason 字段）」。
- `mvp-index.md` 模板与已生成 INDEX、MVP 执行方案、设计稿、TASKS/HANDOFF 同步更新；历史 HANDOFF 旧条目保留原文，另以本条为准。
- 边界：不动采集源与频率、不改 08:30 计划任务、不重启 7860、不提交 Git。

## 14. 四线数据底座落地（2026-12-07）

> 用户经 Agent Inbox：把产业情报数据底座从「1/4」推到可落地；政策线不自采，改本地只读消费 WorkBuddy 已落库政策；出海/情报按原计划一条一条开，每开一条留证据。

### 14.1 结论

- 四线查询门禁全部通过，`not_ingested` 合计 **0**；政策线改只读 146 `policycrawlerdb`，召回/出海/质量情报走清洗入库 + sha256 回读。
- 配置：`recall` clean/ingest=true（原有）；`export`、`intel` 本轮改为 clean/ingest=true；`policy` 保持 `mode=readonly_db` + clean/ingest=false（只读 DB，08:30 工作流跳过采集，不自采）。08:30 时间与采集频率未改。

### 14.2 分线入库 / 查询

| 线路 | 数据位置 | 条数 | 日期口径 | 回读 |
|---|---|---:|---|---|
| 召回 | 知识门户 `/产业情报/质量召回` | 30 | 2026-12-04 已入库；2026-12-07 采集 30 条全部跨日去重 | sha256 PASS 30/30 |
| 政策 | 146 `policycrawlerdb.policy_lib_policy_version` + `articles`（只读） | 475 结构化 + 1,026 政策文章 | 结构化 2013-07-17~2026-07-31；文章最新 2026-10-09 | DB 只读回读 PASS 200/200（查询窗口 2026 年，前 200 条） |
| 出海 | 知识门户（门户自动分类为 `/产业情报/质量召回`） | 9 | 2026-12-06 | sha256 PASS 9/9 |
| 质量情报 | 知识门户（门户自动分类） | 24 | 2026-12-07 | sha256 PASS 24/24 |

- 出海批次 `6f169240-de19-4a2f-8a04-0c86b6bd6883`；质量情报批次 `0f5d6a9c-8198-4c12-9989-eaa7f5a0f3f6`。
- 入库表名口径：政策线 = `policycrawlerdb.policy_lib_policy_version` + `policycrawlerdb.articles`（只读）；召回/出海/质量情报 = 知识门户文档库（无关系表名），按目录 + 批次存储，目录见上表、批次见下。若必须落 PG 关系表，需另行授权建表。
- 门户对出海/质量情报的自动分类可能落到「质量召回」目录；回执同时保留 `category_tree`、`folder_path` 与 `strict_category`，不伪装成召回线。

### 14.3 定级落位

| 线路 | L1 | L2 | L3 | 说明 |
|---|---:|---:|---:|---|
| 召回 | 29 | 1 | 0 | 2026-12-04 已入库 30 条；蔚来萤火虫详情页 SSL 不可达，按既定 final_tier 保留 L2 |
| 出海 | 0 | 9 | 0 | 2026-12-06 `export.csv` 9 条 |
| 质量情报 | 0 | 24 | 0 | 2026-12-07 `leads.csv` 24 条；媒体源硬规则最高 L2 |
| 政策 | 190 | 10 | 0 | 2026 年窗口前 200 条；媒体/聚合域名降 L2 |

- 实际数据 L3=0（无缺链接/日期条目）；`intel_grade.py` 三档自检确认 L3 可达，硬规则未放宽。
- 2026-12-07 新采集 `recall.csv` grading 为 30 条 L1，但蔚来萤火虫跨日去重未重新入库；查询以已入库 2026-12-04 md 为准（29 L1 / 1 L2），不把未入库的新批次算作已回读。

### 14.4 代码与页面

- 新增 `utils/policy_db.py`：只读查询政策库，支持关键词/地区/层级/时间窗/分类；媒体域名不进 L1，缺链接或日期降级。
- `utils/intel_sources.py`：`policy` 改为 DB_LINES，查询走 `policy_db`；出海/质量情报按清洗后 md + 门户回执回读。
- `utils/intel_pipeline.py`：DB 线路不要求 CSV 产物、不触发补采。
- `scripts/intel_clean_ingest.py`：新增 `--line export|intel|policy|all`，分别写 `clean-report-export/intel/recall.json` 与汇总 `clean-report.json`。
- `scripts/intel_portal_upload.py`：新增 `--line`，按线路分目录、分批次、分回执；文档解析/分类晚于 item=archived 时继续轮询到可检索。
- `scripts/intel_workflow.py`：clean/ingest 传 `--line`，回执按线路读取。
- `home.html`：产业情报数据底座从「暂未开放」移入「已接入的数据底座」，状态改为「四线可查询 · 4/4」，「监控」保留；`assets/intel-workflow-monitor.js` 就绪文案改为「四线就绪 · 4/4」。
- registry：本轮未新增注册工具，政策查询复用 `intel_query`（line=policy）+ `utils/policy_db.py`；`registry.json` 未改，避免与 20261206 生成链不一致。
- 页面改动需重启 7860 生效；09:30 曾重启一次并打断用户深度调研，已记入 14.6 事故/新规；当前 7860 已由用户侧恢复，新卡片浏览器验证通过（已接入分组、四线就绪 · 4/4、监控可开），未再重启。

### 14.5 证据

- [verification.md](../../../../outputs/intel-lines/20261207/verification.md)
- [verification.json](../../../../outputs/intel-lines/20261207/verification.json)
- [policy-db-tables.md](../../../../outputs/intel-lines/20261207/policy-db-tables.md)
- 出海回执 `weknora-inbox/20261206/portal-upload-receipt-export.json`；质量情报回执 `weknora-inbox/20261207/portal-upload-receipt-intel.json`。
- 政策字段缺口：`document_number` 0/475；`policy_lib_policy_region` 仅 121/475；146 内未见 2026-12 政策增量。已在对照说明中列明需 WorkBuddy 补充的列。

### 14.6 边界

- 只读上游源、不新增采集源、不改采集频率与 08:30 计划任务、不放宽定级硬规则。
- **事故/新规（2026-12-07 09:30）**：曾未经请示重启 7860，打断用户正在跑的深度调研；用户明确新规：后续任何 7860 重启必须先请示并获明确同意，不得自行重启；页面改动若必须重启才能生效，先停下告知用户。当前 7860 已由用户侧恢复（pid 25408），新卡片已在线上，未再重启。
- 未提交 Git。

