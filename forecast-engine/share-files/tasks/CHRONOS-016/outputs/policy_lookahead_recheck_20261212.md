# 政策前视复验（available_at 收紧，只读）

- run_id `policy-lookahead-recheck-20261212-010635`；数据截止 2026-11；未写库、未改生产/Chronos-2 参数。
- **结论：未改变（事件窗数值小幅更新）**

## 1. N2 全国政策回测（原池化 −0.30pp，p=0.8595）

- 全国政策特征复算与现有表最大差 **0.000000**（按列最大差 pol_new=0.000000, pol_active=0.000000, pol_provinces=0.000000, pol_with_subsidy=0.000000）→ 现有 N2 特征已按发布月生成。
- 用收紧特征重跑：池化 WAPE 差 **-0.30pp**、p=0.8595；与存档逐条预测最大差 **0.000000**。
- 逐视界 WAPE 差（N2−N1）：h1 +0.18、h3 -2.11、h6 +1.54、h12 -0.82。

## 2. 政策事件窗（以旧换新/报废更新，P1 基线，6/6 窗）

| 事件月口径 | 事件数 | 平均变化pp | t p | 同向占比 | 说明 |
|---|---:|---:|---:|---:|---|
| available_at | 39 | -4.31 | 0.034 | 0.308 | 原主口径（发布即知） |
| policy_start_date | 38 | -5.87 | 0.0025 | 0.237 | 原 −5.87pp 来源，可能含前视 |
| active_avail_gated | 39 | -4.02 | 0.0466 | 0.308 | 本次收紧：max(发布,生效) 且仍有效 |

- onset 数：available_at 604、policy_start_date 566、active_avail_gated 561；收紧口径剔除生效日缺失 79 条、事件月已过结束日 1 条。
- 3/3 窗对照：available_at -6.44、policy_start_date -8.27、active_avail_gated -6.06。

## 3. 判定

- N2 完全未变（−0.30pp，p=0.86）；事件窗收紧后 −4.31→−4.02pp、p 0.034→0.047，方向与 5% 显著性未变；−5.87pp 为生效月口径，可能早于发布月，含前视，应撤下作为主结论。
- 更新验收 v3/TASK/HANDOFF 数字为 −4.02pp（p=0.047），保留 −4.31pp 作发布月口径对照，−5.87pp 标注含前视；页面未引用该数字，无需改页面。
- 163 格前视（Item I）位于省级面板 `active_events`，N2 与事件窗均未消费；下游若把该面板当特征，必须用 `active_events_avail_gated`。
- 证据：`policy_lookahead_recheck_20261212.json`、`policy_event_onsets_compare_20261212.csv`、`policy_n2_gated_recheck_20261212_detail.csv`、`policy_features_national_month_avail_gated_20261212.csv`。
