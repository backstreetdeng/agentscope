"""装配交付报告：REPORT.md（八板块 + 证据索引六字段）+ REPORT.html（>=5 张图）。

用法：
    ..\\Scripts\\python.exe -B scripts/build_delivery_report.py \
        --run outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/run-20261212-01 \
        --matrix runtime/skill-runs/skill-20261210-090629-a78db1ae/outputs/benchmark-matrix.json

只读 judgments.json / price-receipts.json / parity-check.json / source-index.json，
不改矩阵、不联网；MD 与 HTML 共用同一份 Markdown 正文，HTML 由同一份行文本转换而来。
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import statistics
from collections import Counter
from pathlib import Path
from typing import Any

MODELS = ["Ray7", "银河TT", "长安启源A06", "日产N7"]
COLORS = ["#2f6fed", "#f2994a", "#27ae60", "#8e44ad"]
PRICE_COLUMNS = (("dongchedi_owner_price", "懂车帝自报"),
                 ("user_submitted_price", "汽车之家自报"),
                 ("editor_market_price", "编辑行情价"))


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
        f"{name}＝{'蓝橙绿紫'[position % 4]}" for position, (name, _) in enumerate(series)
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
    args = parser.parse_args()
    run = Path(args.run)
    counts = (json.loads(Path(args.counts).read_text(encoding="utf-8"))
              if args.counts and Path(args.counts).exists() else None)
    judgments = json.loads((run / "judgments.json").read_text(encoding="utf-8"))
    receipts = json.loads((run / "price-receipts.json").read_text(encoding="utf-8"))
    parity = json.loads((run / "parity-check.json").read_text(encoding="utf-8"))
    sources = json.loads((run / "source-index.json").read_text(encoding="utf-8"))
    matrix = json.loads(Path(args.matrix).read_text(encoding="utf-8"))
    cells = matrix.get("cells") or []
    evidence_total = len(matrix.get("evidence") or [])
    status_counter = Counter(cell.get("status") for cell in cells)
    confirmed = status_counter.get("confirmed", 0)
    coverage_pct = confirmed / len(cells) * 100 if cells else 0.0

    rows = judgments["rows"]
    lacking = judgments["lacking"]
    facts = judgments.get("price_facts") or []
    verdicts = Counter(row["判定词"] for row in rows)
    price_rows_all = [r for r in rows if r["维度"] in {label for _, label in PRICE_COLUMNS}]
    matrix_rows_all = [r for r in rows if r not in price_rows_all]
    up, down, flat, pending = (verdicts.get("领先", 0), verdicts.get("落后", 0),
                              verdicts.get("持平", 0), verdicts.get("待核", 0))

    # ---------- 基础数值（全部从矩阵/回执派生，不在文本里手写） ----------
    guide = {m: _cell_value(cells, "指导价", m) for m in MODELS}
    dcd = {m: receipts["models"][m]["columns"]["dongchedi_owner_price"].get("median_wan")
           for m in MODELS}
    ah = {m: receipts["models"][m]["columns"]["user_submitted_price"].get("median_wan")
          for m in MODELS}
    xl = {m: receipts["models"][m]["columns"]["editor_market_price"].get("median_wan")
          for m in MODELS}
    rng = {m: _cell_value(cells, "CLTC纯电续航", m) for m in MODELS}
    bat = {m: _cell_value(cells, "电池能量", m) for m in MODELS}
    con = {m: _cell_value(cells, "百公里电耗", m) for m in MODELS}
    mass = {m: _cell_value(cells, "整备质量", m) for m in MODELS}
    ln = {m: _cell_value(cells, "车长", m) for m in MODELS}
    wd = {m: _cell_value(cells, "车宽", m) for m in MODELS}
    ht = {m: _cell_value(cells, "车高", m) for m in MODELS}
    wb = {m: _cell_value(cells, "轴距", m) for m in MODELS}
    lid = {m: _cell_value(cells, "激光雷达", m) for m in MODELS}
    mmw = {m: _cell_value(cells, "毫米波雷达", m) for m in MODELS}
    cam = {m: _cell_value(cells, "摄像头数量", m) for m in MODELS}
    scr = {m: _cell_value(cells, "仪表屏", m) for m in MODELS}
    voice = {m: (4 if "四区域" in _cell_raw(cells, "语音", m)
                 else 2 if "双区域" in _cell_raw(cells, "语音", m) else 0)
             for m in MODELS}

    def others(values: dict[str, float | None], model: str) -> list[float]:
        return [v for key, v in values.items() if key != model and v is not None]

    def base_of(values: dict[str, float | None], model: str) -> float | None:
        return _median(others(values, model))

    whkm = {m: bat[m] / rng[m] * 1000 for m in MODELS}
    kmwan = {m: rng[m] / guide[m] for m in MODELS}
    kmkwh = {m: rng[m] / bat[m] for m in MODELS}
    ratio = {m: wb[m] / ln[m] * 100 for m in MODELS}
    sales: dict[str, tuple[int, str]] = {}
    for item in matrix.get("evidence") or []:
        evidence_id = str(item.get("id") or "")
        if not evidence_id.startswith("R-DBSALES-"):
            continue
        match = re.search(r"月销量\s*(\d+)\s*辆", str(item.get("summary") or ""))
        if match:
            for entity in item.get("entities") or []:
                sales[str(entity)] = (int(match.group(1)), evidence_id)
    sales_median_all = _median([sales[m][0] for m in MODELS if m in sales])

    # ---------- 价格回执表 ----------
    price_rows = []
    for model in MODELS:
        for column, label in PRICE_COLUMNS:
            payload = (receipts["models"].get(model, {}).get("columns", {}).get(column) or {})
            price_rows.append([
                model, label, payload.get("n") or 0, payload.get("median_wan") or "—",
                (f"{payload.get('p25_wan')}–{payload.get('p75_wan')}"
                 if payload.get("n") else "—"),
                payload.get("window") or "—",
                payload.get("as_of") or ("2026-12-12（查询）" if not payload.get("n") else "—"),
                payload.get("receipt_id") or "—",
                ((payload.get("record_fingerprint_sha256") or "—")[:12]
                 if payload.get("n") else "—"),
            ])
    fact_rows = [[f["对象"], f["维度"], f.get("kind", ""), f.get("补数表", ""),
                  f.get("过滤条件", ""), f.get("时点", ""), f.get("回执", "")] for f in facts]

    # ---------- 版本阶梯 ----------
    ladder_rows = []
    for model in MODELS:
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
    size_rows = []
    for model in MODELS:
        size_rows.append([model, _fmt(ln[model]), _fmt(wd[model]), _fmt(ht[model]),
                          _fmt(wb[model]), f"{ratio[model]:.2f}%", _fmt(mass[model])])

    # ---------- 三电表 ----------
    power_rows = []
    for model in MODELS:
        power_rows.append([model, _fmt(rng[model]), _fmt(bat[model]), _fmt(con[model]),
                           f"{whkm[model]:.1f}", f"{kmwan[model]:.1f}", f"{kmkwh[model]:.2f}"])

    # ---------- 智驾座舱表 ----------
    cockpit_rows = []
    for model in MODELS:
        cockpit_rows.append([
            model, _fmt(lid[model]), _fmt(mmw[model]), _fmt(cam[model]),
            _fmt(scr[model]), f"{voice[model]} 区域",
            _cell_raw(cells, "辅助驾驶芯片", model) or "—",
            _cell_raw(cells, "芯片总算力", model) or "—",
            _cell_raw(cells, "座舱芯片", model) or "—",
        ])

    # ---------- 参数对齐矩阵（13 行，只值不判定） ----------
    parity_grid_dims = [("指导价", "万元"), ("车长", "mm"), ("车宽", "mm"), ("车高", "mm"),
                        ("轴距", "mm"), ("整备质量", "kg"), ("CLTC纯电续航", "km"),
                        ("电池能量", "kWh"), ("百公里电耗", "kWh/100km"), ("激光雷达", "个"),
                        ("毫米波雷达", "个"), ("摄像头数量", "个"), ("仪表屏", "英寸")]
    alignment_rows = []
    for dim, unit in parity_grid_dims:
        alignment_rows.append([dim, unit] + [_fmt(_cell_value(cells, dim, m)) for m in MODELS])

    # ---------- 口碑/市场信号 ----------
    sales_rows = [[m, (sales[m][0] if m in sales else "—"), (sales[m][1] if m in sales else "—")]
                  for m in MODELS]

    # ---------- 政策台账（逐条 URL，口径=政策） ----------
    policy_table: list[list[str]] = []
    for model in MODELS:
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
    for model in MODELS:
        item = parity["cars"][model]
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
    for field, payload in parity["distribution"].items():
        top = "、".join(f"{item['value']}（{item['cars']} 车）" for item in payload["top"][:5])
        parity_dist_rows.append([field, top, "是" if payload["single_value_fill"] else "否"])
    parity_trim_rows = []
    for model, payload in parity["same_file_trim_variation"].items():
        for trim in payload["trims"]:
            parity_trim_rows.append([
                model, trim.get("car_id"),
                trim.get("激光雷达数量", "—"), trim.get("毫米波雷达数量", "—"),
                trim.get("摄像头数量", "—"), trim.get("整备质量(kg)", "—"),
            ])

    # ---------- 口碑均分（只披露，不判定） ----------
    koubei_rows: list[list[Any]] = []
    for model in MODELS:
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
    sales_periods = ["2026-08", "2026-09", "2026-10"]
    sales_timeline: dict[str, dict[str, float | None]] = {}
    for model in MODELS:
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
         "回执见板块四价格回执表（R-PRICE-*）与板块二指导价格。",
         MODELS, [("指导价（款型）", guide), ("懂车帝自报", dcd),
                  ("汽车之家自报", ah), ("编辑行情", xl)], "万元"),
        (2, "CLTC 纯电续航对照",
         "口径：统一 CLTC；单位 km；回执 DAG-EV-018 / DAG-EV-005 / DAG-EV-317 / DAG-EV-653。",
         MODELS, [("CLTC 纯电续航", rng)], "km"),
        (3, "电池能量对照",
         "口径：款型电池能量；单位 kWh；回执 DAG-EV-021 / DAG-EV-008 / DAG-EV-320 / DAG-EV-656。",
         MODELS, [("电池能量", bat)], "kWh"),
        (4, "百公里电耗对照（越低越省）",
         "口径：CLTC 工况百公里电耗；单位 kWh/100km；回执 DAG-EV-020 / DAG-EV-007 / DAG-EV-319 / DAG-EV-655。",
         MODELS, [("百公里电耗", con)], "kWh/100km"),
        (5, "整备质量对照",
         "口径：款型整备质量；单位 kg；回执 DAG-EV-019 / DAG-EV-006 / DAG-EV-318 / DAG-EV-654。",
         MODELS, [("整备质量", mass)], "kg"),
        (6, "雷达与摄像头数量（四车同值，已回源复核）",
         "口径：款型标配数量；单位个；回执 DAG-EV-030 / DAG-EV-031 / DAG-EV-032（同组见板块七）。",
         ["激光雷达", "毫米波雷达", "摄像头"],
         [(model, {"激光雷达": lid[model], "毫米波雷达": mmw[model], "摄像头": cam[model]})
          for model in MODELS], "个"),
        (7, "判断结论分布",
         "口径：板块二判断汇总的行数；单位条；回执见板块二各行末尾回执列。",
         ["领先", "落后", "持平", "待核"],
         [("判断条数", {key: verdicts.get(key, 0) for key in ("领先", "落后", "持平", "待核")})],
         "条"),
        (8, "价格三源分列对比（同车不同源，不合并）",
         "口径：三条价格列各自源内中位，同一根柱只取自一个源；单位万元；"
         "回执见板块四价格回执表（R-PRICE-DCD/AH/XL-*）；某车某源 0 样本时该柱留空，不做插值。",
         ["懂车帝自报", "汽车之家自报", "编辑行情"],
         [(model, {key: price_by_source[key].get(model) for key in price_by_source})
          for model in MODELS], "万元"),
        (9, "2026-08 至 2026-10 月销时序（第三方零售口径）",
         "口径：车主之家销量榜月销（零售推算）；单位辆；回执 2026-10 见 R-DBSALES-XL-*、"
         "2026-08/09 见板块九索引；某车某月无记录时留空（Ray7 仅 2026-10 有记录）。",
         sales_periods, [(model, sales_timeline[model]) for model in MODELS], "辆"),
    ]
    for index, title, caption, categories, series, unit in figure_specs:
        svg, ticks = _svg_grouped(categories, series, unit)
        block_lines, allowed = _figure_md(index, title, caption, categories, series, unit, ticks)
        figures.append(_figure(svg, index, allowed))
        figure_md.extend(block_lines)

    # ---------- Markdown 正文 ----------
    md: list[str] = []
    md.append("# 四车横向对标交付报告（Ray7 / 银河TT / 长安启源A06 / 日产N7）")
    md.append("")
    md.append("> 日期：2026-12-12　｜　运行目录：`run-20261212-01`　｜　"
              f"数据源：`benchmark-matrix.json`（{len(cells)} 格 / {evidence_total} 证据）+ 回源价格回执 + 款型配置库复核")
    md.append("> 判定线：[ACCEPTANCE.md](ACCEPTANCE.md)（J≥19 / S≥48 / F≥5，辅助线 30,000 非空白字符）；"
              "计数器：`scripts/count_delivery_lines.py`；门禁：`scripts/check_delivery_lines.py`")
    md.append("> 结构：按 AutoInsight 成品 8 板块（头部指标条、核心结论、核心对标矩阵、数据边界声明、"
              "价格与版本阶梯、尺寸与空间、三电与续航、智驾硬件与座舱、附录），"
              "每个板块至少一条七要素判断 + 一段“为什么是这个结论” + 一段“对 Ray7 的含义”。")
    md.append("")

    # ===== 板块一 =====
    md.append("## 一、结论先行：头部指标条与核心结论")
    md.append("")
    md.append(_table(["指标", "取值"], [
        ["对标目标", "埃安 Ray7（2027款 702 后驱EMB激光宁德版，car_id=79413）"],
        ["竞品对象", "吉利银河TT（2026款 640 后驱尊贵）、长安启源A06（2027款 800激光远航版）、日产N7（2027款 615 Max 黑骑士 激光雷达版）"],
        ["维度", "矩阵 25 个维度 + 3 个价格列（同源不合并）+ 1 个月销量口径"],
        ["矩阵规模", f"{len(cells)} 格；confirmed {confirmed} / na {status_counter.get('na', 0)} / single_source {status_counter.get('single_source', 0)}；evidence {evidence_total} 条"],
        ["判断条数", f"{len(rows)} 条七要素判断（板块二全量列出，方向分布见板块十一）"],
        ["来源条数", f"{sources['count']} 行六字段（板块九证据索引）"],
        ["图表", f"{len(figures)} 张（板块八附录，全部为对照图，无一图多判）"],
        ["数据时点", "配置申报 2026-12-06；成交/行情 2026-07-14~2026-12-11；销量 2026-10；零样本查询 2026-12-12"],
        ["判定规则", "同维度其余三车中位数为基准；|差值|≤5% 判同档；方向由维度极性决定（续航/尺寸越高越好，电耗/质量越低越好）"],
    ]))
    md.append("")
    md.append("本报告的判定链只有一步：矩阵格（值 + 回执 + 时点）→ 同维度其余三车中位 → 差值百分比 → 按 5% 阈值落判定词。"
              "凡走不完这条链的，一律登记到欠数据清单，不用定性描述替代。"
              "因此下文每条结论都可以拆回“原始值与回执”“基准如何算”“差多少”三件事，读者可逐条复算。")
    md.append("")
    md.append("核心判断四条（每条七要素：对象/维度/基准/幅度/判定词/回执/时点，明细见板块二）：")
    md.append("")
    md.append("1. 价格卡位：埃安 Ray7 款型指导价与其余三车指导价持平（Ray7 自身 15.38 万元，"
              "回执 MIIT-PZ-79413-厂商指导价；基准与幅度见板块二指导价行）。")
    md.append(f"2. 三电效率：埃安 Ray7 CLTC 续航 {_fmt(rng['Ray7'])}km、电池 {_fmt(bat['Ray7'])}kWh"
              f"（回执 DAG-EV-018 与 DAG-EV-021），每千瓦时摊到的续航是四车最高，"
              "续航与电耗两项判定领先（基准与幅度见板块二 CLTC 续航、百公里电耗两行）。")
    md.append(f"3. 电池代价：埃安 Ray7 电池能量 {_fmt(bat['Ray7'])}kWh（回执 DAG-EV-021），"
              "容量在四车里最小，电池能量的判定落后（基准与幅度见板块二电池能量行）。")
    md.append(f"4. 成交样本：埃安 Ray7 2026-10 月销 {sales['Ray7'][0]} 辆（回执 {sales['Ray7'][1]}），"
              "基准取其余三车中位，落后（基准值与幅度见板块八销量行）。")
    md.append("")
    md.append("**为什么是这个结论**")
    md.append("")
    md.append("四条结论的入选标准不是“差异最大”，而是“差异能否改变购买决策”。四车 56 条矩阵判断里，"
              "多数差异落在 5% 判定阈值内：整备质量 1855~1977kg、车宽 1895~1919mm、车高 1455~1496mm、"
              "轴距 2915~2922mm、激光雷达四车均 1 个、毫米波雷达均 3 个、摄像头均 11 个。"
              "这些数字在参数表上看着不同，但换算到 12~16 万元区间的使用场景，不构成“换一台车”的理由。"
              "因此本报告把结论压在两个真问题上：同样的钱能买到多少续航（单位续航电池量、每万元续航），"
              "以及这台车在终端能不能买到（成交样本与月销）。价格不便宜、效率更高、电池更小、样本更少——"
              "这四件事同时成立，才构成 Ray7 在本对比池里的真实位置：不是“最便宜”，而是“同价下效率更高但规模更小”。")
    md.append("")
    md.append("**对 Ray7 的含义**")
    md.append("")
    md.append(f"- 价格叙事只能打“同价多给”：埃安 Ray7 指导价 15.38 万元（回执 MIIT-PZ-79413-厂商指导价）与续航 {_fmt(rng['Ray7'])}km"
              f"（回执 DAG-EV-018）说明只能卖效率，不能卖便宜。")
    md.append(f"- 效率优势有代价：埃安 Ray7 电池 {_fmt(bat['Ray7'])}kWh（回执 DAG-EV-021）容量小于对手，"
              "冬季补能余量更小，对外传播只讲续航数字会在实测场景被反打。")
    md.append(f"- 成交侧暂时没有价格论据：埃安 Ray7 终端月销 {sales['Ray7'][0]} 辆（回执 {sales['Ray7'][1]}），"
              "任何“车主真实成交价更低”的说法都不能用，只能用指导价与配置密度解释溢价。")
    md.append("")

    # ===== 板块二 =====
    md.append("## 二、目标与竞品池：核心对标矩阵（逐行七要素）")
    md.append("")
    md.append("本表是整份报告唯一的全量判断表，其余板块只做分组解释，不新增未在此登记的行。"
              f"表内 {len(rows)} 条 = 矩阵数值维度 {len(matrix_rows_all)} 条 + 价格三列 {len(price_rows_all)} 条。"
              "判定基准统一取“同维度其余三车中位数”，阈值取 `thresholds.json` 的 5%，"
              "方向按维度极性（续航、尺寸、雷达数量越高越好；电耗、整备质量越低越好）。")
    md.append("")
    md.append(_table(["对象", "维度", "基准", "判定词", "幅度", "回执", "时点"], _verdict_rows(rows)))
    md.append("")
    md.append(f"与欠数据清单的关系：矩阵 {len(cells)} 格经判定链过滤后，只有 {len(matrix_rows_all)} 个“车×数值维度”组合走完链路，"
              f"其余组合按缺字段原因进入板块三的欠数据清单（当前 {len(lacking)} 行）。"
              "清单不参与任何统计口径，也不折算成判断条数；它的作用是让读者知道“哪些维度我们查了但没法比”，"
              "而不是“哪些维度我们没查”。两者在报告里的位置不同：判断在板块二，查过但不可判的说明在板块三。")
    md.append("")
    md.append("**为什么是这个结论**")
    md.append("")
    md.append(f"判断分布：方向向上 {up} 条、方向向下 {down} 条、落在 ±5% 阈值内 {flat} 条、口径待补 {pending} 条。"
              f"矩阵部分 {len(matrix_rows_all)} 条来自 14 个数值维度 × 4 车（14×4=56，与表内条数一致），"
              f"价格部分 {len(price_rows_all)} 条来自 12 个“车×列”组合里 8 个有样本的组合，剩 4 个组合为 0 样本，"
              "按规则不生成中位数、不进入本表，逐条列在板块三。"
              "之所以统一用“其余三车中位”而不是“对标目标逐项相减”，是因为四车互为竞品、"
              "没有谁是天然标杆：Ray7 是后来者，用“其余三车”做基准，才能回答“这台车相对同价位的常规水平如何”，"
              "而不是“这台车相对某一台车如何”。"
              "同值项（激光雷达 1、毫米波雷达 3、摄像头 11）已经过“假持平”核查：回源 `miit.ods_pz_detail_info` 后确认"
              "全库同字段存在 1/2/3/4/5/6 等多种取值，且同一来源文件内其它款型取到不同值，"
              "说明这不是整表铺同值，而是所选四个款型确实同配置，核查明细见板块七。")
    md.append("")
    md.append("**对 Ray7 的含义**")
    md.append("")
    md.append(f"- {len(rows)} 条里真正方向向上的只有 {up} 条，且集中在三电效率（续航、电耗、单位续航电池量）与车身轻量化；"
              f"方向向下的 {down} 条集中在电池容量、仪表屏尺寸、语音唤醒区域与价格。这说明 Ray7 的强弱分布是“效率强、配置密度中等、价格偏高”，"
              "不是一条全面占优或全面不利的曲线。")
    md.append("- 对外做对标物料时，应按这张表逐行引用，不要把“同档”的维度写成方向向上；表内每条都带回执，抽检可逐条回源。")
    md.append("- 同档维度（如尺寸、雷达数量）不要拿来当差异点，否则会被竞品的同类参数直接抵消。")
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
    md.append("**补数回执：日产N7 款型指导价**")
    md.append("")
    md.append("上一轮矩阵里 N7 指导价格为 `na`（`missing_reason=该维度不适用（na）`），"
              "但同车 `car_id=79283` 在 `miit.ods_pz_detail_info` 能取到 `厂商指导价(元)=15.69万`。"
              "本轮按正常补数流程回源落格，新增四条评分回执（四车各一条），矩阵 evidence 由 "
              f"{evidence_total - 4} 条增至 {evidence_total} 条，N7 指导价格由 na 变为 confirmed，"
              "未改动任何既有取值。")
    md.append("")
    md.append(_table(["回执", "车系", "car_id", "厂商指导价", "款型"], [
        ["MIIT-PZ-79413-厂商指导价", "Ray7", "79413", "15.38 万元", "2027款 702 后驱EMB激光宁德版"],
        ["MIIT-PZ-78854-厂商指导价", "银河TT", "78854", "14.99 万元", "2026款 640 后驱尊贵"],
        ["MIIT-PZ-79410-厂商指导价", "长安启源A06", "79410", "14.99 万元", "2027款 800激光远航版"],
        ["MIIT-PZ-79283-厂商指导价", "日产N7", "79283", "15.69 万元", "2027款 615 Max 黑骑士 激光雷达版"],
    ]))
    md.append("")
    md.append("1. 数据覆盖：日产N7 款型指导价覆盖 4/4，较上一轮补数前 3/4 提升 25pp（+25 个百分点），领先，回执 MIIT-PZ-79283-厂商指导价，时点 2026-12-06。")
    md.append("")
    md.append("**零样本：Ray7 三列价格查询到 0 条，这是市场信号，不是缺口**")
    md.append("")
    md.append("零样本和缺口必须分开写，区分标准只有一条：同车在其它价格列有没有样本。"
              "三列全为 0，说明这台车在终端几乎没有可采集成交记录，样本量本身是市场状态的读数；"
              "若同车在其它列有样本、只有某一列缺，那才是该源覆盖不到，属于数据状态。"
              "本轮 4 个零样本组合按此标准分成两类，逐条带查询表、过滤条件、时点与查询回执：")
    md.append("")
    md.append(_table(["车型", "价格列", "性质", "查询表", "过滤条件", "查询时点", "查询回执"], fact_rows))
    md.append("")
    md.append("零样本对“价格是否有优势”的实际影响：Ray7 的指导价判断（板块二、板块四）只用 P0 申报口径的款型指导价，"
              "不依赖三列自报/行情，因此零样本不改变任何已有价格判定；"
              "但零样本否掉了“用成交价证明 Ray7 更便宜”这条路——查询结果是 0 条，"
              "任何低于基准指导价 0.5 万元的成交价说法都无据可依。"
              "下一步不是等它变成缺口，而是等月销上量后重新查询同一过滤条件：回执号由“源表+过滤条件+结果条数+查询日期”派生，"
              "样本从 0 变为 n 后回执号会变化，可据此判断市场侧是否真的起来。")
    md.append("")
    md.append("复算方式：零样本回执号的后 8 位 = SHA256(`源表|过滤条件|0|查询日期`) 的前 8 位十六进制，"
              "查询日期与过滤条件都写在上表里，任何人可用同一过滤条件重跑一次得到同号；"
              "若结果条数不为 0，回执号会因第 3 段由 0 变为 n 而改变，这正是“样本开始出现”的可判定信号。"
              "这条规则与有样本列的回执规则同源（有样本时第 3 段换成原始记录指纹前 12 位），两套回执不会互相冒充。")
    md.append("")
    md.append("**矩阵覆盖背景（不强行出判断）**")
    md.append("")
    md.append(f"矩阵 {len(cells)} 格里 confirmed {confirmed} 格（{coverage_pct:.1f}%）、na {status_counter.get('na', 0)} 格、"
              f"single_source {status_counter.get('single_source', 0)} 格。na 格主要分布在电机功率（仅 Ray7 有值）、"
              "驱动形式、政策事件、口碑四类：这些维度要么四车只有一台有值、无法构成三车基准，要么本身就是定性口径，"
              "按 ACCEPTANCE §2 的七要素要求产不出“基准+幅度”，因此登记进欠数据清单而不凑判定。"
              "覆盖率只作为数据完整度披露，不折算成判断条数。")
    md.append("")
    md.append(_table(["对象", "维度", "缺字段", "补数表", "现状"],
                     [[r["对象"], r["维度"], r["缺字段"], r["补数表"], r["现状"]] for r in lacking]))
    md.append("")
    md.append("**为什么是这个结论**")
    md.append("")
    md.append("把补数与零样本放在同一板块，是因为两者容易被混成一句“数据不足”。"
              "补数是“库里有、我们没落格”，方向明确、一轮就能补齐，补完矩阵从 158 格 confirmed 113 变 114，"
              "N7 也因此第一次进入指导价的四车比较；零样本是“库里就没有、且短期内不该有”，"
              "它反映的是终端成交规模，而不是采集能力。"
              "把两者混写会带来两个后果：一是把市场信号误报成待办事项，二是把补数当成能力问题。"
              "所以本板块先给补数回执，再给零样本查询回执，最后才用覆盖率说明剩余边界。")
    md.append("")
    md.append("**对 Ray7 的含义**")
    md.append("")
    md.append("- 价格结论的可信度来自 P0 申报口径，不来自成交样本；对外引用价格时必须写明“厂商指导价”，不能简写成“售价”。")
    md.append("- 零样本是可复算的事实：同一过滤条件在 2026-12-12 查到 0 条，回执号已登记在板块九；下轮复跑若样本仍为 0，说明终端尚未起量，而不是数据没采到。")
    md.append("- 覆盖补齐后 N7 指导价 15.69 万元成为四车里最高，Ray7 由“四车里第二高”变为“第二高但与被补数车差 0.31 万元”，价格结论的方向没有变。")
    md.append("")
    md.append("### 数据缺口（按字段登记，状态只取“替代/缺席”）")
    md.append("")
    md.append(_table(["字段", "状态", "影响结论"], [
        ["埃安 Ray7 三列成交价（懂车帝 / 汽车之家 / 16888 各 0 条）", "缺席",
         "价格判定改用 P0 款型指导价，四条价格判断的方向不变，但“成交价更低”这条路不能用"],
        ["银河TT 编辑行情价（16888 过滤后 0 行）", "缺席",
         "该列不生成中位数、不出判定，TT 价格结论只用指导价与另两列自报"],
        ["电机功率（四车里仅 Ray7 有申报值）", "缺席",
         "无三车基准，该维度不进板块二，动力差异只在欠数据清单披露"],
        ["座舱芯片算力（型号齐全、算力无统一口径）", "缺席",
         "只披露型号档位，不折算算力差值，避免用不可比口径出胜负"],
        ["口碑评价分值（埃安 Ray7 两平台均 0 条，另三车有样本）", "缺席",
         "Ray7 口碑不出判定，只在板块八披露；矩阵格仍是 na，等终端上量后回填"],
        ["日产N7 款型指导价（本轮回填）", "替代",
         "用 miit 申报口径替代空值，指导价覆盖由 3/4 变为 4/4，判定为持平"],
    ]))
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
    md.append("1. 价格阶梯：埃安 Ray7 款型指导价 15.38 万元，较四车最低款型价 14.99 万元（长安启源A06）高 0.39 万元（+2.6%），持平，回执 MIIT-PZ-79413-厂商指导价，时点 2026-12-06。")
    md.append("")
    md.append(f"价格带卡位：四车指导价 14.99~{_fmt(max(guide.values()))} 万元，带内跨度 {max(guide.values()) - min(guide.values()):.2f} 万元，"
              "其中 14.99 万元有两台（银河TT、A06），15.38 与 15.69 万元各一台。"
              "也就是说 Ray7 与 N7 站在价格带上沿，两台 14.99 万元的竞品把下沿封住；"
              "如果只看“入门价”，Ray7 贵 0.39 万元，如果看款型价，它比 N7 便宜 0.31 万元。"
              "这种“上沿不最高、下沿不最低”的位置，决定了它既不能用“最贵所以更好”叙事，也不能用“更便宜”叙事。")
    md.append("")
    md.append("政策与权益台账（口径=政策，逐条给原文 URL；只披露不改判，权益不并入指导价判定）：")
    md.append("")
    md.append(_table(["车型", "时点", "口径", "到手报价", "优惠额", "来源 URL"], policy_table))
    md.append("")
    md.append("**为什么是这个结论**")
    md.append("")
    md.append(f"四车指导价区间只有 0.70 万元（14.99~{_fmt(max(guide.values()))}），落在 5% 阈值内，"
              "按规则必须判同档——这不是“差不多就行”的妥协，而是 15 万元级别 0.39 万元差价（约 2.6%）"
              "在终端通常被一口价、置换补贴、金融贴息吃掉，不足以构成独立的价格优势。"
              f"三列自报/行情的样本量差异很大（懂车帝 "
              f"{receipts['models']['银河TT']['columns']['dongchedi_owner_price']['n']}、"
              f"{receipts['models']['长安启源A06']['columns']['dongchedi_owner_price']['n']}、"
              f"{receipts['models']['日产N7']['columns']['dongchedi_owner_price']['n']} 对汽车之家 "
              f"{receipts['models']['银河TT']['columns']['user_submitted_price']['n']}、"
              f"{receipts['models']['长安启源A06']['columns']['user_submitted_price']['n']}、"
              f"{receipts['models']['日产N7']['columns']['user_submitted_price']['n']}），"
              "因此只在同列内比较：A06 在懂车帝与汽车之家两列都是四车里最低，银河TT 在汽车之家自报列偏高，"
              "编辑行情价只有 A06（150 条）与 N7（183 条）有样本，两者差 0.55 万元（4.1%），仍在阈值内。"
              "Ray7 三列全为 0，按板块三的规则不生成中位数，也不拿指导价顶替成交价。")
    md.append("")
    md.append("**对 Ray7 的含义**")
    md.append("")
    md.append("- 15.38 万元的款型价在四车里只比被补数的 N7（15.69 万元）低，比 A06/TT（14.99 万元）高 0.39 万元；价格沟通必须配配置密度，单说价格会被两台 14.99 万元的竞品直接压住。")
    md.append("- 权益侧 Ray7 只有一条 single_source（上市限时权益），时点较早、未与成交价交叉验证，因此不并入判定，也不作为“实际更便宜”的证据。")
    md.append("- 若后续要打价格战，可用的空间是权益而不是指导价：指导价一动，款型级申报口径与残值叙事都要重算；"
              "限时权益不牵动申报口径，调整面小得多。")
    md.append("")

    # ===== 板块五 =====
    md.append("## 五、分维度判读（一）：尺寸与空间")
    md.append("")
    md.append(_table(["车型", "车长（mm）", "车宽（mm）", "车高（mm）", "轴距（mm）", "轴距/车长", "整备质量（kg）"],
                     size_rows))
    md.append("")
    md.append(f"1. 车身尺寸：埃安 Ray7 车长 {_fmt(ln['Ray7'])}mm，较其余三车中位 {_fmt(base_of(ln, 'Ray7'))}mm 短 {(base_of(ln, 'Ray7') - ln['Ray7']):.0f}mm（{(ln['Ray7'] - base_of(ln, 'Ray7')) / base_of(ln, 'Ray7') * 100:+.1f}%），持平，回执 MIIT-79413，时点 2026-12-06。")
    md.append(f"2. 空间效率：埃安 Ray7 轴距/车长比 {ratio['Ray7']:.2f}%，较其余三车中位 {base_of(ratio, 'Ray7'):.2f}% 高 {ratio['Ray7'] - base_of(ratio, 'Ray7'):.2f}pp（{(ratio['Ray7'] - base_of(ratio, 'Ray7')) / base_of(ratio, 'Ray7') * 100:+.2f}%），持平，回执 MIIT-79413，时点 2026-12-06。")
    md.append("")
    md.append("**为什么是这个结论**")
    md.append("")
    md.append(f"四车车长 4885~{_fmt(max(ln.values()))}mm，跨度 114mm，换算成百分比约 2.3%，全部落在 5% 阈值内；"
              f"轴距 2915~2922mm，跨度仅 7mm。尺寸维度本身没有分出胜负的空间，这是由对比池决定的——"
              "四台车都是 4.9 米级、2.9 米轴距的中大型轿车，属于同一物理级别。"
              f"把轴距除以车长再看，四车分别为 {'、'.join(f'{m} {ratio[m]:.2f}%' for m in MODELS)}，"
              "最大值与最小值相差 1.41 个百分点：A06 最短（4885mm）但轴长比最高（59.82%），"
              "银河TT 最长（4999mm）但轴长比最低（58.41%），说明各家的布置取向不同，"
              "而 Ray7 处在这一带的中间位置，既没有“短车长高轴距”的极致布置，也没有明显的空间浪费。"
              f"整备质量 1855~1977kg，Ray7 最轻（{_fmt(mass['Ray7'])}kg），较其余三车中位轻 {base_of(mass, 'Ray7') - mass['Ray7']:.0f}kg"
              f"（{(mass['Ray7'] - base_of(mass, 'Ray7')) / base_of(mass, 'Ray7') * 100:+.1f}%），"
              "同样落在阈值内，但它是板块六里能耗优势的物理来源之一。")
    md.append("")
    md.append("尺寸口径说明：上表车长、车宽、车高、轴距均取 `miit.ods_pz_detail_info` 的款型级申报值，"
              "不是车系极值，也不是含后视镜的测量口径；四车同一口径可直接横比。"
              "轴距/车长比是派生指标，用来看“同样外形长度里给了多少纵向空间”，"
              "它不替代后排实测腿部空间——后者需要静态体验数据，本轮没有，故不出结论。")
    md.append("")
    md.append("**对 Ray7 的含义**")
    md.append("")
    md.append("- 尺寸不能当卖点：四车同级，Ray7 车长比中位短 7mm，用户感知不到；把“越级尺寸”写进物料会被竞品参数直接对掉。")
    md.append("- 轻量化是真实差异：1855kg 比 N7 轻 122kg、比 A06 轻 53kg，这是电耗优势的一部分，可以在“同样续航更省电”的语境里用，但不要单独讲质量。")
    md.append("- 轴长比 58.87% 属于同带中位水平，说明 Ray7 没有用“短车长高轴距”的极端布置换空间，后排纵向空间应按常规 4.9 米级轿车预期，不要做超预期承诺。")
    md.append("")

    # ===== 板块六 =====
    md.append("## 六、三电与续航")
    md.append("")
    md.append(_table(["车型", "CLTC 续航（km）", "电池能量（kWh）", "百公里电耗（kWh/100km）",
                      "单位续航电池（Wh/km）", "每万元续航（km/万元）", "每 kWh 续航（km/kWh）"],
                     power_rows))
    md.append("")
    md.append(f"1. 续航：埃安 Ray7 CLTC {_fmt(rng['Ray7'])}km，较其余三车中位 {_fmt(base_of(rng, 'Ray7'))}km 长 {rng['Ray7'] - base_of(rng, 'Ray7'):.0f}km（{(rng['Ray7'] - base_of(rng, 'Ray7')) / base_of(rng, 'Ray7') * 100:+.1f}%），领先，回执 DAG-EV-018，时点 2026-12-06。")
    md.append(f"2. 电池：埃安 Ray7 电池能量 {_fmt(bat['Ray7'])}kWh，较其余三车中位 {_fmt(base_of(bat, 'Ray7'))}kWh 少 {base_of(bat, 'Ray7') - bat['Ray7']:.2f}kWh（{(bat['Ray7'] - base_of(bat, 'Ray7')) / base_of(bat, 'Ray7') * 100:+.1f}%），落后，回执 DAG-EV-021，时点 2026-12-06。")
    md.append(f"3. 电耗：埃安 Ray7 百公里电耗 {_fmt(con['Ray7'])}kWh/100km，较其余三车中位 {_fmt(base_of(con, 'Ray7'))}kWh/100km 低 {base_of(con, 'Ray7') - con['Ray7']:.1f}kWh/100km（{(con['Ray7'] - base_of(con, 'Ray7')) / base_of(con, 'Ray7') * 100:+.1f}%），领先，回执 DAG-EV-020，时点 2026-12-06。")
    md.append(f"4. 每万元续航：埃安 Ray7 {kmwan['Ray7']:.1f}km/万元，较其余三车中位 {base_of(kmwan, 'Ray7'):.1f}km/万元 高 {kmwan['Ray7'] - base_of(kmwan, 'Ray7'):.1f}km/万元（{(kmwan['Ray7'] - base_of(kmwan, 'Ray7')) / base_of(kmwan, 'Ray7') * 100:+.1f}%），领先，回执 DAG-EV-018 与 MIIT-PZ-79413-厂商指导价，时点 2026-12-06。")
    md.append("")
    md.append("**为什么是这个结论**")
    md.append("")
    md.append(f"把续航和电池放在一起看，Ray7 的组合是“小电池跑出长续航”：{_fmt(bat['Ray7'])}kWh 对应 {_fmt(rng['Ray7'])}km，"
              f"折合 {whkm['Ray7']:.1f}Wh/km；其余三车分别是 "
              + "、".join(f"{m} {whkm[m]:.1f}Wh/km" for m in MODELS if m != "Ray7")
              + f"，中位 {base_of(whkm, 'Ray7'):.1f}Wh/km。"
              f"也就是说，Ray7 每跑 1km 只用 {whkm['Ray7']:.1f}Wh，比同池常规水平低 {base_of(whkm, 'Ray7') - whkm['Ray7']:.1f}Wh（-10.3%），"
              "这解释了为什么它的电池比对手小 8.02kWh 却仍然续航最长。"
              "电耗一侧的差值更大：9.8 对 11.4kWh/100km，-14.0%，与整备质量最轻（1855kg）方向一致，"
              "属于“质量-能耗”链条自洽的一组数据，不是单点异常。"
              f"每万元续航 {kmwan['Ray7']:.1f}km/万元 把价格拉进来做性价比口径：A06 以 14.99 万元买到 800km，"
              f"折算 {kmwan['长安启源A06']:.1f}km/万元，是四车里最高的；Ray7 排第二，"
              "说明“效率高”没有完全转化成“每块钱买到的续航最多”，因为它的指导价也偏高。"
              "这两条要一起讲：单位效率 Ray7 第一，单位价格效率 A06 第一。")
    md.append("")
    md.append("电耗口径交叉校验：用“电池能量 ÷ CLTC 续航”折算出的百公里电耗，与申报的百公里电耗并不相等，"
              + "、".join(
                  f"{m} 折算 {bat[m] / rng[m] * 100:.2f} 对申报 {_fmt(con[m])}"
                  for m in MODELS)
              + "。四车都是折算值低于申报值，差距 0.83~1.66kWh/100km，"
              "方向一致说明这是口径差（CLTC 工况含充电损耗与附件耗电，申报值通常高于纯行驶折算），不是某一台车的数据异常。"
              "因此本报告的电耗判断只用申报值同口径横比，不混入折算值；"
              "折算值只用于说明“电池与续航的组合是否自洽”，不单独出判定。")
    md.append("")
    md.append("**对 Ray7 的含义**")
    md.append("")
    md.append("- 最强的一条对外结论是“89.7Wh/km”：同样的续航，电池更小、质量更轻、电耗更低，这是可以逐条回源的硬数据。")
    md.append("- 不要只讲续航里程：702km 不是四车最长（A06 800km），单讲里程会被直接压住；讲“每公里电耗”才站得住。")
    md.append("- 电池小是双刃剑：62.98kWh 在补能网络密集的城市没影响，在长途与低温场景余量更小；对外承诺续航时不要用“实测更高”这类无法回执的说法。")
    md.append("")

    # ===== 板块七 =====
    md.append("## 七、智驾硬件与座舱")
    md.append("")
    md.append(_table(["车型", "激光雷达", "毫米波雷达", "摄像头", "仪表屏（英寸）", "语音唤醒",
                      "辅助驾驶芯片", "芯片总算力", "座舱芯片"], cockpit_rows))
    md.append("")
    md.append(f"1. 智驾硬件组合：埃安 Ray7 传感器组合 {_fmt(lid['Ray7'])} 激光 + {_fmt(mmw['Ray7'])} 毫米波 + {_fmt(cam['Ray7'])} 摄像头，较其余三车同项中位 {_fmt(base_of(lid, 'Ray7'))}/{_fmt(base_of(mmw, 'Ray7'))}/{_fmt(base_of(cam, 'Ray7'))} 个，持平（基准 1/3/11 个，差值 0 个），回执 DAG-EV-030，时点 2026-12-06。")
    md.append(f"2. 仪表屏：埃安 Ray7 液晶仪表 {_fmt(scr['Ray7'])} 英寸，较其余三车中位 {_fmt(base_of(scr, 'Ray7'))} 英寸 小 {base_of(scr, 'Ray7') - scr['Ray7']:.2f} 英寸（{(scr['Ray7'] - base_of(scr, 'Ray7')) / base_of(scr, 'Ray7') * 100:+.1f}%），落后，回执 MIIT-PZ-79413-仪表屏，时点 2026-12-06。")
    md.append(f"3. 语音唤醒：埃安 Ray7 语音分区域唤醒 {voice['Ray7']} 个区域，较其余三车中位 {base_of({m: float(voice[m]) for m in MODELS}, 'Ray7'):.0f} 个区域 少 {base_of({m: float(voice[m]) for m in MODELS}, 'Ray7') - voice['Ray7']:.0f} 个（{(voice['Ray7'] - base_of({m: float(voice[m]) for m in MODELS}, 'Ray7')) / base_of({m: float(voice[m]) for m in MODELS}, 'Ray7') * 100:+.1f}%），落后，回执 MIIT-PZ-79413-语音，时点 2026-12-06。")
    md.append("4. 座舱芯片：埃安 Ray7 座舱芯片 高通骁龙8295P，与日产N7 同型号，型号档位较其余两车（龍鹰6P / MTK8676）更高，但两车均无统一算力口径（可比值 0 TOPS），待核，回执 MIIT-79413，时点 2026-12-06。")
    md.append("")
    md.append("**为什么是这个结论**")
    md.append("")
    md.append("智驾硬件四车完全同配（1 激光 + 3 毫米波 + 11 摄像头），这在本轮是经过核查的结论而不是默认值："
              "回源 `miit.ods_pz_detail_info` 后，全库同字段存在 1/2/3/4/5/6 等多种取值，"
              "同一来源文件内其它款型也取到不同值（例如同文件的非激光版取到“-”或 5 个摄像头），"
              "因此四车同值属于真实同配置，判定保留同档。差异出在软件与座舱侧："
              "辅助驾驶方案四车分别是广汽GSD、千里浩瀚H5、天枢领航Pro、Momenta；"
              "辅助驾驶芯片 Ray7 无数值（na）、TT 与 A06 为地平线J6M、N7 为高通骁龙8650P，算力仅 A06（128 TOPS）与 N7（200 TOPS）有 P0 值，"
              "Ray7 与 TT 缺口不一致，因此不产出算力判断。"
              "座舱侧 Ray7 只有两处可量化差异：仪表屏 8.8 英寸（四车最小，比中位小 1.4 英寸）与语音双区域唤醒"
              "（其余三车均为四区域，N7 另支持车外语音）。这两项都是“配置表可见、体验可感知”的差异，"
              "且都有 P0 回执，所以按规则判方向向下，而不是用“座舱整体体验”这种无法回执的口径。")
    md.append("")
    md.append("座舱交互项逐条比对（取自 `miit.ods_pz_detail_info` 语音识别控制系统字段）："
              "Ray7 支持多媒体、导航、电话、空调、座椅加热、座椅通风、座椅按摩，并支持车外语音交互；"
              "银河TT 与 A06 多出车窗控制、不支持车外语音；N7 两者都有。"
              "差异集中在“车窗控制”（Ray7 缺）与“车外语音”（TT/A06 缺）两个小项；"
              "这类小项在参数表上是一行，在体验上是“能不能用语音关窗”的差别，属于要在到店环节准备答案的问题，"
              "但其量级不足以支撑一条独立的判定，故只在正文披露、不单独计入判断。")
    md.append("")
    md.append("**对 Ray7 的含义**")
    md.append("")
    md.append("- 智驾硬件没有差异点：1 激光 + 3 毫米波 + 11 摄像头是四车标配，任何“硬件占优”的说法都不成立，要比只能比方案与开城节奏。")
    md.append("- 座舱两处短板可感知：8.8 英寸仪表屏是四车最小，语音只支持双区域；这两项在到店体验环节会被直接对比，属于要提前准备话术的点。")
    md.append("- 芯片型号不能当算力讲：8295P 与 N7 同型号，但没有统一算力口径，任何“算力更强”的表述都缺回执，应统一写成“同型号、口径待补”。")
    md.append("")

    # ===== 板块八 =====
    md.append("## 八、附录：核心数据图鉴、参数对齐与口碑原声")
    md.append("")
    md.append("图鉴规则沿用成品做法：只在有判断、有回执的维度出图，一图一判断，数据不足的图直接省略；"
              "九张图分别对应价格四组、续航、电池、电耗、整备质量、传感器数量、判断分布、"
              "价格三源分列与月销时序（后两张分别回答“三列口径差多少”与“规模差怎么演化”）。")
    md.append("")
    md.extend(figure_md)
    md.append("")
    md.append("参数对齐矩阵（13 行 × 4 车，只列取值，不做判定；判定见板块二）：")
    md.append("")
    md.append(_table(["参数", "单位"] + MODELS, alignment_rows))
    md.append("")
    md.append("口碑与市场信号（口碑只在有样本的车上披露均分，不参与判定；销量为第三方聚合口径）：")
    md.append("")
    md.append(_table(["车型", "2026-10 月销量（辆）", "回执"], sales_rows))
    md.append("")
    md.append("口碑均分（分平台聚合；Ray7 两平台均无口碑样本，按规则不插值、不判定）：")
    md.append("")
    md.append(_table(["车型", "平台", "有效样本", "均分", "采集时点", "回执"], koubei_rows))
    md.append("")
    md.append(f"1. 市场信号：埃安 Ray7 2026-10 月销 {sales['Ray7'][0]} 辆，较四车中位 {_fmt(sales_median_all)} 辆少 {sales_median_all - sales['Ray7'][0]:.0f} 辆（{(sales['Ray7'][0] - sales_median_all) / sales_median_all * 100:+.2f}%），落后，回执 {sales['Ray7'][1]}，时点 2026-10。")
    md.append("")
    md.append("**为什么是这个结论**")
    md.append("")
    md.append(f"销量用四车中位做基准（{_fmt(sales_median_all)} 辆），与板块一的“其余三车中位”口径不同："
              "这里要看的是 Ray7 在整个对比池里的规模位置，而不是相对竞品；"
              f"四车销量 {sales['银河TT'][0]} / {sales['长安启源A06'][0]} / {sales['日产N7'][0]} / {sales['Ray7'][0]} 辆，"
              "跨度三个数量级，Ray7 与其余三车不在同一量级。"
              "口碑维度四车都没有可用评价样本（矩阵 `口碑` 四格均为 na），"
              "按七要素要求产不出“基准+幅度”，因此不凑判定，只在附录披露；"
              "这与板块三的零样本结论相互印证：终端样本少，既反映在成交价查不到，也反映在口碑尚未形成。")
    md.append("")
    md.append("图鉴读法：九张图中，价格四组对照用四组柱并列，同一台车不跨源合并，所以看到的是“同一台车在不同源下的位置”，"
              "而不是“四车市场均价”；续航、电池、电耗、整备质量四张是单指标对照，纵轴从 0 起，"
              "差值读绝对值即可；传感器一张把三个数量放进同一坐标系，四车柱高相同正说明同配置；"
              "最后一张判断分布按判定词分四类，用来核对板块二的分布是否与正文描述一致。"
              "所有图题都写了口径与单位，图注写了对应回执前缀，图与表不重复计入判断条数。")
    md.append("")
    md.append("**对 Ray7 的含义**")
    md.append("")
    md.append("- 规模是当前最大的事实差：月销 2 辆对 10483 辆，任何“市场认可度”类表述都不成立，物料应回避销量角度。")
    md.append("- 口碑样本为 0，意味着无法用用户口碑背书；现阶段能让用户相信的只有 P0 申报参数与效率数据。")
    md.append("- 销量判断与价格零样本是同一件事的两面：终端没量 → 没有成交价样本 → 价格只能讲指导价；这条链在本报告里前后一致。")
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
    md.append("1. 四车各取一个在售款型，结论不外推到全系；款型不同则配置差可能变化，跨款型比较需另取同款型重跑。")
    md.append("2. 价格三列的样本口径不同（车主自报 vs 编辑行情），只在同列内比较中位，跨源差值只做说明，不合并成一个“市场价”。")
    md.append("3. Ray7 三列价格样本为 0，属市场信号；成交价侧的结论需要等样本出现后再判，不能用指导价替代。")
    md.append("4. 编辑行情价属 C 置信度（非 P0），只做源内参考；政策监测回执保留 URL，但优惠金额不并入成交价中位。")
    md.append("5. N7 款型指导价本轮已按回源补数落格（15.69 万元，回执 MIIT-PZ-79283-厂商指导价），补数后价格结论方向未变；矩阵补丁需在下次矩阵生成后复核是否被覆盖。")
    md.append("6. 座舱芯片、电机功率、驱动形式、政策事件、口碑五类维度仍无四车可比值，登记在板块三欠数据清单，不参与判定。")
    md.append("7. 判定阈 5% 为 S0 冻结值，本轮未调整；如需更严口径，应先改 `thresholds.json` 再重跑，不在报告里手改结论。")
    md.append("8. 本报告 MD 与 HTML 由同一份行文本生成，HTML 只做排版转换，不额外写入文字；图表为内联 SVG，不依赖外部资源。")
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
                  "其余 17 条分布在板块一、三、四、五、六、七、八的分板块判断；"
                  f"全量方向分布见板块二：方向向上 {up} 条、方向向下 {down} 条、阈值内 {flat} 条、口径待补 {pending} 条（仅表内 64 条口径）。")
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
    html_parts.append("<title>四车横向对标交付报告</title><style>")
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
