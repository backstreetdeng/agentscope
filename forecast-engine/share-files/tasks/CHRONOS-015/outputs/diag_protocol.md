# 140 个插混+增程参考值格 · 两层误差诊断冻结件（diag-140-1）

- 冻结时间：2026-11-30（**先写判据、后跑数**；出结果不改阈值、不换样本、不改口径）
- 对象：生产 F_C（`routing-v3-floor-fc`）下不可用的 **插混 49 + 增程 91 = 140 格**
  （来源 `CHRONOS-010/outputs/availability_production_five_class_fc.csv`，`usable_h{h}=False`）
- 性质：只读诊断，不改生产默认，不跑新模型。

## 0. 要回答的唯一问题

**这 140 格的问题出在族层（插混+增程合计的总量）还是拆分层（族内拆成插混/增程）？**

## 1. 口径（沿用生产，不调）

- 起点：34 个（2023-01~2025-10，`origins=range(12, N-12)`），视界 h∈{1,3,6,12}。
- 预测：生产 F_C 原样复现——`phev_floor_backtest.predictions(cell,h,0.5,True,"P")`，再等比例归位
  `f = target / Σ五类`，最终 = 原始 × f。
- 实际值：`forecast-engine/data/province_monthly_five_class.csv`，误差只在 `actual>0` 的点累计（同 620 格）。
- 门槛：`MIN_MONTHLY=300`、`MIN_SAMPLE={1:12,3:12,6:8,12:6}`、`WAPE_LIMIT={1:30,3:30,6:40,12:50}`。
- 基线复现：逐格 WAPE 须与 F_C 表一致（四舍五入后最大差 ≤0.01）。

## 2. 两层分解（逐格、逐起点）

对动力 `pt ∈ {phev, erev}`，记 `fam = phev + erev`、`split_pt = pt / fam`：

```
log(pred_pt / act_pt) = log(fam_pred / fam_act) + log(split_pred / split_act)
```

- 族层误差 `e_fam = |log(fam_pred / fam_act)|`
- 拆分层误差 `e_split = |log(split_pred / split_act)|`

说明：等比例归位 f 同时乘到 phev/erev，**split 比例不变**，所以归位影响全部落在族层；
另记 `e_fam_raw`（归位前）与 `|log f|`，用于把「模型族误差」与「归位位移」分开。

## 3. 逐格指标（冻结）

- `med_fam`：该格所有有效起点 `e_fam` 的中位数；`med_split` 同理。
- `share_fam = med_fam / (med_fam + med_split)`（两者皆 0 记 0.5）。
- `dominant = fam if share_fam > 0.5 else split`。
- 辅助：`fam_wape`（族层 WAPE）、`split_mad_pp`（拆分份额平均绝对偏差，pp）、有符号中位误差（看系统性高/低估）、`med_abs_log_f`（归位强度）。

## 4. 汇总与判定（冻结）

- `D = 族层主导格数 / 140`；`M_fam / M_split = 140 格 med_fam / med_split 的中位数`。
- 判定规则：
  - **总量主导**：`D ≥ 60%` 且 `M_fam > M_split`；
  - **拆分主导**：`D ≤ 40%` 且 `M_split > M_fam`；
  - 其余 → **分层分裂**（必须按动力 × 视界拆开报告，设计只对多数格所属的层负责）。
- 稳健性（必须同时成立，否则降级为「分层分裂」）：
  1. 插混、增程各自 `D ≥ 60%`（总量主导）或各自 `D ≤ 40%`（拆分主导）；
  2. oracle 方向一致：`O_family` 可救格数 > `O_split`（总量主导时）；或 `O_split > O_family`（拆分主导时）。
- 省 × 视界分布：报 140 格的构成、族/拆主导计数、`share_fam` 中位数；单省 ≤2 格只作描述不作子结论。

## 5. oracle 上界（只诊断，不判候选）

- `O_family`：族层换成实际值（`fam_act × split_pred`），拆分保持生产；
- `O_split`：拆分换成实际值（`fam_pred × split_act`），族层保持生产；
- 用同一门槛重算 140 格，报各自可变为可用的格数（按动力 × 视界拆分）。
  样本不足格（avg24<300 或 n_eff 不够）不计入可救。

## 6. 产出

- `outputs/diag_140_cells.csv`（逐格）、`outputs/diag_140_points.csv`（逐格 × 起点）
- `outputs/diag_140_summary.json`、`outputs/diag_140_results.md`
- `tools/diag_140.py`

## 7. 不做的事（冻结）

- 不调窗口、不换拆分口径、不改门槛；不用 oracle 结果反推模型参数。
- 不把本诊断结果当作新模型回测；新模型另立协议、另行冻结。
