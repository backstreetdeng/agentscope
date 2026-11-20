# 增换购验证收口清理记录（CHRONOS-008）

- 清理日期：2026-11-20
- 范围：`forecast-engine/share-files/tasks/CHRONOS-008/` 及工作区根目录的临时文件
- 前提结论：流向矩阵（T023）24 格 0 格达标（平均 −0.12pp）；增换购/首购占比（T024）48 格中份额 0、总量仅 3（全在覆盖率校正方案 B）。**增换购数据不进模型特征**，本目录转为证据归档。

---

## 一、盘点（清理前）

### 1. 代码脚本

| 位置 | 文件 | 说明 | 处理 |
|---|---|---|---|
| `CHRONOS-008/tools/`（平铺） | `replacement_flow_compress.py`、`replacement_flow_feature_test.py`、`replacement_share_feature_test.py` | 本轮验证实际使用的 3 个脚本 | `git mv` 到 `tools/replacement/`，并把数据路径改为可配置 |
| `Temp/` | `replacement_demand_test.py`、`replacement_variants.py`、`replacement_synthetic.py` | 被 `CHRONOS-007/outputs/replacement/REPORT.md` 引用 | **清理前已不在工作区**（`Temp/` 目录已不存在），无文件可删；REPORT.md 保留原文不改 |
| 工作区根目录 | `_tmp_accept.py`、`_tmp_provcheck.py`、`_tmp_cov.py`、`_tmp_chk2.py` | 一次性核对脚本 | 清理前已删 |
| 工作区根目录 | `_tmp_dbinv.py` | 数据库盘点脚本 | 本次删除 |
| `helloagent/temp/` | 约 60 个 probe / db_check 脚本 | 经 grep（`增换购｜replacement｜catarc`）确认与增换购无关 | 未动 |

### 2. 数据库

2026-11-20 在线核验（`user_insight_loader @ 192.168.3.146:5432/vectordb`）：

- 库内 BASE TABLE 共 **46 张**，分布在 `bci` / `external_data` / `miit` / `public` / `user_insight` 五个 schema；
- 按 `%replacement%`、`%catarc%`、`%swap%`、`%xchange%`、`%chronos008%`、`%trade_in%`、`%tradein%`、`%oldfornew%` 匹配：**0 张**匹配表；
- 无增换购专属 schema，也无临时表/暂存表；
- 静态证据：3 个脚本全部 `conn.set_session(readonly=True)`，只对 `public.forecast_province_powertrain_monthly` 发 SELECT，源码中无 CREATE / INSERT / COPY / TRUNCATE。

**结论：增换购数据从未落库，不存在需要删除的表、schema 或行。**

### 3. 中间产物与缓存（清理前）

| 项目 | 位置 | 体积 |
|---|---|---|
| `__pycache__`（7 个 pyc） | `CHRONOS-008/tools/` | 已删（体积未记录） |
| 运行日志 | `CHRONOS-008/outputs/_flow_test_run.log`、`_share_test_run.log` | 已删（体积未记录） |
| `__pycache__`（3 个 pyc） | `CHRONOS-008/tools/replacement/` | 73,678 B |
| 离线复现产物 | `helloagent/_repro_flow/`（7,171 B）、`_repro_flow2/`（7,179 B）、`_repro_share/`（13,878 B） | 28,228 B |
| 联库复现产物 | `helloagent/_repro_db_flow/`（7,176 B）、`_repro_db_share/`（13,871 B） | 21,047 B |
| 盘点脚本 | `helloagent/_tmp_dbinv.py` | 1,783 B |

---

## 二、删除清单（本次）

| 对象 | 体积 | 原因 |
|---|---|---|
| `CHRONOS-008/tools/replacement/__pycache__/`（3 个 pyc） | 73,678 B | 字节码缓存，可再生成 |
| `helloagent/_repro_flow/` | 7,171 B | 一次复现输出，数字已记入本文件 |
| `helloagent/_repro_flow2/` | 7,179 B | 重复运行产生，内容与上一次一致 |
| `helloagent/_repro_share/` | 13,878 B | 一次复现输出，数字已记入本文件 |
| `helloagent/_repro_db_flow/` | 7,176 B | 联库复现输出，数字已记入本文件 |
| `helloagent/_repro_db_share/` | 13,871 B | 联库复现输出，数字已记入本文件 |
| `helloagent/_tmp_dbinv.py` | 1,783 B | 一次性盘点脚本 |
| **合计** | **124,736 B（约 122 KB）** | |

此前已删、体积未记录的：`tools/__pycache__/`（7 个 pyc）、`outputs/_flow_test_run.log`、`outputs/_share_test_run.log`、根目录 `_tmp_accept.py` / `_tmp_provcheck.py` / `_tmp_cov.py` / `_tmp_chk2.py`。

**未删除**：`CHRONOS-007/outputs/replacement/`（9 个未跟踪文件，前置阶段产物，属他人未提交改动，按约定不动）；用户目录 `C:\Users\legio\WorkBuddy\...\catarc-sales\` 下的源 CSV 与采集脚本（仓库外，源数据不在清理范围）。

---

## 三、保留清单（最小证据集）

### 脚本 — `CHRONOS-008/tools/replacement/`

| 文件 | 用途 |
|---|---|
| `replacement_flow_feature_test.py` | T023 流向矩阵特征测试（全国 + 五省 × h=1/3/6/12） |
| `replacement_share_feature_test.py` | T024 增换购/首购占比特征测试（A 后段稳定段、B 覆盖率校正） |
| `replacement_flow_compress.py` | 压缩粒度评估（A–H 八层，推荐 D 档） |

### 结论产物 — `CHRONOS-008/outputs/replacement/`

| 文件 | 内容 |
|---|---|
| `replacement_flow_feature_test.md` | 流向矩阵结论文档 |
| `replacement_flow_feature_cells.csv` / `replacement_flow_feature_summary.json` | 逐格结果与汇总 |
| `replacement_share_feature_test.md` | 首购占比结论文档 |
| `replacement_share_feature_cells.csv` / `replacement_share_feature_summary.json` | 逐格结果与汇总 |
| `replacement_flow_compression.md` | 压缩评估结论文档 |
| `CLEANUP.md` | 本清理记录 |

---

## 四、如何复现

环境：Python 3.11 + `pandas` / `lightgbm` / `psycopg2`；仓库根 `.env` 提供 `USER_INSIGHT_LOADER_USER` / `USER_INSIGHT_LOADER_PASSWORD`（数据库 `192.168.3.146:5432/vectordb`，与其他 CHRONOS-008 脚本一致）。

```bash
cd myproject

# 1) 流向矩阵（抽全国 + 陕西；去掉 --targets 即全表 6 目标）
python forecast-engine/share-files/tasks/CHRONOS-008/tools/replacement/replacement_flow_feature_test.py \
  --targets 全国,陕西 --out-dir <任意输出目录>

# 2) 增换购/首购占比
python forecast-engine/share-files/tasks/CHRONOS-008/tools/replacement/replacement_share_feature_test.py \
  --targets 全国,陕西 --out-dir <任意输出目录>

# 3) 压缩评估（2026-10）
python forecast-engine/share-files/tasks/CHRONOS-008/tools/replacement/replacement_flow_compress.py --month 2026-10
```

可配置参数：

- 增换购 D 档 CSV：`--flow-csv <路径>`，或环境变量 `REPLACEMENT_CSV`；默认 `C:\Users\legio\WorkBuddy\2026-11-19-11-07-28\catarc-sales\增换购_5年全量_2022-01至2026-10.csv`（脚本内已无常量 Temp 路径）。
- 输出目录：`--out-dir`，默认 `CHRONOS-008/outputs/replacement/`。
- 目标范围：`--targets 全国,陕西`。
- 断网离线模式：`--offline-csv forecast-engine/data/province_monthly_five_class.csv` 可替代数据库。注意该 CSV 是较早快照，省级数字与本次报告不完全一致（见下）。

---

## 五、交错验证结果（2026-11-20，同一源数据重跑）

联库重跑（与报告产出同一数据源），抽全国 h=1 与陕西：

| 指标 | 报告值 | 复现值 | 一致性 |
|---|---|---|---|
| 流向 全国 h=1 WAPE（base→flow） | 12.30 → 11.35，−0.95 | 12.30 → 11.35，−0.95 | 完全一致 |
| 流向 全国 h=3 / h=6 / h=12 | −0.69 / −0.47 / +0.24 | −0.69 / −0.47 / +0.24 | 完全一致 |
| 流向 陕西 h=1 | 14.33 → 14.84，+0.51 | 14.33 → 14.84，+0.51 | 完全一致 |
| 流向 陕西 h=3 / h=6 / h=12 | +0.69 / −1.24 / +0.01 | +0.69 / −1.24 / +0.01 | 完全一致 |
| 占比 全国 A h=1 | +0.02 | +0.02 | 完全一致 |
| 占比 全国 B h=1 / h=3 / h=6 / h=12 | +1.24 / −0.42 / −0.87 / +1.47 | +1.24 / −0.42 / −0.87 / +1.47 | 完全一致 |
| 占比 陕西 B h=1 | −1.72 | −1.72 | 完全一致 |
| 压缩 2026-10：D 档行/月 | 13,282 | 13,282 | 完全一致 |
| 压缩 2026-10：D 档体积 | 0.87 MB | 0.87 MB | 完全一致 |
| 压缩 2026-10：数量合计（守恒） | 1,598,805 | 1,598,805 | 完全一致 |
| 压缩：E / F / H 行每 | 8,614 / 495 / 1 | 8,614 / 495 / 1 | 完全一致 |
| 压缩：同省行占比 / 量占比 | 7.4% / 89.3% | 7.4% / 89.3% | 完全一致 |

复现判据与报告一致：抽检 8 个流向格 `pass_total = 0`；占比 A 方案 8 格 0 通过、B 方案 8 格 1 通过（陕西 B h=6，−1.09，与报告同一格），结论"不进模型特征"不变。

备注：曾用本地 `province_monthly_five_class.csv` 离线复现，全国 h=1 精确一致，省级 h=1 出现偏差（如陕西 −0.04 而报告 +0.51）。已核对陕西近 24 个月分动力合计与库表完全一致，偏差来自更早月份的历史版本；改用数据库重跑后全部对齐。故离线 CSV 仅作应急手段，权威复现以联库为准。

---

## 六、数据库残留

无。核验时间 2026-11-20，匹配 0 张表（详见第一节第 2 条）；3 个脚本均为只读会话，无任何写入语句。
