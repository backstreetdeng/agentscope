# -*- coding: utf-8 -*-
"""产业情报语义槽位（INTEL-001，2026-12-06）。

只做确定性规则解析，不调模型：
- 从用户一句话抽取 line（召回/政策/出海/质量）、实体（品牌/车型/零部件/地区/时间窗）、期望产出；
- 不确定就返回 clarify，不默认套线路、不猜车型；
- 实体识别复用 `utils.research_semantic.extract_entities` 的词表与正则，不另建第二套目录。

边界：本模块不查库、不采数据，只输出槽位与回问问题，供 `utils/intel_pipeline.py` 消费。
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from utils import research_semantic as sem

LINE_LABELS = {
    "recall": "召回（市场监管总局召回中心）",
    "policy": "政策（政府网 + 北京/上海/广东）",
    "export": "出海（NHTSA，美国召回口径）",
    "quality": "质量情报（车质网投诉 + CnEVPost 线索）",
}

# 关键词按优先级从强到弱；同一句话可命中多条线路（用户明确说了多条时不算不确定）。
_LINE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("recall", ("召回", "缺陷", "备案", "召回编号", "召回公告")),
    ("policy", ("政策", "补贴", "购置税", "以旧换新", "法规", "准入", "标准", "实施细则")),
    ("export", ("出海", "出口", "海外", "NHTSA", "美国", "欧盟", "欧洲")),
    ("quality", ("投诉", "质量", "口碑", "故障", "维权", "异响", "漏油", "车质网", "问题")),
)
_PART_WORDS = (
    "电池", "电驱", "电机", "电控", "车机", "智驾", "辅助驾驶", "刹车", "制动", "转向",
    "悬架", "空调", "轮胎", "发动机", "变速箱", "充电", "座椅", "车灯", "大灯", "门锁",
)

_OUTPUT_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("日报", ("日报", "每日", "今天的情报")),
    ("专题", ("专题", "深度", "分析报告", "专项")),
)


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def _lines(question: str) -> tuple[list[str], list[str]]:
    """返回 (明确线路, 命中关键词)。线路按固定顺序去重。"""
    text = str(question or "")
    hits: list[str] = []
    matched: list[str] = []
    for line, words in _LINE_RULES:
        found = [w for w in words if w in text]
        if found:
            hits.append(line)
            matched.extend(found)
    return hits, matched


def _time_window(question: str) -> dict[str, str]:
    text = str(question or "")
    today = date.today()
    m = re.search(r"(?:最近|近|过去)\s*(\d{1,3})\s*天", text)
    if m:
        days = max(1, int(m.group(1)))
        return {"start": (today - timedelta(days=days - 1)).isoformat(),
                "end": today.isoformat(), "label": f"最近{days}天", "days": str(days)}
    if "本周" in text or "这周" in text:
        start = today - timedelta(days=today.weekday())
        return {"start": start.isoformat(), "end": today.isoformat(), "label": "本周",
                "days": str((today - start).days + 1)}
    if "本月" in text or "这个月" in text:
        return {"start": today.replace(day=1).isoformat(), "end": today.isoformat(),
                "label": "本月", "days": str(today.day)}
    years = sorted({int(y) for y in re.findall(r"20\d{2}", text)})
    if years:
        start = f"{years[0]}-01-01"
        end = today.isoformat() if years[-1] == today.year else f"{years[-1]}-12-31"
        return {"start": start, "end": end, "label": f"{years[0]}-{years[-1]}",
                "days": ""}
    # 默认「最近 30 天」，并在结果里标注，不当作精确时间窗。
    return {"start": (today - timedelta(days=29)).isoformat(), "end": today.isoformat(),
            "label": "最近30天（默认）", "days": "30"}


def _output(question: str) -> str:
    text = str(question or "")
    for label, words in _OUTPUT_RULES:
        if any(w in text for w in words):
            return label
    return "清单"


def parse(question: str) -> dict[str, Any]:
    """解析一句话；返回 ok/clarify/slots/trace。

    - 没有任何线路关键词：ok=False，clarify 列出四条线路；
    - 质量/召回类问题提到车型但词表识别不到：ok=False，要求补充品牌/车型，不猜；
    - 其余返回 ok=True 与槽位。
    """
    text = str(question or "").strip()
    if not text:
        return {
            "ok": False,
            "clarify": "请说明你要看哪类情报：召回、政策、出海或质量投诉？",
            "slots": {}, "trace": {"reason": "empty_question"},
        }

    lines, matched = _lines(text)
    entities = sem.extract_entities(text)
    parts = [w for w in _PART_WORDS if w in text]
    window = _time_window(text)
    output = _output(text)
    model_centric = any(w in text for w in ("车", "车型", "款", "品牌")) or bool(parts)

    trace: dict[str, Any] = {
        "question": text,
        "matched_keywords": matched,
        "entities_raw": entities,
        "time_window": window,
    }

    if not lines:
        return {
            "ok": False,
            "clarify": "没识别到情报类别。你要看：① 汽车召回 ② 政策 ③ 出海 ④ 质量投诉？",
            "slots": {"output": output, "time_window": window},
            "trace": {**trace, "reason": "line_unresolved"},
        }

    slots = {
        "lines": lines,
        "line_labels": [LINE_LABELS[line] for line in lines],
        "brands": entities.get("brands") or [],
        "models": entities.get("models") or [],
        "regions": entities.get("regions") or [],
        "parts": parts,
        "years": entities.get("years") or [],
        "time_window": window,
        "output": output,
    }

    # 质量线如果明确指车但没识别到品牌/车型，回问，不拿全部线索冒充。
    if "quality" in lines and model_centric and not (slots["brands"] or slots["models"]):
        return {
            "ok": False,
            "clarify": "质量情报需要具体品牌或车型，请补充（例如“比亚迪海豹最近有什么投诉”）。",
            "slots": slots,
            "trace": {**trace, "reason": "model_unresolved"},
        }
    # 召回线不强制车型：召回清单本身可按时间窗返回全部。
    return {"ok": True, "clarify": "", "slots": slots, "trace": {**trace, "reason": "ok"}}
