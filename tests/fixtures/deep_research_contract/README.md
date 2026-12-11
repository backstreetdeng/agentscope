# 深度调研契约夹具（MKT-003）

本目录只放**离线契约夹具**，不接真实数据库、知识门户、搜索引擎或抓取服务，也不修改生产代码。
契约正文见 [deep-research-contract.md](../../../forecast-engine/share-files/tasks/MKT-003/outputs/deep-research-contract.md)。

## 1. 文件清单

| 文件 | 场景 | 核心验证点 |
|---|---|---|
| `scenario_01_all_hit.json` | 全命中 | DB/KB/公网三层均命中，引用闭环、章节齐全 |
| `scenario_02_db_entity_missing.json` | DB 无该实体 | 返回 candidates、不得静默选择、不得用近似实体顶替 |
| `scenario_03_all_layers_empty_web.json` | 三层全空转联网 | 联网全失败后交付缺口说明，不伪造来源 |
| `scenario_04_rate_limit_timeout.json` | 限流/超时 | DB 429 重试一次后降级，KB 备路不计命中，联网切引擎 |
| `scenario_05_auth_401.json` | 鉴权失败 | DB 401 不盲目重试，KB 重登一次，联网切引擎，整体不中断 |
| `reference_runner.py` | 断言 runner | 自检 fixture 结构；对离线上下文执行断言 |

## 2. fixture 结构

每个 `scenario_*.json` 固定包含：

```json
{
  "schema_version": "deep-research-contract/1.0",
  "scenario": "all_hit",
  "title": "人类可读标题",
  "question": "题面",
  "intent": "quick_fact|comparison|report",
  "depth": "L1|L2|L3",
  "entities": ["题面实体"],
  "mock": {
    "db_search": {"status": "", "calls": 0, "queries": [], "hits": [], "misses": [], "candidates": []},
    "kb_search": {"status": "", "calls": 0, "queries": [], "hits": [], "misses": [], "gateway": {}},
    "unified_search": {"status": "", "calls": 0, "queries": [], "hits": [], "misses": [], "attempts": []},
    "unified_fetch": {"status": "", "calls": 0, "updates": [], "misses": []}
  },
  "expected": {
    "delivery_class": "pass|pass_with_disclosure|gap_deliverable|needs_repair",
    "layer_hits": {"db": 0, "kb": 0, "web": 0},
    "unique_sources": 0,
    "miss_reasons": [],
    "required_report_terms": []
  },
  "assertions": [
    {"id": "ALL-01", "target": "dag", "path": "layer_stats.db.hits", "op": "eq", "expected": 1}
  ]
}
```

字段约定：

- `mock.*.hits`：每个元素是契约中的 EvidenceHit，必含 `layer/source_type/tier/title/locator/as_of/snippet/receipt/entity_id/slot_ids/query/confidence`；
- `mock.*.misses`：必含 `layer/source_type/query/reason`，`reason` 使用代码里的空结果原因词（如 `empty`、`no_entity`、`entity_ambiguous`、`gateway_unavailable:timeout`）；
- `mock.db_search.candidates`：实体未消歧时必须非空，元素含 `id/name/source_table/match/reason`；
- `expected.delivery_class`：契约交付分类，不是代码现有字段，由断言 runner 对照报告验收结果判定；
- `assertions`：每条契约的可执行形式。`target` 只取 `dag`、`report`、`tools`；`path` 支持点路径与 `[*]` 展开。

## 3. 运行自检

```powershell
& "E:\AI\data\envs\helloagent\Scripts\python.exe" -B `
  "E:\AI\data\envs\helloagent\myproject\tests\fixtures\deep_research_contract\reference_runner.py" `
  --self-check
```

通过时输出 `{"self_check": "passed", "errors": []}`。自检只校验夹具结构与内部一致性，不调用生产代码。

## 4. 离线跑通检索 DAG

目标：不接真实源，让 `utils.research_pipeline.run_research(question, use_model=False)` 走完
`n0 → n1 → n2 → n4_kb → n3_db → n5_web → n6_gap → n7_notes`，并断言降级行为。

### 4.1 注入点

| 真实依赖 | 离线替换 | 说明 |
|---|---|---|
| DB 能力调用 | `research_pipeline._call` | 按 `(capability, tool)` 返回 fixture 数据或抛 `CapabilityError` |
| KB 网关主路 | `research_pipeline._gateway_kb_search` | 返回 fixture 的 `kb_search.gateway`，或抛异常触发备路 |
| KB 门户备路 | `research_pipeline._fallback_kb_search` | 返回备路条目；备路不计命中 |
| 联网检索 | `research_pipeline._call("web_search", "unified_search")` | 返回 `{"raw": "<统一检索文本>"}` |
| 网页抓取 | `research_pipeline._call("web_search", "unified_fetch")` | 返回 `{"raw": "<正文>"}` 或含“未取得正文” |
| 模型计划 | `use_model=False` | 走 `research_semantic.rule_plan` 规则兜底 |

### 4.2 示例：场景 04（限流/超时）

```python
import asyncio
from tools.capability_contract import CapabilityError
from utils import research_pipeline as rp

SEARCH_RAW = """【统一检索】engine=searxng | 结果 1 条 | 12ms | 降级=是 | CAPTCHA=是 | 计费=否 | 缓存命中=否

1. 零跑B10 价格权益调整公告
URL: https://example.com/b10-price-rights
摘要: 零跑B10 部分版本提供现金优惠与金融权益。
发布时间: 2026-06-01
"""

async def fake_call(key, tool=None, **payload):
    if key == "price_http":
        raise CapabilityError("http_429_retry_exhausted", "HTTP 429 after retry")
    if key == "web_search" and tool == "unified_search":
        return {"raw": SEARCH_RAW}, 12
    if key == "web_search" and tool == "unified_fetch":
        return {"raw": "零跑B10 部分版本提供现金优惠与金融权益。"}, 8
    return {}, 0

def fake_gateway(*args, **kwargs):
    raise CapabilityError("timeout", "gateway timeout")

def fake_fallback(*args, **kwargs):
    return {"status": "ok", "items": [{"title": "备路结果", "snippet": "不计命中"}]}

rp._call = fake_call
rp._gateway_kb_search = fake_gateway
rp._fallback_kb_search = fake_fallback

result = asyncio.run(rp.run_research("零跑B10 最新价格权益是多少", use_model=False))
```

断言上下文：

```python
context = {
    "dag": result,
    "tools": fixture["mock"],
    "report": {"text": report_text, "validation": {"failures": failures, "disclosures": disclosures}},
}
```

`report_text` 可用确定性 stub 正文 + `deep_research_engine.build_report_markdown` 生成；
`failures/disclosures` 用 `research_report_validation.validate_research_report_full` 得到。
DAG 级断言不依赖模型，报告级断言必须显式提供 stub 正文，不能把“模型没写”当成契约通过。

然后执行：

```powershell
& "E:\AI\data\envs\helloagent\Scripts\python.exe" -B `
  "...\reference_runner.py" `
  --fixture "...\scenario_04_rate_limit_timeout.json" `
  --context "...\context_04.json"
```

### 4.3 每个场景的预期降级

| 场景 | DB | KB | 联网 | DAG 是否中断 | 报告交付分类 |
|---|---|---|---|---|---|
| 01 全命中 | 1 命中 | 1 强命中 | 1 命中 | 否 | `pass` |
| 02 DB 无该实体 | 0 命中，2 候选 | 1 强命中 | 1 命中 | 否 | `pass_with_disclosure`（指标缺口） |
| 03 三层全空 | 0 命中 | 0 命中 | 5 引擎全失败 | 否 | `gap_deliverable`（缺口报告） |
| 04 限流/超时 | 429 重试后 0 命中 | 网关超时，备路 1 条不计 | 第 3 引擎命中 1 | 否 | `pass_with_disclosure` |
| 05 鉴权 401 | 401，0 重试 | 401 后重登成功 1 命中 | 第 2 引擎命中 1 | 否 | `pass_with_disclosure` |

## 5. 断言算子

`reference_runner.py` 支持：

| op | 语义 |
|---|---|
| `eq` / `ne` | 单值相等/不等 |
| `gte` / `lte` | 数值比较 |
| `length_eq` / `length_gte` | 列表/字符串长度 |
| `contains` / `not_contains` | 字符串子串或列表成员 |
| `regex` / `not_regex` | 正则命中/不命中 |
| `all_true` | 展开后的值全为 `true` |
| `non_empty` / `empty` | 非空/空 |
| `set_eq` | 展开后的集合相等 |
| `all_in` / `any_in` | 全部/任一属于给定集合 |

## 6. 边界与纪律

- 夹具只使用示例 URL（`example.com`）和虚构回执，不含真实凭据、内部销量、问卷或访谈数据。
- 不把夹具中的数字写进生产报告、口径或结论；它们只用于断言降级路径。
- 不复用真实 run 目录；上下文 JSON 建议写入 `temp/<YYYYMMDD>-deep-research-contract/`。
- 生产代码（`app.py`、`utils/research_pipeline.py`、`utils/deep_research_engine.py`）由另一会话修改，本目录不触碰。
- 不提交、不推送；夹具与文档通过工作区文件交付。
