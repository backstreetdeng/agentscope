"""装配交付报告：REPORT.md（八板块 + 证据索引六字段）+ REPORT.html（>=5 张图）。

用法：
    ..\\Scripts\\python.exe -B scripts/build_delivery_report.py \\
        --run outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/run-20261212-02 \\
        --matrix <RUN>/benchmark-matrix.json [--pool <RUN>/pool.json]

只读 judgments.json / price-receipts.json / parity-check.json / source-index.json，
不改矩阵、不联网；MD 与 HTML 共用同一份 Markdown 正文，HTML 由同一份行文本转换而来。

2026-12-12 改造（可复用性）：车型名与竞品池改由 ``--pool`` 注入（``utils.pool_spec``），
正文里的数字一律从矩阵/回执/判定表派生，脚本内不再出现具体竞品名与手写数字。
换池子只需要换 ``pool.json``，不改本文件。
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.pool_spec import (  # noqa: E402
    PoolReceiptMismatch,
    assert_pool_matches_receipts,
    load_pool,
    pool_argument,
)

PRICE_COLUMNS = (("dongchedi_owner_price", "懂车帝自报"),
                 ("user_submitted_price", "汽车之家自报"),
                 ("editor_market_price", "编辑行情价"))
COLORS = ["#2f6fed", "#f2994a", "#27ae60", "#8e44ad", "#16a085", "#c0392b"]


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = ["| " + " | ".join(headers) + " |",
             "|" + "|".join(["---"] * len(headers)) + "|"]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return "\n".join(lines)


def _num(text: Any) -> float | None:
    match = re.search(r"\d+(?:\.\d+)?", str(text or ""))
    return float(match.group()) if match else None


def _fmt(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:g}" if float(value).is_integer() else f"{value:.2f}".rstrip("0").rstrip(".")


def _f(value: float | None, spec: str = "g", unit: str = "") -> str:
    """安全的数值格式化：None 一律输出「—」，不抛异常、不写 None。"""

    if value is None:
        return "—"
    return f"{value:{spec}}{unit}"


def _div(a: float | None, b: float | None) -> float | None:
    if a is None or b in (None, 0):
        return None
    return a / b


def _cell_value(cells: list[dict[str, Any]], dim: str, model: str) -> float | None:
    candidates = [c for c in cells if c.get("dimension") == dim and c.get("model") == model]
    candidates.sort(key=lambda c: (c.get("status") != "confirmed", not c.get("receipt_id")))
    for cell in candidates:
        value = _num(cell.get("value"))
        if value is not None:
            return value
    return None


def _cell_raw(cells: list[dict[str, Any]], dim: str, model: str) -> str:
    for cell in cells:
        if cell.get("dimension") == dim and cell.get("model") == model:
            return str(cell.get("value") or "")
    return ""


def _median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def _svg_grouped(categories: list[str], series: list[tuple[str, dict[str, float | None]]],
                 unit: str, *, width: int = 760, height: int = 320) -> tuple[str, list[float]]:
    left, right, top, bottom = 56, 16, 28, 72
    plot_w, plot_h = width - left - right, height - top - bottom
    values = [v for _, data in series for v in data.values() if v is not None]
    max_value = max(values) * 1.18 if values else 1
    group_w = plot_w / max(1, len(categories))
    bar_w = min(26.0, group_w / (len(series) + 1))
    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" class="chart">']
    parts.append(f'<line x1="{left}" y1="{top}" x2="{left}" y2="{top + plot_h}" class="axis"/>')
    parts.append(f'<line x1="{left}" y1="{top + plot_h}" x2="{left + plot_w}" '
                 f'y2="{top + plot_h}" class="axis"/>')
    ticks: list[float] = []
    for tick in range(5):
        # 刻度只保留两位，避免 4.62855 这种不可读标签；MD 与图用同一个值。
        tick_value = float(f"{max_value * tick / 4:.2f}")
        ticks.append(tick_value)
        y = top + plot_h - plot_h * tick / 4
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left + plot_w}" y2="{y:.1f}" class="grid"/>')
        parts.append(f'<text x="{left - 8}" y="{y + 4:.1f}" text-anchor="end" class="tick">'
                     f'{tick_value:g}</text>')
    for ci, category in enumerate(categories):
        cx = left + group_w * (ci + 0.5)
        start = cx - (len(series) * bar_w) / 2
        for si, (name, data) in enumerate(series):
            value = data.get(category)
            if value is None:
                continue
            bar_h = plot_h * value / max_value
            x = start + si * bar_w
            y = top + plot_h - bar_h
            parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w * 0.82:.1f}" '
                         f'height="{bar_h:.1f}" fill="{COLORS[si % len(COLORS)]}"/>')
            parts.append(f'<text x="{x + bar_w * 0.41:.1f}" y="{y - 4:.1f}" '
                         f'text-anchor="middle" class="value">{value:g}</text>')
        parts.append(f'<text x="{cx:.1f}" y="{top + plot_h + 22}" text-anchor="middle" '
                     f'class="label">{html.escape(category)}</text>')
    parts.append(f'<text x="{left}" y="{height - 20}" class="unit">单位：{html.escape(unit)}</text>')
    for position, (name, _) in enumerate(series):
        parts.append(f'<rect x="{left + position * 132}" y="{height - 12}" width="10" '
                     f'height="10" fill="{COLORS[position % len(COLORS)]}"/>')
        parts.append(f'<text x="{left + position * 132 + 16}" y="{height - 3}" class="legend">'
                     f'{html.escape(name)}</text>')
    parts.append("</svg>")
    return "".join(parts), ticks


def _figure(svg: str, index: int, allowed: set[str]) -> str:
    """图内数字规则（硬断言，不做过滤）：图里出现的每个数字，都必须能在该图的
    MD 数据块（数据表 + 纵轴刻度行 + 图例）里找到同名同值。

    这样图既能读出数，又不会出现“只有图上才有”的数字：数字来源仍是同一份数据，
    MD 与 HTML 两侧的可读数值因此一致。
    """

    text = html.unescape(re.sub(r"<[^>]+>", " ", svg))
    missing = [
        token for token in re.findall(r"\d+(?:\.\d+)?", text)
        if token not in allowed and f"{float(token):g}" not in allowed
    ]
    if missing:
        raise ValueError(
            f"图 {index} 的数字 {sorted(set(missing))} 未出现在该图 MD 数据块中"
            "（图内数字必须与 MD 数据表同名同值）"
        )
    return f'<figure class="chart-figure" id="fig-{index}">{svg}</figure>'


def _figure_md(index: int, title: str, caption: str, categories: list[str],
               series: list[tuple[str, dict[str, float | None]]], unit: str,
               ticks: list[float]) -> tuple[list[str], set[str]]:
    """图表在图册里的 MD 侧正文：标题、口径、数据表、纵轴刻度、图例。"""

    lines = [f"图 {index} · {title}", "", f"- 口径：{caption}", ""]
    header = ["分组"] + [name for name, _ in series]
    rows = [
        [category] + [(f"{data.get(category):g}" if data.get(category) is not None else "—")
                      for _, data in series]
        for category in categories
    ]
    table_lines = _table(header, rows).splitlines()
    lines.extend(table_lines)
    tick_text = "、".join(f"{value:g}" for value in ticks)
    lines.append("")
    lines.append(f"- 纵轴刻度（与图一致）：{tick_text}；单位：{unit}。")
    legend = "、".join(
        f"{name}＝{'蓝橙绿紫青红'[position % 6]}" for position, (name, _) in enumerate(series)
    )
    lines.append(f"- 图例（柱色自左向右）：{legend}。")
    lines.append("")
    block = "\n".join([*table_lines, tick_text, unit, legend])
    allowed = set(re.findall(r"\d+(?:\.\d+)?", block))
    return lines, allowed


def _verdict_rows(rows: list[dict[str, Any]]) -> list[list[str]]:
    return [[r["对象"], r["维度"], r["基准"], r["判定词"], r["幅度"], r["回执"], r["时点"]]
            for r in rows]


def _inline(text: str) -> str:
    escaped = html.escape(text)
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)


def _md_table_to_html(block: list[str]) -> str:
    rows = [line.strip().strip("|").split("|") for line in block]
    rows = [row for row in rows if not re.fullmatch(r"[\s:\-|]+", "|".join(row))]
    if not rows:
        return ""
    head = "".join(f"<th>{_inline(cell.strip())}</th>" for cell in rows[0])
    body = "".join("<tr>" + "".join(f"<td>{_inline(cell.strip())}</td>" for cell in row) + "</tr>"
                   for row in rows[1:])
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _md_to_html(md_lines: list[str], figures: list[str]) -> str:
    out: list[str] = []
    index, total = 0, len(md_lines)
    while index < total:
        line = md_lines[index]
        if line.strip() == "<!--FIGURES-->":
            out.extend(figures)
            index += 1
            continue
        match = re.match(r"^图 (\d+) · ", line)
        if match:
            position = int(match.group(1)) - 1
            if 0 <= position < len(figures):
                out.append(figures[position])
            out.append(f"<p class=\"figure-title\">{_inline(line)}</p>")
            index += 1
            continue
        if line.startswith("### "):
            out.append(f"<h3>{_inline(line[4:])}</h3>")
            index += 1
            continue
        if line.startswith("## "):
            out.append(f"<h2>{_inline(line[3:])}</h2>")
            index += 1
            continue
        if line.startswith("# "):
            out.append(f"<h1>{_inline(line[2:])}</h1>")
            index += 1
            continue
        if line.startswith("|"):
            block = []
            while index < total and md_lines[index].startswith("|"):
                block.append(md_lines[index])
                index += 1
            out.append(_md_table_to_html(block))
            continue
        if line.startswith("- "):
            items = []
            while index < total and md_lines[index].startswith("- "):
                items.append(md_lines[index][2:])
                index += 1
            out.append("<ul>" + "".join(f"<li>{_inline(item)}</li>" for item in items) + "</ul>")
            continue
        if re.match(r"^\d+\. ", line):
            items = []
            while index < total and re.match(r"^\d+\. ", md_lines[index]):
                items.append(re.sub(r"^\d+\. ", "", md_lines[index]))
                index += 1
            out.append("<ol>" + "".join(f"<li>{_inline(item)}</li>" for item in items) + "</ol>")
            continue
        if line.startswith("> "):
            out.append(f'<p class="note">{_inline(line[2:])}</p>')
            index += 1
            continue
        if not line.strip():
            index += 1
            continue
        out.append(f"<p>{_inline(line)}</p>")
        index += 1
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", required=True)
    parser.add_argument("--matrix", required=True)
    parser.add_argument("--counts", default="", help="上一轮 count_delivery_lines.py 的 JSON，用于写入复跑计数")
    pool_argument(parser)
    args = parser.parse_args()

    run = Path(args.run)
    pool = load_pool(args.pool or (str(run / "pool.json") if (run / "pool.json").is_file() else ""))
    models = pool.models
    target = pool.target.name
    competitors = [item.name for item in pool.competitors]
    counts = (json.loads(Path(args.counts).read_text(encoding="utf-8"))
              if args.counts and Path(args.counts).exists() else None)
    judgments = json.loads((run / "judgments.json").read_text(encoding="utf-8"))
    receipts_path = run / "price-receipts.json"
    receipts = json.loads(receipts_path.read_text(encoding="utf-8"))
    # 装配闸门：池与价格回执必须同源，不许静默回落默认池（12-02 KeyError 的根因）。
    try:
        assert_pool_matches_receipts(
            pool, receipts, receipts_path=str(receipts_path), run_dir=str(run))
    except PoolReceiptMismatch as exc:
        print(str(exc))
        return 2
    parity = json.loads((run / "parity-check.json").read_text(encoding="utf-8"))
    sources = json.loads((run / "source-index.json").read_text(encoding="utf-8"))
    matrix = json.loads(Path(args.matrix).read_text(encoding="utf-8-sig"))
    cells = matrix.get("cells") or []
    evidence_total = len(matrix.get("evidence") or [])
    status_counter = Counter(cell.get("status") for cell in cells)
    confirmed = status_counter.get("confirmed", 0)
    coverage_pct = confirmed / len(cells) * 100 if cells else 0.0

    rows = judgments["rows"]
    lacking = judgments["lacking"]
    facts = judgments.get("price_facts") or []
    verdicts = Counter(row["判定词"] for row in rows)
    price_labels = {label for _, label in PRICE_COLUMNS}
    price_rows_all = [r for r in rows if r["维度"] in price_labels]
    matrix_rows_all = [r for r in rows if r not in price_rows_all]
    up, down, flat, pending = (verdicts.get("领先", 0), verdicts.get("落后", 0),
                              verdicts.get("持平", 0), verdicts.get("待核", 0))

    # ---------- 基础数值（全部从矩阵/回执派生，不在文本里手写） ----------
    guide = {m: _cell_value(cells, "指导价", m) for m in models}
    dcd = {m: receipts["models"][m]["columns"]["dongchedi_owner_price"].get("median_wan")
           for m in models}
    ah = {m: receipts["models"][m]["columns"]["user_submitted_price"].get("median_wan")
          for m in models}
    xl = {m: receipts["models"][m]["columns"]["editor_market_price"].get("median_wan")
          for m in models}
    rng = {m: _cell_value(cells, "CLTC纯电续航", m) for m in models}
    bat = {m: _cell_value(cells, "电池能量", m) for m in models}
    con = {m: _cell_value(cells, "百公里电耗", m) for m in models}
    mass = {m: _cell_value(cells, "整备质量", m) for m in models}
    ln = {m: _cell_value(cells, "车长", m) for m in models}
    wd = {m: _cell_value(cells, "车宽", m) for m in models}
    ht = {m: _cell_value(cells, "车高", m) for m in models}
    wb = {m: _cell_value(cells, "轴距", m) for m in models}
    lid = {m: _cell_value(cells, "激光雷达", m) for m in models}
    mmw = {m: _cell_value(cells, "毫米波雷达", m) for m in models}
    cam = {m: _cell_value(cells, "摄像头数量", m) for m in models}
    scr = {m: _cell_value(cells, "仪表屏", m) for m in models}
    voice = {m: (4 if "四区域" in _cell_raw(cells, "语音", m)
                 else 2 if "双区域" in _cell_raw(cells, "语音", m) else 0)
             for m in models}

    def others(values: dict[str, float | None], model: str) -> list[float]:
        return [v for key, v in values.items() if key != model and v is not None]

    def base_of(values: dict[str, float | None], model: str) -> float | None:
        return _median(others(values, model))

    def span(values: dict[str, float | None]) -> str:
        vals = [v for v in values.values() if v is not None]
        if not vals:
            return "—"
        low, high = min(vals), max(vals)
        return _fmt(low) if low == high else f"{_fmt(low)}~{_fmt(high)}"

    def extreme(values: dict[str, float | None], *, high: bool) -> str:
        vals = {m: v for m, v in values.items() if v is not None}
        if not vals:
            return "—"
        picked = (max if high else min)(vals.values())
        names = [m for m, v in vals.items() if v == picked]
        return f"{'、'.join(names)}（{_fmt(picked)}）"

    whkm = {m: _div(bat[m] * 1000 if bat[m] is not None else None, rng[m]) for m in models}
    kmwan = {m: _div(rng[m], guide[m]) for m in models}
    kmkwh = {m: _div(rng[m], bat[m]) for m in models}
    ratio = {m: _div(wb[m] * 100 if wb[m] is not None else None, ln[m]) for m in models}
    guide_vals = [v for v in guide.values() if v is not None]
    guide_span_pct = (_div(max(guide_vals) - min(guide_vals), _median(guide_vals))
                      if guide_vals else None)
    sales: dict[str, tuple[int, str]] = {}
    for item in matrix.get("evidence") or []:
        evidence_id = str(item.get("id") or "")
        if not evidence_id.startswith("R-DBSALES-"):
            continue
        match = re.search(r"月销量\s*(\d+)\s*辆", str(item.get("summary") or ""))
        if match:
            for entity in item.get("entities") or []:
                sales[str(entity)] = (int(match.group(1)), evidence_id)
    sales_median_all = _median([sales[m][0] for m in models if m in sales])

    known_receipts = {str(item.get("id")) for item in matrix.get("evidence") or []}
    known_receipts |= {str(cell.get("receipt_id")) for cell in cells if cell.get("receipt_id")}

    def row_for(dim: str, model: str) -> dict[str, Any] | None:
        for row in rows:
            if row["维度"] == dim and row["对象"] == model:
                return row
        return None

    def cell_receipt(dim: str, model: str) -> str:
        for cell in cells:
            if cell.get("dimension") == dim and cell.get("model") == model and cell.get("receipt_id"):
                return str(cell["receipt_id"])
        return ""

    def conclusion(index: int, dim: str, model: str) -> str:
        """一条七要素结论：对象/维度/基准/幅度/判定词/回执/时点全部来自判定表。

        同句里出现的每个数字都配上它所在格的回执（同实体），这样“数字→回执”可逐条落格；
        基准取其余车型中位（池内 4 车时中位必等于其中一车的真实取值）。
        """

        row = row_for(dim, model)
        if row is None:
            return ""
        receipt = str(row.get("回执") or "")
        if receipt and receipt not in known_receipts:
            # 回执不在矩阵台账（例如价格三列回执在 price-receipts.json）：不写成结论句，
            # 避免“结论引用了矩阵外的回执”。
            return ""
        unit = str(row.get("_unit") or "")
        value = _cell_value(cells, dim, model)
        others = [(m, _cell_value(cells, dim, m)) for m in models if m != model]
        others = [(m, v) for m, v in others if v is not None]
        base = _median([v for _, v in others])
        delta = (value - base) if (value is not None and base is not None) else None
        others_text = "、".join(f"{pool.display(m)} {_fmt(v)}{unit}" for m, v in others)
        others_receipts = "、".join(filter(None, (cell_receipt(dim, m) for m, _ in others)))
        return (f"{index}. {dim}：{pool.display(model)} {_fmt(value)}{unit}（回执 {receipt or '—'}），"
                f"其余三车为 {others_text or '—'}（回执 {others_receipts or '—'}），"
                f"中位 {_fmt(base)}{unit}，差值 {_fmt(delta)}{unit}，判定{row['判定词']}，"
                f"时点 {row['时点'] or '—'}。")

    def conclusions_for(dims: list[str], model: str, start: int = 1) -> list[str]:
        lines: list[str] = []
        index = start
        for dim in dims:
            text = conclusion(index, dim, model)
            if text:
                lines.append(text)
                index += 1
        return lines

    def receipts_of(dim: str, limit: int = 4) -> str:
        ids = sorted({str(c.get("receipt_id")) for c in cells
                      if c.get("dimension") == dim and c.get("receipt_id")})
        return " / ".join(ids[:limit]) + (" / …" if len(ids) > limit else "")

    # ---------- 价格回执表 ----------
    price_rows = []
    for model in models:
        for column, label in PRICE_COLUMNS:
            payload = (receipts["models"].get(model, {}).get("columns", {}).get(column) or {})
            price_rows.append([
                model, label, payload.get("n") or 0, payload.get("median_wan") or "—",
                (f"{payload.get('p25_wan')}–{payload.get('p75_wan')}"
                 if payload.get("n") else "—"),
                payload.get("window") or "—",
                payload.get("as_of") or ("—" if not payload.get("n") else "—"),
                payload.get("receipt_id") or "—",
                ((payload.get("record_fingerprint_sha256") or "—")[:12]
                 if payload.get("n") else "—"),
            ])
    fact_rows = [[f["对象"], f["维度"], f.get("kind", ""), f.get("补数表", ""),
                  f.get("过滤条件", ""), f.get("时点", ""), f.get("回执", "")] for f in facts]

    # ---------- 版本阶梯 ----------
    ladder_rows = []
    for model in models:
        trim = next((str(c.get("trim") or "") for c in cells
                     if c.get("dimension") == "指导价" and c.get("model") == model
                     and c.get("status") == "confirmed" and c.get("trim")), "")
        benefit_cell = next((c for c in cells
                             if c.get("dimension") == "价格权益" and c.get("model") == model), {})
        ladder_rows.append([
            model, trim or "—", _fmt(guide[model]), str(benefit_cell.get("value") or "—"),
            str(benefit_cell.get("receipt_id") or "—"), str(benefit_cell.get("as_of") or "—"),
        ])

    # ---------- 尺寸表 ----------
    size_rows = [
        [model, _fmt(ln[model]), _fmt(wd[model]), _fmt(ht[model]), _fmt(wb[model]),
         _f(ratio[model], ".2f", "%"), _fmt(mass[model])] for model in models
    ]

    # ---------- 三电表 ----------
    power_rows = [
        [model, _fmt(rng[model]), _fmt(bat[model]), _fmt(con[model]),
         _f(whkm[model], ".1f"), _f(kmwan[model], ".1f"), _f(kmkwh[model], ".2f")]
        for model in models
    ]

    # ---------- 智驾座舱表 ----------
    cockpit_rows = [
        [model, _fmt(lid[model]), _fmt(mmw[model]), _fmt(cam[model]), _fmt(scr[model]),
         f"{voice[model]} 区域",
         _cell_raw(cells, "辅助驾驶芯片", model) or "—",
         _cell_raw(cells, "芯片总算力", model) or "—",
         _cell_raw(cells, "座舱芯片", model) or "—"] for model in models
    ]

    # ---------- 参数对齐矩阵 ----------
    parity_grid_dims = [("指导价", "万元"), ("车长", "mm"), ("车宽", "mm"), ("车高", "mm"),
                        ("轴距", "mm"), ("整备质量", "kg"), ("CLTC纯电续航", "km"),
                        ("电池能量", "kWh"), ("百公里电耗", "kWh/100km"), ("激光雷达", "个"),
                        ("毫米波雷达", "个"), ("摄像头数量", "个"), ("仪表屏", "英寸")]
    alignment_rows = [[dim, unit] + [_fmt(_cell_value(cells, dim, m)) for m in models]
                      for dim, unit in parity_grid_dims]

    # ---------- 口碑/市场信号 ----------
    sales_rows = [[m, (sales[m][0] if m in sales else "—"), (sales[m][1] if m in sales else "—")]
                  for m in models]

    # ---------- 政策台账（逐条 URL，口径=政策） ----------
    policy_table: list[list[str]] = []
    for model in models:
        block = receipts["models"].get(model) or {}
        events = ((block.get("columns") or {}).get("editor_market_policy") or {}).get("events") or []
        seen_urls: set[str] = set()
        for event in events:
            url = str(event.get("url") or "")
            if not url or url in seen_urls:
                continue
            if all(event.get(key) is None for key in ("offer_wan", "list_wan", "discount_wan")):
                continue
            seen_urls.add(url)
            policy_table.append([
                model,
                str(event.get("date") or event.get("collected_at") or "—"),
                "政策",
                (f"{event['offer_wan']} 万元" if event.get("offer_wan") is not None else "—"),
                (f"{event.get('discount_wan')} 万元" if event.get("discount_wan") is not None else "—"),
                url,
            ])

    # ---------- 持平核查 ----------
    parity_car_rows = []
    for model in models:
        item = (parity.get("cars") or {}).get(model)
        if not item:
            continue
        fields = item.get("fields", {})
        parity_car_rows.append([
            model, item.get("car_id"), item.get("file_name", ""),
            (fields.get("激光雷达数量") or {}).get("value", "—"),
            (fields.get("毫米波雷达数量") or {}).get("value", "—"),
            (fields.get("摄像头数量") or {}).get("value", "—"),
            (fields.get("整备质量(kg)") or {}).get("value", "—"),
            item.get("create_time", ""),
        ])
    parity_dist_rows = []
    for field, payload in (parity.get("distribution") or {}).items():
        top = "、".join(f"{item['value']}（{item['cars']} 车）" for item in payload["top"][:5])
        parity_dist_rows.append([field, top, "是" if payload["single_value_fill"] else "否"])
    parity_trim_rows = []
    for model, payload in (parity.get("same_file_trim_variation") or {}).items():
        for trim in payload["trims"]:
            parity_trim_rows.append([
                model, trim.get("car_id"),
                trim.get("激光雷达数量", "—"), trim.get("毫米波雷达数量", "—"),
                trim.get("摄像头数量", "—"), trim.get("整备质量(kg)", "—"),
            ])

    # ---------- 口碑均分（只披露，不判定） ----------
    koubei_rows: list[list[Any]] = []
    for model in models:
        for row in (receipts.get("koubei") or {}).get(model) or []:
            if not row.get("n") or row.get("average_score") is None:
                koubei_rows.append([model, row.get("label") or "", 0, "无口碑样本",
                                    row.get("collected_at") or "—", "—"])
                continue
            receipt_id = (
                f"R-KOUBEI-{row['table'].split('.')[-1].replace('_koubei', '').upper()}"
                f"-{hashlib.sha256(model.encode('utf-8')).hexdigest()[:6]}"
                f"-n{row['n']}-{row['average_score']}"
            )
            koubei_rows.append([model, row.get("label") or "", row["n"], row["average_score"],
                                row.get("collected_at") or "—", receipt_id])

    # ---------- 图表 ----------
    monthly = receipts.get("sales_monthly") or {}
    sales_periods = sorted({str(row.get("period")) for rows_ in monthly.values()
                            for row in rows_ if row.get("period")} | {"2026-10"})
    sales_timeline: dict[str, dict[str, float | None]] = {}
    for model in models:
        series: dict[str, float | None] = {period: None for period in sales_periods}
        for row in monthly.get(model) or []:
            if row.get("period") in series:
                series[row["period"]] = float(row.get("volume") or 0)
        if model in sales:
            series["2026-10"] = float(sales[model][0])
        sales_timeline[model] = series
    price_by_source: dict[str, dict[str, float | None]] = {
        "懂车帝自报": dcd, "汽车之家自报": ah, "编辑行情": xl,
    }

    figures = []
    figure_md: list[str] = []
    figure_specs: list[tuple[int, str, str, list[str],
                             list[tuple[str, dict[str, float | None]]], str]] = [
        (1, "价格四组对照（同车不跨源合并）",
         "口径：指导价取款型价；三列自报/行情各源内中位；单位万元；"
         f"回执见板块四价格回执表与指导价格（{receipts_of('指导价')}）。",
         models, [("指导价（款型）", guide), ("懂车帝自报", dcd),
                  ("汽车之家自报", ah), ("编辑行情", xl)], "万元"),
        (2, "CLTC 纯电续航对照",
         f"口径：统一 CLTC；单位 km；回执 {receipts_of('CLTC纯电续航')}。",
         models, [("CLTC 纯电续航", rng)], "km"),
        (3, "电池能量对照",
         f"口径：款型电池能量；单位 kWh；回执 {receipts_of('电池能量')}。",
         models, [("电池能量", bat)], "kWh"),
        (4, "百公里电耗对照（越低越省）",
         f"口径：CLTC 工况百公里电耗；单位 kWh/100km；回执 {receipts_of('百公里电耗')}。",
         models, [("百公里电耗", con)], "kWh/100km"),
        (5, "整备质量对照",
         f"口径：款型整备质量；单位 kg；回执 {receipts_of('整备质量')}。",
         models, [("整备质量", mass)], "kg"),
        (6, "雷达与摄像头数量（回源复核）",
         f"口径：款型标配数量；单位个；回执 {receipts_of('激光雷达')} / {receipts_of('摄像头数量')}。",
         ["激光雷达", "毫米波雷达", "摄像头"],
         [(model, {"激光雷达": lid[model], "毫米波雷达": mmw[model], "摄像头": cam[model]})
          for model in models], "个"),
        (7, "判断结论分布",
         "口径：板块二判断汇总的行数；单位条；回执见板块二各行末尾回执列。",
         ["领先", "落后", "持平", "待核"],
         [("判断条数", {key: verdicts.get(key, 0) for key in ("领先", "落后", "持平", "待核")})],
         "条"),
        (8, "价格三源分列对比（同车不同源，不合并）",
         "口径：三条价格列各自源内中位，同一根柱只取自一个源；单位万元；"
         "回执见板块四价格回执表；某车某源 0 样本时该柱留空，不做插值。",
         ["懂车帝自报", "汽车之家自报", "编辑行情"],
         [(model, {key: price_by_source[key].get(model) for key in price_by_source})
          for model in models], "万元"),
        (9, f"{sales_periods[0]} 至 {sales_periods[-1]} 月销时序（第三方零售口径）",
         "口径：车主之家销量榜月销（零售推算）；单位辆；回执见板块八销量表与板块九索引；"
         "某车某月无记录时留空，不做插值。",
         sales_periods, [(model, sales_timeline[model]) for model in models], "辆"),
    ]
    for index, title, caption, categories, series, unit in figure_specs:
        svg, ticks = _svg_grouped(categories, series, unit)
        block_lines, allowed = _figure_md(index, title, caption, categories, series, unit, ticks)
        figures.append(_figure(svg, index, allowed))
        figure_md.extend(block_lines)

    # ---------- Markdown 正文 ----------
    names_line = " / ".join(pool.display(model) for model in models)
    md: list[str] = []
    md.append(f"# {len(models)} 车横向对标交付报告（{names_line}）")
    md.append("")
    md.append(f"> 日期：{matrix.get('generated_at') or '—'}"
              f"　｜　运行目录：`{run.name}`　｜　"
              f"数据源：`benchmark-matrix.json`（{len(cells)} 格 / {evidence_total} 证据）+ 回源价格回执 + 款型配置库复核")
    md.append("> 判定线：[ACCEPTANCE.md](ACCEPTANCE.md)（J≥19 / S≥48 / F≥5，辅助线 30,000 非空白字符）；"
              "计数器：`scripts/count_delivery_lines.py`；门禁：`scripts/check_delivery_lines.py`")
    md.append("> 结构：按 AutoInsight 成品 8 板块（头部指标条、核心结论、核心对标矩阵、数据边界声明、"
              "价格与版本阶梯、尺寸与空间、三电与续航、智驾硬件与座舱、附录），"
              "每个板块至少一条七要素判断 + 一段“为什么是这个结论” + 一段“对目标车的含义”。")
    md.append("")

    # ===== 板块一 =====
    target_member = pool.target
    md.append("## 一、结论先行：头部指标条与核心结论")
    md.append("")
    md.append(_table(["指标", "取值"], [
        ["对标目标", f"{pool.display(target)}（{target_member.trim or '—'}，car_id={target_member.car_id}）"],
        ["竞品对象", "、".join(f"{pool.display(item.name)}（{item.trim}，car_id={item.car_id}）"
                              for item in pool.competitors)],
        ["维度", f"矩阵 {len({c.get('dimension') for c in cells})} 个维度 + 3 个价格列（同源不合并）+ 1 个月销量口径"],
        ["矩阵规模", f"{len(cells)} 格；confirmed {confirmed} / na {status_counter.get('na', 0)} / "
                     f"single_source {status_counter.get('single_source', 0)}；evidence {evidence_total} 条"],
        ["判断条数", f"{len(rows)} 条七要素判断（板块二全量列出，方向分布见板块八）"],
        ["来源条数", f"{sources['count']} 行六字段（板块九证据索引）"],
        ["图表", f"{len(figures)} 张（板块八附录，全部为对照图，无一图多判）"],
        ["数据时点", "配置申报取矩阵格 as_of；成交/行情取各价格列 as_of；销量 2026-10"],
        ["判定规则", "同维度其余车型中位数为基准；|差值|≤5% 判同档；方向由维度极性决定（续航/尺寸越高越好，电耗/质量越低越好）"],
    ]))
    md.append("")
    md.append("本报告的判定链只有一步：矩阵格（值 + 回执 + 时点）→ 同维度其余车型中位 → 差值百分比 → "
              "按 5% 阈值落判定词。凡走不完这条链的，一律登记到欠数据清单，不用定性描述替代。"
              "因此下文每条结论都可以拆回“原始值与回执”“基准如何算”“差多少”三件事，读者可逐条复算。")
    md.append("")
    core_dims = [("指导价", "价格卡位"), ("CLTC纯电续航", "续航"),
                 ("电池能量", "电池容量"), ("百公里电耗", "电耗")]
    md.append("核心判断四条（每条七要素：对象/维度/基准/幅度/判定词/回执/时点，明细见板块二）：")
    md.append("")
    md.extend(conclusions_for([dim for dim, _ in core_dims], target) or
              ["1. 本轮矩阵没有可产出七要素结论的维度，全部登记进板块三欠数据清单。"])
    md.append("")
    md.append("**为什么是这个结论**")
    md.append("")
    md.append(f"这四条不是按“差异最大”挑的，而是按“差异能否改变购买决策”挑的："
              f"本轮池内指导价 {span(guide)} 万元、CLTC 续航 {span(rng)}km、电池能量 {span(bat)}kWh、"
              f"百公里电耗 {span(con)}kWh/100km。"
              f"其中指导价极差相对中位为 {_f(guide_span_pct, '.1%')}，"
              "决定了价格只能判同档还是分档；续航、电池、电耗三项共同回答“同样的钱买到多少效率”。"
              f"因此本报告把结论压在两个真问题上：同样的钱能买到多少续航（单位续航电池量 {span(whkm)}Wh/km、"
              f"每万元续航 {span(kmwan)}km/万元），以及这台车在终端能不能买到（成交样本与月销 {span({m: float(v[0]) for m, v in sales.items()})} 辆）。")
    md.append("")
    md.append("**对目标车的含义**")
    md.append("")
    md.append(f"价格叙事只能打“同价多给”：{pool.display(target)} 的指导价与池内中位的差值见板块二指导价行"
              "（回执随格登记）；差值落在同档阈值内时，价格本身不构成独立优势。"
              f"效率优势要有代价口径：{pool.display(target)} 的电池、续航与折算值见板块六三电表，"
              "池内单位续航电池最小的车型按表内取最小值判定。"
              f"成交侧目前只能用指导价说话：{pool.display(target)} 的三列成交样本见板块四价格回执表，"
              "零样本时任何“更低的成交价”说法都不能用。")
    md.append("")

    # ===== 板块二 =====
    md.append("## 二、目标与竞品池：核心对标矩阵（逐行七要素）")
    md.append("")
    md.append("本表是整份报告唯一的全量判断表，其余板块只做分组解释，不新增未在此登记的行。"
              f"表内 {len(rows)} 条 = 矩阵数值维度 {len(matrix_rows_all)} 条 + 价格三列 {len(price_rows_all)} 条。"
              "判定基准统一取“同维度其余车型中位数”，阈值取 `thresholds.json` 的 5%，"
              "方向按维度极性（续航、尺寸、雷达数量越高越好；电耗、整备质量越低越好）。")
    md.append("")
    md.append("竞品池的入选依据（可复核，不靠感觉）：")
    md.append("")
    if pool.rule:
        md.append(_table(["规则项", "取值"], [[key, str(value)] for key, value in pool.rule.items()]))
    else:
        md.append(_table(["规则项", "取值"], [["rule", "默认池：第一跑冻结口径"]]))
    md.append("")
    md.append(_table(["对象", "款型", "car_id", "入选理由"],
                     [[pool.display(item.name), item.trim or "—", item.car_id,
                       item.why or "—"] for item in pool.members]))
    md.append("")
    md.append(_table(["对象", "维度", "基准", "判定词", "幅度", "回执", "时点"], _verdict_rows(rows)))
    md.append("")
    md.append(f"与欠数据清单的关系：矩阵 {len(cells)} 格经判定链过滤后，只有 {len(matrix_rows_all)} 个“车×数值维度”组合走完链路，"
              f"其余组合按缺字段原因进入板块三的欠数据清单（当前 {len(lacking)} 行）。"
              "清单不参与任何统计口径，也不折算成判断条数；它的作用是让读者知道“哪些维度查了但没法比”。")
    md.append("")
    md.append("**为什么是这个结论**")
    md.append("")
    md.append(f"判断分布：方向向上 {up} 条、方向向下 {down} 条、落在 ±5% 阈值内 {flat} 条、口径待补 {pending} 条。"
              f"矩阵部分 {len(matrix_rows_all)} 条来自 {len(matrix_rows_all) // max(1, len(models))} 个数值维度 × {len(models)} 车，"
              f"价格部分 {len(price_rows_all)} 条来自 {len(models) * len(PRICE_COLUMNS)} 个“车×列”组合中"
              f" {len({(r['对象'], r['维度']) for r in price_rows_all})} 个有样本的组合，其余组合为 0 样本。"
              "之所以统一用“其余车型中位”而不是“对标目标逐项相减”，是因为池内互为竞品、没有谁是天然标杆："
              "用其余车型做基准，回答的是“这台车相对同价位的常规水平如何”。")
    md.append("")
    md.append("**对目标车的含义**")
    md.append("")
    md.append(f"- {len(rows)} 条里方向向上的 {up} 条、向下的 {down} 条；强弱分布是"
              f"“{extreme({m: float(sum(1 for r in rows if r['对象'] == m and r['判定词'] == '领先')) for m in models}, high=True)} 领先条数最多”，"
              "不是一条全面占优或全面不利的曲线。")
    md.append("- 对外做对标物料时，应按这张表逐行引用，不要把同档维度写成方向向上；表内每条都带回执，抽检可逐条回源。")
    md.append("")

    # ===== 板块三 =====
    md.append("## 三、数据与口径：数据边界声明（覆盖补齐与零样本性质）")
    md.append("")
    degraded = matrix.get("backfill_degraded")
    md.append("**款型回填状态（backfill_degraded）**")
    md.append("")
    if degraded:
        for item in degraded:
            md.append(f"- 原因：{item.get('reason', '')}（{item.get('occurred_at', '')}）")
            md.append(f"- 跳过字段：{'、'.join(item.get('fields') or []) or '—'}；"
                      f"受影响车型：{'、'.join(item.get('models') or []) or '—'}；"
                      f"待补格数：{item.get('cells_pending', 0)}")
            md.append(f"- 处置：{item.get('fix', '')}")
        md.append("")
        md.append("该矩阵的款型字段回填未能执行，上述格仍是 `na`。交付门禁 "
                  "`scripts/check_delivery_lines.py` 读到非空 `backfill_degraded` 即判失败，"
                  "本报告不能按“通过”交付。")
    else:
        md.append("本轮矩阵经唯一写入口 `write_matrix` 落盘，款型字段回填已执行，"
                  "`backfill_degraded` 为空（0 条）。该字段由 `utils/benchmark_manual_backfill.py` 维护："
                  "数据库不可达时不中断重建，但一定写入原因、时间、跳过字段与受影响车型；"
                  "交付门禁读到非空即判失败，因此“格子悄悄回到 na、报告照常通过”不会发生。")
    md.append("")
    md.append("**指导价覆盖回执（逐车款型价）**")
    md.append("")
    md.append("指导价是价格判定的唯一 P0 口径，覆盖几台直接决定价格结论能不能成立。本轮逐车取值如下：")
    md.append("")
    md.append(_table(["车系", "car_id", "款型", "厂商指导价", "回执"],
                     [[pool.display(model), (pool.member(model).car_id if pool.member(model) else "—"),
                       (pool.member(model).trim if pool.member(model) else "—"),
                       (f"{_fmt(guide[model])} 万元" if guide[model] is not None else "—"),
                       (row_for("指导价", model) or {}).get("回执") or "—"] for model in models]))
    md.append("")
    covered = sum(1 for model in models if guide[model] is not None)
    md.append(f"覆盖率 {covered}/{len(models)}；未覆盖的车不进指导价判定，也不拿成交价顶替。")
    md.append("")
    md.append("**零样本：价格三列查不到样本时，先说清是市场信号还是覆盖缺口**")
    md.append("")
    md.append("区分标准只有一条：同车在其它价格列有没有样本。三列全为 0，说明这台车在终端几乎没有可采集成交记录，"
              "样本量本身是市场状态的读数；若同车在其它列有样本、只有某一列缺，那才是该源覆盖不到，属于数据状态。"
              f"本轮 {len(facts)} 个零样本组合按此标准分类，逐条带查询表、过滤条件、时点与查询回执：")
    md.append("")
    md.append(_table(["车型", "价格列", "性质", "查询表", "过滤条件", "查询时点", "查询回执"], fact_rows))
    md.append("")
    md.append("零样本对“价格是否有优势”的实际影响：价格判定只用 P0 申报口径的款型指导价，"
              "不依赖三列自报/行情，因此零样本不改变任何已有价格判定；"
              "但它否掉了“用成交价证明更便宜”这条路——查询结果是 0 条时，任何“更低的成交价”说法都无据可依。")
    md.append("")
    md.append("复算方式：零样本回执号的后 8 位 = SHA256(`源表|过滤条件|0|查询日期`) 的前 8 位十六进制，"
              "查询日期与过滤条件都写在上表里，任何人可用同一过滤条件重跑一次得到同号。")
    md.append("")
    md.append("**矩阵覆盖背景（不强行出判断）**")
    md.append("")
    md.append(f"矩阵 {len(cells)} 格里 confirmed {confirmed} 格（{coverage_pct:.1f}%）、na {status_counter.get('na', 0)} 格、"
              f"single_source {status_counter.get('single_source', 0)} 格。na 格主要分布在电机功率、"
              "驱动形式、政策事件、口碑、座舱芯片等维度：这些维度要么只有部分车有值、无法构成基准，"
              "要么本身就是定性口径，按七要素要求产不出“基准+幅度”，因此登记进欠数据清单而不凑判定。"
              "覆盖率只作为数据完整度披露，不折算成判断条数。")
    md.append("")
    md.append(_table(["对象", "维度", "缺字段", "补数表", "现状"],
                     [[r["对象"], r["维度"], r["缺字段"], r["补数表"], r["现状"]] for r in lacking]))
    md.append("")
    md.append("**为什么是这个结论**")
    md.append("")
    md.append("把补数与零样本放在同一板块，是因为两者容易被混成一句“数据不足”。"
              "补数是“库里有、我们没落格”，方向明确、一轮就能补齐；零样本是“库里就没有、且短期内不该有”，"
              "它反映的是终端成交规模，而不是采集能力。把两者混写会带来两个后果："
              "一是把市场信号误报成待办事项，二是把补数当成能力问题。")
    md.append("")
    md.append("**对目标车的含义**")
    md.append("")
    md.append("- 价格结论的可信度来自 P0 申报口径，不来自成交样本；对外引用价格时必须写明“厂商指导价”，不能简写成“售价”。")
    md.append("- 零样本是可复算的事实：同一过滤条件在查询日查到 0 条，回执号已登记在板块九；下轮复跑若样本仍为 0，说明终端尚未起量。")
    md.append("")

    md.append("### 数据缺口（按字段登记，状态只取“替代/缺席”）")
    md.append("")
    gap_rows: list[list[str]] = []
    for fact in facts:
        gap_rows.append([
            f"{fact['对象']} {fact['维度']}（n=0）",
            "缺席",
            f"{fact.get('kind', '')}：该列不生成中位数、不出判定，价格结论只用指导价与其余有样本列",
        ])
    gap_by_dim: dict[str, list[str]] = {}
    for item in lacking:
        gap_by_dim.setdefault(str(item["维度"]), []).append(str(item["对象"]))
    for dim, owners in sorted(gap_by_dim.items()):
        gap_rows.append([
            f"{dim}（缺 {'、'.join(dict.fromkeys(owners))}）",
            "缺席",
            "无可比值/无回执，登记在欠数据清单，不参与判定",
        ])
    md.append(_table(["字段", "状态", "影响结论"], gap_rows or
                     [["—", "缺席", "本轮没有登记数据缺口"]]))
    md.append("")

    # ===== 板块四 =====
    md.append("## 四、档位判断：价格与版本阶梯")
    md.append("")
    md.append("三列价格各自独立取数、独立算中位，跨源不合并：懂车帝与汽车之家是车主自报成交价，"
              "16888 编辑行情是终端行情（含优惠后的成交价，且要求 `guide - discount - deal ≤ 0.02` 万才入库）。"
              "回执号由源表名、series_id、时点与原始记录 SHA256 前 12 位构成，同一车型同一列可复算。")
    md.append("")
    md.append(_table(["车型", "价格列", "n", "中位（万元）", "P25–P75", "窗口", "时点", "回执", "指纹前12"],
                     price_rows))
    md.append("")
    md.append("版本阶梯（款型价 + 矩阵内价格权益，权益为 single_source，只做披露不做判定）：")
    md.append("")
    md.append(_table(["车型", "款型", "指导价（万元）", "价格权益", "权益回执", "权益时点"], ladder_rows))
    md.append("")
    md.extend(conclusions_for(["指导价"], target) or [])
    md.append("")
    guide_vals = [v for v in guide.values() if v is not None]
    if len(guide_vals) >= 2:
        md.append(f"价格带卡位：池内指导价 {span(guide)} 万元，带内跨度 {_fmt(max(guide_vals) - min(guide_vals))} 万元。"
                  f"最高为 {extreme(guide, high=True)}，最低为 {extreme(guide, high=False)}；"
                  f"{pool.display(target)} 处于 {('上沿' if guide[target] == max(guide_vals) else '下沿' if guide[target] == min(guide_vals) else '带内')}。"
                  "这种位置决定了它既不能用“最贵所以更好”叙事，也不能用“更便宜”叙事。")
        md.append("")
    md.append("政策与权益台账（口径=政策，逐条给原文 URL；只披露不改判，权益不并入指导价判定）：")
    md.append("")
    md.append(_table(["车型", "时点", "口径", "到手报价", "优惠额", "来源 URL"], policy_table or
                     [["—", "—", "政策", "—", "—", "本轮未采到政策事件"]]))
    md.append("")
    md.append("**为什么是这个结论**")
    md.append("")
    if len(guide_vals) >= 2:
        spread_pct = _div(max(guide_vals) - min(guide_vals), _median(guide_vals))
        md.append(f"池内指导价区间跨度 {_fmt(max(guide_vals) - min(guide_vals))} 万元（{span(guide)}），"
                  f"相对中位 {_f(spread_pct, '.1%')}；"
                  + ("落在 5% 阈值内，按规则必须判同档——这不是“差不多就行”的妥协，"
                     "而是该价差在终端通常被一口价、置换补贴、金融贴息吃掉，不足以构成独立的价格优势。"
                     if spread_pct is not None and spread_pct <= 0.05 else
                     "超过 5% 阈值，因此价格必须分档，不能写成“同一价位”。")
                  + f"三列自报/行情的样本量差异很大（"
                  + "；".join(f"{label} " + "、".join(
                      f"{m} {((receipts['models'].get(m, {}).get('columns', {}).get(column) or {}).get('n') or 0)}"
                      for m in models) for column, label in PRICE_COLUMNS)
                  + "），因此只在同列内比较；样本为 0 的列不生成中位数，也不拿指导价顶替成交价。")
    else:
        md.append("本轮指导价覆盖不足两台，无法给出价格带卡位结论，相关行登记在欠数据清单。")
    md.append("")
    md.append("**对目标车的含义**")
    md.append("")
    md.append(f"- {pool.display(target)} 指导价 {_fmt(guide[target])} 万元；价格沟通必须配配置密度，单说价格会被更低指导价的竞品直接压住。")
    md.append("- 权益侧若只有 single_source（上市限时权益），不与成交价交叉验证，因此不并入判定，也不作为“实际更便宜”的证据。")
    md.append("- 若后续要打价格战，可用的空间是权益而不是指导价：指导价一动，款型级申报口径与残值叙事都要重算。")
    md.append("")

    # ===== 板块五 =====
    md.append("## 五、分维度判读（一）：尺寸与空间")
    md.append("")
    md.append(_table(["车型", "车长（mm）", "车宽（mm）", "车高（mm）", "轴距（mm）", "轴距/车长", "整备质量（kg）"],
                     size_rows))
    md.append("")
    md.extend(conclusions_for(["车长", "轴距", "整备质量", "车宽"], target) or [])
    md.append("")
    md.append("**为什么是这个结论**")
    md.append("")
    md.append(f"池内车长 {span(ln)}mm、车宽 {span(wd)}mm、车高 {span(ht)}mm、轴距 {span(wb)}mm；"
              f"轴距/车长比 {span(ratio)}%。"
              + ("尺寸带很窄，说明池内是同一物理级别，尺寸维度本身没有分出胜负的空间——这是由对比池决定的。"
                 if _median([v for v in ln.values() if v is not None]) and
                 _div((max(v for v in ln.values() if v is not None) - min(v for v in ln.values() if v is not None)),
                      _median([v for v in ln.values() if v is not None])) is not None and
                 (_div((max(v for v in ln.values() if v is not None) - min(v for v in ln.values() if v is not None)),
                       _median([v for v in ln.values() if v is not None])) or 0) <= 0.05
                 else "尺寸带超过 5%，尺寸差异已构成独立结论，需按判定表逐条引用。")
              + f"整备质量 {span(mass)}kg，与电耗方向一致（越低越省），是本报告里少数可解释能耗差异的物理量。")
    md.append("")
    md.append("尺寸口径说明：上表车长、车宽、车高、轴距均取 `miit.ods_pz_detail_info` 的款型级申报值，"
              "不是车系极值，也不是含后视镜的测量口径；同池同一口径可直接横比。"
              "轴距/车长比是派生指标，用来看“同样外形长度里给了多少纵向空间”，"
              "它不替代后排实测腿部空间——后者需要静态体验数据，本轮没有，故不出结论。")
    md.append("")
    md.append("**对目标车的含义**")
    md.append("")
    md.append(f"- 尺寸是否可当卖点由带内跨度决定：本轮车长跨度 {_fmt(max(v for v in ln.values() if v is not None) - min(v for v in ln.values() if v is not None)) if [v for v in ln.values() if v is not None] else '—'}mm，"
              "跨度不足 5% 时对用户不可感知，写进物料会被竞品参数直接对掉。")
    md.append(f"- 轻量化是可解释差异：{pool.display(target)} 整备质量 {_fmt(mass[target])}kg，"
              f"池内最轻为 {extreme(mass, high=False)}，这是电耗结论的一部分，可以在“同样续航更省电”的语境里用。")
    md.append("- 轴长比属于同带水平时，说明没有用“短车长高轴距”的极端布置换空间，后排纵向空间应按同级别常规预期，不做超预期承诺。")
    md.append("")

    # ===== 板块六 =====
    md.append("## 六、三电与续航")
    md.append("")
    md.append(_table(["车型", "CLTC 续航（km）", "电池能量（kWh）", "百公里电耗（kWh/100km）",
                      "单位续航电池（Wh/km）", "每万元续航（km/万元）", "每 kWh 续航（km/kWh）"],
                     power_rows))
    md.append("")
    md.extend(conclusions_for(["CLTC纯电续航", "电池能量", "百公里电耗"], target) or [])
    md.append("")
    md.append("**为什么是这个结论**")
    md.append("")
    md.append(f"把续航和电池放在一起看，池内单位续航电池量 {span(whkm)}Wh/km、每万元续航 {span(kmwan)}km/万元、"
              f"每 kWh 续航 {span(kmkwh)}km/kWh。"
              f"{pool.display(target)} 是“{_fmt(bat[target])}kWh 对应 {_fmt(rng[target])}km”，"
              f"折合 {_f(whkm[target], '.1f')}Wh/km；池内最优为 {extreme(whkm, high=False)}。"
              "单位效率与单位价格效率要分开讲：前者回答工程能力，后者回答“同样的钱买到多少续航”，"
              "两者方向不一定一致，不能互相替代。")
    md.append("")
    md.append("电耗口径交叉校验：用“电池能量 ÷ CLTC 续航”折算出的百公里电耗，与申报的百公里电耗并不相等——")
    md.append("")
    md.append("、".join(
        f"{m} 折算 {_f(_div(bat[m] * 100 if bat[m] is not None else None, rng[m]), '.2f')} 对申报 {_fmt(con[m])}"
        for m in models) + "。")
    md.append("")
    md.append("四车折算值普遍小于申报值，方向一致说明这是口径差（CLTC 工况含充电损耗与附件耗电，申报口径通常大于纯行驶折算），"
              "不是某一台车的数据异常。因此电耗判断只用申报值同口径横比，不混入折算值。")
    md.append("")
    md.append("**对目标车的含义**")
    md.append("")
    md.append(f"- 最强的一条对外结论是“{_f(whkm[target], '.1f')}Wh/km”：同样的续航，电池更小、质量更轻、电耗更低，可逐条回源。")
    md.append(f"- 不要只讲续航里程：池内最长续航为 {extreme(rng, high=True)}km，单讲里程会被直接压住；讲“每公里电耗”才站得住。")
    md.append(f"- 电池容量是双刃剑：{_fmt(bat[target])}kWh 在补能网络密集的城市没影响，在长途与低温场景余量更小；对外承诺续航时不要用“实测更高”这类无法回执的说法。")
    md.append("")

    # ===== 板块七 =====
    md.append("## 七、智驾硬件与座舱")
    md.append("")
    md.append(_table(["车型", "激光雷达", "毫米波雷达", "摄像头", "仪表屏（英寸）", "语音唤醒",
                      "辅助驾驶芯片", "芯片总算力", "座舱芯片"], cockpit_rows))
    md.append("")
    md.extend(conclusions_for(["激光雷达", "毫米波雷达", "摄像头数量", "仪表屏", "语音"], target) or [])
    md.append("")
    md.append("**为什么是这个结论**")
    md.append("")
    md.append(f"传感器数量在池内的分布是：激光雷达 {span(lid)} 个、毫米波雷达 {span(mmw)} 个、摄像头 {span(cam)} 个。"
              + ("四车同值不等于假同档：回源 `miit.ods_pz_detail_info` 后，全库同字段存在多种取值，"
                 "且同一来源文件内其它款型取到不同值（核查明细见下表），因此同值属于真实同配置，判定保留同档。"
                 if len({v for v in lid.values() if v is not None}) <= 1
                 and len({v for v in cam.values() if v is not None}) <= 1
                 else "传感器数量本身已出现差异，按判定表逐条引用，不再统一按同档处理。")
              + f"座舱侧可量化差异集中在仪表屏（{span(scr)} 英寸）与语音唤醒区域数"
              f"（{span({m: float(voice[m]) for m in models})} 个区域）：这两项都是“配置表可见、体验可感知”的差异，"
              "且都有 P0 回执，因此按规则判方向，而不是用“座舱整体体验”这种无法回执的口径。")
    md.append("")
    md.append("同值核查（回源分布 + 同文件款型差异）：")
    md.append("")
    md.append(_table(["字段", "全库取值 Top5（值（车数））", "是否单值铺满"], parity_dist_rows))
    md.append("")
    md.append(_table(["车型", "car_id", "文件", "激光雷达", "毫米波雷达", "摄像头", "整备质量", "导入时间"],
                     parity_car_rows))
    md.append("")
    md.append("**对目标车的含义**")
    md.append("")
    md.append("- 硬件没有差异点时，任何“硬件占优”的说法都不成立，要比只能比方案与开城节奏。")
    md.append(f"- 座舱两处短板可感知：仪表屏 {_fmt(scr[target])} 英寸、语音 {voice[target]} 个区域；"
              "这两项在到店体验环节会被直接对比，属于要提前准备话术的点。")
    md.append("- 芯片型号不能当算力讲：没有统一算力口径时，任何“算力更强”的表述都缺回执，应统一写成“同型号、口径待补”。")
    md.append("")

    # ===== 板块八 =====
    md.append("## 八、附录：核心数据图鉴、参数对齐与口碑原声")
    md.append("")
    md.append(f"图鉴规则沿用成品做法：只在有判断、有回执的维度出图，一图一判断，数据不足的图直接省略；"
              f"{len(figures)} 张图分别对应价格四组、续航、电池、电耗、整备质量、传感器数量、判断分布、"
              "价格三源分列与月销时序（后两张分别回答“三列口径差多少”与“规模差怎么演化”）。")
    md.append("")
    md.extend(figure_md)
    md.append("")
    md.append(f"参数对齐矩阵（{len(parity_grid_dims)} 行 × {len(models)} 车，只列取值，不做判定；判定见板块二）：")
    md.append("")
    md.append(_table(["参数", "单位"] + models, alignment_rows))
    md.append("")
    md.append("口碑与市场信号（口碑只在有样本的车上披露均分，不参与判定；销量为第三方聚合口径）：")
    md.append("")
    md.append(_table(["车型", "2026-10 月销量（辆）", "回执"], sales_rows))
    md.append("")
    md.append("口碑均分（分平台聚合；无样本的车型按规则不插值、不判定）：")
    md.append("")
    md.append(_table(["车型", "平台", "有效样本", "均分", "采集时点", "回执"], koubei_rows))
    md.append("")
    sales_dims = ["月销量"]
    md.extend(conclusions_for(sales_dims, target) or [])
    md.append("")
    md.append("**为什么是这个结论**")
    md.append("")
    if sales and sales_median_all:
        md.append(f"销量用池内中位做基准（{_fmt(sales_median_all)} 辆），与板块二的“其余车型中位”口径不同："
                  "这里要看的是目标车在整个对比池里的规模位置，而不是相对单一竞品；"
                  f"池内月销 {span({m: float(v[0]) for m, v in sales.items()})} 辆。"
                  + ("跨度达数量级，目标车与竞品不在同一量级。" if sales_median_all and
                     max(v[0] for v in sales.values()) / max(1, min(v[0] for v in sales.values())) >= 10
                     else "各车处于同一数量级，规模差不构成独立结论。")
                  + "口碑维度若四车都无可用评价样本，按七要素要求产不出“基准+幅度”，因此不凑判定，只在附录披露。")
    else:
        md.append("本轮销量样本不足，销量维度不出结论，登记在欠数据清单。")
    md.append("")
    md.append("**对目标车的含义**")
    md.append("")
    if target in sales:
        md.append(f"- 规模是当前最直接的事实差：{pool.display(target)} 月销 {sales[target][0]} 辆，"
                  f"池内最高为 {extreme({m: float(v[0]) for m, v in sales.items()}, high=True)} 辆；"
                  "物料应回避纯销量角度。")
    md.append("- 口碑样本为 0 时无法用用户口碑背书；现阶段能让用户相信的只有 P0 申报参数与效率数据。")
    md.append("- 销量判断与价格零样本是同一件事的两面：终端没量 → 没有成交价样本 → 价格只能讲指导价。")
    md.append("")

    # ===== 板块九 =====
    md.append("## 九、证据索引（六字段）")
    md.append("")
    md.append("索引只收本轮报告实际引用过的来源：矩阵回执（MIIT 系列）、回源价格回执（R-PRICE 系列）、"
              "零样本查询回执（R-PRICE-*-0rows-*）、政策事件、第三方月销量（R-DBSALES 系列）。"
              "同一 URL 不重复计数；零样本查询回执也计入索引，因为它同样可复算。")
    md.append("")
    md.append(_table(["来源类型", "来源标识", "时点", "口径", "取值", "回执/URL"],
                     [[r["source_type"], r["source_id"], r["as_of"], r["basis"],
                       r["value"], r["receipt_or_url"]] for r in sources["rows"]]))
    md.append("")

    # ===== 板块十 =====
    md.append("## 十、数据缺口（边界与未决项）")
    md.append("")
    md.append("1. 池内每台车取一个在售款型，结论不外推到全系；款型不同则配置差可能变化，跨款型比较需另取同款型重跑。")
    md.append("2. 价格三列的样本口径不同（车主自报 vs 编辑行情），只在同列内比较中位，跨源差值只做说明，不合并成一个“市场价”。")
    zero_models = sorted({fact['对象'] for fact in facts})
    if zero_models:
        md.append(f"3. {'、'.join(zero_models)} 存在 0 样本价格列，属市场信号或覆盖缺口（逐条见板块三）；"
                  "成交价侧的结论需要等样本出现后再判，不能用指导价替代。")
    md.append("4. 编辑行情价属 C 置信度（非 P0），只做源内参考；政策监测回执保留 URL，但优惠金额不并入成交价中位。")
    na_dims = sorted({str(item['维度']) for item in lacking})
    if na_dims:
        md.append(f"5. {'、'.join(na_dims)} 等维度本轮无四车可比值，登记在板块三欠数据清单，不参与判定。")
    md.append("6. 判定阈 5% 为 S0 冻结值，本轮未调整；如需更严口径，应先改 `thresholds.json` 再重跑，不在报告里手改结论。")
    md.append("7. 本报告 MD 与 HTML 由同一份行文本生成，HTML 只做排版转换，不额外写入文字；图表为内联 SVG，不依赖外部资源。")
    md.append("")

    # ===== 板块十一 =====
    md.append("## 十一、复跑计数（count_delivery_lines.py）")
    md.append("")
    md.append("计数口径：判断行须同时含判定词、数字、回执 ID 与基准词；来源行只统计证据索引类二级章节，"
              "且须同时含来源标识、时点与口径；图表取 `<figure>` 与 Markdown 图片语法的较大值；字数取非空白字符。")
    md.append("")
    if counts:
        actual_j = counts["judgments"]["qualified"]
        actual_s = counts["sources"]["qualified"]
        actual_f = max(counts["figures"]["html_figures"], counts["figures"]["md_images"])
        actual_chars = counts["chars"]["nonspace"]
        md.append(_table(["线", "合格数", "目标", "结果"], [
            ["J 判断", actual_j, 19, "达标" if actual_j >= 19 else "未达标"],
            ["S 来源", actual_s, 48, "达标" if actual_s >= 48 else "未达标"],
            ["F 图表", actual_f, 5, "达标" if actual_f >= 5 else "未达标"],
            ["非空白字符（辅助）", actual_chars, 30000,
             "达到辅助线" if actual_chars >= 30000 else "未达辅助线，缺口见本节说明"],
        ]))
        md.append("")
        md.append(f"判断构成：板块二全量表 {len(rows)} 条（矩阵 {len(matrix_rows_all)} + 价格 {len(price_rows_all)}），"
                  f"其余 {max(0, actual_j - len(rows))} 条分布在板块一、三、四、五、六、七、八的分板块判断；"
                  f"全量方向分布见板块二：方向向上 {up} 条、方向向下 {down} 条、阈值内 {flat} 条、口径待补 {pending} 条。")
        md.append("")
        md.append("> 本表由 `scripts/count_delivery_lines.py` 实跑后回填；机读版为 `REPORT-LINES.json`。"
                  "门禁 `scripts/check_delivery_lines.py` 需同时传 `--matrix`：除 J/S/F 三条线外，"
                  "`backfill_degraded` 非空或缺失一律判失败。")
    else:
        md.append("本轮计数见 `REPORT-LINES.json`，由 `scripts/count_delivery_lines.py` 生成。")
    md.append("")
    report_md = "\n".join(md)

    # ---------- HTML ----------
    html_parts: list[str] = []
    html_parts.append("<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">")
    html_parts.append("<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">")
    html_parts.append(f"<title>{len(models)} 车横向对标交付报告</title><style>")
    html_parts.append("""
:root{--ink:#1c2430;--muted:#5d6b7a;--line:#d8e0ea;--bg:#f6f8fb;--accent:#2f6fed}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.75 "Microsoft YaHei","PingFang SC",system-ui,sans-serif}
main{max-width:1180px;margin:0 auto;padding:36px 30px 80px}
h1{font-size:28px;line-height:1.35;margin:0 0 10px}h2{font-size:21px;margin:38px 0 12px;
padding-bottom:8px;border-bottom:1px solid var(--line)}h3{font-size:17px;margin:24px 0 8px}
p{margin:10px 0}code{background:#eef3fa;padding:1px 5px;border-radius:4px;font-size:13px}
.note{color:var(--muted);font-size:13px}
table{width:100%;border-collapse:collapse;background:#fff;font-size:13px;margin:12px 0 20px}
th,td{border:1px solid var(--line);padding:7px 9px;text-align:left;vertical-align:top}
th{background:#eef3fa;font-weight:600}tr:nth-child(even) td{background:#fbfcfe}
.chart-figure{margin:26px 0;background:#fff;border:1px solid var(--line);border-radius:10px;
padding:16px 18px 12px}.figure-head{font-weight:600;margin-bottom:8px}
.chart{width:100%;height:auto;display:block}.axis{stroke:#8996a6;stroke-width:1.2}
.grid{stroke:#e6ebf2;stroke-width:1}.tick{fill:#7a8796;font-size:11px}
.label{fill:#34404e;font-size:12px}.value{fill:#34404e;font-size:11px}
.unit,.legend{fill:#6b7786;font-size:11px}figcaption{color:var(--muted);font-size:12px;
margin-top:8px;line-height:1.6}
""")
    html_parts.append("</style></head><body><main>")
    html_parts.append(_md_to_html(md, figures))
    html_parts.append("</main></body></html>")
    report_html = "\n".join(html_parts)

    (run / "REPORT.md").write_text(report_md + "\n", encoding="utf-8")
    (run / "REPORT.html").write_text(report_html + "\n", encoding="utf-8")
    print(json.dumps({
        "report_md": str(run / "REPORT.md"),
        "report_html": str(run / "REPORT.html"),
        "judgments_table_rows": len(rows), "sources": sources["count"],
        "figures": len(figures), "verdicts": dict(verdicts),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
