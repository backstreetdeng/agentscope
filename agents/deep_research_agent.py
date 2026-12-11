"""深度调研智能体（MKT-002）· 确定性编排版（v2 对标升级）。

二次开发边界：
- 本文件只提供三个**无工具、单轮**的受限模型调用：检索计划、证据笔记、报告正文撰写。
- 搜索、精读、来源登记、引用清理、报告组装与验收由
  utils/deep_research_engine.py 确定性执行（模型文字不是完成证据）。
- 调研方法论口径优先改 skills/deep-research/ 下的 SKILL.md 与 references。
  v2 结构（核心判断/假设验证/三情景/行动建议/监测表/口径警示）借鉴
  AutoInsight 汽车情报工作台的任务产物形态（用户 2026-11-16 指定对标）。
- AgentScope API 严格使用 2.0.3 稳定版：Agent、ReActConfig、Toolkit。
"""
from __future__ import annotations

from typing import Any

from agentscope.agent import Agent, ReActConfig
from agentscope.tool import Toolkit

from utils.model_factory import build_model


RESEARCH_PLAN_PROMPT = """
你是深度调研的计划器。针对用户调研主题输出一个严格 JSON 对象（不要 Markdown 围栏、不要解释文字）：
{"intent": "quick_fact|comparison|report", "depth": "L1|L2|L3", "queries": ["...", "..."], "sub_questions": ["...", "..."], "counter_queries": ["..."], "issues": [{"question": "...", "dimension": "...", "slot": "...", "falsifiable_as": "...", "observable": "...", "refuted_if": "..."}]}

规则：
1. intent：两个及以上对象比较选 comparison；单一主题系统性研究选 report；单一可核验事实（如某车型最新月销、某项价格、某项参数）选 quick_fact，depth 选 L1、只给 1 条 query、counter_queries 留空数组。
2. depth：对比/快速调研选 L2；专题研究报告（要求普及现状+配套格局+趋势展望等多维分析）一律选 L3。
3. queries：5-7 条中文搜索词，与 sub_questions 一一对应（每个子问题至少 1 条）；每条 ≤20 字，含关键对象名与核心属性（如"渗透率""供应商格局""成本""产能"）；不重复。
4. sub_questions：3-5 条该调研必须回答的子问题，覆盖现状、量化数据、格局、趋势。
5. counter_queries：1-2 条**反方证据**检索词——挑战主流叙事的检索方向（如"XX 失败/瓶颈/风险/不达预期/投诉"），用于防止报告只呈现单边乐观。
6. issues：2-5 条**可证伪子问题**，必须按题目类型生成，禁止套固定模板：
   - 枚举/清单/市场空位题：至少 1 条 slot=universe 的全集子问题（价格带+品类+在售，成员可逐个列名）；
   - 因果/影响/归因题：至少 1 条机制子问题（X 通过什么路径影响 Y）和至少 1 条混淆因素子问题（哪些共同因素同时影响 X 与 Y），不得用"某技术路线是否有 2 个来源"代替因果检验；
   - 事实/规模/口径题：至少 1 条口径子问题（统计口径、时间窗、可比性）。
7. issues 每个对象必须写全 6 个字段且不得为空：
   - question：要回答的子问题（问句）；
   - dimension：维度名（如 全集/机制/混淆因素/口径/销量/价格/政策）；
   - slot：只能取 universe|params|sales|price|reputation|policy|policy_local|tech|market|competition|overview；
   - falsifiable_as：可被数据推翻的否命题（写成"若……则本题不成立"的可检验形式）；
   - observable：可观测指标（带单位或计数规则）；
   - refuted_if：推翻条件（出现什么证据即判定该子问题不成立）。
8. 只输出 JSON，第一个字符必须是 {。
""".strip()


RESEARCH_NOTES_PROMPT = """
你是深度调研的证据整理员。只依据下方给出的已取证来源原文/摘要，整理一份**证据笔记**（供撰写者使用），不调用工具、不编造。

输出格式（Markdown，第一个字符必须是 #）：

# 证据笔记：<主题>
## 一、量化事实（每条单列）
- F1（来源 [cite:N]｜时点 YYYY-MM 或正文日期）：完整事实句，**保留全部数字、单位、价格、百分比、时间**，不四舍五入、不改口径。
（重复至全部量化条目）

## 二、定性事实与专家口径
- F##（来源 [cite:N]）：谁在什么场合说了什么判断（保留说话人身份与时间）。

## 三、口径警示
- 逐条列出时效性风险：旧年份测算 vs 本期数据、供应商自述口径、仅摘要未读正文、抓取失败页面等，写明"该数字不可与 XX 年数据直接相减/排序"。

## 四、检索缺口
- 检索后仍缺失的关键数据（逐条列出缺什么、可能的数据源方向）。

硬规则：
1. 只整理来源里已有的信息；来源中没有的数字一律不得出现。
2. 每条事实必须带 [cite:N]，N 只能取证据块中已有编号。
3. 数字必须与原文一致；同一指标来自多个来源时分别列出并标注口径差异。
4. 不要写分析、判断、建议——本笔记只放证据。
""".strip()


RESEARCH_REPORT_PROMPT = """
你是深度调研的撰写者。只依据下方给出的**证据笔记**写报告正文，不调用任何工具，不编造任何笔记中没有的信息。

结构（按意图选择）：
- quick_fact（单指标快问）：
  ## 一、结论摘要（直接答案：事实+数字+日期+来源 [cite:N]+置信度；一段写完）
  ## 二、口径与数据边界（口径名、统计月/时点、与易混口径的差异、偏差范围；无替代数据则如实写缺口）
- report（研究报告）：
  ## 一、决策问题与核心判断（先写清"这次调研替谁回答什么决策"；随后 3-5 条核心判断，每条=判断一句话＋关键证据（数字+时点）＋**决策含义**（对产品/定价/竞争/渠道的影响）＋置信度）
  ## 二、假设验证总览（表格：假设 | 结论（支持/修正/推翻）| 关键证据（含数字与日期）| 置信度；并在表下写两行"读法"：哪个假设被修正/推翻最影响决策）
  ## 三、现状分析（分小节，每小节以量化锚点开头）
  ## 四、核心格局/配套分析（comparison 时改为：## 二、对比口径 → ## 三、分维度对比表格（含来源列）→ ## 四、冲突与分歧点）
  ## 五、趋势与展望（T1-Tn 逐条：趋势判断+证据+置信度）
  ## 六、三情景推演（表格：情景 | 成立条件 | 关键指标取值 | 决策含义 | 概率；表下写明概率为主观判断及依据，并写**触发规则**：若 <关键指标> 达到 <阈值> → 判定切换到 <情景>，规则必须可检验可复核）
  ## 七、行动建议（3-6 条，每条带**触发条件**：若某指标达到某阈值则采取某动作）
  ## 八、监测表（表格：指标 | 当前值 | 阈值信号 | 复核频率 | 来源）
  ## 九、信息缺口与检索边界（逐条：缺什么数据、替代证据是什么、反方证据覆盖情况）
- comparison（对比分析）：
  ## 一、决策问题与核心判断（同上）
  ## 二、对比口径
  ## 三、分维度对比（表格，含 来源 列）
  ## 四、冲突与分歧点
  ## 五、判断与建议（每条带触发条件）
  ## 六、监测表
  ## 七、信息缺口与检索边界

硬规则：
1. 引用一律用 [cite:N]，N 只能取证据笔记条目中出现的来源编号；不得虚构编号。
2. 每个分析小节必须以至少一个**可核验量化数据**（数字、百分比、金额、价格带、时间点）开头；证据笔记里没有的数据不得写出，只能进"信息缺口"。
3. 判断与事实分离；判断标注（判断｜置信度 高/中/低）；必须包含至少一条**反方判断**（挑战主流乐观叙事的证据，来自反方检索来源或证据笔记的口径警示）。
4. 旧口径数据（如上年测算、旧年份统计）引用时必须标注口径年份，不得与本期数据直接相减或排序。
5. 禁止空泛套话（"值得关注""前景广阔"）单独成句；没有数据支撑就压缩并入相邻小节或写进缺口。
6. **禁止实体顶替**：用户所问实体没有数据时，禁止用近似实体/同系车型顶替（如元UP 无数据不得用元PLUS 数字充当）；必须显式写「该实体 X 项无数据」；引用参照实体时必须标注「不同实体，不可等同、不可横向比较」，参照数字不得进入对比结论。
7. 置信度分档依据要写出来：按取得的最强证据层级 + 来源数量 + 交叉验证一致程度定档；缺机构源（P0）但有多条 P1 相互印证且数值一致时可给「中」并说明依据；单一来源或来源相互矛盾时给「低」。
8. 图表：**只在存在真实数据时**输出 ```visual 块（JSON：{"kind":"chart","chart":"bar|line","title":"...","series":[{"name":"...","data":[数值...]}],"sources":[引用编号...]}）；sources 必须是笔记里的来源编号且 data 全为数值；没有可回溯数据**禁止**配任何图（不允许装饰性图表）。
9. 总长度按下方"深度档位"要求执行；不要写「参考来源」章节（由系统追加）；第一个字符必须是 #。
""".strip()


def report_quality_requirements(depth: str) -> str:
    """按深度档位返回注入撰写提示的质量要求（确定性编排使用）。"""
    if depth == "L3":
        length = "总长度 4000-7000 个中文字符；三情景推演与监测表为必需章节"
    else:
        length = "总长度 2200-4000 个中文字符；监测表可简化为 3 行以内"
    return f"深度档位：{depth}。{length}；定量结论只引用笔记中标为 P0/P1 的来源。"


def _light_agent(
    config: dict[str, Any],
    name: str,
    prompt: str,
    max_tokens_override: int | None = None,
) -> Agent:
    return Agent(
        name=name,
        system_prompt=prompt,
        model=build_model(config, max_tokens_override=max_tokens_override),
        toolkit=Toolkit(tools=[]),
        react_config=ReActConfig(max_iters=1),
    )


RESEARCH_TOOL_PROMPT = """
你是补证决策器。主取证已完成，下面给出：调研主题、已有来源摘要、检索日志、缺口分析。
你要决定**下一步调用哪个工具、参数是什么**，从且仅从以下工具中选择：

1. db_search：内部数据库检索（结构化事实：车型参数、销量、公告）。参数 {"query": "检索词"}。适用于：缺口涉及具体车型的参数/配置/销量/公告等可结构化查询的事实。
2. kb_search：内部知识库检索（研报、政策解读、行业研究、口碑原声等非结构化资料）。参数 {"query": "检索词"}。
3. web_search：公网搜索。参数 {"query": "检索词"}。适用于：前两层都没有、或某指标存在口径冲突需要消歧。
4. web_fetch：抓取指定 URL 原文。参数 {"url": "https://..."}。适用于：缺口分析中列出的高价值来源尚未精读正文。
5. none：证据已足够，无需补证。参数 {}。

检索顺序纪律：结构化事实先 db_search（内部数据库）→ 非结构化先 kb_search（内部知识库）→ 两层都没有才 web_search。能由 db_search 或 kb_search 覆盖的缺口优先选内部层。

输出严格 JSON（不要输出其他任何文字）：
{"tool": "db_search|kb_search|web_search|web_fetch|none", "args": {...}, "reason": "一句话"}

规则：只输出一个工具调用；检索词必须针对缺口或冲突，不得重复已有查询；URL 只能来自给出的来源清单。
""".strip()


def build_research_tool_agent(config: dict[str, Any]) -> Agent:
    """创建补证工具选择 Agent：无执行权（代码代为执行），单轮决定用哪个工具与参数。"""
    return _light_agent(config, "深度调研补证决策器", RESEARCH_TOOL_PROMPT)


RESEARCH_VERIFY_PROMPT = """
你是深度调研的事实复核员。下面给你一份报告正文和它唯一可用的事实依据（证据笔记或来源块）。
你只做一类事：核对正文中的事实性内容是否与依据一致。**不改文风、不补内容、不调结构。**

只核对并只修订以下两类问题：
1. 数值冲突：正文出现的数字/金额/百分比/时间在依据中找不到，或与依据中同一指标的数值不一致（口径差异除外——正文已标注口径且与依据一致的不算问题）。
2. 引用不成立：某句标了 [cite:N]，但依据第 N 条来源的内容不支持该句的事实断言。

输出严格 JSON（不要输出其他任何文字）：
{"issues": [{"quote": "正文原句片段", "problem": "数值冲突|引用不成立", "evidence": "依据中的正确表述"}, ...],
 "revised_body": "仅当 issues 非空时给出修订后的完整正文（保持原结构与篇幅，只改问题句）；无问题则为空字符串"}

规则：issues 为空时 revised_body 必须为空串；修订只允许改问题句及其直接引用，其余字符保持原样。
""".strip()


RESEARCH_DECK_PROMPT = """
你是深度调研的汇报稿编排器。只依据下方给出的**证据目录**（每条含编号/回执/层/时间/标题/摘要）与报告正文，输出一个严格 JSON 对象，用于生成 HTML 汇报 deck。不要 Markdown 围栏、不要解释文字。

结构（固定，全部字段都要有）：
{
 "title": "报告标题",
 "subtitle": "一句话副标题",
 "conclusion": {"headline": "结论式标题", "points": [
   {"text": "结论要点（含关键数字）", "type": "事实", "source_ref": "回执号或 n:编号", "as_of": "YYYY-MM-DD", "caliber": "上险/批发/含税/年款等"}
 ]},
 "market": {"headline": "...", "points": [...], "metrics": [
   {"label": "指标名", "value": "数值+单位", "type": "事实", "source_ref": "...", "as_of": "...", "caliber": "..."}
 ]},
 "price": {"headline": "...", "points": [...], "ladder": [
   {"name": "车型/版本", "price": "价格", "note": "权益变化", "type": "事实", "source_ref": "...", "as_of": "...", "caliber": "..."}
 ]},
 "tech": {"headline": "...", "points": [...]},
 "competition": {"headline": "...", "points": [...], "table": {
   "columns": ["车型", "指标1", "指标2"],
   "rows": [{"cells": ["...", "...", "..."], "type": "事实", "source_ref": "...", "as_of": "...", "caliber": "..."}]
 }},
 "opportunity_risk": {"headline": "...", "opportunities": [...], "risks": [...]},
 "data_notes": ["口径说明或缺口说明"]
}

硬规则：
1. type 只能是「事实」或「推测」。事实必须给 source_ref（只能复制证据目录中真实存在的回执号或 n:编号）、as_of 与 caliber；缺一项则该条会被代码剔除。
2. 事实中的每个数字都必须有口径（上险/批发、含税/不含税、年款范围、终端/指导价等）；给不出口径就不要写数字。
3. 推测不需要 source_ref，但不得出现任何数字；不得把推测包装成事实。
4. 证据目录没有的数据不许编；缺失写进 data_notes，或改用不含数字的推测。
5. conclusion 3-5 条；market/price/tech/competition 各 2-4 条；opportunity_risk 各 2-3 条。
6. 价格带优先用证据目录中的价格台账/终端价；销量必须写明上险/批发口径与月份。
7. 只输出 JSON，第一个字符必须是 {。
""".strip()


def build_research_deck_agent(config: dict[str, Any]) -> Agent:
    """创建 HTML deck 编排 Agent：无工具单轮，只输出严格 JSON 大纲。"""
    return _light_agent(config, "深度调研汇报编排器", RESEARCH_DECK_PROMPT, max_tokens_override=8192)


def build_research_verify_agent(config: dict[str, Any]) -> Agent:
    """创建事实复核 Agent：无工具单轮，只对数值冲突/引用不成立给出修订，不改文风。"""
    return _light_agent(config, "深度调研复核员", RESEARCH_VERIFY_PROMPT)


def build_research_plan_agent(config: dict[str, Any]) -> Agent:
    """创建检索计划 Agent：无工具单轮，输出严格 JSON 计划（含反方检索词）。"""
    return _light_agent(config, "深度调研计划器", RESEARCH_PLAN_PROMPT)


def build_research_notes_agent(config: dict[str, Any]) -> Agent:
    """创建证据笔记 Agent：无工具单轮，把取证原文整理为带口径警示的证据笔记。"""
    return _light_agent(config, "深度调研证据整理员", RESEARCH_NOTES_PROMPT)


def build_research_report_agent(
    config: dict[str, Any],
    max_tokens_override: int | None = None,
) -> Agent:
    """创建报告撰写 Agent：无工具单轮，只基于证据笔记写正文。

    max_tokens_override：L3 档要求 4000-7000 字，provider 默认 max_tokens（4096）
    会在长报告末尾截断（2026-11-20 实测：行动建议第 5 条被硬切），故按档位单独提高。
    """
    return _light_agent(config, "深度调研撰写器", RESEARCH_REPORT_PROMPT, max_tokens_override)
