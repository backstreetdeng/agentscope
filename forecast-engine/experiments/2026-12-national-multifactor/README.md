# 2026-12 全国多因素预测实验（隔离目录）

本目录是 2026 年 12 月全国多因素实验与省级独立基线实验的唯一隔离落点（用户 2026-12-10 决定②）。
不新建 `forecast/` 平行树，不修改生产入口、默认参数和三情景输出。

## 目录

```text
experiments/2026-12-national-multifactor/
  configs/     实验配置（数据窗口、特征清单、模型参数；待 12/13 起填充）
  audit/       第一阶段数据质量审计脚本（只读）
  backtests/   滚动回测脚本与运行产物（待 12/13 起填充）
  reports/     实验报告草稿（正式交付仍写任务 outputs/）
  logs/        运行日志（run_id 命名）
```

## 编号

| 编号 | 含义 | 对应原任务书 |
|---|---|---|
| N0 | 全国季节性朴素基线（去年同月） | 季节性朴素基线 |
| N1 | 全国 LightGBM 历史销量基准 | A0 |
| N2 | N1 + 政策/购置税 | A1 |
| N3 | N2 + 全国 92# 油价 | A2 |
| N4 | N3 + 终端成交价/优惠 | A3（外部数据依赖，数据到位前不跑） |
| P0 | 省级季节朴素总量基线 | 省级基线 |
| P1 | 省级 LightGBM 总量基线 | 省级基线 |
| P2 | 省级四类增强（增强项） | 省级能源细分（P2） |
| C1 | Chronos-2 同口径对照（生产原样） | Chronos-2 对照 |
| C2 | 现有省级路由下钻对照（生产原样） | 省级路由现状 |

## 边界

- 只读 `forecast-engine/data/` 与生产产物；实验不写生产表、不改 `province/routing.py`。
- 不改 Chronos-2 代码、权重、依赖版本和服务接口；回归清单见
  `share-files/tasks/CHRONOS-016/outputs/chronos2_protection_plan_20261210.md`。
- 所有脚本按自身位置解析项目根，不写本机绝对路径。

## 审计脚本

```bash
# 在项目根目录执行
../Scripts/python.exe -B forecast-engine/experiments/2026-12-national-multifactor/audit/data_quality_audit.py
```

输出（默认）：

- `share-files/tasks/CHRONOS-016/outputs/data_quality_national_20261210.json`
- `share-files/tasks/CHRONOS-017/outputs/province_data_quality_20261210.csv`
- `share-files/tasks/CHRONOS-017/outputs/province_data_quality_20261210.json`
