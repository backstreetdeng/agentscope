# 四车判断实跑结果（J：0 → 63）

> 日期：2026-12-12　｜　判据：[ACCEPTANCE.md](ACCEPTANCE.md)（J≥19 / S≥48 / F≥5）
> 数据源：`runtime/skill-runs/skill-20261210-090629-a78db1ae/outputs/benchmark-matrix.json`（四车 158 格 / 1163 证据）
> + 回源价格回执 `price-receipts.json`（懂车帝 / 汽车之家 / 16888）
> 生成器：`scripts/build_judgment_table.py`（只读矩阵与回执，不外采、不估算）
> 产物：`judgments-table.md`、`judgments.json`、`price-receipts.json`、`parity-check.json`

## 1. 结论

| 线 | 目标 | 本次 | 判定 |
|---|---|---|---|
| J 判断 | 19 | **63** | **达标**（矩阵 55 + 价格 8） |
| S 来源 | 48 | **77** | **达标**（见 [REPORT.md](REPORT.md) §7 证据索引） |
| F 图表 | 5 | **7** | **达标**（见 [REPORT.html](REPORT.html)） |
| 非空白字符（辅助） | 30,000 | 20,315 | 未达辅助线；原因与下一步见 REPORT.md §八 |

计数器原文（`REPORT-LINES.json`）：`actual={'J': 63, 'S': 77, 'F': 7}`，门禁 `PASS`。

## 2. 怎么算出来的（可复现）

1. 矩阵判断只取 `status=confirmed` 且有 `receipt_id`、`as_of` 的格；`na`/空值/`missing` 一律不参与。
2. 基准 = **同维度其余在库车型的中位数**（同口径、同单位）；价格列 = 同源其余在库车型中位。
3. 阈值 = `thresholds.json` 的 `diff_threshold_pct=5`：|差值| ≤5% 判**持平**，>5% 按方向判**领先/落后**。
4. 幅度一律给数值差 + 百分比，不写“略高/明显优于”。
5. 价格回执按源表过滤条件重取，回执号由源表名 + series_id + 时点 + 原始记录 SHA256 前 12 位构成；跨源不合并。

## 3. 63 条的分布（48 持平 / 7 领先 / 8 落后）

| 判定 | 条数 | 说明 |
|---|---|---|
| 持平 | 48 | 尺寸四项、整备质量、雷达与摄像头（四车 1/3/11，已回源复核为真实同配置）、指导价 3 条、仪表屏除 Ray7、语音除 Ray7、价格列 6 条 |
| 领先 | 7 | Ray7 续航 +62km、A06 续航 +160km、A06 电池 +16.22kWh、N7 电池 +7.2kWh、Ray7 电耗 −1.6kWh/100km、A06 懂车帝自报 −1.01 万、A06 汽车之家自报 −1.30 万 |
| 落后 | 8 | TT 续航 −62km、N7 续航 −87km、Ray7 电池 −8.02kWh、TT 电池 −7.2kWh、N7 电耗 +2.2kWh/100km、Ray7 仪表屏 −1.4 英寸、Ray7 语音 −2 个区域、TT 汽车之家自报 +1.40 万 |

## 4. 价格四列：回执补齐后的判定

| 价格列 | 数据现状（源内中位） | 回执 | 判定 |
|---|---|---|---|
| 指导价（款型） | Ray7 15.38 / TT 14.99 / A06 14.99 万 | DAG-EV-180 / 426 / 553 | 3 条持平；N7 款型价矩阵仍 `na`，列为欠数据 |
| 懂车帝自报 | TT 14.00（n=132）、A06 12.99（156）、N7 14.00（37） | `R-PRICE-DCD-*` | TT/N7 持平；A06 领先；Ray7 n=0 写事实说明 |
| 汽车之家自报 | TT 14.99（n=171）、A06 13.19（200）、N7 13.99（200） | `R-PRICE-AH-*` | TT 落后；A06 领先；N7 持平；Ray7 n=0 写事实说明 |
| 编辑行情（16888） | A06 14.04（n=150）、N7 13.49（n=183） | `R-PRICE-XL-*` | 两车差 0.55 万（4.1%），均持平；Ray7/TT n=0 写事实说明 |

同车两源差异仍然存在（TT 懂车帝 14.00 vs 汽车之家 14.99），所以两源继续分列，不合并中位数。
Ray7 三列均为 0 条样本：查询条件、影响与下一步补样要求写在 `price-receipts.json` 的 `facts` 与 `judgments-table.md` §四，不以“不可判”带过。

## 5. 欠数据清单（34 条，未达合格）

按维度归并；逐条明细见 `judgments-table.md` §二 与 `judgments.json.lacking`。

| 维度 | 条数 | 缺的字段 | 要去哪张表补 |
|---|---|---|---|
| 驱动形式 | 4 | 款型级驱动方式 | `miit.ods_pz_detail_info.驱动方式`（当前款型名含“后驱”但无独立字段） |
| HUD | 4 | HUD 有/无 | `miit.ods_pz_detail_info.HUD抬头显示`（TT 无格，其余 3 车单源） |
| 座舱芯片 | 4 | 芯片型号→算力口径 | 芯片型号-算力映射表（现有 4 个型号名，无 TOPS 数值） |
| 车机系统 | 4 | 可量化版本口径 | 非数值维度，只能定性披露 |
| 政策事件 | 4 | 事件金额/时间 | `policy_monitor.*_discount_events` 逐条落格 |
| 口碑 | 4 | 口碑分值与样本量 | `public.dongchedi_koubei`、`public.autohome_koubei` 聚合后登记回执 |
| 电机功率 | 3 | 后电动机最大功率 | `miit.ods_pz_detail_info.后电动机最大功率`（仅 Ray7 180kW 有值） |
| 芯片总算力 | 2 | 芯片总算力(TOPS) | `miit.ods_pz_detail_info.芯片总算力`（A06 128、N7 200 有值） |
| 指导价 | 1 | 款型级指导价 | `miit.ods_pz_detail_info.厂商指导价`（car_id=79283，矩阵仍 `na`） |
| 价格样本 | 4 | Ray7 三列 + TT 编辑行情 | 见 §4 与 `price-receipts.json` |

## 6. 判定命令实跑输出（原文）

```text
> ..\Scripts\python.exe -B scripts\count_delivery_lines.py --report ...\run-20261212-01\REPORT.md --html ...\REPORT.html --json ...\REPORT-LINES.json
judgments: {"verdict_rows": 63, "qualified": 63, "misses": {"无基准": 0, "无幅度": 0, "无回执": 0}}
sources:   {"index_rows": 77, "qualified": 77, "misses": {"无标识": 0, "无时点": 0, "无口径": 0}}
figures:   {"md_images": 0, "html_images": 0, "html_figures": 7}
chars:     {"cjk": 5222, "nonspace": 20315}

> ..\Scripts\python.exe -B scripts\check_delivery_lines.py --counts ...\REPORT-LINES.json --thresholds ...\thresholds.json
actual={'J': 63, 'S': 77, 'F': 7} targets={'J': 19, 'S': 48, 'F': 5}
PASS
exit=0
```

## 7. 复现

```powershell
..\Scripts\python.exe -B scripts\collect_price_receipts.py --out outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01
..\Scripts\python.exe -B scripts\check_config_parity.py --out outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01
..\Scripts\python.exe -B scripts\build_judgment_table.py --matrix runtime\skill-runs\skill-20261210-090629-a78db1ae\outputs\benchmark-matrix.json --thresholds outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\thresholds.json --price-receipts outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\price-receipts.json --out outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01
..\Scripts\python.exe -B scripts\build_delivery_report.py --run outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01 --matrix runtime\skill-runs\skill-20261210-090629-a78db1ae\outputs\benchmark-matrix.json --counts outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\REPORT-LINES.json
..\Scripts\python.exe -B scripts\count_delivery_lines.py --report outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\REPORT.md --html outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\REPORT.html --json outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\REPORT-LINES.json
..\Scripts\python.exe -B scripts\check_delivery_lines.py --counts outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\REPORT-LINES.json --thresholds outputs\competitor-capability-upgrade\20261211-multibrand-rebaseline\run-20261212-01\thresholds.json
```
