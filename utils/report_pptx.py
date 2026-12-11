# -*- coding: utf-8 -*-
"""深度研报 md → pptx 最小闭环生成器（MKT-002，2026-12-10）。

对标 autoinsight 成品版式骨架（utils/report_structure.DECK_TEMPLATE）：
封面（结论式副题+基准日+口径）→ 核心结论页 → 每个 H2 章节一页
（标题=结论句提取，要点=证据行，小表格转原生表格）→ 监测表/信息缺口/来源收尾页。

最小闭环范围（本版不做）：视觉美化、图片作图（visual 块以「图表占位」呈现）、
中文图表渲染。输入是 build_report_markdown 产出的标准研报 md，
也兼容 autoinsight 式结构（H2 章节 + ```visual JSON）。

CLI：
  python -B utils/report_pptx.py <report.md> <out.pptx>
"""
import json
import re
from pathlib import Path

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Emu, Pt

SLIDE_W = Emu(12192000)   # 16:9
SLIDE_H = Emu(6858000)
NAVY = RGBColor(0x10, 0x36, 0x5E)
GREY = RGBColor(0x45, 0x63, 0x7F)
LIGHT = RGBColor(0xEF, 0xF2, 0xF7)
ACCENT = RGBColor(0x2B, 0x7D, 0xE9)

_MAX_BULLETS = 5
_MAX_TABLE_ROWS = 7
_CH = 914400 // 2.54  # 不用；cm 用 Pt/Emu 直接算


# ---------- md 解析 ----------

def parse_report_md(text: str) -> dict:
    """把研报 md 解析为结构化 dict。

    返回 {title, meta_line, sections: [{heading, conclusion, bullets, table, visual}]}。
    - conclusion：该节第一个 **加粗** 判断句（无则取首个非空正文行）
    - bullets：编号/引用/要点行（含 [cite:]），截到 _MAX_BULLETS
    - table：该节内第一个 md 表格（行数超限截断并记 truncated）
    - visual：```visual JSON 块（stat/chart/comparison/timeline）
    """
    lines = text.splitlines()
    title, meta_line = "", ""
    sections: list[dict] = []
    cur: dict | None = None
    in_visual, visual_buf = False, []
    table_buf: list[str] = []

    def flush_table(sec):
        if sec is None or len(table_buf) < 2:
            table_buf.clear()
            return
        rows = [ [c.strip() for c in r.strip().strip("|").split("|")]
                 for r in table_buf if not re.match(r"^\s*\|?[\s:\-|]+\|?\s*$", r) ]
        sec["table"] = {"header": rows[0], "rows": rows[1:_MAX_TABLE_ROWS],
                        "truncated": len(rows) - 1 > _MAX_TABLE_ROWS}
        table_buf.clear()

    for raw in lines:
        line = raw.rstrip()
        m = re.match(r"^#\s+(.+)$", line)
        if m and not title:
            title = m.group(1).strip()
            continue
        if line.startswith("**") and not sections and "｜" in line:
            meta_line = line.strip("*")
            continue
        m2 = re.match(r"^##\s+(.+)$", line)
        if m2:
            flush_table(cur)
            cur = {"heading": m2.group(1).strip(), "conclusion": "", "bullets": [], "visual": None}
            sections.append(cur)
            continue
        if cur is None:
            continue
        if line.strip().startswith("```visual"):
            in_visual = True
            visual_buf = []
            continue
        if in_visual:
            if line.strip().startswith("```"):
                in_visual = False
                try:
                    cur["visual"] = json.loads("\n".join(visual_buf))
                except json.JSONDecodeError:
                    cur["visual"] = {"kind": "unknown", "title": "（visual 块解析失败）"}
            else:
                visual_buf.append(line)
            continue
        if line.lstrip().startswith("|"):
            table_buf.append(line)
            continue
        flush_table(cur)
        if not line.strip() or line.startswith("---"):
            continue
        if not cur["conclusion"]:
            bm = re.search(r"\*\*(.+?)\*\*", line)
            if bm:
                cur["conclusion"] = bm.group(1)[:60]
            elif not line.lstrip().startswith("#"):
                cur["conclusion"] = line.strip()[:60]
        if len(cur["bullets"]) < _MAX_BULLETS and (re.match(r"^\s*([-*]|\d+\.)\s", line) or line.lstrip().startswith(">")):
            cur["bullets"].append(re.sub(r"^\s*([-*]|\d+\.)\s+", "", line.strip())[:110])
    flush_table(cur)
    return {"title": title, "meta_line": meta_line, "sections": sections}


# ---------- pptx 构建 ----------

def _box(slide, l, t, w, h):
    tb = slide.shapes.add_textbox(Emu(int(l)), Emu(int(t)), Emu(int(w)), Emu(int(h)))
    tf = tb.text_frame
    tf.word_wrap = True
    return tf


def _put(tf, text, size, bold=False, color=NAVY, first=False):
    p = tf.paragraphs[0] if first and not tf.paragraphs[0].runs else tf.add_paragraph()
    run = p.add_run()
    run.text = text
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = color
    return p


def _plain(s: str) -> str:
    return re.sub(r"\*\*(.+?)\*\*", r"\1", re.sub(r"\[cite:\s*\d+(?:[^\]]*)\]", "", s))


def _add_footer(slide, source_text: str, page_no: int, total: int):
    tf = _box(slide, SLIDE_W * 0.42, SLIDE_H * 0.925, SLIDE_W * 0.5, SLIDE_H * 0.06)
    _put(tf, f"{_plain(source_text)[:66]}｜PAGE {page_no:02d} / {total:02d}", 8, False, GREY, first=True)


def _cover(prs, rep, total):
    s = prs.slides.add_slide(prs.slide_layouts[6])
    bar = s.shapes.add_shape(1, Emu(0), Emu(0), SLIDE_W, Emu(int(SLIDE_H * 0.06)))
    bar.fill.solid(); bar.fill.fore_color.rgb = NAVY; bar.line.fill.background()
    tf = _box(s, SLIDE_W * 0.07, SLIDE_H * 0.16, SLIDE_W * 0.86, SLIDE_H * 0.5)
    _put(tf, _plain(rep["title"]), 30, True, NAVY, first=True)
    if rep["meta_line"]:
        _put(tf, _plain(rep["meta_line"]), 13, False, GREY)
    concl = next((sec for sec in rep["sections"] if sec["conclusion"]), None)
    if concl:
        tf2 = _box(s, SLIDE_W * 0.07, SLIDE_H * 0.62, SLIDE_W * 0.86, SLIDE_H * 0.3)
        _put(tf2, f"核心结论：{_plain(concl['conclusion'])}", 14, True, ACCENT, first=True)
        for b in concl["bullets"][:2]:
            _put(tf2, "· " + _plain(b), 11, False, GREY)
    _add_footer(s, "生成：utils/report_pptx.py（结构对标 autoinsight 12 页版式）", 1, total)


def _section_slide(prs, sec, source_text, no, total):
    s = prs.slides.add_slide(prs.slide_layouts[6])
    bg = s.shapes.add_shape(1, Emu(0), Emu(0), SLIDE_W, Emu(int(SLIDE_H * 0.035)))
    bg.fill.solid(); bg.fill.fore_color.rgb = ACCENT; bg.line.fill.background()
    tf = _box(s, SLIDE_W * 0.05, SLIDE_H * 0.07, SLIDE_W * 0.9, SLIDE_H * 0.22)
    _put(tf, sec["heading"], 24, True, NAVY, first=True)
    _put(tf, _plain(sec["conclusion"]), 14, True, ACCENT)
    if sec["bullets"]:
        tf2 = _box(s, SLIDE_W * 0.05, SLIDE_H * 0.33, SLIDE_W * 0.9, SLIDE_H * 0.28)
        first = True
        for b in sec["bullets"]:
            _put(tf2, "· " + _plain(b), 12, False, GREY, first=first)
            first = False
    if sec.get("visual"):
        v = sec["visual"]
        series = [
            sr for sr in (v.get("series") or [])
            if isinstance(sr.get("data"), list) and sr["data"]
            and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in sr["data"])
        ]
        srcs = v.get("sources") or []
        if v.get("kind") == "chart" and series and srcs:
            # 只渲染有真实数据且可回溯引用的图（与 engine.sanitize_visual_blocks 同规则）
            chart_data = CategoryChartData()
            chart_data.categories = [str(i + 1) for i in range(len(series[0]["data"]))]
            for sr in series[:4]:
                chart_data.add_series(_plain(str(sr.get("name") or ""))[:24], tuple(sr["data"]))
            gf = s.shapes.add_chart(
                XL_CHART_TYPE.COLUMN_CLUSTERED,
                Emu(int(SLIDE_W * 0.08)), Emu(int(SLIDE_H * 0.58)),
                Emu(int(SLIDE_W * 0.6)), Emu(int(SLIDE_H * 0.32)), chart_data)
            tf_c = _box(s, SLIDE_W * 0.7, SLIDE_H * 0.6, SLIDE_W * 0.26, SLIDE_H * 0.2)
            _put(tf_c, f"数据来源 [cite:{','.join(str(x) for x in srcs[:6])}]", 9, False, GREY, first=True)
            if v.get("caption"):
                _put(tf_c, _plain(str(v["caption"]))[:80], 8, False, GREY)
        else:
            ph = _box(s, SLIDE_W * 0.05, SLIDE_H * 0.62, SLIDE_W * 0.9, SLIDE_H * 0.26)
            kind = v.get("kind") or v.get("chart") or "visual"
            _put(ph, _plain(f"[图表占位·{kind}] {v.get('title', '')}"), 13, True, NAVY, first=True)
            if v.get("caption"):
                _put(ph, _plain(str(v["caption"])), 10, False, GREY)
            if v.get("stats"):
                _put(ph, "数字卡：" + "；".join(f"{x.get('label')}={x.get('value')}{x.get('unit','')}" for x in v["stats"][:4]), 10, False, GREY)
            if v.get("series"):
                _put(ph, "序列：" + "；".join(f"{x.get('name')}({len(x.get('data', []))}点)" for x in v["series"][:4]), 10, False, GREY)
    if sec.get("table"):
        t = sec["table"]
        rows, cols = len(t["rows"]) + 1, max(len(t["header"]), 1)
        gt = s.shapes.add_table(min(rows, _MAX_TABLE_ROWS + 1), cols, Emu(int(SLIDE_W * 0.05)),
                                Emu(int(SLIDE_H * 0.62)), Emu(int(SLIDE_W * 0.9)), Emu(int(SLIDE_H * 0.28))).table
        for j, h in enumerate(t["header"][:cols]):
            gt.cell(0, j).text = _plain(h)[:24]
        for i, r in enumerate(t["rows"][:_MAX_TABLE_ROWS], start=1):
            for j in range(cols):
                gt.cell(i, j).text = _plain(r[j])[:24] if j < len(r) else ""
        if t.get("truncated"):
            tf3 = _box(s, SLIDE_W * 0.05, SLIDE_H * 0.9, SLIDE_W * 0.9, SLIDE_H * 0.04)
            _put(tf3, "（表格超长已截断，完整表见报告 md）", 8, False, GREY, first=True)
    _add_footer(s, source_text, no, total)


def build_pptx(report_md: str, out_path: str | Path, source_text: str = "来源：深度调研管线产出") -> dict:
    """研报 md → pptx。返回 {out, slides, sections, charts_placeholder, tables} 供验收。"""
    rep = parse_report_md(report_md)
    body = [s for s in rep["sections"]]
    total = len(body) + 2  # 封面 + 章节 + 收尾
    prs = Presentation()
    prs.slide_width, prs.slide_height = SLIDE_W, SLIDE_H
    _cover(prs, rep, total)
    charts_placeholder = 0
    tables = 0
    for i, sec in enumerate(body, start=2):
        _section_slide(prs, sec, source_text, i, total)
        charts_placeholder += 1 if sec.get("visual") else 0
        tables += 1 if sec.get("table") else 0
    s = prs.slides.add_slide(prs.slide_layouts[6])
    tf = _box(s, SLIDE_W * 0.05, SLIDE_H * 0.1, SLIDE_W * 0.9, SLIDE_H * 0.7)
    _put(tf, "附录：来源清单与信息缺口", 22, True, NAVY, first=True)
    src_sec = next((x for x in reversed(body) if "来源" in x["heading"] or "缺口" in x["heading"]), None)
    src_bullets = [b for sec in body if ("来源" in sec["heading"] or "缺口" in sec["heading"]) for b in sec["bullets"]]
    for b in (src_bullets[:6] or ([src_sec["conclusion"]] if src_sec else ["（报告未含来源/缺口章节）"])):
        _put(tf, "· " + _plain(b), 11, False, GREY)
    _add_footer(s, source_text, total, total)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_path))
    native_charts = sum(1 for sl in prs.slides for sh in sl.shapes if sh.has_chart)
    return {"out": str(out_path), "slides": total, "sections": len(body),
            "charts_placeholder": charts_placeholder, "native_charts": native_charts,
            "tables": tables, "title": rep["title"]}


# ---------- 逐页策划 → pptx（页面与章节一一对应，不按段落切块） ----------

JUDGMENT_VERBS = (
    "是", "为", "有", "无", "未", "超", "低于", "高于", "达", "仅", "需", "应",
    "说明", "表明", "意味着", "不存在", "尚未", "成立", "推翻", "缺口", "机会",
    "占", "集中", "锁定", "披露",
)


def is_judgment_title(text: str) -> bool:
    """页标题是否判断句：含数字或结论性谓语（可机器判定）。"""
    title = str(text or "").strip()
    if not title:
        return False
    if re.search(r"\d", title):
        return True
    return any(verb in title for verb in JUDGMENT_VERBS)


def _page_slide(prs, page: dict, no: int, total: int, footer: str):
    s = prs.slides.add_slide(prs.slide_layouts[6])
    bar = s.shapes.add_shape(1, Emu(0), Emu(0), SLIDE_W, Emu(int(SLIDE_H * 0.035)))
    bar.fill.solid(); bar.fill.fore_color.rgb = ACCENT; bar.line.fill.background()
    tf = _box(s, SLIDE_W * 0.05, SLIDE_H * 0.06, SLIDE_W * 0.9, SLIDE_H * 0.2)
    kicker = str(page.get("kicker") or "")
    if kicker:
        _put(tf, _plain(kicker), 11, False, GREY, first=True)
        _put(tf, str(page.get("title") or ""), 22, True, NAVY)
    else:
        _put(tf, str(page.get("title") or ""), 22, True, NAVY, first=True)
    evidence = [str(x) for x in (page.get("evidence") or []) if str(x).strip()]
    if evidence:
        tf2 = _box(s, SLIDE_W * 0.05, SLIDE_H * 0.27, SLIDE_W * 0.9, SLIDE_H * 0.16)
        first = True
        for line in evidence[:3]:
            _put(tf2, "· " + _plain(line)[:150], 12, False, GREY, first=first)
            first = False
    chart = page.get("chart") or {}
    series = [
        sr for sr in (chart.get("series") or [])
        if isinstance(sr.get("data"), list) and sr["data"]
        and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in sr["data"])
    ]
    if chart and series and str(page.get("cites") or ""):
        chart_data = CategoryChartData()
        chart_data.categories = [str(x) for x in (chart.get("categories") or [])]
        for sr in series[:4]:
            chart_data.add_series(_plain(str(sr.get("name") or ""))[:24], tuple(sr["data"]))
        s.shapes.add_chart(
            XL_CHART_TYPE.COLUMN_CLUSTERED,
            Emu(int(SLIDE_W * 0.06)), Emu(int(SLIDE_H * 0.45)),
            Emu(int(SLIDE_W * 0.62)), Emu(int(SLIDE_H * 0.4)), chart_data)
        tf_c = _box(s, SLIDE_W * 0.7, SLIDE_H * 0.47, SLIDE_W * 0.27, SLIDE_H * 0.2)
        _put(tf_c, "数据来源 " + str(page.get("cites"))[:120], 8, False, GREY, first=True)
        if chart.get("caption"):
            _put(tf_c, _plain(str(chart["caption"]))[:80], 8, False, GREY)
    elif page.get("table"):
        t = page["table"]
        header = [str(x) for x in (t.get("header") or [])]
        rows = [[str(c) for c in row] for row in (t.get("rows") or [])]
        rows = rows[:_MAX_TABLE_ROWS]
        cols = max(len(header), 1)
        if rows or header:
            gt = s.shapes.add_table(len(rows) + 1, cols, Emu(int(SLIDE_W * 0.06)),
                                    Emu(int(SLIDE_H * 0.44)), Emu(int(SLIDE_W * 0.88)),
                                    Emu(int(SLIDE_H * 0.4))).table
            for j, h in enumerate(header[:cols]):
                gt.cell(0, j).text = _plain(h)[:30]
            for i, row in enumerate(rows, start=1):
                for j in range(cols):
                    gt.cell(i, j).text = _plain(row[j])[:30] if j < len(row) else ""
    cites = str(page.get("cites") or "")
    if cites:
        tf3 = _box(s, SLIDE_W * 0.05, SLIDE_H * 0.87, SLIDE_W * 0.9, SLIDE_H * 0.05)
        _put(tf3, "引用：" + cites[:180], 8, False, GREY, first=True)
    _add_footer(s, footer, no, total)


def build_pptx_from_pages(pages: list[dict], out_path: str | Path,
                          *, footer: str = "来源：深度调研管线产出") -> dict:
    """逐页策划直接渲染：一页=一个章节，标题为判断句，附证据与引用。

    返回可机器验收的审计字段：页数、标题清单、非判断句标题、无数据页、
    原生图数，以及重新打开文件得到的页数（证明文件真实可读）。
    """
    pages = [page for page in pages if str(page.get("title") or "").strip()]
    prs = Presentation()
    prs.slide_width, prs.slide_height = SLIDE_W, SLIDE_H
    total = len(pages)
    for no, page in enumerate(pages, start=1):
        _page_slide(prs, page, no, total, footer)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_path))

    reopened = Presentation(str(out_path))
    titles = [str(page.get("title") or "") for page in pages]
    return {
        "out": str(out_path),
        "file_size": out_path.stat().st_size,
        "slides": len(prs.slides),
        "reopened_slides": len(reopened.slides),
        "titles": titles,
        "non_judgment_titles": [t for t in titles if not is_judgment_title(t)],
        "pages_without_data": [
            i + 1 for i, page in enumerate(pages)
            if not (page.get("chart") or page.get("table") or str(page.get("cites") or ""))
        ],
        "native_charts": sum(1 for sl in prs.slides for sh in sl.shapes if sh.has_chart),
        "slides_with_evidence": sum(1 for page in pages if page.get("evidence")),
    }


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 3:
        raise SystemExit("usage: python -B utils/report_pptx.py <report.md> <out.pptx>")
    md = Path(sys.argv[1]).read_text(encoding="utf-8")
    info = build_pptx(md, sys.argv[2])
    print(json.dumps(info, ensure_ascii=False, indent=1))
