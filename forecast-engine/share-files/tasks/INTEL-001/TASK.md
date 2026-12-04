# INTEL-001 · 产业情报数据底座 MVP

> 立项：2026-12-04（用户确认编号 INTEL-001，目录 `forecast-engine/share-files/tasks/INTEL-001/`，A 方案）
> 规划依据：[docs/industry-intel-mvp-plan-20261204.md](../../../../docs/industry-intel-mvp-plan-20261204.md)
> 当前执行：TRAE（V2.0 轮班接力）
> 状态：四线可跑（政策/情报/召回/出海），召回出海已实跑（2026-12-04），待人工分级与连续观察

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
| 2 | 分级 | 逐条给建议 L1/L2/L3，`final_tier` 留人工；媒体转述不判 L1 |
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
| `leads.csv` | 33 条（`12365auto` 25、`cnevpost` 8），建议等级全 L2，`final_tier` 空待人工 |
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
| `recall.csv` | 5 条，全 L1（召回编号+发布时间齐全），`final_tier` 空待人工 |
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
4. 33 条线索 + 5 条召回 + 9 条出海记录均为建议等级，需人工按 §2 判据复核并填 `final_tier`；销量快讯类应按 L3 处理。
5. 未提交、未推送、未部署；未做门户导入。
