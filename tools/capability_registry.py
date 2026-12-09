"""统一能力注册表：一份清单源 + 统一工具工厂 + 标准调用入口。

设计约束：
- 只登记事实（位置、覆盖、消费方、缺口），不把未验证能力写成可用；
- 现有模块通过 ``build_tools(key)`` 取工具，不在各自文件里硬编码类名；
- 所有工具统一返回 ``tools.capability_contract.build_receipt`` 回执；
- 失败抛 ``CapabilityError``（带 error_type），由调用方决定展示或降级，不得静默返空。

新增能力：在 ``SPECS`` 增加一条 ``CapabilitySpec``，在 ``_build`` 增加惰性工厂，
并在 ``outputs/capability-registry/<日期>/capability-inventory.md`` 同步明细。
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any

from agentscope.message import TextBlock
from agentscope.tool import ToolBase, ToolChunk

from tools.capability_contract import (
    ERROR_TYPES,
    CapabilityError,
    build_receipt,
    now_iso,
)

DEFAULT_ERROR_TYPES: tuple[str, ...] = tuple(ERROR_TYPES.keys())


@dataclass(frozen=True)
class CapabilitySpec:
    """一条能力登记。``callable=False`` 表示已盘点但尚未封装为可调工具。"""

    key: str
    name: str
    type: str
    location: str
    coverage: str
    consumers: tuple[str, ...]
    registered: bool
    gap: str
    action: str
    priority: str
    tool_name: str = ""
    callable: bool = False
    source_type: str = ""
    receipt_format: str = "standard-v1"
    error_types: tuple[str, ...] = DEFAULT_ERROR_TYPES
    output_contract: str = ""
    notes: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "name": self.name,
            "type": self.type,
            "location": self.location,
            "coverage": self.coverage,
            "consumers": list(self.consumers),
            "registered": self.registered,
            "tool_name": self.tool_name,
            "callable": self.callable,
            "source_type": self.source_type,
            "receipt_format": self.receipt_format,
            "error_types": list(self.error_types),
            "output_contract": self.output_contract,
            "gap": self.gap,
            "action": self.action,
            "priority": self.priority,
            "notes": self.notes,
        }


# ---------------------------------------------------------------------------
# 登记清单
# ---------------------------------------------------------------------------
SPECS: dict[str, CapabilitySpec] = {
    # ---- 数据源 / 库表 / HTTP / 文件 -------------------------------------
    "miit_db": CapabilitySpec(
        key="miit_db", name="工信部公告款型配置库", type="数据源（库表）",
        location="192.168.3.146:5432 vectordb → miit.ods_pz_base_info / miit.ods_pz_detail_info",
        coverage="款型基础表 3,882 行、明细 881,734 行；批次 202612061033；467+ 车型",
        consumers=("tools/miit_tools.py", "agents/benchmark_agent.py"),
        registered=True, gap="车型名标准化仍需映射；解析字段需与款型名对齐",
        action="保留（P0 配置参数主源）", priority="P0",
        tool_name="miit_search_models / miit_get_model_detail", callable=True,
        source_type="db", output_contract="JSON：car_id/model_name/type_name/items/hard_params + receipt",
    ),
    "sales_db": CapabilitySpec(
        key="sales_db", name="车型级上险销量明细", type="数据源（库表）",
        location="vectordb → public.new_car_monthly_sales_detail（补月：public.new_car_monthly_sales）",
        coverage="2022-01~2026-05，107,832 行，1,580 款；8 款补月至 2026-08（口径待核）",
        consumers=("tools/benchmark_sales_tools.py", "forecast-engine/ingest/detail.py"),
        registered=True, gap="上险表落后 6 个月；批发表不可与之互换或拼曲线",
        action="保留（P0 销量唯一来源）", priority="P0",
        tool_name="benchmark_monthly_sales", callable=True,
        source_type="db", output_contract="JSON：月度序列/最新月/环比/批次 + receipt",
    ),
    "policy_db": CapabilitySpec(
        key="policy_db", name="自采政策原文库", type="数据源（库表）",
        location="vectordb → external_data.policy_document",
        coverage="国家 112 条（至 2026-09-12）；省级 1,039 条（至 2026-11-19）",
        consumers=("tools/benchmark_policy_tools.py", "agents/benchmark_agent.py"),
        registered=True, gap="国家级弱、省级仅北京/上海/广东；policy_event 仅 39 条",
        action="保留（P0 政策背景）", priority="P0",
        tool_name="benchmark_policy_documents", callable=True,
        source_type="db", output_contract="JSON：标题/发文机关/文号/日期/链接 + evidence_layer + receipt",
    ),
    "policy_record_db": CapabilitySpec(
        key="policy_record_db", name="业务政策台账", type="数据源（库表）",
        location="vectordb → public.policy_record",
        coverage="1,134 行 / 32 省 / 262 市；监测 2023-01-01 ~ 2026-10-10；广东 98 行",
        consumers=("tools/benchmark_policy_tools.py", "utils/research_pipeline.py"),
        registered=True, gap="业务批更新（约落后 1 月）；payload 为采集文本；部分 source_url 非 http",
        action="保留（P0 地方政策主源）", priority="P0",
        tool_name="policy_record_search", callable=True,
        source_type="db", output_contract="JSON：政策名/省市/起止日期/补贴内容/条件/链接 + receipt",
        notes="new_car 账号已核可读；与 policy_document 原文库互不替代。",
    ),
    "price_http": CapabilitySpec(
        key="price_http", name="价格权益监测台账（HTTP 首选源）", type="数据源（HTTP）",
        location="http://82.157.138.187/price → /price/api/records、/price/api/stats",
        coverage="14,097 行，as_of 2026-12-04；日更 08:30",
        consumers=("integrations/price_monitor.py", "tools/capability_tools.py"),
        registered=True, gap="C/L3 单源质量与权益字段稀疏；引用必须带 monitor_date/source_url",
        action="保留（P0 唯一现价源）", priority="P0",
        tool_name="price_rights_query", callable=True,
        source_type="http", output_contract="JSON：items[活动/价格文本/权益/source_url/confidence/monitor_date] + receipt",
        notes="8790 /mcp/rights 与 public.rights_record 已禁用为现价源。",
    ),
    "newcar_rhythm_db": CapabilitySpec(
        key="newcar_rhythm_db", name="新车上市与规划节奏", type="数据源（库表）",
        location="vectordb → public.new_car_model / public.planned_new_car / bci.vehicle_calendar",
        coverage="已上市 2,236 款（上市 2026-01~10 字段范围）；规划 312 条；日历 265 条（至 2026-11-27）",
        consumers=("tools/capability_tools.py",),
        registered=True, gap="历史上市日期覆盖不全；规划日期会跳票；日历 event_date 有 NULL",
        action="保留（P0 上市节奏）", priority="P0",
        tool_name="new_car_rhythm", callable=True,
        source_type="db", output_contract="JSON：released/planned/calendar 三组 + counts + as_of + receipt",
    ),
    "reputation_db": CapabilitySpec(
        key="reputation_db", name="库内口碑原文与标签", type="数据源（库表）",
        location="vectordb → public.autohome_koubei / public.dongchedi_koubei / public.new_car_reputation_review_tag",
        coverage="汽车之家 34,649 条/396 款（至 2026-11-04）；懂车帝 10,964 条/154 款；标签 38,018 条/425 款",
        consumers=("tools/capability_tools.py", "mcp/market_data/reputation_sources.py"),
        registered=True, gap="车型覆盖不均；评分口径各车不同；原文与标签需可回溯",
        action="保留（P0 口碑原文）", priority="P0",
        tool_name="reputation_reviews", callable=True,
        source_type="db", output_contract="JSON：tags/autohome/dongchedi + counts + as_of + receipt",
        notes="小红书已剔除；无原文链接的二手总结不得当证据。",
    ),
    "social_8020": CapabilitySpec(
        key="social_8020", name="抖音口碑看板聚合声量", type="数据源（HTTP）",
        location="http://192.168.3.146:8020 → /api/summary /api/tasks /api/trend",
        coverage="26,696 条计数；最近 200 任务；无逐条评论接口",
        consumers=("integrations/douyin_social.py", "tools/capability_tools.py"),
        registered=True, gap="只能做声量/覆盖校验，不能当评论原文；任务窗口仅最近 200 条",
        action="保留（P1 声量）", priority="P1",
        tool_name="social_volume", callable=True,
        source_type="http", output_contract="JSON：summary/matched_tasks/trend/limitation + receipt",
    ),
    "comment_bci": CapabilitySpec(
        key="comment_bci", name="社媒逐条评论（bci.comment_item）", type="数据源（库表）",
        location="vectordb → bci.comment_item",
        coverage="31,429 条，3 平台，至 2026-12-04；无结构化车型字段",
        consumers=("reputation_monitor_dashboard（8020）",),
        registered=False, gap="无结构化车型字段，只能正文关键词匹配；平台口径不一",
        action="保留（P1 评论补充，需另封装）", priority="P1",
        source_type="db", output_contract="JSON：平台/正文/日期/互动 + receipt",
    ),
    "pdf_8010": CapabilitySpec(
        key="pdf_8010", name="内网 PDF 研报库", type="数据源（HTTP/文件）",
        location="http://192.168.3.146:8010 → /api/files /api/download/{fid}",
        coverage="2,435 PDF / 13.85 GB，至 2026-10-19",
        consumers=("integrations/pdf_library.py（尚无生产消费方）",),
        registered=False, gap="库内最新停在 2026-10-19；尚未封装成 Agent 工具",
        action="封装（P1 研报原文）", priority="P1",
        source_type="http", output_contract="JSON：文件清单/大小/分类/下载定位 + receipt",
    ),
    "wechat_mp": CapabilitySpec(
        key="wechat_mp", name="公众号文章（8020 镜像 / 8002 WeRSS）", type="数据源（HTTP）",
        location="8020 /api/mp_articles（列表镜像）；8002 WeRSS（Access Key，正文/历史）",
        coverage="8020 列表汇总 mp_total=446，只能回溯最近 200 篇（offset 被服务端忽略）；正文 2026-12-07 实测走 8002 管理 API（AK-SK，52 个公众号，按号分页取历史全文 content/content_html），AK 缺失时回落公开 feed（仅各号最新一篇）",
        consumers=("tools/capability_tools.py::WechatArticlesTool", "integrations/wechat_mp.py"),
        registered=True, gap="8020 列表只能回溯最近 200 篇（offset 无效，不许隐去）；正文按号扫描页数可配 max_pages（默认 4=400 篇/号，安全上限 20=2000 篇/号，超限报 invalid_input），2026-12-07 实测当前库每号 has_content ≤72 篇（4 页已全覆盖），超限错误码 werss_not_in_recent_400 附 scanned pages/articles；未订阅号标 werss_mp_not_subscribed；壳页不当正文",
        action="保留（P1 公众号列表检索，正文受限）", priority="P1",
        tool_name="wechat_articles", callable=True,
        source_type="http", output_contract="JSON：title/mp_name/pub_time/url/body(或 body_unavailable)/sha256 + receipt",
        notes="正文优先 8002 WeRSS（需 WECHAT_MP_RSS_KEY）；8020 只做列表兜底；壳页不得当正文返回。",
    ),
    "rsh_hotlist": CapabilitySpec(
        key="rsh_hotlist", name="汽车热榜（内网热榜库）", type="数据源（库表）",
        location="192.168.3.146:5432 vectordb → external_data.rsh_hot_snapshot / rsh_collect_run",
        coverage="auto 九来源汽车热榜 237 条（2026-12-07 首日，每日增量）；"
                 "hot 全站归档 3,089 条（2026-08-22~2026-12-06，105 天无缺口）",
        consumers=("tools/hotlist_tools.py", "app.py /api/hotlist/*", "assets/home.js 插件页"),
        registered=True, gap="auto 频道仅从 2026-12-07 起积累；heat_value 跨来源口径不一；只读不采集",
        action="保留（P1 汽车热榜检索）", priority="P1",
        tool_name="rsh_hotlist_query", callable=True,
        source_type="db",
        output_contract="JSON：items[source_name/title/url/heat_value(万)/rank/capture_date] + "
                        "total_matched + receipt；mode=today/date/source/keyword/new/top/health",
        notes="每日 08:30 WorkBuddy 自动采集；本侧只读，不写快照与运行日志表。",
    ),
    "recall_site": CapabilitySpec(
        key="recall_site", name="市场监管总局召回中心", type="数据源（HTTP 采集）",
        location="https://www.samrdprc.org.cn → jpaas 列表接口 + 详情页（art_*.html）",
        coverage="按需采集；单页 15 条；2025-07~2026-11 实测 150 条，编号/正文 100%、车辆数 146/150",
        consumers=("tools/capability_tools.py::RecallSearchTool", "integrations/recall_center.py"),
        registered=True, gap="接口无总数，只能按页扫描；时间窗外的公告需翻更多页；政府站证书链需关闭校验",
        action="保留（P1 召回检索）", priority="P1",
        tool_name="recall_search", callable=True,
        source_type="http", output_contract="JSON：date/title/recall_no/vehicle_count/content/source_url/sha256 + receipt",
        notes="采集口径参照 D:\\work\\workspace\\knowlege_library\\recall-center-collector 执行说明；翻页参数必须打包进 paramJson。",
    ),
    "wholesale_db": CapabilitySpec(
        key="wholesale_db", name="盖世批发销量", type="数据源（库表）",
        location="vectordb → external_data.car_model_sales",
        coverage="2024-01~2026-10，67,275 行，2,055 款；批发口径",
        consumers=("仅新鲜度探测读取",),
        registered=False, gap="与上险不可互换；当前无业务读取方",
        action="保留（P1 渠道先行指标）", priority="P1",
        source_type="db", output_contract="JSON：月份/车型/批发销量 + caliber + receipt",
    ),
    "config_data": CapabilitySpec(
        key="config_data", name="public.config_data 旧配置快照（已停用）", type="已停用",
        location="vectordb → public.config_data",
        coverage="3,463 行 / 467 车型；2026-05 后不再维护，数据停在约 2026-05",
        consumers=("无",),
        registered=False,
        gap="未维护、无消费方；不得作为指导价或参数来源，误当强源会污染选型判断",
        action="已停用（保留历史记录）", priority="P2",
        source_type="db", output_contract="不提供工具；不得用于取价或参数",
    ),
    # ---- 知识库 -----------------------------------------------------------
    "knowledge_gateway": CapabilitySpec(
        key="knowledge_gateway", name="知识门户检索网关", type="知识库（HTTP）",
        location="http://127.0.0.1:18982 → POST /kb/search、/kb/fetch",
        coverage="4 个门户域：政策与海外、市场与用户、关系图谱、资料基础",
        consumers=("tools/knowledge_tools.py", "agents/benchmark_agent.py", "utils/deep_research_engine.py"),
        registered=True, gap="门户检索单次最多 10 条；chunk_count 监控字段不可信",
        action="保留（P0 知识检索主路）", priority="P0",
        tool_name="knowledge_search", callable=True,
        source_type="http", output_contract="JSON：status hit/empty/weak_only/error + items + 回执 RCPT-KB-*",
    ),
    "weknora": CapabilitySpec(
        key="weknora", name="WeKnora 知识检索备路", type="知识库（HTTP）",
        location="http://192.168.3.146:18980 → /api/v1/knowledge-search",
        coverage="4 个知识库；单次最多 10 条",
        consumers=("knowledge/weknora.py", "tools/knowledge_tools.py（降级备路）"),
        registered=True, gap="备路召回按空处理，不作为有效知识证据；chunk_count=0 不可信",
        action="保留（P1 备路）", priority="P1",
        source_type="http", output_contract="JSON：hit/empty/error/timeout + RCPT-KB-* + backend=weknora",
    ),
    # ---- MCP --------------------------------------------------------------
    "mcp_policy": CapabilitySpec(
        key="mcp_policy", name="政策 MCP（8790 /mcp/policy）", type="MCP",
        location="http://192.168.3.146:8790/mcp/policy（6 工具）",
        coverage="业务政策台账 1,134 条，as_of 约 2026-09-21；批更新",
        consumers=("agents/benchmark_agent.py", "integrations/policy_live.py"),
        registered=True, gap="批更新滞后约 2.5 月；失败只回错误文本，不自动换源",
        action="保留（P1 业务台账）", priority="P1",
        source_type="mcp", output_contract="MCP 返回 JSON；需在外层补 receipt",
        notes="与自采政策库是两条线，不得互相替代。",
    ),
    "mcp_rights_8790": CapabilitySpec(
        key="mcp_rights_8790", name="旧权益 MCP（8790 /mcp/rights）", type="MCP",
        location="http://192.168.3.146:8790/mcp/rights（7 工具）",
        coverage="271 条，停在 2026-09-21",
        consumers=("model_config/config.json（enabled 但按口径禁用）",),
        registered=False, gap="数据停在 9 月，不能当现价",
        action="弃用（禁用为现价源）", priority="P2",
        source_type="mcp", output_contract="不再作为价格权益入口",
    ),
    "mcp_rights_direct": CapabilitySpec(
        key="mcp_rights_direct", name="权益直连台账 MCP（rights_direct）", type="MCP",
        location="MARKET_MCP_RIGHTS_URL（独立地址）→ MySQL 台账",
        coverage="13,815 行，as_of 2026-12-03；同台账 MySQL 直连备选",
        consumers=("integrations/rights_live.py", "mcp/market_data/cloud_rights.py"),
        registered=True, gap="HTTP 首选源不可用时的备选；字段含义需保留原值",
        action="保留（P1 备选）", priority="P1",
        source_type="mcp", output_contract="MCP 返回 JSON；外层需补 receipt",
    ),
    "mcp_new_car": CapabilitySpec(
        key="mcp_new_car", name="新车 MCP（8790 /mcp/new-car）", type="MCP",
        location="http://192.168.3.146:8790/mcp/new-car（7 工具）",
        coverage="2,236 款 + 312 规划；月销同源于上险表（至 2026-05）",
        consumers=("integrations/new_car_live.py", "app.py 新车页"),
        registered=True, gap="竞品 DAG 未接入，月销/规划依赖本地工具",
        action="保留（P1 页面/备选）", priority="P1",
        source_type="mcp", output_contract="MCP 返回 JSON；外层需补 receipt",
    ),
    "mcp_reputation": CapabilitySpec(
        key="mcp_reputation", name="口碑 MCP（8790 /mcp/reputation）", type="MCP",
        location="http://192.168.3.146:8790/mcp/reputation（8 工具）",
        coverage="425 款 / 38,018 标签；原文至 2026-11-04；L1-L3 话题树",
        consumers=("agents/benchmark_agent.py", "integrations/reputation_live.py"),
        registered=True, gap="周/批更；标签与原文需可回溯",
        action="保留（P1 口碑结构化）", priority="P1",
        source_type="mcp", output_contract="MCP 返回 JSON；外层需补 receipt",
    ),
    "mcp_social": CapabilitySpec(
        key="mcp_social", name="社媒 MCP（social / Qovia+EveryInfra）", type="MCP",
        location="127.0.0.1:8765/mcp（6 工具）；EveryInfra 兜底",
        coverage="抖音/微博；小红书已剔除；微博无互动数",
        consumers=("integrations/social_comments.py", "tools/search_layer.py（social_search）"),
        registered=True, gap="需完整 MCP session 握手；按次成本",
        action="保留（P1 评论原文）", priority="P1",
        source_type="mcp", output_contract="MCP 返回 JSON；外层需补 receipt",
    ),
    # ---- Skill / Agent / Harness / 模型 ---------------------------------
    "skill_competitor": CapabilitySpec(
        key="skill_competitor", name="competitor-benchmarking（MKT-001）", type="Skill",
        location="skills/competitor-benchmarking (v0.2.0)",
        coverage="对标矩阵 + So What；5 份 references",
        consumers=("app.py 竞品路径", "agents/benchmark_agent.py"),
        registered=True, gap="报告正文回执标注仍靠模型；汽车之家参数接入点待改",
        action="保留（P0 竞品技能）", priority="P0",
        source_type="skill", output_contract="SKILL.md + manifest.json + references/*",
    ),
    "skill_deep_research": CapabilitySpec(
        key="skill_deep_research", name="深度调研能力（Skill 契约 + 运行时实现）", type="Skill",
        location="skills/deep-research（契约：SKILL.md/manifest/references/scripts）"
                 " + app.py::run_deep_research_skill + utils/deep_research_engine.py（运行时）",
        coverage="意图分类（D1 对比/D2 专题/L1 事实核查）、深度分级 L1-L3、P0-P3 来源纪律、引用体系与独立验收；运行时负责检索计划/取证/冲突检测/报告组装",
        consumers=("app.py::run_deep_research_skill", "agents/deep_research_agent.py", "utils/deep_research_engine.py"),
        registered=True, gap="检索/DB/KB 工具仍直连各 adapter（_search_once、extend_fetch、research_db_layer），尚未统一走 capability_registry",
        action="保留（P1 深度调研）", priority="P1",
        source_type="skill", output_contract="SKILL.md + manifest + scripts/validate_report.py；运行时产出 research_trace/report",
        notes="Skill 契约与运行时是同一条能力，不拆成两条。",
    ),
    "skill_market_analysis": CapabilitySpec(
        key="skill_market_analysis", name="中国乘用车月报分析（现行实现）", type="Skill（含运行时）",
        location="skills/market_analysis_skill/（SKILL.md + runtime.py + cli.py + research_evidence.py）",
        coverage="月报/季度分析；展示型 xlsx 交叉表的类别/级别/同比/环比/TOP；数据门禁与章节复核；市场战略 Agent 注入",
        consumers=("app.py::MarketAnalysisSkill", "skills/market_analysis_skill/cli.py", "市场战略 Agent"),
        registered=True, gap="依赖展示型交叉表，不能替代车型/品牌/区域明细；政策/新品/竞品原因需实时检索证据",
        action="保留（月报现行实现）", priority="P1",
        source_type="skill", output_contract="SKILL.md + runtime.py + 月报章节/来源/缺口门禁",
        notes="skills/market-analysis-skill 为同名旧草稿（SKILL-improved.docx/md、月报skill.zip、个人理解.txt），标「重复，待归档」，不单列为独立能力；其中 passenger-car-monthly-report/assets 仍被 app.py 当月报 PPT 模板读取，归档前须先迁移模板与映射资产。",
    ),
    "agent_benchmark": CapabilitySpec(
        key="agent_benchmark", name="竞品对标 Agent", type="Agent",
        location="agents/benchmark_agent.py",
        coverage="P0 配置 + 销量 + 政策/口碑/访谈/问卷 + 联网",
        consumers=("app.py 竞品 handler",),
        registered=True, gap="工具装配分散在各 build_*；本轮改为从注册表取",
        action="保留（P0）", priority="P0",
        source_type="agent", output_contract="AgentScope Agent；工具来自 capability_registry.build_tools",
    ),
    "agent_market_strategy": CapabilitySpec(
        key="agent_market_strategy", name="市场策略 Agent", type="Agent",
        location="agents/market_strategy_agent.py",
        coverage="市场机会/风险/区域/进入决策；通用业务工具集",
        consumers=("app.py 市场策略页",),
        registered=True, gap="通用工具集尚未挂价格/新车/口碑/社媒新工具",
        action="保留（P1）", priority="P1",
        source_type="agent", output_contract="AgentScope Agent；build_business_toolkit",
    ),
    "agent_user_insight": CapabilitySpec(
        key="agent_user_insight", name="用户洞察 Agent", type="Agent",
        location="agents/user_insight_agent.py",
        coverage="用户圈层/需求-配置匹配；通用业务工具集",
        consumers=("app.py 用户洞察页",),
        registered=True, gap="同市场策略：新工具未挂载",
        action="保留（P1）", priority="P1",
        source_type="agent", output_contract="AgentScope Agent；build_business_toolkit",
    ),
    "harness_benchmark_dag": CapabilitySpec(
        key="harness_benchmark_dag", name="竞品研究 DAG + 预算/门禁", type="Harness",
        location="utils/benchmark_research_dag.py / benchmark_timeouts.py / benchmark_report_harness.py",
        coverage="总 1500s、DAG 720s、报告 600s；矩阵原子写；validate_matrix",
        consumers=("app.py 竞品 handler",),
        registered=True, gap="缺格级收敛、跨 run 失败记忆；单轮工具调用 800–1,100 次",
        action="保留（P1 继续收敛）", priority="P1",
        source_type="harness", output_contract="run.json / harness-trace.json / report-trace.jsonl",
    ),
    "model_deepseek_flash": CapabilitySpec(
        key="model_deepseek_flash", name="DeepSeek-V4.1-Flash", type="模型",
        location="www.678api.ai/v1；utils/model_routing.py",
        coverage="默认全局模型；temperature 0.3，max_tokens 4,096（竞品报告 8,192）",
        consumers=("全部 Agent",),
        registered=True, gap="4,096 输出上限导致报告分章轮次多",
        action="保留（P0 默认模型）", priority="P0",
        source_type="model", output_contract="OpenAI 兼容 chat completions",
    ),
    "model_deepseek_search": CapabilitySpec(
        key="model_deepseek_search", name="DeepSeek Search 付费检索", type="模型/检索服务",
        location="http://127.0.0.1:8000 /search /fetch",
        coverage="统一检索第 5 顺位；5 元/千次；每任务 30 次",
        consumers=("tools/search_layer.py",),
        registered=True, gap="付费最后一道；成功有结果才计费",
        action="保留（P1 兜底）", priority="P1",
        source_type="http", output_contract="JSON：results/body + billing",
    ),
    "model_chronos2": CapabilitySpec(
        key="model_chronos2", name="Chronos-2 零样本预测", type="模型",
        location="forecast-engine/models/m3_chronos.py；本地权重 forecast-engine/_models/amazon__chronos-2",
        coverage="独立预测能力，不参与竞品对标",
        consumers=("forecast-engine",),
        registered=True, gap="与市场预测主链路独立；不改变原有市场预测",
        action="保留（P1 独立能力）", priority="P1",
        source_type="model", output_contract="Chronos2Pipeline 预测结果",
    ),
    # ---- 搜索引擎（工具层） ---------------------------------------------
    "web_fetch": CapabilitySpec(
        key="web_fetch", name="网页正文抓取", type="Tool（HTTP 抓取）",
        location="tools/custom_tools.py WebFetchTool（urllib）",
        coverage="公开 http/https 页面；默认 6,000 字符",
        consumers=("tools/custom_tools.py build_business_toolkit", "agents/*"),
        registered=True, gap="动态页/反爬页需降级 playwright/firecrawl",
        action="保留（P0 正文抓取）", priority="P0",
        tool_name="web_fetch", callable=True,
        source_type="http", output_contract="JSON 回执 + 正文文本（ToolChunk）",
    ),
    "web_search": CapabilitySpec(
        key="web_search", name="统一联网检索与抓取", type="Tool（HTTP 搜索）",
        location="tools/search_layer.py（agent_reach→tavily→searxng→firecrawl→deepseek）",
        coverage="5 引擎自动降级；健康检查/熔断/缓存；付费额度 30 次/任务",
        consumers=("tools/benchmark_web_tools.py", "tools/custom_tools.py", "utils/deep_research_engine.py"),
        registered=True, gap="DeepSeek/EveryInfra 付费额度；SearXNG 有 CAPTCHA/空结果",
        action="保留（P0 联网检索）", priority="P0",
        tool_name="unified_search / unified_fetch / social_search", callable=True,
        source_type="http", output_contract="统一检索文本 + 引擎/降级/CAPTCHA/计费标记",
    ),
}


def list_specs(priority: str | None = None, type_prefix: str | None = None) -> list[CapabilitySpec]:
    """按优先级/类型前缀筛选登记项。"""
    items = list(SPECS.values())
    if priority:
        items = [item for item in items if item.priority == priority]
    if type_prefix:
        items = [item for item in items if item.type.startswith(type_prefix)]
    return items


def get_spec(key: str) -> CapabilitySpec:
    if key not in SPECS:
        raise CapabilityError("not_found", f"未登记能力：{key}", location="capability_registry")
    return SPECS[key]


class RegisteredTool(ToolBase):
    """注册表包装器：保留原工具行为，只补齐标准回执。

    只对返回 JSON 的工具补 ``receipt``；纯文本工具（web_fetch/unified_*）原样透传，
    避免把正文改成 JSON 破坏既有提示词与 DAG 用法。失败仍由原工具显式返回。
    """

    def __init__(self, inner: Any, spec: CapabilitySpec) -> None:
        super().__init__()
        self._inner = inner
        self.spec = spec
        self.name = str(getattr(inner, "name", spec.tool_name or spec.key))
        self.description = str(getattr(inner, "description", spec.name))
        self.input_schema = getattr(inner, "input_schema", {})
        self.is_concurrency_safe = bool(getattr(inner, "is_concurrency_safe", True))
        self.is_read_only = bool(getattr(inner, "is_read_only", True))
        self.is_external_tool = bool(getattr(inner, "is_external_tool", False))
        self.is_mcp = bool(getattr(inner, "is_mcp", False))

    async def check_permissions(self, tool_input: dict[str, Any], context: Any) -> Any:
        checker = getattr(self._inner, "check_permissions", None)
        if checker is None:
            return await super().check_permissions(tool_input, context)
        return await checker(tool_input, context)

    def _derive_receipt(self, data: dict[str, Any]) -> dict[str, Any]:
        status = str(data.get("status") or "").lower()
        if status not in {"ok", "empty", "error", "unsupported"}:
            status = "ok" if data.get("success", True) else "error"
        items = data.get("items") or data.get("rows") or []
        row_count = int(data.get("total") or data.get("row_count") or (len(items) if isinstance(items, list) else 0) or 0)
        as_of = str(
            data.get("as_of") or data.get("latest_available_month")
            or data.get("data_cutoff_month") or data.get("monitor_date") or ""
        )
        coverage = data.get("coverage")
        coverage_table = coverage.get("storage_table") if isinstance(coverage, dict) else ""
        source = str(
            data.get("source_name") or data.get("storage_table")
            or coverage_table or self.spec.location
        )
        location = str(data.get("storage_table") or self.spec.location)
        error_type = str(data.get("error_type") or "")
        if status == "error" and not error_type:
            error_type = "upstream_error"
        return build_receipt(
            tool=self.name, tier=self.spec.priority, source=source,
            source_type=self.spec.source_type or "tool", location=location,
            status=status, row_count=row_count, as_of=as_of,
            error_type=error_type, error=str(data.get("reason") or data.get("error") or ""),
        )

    async def call(self, **kwargs: Any) -> ToolChunk:
        result = await self._inner.call(**kwargs)
        if not isinstance(result, ToolChunk):
            return result
        text = "".join(str(getattr(block, "text", "") or "") for block in (result.content or []))
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return result
        if not isinstance(data, dict):
            return result
        if "receipt" not in data:
            data["receipt"] = self._derive_receipt(data)
            data.setdefault("capability", self.spec.key)
            data.setdefault("tier", self.spec.priority)
            return ToolChunk(content=[TextBlock(text=json.dumps(data, ensure_ascii=False, default=str))])
        return result


# ---------------------------------------------------------------------------
# 工具工厂（惰性导入，避免模块导入环）
# ---------------------------------------------------------------------------
def _build(key: str, *, evidence_trace_path: str | None = None,
           knowledge_trace_path: str | None = None) -> list[Any]:
    if key == "miit_db" or key == "miit":
        from tools.miit_tools import MiitSearchModelsTool, MiitGetModelDetailTool
        return [MiitSearchModelsTool(), MiitGetModelDetailTool()]
    if key == "sales_db" or key == "sales":
        from tools.benchmark_sales_tools import BenchmarkMonthlySalesTool
        return [BenchmarkMonthlySalesTool()]
    if key == "policy_db" or key == "policy":
        from tools.benchmark_policy_tools import BenchmarkPolicyDocumentsTool
        return [BenchmarkPolicyDocumentsTool()]
    if key == "policy_record_db" or key == "policy_record":
        from tools.benchmark_policy_tools import PolicyRecordTool
        return [PolicyRecordTool()]
    if key == "price_http" or key == "price_rights":
        from tools.capability_tools import PriceRightsTool
        return [PriceRightsTool()]
    if key == "newcar_rhythm_db" or key == "new_car_rhythm":
        from tools.capability_tools import NewCarRhythmTool
        return [NewCarRhythmTool()]
    if key == "reputation_db" or key == "reputation":
        from tools.capability_tools import ReputationTool
        return [ReputationTool()]
    if key == "social_8020" or key == "social_volume":
        from tools.capability_tools import SocialVolumeTool
        return [SocialVolumeTool()]
    if key == "recall_site" or key == "recall_search":
        from tools.capability_tools import RecallSearchTool
        return [RecallSearchTool()]
    if key == "wechat_mp" or key == "wechat_articles":
        from tools.capability_tools import WechatArticlesTool
        return [WechatArticlesTool()]
    if key == "rsh_hotlist" or key == "hotlist":
        from tools.hotlist_tools import RshHotlistQueryTool
        return [RshHotlistQueryTool()]
    if key == "knowledge_gateway" or key == "knowledge":
        from tools.knowledge_tools import KnowledgeSearchTool
        return [KnowledgeSearchTool(trace_path=knowledge_trace_path)]
    if key == "web_fetch":
        from tools.custom_tools import WebFetchTool
        return [WebFetchTool(evidence_trace_path=evidence_trace_path)]
    if key == "web_search":
        from tools.search_layer import _tool_classes
        UnifiedSearchTool, UnifiedFetchTool, SocialSearchTool = _tool_classes()
        return [
            UnifiedSearchTool(evidence_trace_path=evidence_trace_path),
            UnifiedFetchTool(evidence_trace_path=evidence_trace_path),
            SocialSearchTool(evidence_trace_path=evidence_trace_path),
        ]
    raise CapabilityError(
        "unsupported", f"能力 {key} 未封装为可调工具（已登记，action={SPECS.get(key, None) and SPECS[key].action}）",
        location="capability_registry",
    )


def build_tools(
    key: str,
    *,
    evidence_trace_path: str | None = None,
    knowledge_trace_path: str | None = None,
) -> list[Any]:
    """按登记 key 构造 AgentScope 工具；调用方不再硬编码具体类。"""
    spec = get_spec(key)
    if not spec.callable:
        raise CapabilityError(
            "unsupported", f"{key} 尚未封装为工具：{spec.action}", location="capability_registry",
        )
    tools = _build(key, evidence_trace_path=evidence_trace_path,
                   knowledge_trace_path=knowledge_trace_path)
    return [RegisteredTool(tool, spec) for tool in tools]


def find_tool(
    key: str,
    tool_name: str | None = None,
    *,
    evidence_trace_path: str | None = None,
    knowledge_trace_path: str | None = None,
) -> Any:
    """从能力 key 下取指定工具名；未指定时取第一个。"""
    tools = build_tools(key, evidence_trace_path=evidence_trace_path,
                        knowledge_trace_path=knowledge_trace_path)
    if tool_name:
        for tool in tools:
            if str(getattr(tool, "name", "")) == tool_name:
                return tool
        raise CapabilityError("not_found", f"{key} 下没有工具 {tool_name}", location="capability_registry")
    return tools[0]


def tool_contract(key: str) -> dict[str, Any]:
    """导出工具契约：工具名、入参、出参、回执、错误类型。"""
    spec = get_spec(key)
    contract = spec.as_dict()
    contract["generated_at"] = now_iso()
    if spec.callable:
        tools = build_tools(key)
        contract["tools"] = [
            {
                "name": getattr(tool, "name", ""),
                "description": getattr(tool, "description", ""),
                "input_schema": getattr(tool, "input_schema", {}),
                "output_contract": spec.output_contract,
                "receipt_format": spec.receipt_format,
                "error_types": list(spec.error_types),
            }
            for tool in tools
        ]
    return contract


def export_registry() -> dict[str, Any]:
    """导出完整注册表快照（供清单 md 与审计复用）。"""
    return {
        "contract_version": "v1",
        "generated_at": now_iso(),
        "count": len(SPECS),
        "by_priority": {
            priority: [spec.key for spec in SPECS.values() if spec.priority == priority]
            for priority in ("P0", "P1", "P2")
        },
        "capabilities": [spec.as_dict() for spec in SPECS.values()],
    }


# ---------------------------------------------------------------------------
# 标准调用入口（同步/异步）
# ---------------------------------------------------------------------------
def _extract_payload(result: Any) -> dict[str, Any]:
    chunks = result if isinstance(result, (list, tuple)) else [result]
    text = ""
    for chunk in chunks:
        for block in getattr(chunk, "content", []) or []:
            text += str(getattr(block, "text", "") or "")
    if not text.strip():
        raise CapabilityError("parse_error", "工具返回空文本", location="capability_registry")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {"success": True, "raw": text}
    return data if isinstance(data, dict) else {"success": True, "data": data}


async def invoke_async(key: str, tool_name: str | None = None, **payload: Any) -> dict[str, Any]:
    """按登记 key 调用工具，返回 JSON 结果；失败抛 CapabilityError。"""
    spec = get_spec(key)
    tool = find_tool(key, tool_name)
    try:
        result = await tool.call(**payload)
        data = _extract_payload(result)
    except CapabilityError:
        raise
    except Exception as exc:  # noqa: BLE001 - 外层统一错误类型
        raise CapabilityError(
            "upstream_error", f"{type(exc).__name__}: {exc}",
            source=spec.location, location=spec.tool_name, tier=spec.priority,
        ) from exc
    data.setdefault("capability", spec.key)
    data.setdefault("tier", spec.priority)
    return data


def invoke(key: str, tool_name: str | None = None, **payload: Any) -> dict[str, Any]:
    """同步调用入口；已有事件循环时在独立线程执行。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(invoke_async(key, tool_name, **payload))

    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(lambda: asyncio.run(invoke_async(key, tool_name, **payload)))
        return future.result()
