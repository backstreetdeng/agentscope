"""Markdown/HTML 同源渲染与数字一致性门禁（2026-12-11）。

单一数据源规则：
- 内容先由数据字典渲染为 Markdown；
- HTML 只能由本模块从同一份 Markdown 机械转换，不允许手改；
- 交付前用 ``compare_rendered`` 比对两侧可见数字，不一致即失败。

本模块不读数据库、不调模型、不依赖业务模块，只做文本转换与比对。
"""
from __future__ import annotations

import html as html_lib
import re
from collections import Counter
from typing import Any

MARKER = '<meta name="same-source" content="1">'

_HEAD_RE = re.compile(r"<head\b[^>]*>.*?</head>", re.S | re.I)
_STYLE_RE = re.compile(r"<(style|script)\b[^>]*>.*?</\1>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MD_OL_RE = re.compile(r"(?m)^\s*\d+\.\s+")
_MD_EMPHASIS_RE = re.compile(r"(\*\*|__|`|\*|_)")
_NUM_RE = re.compile(r"\d+(?:\.\d+)?%?")
_TABLE_SEP_RE = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_LIST_RE = re.compile(r"^\s*[-*]\s+(.*)$")
_OL_RE = re.compile(r"^\s*\d+\.\s+(.*)$")
_QUOTE_RE = re.compile(r"^\s*>\s?(.*)$")


class SameSourceError(RuntimeError):
    """Markdown 与 HTML 的可见数字不一致。"""


def html_to_text(html: str) -> str:
    """剔除 head/style/script 与标签，返回可见文本（实体已还原）。"""

    text = _HEAD_RE.sub("", str(html or ""))
    text = _STYLE_RE.sub("", text)
    text = _TAG_RE.sub(" ", text)
    return html_lib.unescape(text)


def normalize_text(text: str, *, is_markdown: bool = False) -> str:
    """统一全角/空白，去掉 Markdown 链接目标与强调标记。"""

    value = str(text or "")
    if is_markdown:
        value = _MD_LINK_RE.sub(r"\1", value)
        value = _MD_OL_RE.sub("", value)
        value = _MD_EMPHASIS_RE.sub("", value)
    value = value.replace("\u3000", " ").replace("\xa0", " ")
    value = value.replace("，", ",").replace("％", "%")
    return re.sub(r"\s+", " ", value).strip()


def numeric_tokens(text: str, *, is_markdown: bool = False) -> Counter:
    """提取数字 token（含小数与百分号）；只比较可见文本。"""

    if is_markdown:
        value = normalize_text(text, is_markdown=True)
    else:
        value = normalize_text(html_to_text(text))
    value = value.replace(",", "")
    return Counter(_NUM_RE.findall(value))


_FIGURE_RE = re.compile(r"<figure\b[^>]*>.*?</figure>", re.S | re.I)
_SVG_RE = re.compile(r"<svg\b[^>]*>.*?</svg>", re.S | re.I)


def compare_rendered(markdown: str, html: str) -> dict[str, Any]:
    """比对 MD 与 HTML 的可见数字；返回结构化差异，不抛异常。"""

    md_tokens = numeric_tokens(markdown, is_markdown=True)
    html_tokens = numeric_tokens(html)
    md_only = md_tokens - html_tokens
    html_only = html_tokens - md_tokens
    return {
        "passed": not md_only and not html_only,
        "md_total": sum(md_tokens.values()),
        "html_total": sum(html_tokens.values()),
        "md_only": dict(sorted(md_only.items())),
        "html_only": dict(sorted(html_only.items())),
    }


def strip_figure_text(html: str) -> str:
    """剔除图表（figure/svg）内的可见文本，只留图外的正文与表格。

    图表数字不在这里丢弃：它们由图内数字规则单独校验（图里每个数字必须能在
    该图的 MD 数据块里找到同名同值），本函数只避免同一份数字被计两次。
    """

    return _FIGURE_RE.sub(" ", _SVG_RE.sub(" ", str(html or "")))


def compare_rendered_with_figures(markdown: str, html: str) -> dict[str, Any]:
    """正文/表格逐数字对齐，图内数字按“必须在 MD 出现”单独通过。

    返回字段在 ``compare_rendered`` 基础上增加：

    - ``figure_numbers_stripped``：被剔除的图内数字条目数（信息性）；
    - ``md_only`` / ``html_only`` 只统计图外文本，因为图内数字已在
      ``scripts/build_delivery_report.py`` 的图数据表规则里逐个校验。
    """

    figure_text = _FIGURE_RE.findall(str(html or ""))
    stripped = strip_figure_text(html)
    result = compare_rendered(markdown, stripped)
    result["figure_numbers_stripped"] = sum(
        sum(Counter(_NUM_RE.findall(normalize_text(html_to_text(block)))).values())
        for block in figure_text
    )
    result["figure_rule"] = "图内每个数字必须在同图 MD 数据块中同名同值（构建期硬断言）"
    result["passed_figures_separated"] = result["passed"]
    return result


def assert_same_source(markdown: str, html: str) -> dict[str, Any]:
    """不一致时抛 ``SameSourceError``，让上游 assemble 失败。"""

    result = compare_rendered(markdown, html)
    if not result["passed"]:
        detail = []
        if result["md_only"]:
            detail.append("仅 MD 有：" + "、".join(f"{k}×{v}" for k, v in result["md_only"].items()))
        if result["html_only"]:
            detail.append("仅 HTML 有：" + "、".join(f"{k}×{v}" for k, v in result["html_only"].items()))
        raise SameSourceError("MD/HTML 不同源：" + "；".join(detail))
    return result


def _inline(text: str) -> str:
    """转义并处理行内 Markdown（链接、粗体、行内代码）。"""

    value = html_lib.escape(str(text or ""), quote=False)
    value = re.sub(
        r"\[([^\]]+)\]\(([^)]+)\)",
        lambda m: f'<a href="{html_lib.escape(m.group(2), quote=True)}">{m.group(1)}</a>',
        value,
    )
    value = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", value)
    value = re.sub(r"`([^`]+)`", r"<code>\1</code>", value)
    return value


def _table(lines: list[str]) -> str:
    rows = []
    for line in lines:
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        rows.append(cells)
    header, body = rows[0], rows[2:] if len(rows) > 2 and _TABLE_SEP_RE.match(lines[1].strip()) else rows[1:]
    out = ["<table>", "<thead><tr>"]
    out.extend(f"<th>{_inline(cell)}</th>" for cell in header)
    out.append("</tr></thead><tbody>")
    for row in body:
        out.append("<tr>" + "".join(f"<td>{_inline(cell)}</td>" for cell in row) + "</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def markdown_to_html(markdown: str, *, title: str = "") -> str:
    """把本专题用到的 Markdown 子集机械转换为 HTML。

    支持：标题、段落、无序列表、引用、管道表格、粗体、行内代码、链接。
    不支持嵌套列表与代码块（本专题报告不使用）。
    """

    lines = str(markdown or "").splitlines()
    body: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if not stripped:
            index += 1
            continue
        heading = _HEADING_RE.match(stripped)
        if heading:
            level = len(heading.group(1))
            body.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
            index += 1
            continue
        if stripped.startswith("|"):
            block = []
            while index < len(lines) and lines[index].strip().startswith("|"):
                block.append(lines[index])
                index += 1
            body.append(_table(block))
            continue
        if _LIST_RE.match(line):
            items = []
            while index < len(lines) and _LIST_RE.match(lines[index]):
                items.append(_inline(_LIST_RE.match(lines[index]).group(1)))
                index += 1
            body.append("<ul>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>")
            continue
        if _OL_RE.match(line):
            items = []
            while index < len(lines) and _OL_RE.match(lines[index]):
                items.append(_inline(_OL_RE.match(lines[index]).group(1)))
                index += 1
            body.append("<ol>" + "".join(f"<li>{item}</li>" for item in items) + "</ol>")
            continue
        if _QUOTE_RE.match(line):
            quotes = []
            while index < len(lines) and _QUOTE_RE.match(lines[index]):
                quotes.append(_inline(_QUOTE_RE.match(lines[index]).group(1)))
                index += 1
            body.append('<p class="note">' + "<br>".join(quotes) + "</p>")
            continue
        paragraph = [stripped]
        index += 1
        while index < len(lines):
            nxt = lines[index].strip()
            if (not nxt or _HEADING_RE.match(nxt) or nxt.startswith("|")
                    or _LIST_RE.match(lines[index]) or _OL_RE.match(lines[index])
                    or _QUOTE_RE.match(lines[index])):
                break
            paragraph.append(nxt)
            index += 1
        body.append("<p>" + "<br>".join(_inline(item) for item in paragraph) + "</p>")

    page_title = html_lib.escape(title or "报告", quote=False)
    style = """
:root{--bg:#f6f7f9;--card:#fff;--ink:#1f2329;--muted:#646a73;--line:#e5e6eb;--accent:#245bdb}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.65 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:1120px;margin:0 auto;padding:32px 20px 64px}h1{font-size:26px;margin:0 0 6px}
h2{font-size:19px;margin:34px 0 12px;padding-left:10px;border-left:4px solid var(--accent)}
h3{font-size:16px;margin:22px 0 8px;color:#333}
table{width:100%;border-collapse:collapse;background:#fff;font-size:14px;margin:8px 0}
th,td{border-bottom:1px solid var(--line);padding:9px 10px;text-align:left;vertical-align:top}
th{background:#fafbfc;color:var(--muted);font-weight:600;white-space:nowrap}
code{font-family:ui-monospace,Consolas,monospace;font-size:12.5px}
ul{margin:6px 0 0 18px}li{margin:3px 0}
.note{color:var(--muted);font-size:13px}
@media(max-width:720px){.wrap{padding:20px 14px 48px}}
"""
    return (
        "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        + MARKER
        + f"<title>{page_title}</title><style>{style}</style></head>"
        + f'<body><div class="wrap">{"".join(body)}</div></body></html>'
    )
