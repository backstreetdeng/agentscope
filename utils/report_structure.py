# -*- coding: utf-8 -*-
"""深度研报结构模板与写作规则（对标 autoinsight 真实成品拆解，2026-12-10）。

拆解依据：
- 报告 d:/work/.../20-25万方盒子位置研究.md（279 行 11 章，逐章拆解见 TASKS/MKT-002）
- 演示 埃安_Ray7_深度研报.pptx（12 页 XML 解包，全部结论式标题）

两条规则贯穿（可复制，不依赖设计能力）：
R1 结论先行：标题句即结论（"名义上有 6 个位置，能下注的只有 1 个"），
   每节一结论 + 证据，判读句显式写（"判读：""这不是产品力的胜负，是需求方向的胜负"）。
R2 诚实边界：置信度逐条标注（高/中高/中）、口径声明置顶并双口径并陈、
   信息缺口独立成章（弱证据明说）、反方证据独立成章且附回应。

本模块只提供结构描述与规则常量；渲染见 utils/report_pptx.py。
"""

# 报告章节骨架（顺序即论证顺序）：key/标题/承担论证/必填要素
REPORT_TEMPLATE = [
    {"key": "answer", "title": "先给答案", "role": "核心判断表（判断+置信度+决策含义）",
     "requires": ["judgment_table", "most_counterintuitive"]},
    {"key": "hypotheses", "title": "假设验证总览", "role": "开工假设逐条给结果（支持/推翻/修正/部分支持）",
     "requires": ["hypothesis_table"]},
    {"key": "caliber", "title": "口径", "role": "判定标准与价格带切法，双口径并陈不混用",
     "requires": ["definition", "narrow_vs_wide", "data_caliber"]},
    {"key": "capacity", "title": "真实容量", "role": "数字组 + 判读（容量/价格/集中度一句话串起）",
     "requires": ["stat_group", "verdict"]},
    {"key": "map", "title": "位置地图", "role": "对比矩阵 + 全量清单表 + 判定标准 + 趋势图",
     "requires": ["comparison_matrix", "full_list_table", "trend_chart"]},
    {"key": "gaps_verify", "title": "空位逐个验伪", "role": "每个空位：表面看/实际是/结论/置信度+缺口",
     "requires": ["surface_vs_actual", "conclusion", "confidence"]},
    {"key": "counter", "title": "反方证据", "role": "最强反驳 2-3 条 + 逐条回应 + 影响哪条判断",
     "requires": ["rebuttals", "responses", "evidence_blank_declaration"]},
    {"key": "scenarios", "title": "三情景与触发条件", "role": "情景表（成立条件/关键指标/概率）+ 可检验触发规则",
     "requires": ["scenario_table", "trigger_rules"]},
    {"key": "monitor", "title": "监测表", "role": "指标/当前值/阈值信号/复核频率/来源",
     "requires": ["monitor_table"]},
    {"key": "gaps", "title": "信息缺口", "role": "弱证据与无证据项逐条列出，标最需补的一块",
     "requires": ["gap_list"]},
    {"key": "sources", "title": "来源清单", "role": "正文实际引用 + 查过但未采用（含失败原因）",
     "requires": ["used_sources", "rejected_sources"]},
]

# 写作规则（供提示词/评审共用的机器可读版）
WRITING_RULES = {
    "conclusion_first": "标题句必须是可反驳的判断句，带数字优先；禁止『XX 分析』『XX 概览』式标题",
    "one_point_per_section": "每节只论证一个判断：结论句 → 证据（数字+日期+来源）→ 判读句",
    "evidence_format": "关键证据必须 数字+日期+来源 三件套，来源紧跟句末括号",
    "confidence": "每个核心判断与每个验伪结论给置信度（高/中高/中），并写明缺口",
    "caliber_top": "口径声明置顶（结论日期｜数据截止｜口径），双口径并陈不混用",
    "counter_evidence": "必须设反方章节，逐条回应；检索不到反例也要声明证据空白",
    "gap_disclosure": "信息缺口独立成章，量化偏差（如 ±15%），不许藏",
    "trigger_rules": "情景必须配可检验的触发条件（若 X → 则 Y），可入监测表复核",
}

# PPT 页面骨架（对标 12 页解包结果）：版式名/要素/信息量参考
DECK_TEMPLATE = [
    {"layout": "cover", "elements": ["主标题（结论式副题）", "REPORT NO + 定位语", "发布基准日", "结论摘要段"], "ref_chars": 571},
    {"layout": "agenda", "elements": ["目录与核心结论概览", "发布基准日"], "ref_chars": 658},
    {"layout": "conclusion", "elements": ["kicker（CORE CONCLUSION）", "结论式标题", "对照卡（如 入门 vs 顶配）", "来源页脚"], "ref_chars": 1301},
    {"layout": "section_body", "elements": ["kicker（01 // 章节名）", "结论式标题", "支撑副题（一句话展开）", "数字卡/对比条/图表图", "来源页脚 + PAGE n/N"], "ref_chars": 1200},
    {"layout": "scenario", "elements": ["概率分级（悲观/基准/乐观 + 百分比）", "主航道标注", "触发指标"], "ref_chars": 1551},
]
