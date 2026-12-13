"""深度调研 HTML deck 生成层（MKT-002）。

输入：深研现有证据包（sources）+ 结构化 deck 大纲（模型产出，严格 JSON）。
输出：单文件自包含 HTML（内联 CSS/JS，无外网字体、无外部图片），固定结构：

封面 → 目录 → 结论 → 市场格局 → 价格带 → 技术路线 → 竞争态势 → 机会与风险 → 数据来源

硬规则（代码强校验，不靠模型自觉）：
- 每条事实必须标「事实」并挂 source_ref（回执号或来源编号）与时间；
- 事实中的数字必须同时给口径（如 上险/批发、含税/不含税、年款范围）；
- 推测必须标「推测」，不得冒充实测；
- 无出处的数字一律剔除，不上页，并在来源页列出「已剔除」与缺口。

边界：只消费证据包，不取数、不改竞品对标、不写业务库。
"""
from __future__ import annotations

import html
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

REQUIRED_SECTIONS = ("market", "price", "tech", "competition", "opportunity_risk")
SECTION_TITLES = {
    "market": ("市场格局", "MARKET LANDSCAPE"),
    "price": ("价格带", "PRICE BAND"),
    "tech": ("技术路线", "TECHNOLOGY ROADMAP"),
    "competition": ("竞争态势", "COMPETITIVE LANDSCAPE"),
    "opportunity_risk": ("机会与风险", "OPPORTUNITY & RISK"),
}
DIGIT_RE = re.compile(r"\d")


def _esc(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def _has_digit(text: str) -> bool:
    return bool(DIGIT_RE.search(str(text or "")))


def _ref_maps(evidence: list[dict[str, Any]]) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    by_ref: dict[str, dict[str, Any]] = {}
    receipt_to_n: dict[str, int] = {}
    for item in evidence:
        n = int(item.get("n") or 0)
        by_ref[f"n:{n}"] = item
        if item.get("receipt"):
            by_ref[str(item["receipt"])] = item
            receipt_to_n[str(item["receipt"])] = n
        if item.get("title"):
            by_ref[str(item["title"])[:60]] = item
    return by_ref, receipt_to_n


def _resolve_ref(ref: str, by_ref: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    ref = str(ref or "").strip()
    if not ref:
        return None
    if ref in by_ref:
        return by_ref[ref]
    if ref.upper().startswith("N:"):
        return by_ref.get(f"n:{ref.split(':', 1)[1]}")
    plain = re.fullmatch(r"[Ss]?(\d+)", ref)
    if plain:
        return by_ref.get(f"n:{int(plain.group(1))}")
    # 宽松匹配：模型可能带回执前后空白或截断标题
    for key, item in by_ref.items():
        if ref and (ref in key or key in ref):
            return item
    return None


def _clean_point(point: dict[str, Any], by_ref: dict[str, dict[str, Any]],
                 dropped: list[dict[str, str]], where: str,
                 force_inference: bool = False) -> dict[str, Any] | None:
    text = str(point.get("text") or "").strip()
    kind = "推测" if force_inference else str(point.get("type") or "").strip()
    if not text:
        return None
    if kind not in {"事实", "推测"}:
        dropped.append({"where": where, "text": text, "reason": "未标注事实/推测"})
        return None
    ref = str(point.get("source_ref") or "").strip()
    as_of = str(point.get("as_of") or "").strip()
    caliber = str(point.get("caliber") or "").strip()
    source = _resolve_ref(ref, by_ref) if ref else None
    if kind == "事实":
        if not source:
            dropped.append({"where": where, "text": text, "reason": "事实无有效来源引用"})
            return None
        if not as_of:
            as_of = str(source.get("as_of") or "").strip()
        if not as_of:
            dropped.append({"where": where, "text": text, "reason": "事实缺时间"})
            return None
        if _has_digit(text) and not caliber:
            dropped.append({"where": where, "text": text, "reason": "事实数字缺口径"})
            return None
    else:
        # 允许“有依据的推测”带数字，但必须同时给出引用/时间/口径，避免无出处数字上页。
        if _has_digit(text) and not (source and as_of and caliber):
            dropped.append({"where": where, "text": text,
                            "reason": "推测中的数字缺来源/时间/口径"})
            return None
    return {
        "text": text, "type": kind,
        "n": int(source.get("n") or 0) if source else 0,
        "as_of": as_of, "caliber": caliber,
        "tier": str(source.get("tier") or "") if source else "",
    }


def _clean_table(table: dict[str, Any], by_ref: dict[str, dict[str, Any]],
                 dropped: list[dict[str, str]], where: str) -> dict[str, Any] | None:
    if not isinstance(table, dict):
        return None
    columns = [str(col) for col in (table.get("columns") or []) if str(col).strip()]
    rows: list[dict[str, Any]] = []
    for row in table.get("rows") or []:
        cells = [str(cell) for cell in (row.get("cells") or [])]
        if not cells:
            continue
        kind = str(row.get("type") or "事实").strip()
        ref = str(row.get("source_ref") or "").strip()
        source = _resolve_ref(ref, by_ref) if ref else None
        as_of = str(row.get("as_of") or (source or {}).get("as_of") or "").strip()
        caliber = str(row.get("caliber") or "").strip()
        joined = " ".join(cells)
        if kind == "事实" and (not source or not as_of):
            dropped.append({"where": where, "text": joined, "reason": "表格事实缺来源或时间"})
            continue
        if _has_digit(joined) and not caliber:
            dropped.append({"where": where, "text": joined, "reason": "表格数字缺口径"})
            continue
        rows.append({
            "cells": cells, "type": kind, "n": int(source.get("n") or 0) if source else 0,
            "as_of": as_of, "caliber": caliber,
        })
    if not columns or not rows:
        return None
    return {"columns": columns, "rows": rows}


def validate_outline(outline: dict[str, Any], evidence: list[dict[str, Any]]) -> dict[str, Any]:
    """清洗大纲：事实必须有来源/时间/口径，违规项剔除并留痕。"""
    by_ref, receipt_to_n = _ref_maps(evidence)
    dropped: list[dict[str, str]] = []
    clean: dict[str, Any] = {
        "title": str(outline.get("title") or "").strip(),
        "subtitle": str(outline.get("subtitle") or "").strip(),
        "conclusion": {"headline": "", "points": []},
        "sections": {},
        "data_notes": [str(x) for x in (outline.get("data_notes") or []) if str(x).strip()],
        "dropped": dropped,
        "receipt_to_n": receipt_to_n,
    }
    conclusion = outline.get("conclusion") or {}
    if isinstance(conclusion, dict):
        clean["conclusion"]["headline"] = str(conclusion.get("headline") or "").strip()
        for point in conclusion.get("points") or []:
            item = _clean_point(point, by_ref, dropped, "结论")
            if item:
                clean["conclusion"]["points"].append(item)
    for key in REQUIRED_SECTIONS:
        raw = outline.get(key) or {}
        if not isinstance(raw, dict):
            raw = {}
        section: dict[str, Any] = {
            "headline": str(raw.get("headline") or "").strip(),
            "points": [], "metrics": [], "table": None, "ladder": [],
            "opportunities": [], "risks": [],
        }
        for point in raw.get("points") or []:
            item = _clean_point(point, by_ref, dropped, SECTION_TITLES[key][0])
            if item:
                section["points"].append(item)
        for metric in raw.get("metrics") or []:
            item = _clean_point({
                "text": f"{metric.get('label') or ''}：{metric.get('value') or ''}",
                "type": metric.get("type") or "事实",
                "source_ref": metric.get("source_ref"),
                "as_of": metric.get("as_of"),
                "caliber": metric.get("caliber"),
            }, by_ref, dropped, SECTION_TITLES[key][0])
            if item:
                item["label"] = str(metric.get("label") or "")
                item["value"] = str(metric.get("value") or "")
                section["metrics"].append(item)
        section["table"] = _clean_table(raw.get("table") or {}, by_ref, dropped,
                                        SECTION_TITLES[key][0])
        for row in raw.get("ladder") or []:
            point = _clean_point({
                "text": f"{row.get('name') or ''}：{row.get('price') or ''}",
                "type": row.get("type") or "事实",
                "source_ref": row.get("source_ref"),
                "as_of": row.get("as_of"),
                "caliber": row.get("caliber"),
            }, by_ref, dropped, SECTION_TITLES[key][0])
            if point:
                point["name"] = str(row.get("name") or "")
                point["price"] = str(row.get("price") or "")
                point["note"] = str(row.get("note") or "")
                section["ladder"].append(point)
        for side in ("opportunities", "risks"):
            for point in raw.get(side) or []:
                item = _clean_point(point, by_ref, dropped, SECTION_TITLES[key][0],
                                    force_inference=True)
                if item:
                    section[side].append(item)
        clean["sections"][key] = section
    return clean


# ---------------------------------------------------------------------------
# 渲染
# ---------------------------------------------------------------------------
def _ref_html(point: dict[str, Any]) -> str:
    if not point.get("n"):
        return ""
    bits = [f"S{point['n']}"]
    if point.get("as_of"):
        bits.append(str(point["as_of"]))
    if point.get("caliber"):
        bits.append(str(point["caliber"]))
    label = " · ".join(bits)
    return f'<a class="ref" href="#src-{point["n"]}">[{_esc(label)}]</a>'


def _badge(kind: str) -> str:
    cls = "fact" if kind == "事实" else "infer"
    return f'<span class="tag {cls}">{_esc(kind)}</span>'


def _point_html(point: dict[str, Any], index: int) -> str:
    return (
        f'<li class="point stagger"><span class="idx">{index:02d}</span>'
        f'<div class="point-body">{_badge(point["type"])} {_esc(point["text"])} {_ref_html(point)}</div></li>'
    )


def _points_block(points: list[dict[str, Any]]) -> str:
    if not points:
        return '<p class="gap-line">本页无通过校验的事实条目（见来源页缺口）。</p>'
    return '<ul class="points">' + "".join(_point_html(p, i + 1) for i, p in enumerate(points[:6])) + "</ul>"


def _metrics_html(metrics: list[dict[str, Any]]) -> str:
    if not metrics:
        return ""
    cards = []
    for item in metrics[:4]:
        cards.append(
            f'<div class="metric"><div class="metric-label">{_esc(item.get("label"))}</div>'
            f'<div class="metric-value">{_esc(item.get("value"))}</div>'
            f'<div class="metric-meta">{_esc(item["type"])} {_ref_html(item)}</div></div>'
        )
    return '<div class="metrics">' + "".join(cards) + "</div>"


def _ladder_html(ladder: list[dict[str, Any]]) -> str:
    if not ladder:
        return ""
    rows = []
    for item in ladder[:8]:
        rows.append(
            f'<div class="ladder-row"><div class="ladder-name">{_esc(item.get("name"))}</div>'
            f'<div class="ladder-price">{_esc(item.get("price"))}</div>'
            f'<div class="ladder-note">{_esc(item.get("note"))} {_ref_html(item)}</div></div>'
        )
    return '<div class="ladder">' + "".join(rows) + "</div>"


def _table_html(table: dict[str, Any] | None) -> str:
    if not table:
        return ""
    head = "".join(f"<th>{_esc(col)}</th>" for col in table["columns"])
    rows = []
    for row in table["rows"][:8]:
        cells = "".join(f"<td>{_esc(cell)}</td>" for cell in row["cells"])
        meta = f'{_badge(row["type"])} {_ref_html(row)}'
        rows.append(f"<tr>{cells}<td class=\"cell-meta\">{meta}</td></tr>")
    head += "<th>来源 / 时点 / 口径</th>"
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'


def _slide(page: int, kicker: str, title: str, body: str, extra_class: str = "") -> str:
    return f"""
  <section class="slide {extra_class}" id="slide-{page}" data-page="{page}">
    <div class="kicker">{_esc(kicker)}</div>
    <h2>{_esc(title)}</h2>
    {body}
    <div class="page-no">{page:02d}</div>
  </section>"""


def _sources_html(clean: dict[str, Any], evidence: list[dict[str, Any]],
                  misses: list[dict[str, Any]], coverage: dict[str, Any]) -> str:
    rows = []
    for item in evidence:
        locator = str(item.get("url") or "")
        link = (f'<a href="{_esc(locator)}" target="_blank" rel="noreferrer">{_esc(locator[:120])}</a>'
                if locator.startswith("http") else _esc(locator[:120]))
        rows.append(
            f'<tr id="src-{int(item.get("n") or 0)}"><td>S{int(item.get("n") or 0)}</td>'
            f'<td>{_esc(item.get("tier"))}</td><td>{_esc(item.get("title"))}</td>'
            f'<td>{_esc(item.get("as_of") or "未标注")}</td><td>{link}</td>'
            f'<td>{_esc(item.get("receipt") or "")}</td></tr>'
        )
    table = (
        '<div class="table-wrap sources"><table><thead><tr><th>#</th><th>层</th><th>来源</th>'
        '<th>时间</th><th>定位</th><th>回执</th></tr></thead><tbody>'
        + "".join(rows) + "</tbody></table></div>"
    )
    coverage_bits = []
    for slot_id, info in (coverage or {}).items():
        state = "已覆盖" if info.get("covered") else "缺口"
        coverage_bits.append(f"{slot_id}:{state}({info.get('evidence', 0)}条)")
    miss_bits = [
        f'[{m.get("layer")}/{m.get("source_type")}] {m.get("query")} → {m.get("reason")}'
        for m in (misses or [])[:10]
    ]
    dropped_bits = [
        f'{d.get("where")}：{d.get("text")[:80]} → {d.get("reason")}'
        for d in (clean.get("dropped") or [])[:14]
    ]
    notes = [str(x) for x in clean.get("data_notes") or []]
    blocks = [
        '<h3>来源清单（编号即正文 S 编号）</h3>', table,
        f'<p class="caliber">槽位覆盖：{_esc("；".join(coverage_bits) or "无")}</p>',
    ]
    if miss_bits:
        blocks.append("<h3>未命中记录</h3><ul class=\"mini\">" + "".join(
            f"<li>{_esc(x)}</li>" for x in miss_bits) + "</ul>")
    if dropped_bits:
        blocks.append("<h3>已剔除：无出处或缺口径的内容</h3><ul class=\"mini warn\">" + "".join(
            f"<li>{_esc(x)}</li>" for x in dropped_bits) + "</ul>")
    if notes:
        blocks.append("<h3>口径说明</h3><ul class=\"mini\">" + "".join(
            f"<li>{_esc(x)}</li>" for x in notes) + "</ul>")
    return "".join(blocks)


def render_deck(clean: dict[str, Any], evidence: list[dict[str, Any]],
                misses: list[dict[str, Any]], coverage: dict[str, Any]) -> str:
    sections = clean["sections"]
    titles = [(key, SECTION_TITLES[key]) for key in REQUIRED_SECTIONS]
    toc = "".join(
        f'<li><span>{i + 3:02d}</span>{_esc(label)}<em>{_esc(eng)}</em></li>'
        for i, (key, (label, eng)) in enumerate(titles)
    )
    conclusion = clean["conclusion"]
    cover_meta = [
        ("报告类型", "单车型深度研报"),
        ("生成时间", datetime.now().strftime("%Y-%m-%d")),
        ("证据规则", "事实挂来源/时间/口径；推测单列"),
        ("交付形态", "自包含 HTML Deck"),
    ]
    cover = f"""
  <section class="slide cover active" id="slide-1" data-page="1">
    <div class="cover-mark">DEEP RESEARCH · HTML DECK</div>
    <h1>{_esc(clean.get("title") or "单车型深度研报")}</h1>
    <p class="subtitle">{_esc(clean.get("subtitle") or "")}</p>
    <div class="cover-rule"></div>
    <div class="cover-meta">{''.join(f'<div><label>{_esc(k)}</label><b>{_esc(v)}</b></div>' for k, v in cover_meta)}</div>
  </section>"""
    toc_slide = _slide(2, "AGENDA", "目录：先结论，再拆市场、价格、技术与竞争",
                       f'<ul class="toc">{toc}</ul>')
    conclusion_slide = _slide(
        3, "EXECUTIVE SUMMARY", conclusion.get("headline") or "核心结论",
        _points_block(conclusion["points"]) + _metrics_html(conclusion.get("metrics") or []),
    )
    slides = [cover, toc_slide, conclusion_slide]
    page = 4
    for key, (label, eng) in titles:
        section = sections.get(key) or {}
        if key == "opportunity_risk":
            body = (
                f'<div class="two-col"><div class="col opp"><h3>机会</h3>{_points_block(section.get("opportunities") or [])}</div>'
                f'<div class="col risk"><h3>风险</h3>{_points_block(section.get("risks") or [])}</div></div>'
                + _points_block(section.get("points") or [])
            )
        elif key == "price":
            body = _metrics_html(section.get("metrics") or []) + _points_block(section.get("points") or []) + _ladder_html(section.get("ladder") or [])
        elif key == "competition":
            body = _points_block(section.get("points") or []) + _table_html(section.get("table"))
        else:
            body = _metrics_html(section.get("metrics") or []) + _points_block(section.get("points") or []) + _table_html(section.get("table"))
        slides.append(_slide(page, eng, section.get("headline") or label, body))
        page += 1
    slides.append(_slide(page, "EVIDENCE & CALIBER", "数据来源、口径与缺口",
                         _sources_html(clean, evidence, misses, coverage), "sources-slide"))
    total = len(slides)
    nav = f"""
  <div class="nav"><button type="button" onclick="move(-1)">←</button><button type="button" onclick="move(1)">→</button></div>
  <div class="counter"><span id="cur">01</span> / {total:02d}</div>
  <div class="hint">← → / PageUp PageDown / 空格 翻页；也可直接滚动</div>"""
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_esc(clean.get("title") or "单车型深度研报")}</title>
<style>
  :root {{ --ink:#0f172a; --muted:#475569; --line:#e2e8f0; --paper:#f8fafc; --card:#ffffff;
    --blue:#1d4ed8; --green:#15803d; --amber:#b45309; --red:#b91c1c; }}
  * {{ box-sizing:border-box; }}
  html,body {{ margin:0; padding:0; background:var(--paper); color:var(--ink);
    font-family:"Segoe UI","Microsoft YaHei","PingFang SC","Noto Sans SC",sans-serif; }}
  body {{ scroll-snap-type:y mandatory; }}
  .slide {{ min-height:100vh; padding:clamp(48px,7vh,96px) clamp(36px,6vw,108px) 96px;
    scroll-snap-align:start; position:relative; display:flex; flex-direction:column; justify-content:center;
    border-bottom:1px solid var(--line); background:
      radial-gradient(ellipse at 85% 5%,rgba(29,78,216,.05),transparent 55%), var(--card); }}
  .kicker {{ font-size:13px; letter-spacing:.22em; color:var(--blue); font-weight:800; margin-bottom:18px;
    display:flex; align-items:center; gap:10px; }}
  .kicker::before {{ content:''; width:18px; height:3px; background:var(--blue); }}
  h1 {{ font-size:clamp(34px,4.6vw,62px); line-height:1.18; margin:0 0 18px; letter-spacing:-.02em; }}
  h2 {{ font-size:clamp(26px,3.2vw,44px); line-height:1.25; margin:0 0 26px; letter-spacing:-.01em; }}
  h3 {{ font-size:18px; margin:22px 0 12px; }}
  .subtitle {{ font-size:clamp(16px,1.5vw,21px); color:var(--muted); max-width:940px; line-height:1.65; }}
  .cover {{ justify-content:flex-end; padding-bottom:clamp(90px,12vh,150px); }}
  .cover-mark {{ font-size:13px; letter-spacing:.28em; color:var(--blue); font-weight:800; margin-bottom:22px; }}
  .cover-rule {{ width:82px; height:4px; background:var(--blue); margin:26px 0 10px; }}
  .cover-meta {{ display:flex; gap:clamp(22px,3.6vw,56px); flex-wrap:wrap; border-top:2px solid var(--line);
    margin-top:42px; padding-top:28px; }}
  .cover-meta label {{ display:block; font-size:11px; letter-spacing:.14em; color:var(--muted); font-weight:700;
    text-transform:uppercase; margin-bottom:6px; }}
  .cover-meta b {{ font-size:15px; }}
  .points {{ list-style:none; margin:8px 0 0; padding:0; max-width:1180px; }}
  .point {{ display:flex; gap:14px; padding:12px 0; border-bottom:1px dashed var(--line); line-height:1.6; }}
  .point:last-child {{ border-bottom:0; }}
  .idx {{ font:800 13px/1.6 "Consolas",monospace; color:#94a3b8; padding-top:2px; }}
  .point-body {{ font-size:clamp(15px,1.3vw,18px); }}
  .tag {{ display:inline-block; font-size:11px; font-weight:800; letter-spacing:.08em; padding:2px 8px;
    border-radius:4px; margin-right:8px; vertical-align:1px; }}
  .tag.fact {{ color:var(--green); background:rgba(21,128,61,.08); border:1px solid rgba(21,128,61,.25); }}
  .tag.infer {{ color:var(--amber); background:rgba(180,83,9,.08); border:1px solid rgba(180,83,9,.25); }}
  .ref {{ font:600 12px "Consolas",monospace; color:var(--blue); text-decoration:none; white-space:nowrap; }}
  .ref:hover {{ text-decoration:underline; }}
  .metrics {{ display:grid; grid-template-columns:repeat(4,1fr); gap:16px; margin:10px 0 18px; max-width:1180px; }}
  .metric {{ background:var(--paper); border:1px solid var(--line); border-radius:12px; padding:16px; }}
  .metric-label {{ font-size:12px; color:var(--muted); font-weight:700; margin-bottom:6px; }}
  .metric-value {{ font-size:23px; font-weight:900; color:var(--blue); }}
  .metric-meta {{ font-size:11px; color:var(--muted); margin-top:8px; }}
  .toc {{ list-style:none; margin:0; padding:0; display:grid; grid-template-columns:repeat(2,1fr);
    gap:14px; max-width:1080px; }}
  .toc li {{ display:flex; align-items:baseline; gap:12px; padding:14px 16px; background:var(--paper);
    border:1px solid var(--line); border-radius:10px; font-size:19px; font-weight:800; }}
  .toc span {{ font:800 12px "Consolas",monospace; color:var(--blue); }}
  .toc em {{ margin-left:auto; font:600 10px "Consolas",monospace; color:#94a3b8; letter-spacing:.1em; }}
  .ladder {{ max-width:1100px; margin-top:16px; border:1px solid var(--line); border-radius:12px; overflow:hidden; }}
  .ladder-row {{ display:grid; grid-template-columns:1.2fr .8fr 1.6fr; gap:12px; padding:11px 16px;
    border-bottom:1px solid var(--line); background:#fff; font-size:14px; align-items:center; }}
  .ladder-row:last-child {{ border-bottom:0; }}
  .ladder-name {{ font-weight:800; }}
  .ladder-price {{ color:var(--blue); font-weight:900; }}
  .ladder-note {{ color:var(--muted); font-size:12px; }}
  .table-wrap {{ max-width:1180px; margin-top:16px; border:1px solid var(--line); border-radius:12px; overflow:auto; }}
  table {{ width:100%; border-collapse:collapse; font-size:13.5px; background:#fff; }}
  th,td {{ padding:10px 12px; border-bottom:1px solid var(--line); text-align:left; vertical-align:top; }}
  th {{ background:#eef2f7; font-weight:800; }}
  tr:last-child td {{ border-bottom:0; }}
  .cell-meta {{ font-size:11px; color:var(--muted); white-space:nowrap; }}
  .two-col {{ display:grid; grid-template-columns:1fr 1fr; gap:22px; max-width:1180px; }}
  .col {{ border:1px solid var(--line); border-radius:12px; padding:18px 20px; background:#fff; }}
  .col.opp {{ border-top:5px solid var(--green); }}
  .col.risk {{ border-top:5px solid var(--red); }}
  .col h3 {{ margin-top:0; }}
  .gap-line {{ color:var(--muted); font-size:14px; }}
  .sources-slide {{ justify-content:flex-start; padding-top:56px; }}
  .sources table {{ font-size:12px; }}
  .caliber {{ font-size:12px; color:var(--muted); }}
  .mini {{ font-size:12px; color:var(--muted); line-height:1.65; padding-left:20px; }}
  .mini.warn li {{ color:var(--red); }}
  .page-no {{ position:absolute; right:clamp(30px,5vw,80px); bottom:30px; font:800 13px "Consolas",monospace;
    color:#94a3b8; letter-spacing:.1em; }}
  .nav {{ position:fixed; left:clamp(24px,4vw,60px); bottom:24px; display:flex; gap:10px; z-index:20; }}
  .nav button {{ width:42px; height:42px; border-radius:9px; border:1.5px solid var(--line);
    background:#fff; color:var(--muted); font-size:17px; cursor:pointer; }}
  .nav button:hover {{ border-color:var(--blue); color:var(--blue); }}
  .counter {{ position:fixed; right:clamp(24px,4vw,60px); bottom:30px; z-index:20;
    font:800 14px "Consolas",monospace; color:var(--muted); letter-spacing:.1em; }}
  .counter span {{ color:var(--blue); }}
  .hint {{ position:fixed; left:50%; bottom:26px; transform:translateX(-50%); z-index:20;
    font-size:11px; color:#94a3b8; letter-spacing:.08em; }}
  @media (max-width:920px) {{ .metrics {{ grid-template-columns:repeat(2,1fr); }} .toc {{ grid-template-columns:1fr; }}
    .two-col {{ grid-template-columns:1fr; }} .ladder-row {{ grid-template-columns:1fr; }} .hint {{ display:none; }} }}
  @media print {{ body {{ scroll-snap-type:none; }} .nav,.counter,.hint {{ display:none; }}
    .slide {{ min-height:auto; height:100vh; page-break-after:always; border:0; }} }}
</style>
</head>
<body>
{''.join(slides)}
{nav}
<script>
  var pages = Array.prototype.slice.call(document.querySelectorAll('.slide'));
  var current = 0;
  function setCurrent(i) {{
    current = Math.max(0, Math.min(pages.length - 1, i));
    document.getElementById('cur').textContent = String(current + 1).padStart(2, '0');
  }}
  function move(delta) {{
    setCurrent(current + delta);
    pages[current].scrollIntoView({{behavior: 'smooth', block: 'start'}});
  }}
  document.addEventListener('keydown', function(e) {{
    if (['ArrowRight', 'PageDown', ' '].indexOf(e.key) >= 0) {{ e.preventDefault(); move(1); }}
    if (['ArrowLeft', 'PageUp'].indexOf(e.key) >= 0) {{ e.preventDefault(); move(-1); }}
    if (e.key === 'Home') {{ e.preventDefault(); setCurrent(0); pages[0].scrollIntoView(); }}
    if (e.key === 'End') {{ e.preventDefault(); setCurrent(pages.length - 1); pages[pages.length - 1].scrollIntoView(); }}
  }});
  if ('IntersectionObserver' in window) {{
    var observer = new IntersectionObserver(function(entries) {{
      entries.forEach(function(entry) {{ if (entry.isIntersecting) setCurrent(Number(entry.target.dataset.page) - 1); }});
    }}, {{threshold: 0.55}});
    pages.forEach(function(p) {{ observer.observe(p); }});
  }}
  setCurrent(0);
</script>
</body>
</html>"""


def _outline_pages(clean: dict[str, Any], evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """大纲 → 逐页策划（一页=一个章节，标题取结论句，证据挂回执）。"""
    by_ref = {}
    for item in evidence:
        if item.get("receipt"):
            by_ref[str(item["receipt"])] = item
        if item.get("n"):
            by_ref[f"n:{item['n']}"] = item

    def cites_of(points: list[dict[str, Any]]) -> str:
        refs = []
        for point in points:
            ref = str(point.get("source_ref") or "")
            resolved = by_ref.get(ref) or by_ref.get(f"n:{ref.lstrip('Nn:')}")
            if resolved and resolved.get("receipt"):
                refs.append(f"[{resolved['receipt']}]")
        return "、".join(dict.fromkeys(refs))[:180]

    pages: list[dict[str, Any]] = []
    concl = clean.get("conclusion") or {}
    concl_points = list(concl.get("points") or [])
    pages.append({
        "kicker": "核心结论",
        "title": str(concl.get("headline") or concl.get("title") or "核心结论")[:80],
        "evidence": [str(p.get("text") or "")[:120] for p in concl_points[:2]],
        "cites": cites_of(concl_points),
    })
    for key in REQUIRED_SECTIONS:
        section = clean.get("sections", {}).get(key) or {}
        points = list(section.get("points") or [])
        title, _en = SECTION_TITLES.get(key, (key, ""))
        headline = str(section.get("headline") or section.get("title") or title)[:80]
        pages.append({
            "kicker": title,
            "title": headline,
            "evidence": [str(p.get("text") or "")[:120] for p in points[:2]],
            "cites": cites_of(points),
        })
    return pages


def build_research_deck(
    outline: dict[str, Any],
    evidence: list[dict[str, Any]],
    *,
    output_path: Path,
    title: str = "",
    misses: list[dict[str, Any]] | None = None,
    coverage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """校验大纲并写出自包含 HTML deck + pptx。返回统计与剔除记录。"""
    if title and not outline.get("title"):
        outline = {**outline, "title": title}
    clean = validate_outline(outline, evidence)
    html_text = render_deck(clean, evidence, misses or [], coverage or {})
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html_text, encoding="utf-8")
    pptx_info: dict[str, Any] = {}
    try:
        from utils.report_pptx import build_pptx_from_pages

        pptx_info = build_pptx_from_pages(
            _outline_pages(clean, evidence), output_path.parent / "deck.pptx",
            footer=f"来源：{title or clean.get('title') or '深度调研管线'}")
    except Exception as exc:  # noqa: BLE001 - pptx 失败不阻断 HTML/md 交付
        pptx_info = {"status": "error", "detail": f"{type(exc).__name__}: {exc}"[:160]}
    return {
        "success": True,
        "path": str(output_path),
        "file_size": output_path.stat().st_size,
        "slide_count": 9,
        "fact_points": sum(len((clean["sections"].get(key) or {}).get("points") or [])
                           for key in REQUIRED_SECTIONS) + len(clean["conclusion"]["points"]),
        "dropped": clean["dropped"],
        "dropped_count": len(clean["dropped"]),
        "clean_outline": clean,
        "pptx": pptx_info,
    }


def load_outline(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _balanced_object(raw: str, start: int) -> str:
    """从 start 处的 '{' 取到配对的 '}'；字符串内的花括号不计入层级。"""
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(raw)):
        char = raw[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return raw[start:index + 1]
    # 未闭合（模型输出被截断）：返回剩余部分，交给 json 解析报明确错误。
    return raw[start:]


def parse_outline_text(text: str) -> dict[str, Any]:
    """从模型回复中提取 JSON 大纲；失败抛出 ValueError，由调用方重试/降级。

    兜底顺序：去围栏标记 → 逐个 '{' 起配对对象尝试解析（跳过前言里的非 JSON 花括号）→
    去尾逗号 → 标准 json → strict=False（容忍字符串内未转义换行/制表符）。
    """
    raw = str(text or "").strip()
    raw = re.sub(r"```(?:json)?", "", raw, flags=re.IGNORECASE).strip()
    start = raw.find("{")
    if start < 0:
        raise ValueError("deck 大纲不是 JSON 对象（未找到 '{'）")
    last_error: json.JSONDecodeError | None = None
    while start >= 0:
        payload = re.sub(r",\s*([}\]])", r"\1", _balanced_object(raw, start))
        try:
            data = json.loads(payload)
        except json.JSONDecodeError as exc:
            last_error = exc
            try:
                data = json.loads(payload, strict=False)
            except json.JSONDecodeError as exc2:
                last_error = exc2
                data = None
        if isinstance(data, dict):
            return data
        start = raw.find("{", start + 1)
    raise ValueError(f"deck 大纲 JSON 解析失败：{last_error}")


def compact_evidence_catalog(evidence: list[dict[str, Any]], limit: int = 32) -> str:
    """给模型的可核对证据目录：编号/回执/层/时间/标题/摘要。"""
    lines = []
    for item in evidence[:limit]:
        lines.append(
            f"n:{item.get('n')} | 回执 {item.get('receipt') or '无'} | 层 {item.get('tier')} | "
            f"时间 {item.get('as_of') or '未标注'} | {item.get('title')} | "
            f"摘要：{str(item.get('snippet') or '')[:220]}"
        )
    return "\n".join(lines)
