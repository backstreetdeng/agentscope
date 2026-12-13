# S3 波1：参数 + 销量换 146 库真源（2026-12-13）

## 结论

- **覆盖 29 个字段 × 4 车 = 116 格，真源命中 107 格（92.24%）**；28 个参数字段 + 月销量 1 个。缺失 9 格全部有原因分类，无「车型匹配不上」。
- **逐格 diff：19 格变化**（值变化 2、由缺转有 14、由有转缺 2、新增格 1），值相同 69 格，仅写法归一 21 格，仍缺 7 格。
- **离线验收链路未受影响**：`run_benchmark_offline.py --assert-milestone`（默认 fixtures）exit 0，六项检查 C1–C6 全过。
- **真源链路可跑**：同一条生产管线用 `--source live` 跑通，`milestone_passed=true`、`delivery_gate exit 0`、`validate_matrix=[]`；全程 0 次大模型、0 次联网采集，146 库只读（`readonly=True`）。

## 字段与命中率（分母=4 车/字段）

| 字段组 | 字段 | 命中 |
|---|---|---|
| 尺寸/质量 | 车长、车宽、车高、轴距、整备质量 | 4/4 各 |
| 三电 | 电池能量、CLTC 纯电续航、CLTC 续航、百公里电耗、电耗、电机功率、驱动形式 | 4/4 各 |
| 智驾硬件 | 激光雷达、毫米波雷达、摄像头数量、辅助驾驶系统 | 4/4 各 |
| 底盘 | 前悬架、后悬架、悬架形式 | 4/4 各 |
| 座舱 | 仪表屏、语音、车机系统、座舱芯片、HUD | 4/4、4/4、4/4、4/4、**2/4** |
| 其他配置 | 辅助驾驶芯片、芯片总算力、智能座舱 | **3/4**、**2/4**、**0/4** |
| 市场 | 指导价、月销量 | 4/4 各 |
| **合计** | **29 字段** | **107/116 = 92.24%** |

缺失 9 格：`表无此字段` 8（Ray7 算力/辅助驾驶芯片/HUD、N7 HUD、4 车智能座舱）、`值域异常` 1（银河TT 芯片总算力库内为 `-`）、`车型匹配不上` 0。

## diff 摘要（fixtures → 真源）

- 由缺转有 14：CLTC 续航 3、电耗 4、驱动形式 4、电机功率 3。
- 由有转缺 2：Ray7 / N7 的 HUD「无」——库内 4 个 HUD 字段对这两台车全部不存在，波1按真源规则落 `na`，不沿用原座舱 P2 回执。
- 值变化 2：车机系统 Ray7 `ADiGO 7.0 → ADiGO`、银河TT `银河 Flyme Auto 2 → Flyme Auto`。
- 新增格 1：银河TT HUD「无」（库内字段存在且为空）。
- 写法归一 21：指导价 3（快照带 `万\n计算器` 脏尾）、激光雷达 4、毫米波雷达 4、摄像头数量 4、辅助驾驶系统 4、芯片总算力 2（`●128 TOPS` → `128`）。
- 月销量 4 格值完全一致（2 / 10,483 / 4,194 / 1,322），但来源表/批次从 `external_data.xl16888_model_sales_monthly`（20261207 批）换成 146 `public.xl16888_sales_monthly`（20261211 导入）；来源索引同步改标 2026-08~10 全时段，报告与矩阵不再互相打架。

## 字段口径问题

1. **字段名少后缀导致永久取不到**：`scripts/build_pool_matrix.py::DIM_FIELDS` 写 `后电动机最大功率`，库内实名是 `后电动机最大功率(kW)`——该脚本按现名永远取空；波1已按实名取值，未改该复用脚本。
2. **电机功率单侧口径**：N7 只有前电机 210 kW，只取后电机会整格缺失；波1按 后 → 前 → 总 顺序取，并在 `measure_basis` 写明用了哪个字段。
3. **同字段双维度名**：`CLTC续航`/`CLTC纯电续航`、`电耗`/`百公里电耗`、`悬架形式`/`后悬架` 指向同一库字段，波1会同时填两份；`dimension-map` 已在判定层合并（32→28），但矩阵仍存双份，建议后续只保留 canonical 一个。
4. **车机系统库内无版本号**：`车载智能系统` 只到系统名（ADiGO / Flyme Auto），比原快照短；未沿用旧值（保持单一真源），diff 标「值变化」并留待座舱源补齐。
5. **HUD 字段覆盖不全**：只有 A06/银河TT 有 HUD 相关行且为空（记「无」）；Ray7/N7 无任何 HUD 行，只能落 `表无此字段`。
6. **销量口径不可混用**：146 上险明细 `new_car_monthly_sales_detail` 同月银河TT 10,238、N7 1,298（较 retail_inferred 低 2.3%/1.8%），A06 在明细里名为「启源A06」、Ray7 无记录；波1继续用 retail_inferred，避免口径漂移。

## 下一步

- 口碑源：146 `public.dongchedi_koubei` / `autohome_koubei` 按车名匹配，Ray7 已知 0 行，需先解决新车终端样本近零（不在本次范围）。
- 价格三源：dongchedi / autohome / 16888 分列，不与本次的厂商指导价合并（不在本次范围）。
- 另起任务修 `build_pool_matrix.py` 的字段名与电机功率回退（本次未动，避免影响 run-02 复用验证口径）。

## 产物与复跑

- 真源矩阵：`run-20261213-wave1/benchmark-matrix.json`（经 `write_matrix` 唯一写入口落盘）
- 对照 diff：`wave1-diff.json`（baseline/live 逐 116 格、变化分类、缺失原因、命中率）
- 构建：`..\Scripts\python.exe -B scripts/build_live_matrix.py --base ...\run-20261212-01\fixtures\benchmark-matrix.json --out ...\run-20261213-wave1\benchmark-matrix.json --diff ...\wave1-diff.json`
- 真源管线：`..\Scripts\python.exe -B scripts/run_benchmark_offline.py --fixtures ...\run-20261212-01\fixtures --out ...\run-20261213-wave1 --source live --live-matrix ...\run-20261213-wave1\benchmark-matrix.json`
- 离线断言：`..\Scripts\python.exe -B scripts/run_benchmark_offline.py --fixtures ...\run-20261212-01\fixtures --out ...\run-20261212-01 --assert-milestone`（exit 0）
