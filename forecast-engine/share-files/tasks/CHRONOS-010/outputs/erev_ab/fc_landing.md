# F_C 落地记录（routing-v3-floor-fc，2026-11-26）

## 一、决策

先跑 E（abs 用生产 f0、share 组吸残差）+ F_C：
- **E 确实消除了 13 格纯电 h12 的归一化位移**（E+F_C 守卫里 bev = 0）；
- 但 F4 仍不过：E+F_C 共 444 格，剩 **7 格 >1pp**（5 个燃油 h12：上海/广东/广西/海南/陕西 +1.2~3.2pp；2 个插混：江苏 50.4、重庆 41.9）。
- 按预定规则（F4 不过走兜底），**落 F_C**，不引入 E 的归位口径变更。

E+F_C 与 F_C 的可用格完全相同（444、增程 h12 24、插混 h12 23），差别只在位移落在谁身上：
E 把 13 格纯电位移换成 5 格燃油位移；F_C 保留纯电位移。F_C 不改归位语义，风险更小。

## 二、生产改动

`province/routing.py` → `routing-v3-floor-fc`，仅 h=12：

1. 合并插混锚 `phev_total_fc = sqrt(M2 phev_p50 × 起点月全国合并插混实际值)`（等权几何混合）；
2. 拆分改省实测份额：`p_prov = (E_prov + m0·p_nat)/(C_prov + m0)`，`m0=24000`，
   窗口 58（小省 24）；`erev = fam·p_prov`、`phev = fam·(1−p_prov)`；
3. 其余（路由、窗口、归位缩放、判据、h1/h3/h6）不动。

生产产物已重跑：`outputs/province_forecast_{base,bull,bear}.csv/.meta.json`，
`model_version=routing-v3-floor-fc`，分省加总恒等 True、省内五类和恒等 0.000。
旧版 `routing-v2-five-class` 已归档到 `outputs/archive/routing-v2-five-class/`。

## 三、620 格总账（M2 419 → F_C 444）

| 视界 | 生产 M2 | F_C | 变化 |
|---|---|---|---|
| h1 | 116 | 116 | 0 |
| h3 | 92 | 92 | 0 |
| h6 | 102 | 102 | 0 |
| h12 | 109 | **134** | +25 |
| 合计 | **419** | **444** | **+25** |

- 新增 27 格：增程 h12 **24**（+21）、插混 h12 **23**（+6→其中 2 格掉出，净 +4 相对 19）；
- 掉格 2 格：**江苏插混 h12 44.42→50.18、安徽插混 h12 49.80→50.73**。

## 四、掉格与位移台账

### 掉格（已在可用性表与服务里标参考值）

| 动力 | 省 | h | M2 WAPE | F_C WAPE | 服务状态 |
|---|---|---|---|---|---|
| 插混 | 江苏 | 12 | 44.42 | 50.18 | 参考值 |
| 插混 | 安徽 | 12 | 49.80 | 50.73 | 参考值 |

### 位移 >1pp（纯电 h12，均仍可用，来自 h12 归位缩放）

| 省 | M2 | F_C | Δpp |
|---|---|---|---|
| 湖北 | 19.60 | 21.13 | +1.53 |
| 宁夏 | 27.25 | 28.66 | +1.41 |
| 广东 | 12.54 | 13.94 | +1.40 |
| 河北 | 26.97 | 28.31 | +1.34 |
| 河南 | 25.30 | 26.56 | +1.26 |
| 重庆 | 15.81 | 17.07 | +1.26 |
| 福建 | 16.06 | 17.22 | +1.16 |
| 四川 | 15.30 | 16.45 | +1.15 |
| 安徽 | 18.23 | 19.33 | +1.10 |
| 山西 | 29.08 | 30.18 | +1.10 |
| 湖南 | 15.34 | 16.39 | +1.05 |
| 浙江 | 15.81 | 16.84 | +1.03 |
| 陕西 | 16.30 | 17.30 | +1.00 |

另：插混重庆 h12 38.52→41.71（+3.19，仍可用）。

## 五、产物清单

- 对外可用性表：`outputs/availability_production_five_class_fc.csv`（444 格；服务已改读此表）
- 620 格总账：`outputs/erev_ab/prod_ledger_fc.csv`
- 翻转台账：`outputs/erev_ab/fc_flips.csv`
- 汇总：`outputs/erev_ab/fc_summary.json`
- 生产预测：`outputs/province_forecast_{base,bull,bear}.csv/.meta.json`（v3）

复现：
```
python share-files/tasks/CHRONOS-010/tools/phev_floor_backtest.py   # 620 格（含 E/F_C）
python share-files/tasks/CHRONOS-010/tools/build_availability_fc.py # 可用性表与总账
python run_province.py                                              # 生产分省预测
```

## 六、口径提醒

- 对外口径由 **419 → 444**；`forecast_service` 与 `/province/cells` 已切到 `_fc` 表。
- 增程 h12 由 3 → 24；插混 h12 由 19 → 23。
- 江苏/安徽插混 h12 的服务状态为「参考值」，不得作为对外承诺依据。
- 13 格纯电 h12 仍可用，但 WAPE 因归一化位移上升 1pp 左右，已记入总账。
