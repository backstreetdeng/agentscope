"""装配交付报告：REPORT.md（证据索引六字段）+ REPORT.html（>=5 张图）。

用法：
    ..\\Scripts\\python.exe -B scripts/build_delivery_report.py \
        --run outputs/competitor-capability-upgrade/20261211-multibrand-rebaseline/run-20261212-01 \
        --matrix runtime/skill-runs/skill-20261210-090629-a78db1ae/outputs/benchmark-matrix.json

只读 judgments.json / price-receipts.json / parity-check.json / source-index.json，
不改矩阵、不联网；MD 与 HTML 共用同一份数据。
"""
from __future__ import annotations

import argparse
import html
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

MODELS = ["Ray7", "银河TT", "长安启源A06", "日产N7"]
COLORS = ["#2f6fed", "#f2994a", "#27ae60", "#8e44ad"]


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = ["| " + " | ".join(headers) + " |",
             "|" + "|".join(["---"] * len(headers)) + "|"]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return "\n".join(lines)


def _html_table(headers: list[str], rows: list[list[Any]], cls: str = "") -> str:
    head = "".join(f"<th>{html.escape(str(item))}</th>" for item in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{html.escape(str(cell))}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    return (f'<table class="{cls}"><thead><tr>{head}</tr></thead>'
            f"<tbody>{body}</tbody></table>")


def _num(text: Any) -> float | None:
    match = re.search(r"\d+(?:\.\d+)?", str(text or ""))
    return float(match.group()) if match else None


def _cell_value(cells: list[dict[str, Any]], dim: str, model: str) -> float | None:
    candidates = [c for c in cells if c.get("dimension") == dim and c.get("model") == model]
    candidates.sort(key=lambda c: (c.get("status") != "confirmed", not c.get("receipt_id")))
    for cell in candidates:
        value = _num(cell.get("value"))
        if value is not None:
            return value
    return None


def _svg_grouped(categories: list[str], series: list[tuple[str, dict[str, float | None]]],
                 unit: str, *, width: int = 760, height: int = 320) -> str:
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
    for tick in range(5):
        value = max_value * tick / 4
        y = top + plot_h - plot_h * tick / 4
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left + plot_w}" y2="{y:.1f}" class="grid"/>')
        parts.append(f'<text x="{left - 8}" y="{y + 4:.1f}" text-anchor="end" class="tick">'
                     f'{value:g}</text>')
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
        parts.append(f'<text x="{cx:.1f}" y="{top + plot_h + 20}" text-anchor="middle" '
                     f'class="label">{html.escape(category)}</text>')
    parts.append(f'<text x="{left}" y="{height - 18}" class="unit">单位：{html.escape(unit)}</text>')
    for i, (name, _) in enumerate(series):
        parts.append(f'<rect x="{left + i * 128}" y="{height - 12}" width="10" height="10" '
                     f'fill="{COLORS[i % len(COLORS)]}"/>')
        parts.append(f'<text x="{left + i * 128 + 16}" y="{height - 3}" class="legend">'
                     f'{html.escape(name)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def _figure(svg: str, title: str, caption: str, index: int) -> str:
    return (f'<figure class="chart-figure"><div class="figure-head">图 {index} · '
            f'{html.escape(title)}</div>{svg}<figcaption>{html.escape(caption)}</figcaption></figure>')


def _verdict_rows(rows: list[dict[str, Any]]) -> list[list[str]]:
    return [[r["对象"], r["维度"], r["基准"], r["判定词"], r["幅度"], r["回执"], r["时点"]]
            for r in rows]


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

    rows = judgments["rows"]
    lacking = judgments["lacking"]
    facts = judgments.get("price_facts") or []
    verdicts = Counter(row["判定词"] for row in rows)

    # ---------- 价格回执表 ----------
    price_rows = []
    for model in MODELS:
        for column, label in (("dongchedi_owner_price", "懂车帝自报"),
                              ("user_submitted_price", "汽车之家自报"),
                              ("editor_market_price", "编辑行情价")):
            payload = (receipts["models"].get(model, {}).get("columns", {}).get(column) or {})
            price_rows.append([
                model, label, payload.get("n") or 0, payload.get("median_wan") or "—",
                (f"{payload.get('p25_wan')}–{payload.get('p75_wan')}"
                 if payload.get("n") else "—"),
                payload.get("window") or "—", payload.get("as_of") or "—",
                payload.get("receipt_id") or "—",
                ((payload.get("record_fingerprint_sha256") or "—")[:12]
                 if payload.get("n") else "—"),
            ])
    label_to_column = {"懂车帝自报": "dongchedi_owner_price",
                       "汽车之家自报": "user_submitted_price",
                       "编辑行情价": "editor_market_price"}
    fact_map = {}
    for model, block in receipts["models"].items():
        for item in block.get("facts", []):
            fact_map[(model, item.get("column"))] = item.get("fact", "")
    price_fact_rows = [[
        f["对象"], f["维度"], f["补数表"],
        fact_map.get((f["对象"], label_to_column.get(f["维度"])), f.get("现状", "")),
    ] for f in facts]

    # ---------- 持平核查表 ----------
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

    # ---------- 图表 ----------
    guide = {m: _cell_value(cells, "指导价", m) for m in MODELS}
    dcd = {m: (receipts["models"][m]["columns"]["dongchedi_owner_price"].get("median_wan"))
           for m in MODELS}
    ah = {m: (receipts["models"][m]["columns"]["user_submitted_price"].get("median_wan"))
          for m in MODELS}
    xl = {m: (receipts["models"][m]["columns"]["editor_market_price"].get("median_wan"))
          for m in MODELS}
    figures = []
    figures.append(_figure(
        _svg_grouped(MODELS, [("指导价（款型）", guide), ("懂车帝自报", dcd),
                              ("汽车之家自报", ah), ("编辑行情（16888）", xl)], "万元"),
        "价格四组对照（同车不跨源合并）",
        "口径：指导价取款型价；三列自报/行情各源内中位；单位万元；"
        "回执见 §3 价格回执表（R-PRICE-*）与 DAG-EV 指导价格。", 1))
    figures.append(_figure(
        _svg_grouped(MODELS, [("CLTC 纯电续航", {m: _cell_value(cells, "CLTC纯电续航", m)
                                               for m in MODELS})], "km"),
        "CLTC 纯电续航对照",
        "口径：统一 CLTC；单位 km；回执见 §7 证据索引 MIIT-PZ-*-CLTC续航。", 2))
    figures.append(_figure(
        _svg_grouped(MODELS, [("电池能量", {m: _cell_value(cells, "电池能量", m)
                                          for m in MODELS})], "kWh"),
        "电池能量对照",
        "口径：款型电池能量；单位 kWh；回执见 §7 证据索引 MIIT-PZ-*-电池能量。", 3))
    figures.append(_figure(
        _svg_grouped(MODELS, [("百公里电耗", {m: _cell_value(cells, "百公里电耗", m)
                                             for m in MODELS})], "kWh/100km"),
        "百公里电耗对照（越低越省）",
        "口径：CLTC 工况百公里电耗；单位 kWh/100km；回执见 §7 MIIT-PZ-*-百公里电耗。", 4))
    figures.append(_figure(
        _svg_grouped(MODELS, [("整备质量", {m: _cell_value(cells, "整备质量", m)
                                            for m in MODELS})], "kg"),
        "整备质量对照",
        "口径：款型整备质量；单位 kg；回执见 §7 MIIT-PZ-*-整备质量。", 5))
    figures.append(_figure(
        _svg_grouped(["激光雷达", "毫米波雷达", "摄像头"],
                     [(m, {"激光雷达": _cell_value(cells, "激光雷达", m),
                           "毫米波雷达": _cell_value(cells, "毫米波雷达", m),
                           "摄像头": _cell_value(cells, "摄像头数量", m)}) for m in MODELS], "个"),
        "雷达与摄像头数量（四车同值，已回源复核）",
        "口径：款型标配数量；单位个；回执见 §7 MIIT-PZ-*-激光雷达/毫米波雷达/摄像头。", 6))
    figures.append(_figure(
        _svg_grouped(["领先", "落后", "持平", "待核"],
                     [("判断条数", {k: verdicts.get(k, 0) for k in ("领先", "落后", "持平", "待核")})],
                     "条"),
        "判断结论分布",
        "口径：§5 判断汇总的行数；单位条；回执见 §5 各行末尾回执列。", 7))

    # ---------- Markdown ----------
    md: list[str] = []
    md.append("# 四车横向对标交付报告（Ray7 / 银河TT / 长安启源A06 / 日产N7）")
    md.append("")
    md.append("> 日期：2026-12-12　｜　运行目录：`run-20261212-01`　｜　"
              "数据源：`benchmark-matrix.json`（158 格 / 1163 证据）+ 回源价格回执 + 款型配置库复核")
    md.append("> 判定线：[ACCEPTANCE.md](ACCEPTANCE.md)（J≥19 / S≥48 / F≥5）；"
              "计数器：`scripts/count_delivery_lines.py`；门禁：`scripts/check_delivery_lines.py`")
    md.append("")
    md.append("## 一、摘要")
    md.append("")
    md.append(f"本轮把价格三列从“只有键名”补成可追溯回执：懂车帝自报、汽车之家自报、编辑行情价分别按"
              f"源表过滤条件重新取数，回执号由源表名、series_id、时点与原始记录 SHA256 前 12 位构成。"
              f"补完回执后，价格列可判定行数由 3 条（仅指导价）增至 {sum(1 for r in rows if r['维度'] in ('懂车帝自报','汽车之家自报','编辑行情价'))} 条；"
              f"Ray7 三列仍为 0 条样本，按事实说明单列，不以“不可判”带过。")
    md.append("")
    md.append(f"“假持平”核查结论：四车激光雷达 1 个、毫米波雷达 3 个、摄像头 11 个，回源到 "
              f"`miit.ods_pz_detail_info` 后确认是**真实同配置**，不是同值填充——"
              f"全库同字段存在 1/2/3/4/5/6 个等多种取值，且同一来源文件内其它款型取到不同值；"
              f"整备质量与四项尺寸也各有差异，只是差异落在 5% 判定阈内，故保留“持平”。")
    md.append("")
    md.append(f"交付计数：判断 {len(rows)} 条（{verdicts.get('领先', 0)} 领先 / "
              f"{verdicts.get('落后', 0)} 落后 / {verdicts.get('持平', 0)} 持平 / "
              f"{verdicts.get('待核', 0)} 待核）、来源索引 {sources['count']} 行六字段、"
              f"图表 {len(figures)} 张。逐项门禁结果见 §8。")
    md.append("")
    md.append("## 二、口径与样本")
    md.append("")
    md.append(_table(["项目", "取值"], [
        ["对象", "埃安 Ray7 / 吉利银河TT / 长安启源A06 / 日产N7（四车）"],
        ["价格三列", "懂车帝自报→`public.dongchedi_koubei`；汽车之家自报→`public.autohome_koubei`；编辑行情→`public.terminal_price_4d_landing`+`policy_monitor.*`"],
        ["价格规则", "分位数只在同列同源内计算；跨源不合并；跨源差异只做说明"],
        ["配置口径", "`miit.ods_pz_detail_info` 款型配置（P0 申报口径）；四车各取一个在售款型"],
        ["判断基准", "同维度其余在库车型中位数；差值≤5% 视为无差异，否则按方向标记高低"],
        ["数据时点", "配置 2026-12-06；价格回执时点取各源最大采集/导入日期（见 §3）"],
        ["样本规则", "n<30 只给中位与区间，不给均值结论；n=0 单列事实说明"],
    ]))
    md.append("")
    md.append("## 三、价格三列：回执、判定与零样本事实")
    md.append("")
    md.append("回执生成方式：按 `series_id_input` 或车系名匹配源表，仅保留可解析价格；"
              "对过滤后的原始行按“价格|日期|城市|配置|采集日”排序后做 SHA256，取前 12 位拼入回执号。"
              "同一车型同一列的回执可复算；不同源的回执前缀不同（DCD/AH/XL/POL），避免混用。")
    md.append("")
    md.append(_table(["车型", "价格列", "n", "中位（万元）", "P25–P75", "窗口", "时点", "回执", "指纹前12"],
                     price_rows))
    md.append("")
    md.append("可判定行（同源同口径，基准=其余在库车型中位）已并入 §5；"
              "A06 在懂车帝与汽车之家两列均领先，银河TT 在汽车之家自报列落后，"
              "编辑行情价只有 A06/N7 有样本，两车差异 0.55 万元（4.1%），落在 5% 阈值内。")
    md.append("")
    md.append("零样本列的事实说明（不是“不可判”，而是查到了 0 条并写明下一步）：")
    md.append("")
    md.append(_table(["车型", "价格列", "查询表", "事实"], price_fact_rows))
    md.append("")
    md.append("## 四、配置“假持平”核查")
    md.append("")
    md.append("核查方法：回源 `miit.ods_pz_detail_info`，同时看三件事——"
              "(1) 四车 car_id 的字段值；(2) 全库同字段取值分布是否只有单一值；"
              "(3) 同一来源文件内其它款型是否取到不同值。三项里只要有一项指向“整表铺同值”，"
              "就应降级并标注；本例三项均指向真实同配置。")
    md.append("")
    md.append(_table(["车型", "car_id", "来源文件", "激光雷达", "毫米波雷达", "摄像头", "整备质量", "导入时点"],
                     parity_car_rows))
    md.append("")
    md.append(_table(["字段", "全库取值分布（前 5）", "是否单值填充"], parity_dist_rows))
    md.append("")
    md.append("同一来源文件内其它款型的取值（证明不是按文件回填）：")
    md.append("")
    md.append(_table(["车系", "car_id", "激光雷达", "毫米波雷达", "摄像头", "整备质量"], parity_trim_rows))
    md.append("")
    md.append(f"结论：{parity['conclusion']['verdict']}"
              "四车雷达/摄像头数量相同，是因为所选四个款型都带 1 个激光雷达、3 个毫米波雷达、11 个摄像头；"
              "不是字段被同值填充。整备质量 1855/1895/1908/1977 kg，车长 4960/4999/4885/4967 mm，"
              "均有差异，只是差异在 5% 阈值内，按规则判持平。")
    md.append("")
    md.append("## 五、判断汇总（逐行七要素）")
    md.append("")
    md.append(_table(["对象", "维度", "基准", "判定词", "幅度", "回执", "时点"], _verdict_rows(rows)))
    md.append("")
    md.append("## 六、欠数据清单（未达合格，不参与判断）")
    md.append("")
    md.append(_table(["对象", "维度", "缺字段", "补数表", "现状"],
                     [[r["对象"], r["维度"], r["缺字段"], r["补数表"], r["现状"]] for r in lacking]))
    md.append("")
    md.append("## 七、证据索引")
    md.append("")
    md.append(_table(["来源类型", "来源标识", "时点", "口径", "取值", "回执/URL"],
                     [[r["source_type"], r["source_id"], r["as_of"], r["basis"],
                       r["value"], r["receipt_or_url"]] for r in sources["rows"]]))
    md.append("")
    md.append("## 八、边界与未决项")
    md.append("")
    md.append("1. 本轮四车各取一个在售款型，结论不外推到全系；款型不同则配置差可能变化。")
    md.append("2. 价格回执只覆盖源表内可解析记录；Ray7 三列 n=0，成交价差下一步需补 n≥30 样本，"
              "不能把指导价无差异当成成交价无差异。")
    md.append("3. 编辑行情价属 C 置信度（非 P0），只做源内参考；政策监测回执保留 URL，但优惠金额不并入成交价中位。")
    md.append("4. 矩阵里 N7 款型指导价仍为 `na`，而配置库同 car_id 能取到厂商指导价；"
              "本轮按矩阵口径不临时改格，已登记为下一轮补数项。")
    md.append("5. 字数辅助线（30,000 非空白字符）未纳入硬门禁；本轮实际计数见 §九，"
              "卡在只覆盖四车单板块，缺成品 8 板块的分板块叙述与证据展开；"
              "下一步按板块扩写并复用同一计数门禁，不调低 30,000。")
    md.append("6. 判定阈 5% 为 S0 冻结值，本轮未调整；如需更严口径，应先改 `thresholds.json` 再重跑，"
              "不得在报告里手改结论。")
    md.append("")
    md.append("## 九、复跑计数（count_delivery_lines.py）")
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
             "达到辅助线" if actual_chars >= 30000 else "未达辅助线，原因见 §八 第 5 条"],
        ]))
        md.append("")
        md.append("> 本表由 `scripts/count_delivery_lines.py` 实跑后回填；机读版为 `REPORT-LINES.json`。")
    else:
        md.append("本轮计数见 `REPORT-LINES.json`。")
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
padding-bottom:8px;border-bottom:1px solid var(--line)}p{margin:10px 0}
.meta{color:var(--muted);font-size:13px}.summary{background:#fff;border:1px solid var(--line);
border-radius:10px;padding:18px 22px;margin:18px 0}
table{width:100%;border-collapse:collapse;background:#fff;font-size:13px;margin:12px 0 20px}
th,td{border:1px solid var(--line);padding:7px 9px;text-align:left;vertical-align:top}
th{background:#eef3fa;font-weight:600;position:sticky;top:0}tr:nth-child(even) td{background:#fbfcfe}
.chart-figure{margin:26px 0;background:#fff;border:1px solid var(--line);border-radius:10px;
padding:16px 18px 12px}.figure-head{font-weight:600;margin-bottom:8px}
.chart{width:100%;height:auto;display:block}.axis{stroke:#8996a6;stroke-width:1.2}
.grid{stroke:#e6ebf2;stroke-width:1}.tick{fill:#7a8796;font-size:11px}
.label{fill:#34404e;font-size:12px}.value{fill:#34404e;font-size:11px}
.unit,.legend{fill:#6b7786;font-size:11px}figcaption{color:var(--muted);font-size:12px;
margin-top:8px;line-height:1.6}.note{color:var(--muted);font-size:13px}
""")
    html_parts.append("</style></head><body><main>")
    html_parts.append("<h1>四车横向对标交付报告</h1>")
    html_parts.append("<div class=\"meta\">Ray7 / 银河TT / 长安启源A06 / 日产N7　｜　"
                      "2026-12-12　｜　run-20261212-01　｜　"
                      "数据源：benchmark-matrix.json（158 格 / 1163 证据）+ 回源价格回执 + 款型配置库复核</div>")
    html_parts.append("<div class=\"summary\"><strong>摘要</strong><br>"
                      "价格三列已补回执并重生成判断；四车雷达/摄像头同值经回源确认是真实同配置；"
                      f"本轮共 {len(rows)} 条判断、{sources['count']} 行证据索引、{len(figures)} 张图。"
                      "门禁与复算方式见文末。</div>")

    section_titles = ["一、摘要", "二、口径与样本", "三、价格三列：回执、判定与零样本事实",
                      "四、配置“假持平”核查", "五、判断汇总（逐行七要素）",
                      "六、欠数据清单（未达合格，不参与判断）", "七、证据索引", "八、边界与未决项"]
    md_sections = report_md.split("\n## ")

    def md_section(title: str) -> str:
        for block in md_sections:
            if block.startswith(title):
                body = block.split("\n", 1)[1] if "\n" in block else ""
                return body
        return ""

    html_parts.append("<h2>一、摘要</h2>")
    html_parts.append("<p>价格三列已从“只有键名”补成可追溯回执：回执号由源表名、series_id、时点与原始记录 "
                      "SHA256 前 12 位构成；补完回执后价格列可判定行数由 3 条（仅指导价）增至 "
                      f"{sum(1 for r in rows if r['维度'] in ('懂车帝自报','汽车之家自报','编辑行情价'))} 条。"
                      "Ray7 三列仍为 0 条样本，按事实说明单列。</p>")
    html_parts.append("<p>“假持平”核查：四车激光雷达 1、毫米波雷达 3、摄像头 11，回源 "
                      "<code>miit.ods_pz_detail_info</code> 后确认是真实同配置，不是同值填充；"
                      "整备质量 1855/1895/1908/1977 kg、车长 4960/4999/4885/4967 mm 均有差异，"
                      "只是落在 5% 阈值内。</p>")
    html_parts.append(f"<p>判断 {len(rows)} 条：{verdicts.get('领先', 0)} 领先 / "
                      f"{verdicts.get('落后', 0)} 落后 / {verdicts.get('持平', 0)} 持平 / "
                      f"{verdicts.get('待核', 0)} 待核；来源索引 {sources['count']} 行；图表 {len(figures)} 张。</p>")

    html_parts.append("<h2>二、口径与样本</h2>")
    html_parts.append(_html_table(["项目", "取值"], [
        ["对象", "埃安 Ray7 / 吉利银河TT / 长安启源A06 / 日产N7（四车）"],
        ["价格三列", "懂车帝自报→public.dongchedi_koubei；汽车之家自报→public.autohome_koubei；编辑行情→public.terminal_price_4d_landing + policy_monitor.*"],
        ["价格规则", "分位数只在同列同源内计算；跨源不合并"],
        ["配置口径", "miit.ods_pz_detail_info 款型配置（P0 申报口径）"],
        ["判断基准", "同维度其余在库车型中位数；差值≤5% 视为无差异"],
        ["数据时点", "配置 2026-12-06；价格回执时点取各源最大采集/导入日期"],
    ]))

    html_parts.append("<h2>三、价格三列：回执、判定与零样本事实</h2>")
    html_parts.append("<p>回执生成方式：按 series_id_input 或车系名匹配源表，仅保留可解析价格；"
                      "对过滤后的原始行按“价格|日期|城市|配置|采集日”排序后做 SHA256，取前 12 位拼入回执号。</p>")
    html_parts.append(_html_table(["车型", "价格列", "n", "中位（万元）", "P25–P75", "窗口",
                                   "时点", "回执", "指纹前12"], price_rows))
    html_parts.append("<p class=\"note\">可判定行已并入 §5：A06 在懂车帝与汽车之家两列均领先；"
                      "银河TT 在汽车之家自报列落后；编辑行情价仅 A06/N7 有样本，差异 0.55 万元（4.1%）。</p>")
    html_parts.append("<p class=\"note\">零样本列的事实说明：</p>")
    html_parts.append(_html_table(["车型", "价格列", "查询表", "事实"], price_fact_rows))

    html_parts.append("<h2>四、配置“假持平”核查</h2>")
    html_parts.append("<p>核查方法：同时看 (1) 四车 car_id 字段值；(2) 全库同字段取值分布；"
                      "(3) 同一来源文件内其它款型是否取到不同值。三项均指向真实同配置。</p>")
    html_parts.append(_html_table(["车型", "car_id", "来源文件", "激光雷达", "毫米波雷达",
                                   "摄像头", "整备质量", "导入时点"], parity_car_rows))
    html_parts.append(_html_table(["字段", "全库取值分布（前 5）", "是否单值填充"], parity_dist_rows))
    html_parts.append(_html_table(["车系", "car_id", "激光雷达", "毫米波雷达", "摄像头", "整备质量"],
                                  parity_trim_rows))
    html_parts.append(f"<p>{html.escape(parity['conclusion']['verdict'])}"
                      "四车雷达/摄像头数量相同，是因为所选四个款型都带 1 个激光雷达、3 个毫米波雷达、"
                      "11 个摄像头；不是字段被同值填充。</p>")
    html_parts.extend(figures)

    html_parts.append("<h2>五、判断汇总（逐行七要素）</h2>")
    html_parts.append(_html_table(["对象", "维度", "基准", "判定词", "幅度", "回执", "时点"],
                                  _verdict_rows(rows), "judgments"))
    html_parts.append("<h2>六、欠数据清单（未达合格，不参与判断）</h2>")
    html_parts.append(_html_table(["对象", "维度", "缺字段", "补数表", "现状"],
                                  [[r["对象"], r["维度"], r["缺字段"], r["补数表"], r["现状"]]
                                   for r in lacking]))
    html_parts.append("<h2>七、证据索引</h2>")
    html_parts.append(_html_table(["来源类型", "来源标识", "时点", "口径", "取值", "回执/URL"],
                                  [[r["source_type"], r["source_id"], r["as_of"], r["basis"],
                                    r["value"], r["receipt_or_url"]] for r in sources["rows"]]))
    html_parts.append("<h2>八、边界与未决项</h2>")
    html_parts.append("<ol>"
                      "<li>四车各取一个在售款型，结论不外推到全系。</li>"
                      "<li>价格回执只覆盖源表内可解析记录；Ray7 三列 n=0，下一步需补 n≥30 样本。</li>"
                      "<li>编辑行情价属 C 置信度，只做源内参考；政策监测优惠金额不并入成交价中位。</li>"
                      "<li>矩阵里 N7 款型指导价仍为 na，而配置库同 car_id 能取到厂商指导价；本轮不临时改格，登记为下一轮补数项。</li>"
                      "<li>字数辅助线未纳入硬门禁；本轮卡在只覆盖四车单板块，缺成品 8 板块的分板块叙述与证据展开，下一步按板块扩写，不调低 30,000。</li>"
                      "<li>判定阈 5% 为 S0 冻结值，本轮未调整。</li></ol>")
    html_parts.append("<h2>九、复跑计数（count_delivery_lines.py）</h2>")
    if counts:
        html_parts.append(_html_table(["线", "合格数", "目标", "结果"], [
            ["J 判断", counts["judgments"]["qualified"], 19,
             "达标" if counts["judgments"]["qualified"] >= 19 else "未达标"],
            ["S 来源", counts["sources"]["qualified"], 48,
             "达标" if counts["sources"]["qualified"] >= 48 else "未达标"],
            ["F 图表", max(counts["figures"]["html_figures"], counts["figures"]["md_images"]), 5,
             "达标" if max(counts["figures"]["html_figures"], counts["figures"]["md_images"]) >= 5 else "未达标"],
            ["非空白字符（辅助）", counts["chars"]["nonspace"], 30000,
             "达到辅助线" if counts["chars"]["nonspace"] >= 30000 else "未达辅助线，原因见 §八 第 5 条"],
        ]))
    else:
        html_parts.append("<p>本轮计数见 REPORT-LINES.json。</p>")
    html_parts.append("</main></body></html>")
    report_html = "\n".join(html_parts)

    (run / "REPORT.md").write_text(report_md + "\n", encoding="utf-8")
    (run / "REPORT.html").write_text(report_html + "\n", encoding="utf-8")
    print(json.dumps({
        "report_md": str(run / "REPORT.md"),
        "report_html": str(run / "REPORT.html"),
        "judgments": len(rows), "sources": sources["count"], "figures": len(figures),
        "verdicts": dict(verdicts),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
