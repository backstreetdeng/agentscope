# 176 个参考值格「为什么不可用」分类冻结件（ref-class-1）

冻结时间：2026-11-27（定义写定后再跑数）

## 0. 对象

生产 F_C 口径（444 格）之外的 **176 个参考值格**（620 − 444），全部按同一套回测
（34 个起点 2023-01~2025-10、MIN_MONTHLY=300、MIN_SAMPLE={1:12,3:12,6:8}、
WAPE_LIMIT={1:30,3:30,6:40,12:50}）。

## 1. 四个互斥类别（按优先级判定，命中即停）

1. **样本不足**：`avg24 < 300` 或 `n_eff < MIN_SAMPLE[h]`。
2. **归一化位移**：未归位预测自身的 WAPE ≤ 阈值，但生产归位后 WAPE > 阈值
   （即：该格本可过线，被五类等比例归位推到线下）。
3. **锚误差**：未归位 WAPE > 阈值，但把该省五类预测按**实际省总量**归位后 WAPE ≤ 阈值
   （即：结构没问题，错在总量/水平锚）。
4. **精度不达标**：其余（结构/份额/拆分误差导致，即使总量正确也过不了）。

计算定义：

- `wape_raw`：`f=1`（不归位）时的 WAPE；
- `wape_prod`：生产归位 `f = target / sum(pred)` 后的 WAPE；
- `wape_ora`：`f_act = 实际省五类合计 / sum(pred)` 归位后的 WAPE。

## 2. 统计维度

- 按「动力 × 视界」计数（4 类 × 4 视界，合计 176）；
- 按省份计数（Top 10 + 各类别占比）；
- 输出逐格明细 CSV（powertrain、province、horizon、三类 WAPE、类别）。

## 3. 产出

- `outputs/erev_ab/reference_cell_classification.md`
- `outputs/erev_ab/reference_cell_classification.json`
- `outputs/erev_ab/reference_cells.csv`
- `tools/reference_classify.py`
