# CHRONOS-015：插混+增程 140 个参考值格的两层误差诊断与族总量模型设计（阶段一）

## 状态

阶段一已完成（2026-11-30）。阶段一只做两件事：① 140 格「族层 vs 拆分层」诊断；② 族总量模型设计草案（含自由度可行性核算）。**不跑新模型回测、不改生产默认、不动 `routing-v3-floor-fc`。**

阶段一已完成：诊断结论为**族层主导**（121/140=86.4%），族层内部主矛盾是族份额；设计草案 FS-1 已产出（0 个新增估计参数）。未执行新模型回测，444 格总账不动。

## 背景与边界

- 对象：620 格评估矩阵中，生产 F_C（`availability_production_five_class_fc.csv`）下不可用的插混 49 + 增程 91 = **140 格**（占 620 的 22.6%）。
- 前置事实（CHRONOS-010）：`erev_short_diagnosis` 只在增程 h1/h3/h6 上做过两层分解；`erev_family_joint`（判据 erev-family-1）把「族总量+E 联合」判否，原因是全国 M2 族锚 × 58 月静态省族比率系统性偏低 23%~44%，且误差经 E 全部压给燃油（78 格恶化）。
- 本任务不做的事：不重跑 erev-family-1 的四种组合；不引入外生变量（CHRONOS-012 A/B 批已判否）；不把 140 格做成跨车型对比。

## 步骤

- [x] S1 冻结诊断判据（`outputs/diag_protocol.md`，先写判据后跑数）
- [x] S2 跑 140 格两层误差分解（只读回测，复用生产 F_C 缓存）
- [x] S3 产出诊断结论（族层 or 拆分层），含省 × h 分布
- [x] S4 写模型设计草案（与 erev-family-1 的差异 + 参数/样本/残差自由度核算）
- [x] S5 登记 TASKS.md，阶段一收口

## 交付物

- 判据：`outputs/diag_protocol.md`
- 诊断：`outputs/diag_140_results.md`、`outputs/diag_140_summary.json`、`outputs/diag_140_cells.csv`、`outputs/diag_140_points.csv`
- 设计草案：`outputs/model_design_draft.md`
- 脚本：`tools/diag_140.py`

## 验收

- 140 格逐格给出两层误差与占比，合计可复现 140（49+91）。
- 结论只回答「总量还是拆分」，并给出判据命中情况与反证（oracle 上界）。
- 设计草案写清参数个数、pre 期数、残差自由度；参数个数 ≥ pre 期数的方案直接标「不可执行」。
