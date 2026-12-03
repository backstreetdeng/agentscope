# CHRONOS-014：系别结构（结构维度）

## 状态

已交付（2026-11-27；2026-11-30 口径更正：主窗改为长窗 58 个月，28 个月保留为政策稳定窗对照）。判据跑前冻结，正式版已产出；回测认证与可行性逐格一致（`match_feasibility=true`）。本任务只出新结构维度预测，不接生产默认。

## 交付物

- 判据与结果：`outputs/formal_protocol.md`（冻结判据）、`outputs/formal_results.md`、`outputs/formal_summary.json`。
- 正式产物：`outputs/province_forecast_series_share.csv`（两窗并列，896 行）、`outputs/forward_share_residual.csv`、`outputs/window_comparison.csv`、`outputs/reconcile_prov_month.csv`（与五类总量对账）。
- 两窗对照：`share-files/deliverables/structural-window-comparison-2026-11-30.md`。
- 可行性对照：`outputs/feasibility_protocol.md`、`outputs/feasibility_cells.csv`、`outputs/feasibility_summary.json`。
- 脚本：`tools/formal_forecast.py`、`tools/reconcile.py`、`tools/profile.py`、`tools/feasibility.py`。
- 数据：只读引用 `月度零售销量数据_2022-01至2026-10_含车型系别.csv`（2022-01~2026-10，58 个月，31 省 × 9 系别）。

## 结论

省级只做 4 个主力系别：自主、德系、日系、美系。**主窗为长窗 full58（2022-01~2026-10，58 个月）**：h1/h3/h6/h12 可用 122/117/123/123；**政策稳定窗 recent28（2024-07~2026-10）**：h1/h3/h6 可用 116/122/123，h12 因起点不足不可用。此前把 28 个月写成“用户口径”是错误标注，已删除；28 个月是避开政策期的分析取舍，不是用户口径。**h12 前向值 = h1 naive（四系别均 72.71/12.84/10.00/2.73），过门槛≠一年期预测能力**。长窗跨 2022-03 断点提示（排量序列 -4.05pp，“禁止跨 2022-03 拼接”），系别未做同口径断点检验，早期段谨慎读。与五类总量逐省逐月 1798/1798 完全相等、全国合计 104,756,346 = 104,756,346，偏离 0.000%，属同一总量同一分母，可直接拼装而非独立序列。两窗点值相同，差异在可用格与 WAPE；同省同格完整差异见 `outputs/window_comparison.csv`。未建模的 5 类（韩系/其他/合资自主/英系/法系）作残差，全国约 3.0%，残差 1.070~7.681 逐格非负；美系西藏（avg24<300）走全国份额 fallback；4 系别独立外推无一格越界，`coherent_adjusted=0`。
