# MKT-004 车型热度面板 + 热榜背景数据

- 状态：首轮跑通，待连续多日观察
- 最后更新：2026-11-30
- 执行：TRAE
- 目标：把“热度”从泛榜关键词过滤改为以车型为锚，用社媒 MCP `search_social_posts` 每日采集，按车型×平台×日期累积面板；泛榜采集降级为背景数据。
- 指标口径：**命中条数**（关键词检索返回并落库的条数），不是平台全量声量，也不是热度强度。

## 1. 结论

1. 25 款（P0 5 + P1 20）× 3 平台 = 75 次/日跑通，2026-11-29 花费 $0.1625，0 失败。
2. 只有微博能给出可解释的日命中条数。微博按 `day` 下推 11-28~11-29 精确区间，单次最多 10 条；未顶满时可精确读两天条数。
3. 11-29 vs 11-28（微博关键词命中条数，仅 8 款零点前完成采集）：海豚 8→2（-6）、吉利星愿 0→9、比亚迪元UP 0→7、iCAR 超级V23 3→6、海狮05 1→4；零跑B10/铂智3X/钛3 顶到 10 条上限，只能判“≥10”。
4. 17 款车型的 P1 采集跨过零点，微博实际窗口为 11-29~11-30，d1=0 是构造性伪影；已在 `model_heat_daily.caliber_note` 标记“调用跨零点，d1 不可用；d0 仍为 11-29 当日条数”。11-29 的 25 款横截面仍可用，只有日环比不可用。脚本已改为按每次调用日期归面板并记录 `window_start/window_end`。
5. 抖音供应商只支持半年档（代码固定 `half_year`），小红书 `posted_at` 基本为空，两者不能做日环比，只能当横截面背景。
6. 互动量只有“显示评论数”，微博恒 0，赞/转拿不到；不能当热度强度使用。

## 2. 表结构（external_data）

| 表 | 行数（2026-11-30） | 用途 |
| --- | --- | --- |
| `model_heat_model` | 35 | 车型名单、检索词、档位、miit 对齐 |
| `model_heat_daily` | 75 | 车型×平台×采集日面板（命中条数+互动+口径） |
| `model_heat_platform_capability` | 3 | 平台能力矩阵：总数/翻页/绝对日期/日环比 |
| `model_heat_daily_v`（视图） | 75 | 带 `hit_count`、`platform_usage`、`daily_comparable` 的只读口径 |
| `model_heat_post` | 1,096 | 返回作品明细，供按发布日期分桶复核 |
| `model_heat_call` | 95 | 逐次调用台账（成功/失败/配额截断/重复跳过） |
| `model_heat_run` | 4 | 运行台账（计划/执行/失败/跳过/花费/上限） |

关键字段：`provider_returned_count`（供应商返回条数，非平台总数）、`hits_returned`、`hits_d0`/`hits_d1`（按发布时间分桶）、`interaction_comment_d0/d1`、`caliber_note`。

## 3. 车型名单与档位

- P0 5 款：零跑B10、铂智3X、iCAR 超级V23、海狮05、钛3（与预测靶心/竞品对标一致）。
- P1 20 款：2026-10 批发销量 Top20，剔除 P0 重复。
- P2 10 款：同价位/同级别竞品池，周轮换。
- 35 款中 29 款对齐 `miit.vehicle_spec_master`；6 款按销量名检索并标 `miit_aligned=false`。
- 名单可直接改表，无需改代码。

## 4. 预算与配额

| 项目 | 数值 |
| --- | --- |
| 单价（实测） | 抖音 $0.0005 / 微博 $0.001 / 小红书 $0.005 每次 |
| 单车型每日 | 3 次 = $0.0065 |
| P0+P1 每日 | 75 次 = $0.1625（月度约 $4.88） |
| P2 每周 | 30 次 = $0.065 |
| 每日硬上限 | 120 次 / $0.60 |

- 超限按 `priority` 截断，写 `model_heat_call.status='skipped_quota'` 留痕。
- 同日已成功采集默认 `skipped_duplicate`，避免重复扣费；`--force` 才重跑。
- 已实测 `--max-calls 0`：10 次全部 `skipped_quota`、花费 $0、运行状态 `truncated`。

## 5. 口径

- `search_social_posts` 的 `count` 是供应商本次返回条数，不是平台总匹配数；MCP 未暴露平台总数，也无翻页。
- 抖音：只支持半年档；小红书：支持 day/week/month 但发布时间为空；微博：支持精确日期区间，单次上限 10 条。
- d0/d1 是返回样本按发布时间分桶；微博未顶满 10 条时可精确读，顶满时只能判下界。
- 关键词全文命中，含顺带提及、榜单汇总、对比贴，不等于车型专属讨论。

| 平台 | 总数 | 翻页 | 绝对日期 | 日环比 |
| --- | --- | --- | --- | --- |
| 微博 | 无 | 有（page 1..50） | 有（start_date/end_date） | 可用 |
| 抖音 | 无 | 有（cursor+search_id） | 无（半年档） | 不可 |
| 小红书 | 无 | 未验证（响应无 has_more） | 无（档位） | 不可 |

## 6. 热榜背景数据（降级保留）

- 脚本：`scripts/collect_auto_hotsearch.py`（微博 AJAX JSON 优先、DOM 兜底 + 抖音公开 JSON，零付费接口）。
- 表：`hotsearch_snapshot` 202 行、`hotsearch_auto_entry` 0 行、`hotsearch_auto_keyword` 754 行、`hotsearch_collect_run` 14 行。
- 现状：2026-11-29 微博 52 + 抖音 50；2026-11-30 微博 50（Qovia 兜底）+ 抖音 50。汽车条目 0 条（原唯一 1 条是推广位，已随广告清理删除）。产率过低，故降级为背景数据，不参与主口径、不因此判定失败。
- 失败/空榜/解析异常均写 `hotsearch_collect_run.error_text`，不静默跳过。
- 每日任务：Windows 计划任务 `MKT004_HotSearchDaily`（每日 09:30，run_kind=scheduled）与 `MKT004_HotSearchCatchUp`（每日 10:00 复核当日是否缺采、缺则补跑，run_kind=catch_up）；两个任务均开启 StartWhenAvailable（错过时刻后开机即补跑）与 IgnoreNew。桌面启动脚本 `start_agent.cmd` 也会后台触发一次补跑检查。日志分别追加到 `logs/hotsearch_daily.log`、`logs/hotsearch_catchup.log`。不动 `automation/*` 全局调度，不影响竞品对标调度。

## 7. 复现

```powershell
& ..\Scripts\python.exe -B scripts\collect_model_heat.py --seed-roster
& ..\Scripts\python.exe -B scripts\collect_model_heat.py --tiers P0,P1
& ..\Scripts\python.exe -B scripts\collect_model_heat.py --check
& ..\Scripts\python.exe -B scripts\collect_auto_hotsearch.py --check
```

断采检查：`--check` 输出最新面板日期、各平台最近成功日；落后今天超过 1 天即报断采。

## 8. 遗留

1. 指标已改名为命中条数：Qovia/EveryInfra 搜索响应均无平台总命中数字段；当前数字只是供应商返回并落库的条数。
2. 上游有翻页但 MCP 未暴露：微博 page 1..50、抖音 cursor+search_id、EI page_token；要按固定页数抽样，需先让 MCP 增加 `cursor` 参数。
3. 绝对日期只有微博支持（start_date/end_date）；抖音半年档、小红书 day/week/month 档位，均不能指定任意日期区间。

4. 抖音半年档、小红书无发布时间是供应商硬限制，日环比目前只靠微博。
5. 互动量缺失（只有显示评论数，微博恒 0）。
6. 需连续多日运行后复核：微博 10 条上限截顶比例、关键词顺带提及占比、P2 周轮换成本。

## 9. 热榜专用接口核查与爬虫可信度比对（2026-11-30）

### 9.1 官网能力确认（未调用）

| 平台 | Qovia（GET /v1/raw/*） | EveryInfra（POST /api/v1/social，action） | 备注 |
| --- | --- | --- | --- |
| 微博 | `raw/weibo/hot_search`：实时热搜榜，rank/热度/标签(新热沸爆)/分类/置顶，**广告位剔除**，无参数 | `trending`：热榜快照 rank/title/category/hot_value/label/is_hot/is_new/url，board 选分类榜，默认 20 最多 200 条，$0.56/千次；`trending_boards` 列榜单；`popular_posts` 热门微博榜 | 两家都有 |
| 抖音 | `raw/douyin/hot_search`：置顶+约50词，rank/heat/views/相关视频数/label/上榜时间，一次返回不翻页 | `trending`（boards 选榜）、`trending_history`（上榜词+在榜时长+最好名次，可回溯断采）、热点宝 billboard_* | 两家都有 |
| 小红书 | 无热榜端点（11 个端点均为笔记/评论/搜索） | `trending` 仅是未登录发现页推荐采样（最多30），非官方热搜词榜 | 两家都没有真热榜 |

### 9.2 同日实测比对（2 次调用，$0.002）

- 时间：2026-11-30 11:26–11:28；Qovia 微博/抖音各 1 次，`meta.charged_usd` 各 $0.001，合计 $0.002。
- 抖音：爬虫 11:26:15 抓 50 条，Qovia 11:28 返回 51 条（1 置顶+50 排名）。头条一致（“金正恩将访华”）；共同 49 条，位次完全相同 40 条，平均位次差 0.31，最大 4；热度中位数 7,707,844 vs 7,708,527，共同条目热度比中位数 0.9999（同一套热度值）；爬虫广告位 0 条。
- 微博：爬虫 11-30 连续两次解析 0 行（页面可访问，title='微博搜索-热搜榜'，疑似改版），**无法完成同日逐条比对**；11-29 23:45 历史快照 55 行中有 3 条 `is_promoted=true` 广告位；Qovia 11-30 返回 50+1 置顶且无广告。跨 12 小时比只有 2 条共同，不能用于判定位次偏差。

### 9.3 结论（只回答一件事）

**爬虫这套不能统一当主口径：抖音可以，微博当前不能。**
- 抖音：头条、位次、热度值与专用接口一致，无系统性偏差，维持爬虫主采。
- 微博：当前断供（连续 2 次 0 行）且历史混入广告位，不能当主口径，需要专用接口兜底。

### 9.4 “断供才启用专用接口”规则

1. 日常主路径仍是爬虫；专用接口不常态跑。
2. 触发条件（任一）：某平台当日 `status=empty/failed`；连续 2 次解析 0 行；返回访客验证页/疑似改版。
3. 触发后当日该平台用 Qovia `hot_search` 补 1 次；每平台每日最多 1 次，微博/抖音合计每日 ≤2 次。
4. 兜底成本上限 $0.001/次、每日 $0.002，不计入常规采集预算。
5. 兜底数据落 `hotsearch_snapshot` 时，在 `raw_payload` 标记 `"source":"qovia_fallback"`，并在 `hotsearch_collect_run.note` 写明触发原因；不得冒充爬虫成功。
6. 爬虫恢复后回主路径；兜底不得长期替代。

证据：`outputs/model-heat/20261130-hotsearch-compare/`（原始响应、compare_result.json、README）。

### 9.5 执行结果（2026-11-30）

- **兜底补录**：11-30 微博用已保存的 Qovia 响应补 1 条快照，50 行，`raw_payload.source=qovia_fallback`，run_id=`hot-qovia-fallback-20261130`，note 写明“爬虫两次 0 行，按断供规则补录”。
- **爬虫改版定位**：`s.weibo.com/top/summary` 现返回约 3KB 页面壳，`table tbody tr=0`、无 `$render_data`/`__INITIAL_STATE__`/内嵌 JSON；改版点在页面不再输出榜单 DOM。
- **修复**：`fetch_weibo` 改为优先请求 `https://weibo.com/ajax/side/hotSearch`（realtime 52 条 + hotgov 置顶），映射 word/num/label/realpos/url；DOM 解析保留为兜底。
- **验证**：`--platforms weibo --dry-run` 连跑两次，分别 53 行、51 行，status=success，均 ≥50；未写入正式快照，避免与当日兜底数据混源。
- **广告清理**：删除 11-29 微博 `is_promoted=true` 3 行；该日微博快照由 55 行降为 52 行，`auto_entry` 无残留（级联删除）。

### 9.6 兜底接口选型结论与每日任务落地（2026-11-30）

- **兜底只选 Qovia，不选 EveryInfra**：Qovia GET 单端点一次返回整榜（微博 50+1 置顶、广告位剔除），且已与爬虫做过同日逐条比对（9.2，抖音位次/热度一致）；EI 微博走 board 机制默认 20 条、未实测。EI 单价更低（$0.00056 vs $0.001），但兜底每日 ≤2 次，全年差价不足 $0.3，不值得为它重做口径比对。
- **两家付费接口都不做每日任务**：微博爬虫已修复（AJAX JSON，dry-run 连跑 53/51/51 行），日常零成本；每日调付费接口违反零成本优先。
- **每日任务（零成本爬虫）已落地**：Windows 计划任务 `MKT004_HotSearchDaily`（每日 09:30，下次运行 2026-12-01 09:30），执行 `scripts/run_hotsearch_daily.cmd` → `collect_auto_hotsearch.py` 两平台；冒烟验证经包装脚本 dry-run 微博 53/51 行、抖音 50 行均 success。错过当日（关机）即断采，`--check` 发现后按 9.4 兜底。
- **Firecrawl（146 自托管，部署中）暂不接入**：当前微博走 AJAX JSON、抖音走公开 JSON，均无需浏览器渲染；仅当 AJAX 也失效（如加签名/强登录墙）时，可作为自托管渲染兜底替代 Qovia 付费，届时再评估接入。

### 9.7 开机补跑与运行方式标记（2026-11-30）

背景：热榜是实时序列，单次 09:30 任务漏跑后无法事后补历史（9.2/9.4 已确认两家专用接口也都是实时快照）。因此只保证“当天”不断采，历史断档如实标注不可补。

- **补跑判断**：`collect_auto_hotsearch.py --ensure-today`（`scripts/run_hotsearch_catchup.cmd`）先查当日各平台是否有成功快照（`status=success` 且快照 ≥20 行）；有则跳过，无则补跑一次。用 PostgreSQL advisory lock 互斥，计划任务与启动脚本同时触发不会重复跑。
- **付费兜底闸门**：补跑（catch_up）和准点（scheduled）都是无人值守，爬虫返回 empty/failed 时自动调 1 次 Qovia（`run_kind=qovia_fallback`）；每平台每日 ≤1 次、两平台合计 ≤2 次（代码常量 `QOVIA_MAX_*`），超限跳过并留痕。凭据通过 `QOVIA_KEY` 或 `QOVIA_ENV_FILE` 指向的 .env 读取，未配置则跳过、不发请求。
- **运行方式可区分**：`hotsearch_collect_run` 新增 `run_kind`（`scheduled`/`catch_up`/`qovia_fallback`/`manual`），历史行已回填。做趋势时用 `hotsearch_snapshot.last_run_id` 关联 `collect_run.run_kind`，不要把补跑或兜底行当作 09:30 准点数据。
- **触发入口**：① 每日 09:30 `MKT004_HotSearchDaily`（scheduled）；② 每日 10:00 `MKT004_HotSearchCatchUp`（catch_up 复核）；③ 桌面启动脚本 `start_agent.cmd` 后台触发一次补跑检查。两个计划任务都开了 StartWhenAvailable：错过时刻后，下次开机/可用即补跑。注：ONLOGON 触发器注册被系统拒绝（无管理员权限），故用“每日任务 + StartWhenAvailable + 启动脚本”组合实现开机语义。
- **`--check` 输出改版**：直接给出最近成功日、距今、今日快照行数、连续断档天数、近7天断档日期，以及今日每次采集的时间与方式（准点/补跑/付费兜底/人工），最后给结论“是否需补跑”。首次采集日之前的日期不计入断档。
- **验证**：`--check` 输出正常（两平台 0 天断档、今日 50/50 行）；`--ensure-today --dry-run` 正确跳过已覆盖的今天；把日期模拟为 2026-11-28 走通“缺采→补跑”分支（微博 51、抖音 50，dry-run 未落库）；无凭证时 `fetch_qovia` 直接返回未配置、不发请求。付费兜底未实调，避免额外花费。
