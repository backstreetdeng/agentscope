# 产业情报 MVP · 2026-12-04

> run_id: `20261204T154128`｜生成：`scripts/industry_intel_mvp.py`｜政策线 `--database off`（未写库）

## 政策线（原文 → `external_data.policy_document` 供竞品对标；事件仅落盘待评审，不进预测）

- 失败：已跳过（--skip-policy）

## 情报线（投诉/竞品线索，最高 L2）

- 失败：已跳过（--skip-intel）

## 召回线（市场监管总局召回中心·汽车召回栏目接口）

- 失败/跳过：已跳过（--skip-recall）

## 出海线（仅 NHTSA，美国召回）

- 查询 3 组｜记录 9 条
- 口径：美国 NHTSA 召回记录，非中国出口量；EAFO/ACEA/海关总署仍未验证，不替代、不估算
  - `Polestar Polestar 2 2024`：OK，5 条
  - `Volvo XC40 2024`：OK，4 条
  - `Lotus Eletre 2024`：OK，0 条
- 逐条：`export.csv`

## 口径提醒

- 政策事件表 `external_data.policy_event` 目前无生产读者，政策**不会自动进预测**；
  预测读的是 `external_data.exo_event_multiplier`，需人工评审后另行维护。
- 召回中心 DPAC 与出海源为必做只读探测，结果见`forecast-engine/share-files/tasks/INTEL-001/outputs/probe-*.json`（未验证的一律按「未验证」记录）。
