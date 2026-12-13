#!/usr/bin/env python
"""按 S0 七要素，从四车矩阵生成判定表（不外采、不估算）。

判据：对比基准 = 同维度其余车型的中位数；阈值取 thresholds.json 的 diff_threshold_pct。
输出：judgments.md（人读）+ judgments.json（机读）+ 欠数据清单。
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.benchmark_contract import evidence_tier  # noqa: E402
from utils.benchmark_dimension_map import merge_cells  # noqa: E402
from utils.pool_spec import load_pool, pool_argument  # noqa: E402

# dimension -> (单位, 方向, 取值函数或 None 按首个数字)
DIMS = {
    "指导价": ("万元", "low"),
    "CLTC纯电续航": ("km", "high"),
    "电池能量": ("kWh", "high"),
    "百公里电耗": ("kWh/100km", "low"),
    "整备质量": ("kg", "low"),
    "车长": ("mm", "high"),
    "车宽": ("mm", "high"),
    "车高": ("mm", "high"),
    "轴距": ("mm", "high"),
    "仪表屏": ("英寸", "high"),
    "语音区域数": ("个区域", "high"),
    "激光雷达": ("个", "high"),
    "毫米波雷达": ("个", "high"),
    "摄像头数量": ("个", "high"),
}

MISSING_HINT = {
    "指导价": ("款型级指导价", "miit.ods_pz_detail_info.厂商指导价（car_id=79283）"),
    "电机功率": ("后电动机最大功率", "miit.ods_pz_detail_info.后电动机最大功率"),
    "芯片总算力": ("芯片总算力(TOPS)", "miit.ods_pz_detail_info.芯片总算力"),
    "驱动形式": ("款型级驱动方式", "miit.ods_pz_detail_info.驱动方式"),
    "HUD": ("HUD 有/无", "miit.ods_pz_detail_info.HUD抬头显示"),
}

# 无法产出数值判定的维度：由矩阵状态直接取证，不做任何估算
EXTRA_GAPS = [
    ("电机功率", "后电动机最大功率", "miit.ods_pz_detail_info.后电动机最大功率"),
    ("芯片总算力", "芯片总算力(TOPS)", "miit.ods_pz_detail_info.芯片总算力"),
    ("驱动形式", "款型级驱动方式", "miit.ods_pz_detail_info.驱动方式"),
    ("HUD", "HUD 有/无", "miit.ods_pz_detail_info.HUD抬头显示"),
    ("座舱芯片", "芯片型号→算力口径", "需芯片型号-算力映射表（当前仅型号名，无数值）"),
    ("车机系统", "可量化版本口径", "非数值维度，不出胜负；只作定性披露"),
    ("政策事件", "政策事件条目（金额/时间）", "policy_monitor.*_discount_events 逐条落格"),
    ("口碑", "口碑分值与样本量", "public.dongchedi_koubei / autohome_koubei 聚合回执"),
]


def num(cell: dict) -> float | None:
    value = str(cell.get("value", "")).strip()
    if not value or value in {"na", "—"}:
        return None
    dim = cell.get("dimension", "")
    if dim == "语音":
        if "四区域" in value:
            return 4.0
        if "双区域" in value:
            return 2.0
        return None
    m = re.search(r"\d+(?:\.\d+)?", value)
    return float(m.group()) if m else None


def fmt(x: float) -> str:
    return f"{x:g}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--matrix", required=True)
    ap.add_argument("--thresholds", required=True)
    ap.add_argument("--price-receipts", default="",
                    help="回源价格回执 JSON；提供后把三列价格判断并入判定表")
    ap.add_argument("--out", required=True)
    pool_argument(ap)
    args = ap.parse_args()
    models = load_pool(args.pool).models

    matrix = json.loads(Path(args.matrix).read_text(encoding="utf-8-sig"))
    tol = float(json.loads(Path(args.thresholds).read_text(encoding="utf-8"))["diff_threshold_pct"])

    # 维度去重统一走契约（utils/benchmark_dimension_map.py）：同义维度名收敛到唯一 id，
    # 同维同车多格按确认状态/等级/写法收敛，数值冲突另记 conflicts 供复核。
    merged, dedup = merge_cells(matrix["cells"])
    cells: dict[str, dict[str, dict]] = {}
    for (dimension, model), cell in merged.items():
        cells.setdefault(dimension, {})[model] = cell

    rows = []
    lacking = []
    for dim, (unit, better) in DIMS.items():
        table = cells.get("语音" if dim == "语音区域数" else dim, {})
        values = {m: num(table[m]) for m in models if m in table}
        for model in models:
            cell = table.get(model)
            if cell is None or values.get(model) is None:
                lacking.append({
                    "对象": model, "维度": dim,
                    "缺字段": MISSING_HINT.get(dim, (dim, ""))[0],
                    "补数表": MISSING_HINT.get(dim, (dim, ""))[1] or "见矩阵该维 evidence",
                    "现状": "无格" if cell is None else f"status={cell.get('status')}",
                })
                continue
            others = [v for m, v in values.items() if m != model and v is not None]
            if len(others) < 2:
                lacking.append({
                    "对象": model, "维度": dim, "缺字段": "可比较基准（其余车型不足 2 个）",
                    "补数表": "见矩阵该维 evidence", "现状": f"仅 {len(others)} 个对照",
                })
                continue
            base = statistics.median(others)
            mine = values[model]
            delta = mine - base
            pct = delta / base * 100 if base else 0.0
            if abs(pct) <= tol:
                verdict = "持平"
            elif (delta > 0) == (better == "high"):
                verdict = "领先"
            else:
                verdict = "落后"
            rows.append({
                "对象": model,
                "维度": dim,
                "基准": f"其余三车中位 {fmt(round(base, 2))}{unit}（同维同口径对比）",
                "判定词": verdict,
                "幅度": f"{'+' if delta > 0 else ''}{fmt(round(delta, 2))}{unit}（{pct:+.1f}%）",
                "回执": cell.get("receipt_id") or "",
                "时点": cell.get("as_of") or "",
                "_unit": unit, "_delta_pct": round(pct, 1),
                "_status": cell.get("status"),
                "_source_tier": cell.get("source_tier"),
            })

    price_facts: list[dict] = []
    price_display: list[list] = []
    if args.price_receipts:
        price = json.loads(Path(args.price_receipts).read_text(encoding="utf-8"))
        fact_lookup: dict[tuple[str, str], dict] = {}
        for model, block in (price.get("models") or {}).items():
            for item in block.get("facts") or []:
                fact_lookup[(model, item.get("column"))] = item
        for column, label, table_hint in (
            ("dongchedi_owner_price", "懂车帝自报", "public.dongchedi_koubei"),
            ("user_submitted_price", "汽车之家自报", "public.autohome_koubei"),
            ("editor_market_price", "编辑行情价", "public.terminal_price_4d_landing"),
        ):
            values = {}
            receipts = {}
            comparability: dict = {}
            for model in models:
                payload = ((price.get("models", {}).get(model, {}).get("columns", {})
                            .get(column)) or {})
                if not comparability and payload.get("comparability"):
                    comparability = payload["comparability"]
                price_display.append([
                    model, label, payload.get("n") or 0, payload.get("median_wan") or "—",
                    payload.get("window") or "—", payload.get("as_of") or "—",
                    payload.get("receipt_id") or "—",
                ])
                if payload.get("n"):
                    values[model] = float(payload["median_wan"])
                    receipts[model] = payload
            for model in models:
                payload = receipts.get(model)
                if payload is None:
                    info = fact_lookup.get((model, column)) or {}
                    kind = info.get("kind") or "coverage_gap"
                    price_facts.append({
                        "对象": model, "维度": label, "kind": kind,
                        "缺字段": "同源可解析价格样本",
                        "补数表": info.get("query_table") or table_hint,
                        "过滤条件": info.get("filter") or "",
                        "时点": info.get("as_of") or "",
                        "回执": info.get("query_receipt_id") or "",
                        "signal": info.get("signal") or "",
                        "现状": info.get("fact") or "过滤后 0 条",
                    })
                    # 零样本只在“同车其它列也无样本”时才算市场信号；有样本的列缺失属覆盖缺口。
                    if kind == "coverage_gap":
                        lacking.append({
                            "对象": model, "维度": label, "缺字段": "同源可解析价格样本",
                            "补数表": table_hint, "现状": "n=0（覆盖缺口，无回执进入中位；该列不参与跨车判定）",
                        })
                    continue
                others = [v for m, v in values.items() if m != model]
                if not others:
                    continue
                if comparability and comparability.get("comparable") is False:
                    # 月内切片跨车不同月或样本过少：只留数值，不出领先/落后。
                    rows.append({
                        "对象": model, "维度": label,
                        "基准": f"不可比：{comparability.get('reason') or ''}",
                        "判定词": "待核", "幅度": "—",
                        "回执": payload.get("receipt_id") or "",
                        "时点": payload.get("as_of") or "",
                        "_unit": "万元", "_delta_pct": 0.0, "_status": "insufficient",
                        "_source_tier": evidence_tier({
                            "source": payload.get("source_table") or label,
                            "source_kind": "structured",
                        }),
                    })
                    continue
                base = statistics.median(others)
                mine = values[model]
                delta = mine - base
                pct = delta / base * 100 if base else 0.0
                if abs(pct) <= tol:
                    verdict = "持平"
                else:
                    verdict = "领先" if delta < 0 else "落后"
                rows.append({
                    "对象": model, "维度": label,
                    "基准": f"其余在库车型中位 {fmt(round(base, 2))}万元（同源同口径对比）",
                    "判定词": verdict,
                    "幅度": f"{'+' if delta > 0 else ''}{fmt(round(delta, 2))}万元（{pct:+.1f}%）",
                    "回执": payload.get("receipt_id") or "",
                    "时点": payload.get("as_of") or "",
                    "_unit": "万元", "_delta_pct": round(pct, 1),
                    "_status": "confirmed",
                    # 等级按回执来源派生（库内证券化行情 = P1），不在脚本里手写。
                    "_source_tier": evidence_tier({
                        "source": payload.get("source_table") or label,
                        "source_kind": "structured",
                    }),
                })

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    # 追加“无论怎么比都出不了数值判定”的维度：逐车型按矩阵状态取证
    for dim, field, table_hint in EXTRA_GAPS:
        table = cells.get(dim, {})
        for model in models:
            cell = table.get(model)
            value = str((cell or {}).get("value", "")).strip()
            numeric = num(cell) if cell else None
            if numeric is not None and dim not in {"座舱芯片", "车机系统"}:
                continue  # 有数值的已在 DIMS 里判定，或可另行比较
            lacking.append({
                "对象": model,
                "维度": dim,
                "缺字段": field,
                "补数表": table_hint,
                "现状": ("无格" if cell is None else f"status={cell.get('status')}，值={value[:28] or '空'}"),
            })

    head = "| 对象 | 维度 | 基准 | 判定词 | 幅度 | 回执 | 时点 |\n|---|---|---|---|---|---|---|\n"
    body = "".join(
        f"| {r['对象']} | {r['维度']} | {r['基准']} | {r['判定词']} | {r['幅度']} | {r['回执']} | {r['时点']} |\n"
        for r in rows
    )
    md = "## 一、合格判断（七要素齐全）\n\n" + head + body
    md += "\n## 二、欠数据清单（未达合格）\n\n| 对象 | 维度 | 缺字段 | 补数表 | 现状 |\n|---|---|---|---|---|\n"
    md += "".join(
        f"| {r['对象']} | {r['维度']} | {r['缺字段']} | {r['补数表']} | {r['现状']} |\n" for r in lacking
    )
    if price_display:
        md += ("\n## 三、价格三列回执（回源，逐条可追溯）\n\n"
               "| 车型 | 价格列 | n | 中位（万元） | 窗口 | 时点 | 回执 |\n"
               "|---|---|---|---|---|---|---|\n")
        md += "".join("| " + " | ".join(str(cell) for cell in row) + " |\n"
                      for row in price_display)
        md += "\n> 回执由源表名 + series_id + 时点 + 原始记录 SHA256 前 12 位构成；跨源不合并。\n"
    if price_facts:
        md += ("\n## 四、零样本与覆盖缺口（市场信号 / 数据状态分开写）\n\n"
               "| 对象 | 价格列 | 性质 | 查询时点 | 查询回执 | 结论 |\n"
               "|---|---|---|---|---|---|\n")
        md += "".join(
            f"| {r['对象']} | {r['维度']} | {r['kind']} | {r['时点'] or '—'} | {r['回执'] or '—'} | "
            f"{r['现状']} |\n"
            for r in price_facts
        )
    (out / "judgments-table.md").write_text(md, encoding="utf-8")
    (out / "judgments.json").write_text(
        json.dumps({"count": len(rows), "rows": rows, "lacking": lacking,
                    "price_facts": price_facts, "dedup": dedup},
                   ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"judgments={len(rows)} lacking={len(lacking)} price_facts={len(price_facts)} "
          f"dedup_dropped={dedup['dropped']} conflicts={len(dedup['conflicts'])} -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
