# CHRONOS-009 数据字典

范围：外因第一批（购置税与新能源补贴退坡、以旧换新与地方置换补贴、限购/牌照/路权）+ 发改委成品油调价连续变量。
全部对象在 `external_data` schema，前缀 `exo_`；**不含** `public.policy_event*` 与 `external_data.policy_event*` 三张迁移中表。

---

## 1. 表清单

| 表/视图 | 粒度 | 一行代表 | 说明 |
|---|---|---|---|
| `exo_policy_measure` | 政策/一次调整 | 一条政策或一次调整 | 事件主表，含生效区间、地区、车型范围、幅度摘要、状态 |
| `exo_policy_value` | 参数 | 一个可量化的幅度参数 | 税率、补贴额、配额数、门槛值；同一条政策可按档位/年度多行 |
| `exo_policy_region` | 政策 × 地区 | 某条政策在某省/市的适用性 | 全国政策的省间差异写这里 |
| `exo_series_point` | 序列 × 日期 × 油品 | 一次调价窗口的一个油品 | 连续变量（油价），change 为本次每吨调整额 |
| `exo_evidence` | 证据 | 一条 URL 抓取记录 | measure 维度或 series 维度；含 HTTP 状态、sha256、抓取时间 |
| `exo_collect_run` | 运行 | 一次采集/入库 | 台账，失败数落库 |
| `exo_policy_month_region`（视图） | 月 × 省 | 某条政策在某月某省的生效状态 | 目标粒度展开，用于与销量底表对齐 |

---

## 2. `exo_policy_measure`

| 列 | 类型 | 含义与取值 |
|---|---|---|
| `measure_id` | text PK | `{geo}_{instrument}_{window}`，如 `cn_purchase_tax_nev_exempt_2014`、`sh_nev_plate_2021` |
| `category` | text | `purchase_tax` / `subsidy` / `trade_in` / `restriction` / `road_access`（车牌类归 `restriction`，用 `sub_category` 区分） |
| `sub_category` | text | 自由文本，建议值：`plate_auction`（拍卖）、`plate_type`（牌照类型）、`quota`（配额）、`tail_ban`（尾号限行）、`access_pass`（进京证）、`scrappage`（报废更新）、`replace`（置换更新）、`voucher`（消费券） |
| `title` | text | 政策原名 |
| `doc_no` | text | 发文字号；**L1（国家部委级）必填**，由约束 `exo_measure_l1_docno` 强制 |
| `issuer` | text | 发文机关 |
| `publish_date` | date | 成文/发布日期 |
| `effective_start` / `effective_end` | date | 生效起止；`effective_end` 为空表示开放式 |
| `start_rule` | text | `explicit_date` / `from_publish` / `derived` / `unknown` |
| `end_rule` | text | `explicit_date` / `open_ended` / `derived` / `unknown` |
| `geo_level` | text | `national` / `province` / `city` |
| `geo_codes` | text[] | 行政区划代码（6 位）；城市级必填 |
| `geo_scope_note` | text | 到不了省级时写原因 + 替代口径 |
| `target_scope` | text | `nev` / `bev` / `phev` / `hev` / `ice` / `ice_2_0l_below` / `passenger` / `all` |
| `vehicle_limit_note` | text | 车型限制原文要点（价格上限、续航门槛、座位数等） |
| `direction` | text | `negative`（抑制需求/提高成本）/ `positive`（刺激）/ `neutral` |
| `magnitude_kind` | text | `rate`（税率）/ `amount`（金额）/ `quota`（数量）/ `rule`（纯规则） |
| `magnitude_text` | text | 幅度摘要，便于人工查阅 |
| `status` | text | `verified_official` / `cross_checked` / `pending_verification` / `uncertain` |
| `uncertainty_note` | text | 口径冲突、日期不明、额度不在正文等（`uncertain` 必填） |
| `source_url` | text | 一手来源 URL |
| `source_tier` | text | `L1` 部委/国务院；`L2` 省级；`L3` 市级；`L4` 转载/解读 |
| `series_ref` | text | 若关联连续变量，填 `series_id` |
| `collected_at` | timestamptz | 入库时间（默认 now） |
| `last_verified` | date | 最近一次核验日期 |
| `note` | text | 补充说明 |

状态口径：
- `verified_official`：原文可读，且生效日/对象/幅度逐项对上；
- `cross_checked`：原文不可达（WAF/404/扫描件），两个以上独立来源一致；
- `pending_verification`：只有单一非官方来源；
- `uncertain`：来源之间口径冲突或日期不明，**不猜**。

---

## 3. `exo_policy_value`

| 列 | 类型 | 含义 |
|---|---|---|
| `measure_id` | text FK | 关联主表，级联删除 |
| `param_key` | text | 参数名，如 `tax_rate`、`exemption_cap`、`subsidy_per_vehicle`、`quota_total`、`bid_floor_price` |
| `param_value` | numeric | 数值 |
| `unit` | text | `rate` / `yuan` / `yuan_per_kwh` / `vehicles` / `ratio` / `months` |
| `qualifier` | text | 限定语，空串=无额外限定；如 `bev_250_400km`、`phase_2025`、`price_lt5w_nev` |
| `apply_from` / `apply_to` | date | 该参数的适用区间（同一政策分年度退坡时逐行） |
| `value_status` | text | `verified_official` / `cross_checked` / `derived` / `pending_verification` / `uncertain` |
| `source_note` | text | 值级核验结果与口径说明 |

主键：`(measure_id, param_key, qualifier, apply_from)`。`derived` 表示按官方退坡比例由上一年推算，原文未直接列出。

---

## 4. `exo_policy_region`

| 列 | 含义 |
|---|---|
| `measure_id` + `region_code` | 主键 |
| `region_name` | 省/市名 |
| `applies` | 是否适用 |
| `rule_note` | 该省的差异规则（如「另有省级叠加 3000 元」「不在试点范围」） |
| `effective_start` / `effective_end` | 该省适用区间（可与主表不同，如分批落地） |

约定：全国政策若无该省行，视为全国适用；有行则按行覆盖。

现状：`exo_policy_region` 为 0 行——类2 的 31 省政策本身是「一省一条 measure + geo_codes」，不需要再用 region 表冗余；类1/类3 的国家级政策为全国统一执行（无省间差异），视图按 `geo_level='national'` 默认全适用。若后续出现「全国框架 + 分批试点省」的情形，再在此表补行。

---

## 5. `exo_series_point`

| 列 | 含义 |
|---|---|
| `series_id` | `ndrc_oil_retail_adjust` |
| `obs_date` | **生效日**（公告「自 D 日 24 时起」→ D+1） |
| `item` | `gasoline` / `diesel` |
| `change_yuan_per_ton` | 本次每吨调整额，负数下调，0 为搁浅不作调整 |
| `price_yuan_per_ton` | 调整后最高零售价（元/吨） |
| `prev_obs_date` | 同油品上一次窗口生效日 |
| `source_url` | 一手公告 URL（缺失时为东方财富 API） |
| `status` | 同主表；一手金额与二手价一致才 `verified_official` |
| `note` | 临时调控的应调/实调、搁浅说明、价格推算说明 |

---

## 6. `exo_evidence` / `exo_collect_run`

- `exo_evidence`：`measure_id` 或 `series_id` 二选一；`url_key` 为 URL 的 md5（去 query）；`content_sha256` 用于判断页面是否变过；`fetched_at` 为抓取时间（NOT NULL）；`is_primary` 标一手。
- `exo_collect_run`：`run_id` 唯一；`urls_total/ok/failed` 记录抓取成败；`measures_in/out` 记录入库条数；`note` 存 JSON 统计。

---

## 7. 视图 `exo_policy_month_region`

把每条 measure 按「生效月 × 31 省」展开：`measure_id, category, sub_category, ym, region_code, region_name, applies, rule_note, effective_start, effective_end, magnitude_kind, magnitude_text, target_scope, direction, status`。

- 全国政策展开到 31 省（`applies` 默认 true，`exo_policy_region` 有行则覆盖）；
- 省/市级政策按其 `geo_codes` 前缀匹配到对应省；
- 月份范围 2014-01 ~ 2027-12。

用于与分省月度销量底表直接 join，得到「月 × 省 × 政策强度」。

---

## 8. 采集与核验脚本

| 脚本 | 作用 |
|---|---|
| `collect/fetch_evidence.py` | 种子 → 原文抓取 → 证据 CSV + 台账；含 PDF 文本层抽取、Wayback 回补 |
| `collect/extract_attachments.py` | 下载附件（doc/docx/pdf），抽取文本供值级核验 |
| `collect/check_values.py` | 值级核验：正文 + 附件 + 数字变体匹配，产出 `exo_value_check.csv` |
| `collect/build_oil_series.py` | 发改委公告逐条解析 + 东方财富价格交叉，产出 `exo_series_point.csv` |
| `collect/load_exo.py` | 建表 + 幂等入库（按 measure_id/series_id 先删后插） |

种子文件：`collect/seeds/c1_*`（类1）、`c2_*`（类2）、`c3_*`（类3）、`c_values.csv`（全量值，唯一值来源）。
