# 分排量 2022+ 新序列接入预测（2026-11-26）

## 一、接了什么

把 `CHRONOS-012/data/displacement_2022_2026_long.csv`（2022-01~2026-10，31 省 × 5 动力 × 8 排量段）
作为**构成层**接进生产预测：

- 用近 12 个月（`in_denom=True`）算「省 × 动力 × 排量段」实测份额；省该动力近 12 月量 <300 回落全国份额；
- 套到生产五类预测（`province_forecast_{base,bull,bear}.csv`）上，输出排量级预测
  `province_forecast_displacement_{base,bull,bear}.csv`；
- 不改五类水平锚、不改路由、不改 F_C 拆分。

## 二、覆盖率（2026-10）

| 动力 | 分排量覆盖 / 五类总量 |
|---|---|
| ICE | 95.9% |
| HEV | 94.1% |
| PHEV | 99.9% |
| EREV | 100.0% |
| BEV | 100%（无排量，全部进「无排量(纯电)」） |

缺排量的车型不参与份额分母，所以**不用它做水平锚**——否则会带 4%~6% 的覆盖率偏差。

## 三、跑通校验

1. **恒等式**：排量级预测逐格求和 == 五类预测，最大绝对误差 **7.3e-12**（base/bull/bear 一致）。
2. **份额留出检验**：用前 12 月份额预测下一个月，按实际销量加权的份额 MAE **2.50pp**
   （18,249 个省×动力×bin 点）。说明「近 12 月静态份额」作为构成层是稳的。
3. 输出规模：31 省 × 12 月 ×（ICE 7 段 + HEV 7 + PHEV 7 + EREV 6 + BEV 1）行，三个情景。

## 四、接入前后 620 格对比

| | 接入前 | 接入后 | 变化 |
|---|---|---|---|
| 可用格 | 444 | 444 | **0** |
| 逐格 WAPE | F_C | F_C | **0** |

这是**预期结果，不是失败**：分排量是构成层，五类总量仍由生产锚决定；接入后多的是排量维度，
不是新的水平锚。逐格对比见 `displacement_620_compare.csv`（620 行，changed 全 False）。

## 五、结论与边界

- 分排量新序列已经端到端跑通，生产预测从此可输出排量级明细；五类可用性口径维持 F_C 444。
- 它不改善 620 格，因为「把总量拆成排量」不改变总量本身。
- 若要用它抬 620 格，必须做**排量级水平模型**（逐 bin 预测再上卷），代价是 ICE/HEV 4%~6% 的
  覆盖率缺口要显式建模；这是另一个方案，本次未做。

产物：
- `outputs/province_forecast_displacement_{base,bull,bear}.csv`
- `outputs/erev_ab/displacement_summary.json`
- `outputs/erev_ab/displacement_620_compare.csv`
- 复现：`python share-files/tasks/CHRONOS-010/tools/integrate_displacement.py`
