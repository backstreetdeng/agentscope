# 三情景区分修复与系数出处补齐（2026-11-30）

> **已被取代（2026-11-30 晚）**：本文记录的“57 条有出处即进模型”被判定为门的两头失灵——
> 有链接不等于链接支持这个系数值。57 条已全部降级为 T2、撤出模型，三情景回到无差异。
> 以 [证据门重建说明](file:///e:/AI/data/envs/helloagent/myproject/forecast-engine/share-files/deliverables/evidence-gate-rebuild-20261130.md) 为准，
> 本文仅保留机制修复（互斥/份额折算/fail-loud）与当时的对照数字作历史记录。

## 结论

- 门没放开，也没新增预测档案。修的是三处「一开门就会算错」的机制 bug + 缺的出处。
- 三情景现在产生真实差异：base −6.63% / bear −12.06% / **bull 0.00%**（12 个月窗口，P50 总量）。
- **但这不是三种独立的宏观判断，而是单政策敏感性**：窗内只有 `cn_purchase_tax_nev_half_2026`（新能源购置税减半）一条政策在生效，base/bear 的差别就是 NEV 分量乘 0.89 与 0.80 的差别。
- **bull 的语义是「政策不落地」，不是「乐观市场」**：该政策在 bull 的乘数为 1.0，所以 bull 与「不做事件修正」逐字节相同。阅读时请按「政策假设情景」理解，不要当市场景气判断。

## 一、机制修复（adjust.py / export_events.py）

| # | 原问题 | 处理 |
|---|---|---|
| 1 | 同一政策 all / nev / nev_share 三条口径行同时相乘（实测 0.9342×0.89=0.8314） | 把 CHRONOS-009 `build_scenarios.py` 的 R1（政策层级）/R2（分量优先）/`is_primary` 互斥搬进 `adjust.select_month()`；导出补 `policy_tier`、`overlap_group`、`is_primary` |
| 2 | `SCOPE_MAP` 无 `nev_share`，12 行被静默丢弃 | 登记并按 P1 标定关系反解：`m_level = m_share·(1−s)/(1−s·m_share)`，`s` 取该月该分位动作前的 NEV 份额；回代误差 <1e-12 |
| 3 | 未知 scope 静默跳过 | `apply_events` 遇未知 scope 直接 `ValueError`，报错指明事件与待登记口径 |

互斥判定中，份额口径按 NEV 分量参与（否则「水平量写法」与「份额写法」会被各算一次）；跨 `overlap_group` 不互相压制，已单测验证。

## 二、出处补齐

- 真值源表无 evidence 字段；政策库 `external_data.policy_document.event_id` 有 1,112/1,151 条为空且与系数事件不匹配，按事件 id join 命中 0。
- 改为显式台账 `config/evidence_map.json`（事件 → 政策库 `url_key`），导出时取原文链接与文号写入 events.csv。
- 结果：59 行中 **57 行有原文出处**。

| 事件 | 出处 | 窗口 |
|---|---|---|
| `cn_purchase_tax_nev_half_2026` | 公告 2023 年第 10 号（gov.cn） | 窗内 36 行（12 月 × 3 口径） |
| `cn_tradein_scrappage_boost_202407` | 发改环资〔2024〕1104 号 | 窗外 12 行（2024-08~11） |

**因无出处/未标定未启用的情景因子**（不删不藏，见 [系数出处台账](file:///e:/AI/data/envs/helloagent/myproject/forecast-engine/share-files/deliverables/coefficient-evidence-ledger-20261130.md)）：

| 事件 | 状态 | 原因 |
|---|---|---|
| `cn_purchase_tax_nev_exempt_final_month_202512` | 无出处不启用 | 真值源判 `usable=no`（CI 跨 0） |
| `prov_tradein_replace_cut_2025h2` | 无出处不启用 | 真值源判 `usable=no`（未标定） |

> 口径提醒：`evidence_url` 只证明「存在这条政策原文」，不证明系数大小由该文推导；系数值仍来自真值源标定链（conditional 行）。

## 三、门开前 vs 门开后

年度合计（12 个月，P50 总量，辆）：

| 情景 | 门开前 | 门开后 | 变化 |
|---|---|---|---|
| base | 19,634,337 | 18,332,136 | −6.632% |
| bull | 19,634,337 | 19,634,337 | 0.000% |
| bear | 19,634,337 | 17,266,699 | −12.059% |

逐月明细（36 行，含 NEV 分量与逐条归因）见 `scenario_gate_off_on_20261130.csv`。base 逐月 −5.62%~−7.06%，每月 100% 来自 `cn_purchase_tax_nev_half_2026[nev] × 0.89`；bear 同结构 ×0.80；bull ×1.00。

互斥留痕：每月 2 条被压制（`all` 让位分量口径、`nev_share` 非代表口径），共 24 条，写在 `apply_events` 的 `frame.attrs["excluded"]`。

## 四、性质边界：这不是三套宏观判断

- 模型（M2）、对账（reconcile）、分位数带在三情景完全共用，唯一变量是事件系数。
- 窗内生效政策 1 条、贡献 12 条修正；窗内无其他政策。
- **窗外已补出处**：21 行——税减半 3 个历史月（2026-01~03）与 2024 报废加力 4 个月（2024-08~11）；未来只剩税减半自己的 2027-11、2027-12 共 2 个月（6 行），窗口后移才会进入，且仍是同一政策。
- 结论：长期差异不会自动变多，要靠真值源补新政策与系数；当前 base/bear 只能读作「购置税减半落地/更差落地」的敏感性区间。

## 五、覆盖记录

- `outputs/forecast_{base,bull,bear}.csv` 已按新机制重写（旧文件备份在 `temp/backup/forecast_outputs_before_20261130/`）。
- 重写走 `run_pipeline(save=False)`，**未新增 `forecast_runs` 档案**（按既定约束）。若需要可解释的档案快照，需单独授权再跑一次 `run_forecast.py`。
- 新文件：base `ba85b56d…`、bull `55155235…`（与旧文件逐字节相同，因为政策乘数为 1.0）、bear `e2045957…`。

## 六、复现与边界

- 校验脚本均 `save=False` 运行；单元校验（份额折算自洽、未知 scope 报错、跨组不误伤、同组互斥确定性、同参重跑幂等）全通过，既有 12 条 unittest 通过。
- `data/events.csv` 已按新导出格式（含 `policy_tier/overlap_group/is_primary/in_forecast_window/evidence_url/doc_no`）重建，旧版备份在 `temp/backup/events_before_evidence_20261130.csv`。
