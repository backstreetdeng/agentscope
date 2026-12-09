# 产业情报 MVP · 2026-12-06

> run_id: `20261206T232758`｜生成：`scripts/industry_intel_mvp.py`｜政策线 `--database off`（未写库）

## 政策线（原文 → `external_data.policy_document` 供竞品对标；事件仅落盘待评审，不进预测）

- 窗口：2026-11-30 ~ 2026-12-06；数据库：db_off
- 抓取 39｜通过 0（ready 0 / pending 0）｜过滤 39｜失败 0
- 过滤原因：排除:未命中纳入规则 22、排除:申报征集名单 14、排除:出口海外 3
- 等级（AI 判定）：L1 0｜L2 0｜L3 0（判据见 tier_reason 字段）

## 情报线（投诉/竞品线索，最高 L2）

- 失败：已跳过（--skip-intel）

## 召回线（市场监管总局召回中心·汽车召回栏目接口）

- 失败/跳过：已跳过（--skip-recall）

## 出海线（仅 NHTSA，美国召回）

- 失败/跳过：已跳过（--skip-export）

## 口径提醒

- 政策事件表 `external_data.policy_event` 目前无生产读者，政策**不会自动进预测**；
  预测读的是 `external_data.exo_event_multiplier`，需人工评审后另行维护。
- 召回中心 DPAC 与出海源为必做只读探测，结果见`forecast-engine/share-files/tasks/INTEL-001/outputs/probe-*.json`（未验证的一律按「未验证」记录）。
