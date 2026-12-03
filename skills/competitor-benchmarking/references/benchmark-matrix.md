# 对标矩阵模板与验收清单

## 1. 结构

- 行：竞品池车型（含目标车型，`is_target=true`）
- 列：维度（L2 默认 10–14 个，必须含月销量与政策事件）
- 契约：[assets/matrix-schema.json](../assets/matrix-schema.json)

## 2. 默认维度集（L2）

| 类别 | 维度 | 数据源 |
|---|---|---|
| 硬参数（P0 锚定） | 纯电续航、整备质量、能耗、电池能量 | `miit_*` |
| 关键配置（P0/P1） | 800V/快充倍率、座舱芯片、智驾硬件、HUD/音响等卖点 | `miit_*` / 厂商官方配置页 |
| 市场（P1，库内） | 月销量（YYYY-MM 销量 + 批次） | `benchmark_monthly_sales`（`public.new_car_monthly_sales_detail`，上险零售；8 款车 2026-06~08 由旧表批次 20260928 补足，note 须注明旧表与“口径待核”） |
| 市场 | 指导价、限时价、上市权益、交付周期 | `web_*` |
| 智能 | 智驾方案、激光雷达等感知硬件 | `web_*` / 知识库 |
| 口碑（P2） | 口碑标签、主要好评/差评点 | `reputation_*` |
| 政策（P2，库内） | 车型/品牌定向的购置税、补贴、限购等政策事件 | `policy_*`（库内政策库） |
| 动态 | 最近 OTA、近期关键动作 | `web_*` |

维度可按任务调整（L3 扩展格局类维度），但硬参数四项、月销量、政策事件不可缺省。
月销量格只能写「YYYY-MM 销量（批次 YYYYMMDD）」，as_of 与 note 必须带截止月份与批次，
缺月份判不通过；政策格只认车型/品牌定向的库内政策记录，通用/区域性补贴不得填充多款车，
仅有通用政策时全部标 `na` 并写「该维度当前无有效车型级证据」。

### 关键配置/卖点（category=config）

- 证据只认工信部公告（`evidence_origin=miit`，`source_tier=P0`）与厂商官方配置页（`evidence_origin=oem_config`，`source_tier=P1`，`source_url` 填官方 URL）。
- 媒体评测、经销商稿、二手转载不得作为配置证据。
- 拿不到官方证据的卖点只能进 `pending_verification`，并在报告第 7 段「待核」列出；结论段不得引用。

## 3. 竞品池入选规则

每款入选车型必须满足：

1. 至少 1 条 `receipt_id` 证据支持其与目标车型的竞争关系（价格带重叠 / 级别相同 / 定位相近，至少其一）。
2. 入选理由记入 `models[].pool_evidence`。
3. 池修正（增删）在迭代循环中显式记录，支持版本对比。

## 4. 验收清单（validate_matrix.py 门槛）

- [ ] `assets/matrix-schema.json` 契约校验通过
- [ ] 硬参数与 `miit.declaration` 一致率 100%（无申报记录者标 `insufficient`）
- [ ] 每格具备 `receipt_id`、`as_of`、`source_tier`、`status`
- [ ] `disputed` 格双边呈现（note 含双方值与口径）
- [ ] 缺失格标 `na` / `insufficient`，无编造值
- [ ] 每款竞品有入选证据
- [ ] 月销量维度存在且每格带 YYYY-MM 截止月份与批次；未覆盖车型标 `na` 并写明缺口
- [ ] 政策事件格只含车型/品牌定向政策；仅有通用政策时全部 `na`，写「该维度当前无有效车型级证据」
- [ ] 销量/政策格 note 标注「库内数据」，联网佐证单独标「联网数据」
- [ ] 关键配置格带 `evidence_origin`（miit/oem_config）与 `source_tier`（P0/P1）
- [ ] 无官方证据的卖点只在 `pending_verification`，未进入结论
- [ ] So What 每条锚定 `evidence_receipt_ids`

## 5. 交付形式

- 主交付：矩阵 JSON（契约格式），存任务 `outputs/`
- 展示层：前端【竞品对标】页渲染（S6）
- 缺口声明：`gaps[]` 字段 + 交付说明中显式列出
