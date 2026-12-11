# 车系名归一命中报告（2026-12-14，只读，不入库）

- 销量权重源：`xl16888_full_energy_tagged.csv`（1135 个车型名）；终端表 `public.terminal_price_4d_landing`。
- 2026-07~11：车系 3594 个，命中 **768**（21.37%）；行数 35655/79933（44.61%）。
- 全表：车系 4614 个，命中 **857**（18.57%）；行数 62287/123818（50.31%）。
- 方法分布（07-11）：{"exact_clean": 681, "model_prefix": 76, "no_match": 2810, "energy_conflict": 16, "model_prefix_reverse": 11}。

## 规则

- 归一：NFKC + 去空格 + 大写；剥离 `4S店/最高/最低/报价/促销/特价/优惠` 与 `(进口|国产|合资|平行进口)`。
- 匹配优先级：exact > exact_clean > model_prefix（最长唯一）> model_prefix_reverse（唯一，标近似）。
- 能量词冲突（车系含新能源而车型为燃油）不自动匹配。
- 四类映射：纯电动→bev；插电混动/增程式→phev_incl_erev；燃油车(推断)→ice；混动未细分→hev_or_phev。

## 未命中最多的车系（2026-07~11 行数）

| series | 原因 | 行数 |
|---|---|---:|
| 乐福 | no_match | 2530 |
| 金刚炮 | no_match | 800 |
| 长安星卡 | no_match | 613 |
| 长安神骐T30 | no_match | 550 |
| 郑州日产Z9 | no_match | 453 |
| 风景i | no_match | 420 |
| 跨越星光EV | no_match | 406 |
| 长安星卡PLUS | no_match | 367 |
| 锐骐6 pro | no_match | 358 |
| 宝典 | no_match | 356 |
| 依维柯欧胜4S店 | no_match | 350 |
| 江淮T8 | no_match | 336 |
| 锐骐7 | no_match | 332 |
| 锐骐 | no_match | 304 |
| 炮 | no_match | 287 |
| 福田火星 | no_match | 276 |
| 长安猎手 K50 | no_match | 245 |
| RE-MAX 瑞迈 | no_match | 236 |
| 乐福4S店 | no_match | 230 |
| 吉利雷达金刚 | no_match | 226 |

- 产物字段：series/series_norm/xl_model/xl_model_id/match_method/xl_energy_raw/energy_class4/rows_all/rows_202607_11/note。
