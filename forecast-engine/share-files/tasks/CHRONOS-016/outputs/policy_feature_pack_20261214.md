# 政策特征产物 v2（省级×月，1,457 格，只读）

- 面板 `policy_features_province_month_v2_20261214.csv`：1457 行 = 31 省 × 47 月（2023-01~2026-11），完整=True。
- 事件表 `policy_events_feature_v2_20261214.csv`：1167 条，available_at 2023-01-01~2026-12-08。
- 对账：生效期重算 active 与面板一致 1457/1457 格；差异 0 格（保留面板值，样本见 JSON）。
- 前视检查：163 格（11.19%）存在「事件已生效但当月尚未发布」，合计 200 个事件月；建模请用 `active_events_avail_gated`。

## available_at 口径

- available_at = monitor_date（发布/监测日）；事件自该月起可知，不回填发布前。
- `feature_available_at` = 该格贡献事件 available_at 的最大值；无事件为空。
- 面板 `active_events` 按生效期统计，可能含当月尚未发布的事件（前视）；
  无前视建模用 `active_events_avail_gated`，或按 `feature_available_at ≤ 预测起点` 过滤。
- 结束月取 policy_end_date 所在月，缺失视为长期有效至 2026-11。

## 字段口径

| 字段 | 含义 |
|---|---|
| `ym` | 特征月（YYYY-MM），2023-01~2026-11 |
| `province` | 省名（苏州→江苏归并后） |
| `new_events` | 当月新增（available_at 月=当月）事件数，面板权威值 |
| `active_events` | 当月处于有效期的事件数，面板权威值 |
| `active_with_subsidy` | active 中带金额补贴的事件数 |
| `active_tradein` | active 中以旧换新/置换/报废更新事件数 |
| `active_coupon` | active 中消费券/购车节类事件数 |
| `active_purchase` | active 中购车补贴/奖励类事件数 |
| `active_subsidy_max_wan` | active 事件单笔最高补贴（万元，多档取最大） |
| `active_events_effective` | 按生效期（start/end）重算的 active 事件数（用于对账） |
| `active_events_avail_gated` | 仅统计 available_ym≤ym 的 active 事件数（无前视，建模推荐） |
| `lookahead_gap` | active_events_effective − active_events_avail_gated，>0 表示面板含当月尚未发布的信息 |
| `provenance_events` | 同 active_events_effective（对账用） |
| `recomputed_new_events` | 重算的当月新增事件数（用于对账） |
| `feature_available_at` | 该格信息完整可知时间=贡献事件 available_at 最大值；无事件为空 |
| `count_match` | 1=重算 effective active 数与面板一致；0=不一致（保留面板值） |
| `available_at_rule` | 可用时点规则说明 |
| `as_of` | 数据截止月（2026-11） |
| `feature_version` | 特征版本号 |

## 边界

- 面板计数为权威值；重算仅用于对账，不覆盖差异。
- 政策事件来源为公共政策库快照，未覆盖全部地市级文件；available_at 为监测日，非官方发布日。
- 省份归并仅处理已知的 苏州→江苏；其他误填未识别。

- 完整字段定义与对账明细见 `policy_feature_dictionary_20261214.json`；未写库、未改生产。
