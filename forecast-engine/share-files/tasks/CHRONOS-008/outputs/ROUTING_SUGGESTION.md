# 分省路由建议（31 省全量，未接生产）

判据：样本数与 WAPE 门槛均沿用既有定义；建议只在双可用格上比较，「chronos」= 平均 WAPE 更低且胜率≥60%，「lightgbm」= 反之，其余记 mixed。

## 绝对量口径

| 动力 | h | 格数 | 可用 chr | 可用 lgb | 双可用 | chr 胜 | lgb 胜 | 平均 WAPE chr | lgb | 建议 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 传统燃料 | 1 | 31 | 30 | 28 | 28 | 28 | 0 | 17.39 | 23.52 | chronos |
| 传统燃料 | 3 | 31 | 27 | 14 | 14 | 14 | 0 | 21.67 | 30.19 | chronos |
| 传统燃料 | 6 | 31 | 26 | 22 | 20 | 19 | 1 | 30.65 | 38.4 | chronos |
| 传统燃料 | 12 | 31 | 15 | 10 | 7 | 6 | 1 | 47.66 | 57.59 | chronos |
| 纯电 | 1 | 31 | 30 | 30 | 30 | 24 | 6 | 17.28 | 19.01 | chronos |
| 纯电 | 3 | 31 | 29 | 28 | 28 | 19 | 9 | 20.23 | 22.04 | chronos |
| 纯电 | 6 | 31 | 29 | 30 | 29 | 21 | 8 | 21.63 | 23.92 | chronos |
| 纯电 | 12 | 31 | 30 | 30 | 30 | 17 | 13 | 20.86 | 21.19 | mixed |
| 插混(不含增程) | 1 | 31 | 28 | 29 | 27 | 11 | 16 | 21.97 | 20.8 | mixed |
| 插混(不含增程) | 3 | 31 | 15 | 24 | 13 | 3 | 10 | 30.87 | 26.35 | lightgbm |
| 插混(不含增程) | 6 | 31 | 12 | 26 | 12 | 3 | 9 | 42.94 | 31.44 | lightgbm |
| 插混(不含增程) | 12 | 31 | 9 | 18 | 9 | 0 | 9 | 70.08 | 45.76 | lightgbm |
| 油电混动 | 1 | 31 | 29 | 29 | 29 | 13 | 16 | 15.67 | 15.77 | mixed |
| 油电混动 | 3 | 31 | 29 | 29 | 29 | 25 | 4 | 15.13 | 17.2 | chronos |
| 油电混动 | 6 | 31 | 29 | 29 | 29 | 23 | 6 | 17.45 | 19.64 | chronos |
| 油电混动 | 12 | 31 | 29 | 28 | 28 | 14 | 14 | 18.19 | 18.97 | mixed |
| 增程 | 1 | 31 | 29 | 30 | 29 | 7 | 22 | 21.61 | 19.53 | lightgbm |
| 增程 | 3 | 31 | 20 | 25 | 18 | 4 | 14 | 28.5 | 24.77 | lightgbm |
| 增程 | 6 | 31 | 29 | 29 | 28 | 5 | 23 | 30.99 | 26.09 | lightgbm |
| 增程 | 12 | 31 | 16 | 25 | 16 | 8 | 8 | 46.6 | 36.74 | mixed |

## 份额口径（还原辆数后比较）

| 动力 | h | 格数 | 可用 chr | 可用 lgb | 双可用 | chr 胜 | lgb 胜 | 平均 WAPE chr | lgb | 建议 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 传统燃料 | 1 | 31 | 28 | 24 | 24 | 24 | 0 | 21.3 | 27.64 | chronos |
| 传统燃料 | 3 | 31 | 28 | 12 | 12 | 12 | 0 | 24.24 | 31.39 | chronos |
| 传统燃料 | 6 | 31 | 29 | 24 | 24 | 23 | 1 | 29.13 | 38.3 | chronos |
| 传统燃料 | 12 | 31 | 23 | 10 | 9 | 8 | 1 | 42.75 | 56.94 | chronos |
| 纯电 | 1 | 31 | 28 | 27 | 27 | 8 | 19 | 23.21 | 22.4 | lightgbm |
| 纯电 | 3 | 31 | 28 | 27 | 27 | 13 | 14 | 22.96 | 22.66 | mixed |
| 纯电 | 6 | 31 | 29 | 30 | 29 | 16 | 13 | 22.32 | 21.7 | mixed |
| 纯电 | 12 | 31 | 30 | 30 | 30 | 17 | 13 | 19.62 | 19.58 | mixed |
| 油电混动 | 1 | 31 | 28 | 28 | 28 | 6 | 22 | 22.22 | 20.23 | lightgbm |
| 油电混动 | 3 | 31 | 28 | 28 | 28 | 9 | 19 | 20.8 | 20.63 | lightgbm |
| 油电混动 | 6 | 31 | 29 | 29 | 29 | 18 | 11 | 20.74 | 22.62 | chronos |
| 油电混动 | 12 | 31 | 29 | 28 | 28 | 19 | 9 | 19.74 | 21.0 | chronos |

## 份额 vs 绝对量

- 逐格胜负翻转：**104** 处
  - 上海 纯电 h=3：lightgbm → chronos
  - 上海 纯电 h=6：chronos → lightgbm
  - 上海 纯电 h=12：lightgbm → chronos
  - 上海 油电混动 h=3：chronos → lightgbm
  - 云南 传统燃料 h=12：lightgbm → chronos
  - 云南 油电混动 h=1：chronos → lightgbm
  - 内蒙古 油电混动 h=1：chronos → lightgbm
  - 内蒙古 油电混动 h=3：chronos → lightgbm
  - 内蒙古 油电混动 h=12：lightgbm → chronos
  - 北京 油电混动 h=3：chronos → lightgbm
  - 北京 油电混动 h=6：chronos → lightgbm
  - 吉林 传统燃料 h=6：chronos → lightgbm
  - 吉林 传统燃料 h=12：chronos → lightgbm
  - 吉林 纯电 h=3：lightgbm → chronos
  - 吉林 纯电 h=6：lightgbm → chronos
  - 吉林 油电混动 h=3：chronos → lightgbm
  - 吉林 油电混动 h=12：lightgbm → chronos
  - 四川 纯电 h=1：chronos → lightgbm
  - 四川 纯电 h=3：chronos → lightgbm
  - 四川 纯电 h=6：chronos → lightgbm
  - 天津 传统燃料 h=1：lightgbm → chronos
  - 天津 传统燃料 h=3：chronos → lightgbm
  - 天津 纯电 h=3：lightgbm → chronos
  - 天津 纯电 h=6：lightgbm → chronos
  - 天津 纯电 h=12：chronos → lightgbm
  - 天津 油电混动 h=1：chronos → lightgbm
  - 宁夏 纯电 h=1：chronos → lightgbm
  - 安徽 纯电 h=1：chronos → lightgbm
  - 安徽 纯电 h=3：chronos → lightgbm
  - 安徽 纯电 h=6：chronos → lightgbm
  - 安徽 油电混动 h=3：chronos → lightgbm
  - 山东 油电混动 h=3：chronos → lightgbm
  - 山东 油电混动 h=6：chronos → lightgbm
  - 山西 纯电 h=1：chronos → lightgbm
  - 山西 纯电 h=3：chronos → lightgbm
  - 山西 纯电 h=6：chronos → lightgbm
  - 山西 油电混动 h=6：chronos → lightgbm
  - 山西 油电混动 h=12：lightgbm → chronos
  - 广东 纯电 h=3：chronos → lightgbm
  - 广东 油电混动 h=3：chronos → lightgbm
  - 广西 纯电 h=1：chronos → lightgbm
  - 广西 纯电 h=3：chronos → lightgbm
  - 广西 纯电 h=6：chronos → lightgbm
  - 广西 油电混动 h=3：chronos → lightgbm
  - 广西 油电混动 h=6：chronos → lightgbm
  - 广西 油电混动 h=12：chronos → lightgbm
  - 新疆 油电混动 h=3：chronos → lightgbm
  - 新疆 油电混动 h=6：lightgbm → chronos
  - 新疆 油电混动 h=12：lightgbm → chronos
  - 江苏 纯电 h=1：chronos → lightgbm
  - 江苏 油电混动 h=1：chronos → lightgbm
  - 江苏 油电混动 h=3：chronos → lightgbm
  - 江苏 油电混动 h=6：chronos → lightgbm
  - 江西 传统燃料 h=6：lightgbm → chronos
  - 江西 纯电 h=1：chronos → lightgbm
  - 江西 纯电 h=3：chronos → lightgbm
  - 江西 纯电 h=6：chronos → lightgbm
  - 江西 油电混动 h=1：chronos → lightgbm
  - 河北 油电混动 h=1：chronos → lightgbm
  - 河北 油电混动 h=3：chronos → lightgbm
  - 河北 油电混动 h=6：chronos → lightgbm
  - 河北 油电混动 h=12：chronos → lightgbm
  - 河南 传统燃料 h=6：lightgbm → chronos
  - 河南 传统燃料 h=12：lightgbm → chronos
  - 河南 纯电 h=3：lightgbm → chronos
  - 河南 油电混动 h=3：chronos → lightgbm
  - 浙江 油电混动 h=1：chronos → lightgbm
  - 浙江 油电混动 h=3：chronos → lightgbm
  - 浙江 油电混动 h=6：lightgbm → chronos
  - 海南 纯电 h=6：lightgbm → chronos
  - 海南 纯电 h=12：chronos → lightgbm
  - 海南 油电混动 h=3：chronos → lightgbm
  - 海南 油电混动 h=6：chronos → lightgbm
  - 湖北 纯电 h=1：chronos → lightgbm
  - 湖北 纯电 h=3：chronos → lightgbm
  - 湖北 纯电 h=6：chronos → lightgbm
  - 湖北 油电混动 h=3：lightgbm → chronos
  - 湖南 纯电 h=1：chronos → lightgbm
  - 湖南 纯电 h=6：chronos → lightgbm
  - 湖南 油电混动 h=12：lightgbm → chronos
  - 甘肃 传统燃料 h=6：lightgbm → chronos
  - 甘肃 传统燃料 h=12：lightgbm → chronos
  - 甘肃 纯电 h=1：chronos → lightgbm
  - 甘肃 油电混动 h=1：chronos → lightgbm
  - 甘肃 油电混动 h=12：lightgbm → chronos
  - 福建 纯电 h=1：chronos → lightgbm
  - 福建 纯电 h=3：chronos → lightgbm
  - 西藏 纯电 h=1：lightgbm → chronos
  - 西藏 纯电 h=12：lightgbm → chronos
  - 西藏 油电混动 h=1：chronos → lightgbm
  - 贵州 纯电 h=1：chronos → lightgbm
  - 贵州 纯电 h=3：chronos → lightgbm
  - 贵州 油电混动 h=1：lightgbm → chronos
  - 贵州 油电混动 h=12：lightgbm → chronos
  - 辽宁 纯电 h=1：chronos → lightgbm
  - 辽宁 油电混动 h=3：chronos → lightgbm
  - 重庆 纯电 h=3：chronos → lightgbm
  - 重庆 油电混动 h=12：chronos → lightgbm
  - 陕西 纯电 h=1：chronos → lightgbm
  - 陕西 纯电 h=12：lightgbm → chronos
  - 陕西 油电混动 h=3：chronos → lightgbm
  - 青海 传统燃料 h=12：lightgbm → chronos
  - 黑龙江 纯电 h=1：chronos → lightgbm
  - 黑龙江 油电混动 h=12：lightgbm → chronos
- Chronos 份额减绝对量 平均变化：2.10pp；LGB：1.47pp
