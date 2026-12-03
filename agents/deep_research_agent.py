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
{"intent": "comparison|report", "depth": "L2|L3", "queries": ["...", "..."], "sub_questions": ["...", "..."], "counter_queries": ["..."]}

规则：
1. intent：两个及以上对象比较选 comparison；单一主题系统性研究选 report；单一可核验事实选 L1 并只给 1 条 query、counter_queries 留空数组。
2. depth：对比/快速调研选 L2；专题研究报告（要求普及现状+配套格局+趋势展望等多维分析）一律选 L3。
3. queries：5-7 条中文搜索词，与 sub_questions 一一对应（每个子问题至少 1 条）；每条 ≤20 字，含关键对象名与核心属性（如"渗透率""供应商格局""成本""产能"）；不重复。
4. sub_questions：3-5 条该调研必须回答的子问题，覆盖现状、量化数据、格局、趋势。
5. counter_queries：1-2 条**反方证据**检索词——挑战主流叙事的检索方向（如"XX 失败/瓶颈/风险/不达预期/投诉"），用于防止报告只呈现单边乐观。
6. 只输出 JSON，第一个字符必须是 {。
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

结构（按意图二选一）：
- report（研究报告）：
  ## 一、决策问题与核心判断（先写清"这次调研替谁回答什么决策"；随后 3-5 条核心判断，每条=判断一句话＋关键证据（数字+时点）＋**决策含义**（对产品/定价/竞争/渠道的影响）＋置信度）
  ## 二、假设验证总览（表格：假设 | 结论（支持/修正/推翻）| 关键证据（含数字与日期）| 置信度；并在表下写两行"读法"：哪个假设被修正/推翻最影响决策）
  ## 三、现状分析（分小节，每小节以量化锚点开头）
  ## 四、核心格局/配套分析（comparison 时改为：## 二、对比口径 → ## 三、分维度对比表格（含来源列）→ ## 四、冲突与分歧点）
  ## 五、趋势与展望（T1-Tn 逐条：趋势判断+证据+置信度）
  ## 六、三情景推演（表格：情景 | 成立条件 | 关键指标取值 | 决策含义 | 概率；表下写明概率为主观判断及依据）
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
6. 总长度按下方"深度档位"要求执行；不要写「参考来源」章节（由系统追加）；第一个字符必须是 #。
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
