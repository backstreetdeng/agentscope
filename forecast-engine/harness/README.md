# Harness 最小件使用说明

三个只读脚本，对应 2026-12-11 `outputs/harness_assessment_20261211.md` 的最小方案：
运行清单、交付门禁、固定回归集。不替代业务执行、不重算预测、不写业务数据、不新增依赖。

工作目录：`forecast-engine/`；Python：`E:\AI\data\envs\helloagent\Scripts\python.exe`。

## 1. run_manifest.py — 运行清单

```powershell
$PY = 'E:\AI\data\envs\helloagent\Scripts\python.exe'
& $PY -B harness/run_manifest.py --task CHRONOS-016
& $PY -B harness/run_manifest.py --task CHRONOS-017
& $PY -B harness/run_manifest.py --task CHRONOS-016 --print   # 只打印不落盘
```

- 输入：`share-files/tasks/<task>/outputs/` 下既有交付 JSON/CSV、回测 JSON、协调 JSON、冻结文档。
- 输出：`share-files/tasks/<task>/outputs/run_manifest_<run_id>.json`（可用 `--out` 覆盖）。
- 字段：`run_id`、`git_commit`/`head_commit`、`models`（名称/版本/特征/参数哈希）、
  `config_sha256`、`training`、`test`、`backtest_window`、`metrics`（逐视界 WAPE/MAE/RMSE/Bias%）、
  `artifacts`（路径 + sha256 + 字节数）、`environment`。
- 退出码：`0` 成功；`2` 输入缺失或解析失败。
- 不修改任何输入文件；同一输入重复生成的 manifest 除 `generated_at`/`head_commit` 外应一致。

## 2. gates.py — 交付门禁

```powershell
& $PY -B harness/gates.py                 # 人读输出，PASS/FAIL 逐项
& $PY -B harness/gates.py --json          # 机器可读
& $PY -B harness/gates.py --tasks-dir <交付副本目录>   # 校验副本/坏样例
```

- 检查项：
  - G1 数据截止一致（全国/省级交付与回测的 `data_cutoff`）
  - G2 指标齐全（全国 N0/B0、省级 P0/P1 × h1/3/6/12 的 WAPE/MAE/RMSE/Bias%）
  - G3 恒等式（省级 A 每视界加总 = 全国锚，容差 max(5 辆, 0.05%)）
  - G4 产物区分度（全国/省级交付哈希不同；N0 与 B0 的 h1 值不同）
  - G5 口径冻结可追溯（冻结文档含 `four_class_v2`/`2022-03`/`含增程`，交付口径一致）
  - G6 受限省标记（31 省 × 4 视界，受限恰为上海/宁夏/青海/西藏）
  - G7 产物哈希唯一（交付/回测/协调/冻结文档互不相同）
- 输出：`--out` 可存 JSON；默认仅打印。
- 退出码：`0` 全部通过；`1` 有阻断失败；`2` 输入缺失。

## 3. regression.py — 固定回归集

```powershell
& $PY -B harness/regression.py
& $PY -B harness/regression.py --skip-service --skip-8808   # CI/无服务环境
```

- 步骤：
  - R2 哈希基线：Chronos-2 权重 2 项、数据 2 项、生产三情景 1 项、省层 1 项、CHRONOS-010 2 项。
  - R1 接口契约：`python -m unittest tests.test_forecast_results_api`。
  - R4 页面冒烟：HTTP 读取 `/forecast-engine-view` 与 `/assets/forecast-engine.js`，
    检查多视界区块、数据截止、`renderMultiHorizon`；服务未运行记 `skip`，不算失败。
  - R-8808：`/health`；未运行记 `skip`。
- 输出：`outputs/regression/regression_<timestamp>.json`（git 忽略）。
- 退出码：`0` 无失败；`1` 存在 `fail`。

## 4. 典型用法

- 每次交付前：`run_manifest.py` 生成清单 → `gates.py` 通过 → `regression.py` 全绿，再更新 TASK/TASKS。
- 只改文档时：至少跑 `gates.py`（数据口径未动也应保持通过）。
- 校验坏样例：把交付文件复制到临时目录并人为改坏（如 `data_cutoff` 改 2026-10），
  用 `--tasks-dir` 指向该目录，预期 `G1` 失败、退出码 1。

## 5. 边界

- 脚本只读；不联网、不写数据库、不改生产链路与页面。
- 哈希基线来自 2026-12-11 R2 记录；生产重新生成后需按新记录更新 `BASELINE`。
- 页面检查是 HTTP 冒烟，不等于视觉验收；视觉验收仍用 Playwright/浏览器截图。
