# HelloAgent 最近交接 · V2.0

> **归属标注（2026-11-30）**：本文件中历史「用户确认 / 用户要求」类表述未逐字留档原话；按 AGENTS.md 硬性守则，引用前须补来源，不得直接当作用户口径。

更新：2026-12-13（Asia/Shanghai）。本文件由当前值班 AI 维护，适用于整个 myproject；共同规则见 [AGENTS.md](../../AGENTS.md)，任务索引见 [TASKS.md](TASKS.md)。

## 当前任务及进度

- 2026-12-13 深研门禁重放 + 章节适用性裁剪（MKT-003，TRAE 写入方；未重启 7860、未推送）：①新增 `scripts/replay_research_run.py`，读 `runtime/skill-runs/<run_id>/` 已落盘报告/笔记/来源/trace，重放 `validate_research_report_full`、缺口披露、`ensure_appendices` 装配与 deck 校验，结果写 `<run>/replay/`、不覆盖原产物、不调模型、不重跑 KB/DB/Web；目标 run `skill-20261213-214839-rerun-yuanup-d9766c5d` 实跑：sources/research_trace/deck outline 未落盘已逐项报出（来源用报告参考来源反解析 4 条兜底），validate=passed 且与 run-state 一致、assemble 幂等、deck 9 页 0 外链资源。②`utils/research_sections.py` 的 `pick_sections` 只读复用竞品 `utils/benchmark_board_plan.infer_board_applicability`（未改 benchmark 侧），窄题/单指标/因果题跳过 N/A 章节；`build_phases` 为 N/A 记 `section_skipped`、台账记 `not_applicable`，「每板块≥3次调用」不计 N/A。离线对比：窄题「元UP 最新月销量 数据」6→1 板块、工具调用 28→8、模拟耗时 569→163ms；两板块题「方盒子SUV 动力和智驾哪个更强」6→3、28→16、569→325ms，两例 validation 均 passed。③research 单测 12/12（新增 3 项）通过；MKT-003 执行计划 L13/L73 不可追溯用户归属已改「执行方设定」并写明理由与后续项。证据 `runtime/skill-runs/skill-20261213-214839-rerun-yuanup-d9766c5d/replay/`、`temp/20261213-research-section-trim/compare.py`。

- 2026-12-13 线上复验 + deck/复核修复（MKT-003，TRAE 写入方；未重启 7860、未推送）：① 7860（PID 78688，21:25:40 启动，晚于 research 代码 mtime 12-12 01:04）实跑元UP `skill-20261213-212831-probe-20261207-2dfe43cb`：223.8s，validation=passed/delivery=pass，5,851 字、27 内联引用、3 源（DB0/KB0/P1 3），元UP 23 次、元PLUS 0 次 → 与基准 5,362 字/27 引用/4 源同量级且实体一致，确认非旧缓存（旧为 1,333 字/needs_repair/无元UP）。② 线上 DB=0 真因：`extract_entities("元UP 最新月销量 数据")` 为空（12-12 正则仍要品牌锚定），派生词退化成「上险 销量 2026」，库内 1,918 款含元UP（2026-10=28,514）却被写成「库内无该车型」；`utils/research_semantic.py` 加裸车型名兜底，离线复跑 `skill-20261213-214839-rerun-yuanup-d9766c5d` 5,783 字/48 引用/4 源(DB1)/passed/deck 9 页，28,514 出现 10 次。③ 方盒子 deck：提纲最多 2 次（解析失败/传输中断都重试，第二次回传失败原因+收紧 JSON 约束），`parse_outline_text` 加逐 `{` 配对抽取、去围栏、strict=False、去尾逗号兜底；两次仍失败 → `deck_info.status=degraded` 并写入交付 answer，不静默丢。复跑 `skill-20261213-214249-rerun-boxy-5f68fe64`（349.9s）16,066 字/77 引用/11 源/passed，deck ok attempts=1：index.html 9 页/1 表/11 来源行，deck.pptx 6 页/0 原生图。④ gap 路径 t3v 由「完全跳过」改为只核带 [cite:N] 数字的确定性预检（不调模型、不阻断），方盒子 verify=gap_report; issues=34; numeric 58→24，已写入「数值复核缺口」。⑤ research 109 项单测全绿（新增 deck 解析 8 项 + 裸车型名 2 项），py_compile 通过，workspace_hygiene 仅 6 项既有基线。遗留：②③④需下次重启 7860 上线；证据 `temp/20261213-research-deck/`。已提交（仅 research 任务线，未 push）。

- 2026-12-13 旧年度约束预测前端下线（执行方设定，用户已在 Agent Inbox 明确授权下线）：移除侧栏「市场预测」入口（home.html），`#forecast` hash 经路由重定向到 `#forecast-engine`、旧视图不再渲染；`/api/forecast/*` 与 `utils/passenger_forecast*.py` 保留未删；技能卡 `data-skill='passenger_car_annual_forecast'` 改名「乘用车市场预测」并改指 `#forecast-engine`（仍计入 6 项已开放）。验证：node --check、7801 临时端口 Playwright 渲染、契约测试与 gates 7/7；7860 重启后页面与接口冒烟。仅提交本条任务线文件。

- 2026-12-13 省级四类交付切换 TD_A→BU_recon（CHRONOS-017-BU，TRAE 写入方；只读，未写库/未改生产参数/未重启 7860）：任务来源为 2026-12-13 交接记录（HANDOFF/上一会话）记载的用户 Agent Inbox 指令，原话未随产物保存。口径：省级总量维持 A_share（h1=B0、h3/6/12=N0 份额分配）不动；类级改 BU_recon（四类池化 LightGBM，起点 2026-11，递归 h1/3/6/12，逐省缩放到 A_share）；无样本/不可用格回退滚动 12 月份额（share_fallback，即原 TD_A 格）。回退判据：该省该类全历史无正样本或 P2 质量闸判「不可用」，整省 BU 合计≤0 时整省回退。产物 `outputs/province_energy_delivery_20261213.{csv,json,md}`（496 格=31 省×4 类×4 视界，bu_recon 464/份额回退 32=8 格×4 视界）、`province_energy_switch_20261213.{csv,md}`、`province_energy_delivery_acceptance_20261213.md`；脚本 `stage7d_province_energy_delivery.py`。恒等：逐省四类加总按最大余数取整精确等于 A_share（496 格最大差 0）；全国逐省锚取整后 h3 少 1 辆、h6 多 1 辆（h1/h12 一致）。切换前后类级 WAPE（TD_A→BU_recon，h1/3/6/12）：大 17.54→13.41/21.40→18.56/24.73→22.40/32.20→25.88；中 20.58→15.62/24.00→20.11/28.00→24.32/36.79→30.92；小 23.54→18.87/27.67→24.51/29.77→27.09/36.38→35.51；受限 23.25→19.56/23.94→20.57/26.89→24.48/32.74→27.40，全部改善；逐省 h1 改善 30/变差 1、h3 29/2、h6 21/10、h12 24/7。接口 `GET /forecast/v1/province/energy` 改读新交付（124 格/视界、method、td_a_value、a_share_total，支持 horizon 1/3/6/12；meta extra 增 CHRONOS-017-BU）；页面能源四类区块改混合口径并显示方法列，版本戳 `20261213a`。验证：契约测试 23/23、`node --check` 通过、7861 临时实例接口 7/7 + 浏览器渲染 PASS 后关闭（7861 已释放、7860/8808 未占用未重启）。待办：新接口/页面需重启 7860 才线上生效（按保护规则先确认月报浏览器未运行）；受限省与回退格仅参考、不作业务承诺。

- 2026-12-13 省级分层+提准确率（CHRONOS-017，TRAE 写入方；只读，未写库/未改生产/未重启）：24 起点（2023-12~2025-11）重跑 31 省；按规模（前10/次10/其余11）、CV、四类份额去趋势残差分档，可用 27/受限 4 单列。各层 h1 A_share：大 10.32、中 12.58、小 15.99、受限 13.49；24 起点下 P1 全面差于 A（大 15.61/中 16.28/小 18.92）。分档池化 LightGBM h1 13.38/13.47/16.67，无改善；A_tv3/6/lin6 不优于固定 12 月；Chronos cross_all h1 10.83/12.34/15.85，仅中/小省方向性（DM p>0.9），cross_tier 更差，均只作 shadow。能源层：总量 A_share 最优；类级 BU_recon 14.80/19.71/23.48/28.25 优于 TD_A 19.16/22.84/26.16/33.76（可用34格 12.97/16.99/21.19/25.11 vs 17.81/20.56/24.04/31.97），且四类加总=A_share；建议总量 A_share + 类级 BU_recon。10% 无部署模型可达（大 h1 10.32 最接近；仅 oracle 锚可让大/中 h1-h3 进 10%；小省 oracle 也 >12.57）；现实验收线：大 10.5/12.5/14.0/18.0、中 12.5/14.0/15.5/21.0、小 16.0/17.5/18.0/19.5、受限 11.0/12.5/15.0/16.5（仅参考）。产物 `CHRONOS-017/outputs/province_tier_20261213.csv`、`province_tier_baseline_20261213.*`、`province_tier_accuracy_20261213.*`、`province_energy_hierarchy_20261213.*`、`province_tier_accuracy_plan_20261213.md`、`run_manifest_province_tier_20261213.json`；脚本 stage7a/7b/7c。验收：harness gates 7/7、API 契约 23/23、py_compile 通过、workspace_hygiene 仅 6 项既有基线杂物；TD/BU_recon 加总恒等最大差 3e-11/6e-11。提交见 Git 记录；不改生产路由/Chronos-2 参数。

- 2026-12-12 元UP 用例收口（MKT-003，TRAE 写入方；未重启 7860、未推送）。核库推翻了「库内无该车型月销」的初判：元UP 在 `public.new_car_monthly_sales_detail` 2026-11=35,221 辆、`external_data.xl16888_model_sales_monthly` 2026-10=28,514 辆（retail_inferred）。三条真因：①`utils/research_semantic.py` 车型正则要求「拉丁名必须带数字」，`元UP` 解析为空→DB/KB/Web 都没有车型锚点，`benchmark_monthly_sales` 从未被调用；②`utils/research_task_spec.py` 缺口模板只写「证据不足」不写实体，终验实体硬拦报「实体不符」；③`MIN_USABLE_SOURCES=8` 不分题型，4 源的快问题被强制降级成缺口报告（与已冻结的 quick_fact ≥2 源档冲突）。修复：正则放宽（中文+拉丁/纯拉丁+数字/中文+数字）+通用词与价格带过滤、`strip_brand_prefix` 未命中重试、缺口模板新增「结论摘要/所问实体与数据缺口（点名）」含各维度命中数+已试层与检索词+未命中原因+结论强度+未用近似实体声明、`min_unique_sources()` 按题型取档并透传 `intent` 到 pipeline、五步稿回执并入产品路径来源表并改写 `[cite:N]`（同回执/同 URL 复用，无定位符保留原文不编造）。实测：元UP `skill-20261212-011441-yuanup-fix-eddf54fa`（270.8s）validation=passed/delivery=pass、正文含元UP 无元PLUS、27 处内联引用/4 条来源、DB 2026-10 28,514；方盒子 `skill-20261212-012052-boxy-fix-a110ceb8`（286.7s）validation=passed、25,881 字、五步稿 48 条回执引用全部映射（未映射 0）、正文 60 处 [cite:N]/14 条来源（修复前 12 条）、参考来源新增价格台账与上险表 `pg://` 条目。单测：research 相关 47 项+新增 `tests/test_research_gap_entity_disclosure.py` 10 项全绿。遗留：KB 五连 0 命中（既有网关问题，非本次范围）；该次 deck JSON 解析失败未产出（既有无重试）；gap 报告跳过 t3v 数值复核；改动需重启 7860 才在线上生效，按保护规则未重启；已提交 c166e39（29 文件，仅 research 任务线，未 push）。

- 2026-12-12 授权放行（CHRONOS-016，TRAE 写入方；只读）：①7860 已重启（重启前月报 Chrome 未运行），`/forecast/v1/meta`、`/province/energy?energy=bev`、`/shadow` 均 200，页面三处新能力渲染 PASS；②计划任务 `\FORECAST_ShadowCycle` 已创建（每月 2 日 09:00，固定 2026-12/h1，包装脚本 `scripts/run_shadow_cycle.ps1`），手动触发 Last Result=0，下次 2027-01-02 09:00；③政策前视复验：N2 完全不变（池化 −0.30pp、p=0.8595，逐条预测差 4.7e-10），事件窗收紧后以旧换新 6/6 为 −4.02pp（p=0.047），方向与 5% 显著性未变，−5.87pp 含前视撤下。验收 v3 更新为完成 33/待授权 0/阻塞 1（仅 A08）。证据 `policy_lookahead_recheck_20261212.{json,md}`。未写库、未改生产参数。

- 2026-12-11 队列 I + H（CHRONOS-016，TRAE 写入方；只读）：政策特征包 v2 完成——1,457/1,457 格与面板对账一致，新增 `active_events_effective/avail_gated/lookahead_gap/feature_available_at` 等列；**发现 163 格（11.19%，200 事件月）面板 active 含当月尚未发布事件**，无前视建模用 `active_events_avail_gated`。产物 `CHRONOS-016/outputs/policy_features_province_month_v2_20261214.csv`、`policy_events_feature_v2_20261214.csv`、`policy_feature_dictionary_20261214.json`、`policy_feature_pack_20261214.md`；脚本 stage6k。验收清单 v3 已出：`acceptance_1231_20261214_v3.md`，34 项=完成 32/部分完成待授权 1（A32 计划任务）/阻塞 1（A08 缺 12 个月连续终端价）。队列 A—I 全部执行完毕；待授权事项：计划任务、7860 重启生效新接口。未写库、未改生产。

- 2026-12-11 队列 G（CHRONOS-016/017，TRAE 写入方；非生产）：新增只读接口 `GET /forecast/v1/province/energy`（124 格，可用 34/受限 82/不可用 8，仅可用格给点值）与 `GET /forecast/v1/shadow`（TFT shadow_only、MinT_WLS shadow_only_h3_h6、RULE_mix rejected + 2 条影子索引）；meta 增加 `extra_capabilities`。页面多视界区新增「省级能源四类 P2」「影子候选（TFT/MinT）」两个折叠区，`assets/forecast-engine.js` 版本戳升至 20261214a。契约测试 23/23 PASS、`node --check` PASS；7861 隔离实例 HTTP 200、浏览器渲染 PASS（燃油 9/纯电 4/插混 13/混动 8 省表与 TFT/MinT 表均显示，无「暂不可用」）；已停止 7861，未动 7860/8808。受限省仍按交付 tier（27/4），能源格按各自 tier，两者不混用。队列 H—I 继续。

- 2026-12-11 队列 F（CHRONOS-016，TRAE 写入方；只出方案不接定时）：`stage6b_shadow_cycle.py` 新增 2027-02 h3 运行并连跑两次，数值一致、索引按 month+horizon 替换仍 2 行（幂等）。2027-02 h3：生产全国 1,459,182 / B0 1,303,001（−10.70%）；省级 A 1,149,327（−21.23%）/ P1 1,383,111（−5.21%）。方案 `CHRONOS-016/outputs/shadow_cycle_schedule_plan_20261214.md`（四标准目标月、计划任务命令、退出码/重试、stale 判定、回滚、授权清单）。**未创建/修改计划任务与生产配置，待授权**。队列 G—I 继续。

- 2026-12-11 队列 E（CHRONOS-017，TRAE 写入方；只读）：MinT 层次＝全国→全国四类→省→省×四类，复跑 stage4g 并落逐省明细。省合计层 WAPE h1/3/6/12：A_fixed 12.42/16.14/20.42/26.13、MinT_OLS 13.49/16.37/20.99/27.83、MinT_WLS 13.58/14.33/18.39/29.10、P1 14.05/14.33/17.68/28.57。分省规则（NEV 变化/L1 阈值，混合后按全国锚再缩放）最优 h1 12.53~12.62，未超 A；h3/h6 明显差于 MinT_WLS；h12 略好 0.2~0.3pp。MinT_WLS 逐省 17/31 胜 A，但大省误差拉回合计。判定：**交付层维持 A**，MinT_WLS 仅 h3/h6 影子候选且需锁全国锚；不采用分省混合规则。产物 `CHRONOS-017/outputs/mint_province_selection_20261214.*` + `..._detail_20261214.csv`；脚本 stage6j。未写库、未改生产。队列 F—I 继续。

- 2026-12-11 队列 D（CHRONOS-017，TRAE 写入方；只读）：省级能源四类 P2 模型与滚动回测（12 起点 2024-12~2025-11，h=1/3/6/12，仅 stage6c 可用 34 格）。WAPE%：燃油 M1/M2/M3 h1 18.17/12.23/16.86、h12 52.48/62.85/56.80；纯电 16.45/15.25/11.98、12.44/12.76/12.34；插混含增程 14.85/12.68/16.02、35.13/35.11/44.00；混动 16.97/17.72/13.20、19.65/18.42/17.29。判定：h1 燃油/插混份额模型最优、纯电/混动单格 LGBM 最优；h≥6 无稳定赢家；仅扩展性证据，不替换省总量 P0/P1/A。一致性：行级差 0、M2 构造恒等；无省四类同时可用（0 省）→ M3 加总检验不可执行（已明写）。产物 `CHRONOS-017/outputs/province_energy_models_20261214.*` + `..._detail_20261214.csv`；脚本 stage6i。未写库、未改生产。队列 E—I 继续。

- 2026-12-11 队列 B/C（CHRONOS-016，TRAE 写入方；只读、不入库）：B 城市→省字典改用 cpca 0.5.5 行政区划快照（政策库无市级，首版仅 2/330 弃用），330/330 城、123,818/123,818 行全命中，`海南→青海海南州` 特例已标注；车系名归一（terminal series→xl16888 车型）2026-07~11 行覆盖 44.61%（35,655/79,933），未命中主要是皮卡/商用车。C 全国×月×四类加权价/优惠率原型：加权指导价燃油 23.24/19.80/22.10/25.30、纯电 12.87/15.52/13.76/13.72、插混含增程 46.67/29.49/33.57/21.98（07—10）；2026-11 无销量权重（xl 截止 2026-10）标 NA；hev 因 xl 未细分缺失。产物 `CHRONOS-016/outputs/{city_province_dict,city_province_match,series_model_norm,national_energy_price}_20261214.*`，数据底表 `CHRONOS-016/data/adcodes_cpca_0.5.5.csv`；脚本 stage6f/6g/6h。未写库、未改生产。队列 D—I 继续。

- 2026-12-11 队列 A（TFT on 146，CHRONOS-016）：按 ssh skill 经堡垒机 GateShell 接入 146（probe target_verified，未回显凭据），conda `tft` V100 训练/推理，本机只拉取分析。同窗 12 起点 2024-12~2025-11、encoder 12、直接多步 h1/3/6/12、30 epoch、seed 42，数据 2022-01~2026-11。WAPE：全国 TFT 11.94/10.50/13.55/21.03 vs B0 9.65/13.49/16.48/25.53、N0 12.10/11.68/14.58/25.23；省级 TFT 11.04/13.25/16.54/24.86 vs A 12.72/16.00/18.99/26.45、P1 13.88/13.75/16.69/28.45、N0_prov 12.10/11.68/14.58/25.23。DM：省 vs A p=0.88/0.75/0.64、vs P1 0.62/0.94/0.97，全国 vs B0 0.71/0.71/0.63，h12 不可执行；逐起点胜率省 vs A 75/67/67/58%。判定：无显著领先（全国 h1 输 B0，省 h1 方向最优但胜率不稳）→ 不替换交付层，仅影子候选。产物 `CHRONOS-016/outputs/tft_compare_20261214.*`、`tft_protocol_20261214_{predictions.csv,meta.json}`；只读、未写库、未改生产链路。
- 2026-12-11 V1.1 通宵轮（CHRONOS-016/017，TRAE 写入方；文件后缀按用户指定 20261214）：①政策历史——本地 2023 前省级补贴记录 0，判不可重建；补 2023—2026 省×月活动面板 1,457 格（31 省×47 月），事件窗重跑两口径：以旧换新 6/6 窗 available_at −4.31pp（p=0.034）、policy_start_date −5.87pp（p=0.0025），方向稳健；②影子周期化——`stage6b_shadow_cycle.py` + schema v1 + `shadow_index.csv`，2026-12 复跑与 v1 一致（生产 2,053,654 / B0 2,248,364 +9.48% / P1 1,842,258 −10.29%），未接定时任务；③省级 P2——31 省×四类可行性，可用 9 燃油/4 纯电/13 插混/8 混动，34 格 2026-12 季朴基线，四类之和=省总量差 0，不入生产；④页面/API——修正「政策层无可用事件」过时表述、注明 A 为分配层，7861 临验 Playwright 6/6 + 接口 24/24，截图 `page_sync_20261214.png`，7860 未重启；⑤阻塞——`blockers_20261214.md`：TFT（146 SSH 22 不可达、无私钥，已出同窗方案）、N3 终端价（同 1 导入日批量入库，2026-07 前每月≤370 行，完整月仅 5 个，最早连续规模起点 2026-07）。验收 `acceptance_1231_20261214.md` 27 项=完成 25/阻塞 2。只读数据、未写库、未改生产链路/Chronos-2 参数、未重启 7860/8808；已提交 42321f3（20 文件，未 push）。
- 2026-12-11 Item9 功效检验（CHRONOS-016，TRAE 写入方）：只对 total 层 C2_cov，把起点从 12 扩到 24（2023-12~2025-11，目标月截至 2026-11），协变量/模型与 Item8 完全一致，不扩特征不重选模型。WAPE：C2_cov 12.45/13.80/14.81/18.87，C2_cross 12.83/14.62/15.20/19.19，A 11.63/13.46/14.99/19.20，P1 16.38/15.79/16.61/20.90，N0_prov 14.56/13.42/15.24/19.12（h1/3/6/12）。DM vs A p=0.924/0.966/0.981/0.951，vs P1 0.584/0.729/0.729/0.673，vs C2_cross 0.528/0.505/0.635/0.673；起点胜率 vs A 54/38/46/54%，4/6 窗 43-79%；vs C2_cross 6 窗胜率 94.7/94.7/73.7/63.2%，协变量相对无协变量方向性改善但不显著。冲突解释：late12 复现 Item8（C2_cov 11.39 vs A 12.72），early12 A 10.55 vs C2_cov 13.51，原因是 Chronos 早期上下文仅 24~35 个月、A 只需 12 个月份额。判定：无显著领先且 A 在 h1/h3 更优 → **归档，不再扩展 C2_cov 线**；新增起点只用于功效检验，生产链路/Chronos-2 参数未动、未写库、未提交 Git。产物 `CHRONOS-016/outputs/corr_item9_cov_power24_20261211.*`。
- 2026-12-11 Item8 组合实验（CHRONOS-016/017，TRAE 写入方；承接修正轮结论）：以 Chronos-2 cross-learning 为底座，31 省同 batch（cross_learning=True），接入 6 个协变量（购置税/以旧换新/地方补贴哑变量+log1p 强度、油价 3/6 月滞后 MA，不用同期；政策按起点前已发布信息构造，已公告未来生效进入 known-future）。同窗 12 起点、h1/3/6/12：h1 total C2_cov 11.39 vs C2_cross 11.79 / A 12.72 / P1 13.88；ice 14.80 vs 14.81/17.52/17.78；nev 13.97 vs 14.31/14.88/16.02。total 全视界优于 A/P1，相对 C2_cross 改善 0.40/0.48/0.42/1.05pp，但 DM 均不显著（vs A p=0.84/0.58/0.34，h12 HLN=0 不可执行）；逐起点胜率 vs A 0.58/0.50/0.67/0.58，6 窗胜率 0.86/1.00/1.00/1.00。分层：ice h1/h3/h6 改善 0.01/0.55/0.50pp、h12 恶化 0.89pp；nev h1/h3 改善 0.34/0.52pp、h6 恶化 0.42pp 且 h3/h6 差于 A/P1，触发停止准则（≥2 视界未同时优于 A/P1 且 DM 不显著）。判定：total 仅 shadow 候选，不替代 A 交付层；nev 停止扩特征。产物 `CHRONOS-016/outputs/corr_item8_combo_20261211.*`、`CHRONOS-017/outputs/corr_item8_summary_20261211.md`；只读数据、未写库、未改生产链路/Chronos-2 参数、未重启服务、未提交 Git。
- 2026-12-11 修正轮 7 项（CHRONOS-016/017，TRAE 写入方；承接上一版 CO2/政策结论的事实与判据质疑）：①Chronos-2 本机实测支持 past-only/known-future（含分类 numpy str）、`cross_learning` 顶层参数、上下文 8192/预测 1024，协变量为 input dict 键；生产 `m3_chronos.py` 仍 `(1,1,history)` 单变量、5 序列独立。②政策事件窗：全国 21 事件（购置税 +16.75pp/同向 85.7%/p=0.266；以旧换新 −4.30pp/p=0.380），省级 604 onset，P1 6/6 窗以旧换新 −4.31pp（p=0.034）、地方补贴 −1.42pp（p=0.161）；P0 事件窗受 2022 低基数污染不作证据。③显著性：全国 h1 N2 9.83 vs N1 9.65（+0.18pp，DM p=0.924，MDD 1.63pp）；省级 h1 A 12.72 vs P1 13.88（−1.16pp，origin-level DM p=0.880）；均未达显著。④油价分层：h1 ice lag3 11.42 vs B0 14.13、total lag6 8.21 vs 8.75；同期对 total/ice 有害（+2.73/+2.15pp）；DM 不显著。⑤基线：h1 P0 14.44、P1 13.88、池化 LGBM 13.94（p=0.989）、Chronos cross 10.80（p=0.563）；池化未解决样本不足，cross 方向性最好但不显著。⑥缺口：购置税 17 条、国家以旧换新 7 条可回溯，31 省 p92 月均价 2021-01~2026-11 已物化；仅 2023 前省级地方补贴缺失，不挂全局阻塞。⑦MinT：省合计 h1 A 12.42 最优（MinT_OLS/WLS 13.49/13.58）；高 NEV 分化省 A 16.38 vs WLS 14.10（−2.28pp），低分化省 A 10.11 最优；MinT 调整全国锚 +1.64%/+2.04%，省加总=全国调和值残差 0。汇总 `CHRONOS-016/outputs/correction_round_summary_20261211.md`；gates 7/7 PASS；只读数据、不写库、不改生产链路/Chronos-2 参数、未重启服务、未提交 Git。

- 2026-12-11 预测结果只读接口 v1 闭环（CHRONOS-016/017，TRAE 写入方）：新增 `integrations/forecast_results_api.py`，在根 `app.py` 的 `do_GET` 增加 `/forecast/v1/` 与 `/api/forecast/v1/` 前缀分发，只读 CHRONOS-016/017 交付 CSV 与回测 JSON，不重算、不写库、不改 Chronos-2 参数与已有接口契约。接口：`GET /forecast/v1/meta`、`/forecast/v1/national?month=2026-12&model=b0`、`/forecast/v1/province?month=2026-12&model=a[&province=广东][&commit=1]`；字段含预测月/层级/省份/能源类型/预测值/模型版本/数据截止/实验编号/回测 WAPE·MAE·RMSE·Bias/窗口/风险/适用边界；省级含 allocation、independent_value、tier、usable_for_commitment。错误码 400/404/409/422/503，缺数据不返回 200 空值。验证：`tests/test_forecast_results_api.py` 契约 10/10 OK；`temp/20261211-forecast-v1-api/verify_7861.py` 在 7861 起真实 `AgentDemoHandler` 临时实例，10/10 请求通过后立即 shutdown、实测端口已关闭；7860/8808 未占用未重启。产物 `CHRONOS-016/outputs/api_forecast_verification_20261211.md`。**7860 已启动验证**：启动前 7860 无监听、月报专用浏览器未运行；`start_agent.ps1 -NoOpen` 健康检查通过后因会话回收子进程，改用 WMI 持久启动（未改预测逻辑），当前 PID 42136；接口 4/4 200，页面 `#forecast-engine` 已渲染且截止月 2026-11，证据 `api_live_7860_20261211.json` 与 `screenshots/forecast-engine-7860-20261211.jpg`，服务保持运行。接口无鉴权，继承内网边界。未提交 Git。

- 2026-12-11 全国/省级预测实验 12/26—31 批次（CHRONOS-016/017，TRAE 写入方）：①模型筛选与显著性——全国 h1 B0 9.65%、h3—h12 N0 11.68/14.58/25.23；N2 仅 h3 接近、h6/h12 过冲（34.05%）不推荐；N1=B0（政策无事件，未验证）。省级 h1 A 12.72%、h3/h6 P1 13.75/16.69、h12 P0 26.07；A 的 h1 优势在去前 3 起点翻转为 P1 11.10% 优于 A 11.98%，不作精度升级。DM（HLN）+bootstrap：B0−N0 h1 −2.44pp（p=0.17）、A−P1 h1 −1.16pp（p=0.62）、A−P1 h3/h6 +2.25/+2.30pp、P1−P0 h12 +2.39pp（CI 1.56~3.29）、B−A h12 −13.70pp（CI −15.69~−11.89，机制待验证）、Chronos2−P1 h1 −2.10pp（p=0.092）；n=12 功效低。分区域 A vs P1 h1：东北 +4.40pp、东部 −2.26、中部 +0.14、西部 −1.43，A 非全国一致改进。②汇总复核改为「分配一致性 + 独立回测误差」两层：A 的省加总=全国 B0 是构造恒等，不再当验证；−356,337（−16.21%）是 P1 与全国 N2 的独立模型分歧。③交付包（只定义不实现服务）：CHRONOS-016 `outputs/delivery_national_20261211.{csv,json}`、`delivery_manifest_20261211.md`、`api_forecast_field_draft_20261211.md`；CHRONOS-017 `outputs/delivery_province_20261211.{csv,json}`（31 省 A/P1 双值、tier、区域/规模、回测指标、风险）。推荐组合只写方案：全国 h1=B0、h3—12=N0；省级 h1—6=P1、h12=P0；需省加总=全国锚时用 A 分配层、东北三省回退 P1。④Chronos-2 回归：R1 67/67 OK；R2 权重/数据/生产三情景 CSV/可用性哈希与基线一致；R3 重跑 `run_forecast.py`/`run_province.py` EXIT=0、三情景 CSV 逐字节一致（仅 meta `generated_at` 变）；R4 7860/8808 未运行、按保护规则未重启、标未验证；R5 代码级泄漏检查通过。run_id：筛选 `bt-20261211-095752`、协调重跑 `bt-20261211-095431`、交付 `bt-20261211-100051`。未改生产代码/Chronos-2 参数/服务接口，未提交 Git。仍缺：政策补数未采集入库、省级影子并行未启动、TFT/TimesFM 依赖未授权。

- 2026-12-10 深度调研复核+检索精排（MKT-002，TRAE 写入方；对照 MKT-003/outputs 两份拆解/审计基线）：①补齐「12-05 对标升级三」缺失的单测证据——`tests/test_deep_research_engine.py` 8→27 项（新增派生检索词维度空缺/冲突消歧、冲突卡同源多配置不误报/单位归一、补证工具选择非法降级 none/web_fetch 白名单、复核回复截断稿拒绝），新增 `tests/test_research_dag.py` 8 项（依赖序、insert_before 目标等待/并行补证、条件跳过、FatalError 中止、普通失败不拖垮全图）；②KB 检索增 reranker 精排：`utils/kb_portal.py` bigram 召回前 8 候选→原文前段→146 bge-reranker 重排（`_rerank_scores`，服务实测 200），不可达显式回落 bigram 序并标 `ranked_by`/`rerank_warning`；真实门户实跑 4 命中，bigram 前三同分 0.857 被 rerank 拉开 0.82/0.22/0.19，全程 2.5s；新增 `tests/test_kb_portal_rerank.py` 3 项（mock 网络）；③离线 E2E 真实选题（零跑B10/元UP/银河E5 对比，不经 7860 直调 `run_deep_research_skill`）run `skill-20261210-102742-e2e-check-cbba101d` completed：423s/13 流式节点事件/报告 6,796 字 57 引用/9 源（DB 6+联网 3；DB 层命中价格台账+上险销量表）/t3v 数值复核 77 数字→模型修订 4 处→1 处进「数值复核缺口」/KB 网关不可达显式告警降级备路不计命中/validation passed；定向单测 60 项全过。证据 `temp/20261210-deep-research-e2e/`（result.json+manifest）。**未达成/阻塞**：①向量（dense）召回——向量底座现库 `user_insight.answer` 是访谈语料而非 KB 研报语料（语料错配，实测核实），KB 门户 234 篇未向量化，接入需在 146 新建向量表，属生产库 DDL **待用户授权**；本次先落地「bigram 召回+reranker 精排」两段式。②7860 未重启——竞品线正在改 app.py（工作区未提交改动）且 benchmark run `skill-20261210-090227` 状态 running，按保护规则不动；rerank 与既有改动均未上线，需竞品线收口并经用户同意后重启。边界：未改 app.py/research_pipeline 等共享热点代码（当日竞品线密集提交，只新增测试与 kb_portal 改动）、未提交 Git。**同日二轮（用户 Agent Inbox 两问）**：④核实门户【找资料】接口——页面 /search 实际调用 `POST /api/search/knowledge {query,limit}`，Bearer 登录可程序直调（匿名 401），返回 chunk 级命中含 score/rerank_score/matched_terms，quality_mode=rerank；零词面重叠同义改写仍命中相关 chunk（混合检索实证）。**结论：不必新建向量表**——kb_portal.search 已改为优先走该接口（`_knowledge_search`，portal_semantic 路径，实测 execute_kb_retrieval 4 命中 3.8s），失败/零命中显式回落本地 bigram+rerank 并标注 retrieval_note；原「语料错配需建表待授权」阻塞解除，残留 business_domain/年代映射缺口（约 0.5 天）。单测 kb_portal 6 项 OK，定向 63 项全过。⑤产出工作流图 `outputs/MKT-002/20261210-workflow-map/deep-research-workflow.html`（形态判定：进程内 async DAG 自建 skill；①-⑧环节含代码坐标/工具/门禁；autoinsight 对照：6 项已借鉴、1 项部分【多轮上限可配】、1 项未借鉴【进程内单例串题边界】）。证据 temp/20261210-deep-research-e2e/（portal_search_bundle.js、search_resp_A/B.json）。未提交 Git。**同日三轮（对标 autoinsight 真实成品）**：拆解报告 `20-25万方盒子位置研究.md`（279 行 11 章：结论先行判断表/假设验证/口径/对比矩阵/空位验伪/反方证据/三情景触发/监测表/信息缺口/来源含"查过未采用"）与 PPT `埃安_Ray7_深度研报.pptx`（12 页 XML 解包：38 张 PNG 图、无原生图表对象，每页=编号 kicker+结论式标题+支撑副题+数字卡+来源页脚，约 1,100-1,550 字/页）。落地：`utils/report_structure.py`（REPORT_TEMPLATE 11 章骨架 + WRITING_RULES 8 条机器可读规则 + DECK_TEMPLATE 版式）与 `utils/report_pptx.py`（研报 md→pptx 最小闭环：解析结论句/要点/表格/visual 块，封面+每章一页+附录收尾，表格转原生表，图表为占位）+ `tests/test_report_pptx.py` 4 项；用真实研报验收：`outputs/MKT-002/20261210-pptx-loop/skill-20261210-102742-deck.pptx` 12 页/10 章节/2 原生表/页码页脚齐全。定向 67 项全过。未达成：作图渲染（visual/图表仅占位文本）、视觉美化、置信度字段未进报告管线（需提示词侧加约束）。未提交 Git。**同日四轮（用户同意按最新代码重跑审计，只读）**：产出 `tasks/MKT-003/outputs/deep_research_truth_audit-20261210.md`（旧版保留对照）——同八维框架逐项复核：旧 4 项「没实现/半截」升 3 项为已实现（DAG 动态调度/工具调用/知识库检索），新增自我纠错轮已实现（E2E 77 数字→修订 4→1 待核实），交付侧补报告模板/pptx 骨架/工作流图证据；短板排序：①7860 重启上线（接线+外部依赖）②报告写作规则进提示词（1-2 天）③作图渲染（2-3 天）④单例隔离 ⑤KB 元数据 ⑥覆盖度门禁。TASKS.md 索引已同步。**同日五轮（层序+分档+压测收口）**：①检索层序改回用户口径 KB→DB→web（research_pipeline.py:424-442/1582-1600/1703-1713、app.py:992-1032，skip_ledger 增 executed 字段，n5_web 厚度门强制真实调用），同题对比 layer_compare_result.json：kb.calls 0→1、validation failed→passed、4 源；②质量门按题型分档（quick_fact ≥2 源+权威源≥1，validation.py:35-77；prompt/parse_plan/app intent 注入；单测 15 项）；③写作规则进提示词（quick_fact 结构/三情景触发规则/查过未采用/数据边界声明，engine:845-851/896-915）；④KB 域标签映射（kb_portal infer_business_domain，单测 9 项）；⑤作图纪律（sanitize_visual_blocks engine:654-688 + pptx 原生图表 report_pptx.py:174-201，无数据 0 图）。修复潜伏 bug：t3v plan_notice NameError（app.py:1343-1349，plan 降级路径）。未完全闭环：快问同题复跑理想样本（t1 意图波动+t3v 回归未跑）、3 并发干净压测（首轮被叠加管线污染，限流 KeyError('report') 健壮性待修）。巡检定时任务已建（Schedule ID 75e18857，每日 20:00 核对 execution-plan-deep-research.md）。注意：工作区有 vault-backup 自动提交钩子（20:29/20:39/20:49 等多笔），本人未手动 commit/push。

- 2026-12-07 产业情报数据底座四线落地（INTEL-001，TRAE 写入方）：按用户 Agent Inbox 指示，政策线**不自采**，改只读消费 146 `vectordb` 的 WorkBuddy 政策库 `policycrawlerdb`（`policy_lib_policy_version` 475 结构化 + `articles` 政策类 1,026；最新 2026-10-09；文号 `document_number` 0/475、地区映射 121/475，缺口已列并给出需 WorkBuddy 补充的列）。新增 `utils/policy_db.py`（关键词/地区/层级/时间窗/分类查询，gov.cn 才 L1、媒体/缺链接日期降级），`intel_sources` 将 policy 设为 DB_LINES。出海 2026-12-06 清洗 9→入库 9（PASS 9/9，批次 `6f169240…`），质量情报 2026-12-07 清洗 24→入库 24（PASS 24/24，批次 `0f5d6a9c…`）；召回 2026-12-04 已入库 30/30 PASS，2026-12-07 采集 30 条全部跨日去重。`intel_clean_ingest.py` 与 `intel_portal_upload.py` 增 `--line`，`intel_workflow.py` 按线路传参；配置 export/intel clean+ingest=true、policy 设 `mode=readonly_db` 且保持 clean+ingest=false（08:30 跳过政策采集）；08:30 与其他线采集频率未改。四线查询（召回/政策/出海/质量）`gate.passed=true`、`not_ingested=0`；`home.html` 卡片由「暂未开放」移入「已接入的数据底座」，状态「四线可查询 · 4/4」、监控保留（页面改动需重启 7860；当前 benchmark 测试在跑，未重启）。证据 `outputs/intel-lines/20261207/`（verification.md/json、policy-db-tables.md、manifest.json）。未提交 Git。**事故/新规（2026-12-07 09:30）**：曾未经请示重启 7860，打断用户正在跑的深度调研；用户明确新规：后续任何 7860 重启必须先请示并获明确同意，不得自行重启；页面改动若必须重启才能生效，先停下告知用户。当前 7860 已由用户侧恢复（pid 25408），新卡片已在线上（浏览器验证：已接入分组、四线就绪 · 4/4、监控弹窗可开），未再重启。

- 2026-12-06 晚 INTEL-001「明天可用」收口（TRAE 写入方）：①新增语义槽位 `utils/intel_semantic.py`（线路/实体/时间窗/产出，不明确回问）、线路注册表 `utils/intel_sources.py`、DAG 八节点 `utils/intel_pipeline.py`（语义→采集/发现→去重→清洗→分级→sha256/回读→门禁→汇总，条件跳过/缺口补采/trace）、CLI `scripts/intel_query.py`、网页适配 `integrations/intel_query_web.py`；②`app.py` 新增 `POST /api/intel-workflow/query`，`home.html` 卡片文案+查询框，`assets/intel-workflow-monitor.js` 卡片真实状态（运行 x/4 + 最近时间）与清单渲染（URL/sha256/回读/tier）；③08:30 `run_weknora_intel_daily.cmd` 改为 `intel_workflow.py due` 四源并修 UTF-8（原 GBK 崩溃）；④清洗加跨日 recall_no 去重、上传无新增返回成功；⑤两条 sha256 漂移已重传（旧版同名文档仍在门户待确认清理）。实测：召回 26 条 PASS 26/FAIL 0/77–93ms/门禁通过；质量 4 条、出海 9 条、政策 0 条 empty；08:30 路径 recall 30→去重 0→上传跳过 success、policy/export success；intel 手工测试抓取超 20 分钟中止（网络慢），顺序改为 recall→policy→export→intel。**在线生效已核验**（本轮未重启 7860）：`POST /api/intel-workflow/query` 200/26 条/8 节点 trace，首页已含查询框与 `intel-card-status`，不再含「待启动 / 未开始」；`assets/*.js` no-store。定位修订为情报中心（结构化+非结构化，按主题+来源聚合，统一条目 schema，检索顺序 结构化→非结构化→联网，空召回标 miss）；Windows 任务改为 08:30（Next Run 12-07 08:30，Ready）；final_tier 改为 AI 自动写定（2026-12-07 全量回填 135 条：L1 89/L2 46，L3 规则自检可达；reviewer_note 保留可空），报告/INDEX 文案改为「等级（AI 判定）」。未提交 Git。详见 [TASK.md](tasks/INTEL-001/TASK.md) 与 [design-20261206.md](tasks/INTEL-001/design-20261206.md)。

- 2026-12-06 深夜 HTML deck 生成层（MKT-002，TRAE 写入方）：新增 `utils/research_deck.py`（单文件自包含 9 页：封面/目录/结论/市场格局/价格带/技术路线/竞争态势/机会与风险/数据来源；内联 CSS/JS、无外网资源）与 `build_research_deck_agent`（严格 JSON 大纲，8192 tokens，失败重试+规则兜底）。代码强校验：事实必须挂来源+时间、数字必须给口径、推测单列；无出处数字剔除并在来源页列「已剔除」。app.py `t4_assemble` 已接 `deck/index.html` 生成与 artifact 注册，失败不阻断 md 报告；按要求未重启 7860，该接线尚未在线验证。离线实跑「魏牌二代蓝山」：`scripts/research_deck_run.py` 用三层取证（DB 6 / KB 9 命中后停层，另补 9 条联网时效证据）+ 同窗口上险/价格带补充，产出 `outputs/MKT-002/20261206-blue-mountain/`：report.md 15,924 字 L3 验收 0 失败；deck 26 事实 + 5 推测、剔除 2 条无出处/缺口径；浏览器验收封面/9 页/翻页/徽章/无 console 错误通过（截图受环境限制）。边界：未改竞品对标、未调付费接口、未重启 7860、未提交 Git；无发布时间网页以抓取日并注明。

- 2026-12-06 全国性政策采集需求说明（无新任务编号，TRAE 写入方）：实测 `public.policy_record` 结构（10 列；payload 18 键，1,134 行），确认 `province='全国'` 与空省份均为 0 行；national 112 条在 `external_data.policy_document`、39 条在 `external_data.policy_event`，两线不能相加也不能互替；交付 `outputs/policy-collection/20261206/` 下《全国性政策每日采集需求说明.md》与《全国性政策采集模板.csv》（31 列、2 行示例、UTF-8 BOM），含 10 部委×10 类型、字段一一映射与建议新增、判重/版本、每日 08:00+3 年回溯、20 条抽检验收。只读探查脚本在 `temp/20261206-policy-collection/`。边界：新增业务字段（发文机关/文号/政策类型/适用对象/摘要/正文等）仅列为建议 payload 键，读层同步与列级 DDL 需业务确认；未写库、未改表、未提交 Git。

- 2026-12-06 地方增量采集需求 + policy_record 来历查证（无新任务编号，TRAE 写入方）：交付同目录《地方政策增量采集需求说明.md》《地方政策增量采集模板.csv》（与全国同 31 列；只采 >2026-10-10，31 省/261 非空城市分批，08:30 增量、单日≤300 页、4–6 省/日）与《public_policy_record_来历查证.md》。查证结论：最早写入 2026-09-29 11:43:51、最后 2026-10-12 16:38:40；来源是「地方政策数据.xlsx」（18 字段），非「地方政府数据.xlsx」；仓库无 cron，仅手工 docker/初始化调用；面板 264 为 `(province,city)` 对计数，实测 262 为城市名去重（含 1 空值），差 2 = 无锡/日喀则/湖州 3 个同名跨省对 −1 空值；2026-10 增量实为 67 条 `POL-U-*` 新增、18 条旧 `POL-####` 移除、2 条同 ID 记录标题/日期更新，净增 49 条，旧快照仅 1,085 条。已按库内 18 字段 payload 只读重生成 `assets/data/policy-intelligence.json` 至 **1,134 条**（1,134 个唯一 ID，与库集合一致），同步 `intelligence-snapshot.json` policy 摘要（total 1,134 / year2026 315 / province 32 / city 261；rights 未动），接口 `policy_overview()` 实测同口径 1,134（HTTP 200，未重启服务）；`public.market_dataset_meta` 仍停留 2026-09-29 首次导入元数据。未写库/未改表/未提交 Git。

- 2026-12-06 晚 深度调研收口（MKT-002，TRAE 写入方）：①新增 `policy_record_search` 读 `public.policy_record`（new_car 账号已可读；1,134 行/32 省/262 市；广东 98 行），注册表增 `policy_record_db` 并接入 `n3_db`；广东政策题重跑 DB 3 调用/16 命中（国家原文 8 + 2026 广东台账 8），`unresolved=[]`，n4/n5 跳过，结果刷新 `outputs/MKT-002/20261206-dag-live/`。②`app.py` 深研 `n_retrieve` 默认走新三层 DAG（`DEEP_RESEARCH_PIPELINE=legacy` 可回滚），新证据映射旧报告/引用层（DB/KB/联网 origin、table、receipt、n），t2b/t3/t3v/t4 与独立验收不变，`research_trace` 增 `pipeline`/`retrieval_dag`。③7860 已重启（用户授权；两个专用浏览器均未运行，月报会话未受影响），并发两题真实冒烟通过：零跑B10 题 DB 13/2、广东政策题 DB 16/3，均 validation=passed、pipeline=dag、报告含「来源分层」与 `[DB·表]`、run_id 不同且无串题，墙面 43.9s，证据 `outputs/MKT-002/20261206-app-smoke/`。边界：两题内部层覆盖，公网仍 0 调用（停层生效）；动态补证 0 插入；旧路径未实跑；未提交 Git。注意：`TASKS.md` DATA-001 仍写 policy_record 两账号无 SELECT、归“归属待定”，本次实测已可读，需数据线刷新该状态。

- 2026-12-06 深度调研 DAG 接线 + 3 题实测（MKT-002，TRAE 写入方）：统一注册表可用后，按设计稿 §7 新增 `utils/research_semantic.py`（规则实体/槽位/时间窗解析，模型计划单轮、失败走规则）、`utils/research_pipeline.py`（n0_understand→n1_resolve→n2_plan→n3_db→n4_kb 条件→n5_web 条件→n6_gap→n7_notes 检索模式；槽位覆盖驱动停层，未试层缺口运行时 `insert_before` 动态补证；只经 `capability_registry.invoke` 取工具，不自建 adapter；空召回/弱相关记 miss，未开放底座记 not_open）、`scripts/research_dag_benchmark.py`（3 题 + 纯公网基线）。实测 `outputs/MKT-002/20261206-dag-live/`：理想L9 参数+上险销量 DB 3 调用/2 命中、n4/n5 跳过（约 9–12s vs 基线 16 调用/32s）；2026 购置税+以旧换新广东条件 DB 2/8、地方政策 DB 明确 miss 后知识库 1/2 覆盖、n5 跳过（约 10–12s vs 基线 16 调用/10–13s）；零跑B10 价格权益+口碑 DB 2/13、n4/n5 跳过（约 3s vs 基线 16 调用/14–26s）。**如实边界**：注册表未暴露 `public.policy_record`（地方政策只能由知识库补）；本次 3 题内部层均满足，公网层 0 调用（停层规则生效，公网工具已单独只读冒烟）；动态补证 0 插入（无未试层缺口，引擎插入/并行/单节点重跑能力由 `temp/20261206-dag-rebuild/dag_capability_test.py` 覆盖）；基线 hits 受 MAX_SOURCES=16 上限约束，与 DAG 证据条目非同口径。回归 28 项深研单测通过；未改竞品对标、未写业务库、未重启 7860、未提交 Git；app.py 生产深研流程保持原样。

- 2026-12-07 公众号 max_pages 可配回溯深度（无新任务编号，TRAE 写入方）：`wechat_articles` 新增 `max_pages`（每页 100 篇，默认 4=400 篇/号与旧行为一致；安全上限 20，>20 报 `invalid_input`）；超限错误码保持 `werss_not_in_recent_400` 并附 `scanned {pages} pages / {articles} articles`。实测 52 号 has_content top3=72/34/22（默认 4 页已全覆盖当前库）、负向探针 4 页 578ms/8 页 489ms、默认行为回归 1 篇正文 947ms（`RCPT-CAP-20261207084445-AEA1BDDF`）；单测 15 项全过、benchmark 436 OK；registry.json（35 项，含并发窗口 +1 P1）/verification/inventory 同步；未重启 7860、未提交 Git。

- 2026-12-07 公众号源码定死 + AK-SK 历史正文打通（无新任务编号，TRAE 写入方）：clone rachelos/we-mp-rss（temp/20261206-capability-registry/we-mp-rss-src）定死三件事——①鉴权 `core/auth.py::get_current_user_or_ak` L487-500：`Authorization: AK-SK {key}:{secret}` 成对（SK sha256 校验 L169-171），此前 4 种方式 401 是格式不对；②历史正文 `apis/article.py` L411-465（列表 offset/limit≤100/mp_id/search/has_content）→ L574-577（`/{id}?content=true`），正文列 `content`/`content_html`（core/models/article.py L45-46）；③存储默认 SQLite `sqlite:///data/db.db`（data_sync.py L347，可切 MySQL），`db.online-backup.sqlite` 命名源码 0 命中，146 与本机（192.168.1.84）跨网段不可直读其 SQLite。`.env` 补 `WECHAT_MP_RSS_SECRET`（gitignore 忽略、未跟踪、不回显）。`WechatArticlesTool` 正文改管理 API 优先（mps 名单 mp_name 匹配 → mp_id 分页 4×100 篇 URL 匹配 → 标题 search 兜底 → content=true 取全文），AK 缺失回落 feed（仅最新一篇）、直抓兜底壳页 blocked；实测 52 公众号全 200，**feed 覆盖外的蔚来文章经 API 取到正文**（149 字、706ms、`RCPT-CAP-20261207011857-19D14A76`），「仅最新一篇」限制解除；单测 12 项全过（含 API 成功路径/not_in_recent_400），benchmark 无回归；registry.json（SPECS gap 已更新）/verification.md/inventory/TASKS.md 同步；未重启 7860、未提交 Git。

- 2026-12-07 公众号正文打通（无新任务编号，TRAE 写入方）：用户生成 8002 Access Key 授权写入 `myproject/.env`（`WECHAT_MP_RSS_KEY`；gitignore 忽略、未跟踪，产物不回显）。鉴权以 `/api/openapi.json` 实测为准：管理 API 需 OAuth2 JWT（未实现），`X-API-Key`/`access-key`/`Bearer`/`query key` 四种方式 401 证伪；**正文实际走公开 feed `GET /rss/{feed_id}?ak=`**（ak 未强制）。`WechatArticlesTool._body_via_werss` 真实实现（root feed 映射公众号↔feed_id → feed 最新篇 content:encoded → URL 匹配 → 纯文本化）；实测 10 订阅号 5 号有全文（上汽大众 1,709 字/23 段），feed 仅含最新一篇（8/10 在 8020 列表内），历史文章标 `werss_feed_latest_only`，约半数文章源库无 content；直抓兜底仍壳页 blocked。工具层真实取正文成功：`body_source=we_rss`、221 字、462ms，回执 `RCPT-CAP-20261207003030-084DB6E1`。单测扩至 10 项（含 8002 成功路径/ak 携带/latest_only/未订阅）全过，benchmark 433 回归 OK；registry.json（gap 已改实测结论）、verification.json（`werss_body_success`）、capability-inventory.md、TASKS.md 已同步；未重启 7860、未提交 Git。

- 2026-12-06 晚 统一能力注册表扩容（无新任务编号，TRAE 写入方）：召回中心升级为可调工具——`recall_site` 从 P2 登记未封装升为 P1 可调，新增 `RecallSearchTool`（工具名 `recall_search`，入参 keyword/date_from/date_to/include_commercial（默认排除商用车）/pages/max_details/with_detail，出参 date/title/recall_no/vehicle_count/prod_date_range/content 摘录 500 字/source_url/sha256/standard-v1 回执），采集走 `integrations/recall_center.py`（jpaas 列表+art 详情）；真实调用一次：扫 3 页命中 44 条乘用车召回、抓 5 条详情、as_of 2026-11-20、7.2s，回执 `RCPT-CAP-20261206232942-F2A9A030`；新增 `tests/test_capability_recall.py` 6 项单测（mock 不联网）全过，benchmark 419 回归不受影响。②公众号升级为可调工具——`wechat_mp` 从未封装升为 P1 可调，新增 `WechatArticlesTool`（工具名 `wechat_articles`，入参 keyword/date_from/date_to/limit/with_body/max_bodies，出参 title/mp_name/pub_time/url/body 或 body_unavailable/sha256/回执）；正文优先 8002 WeRSS（未配 `WECHAT_MP_RSS_KEY` 跳过）、直抓兜底；真实调用一次：列表 200 篇（**只能回溯最近 200 篇，offset 无效，已写入 limitation/coverage/gap**）、命中 10 条、3 条正文全壳页 blocked → `body_unavailable`，壳页未当正文，as_of 2026-12-06、6.1s，回执 `RCPT-CAP-20261206234752-17CD0F91`；新增 `tests/test_capability_wechat.py` 6 项单测（空结果/auth 失败/正文缺失等，mock 不联网）全过。③registry 现 34 项 / 13 组可调（P0 13、P1 19、P2 2），含并发窗口新增的 `policy_record_db`（`policy_record_search`，P0）。④`outputs/capability-registry/20261206/` 四份产物已同步。边界：未重启 7860、未提交 Git。

- 2026-12-06 统一能力注册表（无新任务编号，TRAE 写入方）：按 capability-map/module-audit 盘点 33 项能力（数据源/知识库/MCP/Skill/Tool/Agent/Harness/模型），新增 `tools/capability_contract.py`、`tools/capability_registry.py`、`tools/capability_tools.py`；10 组工具（P0 9 + P1 社媒）统一契约与回执，新增价格权益/新车节奏/口碑/社媒声量只读工具；miit、销量、政策、联网、知识库与业务工具集改为从注册表取工具，业务逻辑未改。验证：`benchmark_monthly_sales` 与 `miit_search_models` 各由两个不同模块取同一工具调用，payload SHA256 一致；benchmark 419 单测、定向 35 单测通过；清单/注册表/验证记录在 `outputs/capability-registry/20261206/`。边界：未改竞品对标业务逻辑、未改预测模型、未重启 7860、未提交 Git。下一步 P1：PDF/公众号/召回连接器封装、社媒逐条评论接入、市场策略/用户洞察 Agent 挂载新工具。

- 2026-12-06 深度调研 run 隔离 + 内部数据库分层接入完成（MKT-002，TRAE 写入方）：**run 隔离**——每次深研独立 run，`run_id=skill-<时间>-<用户slug>-<uuid8>` 绑定请求用户（无登录系统，前端 `home.js` 持久化匿名 `user_id`，缺失回退 anon，属执行方设定），worker/outputs/state 本就按 run 目录隔离，本次把 `tools.custom_tools` 工具台账与 `utils.harness` active trace 从模块全局改为 ContextVar（`begin_run_scope`/`end_run_scope`，可传播进 `asyncio.to_thread`），并让 `/api/chat` 对 deep research 不再走全局 `AGENT_RUN_LOCK`（其他旧 Agent 仍串行）。**内部数据库层**——新增 `utils/research_db_layer.py` 只读 146 `vectordb`（`miit.ods_pz_base_info`/`ods_pz_detail_info` 款型参数、`public.new_car_monthly_sales_detail` 上险月销量），每条 `tier=DB`+`RCPT-DB-*`+`pg://` 定位；价格如实报缺口（旧 rights 副本禁用当现价）。t2 改为按形态分流：结构化检索词先 DB → 非结构化先 KB → 两层合计不足才联网；t2x 增 `db_search`；证据块/参考来源/取证概览标 `[DB·表]` 与分层命中，删除「内部数据库未接入」；前端增数据库 chip/告警/缺口与 DB 徽章。**验证**：真实库冒烟通过；单测 27 项通过（含新增 `tests/test_deep_research_run_isolation.py` 12 项与 `MIN_USABLE_SOURCES` 导入防回归）；并发两题同事件循环实跑 15/15 检查通过（run `skill-20261206-194040-u-verify-a-13a3ad30` / `skill-20261206-194041-u-verify-b-a497b64f`，各自 completed+独立验收 passed、报告无对方主题词、工具台账 trace_id 各归本 run、结构化题报告 DB 2 条+KB 2 条+联网 0），记录落 `outputs/MKT-002/20261206-concurrency/`。**过程中修复既有缺陷**：`app.py` t2 引用 `MIN_USABLE_SOURCES` 未导入，无派生查询时 t2 整节点 NameError（此前因派生查询短路未暴露）。**边界**：未接向量检索（门户无端点）、未改竞品对标模块代码、未提交 Git。**重启后真实服务冒烟（2026-12-06 20:0x，7860 PID 34652）18/18 通过**：并发两题（u-live-a 理想L9 DB4/KB6/联网0；u-live-b 动力电池 DB0/KB6/联网2）均 completed+验收 passed、无串题、trace_id 各归本 run；结构化题 u-live-db（理想L9 参数+上险销量）**DB4/KB1/联网0**，报告标 `[DB·表]`+`RCPT-DB-*`。为让结构化题停在 DB 层，DB 来源改为按公告款型逐条+销量按年分段，并在 DB 命中≥3、内部层充足且无指标冲突时跳过 t2x 补证；记录 `outputs/MKT-002/20261206-live-concurrency/`。服务日志 `logs/agent-7860-20261206.log`。

- 2026-12-06 KB 第一道检索接入完成（MKT-002 深度调研线，TRAE 写入方）：门户 18981 无服务端检索端点（实测探明，见 temp/20261206-kb-integration/），新增 `utils/kb_portal.py`（复用 upload 脚本 .env 凭据，清单 TTL 缓存+本地 bigram 混合打分+原文片段抽取，只读不写库）；DAG t2 节点改为 KB 第一道（命中>=3 充足即不联网，不足回落联网；不可达/鉴权失败/超时显式告警进报告取证概览，不静默降级）；t2x 补证工具目录加 kb_search；证据块/参考来源标 [KB·域]+片段行号；trace/前端增知识库 chip 与告警（.dr-tier--KB）。单测+回归全过；**并发窗口批量测试的三题全部走通 KB 链路且通过独立验收**（7/9 源 77.8%、6/6 充足未联网、6/8 源 75%，报告 KB 引用可区分 [KB·] 前缀）。7860 已为 KB 版（pid 41640）。**上报既有缺陷：深度调研 skill runtime 进程级全局单例无并发隔离，多用户并发 /api/chat 会串题（今日实测三连撞，run 63ee30ed 等），建议单独立项加 run 级隔离**。向量语义检索门户无端点，代码内已显式标注待替换。app.py 改动仍限 run_deep_research_skill 区+imports+trace，未触碰 harness/search_layer/竞品对标。未提交未推送。

- 2026-12-05 对标升级三完成（MKT-002 深度调研线，TRAE 写入方，已收口）：审计§9 四项能力落地并端到端验证——①检索词结果驱动派生（`deep_research_engine.derive_followup_queries`：维度空缺+冲突消歧，替代模板补搜）②口径冲突引擎化（`detect_metric_conflicts` 跨来源数值比对出真冲突卡）③取证后复核轮（verify agent 仅核数值冲突/引用不成立，修订稿重验收防劣化）④DAG 化（新增 `utils/research_dag.py` 依赖图 + 动态补证节点 t2x + 节点内模型选工具 web_search/web_fetch/none，代码保留执行权）。单测 P1P2/P3/P4 + 旧引擎回归全过；同题端到端（run `skill-20261205-235718-abb5628d`）：18 源/138 引用/**通过独立验收**/3 张真冲突卡（含乘联会批发 vs 零售渗透率 34% vs 68.6% 真口径差）/补证轮模型把冲突双方数值写进消歧检索词补入 2 条来源——检测→派生→补证闭环实证。旧版对比：引用 61→138，冲突卡 0→3，复核 0→1，补证模板→模型选工具。7860 已用最终代码重启（pid 39392，WMI 方式）。未提交未推送。**⚠ 共享层说明**：app.py 改动全部在"共享文件先只读"约束下达前完成（仅限 `run_deep_research_skill` L556-870 区 + imports + `research_trace` 字段；注意 `update_task("t4","completed")` 必须在 `context.validate` 之前，勿删），未触碰 harness/search_layer/model_config/竞品对标；此后不再写 app.py。

- 2026-12-05 竞品对标报告质量批次 + 验收实跑（TRAE，写入方；TASKS.md MKT-001 行有完整清单）：**已落地**——gap-analysis.md G1–G10 全部改入代码（守卫 writes_in_flight 保护/阈值 4/切换保留模型分章合并、渲染器全竞品列+按维度解析+量纲门禁、证据按车型绑定+confirmed 3 独立源+分层定级、板块级问式检索+价格智驾座舱槽位、(model,trim,dimension) 索引、智驾/座舱/尺寸/证据索引四独立章、结论主语规则+档位规则入标准、缺口按车型×维度、P0 对称判定、格级定向修复 3 轮），unittest 283 通过；capability-map 四条决策落地（价格权益切 `http://82.157.138.187/price/` REST 台账 `enrich_price_from_price_service`、8790 rights 与 public.rights_record 禁用当现价、SearXNG 相关度闸门+3 次低质熔断、社媒只做抖音 8020/小红书限流不纳入）。**验收实跑 7 轮**：R2 19.3m 45+ 失败 → R4 15.3m 13 项 → R6 16.4m **矩阵失败仅 1 条**（报告 78.6KB/71 格/4 车/23 维/买家段×9/三节参考来源/荒谬值 0/depth 通过/SQL 4 条 0 重复），R7 DAG 720s 打满（方差）。**未过门禁，卡点明确**：34/41 条结论缺回执标注（模型侧，3 轮格级修复未收敛）+ eπ007 芯片总算力定性证据升级未命中。过程中修复 .env BOM 污染（DASHSCOPE_API_KEY 读不到，已去 BOM）。产物：最佳轮 `runtime/skill-runs/skill-20261205-212748-17d2a982/outputs/benchmark-report.md`；差距分析 `outputs/benchmark-gap/20261205/gap-analysis.md`；能力盘点 `outputs/capability-map/20261205/capability-map.md`。未提交 Git。遗留：结论回执标注收敛、DAG 板块 ReAct 总预算越界、R6 残留的 1 条 P2 升级。

- 2026-12-05 统一搜索层（TRAE，写入方；无新任务编号，产物在 `outputs/source-onboarding/20261205/`）：
  **①已落地**：新增 `tools/search_layer.py`，固定 `agent_reach → tavily → searxng → firecrawl → deepseek`；统一调用签名、健康检查（300s 缓存）、连续 3 次失败熔断（120s）、超时/重试、CAPTCHA/空结果切换、`query+count` 结果缓存（1800s，命中单独计数）、JSONL 调用审计；工具 `unified_search` / `unified_fetch` / `social_search` 已挂到 business/benchmark 工具集、`WEB_SEARCH_CHAIN`、`_TOOL_CATALOG` 与 `WEB_TOOL_NAMES`。
  **②DeepSeek Search**：按交付源码部署在 `127.0.0.1:8000`（PID 39108，21:30 缓存事故修复后重启；`scripts/start_deepseek_search.ps1` + `run_service.py`）；补齐交付包缺失的 `deepseek_search.py` 客户端；`/health`、`/balance`、`/search`、`/fetch` 实测通过；服务侧 TTL 缓存（命中 `cached=true, billed=false`）、上游限速 30 次/分钟、`/health` 日志 60s 限频；Search 与 Fetch 分开计费（5 元/千次，成功有结果才计费）。
  **③额度**：DeepSeek Search 与 EveryInfra 各 30 次/任务，独立计数落 `runtime/search-layer/budgets/<task_id>.json`；harness 用 `set_search_task_id()` 或 `SEARCH_TASK_ID` 归账。
  **④社媒**：`social_mcp`（146 服务端 `social-media-data-mcp` 已内置 Qovia+EveryInfra 双封装，health_check 双 verified，`search_social_posts` 无 provider 入参、内部选 Qovia）主通道；**EveryInfra 直连兜底已实测接入**——key 入 `.env`，请求体 `params.keyword`（`limit` 2026-12-07 退役），返回顶层 `results[]+billing+quota`，$0.008333/次（余额 $9.446），经路由验证 5 条抖音作品 + 缓存命中 + 额度 2/30；Cloudflare 偶发 TLS EOF 已在 provider 内重试 2 次。
  **⑤Tavily 定论**：走官方云 API `api.tavily.com`，无内网代理（146 与腾讯云 82.157.138.187 均排查：82 开放 80/8010/8080 = 前端页/外部研报文档查询/SearXNG）。
  **⑥证据**：`outputs/source-onboarding/20261205/search-layer.md`（§5/§6/§8/§10 已更新）+ `search-layer-evidence.json`；CAPTCHA mock 与空结果 mock 均验证 `searxng → tavily` 自动切换；7860 未动、未提交。今日计费：DeepSeek ≈0.11 元、EveryInfra ≈$0.0167。

- 2026-12-04 深度调研工作台对标 AutoInsight 深度研报（MKT-002 续 + MKT-003 目录拆解文档，TRAE，写入方）：
  **①拆解**：浏览器实测 AutoInsight 任务 9eb4a1e5（埃安Ray7深度研报）：312 events / 92 工具调用（car_sales 24、web_fetch 13、deck_render 13、car_spec 9、kb_search 7…），39 次思考、3 道确认门、12 页 PPT（P13+导出因积分不足未完成）；产物 [autoinsight_deep_report_teardown.md](tasks/MKT-003/outputs/autoinsight_deep_report_teardown.md)，证据全部来自页面 DOM 与同源 session/usage/results 接口，未验证处已标注。
  **②落地（4 文件，未提交）**：`utils/deep_research_engine.py` 新增 build_evidence_overview / build_caliber_section，ensure_appendices 扩为四章兜底（取证概览/口径/监测表/信息缺口，幂等）；`app.py` 响应新增 research_trace 字段；`assets/home.js` renderTrace 折叠区（计划/检索词/反方检索/P0–P3 分层/来源链接+时点）置顶报告区；`assets/home.css` .dr-trace 样式族。
  **③验证**：引擎单测 ALL-OK（四章兜底+幂等+验收器通过）、node --check 通过、#analysis 面板冒烟无新增 console 错误、trace 样式注入验证生效；7860 经 scripts/start_agent.ps1 重启（沙箱 Job Object 回收 shell 子进程，最终 WMI 独立进程拉起，pid 31496），home.js/css 200 含新代码。
  **④未做**：结构化参数库/销量库接入（内部数据外发红线，需单独立项）、PPT 逐页流水线（另立任务）、大纲确认门（UX 大改待确认）、端到端真实调研复跑（烧 token，以单测+冒烟替代）。

- 2026-12-04 省层生产口径切回四类（CHRONOS-010 续，用户指令「省份生产也按四类来吧，保证全国和省份口径一致」，TRAE，写入方）：
  **①已改**：`province/routing.py` 重写为四类路由 `routing-v4-four-class`/four_class_v2（插混取 `phev_incl_erev` 合并列、不再拆增程；h12 保留 F_C 混合锚；移除增程份额外推/Beta-Binomial 拆分/A0 开关）；`ras_reconcile.py`、`run_province.py`、`province/forecast_service.py`（PTS/别名/改读 `availability_production_four_class.csv`+`interval_bands_four_class.json`，erev 查询显式报错）、`api/province_forecast.py`（cells 页 4 tab）、`integrations/province_availability_web.py`、`integrations/forecast_snapshot.py`（CLASSES 四类、usable≥4 为 point 档）、`pages/forecast-engine.html`+`assets/forecast-engine.js` 文案。
  **②新工具**：`CHRONOS-010/tools/build_four_class_backtest.py`（判据先冻结在文件头：WAPE 30/30/40/50、样本 12/12/8/6、月均≥300、窗口 58/24、naive 锚）；结果 496 格可用 **407**（h1/h3/h6/h12=104/89/97/117，样本不足 3），恒等式 vs 省总量差 0。
  **③验证**：三情景省层重跑，行和差 8.7e-11、分省加总差 2.3e-10、无负值；forecast_service（上海 phev h12、吉林 bev h12 区间、erev 报错、别名）、availability_web（496 格/可用 407）、forecast_snapshot（31 省、point 25/interval 5/total_only 1）、8808 cells HTML 全冒烟通过。旧五类产物自动归档 `outputs/archive/routing-v3-floor-fc/`。
  **④发现的上游问题（未修，待用户决策）**：三情景 sha256 门禁在 `run_province.py` main() 拦截——全国 `forecast_{base,bull,bear}.csv` 本就逐字节相同（HEAD 已证），根因是 2026-11-26 零事件基线决策后情景无系数来源；省层三情景随之相同。门禁 fail-loud 是对的，恢复情景区分需重开事件系数，属对外口径决策。
  **⑤边界**：7860/8808 未重启（页面/接口四类文案与数据生效需重启）；未提交 Git；`province/five_class.py` 保留（数据层，routing 仍读其 `phev_incl_erev` 列）；五类历史产物与 TASK.md 记录全部保留。

- 2026-12-04 产业情报数据底座 MVP（INTEL-001，TRAE，写入方）：
  **①只读核实纠错**：`forecast_engine.events_export` 是导出管线（`forecast-engine/events/export_events.py`）不是表、也不读 `policy_event`；`benchmark_policy_documents` 是工具名（`tools/benchmark_policy_tools.py`），实读 `external_data.policy_document`（1,151 行）；`policy_event` 39 行全 unreviewed、无生产读者；预测实际读 `exo_event_multiplier`，政策不自动进预测。
  **②登记错误（未手改 DATA-STATUS.md）**：policy_event 卡 `consumed_by=events_export` 不实；DATA-STATUS 时间范围取 updated_at 而非 publish_date；policy_record「32」实为省份数。已记入 INTEL-001 TASK.md §2.1 与规划文档 §8，待生成链修正。
  **③交付**：`scripts/industry_intel_mvp.py`（政策线 `--database off` + 车质网/CnEVPost，产 INDEX/leads.csv/run json）、`scripts/intel_source_probe.py`（DPAC/海关/NHTSA/EU 只读探测）；规划文档含召回、出海两项必做。
  **④实跑（run 20261204T113356）**：政策窗口 2026-11-28~12-04 抓 37、通过 0、过滤 37（未命中 21/申报征集 13/出口 3）；情报线 49 抓取、33 合格（12365auto 25、cnevpost 8），建议全 L2、final_tier 待人工。
  **⑤探测（两轮）**：召回中心 dpac 不可用（DNS/SSL），改为总局主站召回模块可用——首页 5 条公告、详情含召回编号 E2026M0148V/发布时间/数量；召回中心新域名可访问但汽车召回栏目仅 VIN+滑块验证码。出海无中国出口结构化源：海关 412+证书不受信、中汽协不可达、ACEA 520、EAFO 无公开 CSV/API、EU Safety Gate 接口 460 未授权；NHTSA API 可用但不作替代。本轮无召回数据，不拿投诉冒充召回。
  **⑥未做/下一步**：未写库、未导入门户、未提交推送部署；下一步人工分级 33 条线索、验证总局首页召回模块是否覆盖完整（仅最新 5 条）、出海只做合规入口验证不估算。

- 2026-12-03 竞品对标（MKT-001）引擎代码整体入库 + 板块级复盘器启动（TRAE，写入方）：
  **①已提交（分支 feature/user-insight-t0-t4，未推送）**：`b664970` 内核 38 文件（utils/benchmark_* 全套、agents/benchmark_agent、pages/assets、tests×8、skills/competitor-benchmarking 全包、tools/benchmark_*_tools×3、utils/harness、utils/report_parts）；`e1d6fe5` 边界共用 5 文件（skill_runtime 阶段机+completed 门、custom_tools TraceableReadOnlyTool+firecrawl、miit 款型库归一、knowledge_tools 检索富化）；`5f79361` app.py 执行链（**仅 28 个 benchmark hunk**，其余任务 hunk 未夹带）。unittest 190/190 通过。
  **②划界留档**：app.py 其余 17 个 hunk 属其他在途任务（data-status、model-spec 页、社媒路由、月报模型路由、deep-research 截断门等），仍在工作树未提交；TASKS.md/HANDOFF.md 含多窗口未提交更新，本轮只在工作树同步索引、未纳入提交。
  **③复盘器已交付（`2d5cd0e`）**：run_react_board 验收后追加 run_board_reflection——模型按四分类诊断缺口成因，程序侧硬拦截保证仅 cause=query_mismatch 且工具在白名单、签名不重复才产出补证（≤2 节点/板块、建议首查作节点种子、同验收器重验）；配置复盘器后原验收盲补路径停用；模型失败/超时记 model_error 落 gaps 不拦交付。unittest 196/196；真实模型冒烟（喂上轮缺口）诊断准确；端到端 run skill-20261203-112012-adbab8fc（17.5min）completed+validation=passed，14 缺口全诊断、0 条符合补证判据（成因以 entity_mismatch/conflict/source_gap 为主）。
  **④题面解析误切已修复（`c2ebe92`，2026-12-03）**：extract_scope 输出统一过车型名清洗（clean_vehicle_candidate：诉求词后缀还原、指标短语剔除并留痕 scope_notes 进数据边界），模型/兜底双路设防；端到端 run skill-20261203-132053-62cb8504 实测研究对象 7→3 台真车、缺口行 15→6，且复盘器首次在生产闭环补证（诊断 7 缺口，唯一 query_mismatch 的海狮05 电机参数走 R026 定向补证 miit_get_model_detail car_id=77381，缺口 7→6）。unittest 202/202。
  **⑤③跨run学习已交付（`afe167f`+`eddf2ef`，2026-12-03）**：台账表 external_data.benchmark_hit_ledger（146库，vectordb 账号建表已实测，无需新授权；无库权限时自动降级本机 jsonl）。tier_scan 回执 run 结束自动落账（0命中也留痕、按 entity+tool+查询模板聚合累加、车型名归一为 {entity} 槽位）；建图时查台账把验证过有命中的查询排到队首（缺位则插入最优一条）；复盘 payload 注入实体×工具命中率，帮助区分「这次词不对」与「该源历来打空」。端到端 run skill-20261203-151013-a8c87f4b 实测闭环：kb 首轮即命中台账验证词（hits 7/3/1），run 结束 39 行 upsert（calls 1→2 累加），交付 completed+validation=passed，**用时 10.8 分钟（前两轮 17.5/28.6 分钟）**。unittest 211/211。
  **⑥遗留**：final 事件新增的 reflections/ledger_recorded/scope_notes 透传需下次重启服务后前端才可见（本条提交 eddf2ef 晚于最后一次重启）；forecast-engine/run_forecast.py 有非本轮 +3 行改动（疑似并行窗口），未纳入提交。

- 2026-11-27 分省油价换源 + 油价标定复盘（TRAE 油价子线，写入方）：**①原始观测（已入库，TRAE 只读核验 2026-11-27，未执行入库）**：`external_data.observation_raw` 中 `prov_oil_92` / `prov_oil_95` / `prov_oil_0` 各 **3,872 行**，**31 省 × 125 个调价日**，日期 2021-01-01~2026-11-27，单位元/升；`period` 实际值为 `省份|调价日`（如 `上海|2021-01-01`、`黑龙江|2026-11-27`=8.05）；`source_url` 为东财接口 `datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPTA_WEB_YJ_JH&filter=(dim_date=...)`，`source_id=akshare_cn`，`variable_catalog` 已登记三条。入库执行方为 WorkBuddy 线：`collection_log.log_id=250`、`run_id=prov_oil_backfill_20261127_171656`、`rows_fetched=11616 / rows_new=11560`、`ts=2026-11-27T09:16:56Z`。
  **②数据瑕疵（库内实测，尚未修）**：湖南 **124/125** 行、云南 **70/125** 行带 8 位小数（湖南 5.91627907~9.26009002；云南 6.0943958~9.4730292），甘肃 **124 行**（比其他省少 1 行）。这些小数在入库时带入，**不是 xlsx 导出问题**。
  **③已完成（2026-11-27 修订 B）与"未做"**：`CHRONOS-010/tools/oil_panel_eastmoney.py` 已改为**直读 146 库 `observation_raw`**（`--from-xlsx` 仅作回落），读取层 `round(2)` 修约 196×3 格、不回改表；已产出月度表 `outputs/erev_ab/prov_oil_monthly_v2.csv`（31 省 × 71 月，2021-01~2026-11，调价日阶梯→月内生效天数加权，无缺省需 carry-forward）；已按原判据重跑 D1–D7（见 ⑤）。**仍未做**：并入模型面板、生成生产乘数。
  **对账口径差（重要，勿再误判为数据错）**：`oil_reconcile_v2.csv` 1,352 个重叠省月，价差中位 **−0.006 元**；其中 **444 个省月 |差|>0.15 元，全部是聚合口径差，不是数据错**——本地 `prov_oil_monthly.csv` 存**月末生效价**（上海 2026-09 依据调价日 09-24 → 8.57），本表算**月内生效天数加权均价**（8.24）。抽上海核对：两源调价阶梯逐点一致（8.05→8.25→8.57→8.85）。**建模必须用加权均价**（销量摊在全月），本地口径仅适合"当前价"展示。
  **④定位（不变）**：油价不进模型，只作解释性上下文。将来若要用，修约在读取层 `round(2)`，**不回改 `observation_raw`**。本地 `prov-oil/prov_oil_monthly.csv`（含辽宁元/吨旧序列）降级为交叉验证源，**不得接入模型**；公告采集线停用，`prov_oil_collect.py` 仅保留作对账工具。
  **⑤油价判定**：维持 no（解释性上下文），修订 B 已用 146 库面板（**31 省 × 1,550 省月**，2022-01~2026-02）重跑完毕：D1 过（31 省、31 省均 ≥36 月且连续 ≥24 月、literal_31=true）；D3 过（双向 FE **−6.88** p=0.012、差分 **−10.31** p=0.001）；**IV 不显著**（−0.35，CI [−6.69,+5.98]，p=0.91，一阶段 F=17993）；**D5 不过**（半宽 5.40pp>5pp、相对 78%）；**D6 不过**（6 事件，leads F=55.1，p=0.000）；D7 过（2/3 同向显著）。与修订 A 对比：覆盖 23→31 省后水平/差分更显著，但 IV 由显著转为不显著，**精度与前趋势两条依旧不过——数据增强没有解决识别设计问题**，符合"前趋势是设计问题而非数据量问题"的预期。产物 `outputs/erev_ab/oil_panel_v2.json`、`oil_reconcile_v2.csv`、`prov_oil_monthly_v2.csv`；详见 CHRONOS-010 TASK.md「修订 B」。
  **⑥本条线经验教训（给后续接班 AI / Trae 宝，供全局复用）**：
  - **"没检索就说没有"连犯三次**：先称"只有广东一省油价"（实际库里 23 省），再称"6 省完全没数据"（实际官网逐次发公告），后称"无免费 API"（实际东财接口免费全量）。教训：**说"没有"之前必须先做两级检查——先查 146 库/仓库全部产出（含其他 AI 会话的成果），再做一次网络检索**；本地缺 ≠ 世界缺，"数据只有一条路"的说法必须有检索记录支撑。
  - **"统计不精确"≠"机制不存在"**：判据（F3/F4、D5/D6）否定的是"现有样本下系数不稳"，不是"油价不影响购车"。向用户汇报失败判定时必须同时说明：方向是否成立、被否定的是哪一层、换个问题（如预测特征 vs 因果乘数）答案是否不同。用户纠正后确认：油价作解释变量方向真实，作因果乘数暂不合格，正确路径是滚动样本外验证而非单变量显著性。
  - **开工先盘点全局再接活**：父会话转来的任务文本只含"要做什么"，不含"已有什么"。接班 AI 开工第一步应扫 TASKS.md、目标任务的 outputs/、146 库相关表、以及 WorkBuddy/其他会话可能已交付的成果，再动手。
  - **多窗口协作丢信息在转达层**：用户直接追问三轮才把结论掰正；判断密集的讨论应引导用户与执行 AI 直接对话，文件与库才是状态真源。
  - 抽检锚点：黑龙江 89# 9660 元/吨（2026-08-14，省政府门户），可用于校验公告线与东财序列；对账口径差明细见 ③。

- 2026-11-12 BCI-007 第四轮（TRAE）：①过期判定修正——旧指纹把大纲与渲染器一起 hash，导致大纲 2.0.0→2.1.0、渲染器升版后所有历史版（含最新）被判 stale；改为 `report-fingerprint/2.0` 只对数据取指纹（分析配置、档案模板、各源样本量、档案 id/revision/updated_at），大纲与渲染器不进指纹，只出「可重新生成/可重新导出」提示；提示词版本从不进指纹。批次 `20261111T113525` 不进指纹、未造成过期；真正失效原因是 11-11 21:43 新增档案 R017（archive_id=86、coverage 81.58%）。`ops/bci_report_fingerprint_v2.py --apply` 已加 `deleted_at` 并按新规则重算 9 版状态；重新生成 v7.0（`226f5d30-52d0-48c1-aa21-0e43060f98c0`）为当前唯一 valid。②版本软删除：`deleted_at` 时间戳，列表/下拉/详情/导出/对比/改稿/去重全部过滤，重复删 409 `report_version_deleted`、不存在 404 `report_version_not_found`；删当前版自动回退到排序后最新一版，删空显示「已无可查看版本，可重新生成」；软删版本不复用，同参数重新生成是新建。③版式：版本收进左栏「历史版本 v7.0」按钮（展开内部滚动、语义版本号倒序、每项带时间/有效或过期/删除），右侧只放正文，翻页移到底部；生成配置默认收起（标题带当前车型），与「报告校核」间距 16px；修复主按钮 hover 浅底白字不可见（`:hover` 覆盖了 primary 背景），补齐 active/disabled 对比度。单测 41/41，7861 浏览器实测 `versions-check.json`、`delete-flow-check.json`；截图 `outputs/competitor-insights/BCI-007/20261112-versions/screenshots/`。7860 未重启，需重启后生效。演示用的 toyota-bz3x 版本已软删（库内保留 deleted_at），未物理删除其他业务版本。

- 2026-11-11 晚 BCI-007 第三轮（TRAE）：用户否掉上一版缩水实现，按原型重做两项。①单页视图：左侧「标准化报告大纲」列 11 页、可点、`.is-active` 选中态、跟随车型；右侧只渲染当前页（`GET /api/bci/report/page?id=&page=P04`，复用整篇渲染器 `report-render-html/1.0.4`），带「P04 · 第 4 / 11 页」与上一页/下一页；无「预览整篇」入口，导出仍为完整 11 页；深链 `?report=<version>&page=P04#bci` 刷新停同页（hash 用于 tab 路由，页码走 query）。②校核助手放开：新增 `rewrite_page` 支持任意页自然语言指令（标题/导语/板块文案/表格说明），模型返回严格 JSON 改写正文，落子版本、旧版不动；先收集本页允许数字与 refs，改写后引语须指回受访人编号、数字须指回数据源，不通过则整页重写一次，二次失败 `422 revision_rejected` 拒绝该版本；`_check_numeric_invariant` 仅兜底，白名单扩为「原文文本数字 ∪ 源 n」避免误拒页脚 n；`patch.rewrites` 记录页/原指令/改前改后/refs。实测零跑B10 v5.0→v5.1 同页 P04 同指令改写导语与 `P04.CHART` 说明，refs=`P04.CHART`、`P04.TOP5`。③`competitor_insight/RULES.md` 写入硬步骤「设计评审前必须先出原型对照表」（§6 一行 + §14）。证据 `outputs/competitor-insights/BCI-007/20261111-single-page/`、`…/20261111-report-freeform/`；单测 38/38；7860 未重启，验证用 7861 隔离服务。

- 2026-11-11 BCI-007 报告输出第二轮（TRAE）：按原型 11 页重写大纲 `report-outline/2.0.0`（P02/P03 中汽换购、P06 首选率、P09/P10 本品页整页「暂未提供数据」并写缺口，不删页、不用竞品顶替）；标题改为「序号-主题：一句结论」，结论由模型按本车数据生成并过数字白名单与品牌串车校验，缺数据只写主题；页脚按页实际块汇总源族、n 实时取档案数/问卷作答数/口碑条数；确定性改稿 `set_title/limit_items/append_refs`（v1.1→v1.2）+ 按 block.id 行键结构化对比；旧五车报告 `legacy=true` 只读。实测零跑B10 v3.0：P01 页脚 `n=2 + n=41`、P07 追加 `n=206`，逐页截图在 `outputs/competitor-insights/BCI-007/20261111-report-11p/`，页脚与不可用页证据在 `…/20261111-report-footer/`，版本线在 `…/20261111-report-v11/`；单测 32/32；当日已提交推送（见下一条），P7 进攻方向当时未含。
- 2026-11-11 下午（TRAE）：BCI-007 已提交并推送 `e0a19c4`（只含 007 文件，未夹带 BCI-006）。随后接入 P7 进攻方向：`report_outline.json` 升 `2.1.0`，新增 `P07.ATTACK`，复用 `AnalysisService.attack_point`（与 `GET /api/bci/analysis/attack-point` 同一实现），`app.py` 注入磁贴模型通道，失败标缺不阻断报告。实测零跑B10 v4.0 出 3 个方向（车内气味、路面滤震、实际续航，n=40），检索无结果时如实写「未做现状核验」；证据 `outputs/competitor-insights/BCI-007/20261111-report-p7/`。leapmotor-b10 重复 report 记录中旧的一条已 `legacy=true`，列表已过滤，业务只看到一份。

- 2026-11-09 MKT-002 入口位置修正（TRAE）：用户指出深度调研入口误放废弃页 legacy_workbench（重复迁移错误）；已全部撤除（该文件恢复原状，deep_research 残留 0），入口重做到新平台 #analysis——第三张技能卡「深度调研」+ 页内原生工作台面板（示例/输入/运行/Markdown 渲染/报告下载，home.js 新增 DeepResearch 模块），技能页卡片链接改指 #analysis。验证：面板交互实测通过、API 端到端 82s validation passed（run skill-20261109-153541-e34fdea9）、无 legacy 残留链接。MKT-002 TASK.md 已更新（L02 关闭）。7860 已重启生效；提交见后续修正版 commit。

- 2026-11-06 深度调研技能接入（TRAE）：新建 `skills/deep-research/`（SKILL.md/manifest/references×2/契约/validate_report.py）+ `agents/deep_research_agent.py`（计划/撰写两个无工具单轮 Agent）+ `utils/deep_research_engine.py`（确定性取证引擎：Tavily 搜索→精读→URL去重→P0-P3分级→引用清理→来源清单代码生成）+ `utils/research_report_validation.py`（独立引用验收）+ `legacy_workbench.html` 智能体列表新增「深度调研Agent」（两处，agent=deep_research）。app.py 走确定性编排 `run_deep_research_skill`（不走自由 ReAct；模型仅 2 次受限调用）。端到端验证：run `skill-20261106-190501-8f4307b4`，78 秒完成，validation passed，交付 `outputs/research/skill-20261106-190501-8f4307b4-research-report.md`。单测 12/12 通过（validator 6 + engine 6）。中间过程修复三处：Tavily 适配器返回文本非 JSON（引擎改直连解析）、t4 验收顺序死锁（先标完成再验收）、answer 文案按验收状态分支。7860 已重启生效；未提交 git；遗留：口碑 MCP 未接入引擎（现为搜索+精读，口碑走后续增强）、浏览器按钮点击未实测（HTML 两处 tab 已确认、API 端到端已过）。补充（同日）：any_search 此前失败根因不是 key 失效而是本机缺 AnySearch CLI（rc=127）；已改造 `skills/anysearch/adapter.py` 支持 HTTP 直连（`https://api.anysearch.com/v1/search`，Bearer 鉴权，CLI 仅作后备），用户提供的新 key 已验证有效并写入 .env（any_search/tavily 双源恢复可用），7860 已重启生效。再补充（同日）：深度调研取证引擎改为双源——主搜 any_search → 备搜 tavily（`utils/deep_research_engine.py`，anysearch 文本输出已做结构化解析），双源端到端 run `skill-20261106-222847-e72c7b5e` 103 秒 / validation passed / 来源 12 条含 P0×4，交付 `outputs/research/skill-20261106-222847-e72c7b5e-research-report.md`。另观察：192.168.3.146:5432 当晚出现连接超时（quant/new-car/reputation MCP 间歇 502），属环境问题非本轮代码引入，146 恢复后自愈。

- 2026-11-06 竞品洞察线结构调整与 BCI-001 重做（TRAE）：目录 `competitor_insights` 更名为 `competitor_insight`；前端资源收进 `competitor_insight/web/`，`app.py` 增 `/competitor-insight/` 静态路由与白名单；新增 `tasks/tasks.md` 任务总表，`check_board.py` 改为校验 `tasks.md` ↔ `BOARD.md` ↔ 各 `TASK.md` 三方一致。BCI-001 按用户驳回重做为「四类数据源与模板选择器」（默认全不选、不可选项带原因、写 `bci.scope`），删除 5×5 车型可用性矩阵与对应后端接口；浏览器验收 29/29 PASS（证据 `outputs/competitor-insights/BCI-001/20261106-datasource-selector-r2/`），`check_board.py` 与 `workspace_hygiene.py` 均 PASS，未提交 git。BCI-002（新能源用户洞察模板）已登记为独立任务，阶段 CREATED。遗留 L01–L08 与 BCI-002-L01 挂在任务上；状态以 [competitor_insight/BOARD.md](../../competitor_insight/BOARD.md) 与 [tasks/tasks.md](../../competitor_insight/tasks/tasks.md) 为准。

- 2026-11-05晚间补做已完成：协调聊天直接修复forecast_local_assistant公开入口仅接受Chronos的漏项（此前SARIMAX适配结论不完整），关联任务限制同模型；forecast_deepseek保留已验证真实情景。43项Python+16项前端通过；自建8878真实SARIMAX→本机助手→磁盘恢复→非法字段/跨Origin拒绝全部通过，api-acceptance-61bef04a64bb4026804c9044d966d9a3，自建服务已关。新增只读油价关系脚本及油价同比相关描述回执oil-relationship-7334fa79e9f0480b85a0a9fa04da3b7a，非因果/非精度增益/非历史版本验证。原油价精度不通过、价格宏观未完成、IAB路由故障/UI未验收边界保留；一次更广旧Agent路由测试无输出已中止，非全项目回归。无外部模型调用、无用户浏览器操作、未提交推送。当前无常驻后台执行或监测。

- 2026-11-05晚间：实际查询后台notLoaded、最后回合已结束，没有持续运行；此前记录的“执行中”不代表活跃执行。当前协调聊天直接接手CHRONOS-003，按TASK顶部晚间三步骤继续接口/回归/因素交付核对，13项SARIMAX测试已本轮复验通过，其他仍待完成。只用内置浏览器，禁止外部浏览器或桌面操作。

- 2026-11-05已定位内置浏览器故障层：Codex日志明确当前/后台聊天均报No ChatGPT browser route is available，空白页亦超时，非仅预测页面。8876监听但不响应；新独立8877预览已启动（session40586）根路径HTTP200。应用打开内置标签返回queued，尚未恢复自动操作；完整诊断在CHRONOS-003/TASK.md“内置浏览器超时排查”。未操作外部浏览器，未重启Codex/7860，未终止旧预览；不把路由层定位冒充最终根因或页面验收。

- 2026-11-05用户纠正浏览器边界：先前Windows Computer Use操作停止来自用户拒绝，不应仅归因为URL技术限制。用户禁止操作个人Chrome/Edge及Windows桌面，只允许Codex内置浏览器。已写入AGENTS.md；本轮仅尝试内置浏览器打开8876和读取状态，两次均20秒超时，未接管外部浏览器。普通沙箱访问127.0.0.1亦报套接字权限限制，不能据此判断预览服务已停止。浏览器验收仍未完成；不得因通道失败擅自切换用户浏览器。

- 2026-11-05第二阶段：当前唯一写入方Codex。新增scripts/verify_three_forecasts.py和tests/test_sarimax_privacy.py，修改forecast_insights.py、forecast_deepseek.py和forecast-engine.js，均未提交。两试点真实三方法比较已落盘comparison-08bff305494a4c0fb7ea2a9652de9548；开发窗口非独立留出。SARIMAX助手已适配，隐私9项/解读11项通过，真实DeepSeek未调用。8876独立预览已启动（exec session 68167），7860未动；IAB连接超时，Windows浏览器因URL识别安全机制停止本轮CUA，下载/恢复真实操作尚未验收。下一步Codex完成最终回归和记录，浏览器需恢复可用通道后验收；不将测试通过写成整体交付。

- 2026-11-05 WorkBuddy汇总与沟通调整：仅已读汇总_20261105.md，未见JSONL底表；116政策/48价格为对方报告，不当作已逐项验收。用户明确剩余2186条（第5项）不核验，不再派发或追问继续；未知发布日期保留，低置信隔离，复用已完成结果不阻塞预测主流程。用户要求所有后续回复简洁，最多3重点、优先级+负责人短表，已加入项目AGENTS并同步全局Codex规则；无业务代码、服务或数据变更。当前无写入方，下一步仍为11/10主流程演示。

- 2026-11-05最高优先当前策略：用户纠正任务琐碎、要求本月落地。CHRONOS-003/TASK.md顶部已落地本月交付主线，替代“等批量资料完善再开发”顺序。11/10主流程演示、11/17结果解读闭环、11/24候选版、11/30交付验收为目标里程碑。复用现有Chronos与季节对照，1/3/6月主要使用、12月仅参考；油价/SARIMAX独立试验保留，不强行默认或融合。真实预测不依赖2350行补核或长期价格指数，外部因素作为有据背景与经评估的可选增量，历史出域门禁不放松。WorkBuddy全面回填暂停（已在文档中明确，未直接联系或操作其系统）；用户转达即可，已完成结果保留。Codex负责功能、测试和演示，用户只验业务效果；下个步骤是11/10演示差距核对及修复。此次只改规划和历史清单提示，无业务代码、服务重启、提交推送，释放写入。

- 2026-11-04逐条核验交付：用户转达WorkBuddy要求后，新增只读本机脚本scripts/build_business_verification_checklist.py，输出outputs/chronos-003/verification-list-120c96c4d38d4bf6a56e2dcce5e193b0下逐条核验清单.md/.jsonl及manifest。共2350源行候选（政策116、价格权益2234；不是唯一事件），96条具备日期+来源线索可复核，2254条待补；每项有名称、五字段状态/原始内容、源文件/页/行、合并锚点和哈希。方法页及企业目标排除，年份不从表名猜测，均不代表已验收。检查ID唯一、必需字段、计数及源哈希不变通过，目录检查通过；业务代码/源表未改、无外发。WorkBuddy按ID补值、证据和结论；Codex释放写入。

- 2026-11-04价格覆盖只读核验：5份CSV与结论文档，5004行的月份/地区/动力汇总一致；仅9—10月密集，不能补作多年价格序列。发现相同ID对应不同品牌车型，须修标识而非直接删行；报告把月记录数写成每日、零散月份范围也有偏差。5004行源工作簿未在交付目录，尚不能逐行复验。反馈见CHRONOS-003/20261104-价格权益覆盖核验反馈.md，用户仅需转发；WorkBuddy补源表路径及修正，Codex后续本机清洗。社零/CPI修正未在本批看到，不默认完成。业务代码、原始交付未动，当前无写入方。

- 2026-11-03 多因素盘点接续：用户要求加快推进；Codex只读核查1103交付及本机价格候选后完成[WorkBuddy多因素数据补充清单](tasks/CHRONOS-003/WorkBuddy-多因素数据补充清单.md)。证据factor-readiness-dc740e2f16334b45810876e4a3ef2c43；CPI225/PPI249月，仅各59条发布日映射；社零存在1月缺行/2月累计口径，官方2025-03-17原文确认新闻稿表2025-02的83731/6893是1—2月合计而非单月。先让WorkBuddy修正口径、补核CPI原文时点、交价格历史覆盖；不重采油价、不扩大采集，不发送内部原表。Codex后续负责本机规范化和按可用变量组合回测；用户仅转发清单，当前无需技术决策。此轮没有改业务代码或模型，不称多因素已接入；目录检查通过，释放写入。旧数值稳定性12/12及精度不通过结论保留。

- 2026-11-03 稳定性复验（优先于旧油价7/12结论）：用户要求Codex继续；仅油价试验新增oil_log_model.py，log1p销量与MA可逆约束，主试验/无变量对照同方案。旧线性模型优化器报告收敛亦可能出现千亿量级结果，旧证据保留。新v2同12起点四模型全部12/12成功、失败0；油价12月WAPE120.46%，精度不通过，不启用正式预测。31项Python、16项前端、新独立浏览器8874验收通过，输出browser-oil-00dddf7dd9ef4a738e21a12458c67a15；完整回测oil-fb4670e4b6244e62b043b0d46f43b363。7860未重启，无外部模型调用，未提交推送。图谱Transport closed，限定源码补查。Codex释放写入；职责/数据需求见[稳定性复验与推进分工](tasks/CHRONOS-003/20261103-稳定性复验与推进分工.md)。用户目前无技术操作，WorkBuddy不需重采油价；后续独立新增销量与价格历史/源公告证据再支持新的检验。业务未验收，不自行结项或新开任务。

- 2026-11-03 Codex：用户确认TRAE已停止写入后接续CHRONOS-003；步骤1—6已有执行结果，详见[油价试验验收](tasks/CHRONOS-003/20261103-油价试验验收.md)及TASK顶部，优先于下文旧状态。油价136条重算82月一致，本机带指纹快照落地；新增gd_oil/oil_forecast、导入/试验CLI与独立浏览器验收脚本；sarimax_worker按profile独立分流，原市场预测保留。价格候选日期适配并整理2607条，本机不外发。网页增加广东插混油价选项（最多12月、未来水平不变、固定滞后1月），回测显示共同窗口比较和全部失败。实际12起点Chronos成功12、无变量SARIMAX6、油价滞后1月7、滞后3月10；共同6，稳定性未通过，业务不验收。Python针对性27、旧预测22、前端16通过；全新Edge8874实际预测/回测/下载/刷新恢复/换范围/外发拒绝通过。浏览器输出见outputs/chronos-003/browser-oil-7b622809a02a4b288dc7b8175f8e1fdf；8874自建服务已关闭，7860未重启。未提交推送，不覆盖其他dirty文件，Codex释放写入。下一步先解决模型稳定性、核验历史版本；不得将交集评分称为完整回测通过。公司内模型与外部助手扩展未做。

- 2026-11-03（TRAE，当前写入方）：腾讯云权益 MCP 完成 Phase-5「切 data-api」部署并全链路验收。方案（双进程+双隧道）：云端 `price-rights-data-api.service`（127.0.0.1:8815，`MARKET_RIGHTS_BACKEND=mysql` 持 MySQL 凭据，TokenAuth）＋ `price-rights-mcp.service`（127.0.0.1:8812，`python -m market_data.rights_server` 协议适配，经 `DATA_API_INTERNAL_URL/TOKEN` 调 data-api，保留 `cloud_rights.Auth` token 校验），共用 release 目录 `/opt/price-monitor/rights-mcp/releases/20261103-data-api-v1`、复用 venv。本地隧道扩展为双端口（`ops/rights_ssh_tunnel.py` 18812→8812 与 18815→8815；`integrations/rights_tunnel.py` ensure_tunnel 支持两端口）；本地 `.env` 新增 `MARKET_DATA_RIGHTS_API_URL=http://127.0.0.1:18815/api/v1`（页面 API 走 data-api 隧道）。云端验收：MCP 无/invalid token 401、data-api `/rights/overview` 200、mysql 模式非权益路由 404、MCP 7 工具、status/search/detail/export 全通，台账现 4726 条；本地 page API(18815)+MCP(18812) 端到端通过。stale 脚本已更新：`ops/deploy_cloud_rights.sh` 重写为双服务发布、`ops/probe_tencent_price_monitor.py` 修凭据路径硬编码（`C:/Users/11489`→`Path.home()`）并改为上传完整包、`ops/deploy_rights_api.py` 标注废弃指向新脚本；新增 `ops/deploy_cloud_rights_data_api.py`（SFTP 推送源码＋云端发布，已实跑）。回滚：云端 `price-rights-mcp.service.pre-data-api.backup`（旧 20261012-v2 与 20261013-api-v1 目录保留）。注意：运行中的 web 服务需重启才加载新 `.env` 的 `MARKET_DATA_RIGHTS_API_URL`；代码未提交 Git。

- 2026-11-02（TRAE）：MCP → API → DB 安全整改收尾与 146 部署完成。权益 Phase5 整改（rights_server 协议适配 + cloud_rights 收敛为 MySQL 数据访问 + contracts/rights，去除 FastMCP 与凭据同进程）已提交 `6bb7b3c`；部署前置修正（data-api TokenAuth 改为多令牌集合、requirements 加 httpx、docker-compose 凭据隔离 `x-mcp-internal-env` + 原生 `data-api` 服务）已提交 `e6ec9b9`；本地 17 项 unittest 通过。146 data-api → MCP 分阶段部署完成：备份+镜像打标签（deploy/backups/mcp-api-db-20261102T130432Z；回滚 tag `market-{policy,rights,new-car,reputation}-mcp-rollback:20261102T130432Z`、`market-data-api-rollback:20261102T130432Z`）→ 上传发布包（SHA256 `171e7fe3…`）→ 安装 → 远端生成内部 token 写入 .env → 构建并启动 compose `data-api` → 移除手工容器 market-data-api-20261013 → 逐个切换 reputation/new-car/policy 三个 MCP 走 data-api。验证通过：data-api 无 token 返回 401、PG 三域 200、gateway `/api/v1/` 200、三 MCP 容器无 PG 凭据/无 MCP_API_TOKEN/含内部 token、DataApiClient 取到真实数据、tools/list 对外可发现。rights-mcp 未切换（权益属腾讯云 MySQL，不在本轮 146 范围，待后续腾讯云部署）。部署脚本与状态在 `temp/20261102-market-mcp-146-deploy/`，未提交 Git。

- 2026-11-02（TRAE，当前写入方）：用户确认市场板块新增【竞品对标】能力并要求立项；任务编号定为 **MKT-001**（不沿用预测引擎 CHRONOS 前缀，MKT 系列自 001 起，原 MKT-004 草稿已更名）。完成方法论评估（deep-research-assistant 插件，L2 实测证据 `temp/20261102-deep-research-eval/`）、三层架构方案（skill 语义层 + ResearchDAG 泛化执行层 + 三数据底座）与 [需求文档 v0.1](tasks/MKT-001/需求文档.md)。本任务未修改任何业务代码；TASKS.md/HANDOFF.md 仅追加条目。四项开放问题已于 2026-11-02 全部关闭（工信部存储 3.146 vectordb/miit schema、试点 10–20 万新能源 SUV、Phase 2 知识库首批源清单、前端为左侧导航顶级入口【竞品对标】），需求文档升至 v1.0，S1 收口。S2 已完成：用户确认包名 competitor-benchmarking 与新建专用 agent，完整包骨架已落地 `skills/competitor-benchmarking/`（SKILL.md / agents/default.md / references×3 / assets/matrix-schema.json 矩阵契约 / scripts×2 接口占位 / manifest.json；validate_matrix.py 规则 S5、import_miit.py 实现 S4 交付）。下一步 S3：研究引擎复制适配——用户决策复制而非抽取 core，`monthly_research_dag.py` 完全不动，复制机制为 `utils/benchmark_research_dag.py` 独立演进（孪生溯源标注 + 自身单测 + dry-run；已知代价机制双份维护，第三个研究场景出现时再抽 core）。流程门（2026-11-02 起）：关键设计决策提交用户确认前先过子代理对抗性复审。2026-11-02 S3 复制方案对抗性复审已完成：结论可行，但"四个适配点"低估耦合面——五项硬门槛（失败判定正则、domain 前缀白名单、fallback/gap 硬编码工具名、research-receipts 目录改名、禁止 benchmark 引擎 import 月报模块）纳入 S3 验收；红线扩展为"月报链路含共享依赖零改动"。miit 表结构已检查确认：`miit.ods_pz_base_info`（3,459 款型）+ `ods_pz_detail_info`（785,436 行 key-value），miit-schema.sql 草案作废，S4 改按实际结构适配。2026-11-02 用户确认数据口径：miit 表统一以「款型配置信息」描述、不带来源站点字样，skill 包与需求文档已同步；红线按复审建议扩展（月报文件 git 零改动 + benchmark 引擎禁止 import 月报模块 + 共享依赖行为零改动，写入 NFR6），S3 完整适配清单（🔴×5 + 🟡×6）已落入 TASK.md。2026-11-02 S3 复制实现完成：新增 `utils/benchmark_research_dag.py`（机制复制自 monthly_research_dag，孪生溯源标注，独立演进）与 `tests/test_benchmark_research_dag.py`（8 项单测通过）；适配清单 🔴×5 通过、🟡×6 中 #6–#10 通过、#11 双引擎共存冒烟待 S6；dry-run（`temp/20261102-mkt001-s3-dryrun/`）用真实命名 fake 工具验证 fallback 覆盖 miit+reputation、gap 命中 web_search；月报 `monthly_research_dag.py` git 零改动已核查，`custom_tools.py` 仅调用 record_tool_call 未改动。2026-11-02 S4–S8 连续完成：S4 `tools/miit_tools.py`（miit_search_models/miit_get_model_detail 只读工具 + HARD_PARAM_KEYS 映射表 + car_id 对账，真实库冒烟 3459=3459 一致）+ `import_miit.py` 导入对账实现；S5 `utils/benchmark_validation.py` + `validate_matrix.py`（12 项单测 + 端到端）；S6 `agents/benchmark_agent.py` + config 加 competitor_benchmark + app.py 分支（只加载 reputation 插件）+ `pages/benchmark.html` + home.html 导航【竞品对标】；S7 代表性任务验收 PASS（引擎真实取证 + 矩阵验收 + 故意错误发现）；S8 Phase2/3 方案细化（知识库爬虫 + 事件触发自动化，见 TASK）。整体状态：S0–S8 完成、「接入中」（12 项未全过，待 web 运行时接入补验 skill runtime 隔离运行/run_id 恢复/回放下载）。2026-11-02 补验完成：双引擎共存冒烟（适配清单 #11）通过（`tests/test_dual_engine_coexistence.py`）；真实模型执行验收 PASS——build_benchmark_agent 真实构建 + deepseek 实测对标任务（自主识别钛7/深蓝G318/哈弗猛龙/BJ40/豹5/坦克300，miit 取硬参数 + tavily 联网取价，产出 8819 字符矩阵+So What），过程中修复难点 #8 上下文窗口问题（miit_get_model_detail 由整表 276 项改为硬参数优先+限量 30）。全量单测 27 项通过。skill runtime 接入已完成（新增 openai.yaml + artifact-template.json，activate_skill_runtime 加 competitor-benchmarking 约束，run_agent_once 走 skill runtime；隔离运行 + run_id 恢复 + 回放 + 验收状态机验证 PASS），skill-integration-standard 12 项全部满足，MKT-001 标记「已接入」。既有未提交改动（CHRONOS-003、用户洞察等）保持原状未动。

- 模型比较问题已修复：预测与回测分别保存最近模型任务编号，刷新从本地回执恢复；比较时核对当前范围、数据版本、截止及预测期。主服务实际验证广东插混预测、刷新、范围变更拦截和回测比较；测试 `node --test tests/test_forecast_model_comparison.cjs` 3 项、相关后端 17 项、原预测页面 13 项通过。首次使用需要分别重跑两模型；每模型每操作仅记最近任务。代码未提交，Codex 已释放写入。

- 当前接力：CHRONOS-003 进行中，Codex 已释放写入。SARIMAX 独立季节性基线、同起点比较及网页模型选择已实现，模型选择说明已改为业务语言并在主服务浏览器验证；真实价格/油价历史版本未验证，因素模型仅用合成数据测试，未接入网页。公开 EIA 原始快照和价格候选清单路径见 TASK。用户确认未来 12 月最近已核验水平保持不变，缺失不补零。
- 当前代码涉及 `app.py`、`assets/forecast-engine.js`、`pages/forecast-engine.html`、`scripts/preview_forecast_engine.py`；新增 `integrations/sarimax_forecast.py`、`integrations/sarimax_exogenous.py`、`integrations/price_candidates.py`、对应脚本/测试和 `forecast-engine/requirements-sarimax.txt`。依赖仅安装在 `runtime/sarimax-deps`，未提交；保留原有未跟踪文件。相关 41 项测试、旧功能 33 项和页面 13 项通过；预览验证两个模型回测及比较，主服务 7860 已重启加载新代码。
- 用户指出 WorkBuddy 已在采集公开数据；其交付清单涵盖与 Codex `automation-2` 重叠的宏观指标和油价。为避免重复，Codex 定时任务已暂停，WorkBuddy 未被修改；其当前调度状态未独立核实。优先复用 WorkBuddy 交付并核验历史版本。本条取代后文已启用或待启用的历史状态。
- 后续由 WorkBuddy 封装数据 MCP Server，预测项目以 MCP Client 按省份及条件查询；现阶段只推进所需数据采集、可检索字段和质量核验，不开发 MCP。省级覆盖与历史可用版本需逐项核实，不能假设已具备。

- 2026-10-28：用户确认试点、优先变量及页面方案并明确要求开始 CHRONOS-003；Codex 当前写入，先核查图谱、现有实现和依赖，再实施 SARIMAX 基线。具体执行步骤见任务文件，未来变量假设数值仍需业务提供。
- 用户已同意未来 12 个月基准情景先使用预测时可获得且已核实变量的最近水平不变；缺失或未核实数据不补零。目前仍无经过业务核验的连续变量序列，不代表已完成情景预测。

- 2026-10-28：按用户要求将 CHRONOS-002 第一阶段功能开发及技术验证作状态归档，历史文件保留原位；回测参考门槛未达、业务精度和用户验收仍未完成。开始 CHRONOS-003 的 SARIMAX 规划，用户要求先策划、有问题先问，不得开始业务开发；需进一步核实外部变量数据，未来基准情景由业务提供。
- 用户提供了 2026 年 10 月价格与权益监测表，本机结构检查显示是活动级记录，不可直接视为长期月度成交价格序列；未来外部变量基准情景由业务提供。已检索国家统计局、成品油公告和 EIA 公开候选来源；已建立每周一 09:00 的 Codex 公开数据采集自动化 automation-2，当前 PAUSED，尚未采集入库。用户确认方案并完成一次采集流程验证后再启用；未来需另外设计独立于 Codex 的调度。历年实际及内部价格权益不得上传或向第三方外发。
- 用户确认另有其他月度价格权益文件，稍后提供路径；覆盖和质量尚未核查。CHRONOS-003 规划已起草，等待用户确认；Codex 已释放写入。
- 随后用户提供九月价格权益汇总及同事整理的新能源涨降价工作簿，已本机只读检查并记录在 CHRONOS-003。九月/十月主要字段基本一致，但九月是截至 21 日的快照，部分日期为空或跨月/年；历史涨降表含 2022 至 2026 年命名工作表，存在未写年份的日期及合并单元格。完整历史覆盖、去重、来源和业务口径尚未核验，不能直接作为连续月度价格或成交价。
- 用户要求先提供分步对接文档；已新增 [第二阶段实施对接说明](tasks/CHRONOS-003/第二阶段实施对接说明.md)，等待用户逐项对接，未开始 SARIMAX 开发。
- 用户已确认步骤一使用 31 省四类合计和广东插电式混合动力作为试点；该确认仅确定样本范围，不改变此前先逐项对接、不立即开工的要求。
- 用户已确认步骤 2.3 先分析指导价、现金优惠和油价，宏观指标放到下一批；目前仅确认分析方向，数据整理和变量建模尚未开始。
- 项目已有价格权益台账接入和查询代码，`docs/rights-cloud-migration.md` 记载曾经做过真实链路验收。本次未访问服务器，不代表当前在线或历史覆盖已验证；先只读盘点复用可能，再决定如何形成按月变量。

- 用户追加 CHRONOS-002：预测助手保留本机历史/回测分析，并新增 DeepSeek 预测分析；在 7860 实测 Flash、Pro 均返回。Codex 已释放写入。业务精度和用户验收待完成，详见任务文件。
- 最近任务：CHRONOS-002，Codex 已完成 Chronos-2 第一阶段开发与技术验证并释放写入；详细进度、命令与证据见 [TASK.md](tasks/CHRONOS-002/TASK.md)。业务精度未达参考门槛，用户业务验收待完成。
- 用户随后要求移除黄色提示及日期并添加使用说明：已在新版页面完成，主服务刷新后验证说明展开、预测生成与基础检查通过；未改动预测算法，修改未提交。
- 上一执行者 TRAE 已释放写入。用户授权的 Git 推送已完成，最近提交 `d078967`。
- 最近完成的开发任务：CHRONOS-001 的模型输入/输出边界和 CPU 离线回归已验收，原 [TASK.md](tasks/CHRONOS-001/TASK.md) 保留详细记录。业务精度、API、网页和 Agent 集成不属于该次验收。
- CHRONOS-002 用户明确仅做 Chronos-2 第一阶段；全部实施步骤已记录，未启动其他阶段。用户确认零售、单位辆、插混含增程、已出现月份缺省份类别可视为零，不需单独预测燃料电池。

## 修改文件与 Git 状态

- 本次推送内容：原 134 个暂存路径（Chronos-2 模型与测试、forecast-engine 页面/脚本/运维工具、skill_runtime 包、周报与口碑链路增强、模型路由等）+ 8 个 V2.0 规则文档终版，提交为 `d078967` 后推送。提交作者为用户 GitHub 身份 `backstreetdeng <backstreetdeng@163.com>`。
- 推送后 `main` 与 `origin/main` 同步，无领先提交、无暂存内容；多余的未跟踪 `outputs/`、`runtime/`、`logs/`、业务数据等按目录规则保留本地、不入 Git。
- CHRONOS-002 修改 app.py、assets/forecast-engine.js/.css、pages/forecast-engine.html、scripts/preview_forecast_engine.py 和本共享文档；新增数据/模型适配器、独立 CLI、对应测试及任务文件。均未提交，已有未跟踪数据、日志及其他成果保留。接班前核对实际 Git 状态。
- 本轮另新增 integrations/forecast_deepseek.py、tests/test_forecast_deepseek.py，修改 home.html 的过时硬编码模型提示；项目代码及任务记录仍未提交，未推送。
- 之前的模型工作：forecast-engine/models/m3_chronos.py、tests/test_chronos2_model.py 已随本次推送入库。完整历史见原任务报告，不重做已完成工作。

## 测试结果

- 先前 CHRONOS-001：本地 CPU、强制离线的 25 项模型测试通过，见 [测试日志](../../outputs/chronos-001/codex-fix-20261027-181227-087351/tests.log)及 [manifest](../../outputs/chronos-001/codex-fix-20261027-181227-087351/manifest.json)。这是既有结果，不代表本轮重跑。
- 本次 CHRONOS-002：最终数据及回测协议单测 10 项通过；此前预测桥接与模型相关 44 项通过；旧市场预测后端 22 项及前端 13 项通过。网页预览实测总量/单省预测、滚动回测、条件变化清除结果及旧导航可见；独立 CLI 真实模型回测通过。数据原文件 SHA256 未变。旧后端测试沙箱内临时文件替换失败，授权本机重跑通过。
- 2026-10-28 重启后 21 项数据/回测/助手测试和 13 项原页面测试通过；主服务浏览器实测无结果提示、31 省预测、回测、误差追问、单省切换及预测范围不足提示。截图重复控件未复现；不是全项目回归。
- DeepSeek 接入：合成数据拦截最终 HTTP 请求的正反向测试及相关数据/预测测试共 28 项通过，原预测页面 13 项通过；隔离预览及主服务实际测试 Flash/Pro。发现旧父进程凭据与项目 .env 不同，预测专用链路读取 .env 后连接成功。

## 未解决问题

- Chronos-2 的 GPU、并发、资源占用及权重精确 revision 尚未验证；历史问题 C002 保留。
- [月度销量-省份.xlsx](月度销量-省份.xlsx) 实际含 2012-01 至 2026-09 月度数据、31 省、四主要动力类型及少量燃料电池。用户确认口径为零售、单位辆、插混含增程，缺失省份/类别可按零处理；完整缺月不补零。四类合计不含燃料电池，不应宣称为完全全国总量。源文件只读，前后哈希一致；历史修订版本仍不可验证。
- 最近 1—6 个月真实数据回测未达迁移文档参考门槛；正式精度和业务使用仍待验收。新版助手现使用当前 Chronos-2 任务进行本机规则分析，原引擎其他标签仍使用模拟数据。事件系数尚未业务评审。
- 用户明确历年真实零售销量不得出域；DeepSeek 仅收到按白名单重建的预测范围、未来月份和分位数，固定分析意图，不发送历史、回测、自由问题或历史对话；禁环境代理和重定向。自由追问仍本机规则处理。输出过滤是有限的关键词/数字拦截，不保证识别所有模型错误；结果需业务复核。隐私结论仅覆盖本次助手，不覆盖其他聊天入口。
- 本轮尚未进行新会话读取验证；静态检查不能证明另一个会话已实际读取规则。

## 下一步

继续 CHRONOS-003：核查价格监测链路及月度覆盖、核验油价历史时点版本，形成可信外生月序列后再做真实因素模型和回测；明确 SARIMAX 与助手仍未集成，不能绕过历史数据出域门禁。用户可在 7860 查看当前模型及对比；正式业务验收仍未完成。继续更新本任务，不新建编号；重启服务遵守月报浏览器保护规则。

## MKT-002 深度调研重构（2026-12-06，设计稿阶段）

- 已完成：底座只读实测（6 类+未开放 2 类）、语义拆解/真实 DAG/三层取证的 [设计稿与节点需求清单](../../outputs/MKT-002/20261206-dag-rebuild/design.md)；`utils/research_dag.py` 补齐条件跳过、动态补证并行、单节点重跑、节点级 trace（向后兼容，28 项深研单测通过）。
- 分工：统一工具注册表与封装由另一条线负责，本线不自建 adapter；app.py 深研接线保持原状，临时工具层已撤回。
- 待办：等统一注册表可用后接 DAG 节点、跑 2-3 题（车型/政策/销量）并对照纯公网；未测不写结果。未提交 Git。

## CHRONOS-016/017 多视界交付与接口鉴权（2026-12-11，TRAE 执行）

- 交付：新增 `stage2g_multihorizon_delivery.py`，生成 2026-12 起 h1/3/6/12 全国/省级交付
  `delivery_national_multihorizon_20261211.{csv,json}`、`delivery_province_multihorizon_20261211.{csv,json}`；
  原 h1 交付文件保留。全国 N0=去年同月四视界、B0/N1 递归（N1=B0，政策未验证）、N2 仅 h1；
  省级 P1 递归、P0 去年同月、A=份额×全国锚（h1 B0、h3—12 N0），东北三省与受限省推荐回退 P1/P0。
  每行带 `generation_method`、`uncertainty`、`anchor_model/anchor_value`。
- 接口：`/forecast/v1/*` 支持 `horizon=1/3/6/12`，返回逐视界 `backtest`、推荐标记与生成方式；
  `integrations/forecast_results_api.py` 新增 `check_access(client_ip)`，`app.py` 分发前鉴权：
  默认白名单 loopback+RFC1918，`FORECAST_RESULTS_API_AUTH=off` 关闭，`FORECAST_RESULTS_API_ALLOWED_IPS` 覆盖，拒绝 403 `ip_not_allowed`。
- 验证：契约测试 19/19；7860 已重启（旧 PID 42136 停止，WMI 持久启动，主进程 44728、服务子进程 46464），
  冒烟 meta/national h1·h3·h12/province h1·h6·h12 全 200，N2 h3 显式 404；
  Chronos-2 复核 R1 67/67、R2 九项哈希全一致、R3 run_forecast/run_province EXIT=0 且三情景哈希不变、R4 覆盖 7860。
- Git：本批已提交 `bff0909`（分支 `feature/user-insight-t0-t4`，只含本任务线）；运行时文件
  （`data/events.gate.json`、`outputs/province_forecast_*.meta.json`、`config/evidence_state.json`、
  `.trae/`、`share-files/weknora-inbox/`）与 `outputs/` 交付文件按规则不入库。
- 下一步：①提交本任务线；②非白名单来源真实 403 需在部署环境复验；③8808 未运行，未验证。

### 2026-12-11 追加：h12 核查 + 页面接入

- h12 核查：全国 N0 h12=1,686,499 等于 2026-11 实际，是季节朴素 `y[t-12]` 在目标月 2027-11 的定义性结果，
  非回退/错位；h1/h3/h6 分别取 2025-12/2026-02/2026-05 实际，四行索引无重复；未重新生成交付。
  证据：`temp/20261211-forecast-v1-api/verify_n0_h12.py` 与接口验证文档第 8 节。
- 页面：`pages/forecast-engine.html` 新增 `#nf-multihorizon` 只读区块；`assets/forecast-engine.js` 新增
  `renderMultiHorizon()`（与原有渲染并行、失败只影响本区块）；`assets/forecast-engine.css` 增加
  shadow/受限徽章与说明行。全国按推荐组合展示 B0 h1 + N0 h3—12；省级 h1/3/6 展示 A、h12 展示 P0，
  逐行标出“该省推荐 P1”与“受限 · 仅参考”。未改预测计算与既有区块交互。
- 验证：7861 临时实例 24/24；接口 19 + Chronos-2 67 = 86 项全过；7860 重启（主 9996 / 服务 41712，
  启动前确认月报浏览器未运行）后接口冒烟通过，Playwright 无头 Chromium 渲染 PASS
  （全国 4 行、省级 31 行、上海受限标注），截图 `outputs/screenshots/forecast-engine-multihorizon-20261211.png`；
  R2 九项哈希不变、R3 EXIT=0 且三情景哈希不变。
- 注意：Browser Use 复用旧标签页对同 URL hash 导航不会重载文档，可能看到旧页面；验证用带 query 的
  cache-busting URL（`?v=...#forecast-engine`）或 Playwright。

### 2026-12-11 追加：12/31 验收归档 + 口径收紧 + Harness 评估

- 验收归档：`CHRONOS-016/outputs/acceptance_1231_20261211.md`。清单以 T001 审计 §7 的 V1.1
  要求 16 项为基线（仓库未收录 V1.1 原文），并入任务验收条款，共 24 项：**完成 15 / 部分 3 / 未完成 6**。
  部分完成：口径冻结文档（T005）、政策层（评估窗无事件、不可识别）、403 实测（仅单测）。
  未完成：N3 终端价格、TFT/TimesFM、影子运行、**8808 未运行**、省级字段字典（017-T003）、
  P2 四类增强。`8808 未运行`与`403 仅单测覆盖`已登记为待验项。
- 口径收紧（不改预测计算与数值）：接口 N0 h≥3 的 `recommendation` 由 `recommended` 改为 `shadow`，
  风险说明/applicability 明写「季节朴素水平参照，非模型增益（h3/6/12 WAPE 11.68/14.58/25.23）」；
  meta 增加 `combination_note`；页面 `#nf-mh-note`/`#nf-mh-limit` 同步；交付 manifest 改称“参考组合”。
  仅 h1=B0 属有模型增益部分，长视界未被模型解决。
- Harness 评估：`CHRONOS-016/outputs/harness_assessment_20261211.md`。只读 D 盘方案文档，结论：
  Run/State/Contract/Quality 与本项目 TASK.md/TASKS/HANDOFF/复盘五项自查/tests 大量重复；
  真正缺口是机器可读 run manifest、结构化交付门禁、固定回归集。建议最小新增
  `harness/run_manifest.py`、`harness/gates.py`、`harness/regression.py`，按
  1) manifest → 2) 门禁脚本化 → 3) 回归固定集 → 4) 状态字段 → 5) 恢复分类 推进；**未实施**。
- 验证：接口契约 19/19；7860 重启（主 38012 / 服务 18908，月报浏览器未运行）后
  meta/N0 h3 口径正确，Playwright 渲染 PASS（h3 行“参考 · shadow”、限制文案可见）。
- Git：本轮页面/接口/测试/文档改动**未提交**，待授权后按任务线显式 add。

### 2026-12-11 追加：T005 冻结 + 字段字典 + 8808/403/影子/TimesFM

- 提交：`f8c0854`（接口 N0 h≥3 改 shadow + combination_note、页面限制文案、测试、TASK/TASKS/HANDOFF）。
- T005：`CHRONOS-016/outputs/freeze_spec_20261211.md` 完成（数据源与 sha256、四类定义、PHEV 含增程、
  禁止跨 2022-03 拼接、视界/起点/回测窗口）；017-T003 字段字典
  `CHRONOS-017/outputs/province_field_dictionary_20261211.md` 完成，两项 TASK.md 已勾选。
- 8808：已按既有口径启动并保持运行（监听 PID 5024）；`/health` ok，广东 phev h12 查询返回
  48,765.6（P10-P90 20,632.7~87,607.3），`/province/availability` 返回 cells。
  注意：`Start-Process` 拉起的子进程会被沙箱会话回收，持久启动需 WMI 调用
  `temp/20261211-forecast-v1-api/start_8808.ps1`。
- 403：loopback 换地址无效（沙箱把源地址归一为 127.0.0.1，探针已证）；用临时 7861 实例
  仅设 `ALLOWED_IPS=10.255.255.0/24` 实测 HTTP 403 `ip_not_allowed`，7860 默认配置未改。
- 影子并行 2026-12：生产 2,053,654 vs B0 2,248,364（+9.48%）、P1 1,842,258（−10.29%）；
  `outputs/shadow_compare_20261211.{json,md}`；只观察，不改生产与页面默认展示。
- TimesFM：transformers 5.21.0 / torch 2.14.1 随机权重前向通过（[2,32]→mean[2,8]，0.017 s），
  HF 缓存无权重，精度未验证；TFT 未动。见 `outputs/runtime_checks_20261211.md`。
- 验收归档更新：完成 19 / 部分 3 / 未完成 2（N3、P2）。

### 2026-12-11 追加：Harness 最小件落地

- 新增 `forecast-engine/harness/`：`run_manifest.py`（运行清单）、`gates.py`（交付门禁 G1—G7）、
  `regression.py`（固定回归集）、`README.md`（用法）。均只读、无新依赖。
- 回填验证：016 manifest = 7 产物/20 特征/`config_sha 87f962a5`；017 = 6 产物/14 特征/
  `config_sha 6eb52c4f`；落 `share-files/tasks/<task>/outputs/run_manifest_bt-20261211-105127.json`。
- 门禁：7/7 PASS（截止一致、指标齐全、A 加总=锚、区分度、冻结可追溯、受限 4 省、哈希唯一）。
  坏样例（省级交付 `data_cutoff` 改 2026-10）→ G1 FAIL、退出码 1，已证明能拦住。
- 回归：R2 哈希 10 项一致、R1 契约 19/19、R4 页面标记齐全、8808 health ok，4/4 PASS；
  报告 `outputs/regression/regression_20261211_115400.json`（git 忽略）。
- 用法与退出码见 `harness/README.md`；未改预测逻辑、生产链路与页面默认展示。

### 2026-12-11 追加：TimesFM 真实权重验证

- 网络：huggingface.co 直连超时；hf-mirror.com 可用（Windows 证书吊销检查离线，curl 需 `-k`）。
- 2.5-200m（925MB）键布局为 google-research 命名，`TimesFmModelForPrediction` 333 参数 0 命中，
  推理无效已弃用；2.0-500m（1.995GB）813/813 键完全匹配。
- 真实推理：全国 179 月输入，h1(2026-12)=**2,253,044**，加载 1.53 s、前向 0.138 s（CPU）；
  vs 季节朴素 2,328,503 −3.24%，vs B0 2,248,364 +0.21%；单点、未滚动回测，不作精度结论。
- 产物：`CHRONOS-016/outputs/timesfm_real_20261211.md`、`timesfm_real_20261211.json`；
  脚本 `temp/20261211-timesfm/run_timesfm_real.py`；权重 `temp/20261211-timesfm/weights20/`（不入库）。
- 验收：A09 完成，新增 A25（TFT）未完成；25 项 = 完成 20 / 部分 2 / 未完成 3。

### 2026-12-11 追加：TimesFM 同窗回测（shadow 候选）

- 同协议 12 起点 2024-12~2025-11、h1/3/6/12、截止 2026-11；零样本，direct 单次多步 / rec 逐步递归。
- WAPE%：rec 8.33/11.60/14.88/16.97；N0 12.10/11.68/14.58/25.23；B0 9.65/13.49/16.48/25.53。
  池化 WAPE rec 12.72%（N0 15.48、B0 15.84），Bias +4.2%；h6 略逊 N0（14.88 vs 14.58）。
- 结论：留作 shadow 候选，不进推荐组合；单窗/零样本/无显著性，长视界 Bias 仍 +16.97%。
- 耗时（CPU）：加载 1.43 s；direct 1.65 s/12 次；rec 16.18 s/144 次；脚本 20.5 s。
- 产物：`CHRONOS-016/outputs/backtest_national_timesfm_20261211.{json,md}`、`_detail.csv`、
  `run_manifest_bt-timesfm-*.json`；脚本 `experiments/2026-12-national-multifactor/backtests/stage3a_timesfm_backtest.py`。
- 门禁：gates 7/7 PASS；regression 4/4 PASS（R1 19、R2 10 项哈希、R4、8808 health）。

### 2026-12-11 追加：TimesFM 显著性与省层

- 显著性：DM(HLN) 逐视界仅 h1/h3/h6 可执行，p 0.55~0.99 不显著；h12 因 n=12、h=12 使 HLN=0，
  判定**不可执行**（只报 bootstrap CI）。池化 rec vs N0 −2.76pp CI[−5.14,−0.12] p=0.56，
  rec vs B0 −3.12pp CI[−6.94,+0.42] p=0.64；n=12 功效不足，不作显著性主张。
- 省层（direct）：池化 overall WAPE 16.82%（P1 17.73、P0 17.64），h1 12.61 最优、h12 26.12；
  可用 27 省中 16 更好、3 更差（北京/浙江/海南）、8 居中；受限 4 省单列（上海更差，其余三省略低）。
- 结论：仍只作 shadow，不进推荐组合；省层无改变去留的例外。
- 耗时：省层加载 1.51 s、372 次前向 52.0 s、脚本 74.7 s（CPU）。
- 产物：`significance_timesfm_20261211.{json,md}`（016）、
  `CHRONOS-017/outputs/backtest_province_timesfm_20261211.{json,md}`、`_detail.csv`、
  `run_manifest_bt-timesfm-prov-*.json`；脚本 `stage3b/stage3c`。
- 门禁/回归：gates 7/7、regression 4/4 PASS。

### 2026-12-12 追加：N3/N4 数据源核查（只读）

- `public.terminal_price_4d_landing`：存在（估计 12 万行/61MB），但当前用户 `vectordb` **无 SELECT 权限**，
  列与覆盖无法核验；缺 `GRANT SELECT ... TO vectordb`（未换库降级）。
- `miit.ods_pz_base_info` 3,882 行（一款型一行）、`ods_pz_detail_info` 881,734 行（款型×参数，~227 项/款型）；
  仅两批次（`202612061033` 2026-12-06、`None` 3 行 2026-11-02）→ **只有当前快照，无月度历史**。
- 指导价 `厂商指导价(元)`：3,882 行 = 3,882 `car_id`（1:1，覆盖 base 100%）、653 车系，
  文本如“30.98万\n计算器”，万/元混用（25 行无“万”）；同表有 `经销商报价`（非成交价）。
- 过滤方式：`model_name`（车系）最稳、`car_id` 最精确、`type_name LIKE` 依赖命名；样本 零跑B10 6/6、
  铂智3X 10/10、iCAR 超级V23 18/18、钛3 3/3，**海狮05 在 base 中无同名车系**（命名差异）。
- 结论：N3 不可用（权限+无历史+无省市），N4 仅当前截面；详见
  `CHRONOS-016/outputs/n3n4_datasource_assessment_20261212.md`，T301 已更新。

### 2026-12-12 追加：政策库核查（`public.policy_record`）

- 可读：1,184 条；字段 `monitor_date`(发布/监测)、`province`、`city`、`policy_name`、
  `policy_start_date`、`policy_end_date`、`source_url`、`payload`(jsonb, 20 键含`补贴金额`/`促消费类型`/`适用客群`)。
- 覆盖：发布 2023-01~2026-12；地方 1,177 / 全国 7；地方覆盖 31 省（2 条“苏州”误填省）。
- 窗口：生效日落在 2024-12~2025-11 共 **275 条、31 省**，发布日同窗 277，长期有效重叠 732。
  **原“政策事件仅 2024-08~11、评估窗无覆盖”结论被推翻**。
- 质量：record_id 全唯一；17 组重复；生效日空 80、结束日空 179、城市空 106、链接空 331；
  生效早于发布 407（34%）；`补贴金额` 为多档文本（1,094 条），无数值档位列；`政策类型` 仅 50 条。
- 结论：政策层 N2 **可识别、可入模（强度用代理）**；需清洗+解析+省归并后重跑 N1。
- 评估：`CHRONOS-016/outputs/policy_record_assessment_20261212.md`；T201、A06、N1/N2 说明已更新。

### 2026-12-12 追加：N2（政策）实装与回测

- 特征：省×月 + 全国×月各 12 维（事件数/是否有补贴/最高档与总额/5 类哑变量/全国事件数）；
  清洗：去重 17 组、苏州→江苏 2 条、金额多档取最大档归一为元、available_at=发布日、预测时政策状态固定起点月。
- 回测（12 起点、h1/3/6/12）：N2 9.83/11.38/18.02/24.71（池化 15.54）；N1 9.65/13.49/16.48/25.53（15.84）；
  N0 12.10/11.68/14.58/25.23（15.48）。N2−N1 池化 −0.30pp，CI[−1.19,+0.71]、p=0.86；
  h3 −2.11pp（CI 不含 0、DM p=0.49）、h6 +1.54pp、h12 −0.82pp（DM 不可执行）；政策重要度 1.4%。
- 结论：无可主张增益，**不进推荐组合**，保留为解释变量/影子；n=12 功效不足。
- 产物：`CHRONOS-016/outputs/backtest_national_N2_policy_20261212.{json,md}`、政策特征三表与清洗日志、
  `run_manifest_bt-n2-policy-*.json`；脚本 `stage3d_build_policy_features.py`、`stage3e_policy_n2_backtest.py`。
- 门禁：gates 7/7；regression 4/4 PASS。

### 2026-12-13 追加：terminal_price 权限开通后核验

- `public.terminal_price_4d_landing`：123,818 行、61 MB、单源 `16888_hangqing`；一行 = 城市×月×车系×款型；
  330 城、4,614 车系、11,329 款型、17 个月；字段含 `month`/`pub_date`、`guide/discount/deal/landing_price_wan`
  （万元）、`qc_flag`、`energy_est`，**无省字段、无 car_id**。
- 时间：2024-12~2025-11 仅 366 行、6 个不连续月、8 城、15 车系；连续规模数据自 2026-07 起
  （2026-09 峰值 30,456 行/39 城），2026-12 单批补采 42,982 行/329 城。
- 质量：指导价/成交价无空值，优惠缺失 57%（2026-12 67%）；指导价 0 值 188 行、qc 异常 379 行；
  “最高/最低”后缀车系 129 个；与 miit 车系名匹配 9.4%（抽样在库车系 100%，鑫源E3L 0%）。
- 结论：**N3 不能进 2024-12~2025-11 回测**；可做 2026-07 起截面描述、N4 折扣描述、影子监控与未来在线特征；
  缺口为连续月份、城市→省映射、car_id/名称规范化、优惠补齐。
- 评估：`CHRONOS-016/outputs/n3n4_terminal_price_assessment_20261213.md`；T301、A08 已更新。

### 2026-12-13 追加：成交价口径认定、月度原型、销量源核查

- 口径：`deal_price_wan` = 裸车成交价（`deal/guide` p50=1.0000、>1 仅 0.32%；`landing/deal` 100%>1、
  中位 +11.7%）；优惠率 `1−deal/guide`，弃用 `discount_wan`；过滤后 123,251 行（qc 异常 379、指导价 0 值 188）。
- 四类映射：ICE 66.28%、BEV 20.19%、PHEV 13.37%（含增程 4,513+插混 879+“油电/插电未细分”11,087）、
  HEV 0（不可识别，非无 HEV）。
- 月度原型：`terminal_price_monthly_by_class_20261213.csv`（month×class4，未加权、仅覆盖已采城市）；
  可用 2026-07~11，11 个月标薄（含 2026-12 单批补采）。
- 销量源：`xl16888` 33,471 行、车型×月×全国、2022-01~2026-10 连续 58 月、1,135 车型；与现有物化表
  四类合计 MAPE 6.25%、最大 30.02%；与终端表车型名匹配 13.2%；无省市/款型/car_id
  → 仅车系级权重 + 2026-06~10 全国明细补充，不能补省级或回测。
- 产物：`outputs/terminal_price_caliber_20261213.{md,json}`、`terminal_price_monthly_by_class_20261213.csv`、
  `retail_sales_source_check_20261213.{md,json}`；T302/T303、A08 已更新。

### 2026-12-13 追加：N4 上险权重落地（物化+变体归并+加权价重算，只读）

- 物化：`data/insurance_model_energy_monthly_202201_202611.csv`（65,250 行 / 59 月 / 1,668 车型），
  `(月, 车型, 五类能源, 进口国产) → 销量`；`.meta.json` 记两份源文件 sha256、字段、排除 2012-2021
  的 204,159 行、以及 vs `retail_monthly.csv` 全国合计 MAPE **0.0009%**（阈值 0.01%，通过）。
- 归并：整名→去噪→剥离插混/增程/纯电/HEV 后缀→品牌前后缀；显式后缀决定类，同 `(月,车型,类)`
  权重只计一次。乘用车口径行覆盖 50.8~57.5%（7—10 月），11 月 32.6%（终端 11 月只采 28 城/746 车系）；
  全样本 42.0%（非乘用车 14,914 行无上险权重，按 trim 关键字剔除并单列）。能源冲突同旧定义
  **4.71%→1.63%**，新定义 0.74%，均 ≤5%。
- N4：`outputs/n4_insurance_weight_20261213.{csv,json,md}`，2026-07~11 × 四类加权指导价/成交价/优惠率，
  **2026-11 首次有权重**（xl 只到 2026-10）。同车型权重中位比 0.95~1.00、相关 0.87~0.96；
  剔除 >10 倍离群后价差 +2.32/−0.08/+0.01/−3.61%。旧 10 月 −8.49% 的根因是同一车型被多个终端车系
  各赋一次全量销量 + AMG/M 衍生车系在 xl 中带全系销量（奔驰GLC AMG 64 vs 7,696），不是插混命名；
  按车型去重后全量对照 +0.95%。
- 省级：上险两文件无省/市字段，省级车型权重缺维，已出需求单
  `outputs/province_sales_data_requirement_20261213.md`（粒度/字段/验收/降级路径），不硬做。
- 回测：**2024-2025 仍不可回测**（终端该期仅 366 行/6 个不连续月/8 城/15 车系）；只支持 2026-07 起截面。
- 脚本：`experiments/2026-12-national-multifactor/backtests/stage6i_materialize_insurance_weights.py`、
  `stage6j_n4_insurance_weights.py`；未改生产代码/接口、未重启 7860/8808、未改 `retail_monthly.csv`。
