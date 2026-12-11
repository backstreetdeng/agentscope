# 影子运行周期化方案（2026-12-14，2026-12-12 已授权创建）

结论：脚本已具备周期执行条件（参数化月份/视界、幂等、带哈希与索引）；**计划任务已于 2026-12-12 创建并首跑成功**，记录见 §8。

## 1. 运行对象

- 脚本：`experiments/2026-12-national-multifactor/backtests/stage6b_shadow_cycle.py`
- 输入（只读）：`outputs/forecast_base.csv`、`outputs/province_forecast_base.csv`、
  `CHRONOS-016/outputs/delivery_national_multihorizon_20261211.csv`、
  `CHRONOS-017/outputs/delivery_province_multihorizon_20261211.csv`
- 输出：`CHRONOS-016/outputs/shadow/shadow_<YYYY-MM>.{json,md}` + `shadow_index.csv`
- 退出码：0 成功；2 输入缺失/月或视界不存在；1 其他错误。

## 2. 建议频率与触发

| 方式 | 触发 | 命令 | 备注 |
|---|---|---|---|
| Windows 计划任务（推荐） | 每月 2 日 09:00，或交付文件更新后手动 | 见 §3 | 需用户授权创建/修改计划任务 |
| 手工兜底 | 每次交付刷新后 | 同上 | 当前已验证可手动执行 |

视界与目标月必须成对选择（交付文件只含 4 个标准目标）：

| horizon | 目标月（cutoff 2026-11） |
|---|---|
| 1 | 2026-12 |
| 3 | 2027-02 |
| 6 | 2027-05 |
| 12 | 2027-11 |

交付刷新后，目标月随之顺延；脚本不会自动推断，需在计划任务参数或包装脚本中更新。

## 3. 计划任务命令（待授权，未执行）

```powershell
$py = 'E:\AI\data\envs\helloagent\Scripts\python.exe'
$fe = 'E:\AI\data\envs\helloagent\myproject\forecast-engine'
$log = Join-Path $fe 'logs\shadow_cycle.log'
$cmd = "& '$py' -B '$fe\experiments\2026-12-national-multifactor\backtests\stage6b_shadow_cycle.py' --month 2026-12 --horizon 1 *>> '$log'"
schtasks /Create /TN "FORECAST_ShadowCycle" /SC MONTHLY /D 2 /ST 09:00 /TR "powershell -NoProfile -Command `"$cmd`"" /F
```

- 回滚：`schtasks /Delete /TN "FORECAST_ShadowCycle" /F`
- 不修改 7860/8808、不改生产链路、不写库；只新增计划任务与日志文件。

## 4. 幂等与可重复性（已验证）

- 2027-02 h3 连跑两次：数值完全一致，`shadow_index.csv` 仍为 2 行（按 month+horizon 替换，不追加重复）。
- 2027-02 h3 结果：生产全国 1,459,182 / B0 1,303,001（−10.70%）；省级生产合计 1,459,182 /
  A 1,149,327（−21.23%）/ P1 1,383,111（−5.21%）。差值为模型差异，不是精度结论。
- 每次运行记录输入文件 sha256 前 16 位；交付文件不变时 sha 不变，可用于判断“运行了但输入没更新”。

## 5. 失败处理

1. 退出码 2：不重试，标记「输入缺失/月视界不存在」，检查交付文件是否刷新。
2. 退出码 1：最多重试 1 次；仍失败则保留日志并在 `shadow/` 写 `shadow_<month>.error.txt`（人工介入）。
3. 交付文件 sha256 连续 2 个月未变：在索引中标记 stale（需人工确认生产交付是否停更），不静默视为成功。

## 6. 授权与验收

- [x] 用户授权创建计划任务 `FORECAST_ShadowCycle`（2026-12-12）
- [x] 首次手动运行核对：`shadow_index.csv` 仍 2 行（按 month+horizon 替换）、JSON schema v1、
      日志有退出码 0
- [x] 不再修改生产配置；如需告警渠道（邮件/IM）另立需求

## 7. 证据

- 脚本：`stage6b_shadow_cycle.py`（2026-12-11 版）
- 包装脚本：`scripts/run_shadow_cycle.ps1`（固定 2026-12/h1，日志追加 `forecast-engine/logs/shadow_cycle.log`）
- 运行证据：`shadow/shadow_2026-12.json`、`shadow/shadow_2027-02.json`、`shadow_index.csv`
- 本方案文件：`outputs/shadow_cycle_schedule_plan_20261214.md`

## 8. 已创建任务记录（2026-12-12）

- 任务名：`\FORECAST_ShadowCycle`（Windows 任务计划程序无独立数值 ID，以任务名标识）
- 触发器：每月 2 日 09:00；状态 Ready；下次执行 **2027-01-02 09:00**
- 动作：`powershell -NoProfile -ExecutionPolicy Bypass -File ...\scripts\run_shadow_cycle.ps1`
- 手动触发：2026-12-12 01:01:55，Last Result=0；`shadow_index.csv` mtime 更新且仍为 2 行
- 限制：目标月/视界按本方案固定为 2026-12/h1；交付刷新后需更新包装脚本参数，脚本不自动推断。
- 回滚：`schtasks /Delete /TN FORECAST_ShadowCycle /F`
