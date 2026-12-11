# 城市→省字典命中报告（2026-12-14，只读，不入库）

- 行政区划源：`CHRONOS-016/data/adcodes_cpca_0.5.5.csv（cpca 0.5.5 行政区划，adcode 12 位；首次生成需 temp 安装 cpca，字典本身可独立复用）`（cpca 0.5.5）。
- 目标：`public.terminal_price_4d_landing` 的 330 个 city；命中 **330**（100.00%），未解析 **0**。
- 行覆盖：全表 123818/123818（100.00%）；2026-07~11 79933/79933（100.00%）。
- 匹配方法分布：{"city_exact": 2, "city_prefix": 322, "county_prefix": 6}。

## 规则

优先级 city_exact > city_prefix > county_prefix > province_exact > province_prefix；
后缀剥离：特别行政区、维吾尔自治区、壮族自治区、回族自治区、自治区、自治州、地区、省、市、盟、州、县、区。
同层多省视为歧义不落字典；规则与特殊判定见 JSON `rules`。

## 未解析清单

| city | 原因 | 层 | 候选省 | 行数(全表) | 行数(07-11) |
|---|---|---|---|---:|---:|

- 产物字段：city/province/province_full/matched_name/adcode/method/rows_all/rows_202607_11；
  province 已去后缀，与 `province_monthly_five_class.csv` 的省名口径一致。
