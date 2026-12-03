# CHRONOS-013：排量段份额预测（结构维度）

## 状态

已交付（2026-11-27；2026-11-30 口径更正：主窗改为长窗 58 个月，28 个月保留为政策稳定窗对照）。判据跑前冻结，正式版已产出；回测认证与可行性逐格一致（`match_feasibility=true`）。本任务只出新结构维度预测，不接生产默认。

## 交付物

- 判据与结果：`outputs/formal_protocol.md`（冻结判据）、`outputs/formal_results.md`、`outputs/formal_summary.json`。
- 正式产物：`outputs/province_forecast_displacement_share.csv`（两窗并列，672 行）、`outputs/forward_share_residual.csv`、`outputs/window_comparison.csv`。
- 两窗对照：`share-files/deliverables/structural-window-comparison-2026-11-30.md`。
- 可行性对照：`outputs/feasibility_protocol.md`、`outputs/feasibility_results.md`、`outputs/feasibility_cells.csv`、`outputs/feasibility_summary.json`。
- 脚本：`tools/formal_forecast.py`、`tools/feasibility.py`。
- 数据：只读引用 `CHRONOS-012/data/displacement_2022_2026_long.csv`（2022-01~2026-10，58 个月，31 省 × 7 档）。

## 结论

只做 3 档：1.0-1.6L、1.6-2.0L、2.0-2.5L（≤1.0L 有量太小、31 省全部 avg24<300，不做）。**主窗为长窗 full58（2022-01~2026-10，58 个月）**：h1/h3/h6/h12 可用 87/86/87/87；**政策稳定窗 recent28（2024-07~2026-10）**：h1/h3/h6 均 87/87，h12 因起点 4<6 不可用。此前把 28 个月写成“用户口径”是错误标注，已删除；28 个月是避开 2022-06 减半、2023 恢复、2024 NEV 税制变化的分析取舍，不是用户口径。基线为 h1=naive、h3/h6/h12=季节(lag12)。**h12 前向值 = h1 naive（全国三档均 65.30/32.49/1.99），过门槛≠一年期预测能力**。长窗跨 2022-02→03 -4.05pp 断点，质检结论“禁止跨 2022-03 拼接”，长窗数字须带断点口径读。2.0-2.5L 有 6 个薄省（宁夏、海南、西藏、贵州、重庆、青海）走全国同档份额 fallback；逐档独立外推导致长窗 11/124、稳定窗 8/93 个（省×视界）组 3 档和>100，按比例下压到 100，残差 0.000~3.166 全部非负。两窗点值相同，差异在可用格与 WAPE；同省同格完整差异见 `outputs/window_comparison.csv`。产物为 `(省 × 排量段) × 视界` 份额预测，可与「动力 × 排量段」构成层对接，把预测口径从五类动力扩到动力 × 排量段。
