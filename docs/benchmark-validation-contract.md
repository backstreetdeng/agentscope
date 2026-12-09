# 竞品对标验收契约（冻结版）

版本：`2026-12-06.1`（代码实现：[utils/benchmark_contract.py](../utils/benchmark_contract.py)）
变更规则：先改本文件与对应单测，再改门禁；门禁只执行本契约，不自行增删门槛。

## 1. 证据等级的唯一事实源

| 项 | 规定 |
|---|---|
| 单元格存储 | 只存 `receipt_id`（字符串或列表），**不存 `source_tier`** |
| 等级计算 | `tier(cell) = max(台账中该格所有回执的等级)`，纯函数、幂等、顺序无关 |
| 台账 | `matrix["evidence"]`：每条含 `id`、`source_kind`、`summary`/`quote`、`published_at` 等 |
| 三方职责 | 模型只写值与回执引用；回填/升级只追加或替换回执；渲染器只读 |
| 同级多条 | 取 `published_at`/`retrieved_at` 最新者为主，其余保留为佐证，不改变等级 |
| 值冲突 | 双边呈现并记冲突卡（`status=conflict/disputed` + note 写两组来源），不择一合并 |
| 禁止动作 | 任何代码不得直接赋值 `source_tier="P0/P1/P2"`；等级变化只能来自回执增删 |

等级判定（`evidence_tier`）：

| 等级 | 判定条件 |
|---|---|
| P0 | `source_kind == "structured"`（工信部/库内款型申报），或正文含 `pz_name`，或来源以 `miit` 开头 |
| P1 | 正文命中官方配置页/官网配置/`oem_config`/`configuration` |
| P2 | 其余联网、知识库、未知来源 |

证据失效（超期、口径不符、实体不符）：从台账删除该回执并写审计记录，等级随 `max` 重算；**不存在“降级到 P2”的动作**。

## 2. 关键配置与硬参数

| 维度类别 | 规则 |
|---|---|
| 硬参数（`category=hard_spec`） | 优先 P0；无 P0 才允许 P1/P2，且必须有取源轨迹 `source_attempts`（P0/P1 逐条 hit/empty/no_field/error） |
| 关键配置（`category=config`） | 必须标 `evidence_origin` 为 `miit` / `oem_config`；P2 降级只允许 `p2_fallback` 且带穷尽证明 |
| P0 豁免 | confirmed 门槛为“≥2 条独立回执，或 P0 公告/库内权威单源”；P0 单源成立 |
| 权威维度 | 销量、政策、价格台账有独立唯一来源校验，不套用双回执 |

## 3. 结论校验：引用与比较分开

- **引用**（单车主语事实）：数字必须落在“该车主”自己的格，且该格回执被结论引用。
- **比较**（多车对照，如 Ray7 12.38 万对 N7 11.99 万）：允许跨车，但句中每个数字必须带归属车型或回执号；归属车型须能自证该数字（本车格或本车已入台账证据）。
- **派生值**（差值/比值/百分比）：允许由“被引用回执的同实体数字”或“比较双方各自格的数字”复算，不要求派生值单独成格。
- **判失败**：数字既不在所引回执的同车格，也没有归属车型能自证；或引用了其他车的回执却未给出该数字的真实归属。
- 不得为了通过而保留真实串绑；跨车同值仍须各自带归属。

## 4. 回归闸门

改动前必须通过：

1. 三轮失败矩阵快照（`tests/fixtures/benchmark_regression/`）的失败项数量不高于基线；
2. 写入顺序无关性：同一格至少 6 种回执写入顺序，最终 `tier` 一致；低等级覆盖高等级必须判失败；
3. `python -m unittest tests.test_benchmark_contract tests.test_benchmark_regression_snapshots`。

只有以上通过后才进行真实跑批。
