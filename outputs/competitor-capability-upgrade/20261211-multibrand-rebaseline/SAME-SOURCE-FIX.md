# MD/HTML 分叉修复记录（SAME-SOURCE-FIX）

> 任务：20261211 多品牌重定基 · 第 1 件事
> 范围：只修 `l0-sample` 的渲染分叉；不改 validate 阈值、不改其它代码、不取证、不写库。
> 日期：2026-12-11

## 1. 症状（用户报告）

同一份数据字典生成的 `l0-sample.md` 与 `l0-sample.html` 数字不一致（MD 为银河TT n=132 / 中位 14.00，HTML 为 n=96 / 中位 14.25），且落地价一侧有中档、另一侧全空。

## 2. 复核结果（先说结论，再说证据）

**分叉确实存在，但根因不是“有人改数字”，而是“两条独立渲染路径”。**

| 检查 | 结果 | 证据 |
|---|---|---|
| 是否存在第二条渲染路径 | **是** | 仓库内没有持久化的 l0 渲染脚本；MD 由一次性临时脚本直接写，HTML 由另一条路径转换，20:31 的临时脚本未落盘 |
| 备份对里的数字 | 两侧均为 132 / 14.00 | `evidence/pre-fix/l0-sample.md`、`.html`（17:18/20:31 版本） |
| 用户看到的 96 / 14.25 | **无法再取** | 该版本已被 20:31 重生成覆盖，且两文件均未纳入 Git（`git log` 为空），无法回溯 |
| 仍然可复现的分叉 | **有，且是硬伤** | 备份 MD 第 101–104 行把 §3 配置表整行写成 Python list 字面量 `['高通骁龙8295P', 'ADiGO 7.0', …]`；HTML 侧为正常单元格。银河TT 的 HUD 在 MD 里是空串、HTML 里是 `无回执` |
| 落地价差异 | 备份里两侧都有三档估算 | 与用户看到的“一有一档一全空”不一致，说明用户看到的是更早的 HTML 快照 |

结论：**问题定性为“缺乏单一数据源 + 无同源校验”，不是数据错。** 修复必须同时做两件事：把渲染收敛到一条路径；在装配环节加数字一致性门禁，让下一次分叉直接失败而不是静默通过。

## 3. 改动清单

| 文件 | 类型 | 作用 |
|---|---|---|
| `utils/same_source_report.py` | 新增 | 同源工具：`html_to_text`、`normalize_text`、`numeric_tokens`（`\d+(?:\.\d+)?%?`）、`compare_rendered`、`assert_same_source`、`markdown_to_html`、`SameSourceError`、`MARKER` |
| `scripts/build_multibrand_sample.py` | 新增 | 唯一渲染入口：读 `sample-data.json` → `render_markdown` → `markdown_to_html` → `assert_same_source` → 写 `l0-sample.md/html`；支持 `--check-only`；不一致退出码 1 |
| `outputs/competitor-capability-upgrade/20261210-multibrand/sample-data.json` | 新增 | 单一数据字典（价格三列 + estimate 三档 + 配置 + 标签 + 边界），MD/HTML 都从它渲染 |
| `tests/test_same_source_report.py` | 新增 | 4 个用例：成对通过、手改 HTML 失败、异常信息含“仅 MD 有”、`<head>/<style>` 内数字被忽略 |
| `utils/benchmark_stage_cli.py`（`_assemble_stage`） | 修改 | 装配成功后若 `outputs/benchmark-report.html` 存在，调用 `assert_same_source`；失败抛 `SystemExit("装配失败（MD/HTML 不同源）：…")`，让 assemble 直接失败 |

设计取舍：
- **只比数字 token，不比全文字符串**：排版、空格、HTML 标签差异不该阻断交付，数字不一致才是硬伤。
- **归一化**：MD 侧去掉链接目标、有序列表前缀（`1.`）、强调符；HTML 侧先去 `<head>/<style>/<script>` 再抽文本。否则列表序号会被当成“多出来的数字”。
- **不引入新依赖**：纯标准库，`markdown_to_html` 只覆盖本项目实际用到的语法（标题/段落/列表/引用/管道表格/粗体/行内代码/链接）。

## 4. 验证输出（实测）

```
python scripts/build_multibrand_sample.py --check-only
{
  "passed": true,
  "md_total": 373,
  "html_total": 373,
  "md_only": {},
  "html_only": {}
}
```

| 项 | 值 |
|---|---|
| 数字 token 数 | MD 373 / HTML 373，两侧差集为空 |
| 关键数字对齐 | 两侧均含 `n=132`、`14.00`、`15.48`；均不含 `14.25`、`n=96` |
| 格式修复 | §3 配置表恢复为正常单元格（不再有 Python list 字面量）；§2.5 标题独立成节 |
| 越界检查 | 未改 `validate_matrix`、未改阈值、未动矩阵与数据库 |

产物哈希（SHA256 前 16 位）：

| 文件 | 哈希 | 说明 |
|---|---|---|
| `20261210-multibrand/l0-sample.md` | `A93322D603BFCA9C` | 修复后 |
| `20261210-multibrand/l0-sample.html` | `158535006AE3C7D7` | 修复后 |
| `evidence/pre-fix/l0-sample.md` | `749747601E0048FE` | 修复前备份（17:18/20:31） |
| `evidence/pre-fix/l0-sample.html` | `28FF4556558878AF` | 修复前备份 |

## 5. 回滚方法

1. 把 `evidence/pre-fix/l0-sample.md`、`l0-sample.html` 复制回 `outputs/competitor-capability-upgrade/20261210-multibrand/`，覆盖即可回到修复前状态。
2. 若要撤掉门禁：删除 `utils/same_source_report.py`、`scripts/build_multibrand_sample.py` 与 `tests/test_same_source_report.py`，并回退 `utils/benchmark_stage_cli.py::_assemble_stage` 中新增的 3 行校验。
3. 备份目录不随 20261210 清理，保留到本轮专题收口。

## 6. 未覆盖与本轮不做

- 未把该门禁接入其它报告产物（月报、深度研报）；本轮只覆盖 `benchmark-report.html`，扩面需另行确认。
- 未改 HTML 样式与版式；只保证数字同源。
- 未补 `96 / 14.25` 那一版的历史证据（无 Git 历史、已被覆盖），因此无法逐字对比旧分叉，只能证明“分叉机制存在且已封堵”。
