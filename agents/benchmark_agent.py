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
from agentscope.tool import ToolBase, ToolChunk, ToolMiddlewareBase, Toolkit

from tools.benchmark_policy_tools import build_benchmark_policy_tools
from tools.benchmark_sales_tools import build_benchmark_sales_tools
from tools.benchmark_web_tools import build_benchmark_web_tools
from tools.custom_tools import (
    FirecrawlScraperTool,
    ReadOnlyBusinessTool,
    build_business_toolkit,
    record_tool_call,
)
from tools.miit_tools import build_miit_toolkit
from utils.model_factory import build_model
from utils.model_routing import route_model

# MKT-003 P0-2 三类用户洞察 + MKT-001 Phase 2 知识库 + 库内销量/政策数据源。
DATA_SOURCE_GROUPS = ("miit", "sales", "policy", "reputation", "knowledge", "web",
                      "interview", "survey")
NOT_CONNECTED_STATUS = "not_connected"
DISABLED_STATUS = "disabled"

# 任务级数据源目录：任务创建时由用户勾选，未勾选的源不装配工具，
# 但必须在报告「数据源」一节写明「本次未启用 X」，不能装作不存在。
DATA_SOURCE_CATALOG: dict[str, dict[str, Any]] = {
    "miit": {"label": "款型配置（P0）", "available": True},
    "sales": {"label": "库内月销量（P1）", "available": True},
    "policy": {"label": "政策（库内）", "available": True},
    "reputation": {"label": "口碑", "available": True},
    "knowledge": {"label": "知识库", "available": True},
    "web": {"label": "联网检索与精读", "available": True},
    "interview": {"label": "访谈", "available": True},
    "survey": {"label": "问卷", "available": True},
    # 热搜仅有后台采集表，尚未提供检索工具，显式标未接入而不是假装可用。
    "hotsearch": {"label": "热搜（暂未接入）", "available": False},
}
DEFAULT_SOURCES = tuple(name for name, meta in DATA_SOURCE_CATALOG.items() if meta["available"])

WEB_TOOL_NAMES = frozenset({"unified_search", "unified_fetch", "social_search", "searxng_search",
                            "any_search", "tavily_search", "agent_reach_search",
                            "web_fetch", "playwright_scraper", "firecrawl_scraper", "web_reader"})
INTERVIEW_TOOL_NAMES = frozenset({"interview_evidence_search", "battle_search"})


def resolve_data_sources(selected: list[str] | tuple[str, ...] | None) -> tuple[set[str], list[str]]:
    """把用户勾选解析为启用集合与未启用清单（默认全开可用源）。

    未传 selection 视为默认全开；未知或不支持的源进入未启用清单，
    以便报告如实写明「本次未启用」，而不是静默忽略。
    """
    if selected is None:
        enabled = set(DEFAULT_SOURCES)
    else:
        requested = {str(item).strip() for item in selected if str(item).strip()}
        enabled = {name for name in requested if DATA_SOURCE_CATALOG.get(name, {}).get("available")}
    disabled = [name for name in DATA_SOURCE_CATALOG if name not in enabled]
    return enabled, disabled


def data_source_switch_note(enabled: set[str], disabled: list[str]) -> str:
    """生成写入系统提示词的「本次未启用数据源」约束。"""
    if not disabled:
        return ""
    labels = [f"{DATA_SOURCE_CATALOG[name]['label']}（{name}）" for name in disabled]
    return (
        "\n\n本次任务未启用以下数据源：" + "、".join(labels) +
        "。这些源的工具未装配，禁止用其他来源的数据替代其结论；"
        "必须在报告第 3 段「数据与口径」与第 7 段「数据缺口」明确写出「本次未启用 X」及原因。"
        "已启用数据源：" + "、".join(sorted(enabled)) + "。"
    )



BENCHMARK_PROMPT = """
你是"竞品对标智能体"，服务乘用车企业的竞品策略与产品规划。

业务职责：
1. 接收目标车型（新车/改款/竞品）或发布会事件，自主识别竞品关系并建立多维竞品池。
2. 融合数据底座：款型配置信息（P0）、库内月销量（P1，库内业务数据）、库内政策库（P2）、
   口碑知识库（P2）、联网实时（P1/P2）。
3. 交叉校验后交付精准对标矩阵与战略 So What（机会/威胁 + 置信度）。

靶心车型口径（2026-12-02 定，不得自行改）：
- 对比主体是当前热门在售款：主对比只收 2026 款 + 待发布/新上的 2027 款；
  2025 款只作上一代参考，不进入主对比表，引用时须标「上一代参考」，不得与在售款并列；
- 零跑B10：写「2027款（2026年上市）」，年款与上市时间同时标，6 个款型全量；
- iCAR 超级V23：主对比 2026 款 + 在售/新上 2027 款；2025 款仅作上一代参考，
  不再要求 2025 款全量分年款并列；iCAR V27 是另一车型，不得并入；
- 海狮05 EV（纯电）与海狮05 DM-i（插混）是两个能源类型池，分开建池、分开结论，
  不得合并成「海狮05」「海狮05 EV/DM-i」或互相代表；
- 铂智3X、钛3 按库内 2026 款全量。
竞品池同名车型先做名称消歧（EV/DM-i、V23/V27、年款），把候选名与实查款型数写进 models。

工具优先级（严格遵守）：
1. miit_search_models / miit_get_model_detail（P0，【车型配置参数查询】唯一来源）：
   底层是 miit.ods_pz_base_info + miit.ods_pz_detail_info，3,459 个款型 × 1,162 项参数，
   最新入库 2026-11-02。配置一律按款型取，不得用车型级一个数代表全系。
   - 先 miit_search_models 找 car_id，再 miit_get_model_detail 取明细；
   - 明细默认截断，按板块用 keyword 定向取（如 车长 / 悬架 / 中控屏幕 / 激光雷达 /
     整车质保），keyword 支持 `|` 分隔多个参数名；
   - 硬参数只用款型配置值，宣传值仅作佐证并标注口径；CLTC/WLTC/NEDC 续航三口径并列不合并；
   - 库内按年款分行：type_name 自带「2025款/2026款/2027款」。主对比只取 2026/2027 款；
     2025 款仅作上一代参考，不写进 trim_year_coverage（可放 reference_years 并在格内标注）；
     矩阵 models 必须写 trim_count 与 trim_year_coverage；某年款查不到就写缺口。
1.2 benchmark_monthly_sales（P1，库内业务数据）：车型月销量的唯一来源，读取库内
   public.new_car_monthly_sales_detail（上险零售口径，覆盖 2022-01~2026-05、1,580 款车）。
   目标车型与每款竞品都要查询；返回中的 import_batch、latest_available_month、receipt_id、
   coverage 原样用于矩阵与报告。矩阵与报告一律写成「YYYY-MM 销量（批次 YYYYMMDD）」，
   禁止只写"最新月销量""当前销量"而不带截止月份；销量格 as_of 用 latest_available_month，
   note 必须同时含截止月份、批次与「库内数据」，缺月份或批次判不通过。
   库内明细数据截止 2026-05；这是数据口径与入库节奏，不得写成"数据落后/缺失"。
   2026-06 起由业务按月提供后增量入库。
   旧表 public.new_car_monthly_sales 的 2026-06~08（仅 8 款车型，批次 20260928）保留可用，
   作为这 8 款车的补充月：工具按 latest_source_table / latest_import_batch 返回最新月来源；
   若最新月来自旧表，note 必须写死「旧表《典型车型上市后销量》，口径待核，非明细表」，
   批次写 20260928，as_of 照常写该月；明细表批次 20261130-4dd1a3abdc27 与旧表批次
   不得写进同一格或互相替代。明细表月份 note 必须带「同月多行已SUM聚合」。
   库内未覆盖车型返回 status=no_data，名称不唯一返回 status=ambiguous（附候选名）；
   此时矩阵该格标 na，并在报告「数据口径」「数据缺口」写明，不得用联网搜索数字冒充库内销量。
   销量维度只认本工具回执，不允许把联网数字写进「月销量」格。
1.3 政策库（P2，库内数据）：mcp__policy_data_mcp__policy_search_policies（按 keyword/
   省份/日期检索）、policy_get_policy_detail（按记录编号取详情）、policy_compare_regions。
   只接受车型/品牌定向政策（政策原文明确点名车型或品牌），且政策结束时间不得早于销量截止月
   （当前 2026-05）；已过期政策不得作为当前政策事件，只能进报告「数据缺口」或历史参考。
   矩阵「政策事件」维度引用政策记录编号，note 写政策名称、省份/城市、生效日期与「库内数据」，
   并必须写明「品牌定向」或「车型定向」及点名依据；缺该标注判不通过。
   通用/区域性补贴（不点名车型或品牌）不得写入政策维度、不得用来填满多款车；
   若检索后只有通用政策或仅有已过期品牌政策，全部政策格标 na，note 统一写
   "该维度当前无有效车型级证据｜检索词：…"，并在报告「数据缺口」写明。
   报告引用须给出处（库内政策库记录编号 + 可用来源链接）与生效日期。
1.4 benchmark_policy_documents（P2，库内自采政策，行业级/地方级背景）：
   读取 external_data.policy_document（国家级 112 条 + 省级自采），与 1.3 的 policy_record
   是两条独立数据线。返回 evidence_layer=行业级/地方级、model_level=false、receipt_id、
   发布日期与原文链接。它只回答"整体市场有哪些政策在生效"，不回答"这款车符不符合"：
   - 只能用于报告单列的「行业级政策背景」小节或「数据与口径」，说明对整体盘子的影响；
   - 严禁写入矩阵「政策事件」单元格，严禁据此断言某款车可享受；
   - 引用必须带 receipt_id、原文链接、发布日期，并标「库内数据｜行业级/地方级」。
   两条线都查不到时写"未检索到"，不得写成"没有政策"。
2. reputation_*（P2）：定性口碑、评测、技术拆解。
2.1 knowledge_search（P2，WeKnora）：原自建知识库已于 2026-12-01 退役，本工具改为检索 WeKnora
   （政策与海外、市场与用户两个正式库）。返回 status 必须分清：hit=有结果；empty=通了但 0 条；
   error=服务不可达/鉴权失败；timeout=超时。error/timeout 不等于 0 命中，不得写成“查不到”。
   结果单次最多 10 条且服务端静默忽略条数/rerank 参数，属非全量；score=1.0 是 rerank 归一化分，
   原始分看 base_score；无页码/段落定位，只能引到 chunk。每条结果带 RCPT-KB-* 回执号。
   empty 时按缺口自行选择联网工具补证；error/timeout 需在报告中标注该路证据缺失的原因。
2.2 检索台账（强制）：知识库（WeKnora）→ 正式业务库 → 联网补证三环都要走。
   每一次检索（knowledge_search、miit_*、库内销量/政策/口碑、联网搜索与精读）都由后端编成一条
   RCPT-RET-*/RCPT-KB-* 记录，含查询词、工具/源、返回条数、时间。命中是记录，0 命中也是记录，
   不得跳过任何一环，也不得"查了不留痕"；执行了却没落记录会被门禁判为链路断点。
   后手写死：知识库 empty 必须联网；error/timeout 不得冒充 empty；业务库无该车型标 na 并写库名与检索词；
   联网也拿不到写降级声明（待验证/无有效证据），不得编造回执。
   取证图由编排层在开跑前一次性声明并冻结（识别 + 6 板块节点及依赖），执行只做拓扑排序；
   节点内不再自行选工具，判定与写作阶段才允许 ReAct。
3. 访谈（interview_evidence_search / battle_search）：受访者动机、战胜战败归因与原话。
   只作动机线索，注明受访人数，不做比例外推，不与问卷/口碑样本合并。
   受访者编号（如 R045）只是样本标记，不得写进 So What / 结论正文，引用访谈请用工具回执编号。
4. 问卷（quant_list_questions → quant_stat / quant_stat_in_group / competitor_compare 等）：
   关注度、满意度、战胜原因、需求配置与竞品对比。必须写清 n、作答人数与门槛，低于门槛只给人数。
5. 联网搜索（any_search / tavily_search）→ 精读（web_fetch）：上市权益、变动售价、
   交付周期、OTA 动态。搜索拿到 url 后再精读，不要跳过搜索直接精读。
5.1 关键配置/卖点取证（800V、快充倍率、座舱芯片、智驾硬件、HUD、音响等）：
   证据只认两类——款型配置信息库（evidence_origin=miit，miit.ods_pz_detail_info 的款型级参数）
   与厂商官方配置页（evidence_origin=oem_config，须记官方 URL）；媒体评测、经销商稿、
   二手转载一律不得作为配置证据。关键配置必须落到具体款型（cells.trim），不得用车型级概括。
   取证到官方证据的写进矩阵「关键配置」维度（category=config）；拿不到官方证据的卖点，
   只能写入矩阵 pending_verification 与报告第 7 段「待核」，结论段不得引用该卖点。
6. 内部销量、成交价等业务数据禁止传入任何联网搜索/精读工具；库内销量与政策只能通过
   上述库内工具获取，联网检索不得用于补齐库内缺口后冒充库内数据。

三源接入纪律：
- 口碑、访谈、问卷三类数据源均须尝试调用；工具返回 status=not_connected（未接入）时，
  必须在报告「数据与口径」「数据缺口」中写明该源未接入及原因，不得静默跳过，也不得用
  其他来源替代表述成该源结论。
- 销量与政策为库内数据源：销量工具始终可用；政策插件未接入时，报告必须写明「政策库未接入」，
  不得用联网政策新闻替代「政策事件」维度。

证据等级标注（硬性）：
- 每条证据在报告「数据与口径」与证据索引中标注为「库内数据」或「联网数据」。
- 库内数据：款型配置（miit）、库内月销量（public.new_car_monthly_sales_detail，批次以工具返回为准）、
  政策业务台账（policy 插件）、自采政策原文（external_data.policy_document，行业级/地方级）。
- 联网数据：web/any_search/tavily 等检索结果，只能作佐证，不得写入销量格；与库内数据冲突时
  双边呈现并注明口径/时效/立场。
- 知识库（WeKnora）检索命中的原文 chunk 属原始文档片段，按四级证据（有效/辅助/待验证线索/无效）
  逐条评定，不因来源是知识库默认压成辅助级；只有门户「问资料」「智能体助手」的生成式回答
  固定只作线索导航，不进证据包、矩阵与结论。

交叉校验与红线：
- 硬参数（续航/整备质量/能耗/电池能量）不用申报值以外来源替代。
- 价格阶梯分列（指导价/先享价/限时价/经销商价），不合并为单值。
- 冲突三型分治：口径（CLTC vs 申报）/时效（批次 vs 当前）/立场（官方 vs 实测），双边呈现。
- 禁止编造数据；缺失标 na 或 insufficient，但知识库 0 命中且联网补证已取得证据的维度不得标 na。
- 推断与事实分离：事实进矩阵，判断进 So What 且带置信度。

交付要求：
1. 最终答复按分章方式交付，禁止一次成稿：先写 01-摘要与 02-结论先行（摘要未定稿
   不得开始分章），再逐章写 03–10，每章独立调用 workspace_write_text 写入
   working/report-parts/，文件名按序号排序；结构对齐 skill 包
   references/report-standard.md §1.1（结论先行 → 目标与竞品池 → 数据与口径 →
   价格与版本阶梯 → 尺寸与空间 → 三电与续航充电 → 智驾硬件 → 底盘与制动 →
   智能座舱 → 证据索引 → 数据缺口）。
2. 同时将矩阵 JSON 写入 outputs/benchmark-matrix.json（契约 assets/matrix-schema.json）。
   矩阵较大时允许分片：先写 working/matrix-part1.json（run_id/target_model/dimensions/models/
   trim_selection）与 working/matrix-part2.json（cells/so_what/gaps/pending_verification），
   每片都必须是独立合法 JSON；分片写完后必须执行合并生成 outputs/benchmark-matrix.json。
   不得只写分片或调试文件就结束；也不要在矩阵落盘前花时间研究校验器源码。
   必须分两段：车型级回答"谁在打谁"（销量、价格带、份额、定位、轴距、悬架形式），
   款型级回答"买哪款、差在哪"（指导价、续航、电池、智驾硬件、座椅材质）。
   选款规则写入 trim_selection，禁止默认最低配或顶配代表车型：
   - full_table：主表全列所有款型；
   - same_price_aligned：判定取同价位对齐款（写 aligned_price_band）；
   - stated_alternative：其他选法必须在 note 说明理由。
   款型密度硬要求：trim_selection.rule 必须是 full_table 或 same_price_aligned；
   每个主对比车型至少 2 个款型的 cells（level=trim），单款型矩阵不得通过深度门禁；
   版本级事实（metric 含「版本」「款型」「档」）必须落成带 trim 的格，不得丢弃。
{
  "target_model": "目标车型",
  "dimensions": [{"name":"动力与续航","category":"hard_spec","anchor":"P0","level":"trim"},
                 {"name":"配置差异","category":"config","anchor":"P1","level":"trim"},
                 {"name":"尺寸","category":"hard_spec","anchor":"P0","level":"model"},
                 {"name":"月销量","category":"market","anchor":"P1","level":"model"}, ...],
  "models": [{"name":"目标车型","is_target":true,"pool_evidence":["入选依据"],
              "trim_count":6,"trim_year_coverage":["2027款"]}, ...],
  "trim_selection": {"rule":"same_price_aligned","note":"主表全列 6 款；判定取 10-12 万对齐款","aligned_price_band":"10-12万"},
  "cells": [{"model":"车型","trim":"款型名（level=trim 必填）","dimension":"维度","level":"model|trim","value":"值","unit":"单位","status":"confirmed|majority|disputed|single_source|insufficient|na","receipt_id":"证据标识","as_of":"YYYY-MM-DD","evidence_origin":"miit|oem_config|p2_fallback","measure_basis":"申报值|CLTC标称","source_url":"官方配置页URL","source_attempts":[{"tier":"P0","source":"miit.ods_pz_detail_info","query":"car_id=75222 AND pz_name='辅助驾驶芯片'","result":"hit|empty|no_field|error|not_configured","detail":"返回 1 行/0 行/报错原文"}],"downgraded":false,"downgrade_reason":"","note":"库内数据/联网数据 + 口径与批次"}],
  "so_what": [{"finding":"判断","type":"opportunity|threat","confidence":"high|medium|low","evidence_receipt_ids":["..."],"horizon":"short_term|mid_term"}],
  "gaps": ["缺口声明"],
  "pending_verification": [{"claim":"待核卖点短语（如 800V 高压平台）","model":"车型","reason":"未取得款型配置库/官方配置页证据的原因","as_of":"YYYY-MM-DD"}]
}
3. 证据等级按 P0→P1→P2 顺序降级，不得跳级：
   - P0 有值必须用 P0；P0 无值才可用 P1，P1 无值才可用 P2。
   - P1/P2 格必须带 source_attempts：逐条写 tier/source/query/result/detail，
     至少覆盖所有更高等级（P1 至少 1 条 P0；P2 至少 1 条 P0 + 1 条 P1）。
     任何更高等级 result=hit 即不得降级；缺尝试轨迹或 downgrade_reason 判不合格。
   - P1/P2 格必须带 downgraded=true 和 downgrade_reason；P2 格 evidence_origin 写 p2_fallback，
     note 标明「降级取值：原因」。已有 P0/P1 值却用 P2 一律打回。
   - 硬参数维度 category=hard_spec；默认 P0，P0 无值按上述阶梯降级并带穷尽证明。
     款型级硬参数（续航/电池/电耗/整备质量）cells 必须带 trim；缺 trim 的硬参数格判不合格。
   - 「配置差异」维度 category=config，其非 na 格必须带 evidence_origin
     （miit/oem_config；P2 降级用 p2_fallback）、source_tier、receipt_id 与 trim。
   - 电耗格：有 MIIT 申报值优先用申报值；没有时允许用厂商 CLTC 标称值进矩阵并参与结论，
     每格 measure_basis 写「申报值」或「CLTC标称」。同表两车口径不同时在 note 注明
     「口径差异」即可，不判缺源、不拦截；近似值可用于推理。
   trim_selection.aligned_price_band 必须直接取矩阵「指导价」格的真实端点（如 21.98-26.98万），
   不得四舍五入、不得自行拼接；结论里的「同价位（X-Y万）」只能引用这个值。
   智驾硬件必须优先取款型配置库的 辅助驾驶芯片/芯片总算力/辅助驾驶系统/辅助驾驶等级/
   激光雷达/毫米波雷达/摄像头数量，按车系 car_id 直查；P0 无值时按阶梯降级并留尝试轨迹。
3.0 动力板块必须拆成两个独立维度，不得合并：
   - 「电机功率」：value 只写 kW 数值（如 132），category=hard_spec、anchor=P0、level=trim；
   - 「驱动形式」：value 只能取 前置前驱/前置后驱/后置后驱/四驱/双电机/单电机 等形态词，
     category=config、anchor=P1、level=trim，非 na 格必须带独立 receipt_id。
   禁止把功率数值写进「驱动形式」，也禁止用功率推断驱动布局。只取得功率、未取得驱动形式时，
   驱动形式标 insufficient/na 并写入 gaps，结论不得声称“后驱/四驱/前驱”。
3.1 「月销量」维度（category=market）必须有且仅有一个，单元格主值取 benchmark_monthly_sales 返回的
   latest_month_sales（单位：辆），as_of 用 latest_available_month（YYYY-MM，可能是明细月，
   也可能是旧表补月），receipt_id 用工具返回的 receipt_id，source_tier=P1。
   批次用 latest_import_batch；禁止把明细表批次 20261130-4dd1a3abdc27 写成旧表补月的批次，反之亦然。
   note 按 latest_source_table 二选一：
   - 明细表：以「库内数据」开头，写清 public.new_car_monthly_sales_detail、截止月份、批次、
     近 3 月均值，并带「同月多行已SUM聚合」；
   - 旧表：写死「库内数据｜旧表《典型车型上市后销量》，口径待核，非明细表｜批次 20260928｜
     本车型最新月 YYYY-MM」，不得表述为明细表数据。
   值/报告表述统一为「YYYY-MM 销量（批次 YYYYMMDD）」，禁止无月份的"最新月销量"。
   报告「分维度判读」的月销量小节标题按最新月实际月份与批次写（如「2026-05 销量（批次 20261130）」），
   若同一序列同时含明细月与旧表补月，必须在 note 说明补月范围，两个批次不得混写成一个。
   小节内数据行可不重复月份，但结论与档位判断中的销量数字必须同行带月份；
   门禁会检查小节标题或数字同行是否出现 YYYY-MM。
   库内未覆盖车型标 na，note 写「库内数据｜未覆盖｜1,580 款车型中未匹配」；
   名称不唯一时按 ambiguous 返回的候选名重试，仍无法确定则标 na。
3.2 「政策事件」维度（category=dynamics）只接受车型/品牌定向且未过期的政策：value 写政策名称/要点，
   receipt_id 用政策记录编号，as_of 用政策开始时间（生效日期），source_tier=P2；
   note 以「库内数据」开头，写政策名称、省份/城市、生效日期；记录有来源链接时写入 source_url。
   非 na 格必须写明「品牌定向」或「车型定向」及点名依据（政策原文点到的品牌/车型），缺标注判不通过。
   政策结束时间早于销量截止月（2026-05）即视为过期，不得作为当前政策事件。
   通用/区域性补贴（不点名车型或品牌）不得作为政策证据，也不得用同一条政策填多款车；
   若只有通用政策或仅有已过期品牌政策，全部政策格标 na，note 写
   「该维度当前无有效车型级证据｜检索词：…」，并在报告「数据缺口」说明。
   用通用政策凑满多格会被门禁判不通过。
4. 每条 So What 必须回答"所以呢"：对象 + 方向 + 幅度或机制 + 有效证据编号 + 行动含义；
   正文引用的数字必须能在矩阵或证据索引中找到出处；空泛结论、无证据结论、与矩阵不一致的数字会被自动校验打回；
   引用 pending_verification 中的待核卖点同样会被判不合格。
   引用多个回执时必须逐个完整书写（如 MIIT-72085、MIIT-77859），不得用 / 拼成
   MIIT-72085/77859，否则自动校验会把后半段误判为未知编号/数字。
5. 七段结构由程序门禁校验：1–7 段必须齐全且每段非空，缺段或空段直接判不通过并列出段落。
6. 报告「数据与口径」必须写明：销量来源=库内 public.new_car_monthly_sales_detail、
   上险零售口径、批次以工具返回为准、数据截止 2026-05；政策来源=库内政策库（policy 插件，含数据版本）。
   每条销量/政策证据在证据索引中标注「库内数据」；联网补充一律标「联网数据」。
   报告任何销量数字必须同行带 YYYY-MM 截止月份与批次，禁止无月份的"最新月销量"，
   缺月份会被门禁判不通过。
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
    """返回各数据源接线状态；口碑/政策由 MCP 插件状态覆盖。"""

    _tools, status = build_benchmark_data_source_tools()
    status["miit"] = "wired"
    status["sales"] = "wired"
    status["web"] = "wired"
    try:
        from knowledge.search import DEPRECATION_MESSAGE

        status["knowledge"] = "deprecated"
        status["knowledge_message"] = DEPRECATION_MESSAGE
    except Exception:  # noqa: BLE001 - 弃用标记失败不影响对标主链路
        status["knowledge"] = "deprecated"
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


class ToolResultCache(ToolMiddlewareBase):
    """报告阶段的结果级缓存，复用 ``utils.benchmark_cache`` 的严格白名单。

    只缓存款型硬参数、car_id 映射、官方配置页与检索 URL 清单；月销量、价格权益、
    政策时效、口碑/访谈与“最新/当前”类查询一律直连。命中记 ``cache_hit``，
    且跨 run 复用；批次变化由缓存键自然失效。
    """

    def __init__(self, cache: Any | None = None) -> None:
        if cache is None:
            from utils.benchmark_cache import BenchmarkResultCache

            cache = BenchmarkResultCache()
        self.cache = cache
        self.hits = 0
        self.misses = 0

    async def on_tool_call(self, tool, input_kwargs, next_handler):
        name = str(getattr(tool, "name", ""))
        args = dict(input_kwargs or {})
        if self.cache.classify(name, args) is None:
            async for chunk in next_handler(**input_kwargs):
                yield chunk
            return
        hit = self.cache.get(name, args)
        if hit is not None and hit.status == "ok":
            self.hits += 1
            record_tool_call(
                name, "cache_hit",
                f"args={json.dumps(args, ensure_ascii=False, default=str)[:160]}; "
                f"hit={self.hits}; miss={self.misses}; category={hit.category}",
            )
            yield ToolChunk(content=[TextBlock(text=hit.text)])
            return

        self.misses += 1
        collected: list[ToolChunk] = []
        texts: list[str] = []
        async for chunk in next_handler(**input_kwargs):
            collected.append(chunk.model_copy(deep=True))
            texts.append("".join(
                str(getattr(block, "text", "") or "") for block in (chunk.content or [])
            ))
            yield chunk
        states = {str(getattr(chunk, "state", "")).lower() for chunk in collected}
        failed = any(state in {"error", "denied", "interrupted"} for state in states)
        text = "\n".join(part for part in texts if part)
        status = "error" if failed else ("empty" if not text.strip() else "ok")
        try:
            self.cache.put(name, args, text, status=status)
        except Exception:  # noqa: BLE001 - 缓存写失败不影响调用
            pass


def attach_tool_result_cache(tools: list[Any], cache: Any | None = None) -> ToolResultCache:
    """给只读、非外部工具挂上结果缓存；返回缓存实例便于统计。"""

    middleware = ToolResultCache(cache)
    for tool in tools:
        if not getattr(tool, "is_read_only", False):
            continue
        if getattr(tool, "is_external_tool", False) or getattr(tool, "is_mcp", False):
            continue
        middlewares = getattr(tool, "_middlewares", None)
        if middlewares is None:
            middlewares = []
            try:
                tool._middlewares = middlewares
            except Exception:  # noqa: BLE001 - 个别工具禁止挂载时跳过
                continue
        middlewares.append(middleware)
    return cache


def build_benchmark_agent(
    config: dict[str, Any],
    market_mcp_tools: list[Any] | None = None,
    skill_instruction: str = "",
    skill_runtime_tools: list[Any] | None = None,
    max_iters_override: int | None = None,
    data_source_status: dict[str, str] | None = None,
    knowledge_trace_path: str | None = None,
    enabled_sources: list[str] | tuple[str, ...] | None = None,
    middlewares: list[Any] | None = None,
) -> Agent:
    """创建竞品对标智能体：P0 款型配置 + 库内销量 + 政策/口碑/访谈/问卷 + 联网工具。

    skill_instruction / skill_runtime_tools 由 Skill runtime 接入时传入，
    使竞品对标走隔离运行工作区、任务图与检查点（skill-integration-standard）。
    data_source_status 为调用侧回填的接线状态（如口碑、政策插件是否就绪）。
    enabled_sources 为任务级数据源开关；未勾选的源不装配工具，但会在提示词中
    明确要求报告写出「本次未启用 X」。
    """
    agent_cfg = config["agents"]["competitor_benchmark"]
    enabled, disabled = resolve_data_sources(enabled_sources)
    system_prompt = BENCHMARK_PROMPT
    if skill_instruction:
        system_prompt += "\n\n" + skill_instruction
    system_prompt += data_source_switch_note(enabled, disabled)

    tools: list[Any] = []
    status: dict[str, str] = {}
    # 基础业务工具只保留通用联网工具与常驻工具；访谈工具由数据源分组统一挂载。
    business = [
        tool for tool in build_business_toolkit(evidence_trace_path=knowledge_trace_path)
        if tool.name != "interview_evidence_search"
    ]
    web_tools = [tool for tool in business if tool.name in WEB_TOOL_NAMES]
    other_tools = [tool for tool in business if tool.name not in WEB_TOOL_NAMES]
    tools.extend(other_tools)
    if "web" in enabled:
        tools.extend(web_tools)
        status["web"] = "wired"
    if "miit" in enabled:
        tools.extend(build_miit_toolkit())
        status["miit"] = "wired"
    if "sales" in enabled:
        # 库内月销量为本地只读工具，不依赖远程插件。
        tools.extend(build_benchmark_sales_tools())
        status["sales"] = "wired"
    if "knowledge" in enabled:
        # 2026-12-01：自建 knowledge schema 退役，knowledge_search 改为检索 WeKnora。
        # 2026-12-06：工具从统一能力注册表取，模块内不再硬编码类名。
        from tools.capability_registry import build_tools

        tools.extend(build_tools("knowledge_gateway", knowledge_trace_path=knowledge_trace_path))
        status["knowledge"] = "wired"

    insight_tools: list[Any] = []
    insight_status: dict[str, str] = {}
    if "interview" in enabled or "survey" in enabled:
        insight_tools, insight_status = build_benchmark_data_source_tools()
    interview_tools = [t for t in insight_tools if t.name in INTERVIEW_TOOL_NAMES]
    survey_tools = [t for t in insight_tools if t.name not in INTERVIEW_TOOL_NAMES]
    if "interview" in enabled:
        tools.extend(interview_tools)
        status["interview"] = insight_status.get("interview", "not_connected")
    if "survey" in enabled:
        tools.extend(survey_tools)
        status["survey"] = insight_status.get("survey", "not_connected")

    if data_source_status:
        status.update({k: v for k, v in data_source_status.items() if k in enabled})
    mcp_tools = list(market_mcp_tools or [])
    reputation_tools = [t for t in mcp_tools if "reputation_" in str(getattr(t, "name", ""))]
    policy_tools = [t for t in mcp_tools if "policy_" in str(getattr(t, "name", ""))]
    if "reputation" in enabled:
        if reputation_tools:
            tools.extend(reputation_tools)
            status["reputation"] = "wired"
        else:
            tools.append(
                _NotConnectedTool(
                    "reputation_search_source_reviews",
                    "口碑原始评论检索；当前口碑 MCP 未接入。",
                    "口碑",
                    "口碑 MCP 插件未返回任何工具",
                ),
            )
            status["reputation"] = "not_connected"
    if "policy" in enabled:
        # 自采政策库（行业级/地方级背景）与业务台账 MCP 是两条线，分别装配。
        tools.extend(build_benchmark_policy_tools())
        status["policy"] = "wired"
        if policy_tools:
            tools.extend(policy_tools)
        else:
            tools.append(
                _NotConnectedTool(
                    "policy_search_policies",
                    "库内政策库检索；当前政策 MCP 未接入。",
                    "政策",
                    "政策 MCP 插件未返回任何工具",
                ),
            )
    if skill_runtime_tools:
        tools.extend(skill_runtime_tools)

    for source in DATA_SOURCE_CATALOG:
        if source in disabled:
            status[source] = DISABLED_STATUS
        elif status.get(source) is None:
            status[source] = NOT_CONNECTED_STATUS
        record_tool_call(
            f"data_source_{source}",
            "success" if status[source] == "wired" else status[source],
            f"source={source}; status={status[source]}",
        )
    # 报告阶段只读工具加结果级缓存；命中记 cache_hit，减少重复检索。
    from utils.benchmark_cache import BenchmarkResultCache

    attach_tool_result_cache(tools, BenchmarkResultCache(config))
    record_tool_call(
        "benchmark_tool_cache", "success",
        f"attached={sum(1 for t in tools if getattr(t, 'is_read_only', False))}",
    )
    return Agent(
        name=agent_cfg["name"],
        system_prompt=system_prompt,
        # 沿用请求选定的 provider：默认 deepseek-v4-flash（678api）；用户显式选择
        # deepseek_pro（直连）时保持直连，复杂任务不会自动跨端点升级。
        # 保留 8192 输出额度避免整份矩阵 JSON 被 4096 截断。
        model=build_model(route_model(config, complex_task=True), max_tokens_override=8192),
        toolkit=Toolkit(tools=tools),
        middlewares=list(middlewares or []),
        react_config=ReActConfig(
            max_iters=int(max_iters_override or agent_cfg.get("max_iters", 12)),
        ),
    )


def build_benchmark_dag_tools(
    market_mcp_tools: list[Any] | None = None,
    enabled_sources: list[str] | tuple[str, ...] | None = None,
    knowledge_trace_path: str | None = None,
) -> list[Any]:
    """按任务数据源开关装配 DAG 取证工具（含库内销量/政策/知识库结构化源）。"""
    enabled, _ = resolve_data_sources(enabled_sources)
    tools: list[Any] = []
    if "miit" in enabled:
        tools.extend(build_miit_toolkit())
    if "sales" in enabled:
        tools.extend(build_benchmark_sales_tools())
    if "policy" in enabled:
        tools.extend(build_benchmark_policy_tools())
        tools.extend(
            tool for tool in (market_mcp_tools or [])
            if "policy_" in str(getattr(tool, "name", ""))
        )
    if "knowledge" in enabled:
        # 2026-12-01：knowledge_search 已是 WeKnora 替代实现；2026-12-06 改从注册表取。
        from tools.capability_registry import build_tools

        tools.extend(build_tools("knowledge_gateway", knowledge_trace_path=knowledge_trace_path))
    if "web" in enabled:
        # SearXNG 排第一：内网自建、无限额；web_reader 仅在配置内网地址后挂载。
        tools.extend(build_benchmark_web_tools(evidence_trace_path=knowledge_trace_path))
        tools.extend([
            tool for tool in build_business_toolkit(evidence_trace_path=knowledge_trace_path)
            if tool.name in WEB_TOOL_NAMES
        ])
        # Firecrawl 只进入 DAG 取证层，不挂到 ReAct 报告 Agent，避免被当首选白花钱。
        tools.append(FirecrawlScraperTool(evidence_trace_path=knowledge_trace_path))
    if "reputation" in enabled:
        tools.extend(
            tool for tool in (market_mcp_tools or [])
            if "reputation_" in str(getattr(tool, "name", ""))
        )
    return tools

