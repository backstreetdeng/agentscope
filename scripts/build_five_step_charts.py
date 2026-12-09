"""MKT-002 STEP5 图片级图表 + deck 生成（离线，只读）。

数据来源：STEP1 全集枚举（价格台账+工信部参数）与 STEP2 逐车 12 月销量（上险零售）。
输出：charts/*.png（价格带分布、逐车销量 Top10、空位矩阵）与 deck/index.html。
不调用 7860、不写业务库、不改门禁。
"""
from __future__ import annotations

import html
import json
import shutil
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import BoundaryNorm, ListedColormap
from matplotlib.patches import Patch

from utils.research_factsheet import enumerate_universe, sales_12m

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs" / "MKT-002" / "20261207-five-step"
CHARTS = OUT / "charts"
DECK = OUT / "deck"
DECK_CHARTS = DECK / "charts"

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Arial Unicode MS", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

SOURCE_PRICE = "来源：价格权益台账 + 工信部公告（P0/P1）｜时点：价格台账最新日期 / 2026-12"
SOURCE_SALES = "来源：上险零售 public.new_car_monthly_sales_detail（P0）｜时点：2025-06~2026-05（截至 2026-05）"
SOURCE_MATRIX = "来源：价格×尺寸×座位×动力矩阵（STEP1/STEP2）｜时点：2026-05｜口径：同格有非方盒子需求但无方盒子在售=空位"

SIZE_ORDER = {"紧凑(<4700)": 0, "中型(4700-4900)": 1, "中大型(>=4900)": 2}
PRICE_COLS = ["20-22.5万", "22.5-25万"]


def _footer(fig: plt.Figure, text: str) -> None:
    fig.text(0.01, 0.01, text, fontsize=8.5, color="#475569", ha="left", va="bottom")


def chart_price_band(universe: dict[str, Any]) -> Path:
    auto = [row for row in universe.get("series") or [] if row.get("boxy_flag") == "AUTO_BOXY"]
    inband = [row for row in auto if str(row.get("price_subband")) in PRICE_COLS]
    counts: dict[str, int] = {}
    for row in inband:
        band = str(row.get("price_subband") or "价格未知")
        counts[band] = counts.get(band, 0) + 1
    total = sum(counts.values()) or 1
    bands = sorted(counts)
    values = [counts[b] for b in bands]
    fig, ax = plt.subplots(figsize=(10, 5.4), dpi=160)
    bars = ax.bar(bands, values, color=["#1d4ed8", "#3b82f6"][: len(bands)], width=0.45)
    for bar, value in zip(bars, values):
        ax.text(bar.get_x() + bar.get_width() / 2, value + 0.12, f"{value} 款（{value / total:.0%}）",
                ha="center", va="bottom", fontsize=11, fontweight="bold")
    ax.set_ylim(0, max(values) * 1.35 if values else 1)
    ax.set_ylabel("方盒子车系数（AUTO_BOXY，20–25 万内）", fontsize=11)
    ax.set_title("图1  20–25 万内方盒子价格带分布", fontsize=15, fontweight="bold", pad=14)
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="y", alpha=0.25)
    excluded = len(auto) - len(inband)
    fig.text(0.01, 0.94, f"20–25 万内 {len(inband)} 个 AUTO_BOXY；另有 {excluded} 个价格未知/低于 20 万未计入",
             fontsize=9, color="#475569")
    _footer(fig, SOURCE_PRICE)
    fig.tight_layout(rect=(0, 0.05, 1, 0.93))
    path = CHARTS / "fig1_price_band.png"
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    return path


def chart_sales(sales: dict[str, Any], universe: dict[str, Any]) -> Path:
    auto_names = {str(row.get("series") or "") for row in universe.get("series") or []
                  if row.get("boxy_flag") == "AUTO_BOXY"}
    rows = [row for row in (sales.get("series") or []) if str(row.get("series")) in auto_names]
    rows = sorted(rows, key=lambda r: r.get("total", 0), reverse=True)[:10]
    names = [str(r.get("series")) for r in rows][::-1]
    values = [int(r.get("total") or 0) for r in rows][::-1]
    fig, ax = plt.subplots(figsize=(10, 6.2), dpi=160)
    bars = ax.barh(names, values, color="#15803d", height=0.62)
    for bar, value in zip(bars, values):
        ax.text(value + max(values) * 0.008, bar.get_y() + bar.get_height() / 2, f"{value:,}",
                va="center", fontsize=10, fontweight="bold")
    ax.set_xlim(0, max(values) * 1.16 if values else 1)
    ax.set_xlabel("近 12 个月上险销量（辆）", fontsize=11)
    ax.set_title("图2  方盒子车系（AUTO_BOXY）近 12 个月销量 Top10", fontsize=15, fontweight="bold", pad=14)
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="x", alpha=0.25)
    _footer(fig, SOURCE_SALES)
    fig.tight_layout(rect=(0, 0.05, 1, 1))
    path = CHARTS / "fig2_sales_top10.png"
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    return path


def chart_gap_matrix(universe: dict[str, Any]) -> Path:
    matrix = universe.get("matrix") or {}
    occupied = list(matrix.get("occupied") or [])
    empty = list(matrix.get("empty_validated") or [])
    sizes = sorted({str(item.get("size") or "未知") for item in occupied + empty},
                   key=lambda s: (SIZE_ORDER.get(s, 99), s))
    occ = {}
    for item in occupied:
        key = (str(item.get("price")), str(item.get("size")))
        occ[key] = occ.get(key, 0) + 1
    emp: dict[tuple[str, str], int] = {}
    for item in empty:
        key = (str(item.get("price")), str(item.get("size")))
        emp[key] = emp.get(key, 0) + 1
    codes = []
    texts = []
    for size in sizes:
        row_codes, row_texts = [], []
        for price in PRICE_COLS:
            o, e = occ.get((price, size), 0), emp.get((price, size), 0)
            code = 3 if (e and not o) else (2 if (e and o) else (1 if o else 0))
            row_codes.append(code)
            row_texts.append(f"占{o}｜空{e}")
        codes.append(row_codes)
        texts.append(row_texts)
    cmap = ListedColormap(["#ffffff", "#e2e8f0", "#fde68a", "#bbf7d0"])
    norm = BoundaryNorm([-0.5, 0.5, 1.5, 2.5, 3.5], cmap.N)
    fig, ax = plt.subplots(figsize=(9.2, 5.8), dpi=160)
    ax.imshow(codes, cmap=cmap, norm=norm, aspect="auto")
    ax.set_xticks(range(len(PRICE_COLS)), PRICE_COLS, fontsize=11)
    ax.set_yticks(range(len(sizes)), sizes, fontsize=11)
    ax.set_xlabel("价格子段", fontsize=11)
    ax.set_ylabel("尺寸段", fontsize=11)
    ax.set_title("图3  空位矩阵：已占 vs 有需求验证的空位", fontsize=15, fontweight="bold", pad=14)
    for r, row in enumerate(texts):
        for c, text in enumerate(row):
            ax.text(c, r, text, ha="center", va="center", fontsize=12, fontweight="bold", color="#0f172a")
    ax.set_xticks([x - 0.5 for x in range(1, len(PRICE_COLS))], minor=True)
    ax.set_yticks([y - 0.5 for y in range(1, len(sizes))], minor=True)
    ax.grid(which="minor", color="#94a3b8", linewidth=0.8)
    ax.tick_params(which="minor", length=0)
    legend = [Patch(facecolor="#bbf7d0", label="空位（空>0, 占=0）"),
              Patch(facecolor="#fde68a", label="混合（空>0, 占>0）"),
              Patch(facecolor="#e2e8f0", label="已占（占>0, 空=0）")]
    ax.legend(handles=legend, loc="upper center", bbox_to_anchor=(0.5, -0.16), ncol=3, frameon=False, fontsize=9)
    _footer(fig, SOURCE_MATRIX)
    fig.tight_layout(rect=(0, 0.08, 1, 1))
    path = CHARTS / "fig3_gap_matrix.png"
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    return path


def build_deck(charts: dict[str, Path], hypotheses: list[dict[str, Any]],
               steps: list[dict[str, Any]], stats: dict[str, Any]) -> Path:
    def esc(value: Any) -> str:
        return html.escape(str(value or ""), quote=True)

    def slide(page: int, kicker: str, title: str, body: str) -> str:
        return (f'<section class="slide" id="s{page}" data-page="{page}">'
                f'<div class="kicker">{esc(kicker)}</div><h2>{esc(title)}</h2>{body}'
                f'<div class="pno">{page:02d}</div></section>')

    def figure(name: str, caption: str) -> str:
        return (f'<figure><img src="charts/{esc(name)}" alt="{esc(caption)}">'
                f'<figcaption>{esc(caption)}</figcaption></figure>')

    hrows = "".join(
        f"<tr><td><b>{esc(h.get('id'))}</b></td><td>{esc(h.get('hypothesis'))}</td>"
        f"<td class=\"{'refuted' if h.get('conclusion') == '推翻' else ''}\"><b>{esc(h.get('conclusion'))}</b></td>"
        f"<td>{esc(h.get('basis'))}</td><td>{esc(h.get('confidence'))}</td></tr>"
        for h in hypotheses)
    srows = "".join(
        f"<tr><td>{esc(s.get('step'))}</td><td>{esc(s.get('name'))}</td>"
        f"<td>{esc('、'.join(s.get('sources') or []))}</td>"
        f"<td>{esc(json.dumps(s.get('hits'), ensure_ascii=False) if isinstance(s.get('hits'), dict) else s.get('hits'))}</td>"
        f"<td>{esc(json.dumps(s.get('status'), ensure_ascii=False) if isinstance(s.get('status'), dict) else s.get('status'))}</td></tr>"
        for s in steps)
    slides = [
        ('<section class="slide cover" data-page="1"><div class="mark">MKT-002 · FIVE-STEP EVIDENCE DECK</div>'
         '<h1>20–25 万方盒子：<br>还剩几个空位</h1>'
         '<p class="sub">先圈样本、再逐车取数：全集枚举 → 逐车销量 → 竞争格局 → 假设验证 → 成稿</p>'
         '<div class="meta"><div><label>品类口径</label><b>方盒子 SUV</b></div>'
         '<div><label>价格带</label><b>20–25 万</b></div>'
         '<div><label>销量时点</label><b>2025-06 ~ 2026-05</b></div>'
         '<div><label>缺口</label><b>30 个销量车型名未匹配</b></div></div>'
         '<p class="note">证据层级：STEP1/STEP2 为 P0（价格台账/工信部/上险零售）；KB/Web 仅作背景，不替代核心依据。</p>'
         '<div class="pno">01</div></section>'),
        slide(2, "STEP 1 · UNIVERSE", "价格带分布：先圈出 20–25 万方盒子全集",
              figure(charts["fig1"].name, "图1｜来源：价格权益台账 + 工信部公告（P0/P1）｜时点：价格台账最新日期 / 2026-12")),
        slide(3, "STEP 2 · SALES", "逐车销量：Top10 决定谁在真正占位",
              figure(charts["fig2"].name, "图2｜来源：上险零售 public.new_car_monthly_sales_detail（P0）｜时点：2025-06~2026-05")),
        slide(4, "STEP 4 · GAP MATRIX", "空位矩阵：9 个已占、11 个有需求验证的空位",
              figure(charts["fig3"].name, "图3｜来源：价格×尺寸×座位×动力矩阵（STEP1/STEP2）｜时点：2026-05")),
        slide(5, "STEP 4 · HYPOTHESES", "假设验证：H1–H5，明确哪条被推翻",
              f'<div class="table"><table><thead><tr><th>编号</th><th>假设</th><th>结论</th><th>依据</th><th>置信度</th></tr></thead><tbody>{hrows}</tbody></table></div>'),
        slide(6, "STEP 1–5 · LEDGER", "五步事件与命中：每步来源、命中数、状态",
              f'<div class="table"><table><thead><tr><th>步</th><th>名称</th><th>来源</th><th>命中</th><th>状态</th></tr></thead><tbody>{srows}</tbody></table></div>'
              f'<p class="note">KB 命中 {esc(stats.get("kb"))} 条、联网 {esc(stats.get("web"))} 条；KB top 为车展/趋势指南，仅作背景，不进入 H1–H5 的核心依据。</p>'
              f'<p class="note">缺口：{esc(stats.get("gap"))}</p>'),
    ]
    body = "".join(slides)
    html_text = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>20–25 万方盒子：五步取证 Deck</title>
<style>
:root{{--ink:#0f172a;--muted:#475569;--line:#e2e8f0;--paper:#f8fafc;--blue:#1d4ed8}}
*{{box-sizing:border-box}} html,body{{margin:0;background:var(--paper);color:var(--ink);
font-family:"Segoe UI","Microsoft YaHei","PingFang SC",sans-serif}} body{{scroll-snap-type:y mandatory}}
.slide{{min-height:100vh;padding:56px 72px 90px;scroll-snap-align:start;background:#fff;
border-bottom:1px solid var(--line);position:relative;display:flex;flex-direction:column;justify-content:center}}
.kicker{{font-size:12px;letter-spacing:.22em;color:var(--blue);font-weight:800;margin-bottom:14px}}
.kicker:before{{content:'';display:inline-block;width:16px;height:3px;background:var(--blue);margin-right:10px;vertical-align:3px}}
h1{{font-size:54px;line-height:1.16;margin:0 0 16px}} h2{{font-size:34px;line-height:1.25;margin:0 0 20px}}
.sub{{font-size:18px;color:var(--muted);max-width:900px;line-height:1.7}}
.cover{{justify-content:flex-end;padding-bottom:120px}}
.mark{{font-size:12px;letter-spacing:.26em;color:var(--blue);font-weight:800;margin-bottom:20px}}
.meta{{display:flex;gap:42px;flex-wrap:wrap;border-top:2px solid var(--line);margin-top:36px;padding-top:22px}}
.meta label{{display:block;font-size:10px;letter-spacing:.14em;color:var(--muted);font-weight:700;margin-bottom:5px}}
.meta b{{font-size:15px}} .note{{font-size:12px;color:var(--muted);line-height:1.7;max-width:1100px}}
figure{{margin:8px 0 0;max-width:1180px}} figure img{{width:100%;height:auto;border:1px solid var(--line);border-radius:10px;background:#fff}}
figcaption{{font-size:11px;color:var(--muted);margin-top:8px}}
.table{{max-width:1180px;overflow:auto;border:1px solid var(--line);border-radius:10px}}
table{{width:100%;border-collapse:collapse;font-size:13px;background:#fff}}
th,td{{padding:9px 11px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}}
th{{background:#eef2f7;font-weight:800}} tr:last-child td{{border-bottom:0}}
.refuted{{color:#b91c1c}} .pno{{position:absolute;right:64px;bottom:30px;font:800 12px Consolas,monospace;color:#94a3b8}}
@media print{{body{{scroll-snap-type:none}} .slide{{min-height:auto;height:100vh;page-break-after:always}}}}
</style></head><body>{body}</body></html>"""
    DECK.mkdir(parents=True, exist_ok=True)
    path = DECK / "index.html"
    path.write_text(html_text, encoding="utf-8")
    return path


def main() -> None:
    CHARTS.mkdir(parents=True, exist_ok=True)
    DECK_CHARTS.mkdir(parents=True, exist_ok=True)
    universe = enumerate_universe(20.0, 25.0, out_dir=ROOT / "temp" / "20261207-deepresearch" / "step_charts")
    names = [str(row.get("series") or "") for row in universe.get("series") or []]
    sales = sales_12m(names)
    charts = {
        "fig1": chart_price_band(universe),
        "fig2": chart_sales(sales, universe),
        "fig3": chart_gap_matrix(universe),
    }
    for path in charts.values():
        shutil.copy2(path, DECK_CHARTS / path.name)
    hypotheses = json.loads((OUT / "hypotheses.json").read_text(encoding="utf-8"))
    steps = json.loads((OUT / "steps.json").read_text(encoding="utf-8"))
    step3 = next((s for s in steps if s.get("step") == 3), {})
    deck = build_deck(
        charts, hypotheses, steps,
        {"kb": (step3.get("hits") or {}).get("kb", 0), "web": (step3.get("hits") or {}).get("web", 0),
         "gap": f"{len(sales.get('unmatched_models') or [])} 个销量车型名未匹配到 STEP1 车系"},
    )
    print("CHART1", charts["fig1"].resolve())
    print("CHART2", charts["fig2"].resolve())
    print("CHART3", charts["fig3"].resolve())
    print("DECK", deck.resolve(), "SLIDES", 6)
    print("UNIVERSE", len(names), "SALES", len(sales.get("series") or []))


if __name__ == "__main__":
    main()
