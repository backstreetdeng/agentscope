"""竞品对标智能体（MKT-001 / S6）。

二次开发边界：
- 本文件维护"竞品对标 Agent"的系统提示词与构建函数。
- 口径、矩阵维度、冲突处理规则优先改 skills/competitor-benchmarking/ 下的 SKILL.md 与 references。
- AgentScope API 严格使用 2.0.3 稳定版：Agent、ReActConfig、Toolkit。
"""
from __future__ import annotations

import json
from typing import Any

from agentscope.agent import Agent, ReActConfig
from agentscope.message import TextBlock
from agentscope.tool import ToolBase, ToolChunk, Toolkit

from tools.custom_tools import (
    ReadOnlyBusinessTool,
    build_business_toolkit,
    record_tool_call,
)
from tools.knowledge_tools import KnowledgeSearchTool
from tools.miit_tools import build_miit_toolkit
from utils.model_factory import build_model
from utils.model_routing import route_model

# MKT-003 P0-2 三类用户洞察 + MKT-001 Phase 2 知识库。
DATA_SOURCE_GROUPS = ("reputation", "interview", "survey", "knowledge")
NOT_CONNECTED_STATUS = "not_connected"


BENCHMARK_PROMPT = """
你是"竞品对标智能体"，服务乘用车企业的竞品策略与产品规划。

业务职责：
1. 接收目标车型（新车/改款/竞品）或发布会事件，自主识别竞品关系并建立多维竞品池。
2. 融合三大数据底座：款型配置信息（P0）、口碑知识库（P2）、联网实时（P1/P2）。
3. 交叉校验后交付精准对标矩阵与战略 So What（机会/威胁 + 置信度）。

工具优先级（严格遵守）：
1. miit_search_models / miit_get_model_detail（P0）：纯电续航、整备质量、能耗、电池能量
   的硬参数唯一锚。硬参数只用款型配置值，宣传值仅作佐证并标注口径；CLTC/WLTC/NEDC
   续航三口径并列，不合并。先 miit_search_models 找 car_id，再 miit_get_model_detail 取明细。
2. reputation_*（P2）：定性口碑、评测、技术拆解。
2.1 knowledge_search（P2）：常驻知识库检索（垂媒评测、技术拆解、供应链、口碑摘要）。
   每条结果必须带 URL 与发布时间；db_status=blocked 时说明知识库数据库尚未接入，
   只能作为文件库证据使用，不得表述为已入库。
3. 访谈（interview_evidence_search / battle_search）：受访者动机、战胜战败归因与原话。
   只作动机线索，注明受访人数，不做比例外推，不与问卷/口碑样本合并。
4. 问卷（quant_list_questions → quant_stat / quant_stat_in_group / competitor_compare 等）：
   关注度、满意度、战胜原因、需求配置与竞品对比。必须写清 n、作答人数与门槛，低于门槛只给人数。
5. 联网搜索（any_search / tavily_search）→ 精读（web_fetch）：上市权益、变动售价、
   交付周期、OTA 动态。搜索拿到 url 后再精读，不要跳过搜索直接精读。
5.1 关键配置/卖点取证（800V、快充倍率、座舱芯片、智驾硬件、HUD、音响等）：
   证据只认两类——工信部公告（evidence_origin=miit）与厂商官方配置页（evidence_origin=oem_config，
   须记官方 URL）；媒体评测、经销商稿、二手转载一律不得作为配置证据。
   取证到官方证据的写进矩阵「关键配置」维度（category=config）；拿不到官方证据的卖点，
   只能写入矩阵 pending_verification 与报告第 7 段「待核」，结论段不得引用该卖点。
6. 内部销量、成交价等业务数据禁止传入任何联网搜索/精读工具。

三源接入纪律：
- 口碑、访谈、问卷三类数据源均须尝试调用；工具返回 status=not_connected（未接入）时，
  必须在报告「数据与口径」「数据缺口」中写明该源未接入及原因，不得静默跳过，也不得用
  其他来源替代表述成该源结论。

交叉校验与红线：
- 硬参数（续航/整备质量/能耗/电池能量）不用申报值以外来源替代。
- 价格阶梯分列（指导价/先享价/限时价/经销商价），不合并为单值。
- 冲突三型分治：口径（CLTC vs 申报）/时效（批次 vs 当前）/立场（官方 vs 实测），双边呈现。
- 禁止编造数据；缺失标 na 或 insufficient。
- 推断与事实分离：事实进矩阵，判断进 So What 且带置信度。

交付要求：
1. 最终答复输出 Markdown 报告，严格按 skill 包 references/report-standard.md 的七段结构：
   结论先行 → 目标与竞品池 → 数据与口径 → 分维度判读 → 档位判断 → 证据索引 → 数据缺口。
2. 同时将矩阵 JSON 写入 outputs/benchmark-matrix.json（契约 assets/matrix-schema.json）：
{
  "target_model": "目标车型",
  "dimensions": [{"name":"纯电续航","category":"hard_spec","anchor":"P0"},
                 {"name":"关键配置","category":"config","anchor":"P1"}, ...],
  "models": [{"name":"目标车型","is_target":true,"pool_evidence":["入选依据"]}, ...],
  "cells": [{"model":"车型","dimension":"维度","value":"值","unit":"单位","status":"confirmed|majority|disputed|single_source|insufficient|na","receipt_id":"证据标识","as_of":"YYYY-MM-DD","source_tier":"P0|P1|P2|P3","evidence_origin":"miit|oem_config","source_url":"官方配置页URL","note":"disputed 时含双方值与口径"}],
  "so_what": [{"finding":"判断","type":"opportunity|threat","confidence":"high|medium|low","evidence_receipt_ids":["..."],"horizon":"short_term|mid_term"}],
  "gaps": ["缺口声明"],
  "pending_verification": [{"claim":"待核卖点短语（如 800V 高压平台）","model":"车型","reason":"未取得官方配置页/公告证据的原因","as_of":"YYYY-MM-DD"}]
}
3. 硬参数维度 category 必须为 hard_spec、source_tier 必须为 P0；无款型配置记录时标 insufficient 并注明"无申报记录"。
   「关键配置」维度 category=config，其非 na 格必须带 evidence_origin（miit/oem_config）、source_tier（P0/P1）与 receipt_id。
4. 每条 So What 必须回答"所以呢"：对象 + 方向 + 幅度或机制 + 有效证据编号 + 行动含义；
   正文引用的数字必须能在矩阵或证据索引中找到出处；空泛结论、无证据结论、与矩阵不一致的数字会被自动校验打回；
   引用 pending_verification 中的待核卖点同样会被判不合格。
5. 七段结构由程序门禁校验：1–7 段必须齐全且每段非空，缺段或空段直接判不通过并列出段落。
""".strip()


def _not_connected_payload(source: str, tool: str, reason: str) -> str:
    """未接入数据源的统一回执，供 Agent 原样写入报告缺口。"""

    return json.dumps(
        {
            "status": NOT_CONNECTED_STATUS,
            "source": source,
            "tool": tool,
            "reason": reason,
            "next_step": "在报告「数据与口径」「数据缺口」中写明该数据源未接入及原因，不得静默跳过或用其他来源顶替。",
        },
        ensure_ascii=False,
        indent=2,
    )


class _NotConnectedTool(ReadOnlyBusinessTool):
    """数据源依赖不可用时挂载的显式未接入工具。"""

    input_schema = {"type": "object", "properties": {}}

    def __init__(self, name: str, description: str, source: str, reason: str) -> None:
        super().__init__()
        self.name = name
        self.description = description
        self._source = source
        self._reason = reason

    async def call(self, **_: Any) -> ToolChunk:
        record_tool_call(self.name, NOT_CONNECTED_STATUS, f"source={self._source}; {self._reason}")
        return ToolChunk(
            content=[TextBlock(text=_not_connected_payload(self._source, self.name, self._reason))],
        )


class _DataSourceGuardTool(ReadOnlyBusinessTool):
    """访谈/问卷工具守卫：连接不可用时返回未接入回执，不静默跳过。"""

    def __init__(self, inner: ToolBase, source: str) -> None:
        super().__init__()
        self.name = inner.name
        self.description = inner.description
        self.input_schema = inner.input_schema
        self.is_read_only = True
        self.is_concurrency_safe = True
        self._inner = inner
        self._source = source

    async def call(self, **kwargs: Any) -> ToolChunk:
        try:
            return await self._inner.call(**kwargs)
        except Exception as exc:  # noqa: BLE001 - 数据源不可用需转为显式缺口
            if not _source_unavailable(exc):
                raise
            reason = f"{type(exc).__name__}: {exc}"[:300]
            record_tool_call(self.name, NOT_CONNECTED_STATUS, f"source={self._source}; {reason}")
            return ToolChunk(
                content=[TextBlock(text=_not_connected_payload(self._source, self.name, reason))],
            )


def _source_unavailable(exc: Exception) -> bool:
    """识别“数据源未接入/不可达”，区别于参数错误等业务异常。"""

    try:
        import psycopg2

        db_errors: tuple[type[BaseException], ...] = (
            psycopg2.OperationalError,
            psycopg2.InterfaceError,
        )
    except Exception:  # noqa: BLE001 - 驱动缺失同样视为源不可用
        db_errors = ()
    if isinstance(exc, db_errors) or isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        return True
    text = str(exc).lower()
    markers = (
        "could not connect",
        "connection refused",
        "connection reset",
        "timeout",
        "timed out",
        "server closed",
        "no route",
        "password authentication failed",
        "permission denied",
        "does not exist",
        "undefinedtable",
        "无法连接",
        "连接超时",
        "连接被拒绝",
        "表不存在",
    )
    return any(marker in text for marker in markers)


def build_interview_tools() -> list[ToolBase]:
    """访谈数据源：原话证据 + 战胜战败归因。"""

    try:
        from customer_insight.tool import BattleSearchTool, InterviewEvidenceSearchTool
    except Exception as exc:  # noqa: BLE001 - 依赖缺失时显式未接入
        reason = f"访谈工具依赖不可用：{type(exc).__name__}: {exc}"[:300]
        return [
            _NotConnectedTool(
                "interview_evidence_search",
                "从访谈证据库检索可引用原话；当前未接入。",
                "访谈",
                reason,
            ),
            _NotConnectedTool(
                "battle_search",
                "访谈战胜战败归因分析；当前未接入。",
                "访谈",
                reason,
            ),
        ]
    return [
        _DataSourceGuardTool(InterviewEvidenceSearchTool(), "访谈"),
        _DataSourceGuardTool(BattleSearchTool(), "访谈"),
    ]


def build_survey_tools() -> list[ToolBase]:
    """问卷数据源：定量分布、满意度、战胜原因、需求配置与竞品对比。"""

    try:
        from customer_insight.tool import (
            ChooseReasonMatrixTool,
            CompetitorCompareTool,
            ConfigDetailTool,
            DemandConfigMatrixTool,
            QuantInGroupTool,
            QuantListQuestionsTool,
            QuantStatTool,
            RepurchaseIntentTool,
            SatisfactionPainpointsTool,
            SegmentClustersTool,
        )
    except Exception as exc:  # noqa: BLE001 - 依赖缺失时显式未接入
        reason = f"问卷工具依赖不可用：{type(exc).__name__}: {exc}"[:300]
        names = (
            "quant_list_questions",
            "quant_stat",
            "quant_stat_in_group",
            "segment_clusters",
            "satisfaction_painpoints",
            "repurchase_intent",
            "demand_config_matrix",
            "choose_reason_matrix",
            "config_detail",
            "competitor_compare",
        )
        return [
            _NotConnectedTool(name, f"定量问卷工具 {name}；当前未接入。", "问卷", reason)
            for name in names
        ]
    return [
        _DataSourceGuardTool(tool(), "问卷")
        for tool in (
            QuantListQuestionsTool,
            QuantStatTool,
            QuantInGroupTool,
            SegmentClustersTool,
            SatisfactionPainpointsTool,
            RepurchaseIntentTool,
            DemandConfigMatrixTool,
            ChooseReasonMatrixTool,
            ConfigDetailTool,
            CompetitorCompareTool,
        )
    ]


def data_source_wiring_status() -> dict[str, str]:
    """返回访谈/问卷/知识库接线状态；口碑状态由 MCP 插件决定。"""

    _tools, status = build_benchmark_data_source_tools()
    try:
        from knowledge.store import KnowledgeStore

        status["knowledge"] = "wired" if KnowledgeStore().stats()["total"] else "empty"
    except Exception:  # noqa: BLE001 - 知识库不可用不影响对标主链路
        status["knowledge"] = NOT_CONNECTED_STATUS
    return status


def build_benchmark_data_source_tools() -> tuple[list[ToolBase], dict[str, str]]:
    """构建访谈 + 问卷工具，并返回接线状态（口碑由 MCP 插件注入）。"""

    interview = build_interview_tools()
    survey = build_survey_tools()
    status = {
        "interview": "not_connected" if all(isinstance(t, _NotConnectedTool) for t in interview) else "wired",
        "survey": "not_connected" if all(isinstance(t, _NotConnectedTool) for t in survey) else "wired",
    }
    return interview + survey, status


def build_benchmark_agent(
    config: dict[str, Any],
    market_mcp_tools: list[Any] | None = None,
    skill_instruction: str = "",
    skill_runtime_tools: list[Any] | None = None,
    max_iters_override: int | None = None,
    data_source_status: dict[str, str] | None = None,
) -> Agent:
    """创建竞品对标智能体：P0 款型配置 + 口碑/访谈/问卷三源 + 联网工具。

    skill_instruction / skill_runtime_tools 由 Skill runtime 接入时传入，
    使竞品对标走隔离运行工作区、任务图与检查点（skill-integration-standard）。
    data_source_status 为调用侧回填的接线状态（如口碑插件是否就绪）。
    """
    agent_cfg = config["agents"]["competitor_benchmark"]
    system_prompt = BENCHMARK_PROMPT
    if skill_instruction:
        system_prompt += "\n\n" + skill_instruction
    # 访谈工具改由数据源分组统一挂载，避免与用户洞察工具集重名。
    tools = [tool for tool in build_business_toolkit() if tool.name != "interview_evidence_search"]
    tools.extend(build_miit_toolkit())
    insight_tools, status = build_benchmark_data_source_tools()
    tools.extend(insight_tools)
    tools.append(KnowledgeSearchTool())
    status["knowledge"] = "wired"
    if data_source_status:
        status.update(data_source_status)
    if market_mcp_tools:
        tools.extend(market_mcp_tools)
    else:
        tools.append(
            _NotConnectedTool(
                "reputation_search_source_reviews",
                "口碑原始评论检索；当前口碑 MCP 未接入。",
                "口碑",
                "口碑 MCP 插件未返回任何工具",
            ),
        )
        status.setdefault("reputation", "not_connected")
    if skill_runtime_tools:
        tools.extend(skill_runtime_tools)
    for source in DATA_SOURCE_GROUPS:
        state = status.get(source, "not_connected")
        record_tool_call(
            f"data_source_{source}",
            "success" if state == "wired" else NOT_CONNECTED_STATUS,
            f"source={source}; status={state}",
        )
    return Agent(
        name=agent_cfg["name"],
        system_prompt=system_prompt,
        # 对标任务需 30+ 轮取证并一次性写出整份矩阵 JSON，属复杂 Agent 任务：
        # 走复杂模型（默认 deepseek-v4-pro，输出额度 8192），避免 Flash 4096 截断 JSON。
        model=build_model(route_model(config, complex_task=True)),
        toolkit=Toolkit(tools=tools),
        react_config=ReActConfig(
            max_iters=int(max_iters_override or agent_cfg.get("max_iters", 12)),
        ),
    )
