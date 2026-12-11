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
from pathlib import Path

MODELS = ["Ray7", "银河TT", "长安启源A06", "日产N7"]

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
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    matrix = json.loads(Path(args.matrix).read_text(encoding="utf-8"))
    tol = float(json.loads(Path(args.thresholds).read_text(encoding="utf-8"))["diff_threshold_pct"])

    cells: dict[str, dict[str, dict]] = {}
    for c in matrix["cells"]:
        cells.setdefault(c["dimension"], {})[c["model"]] = c
    # 维度去重：同义维度取 confirmed 覆盖更全的一份
    if "CLTC纯电续航" in cells:
        cells["CLTC续航"] = cells["CLTC纯电续航"]
    if "百公里电耗" in cells:
        cells["电耗"] = cells["百公里电耗"]

    rows = []
    lacking = []
    for dim, (unit, better) in DIMS.items():
        table = cells.get("语音" if dim == "语音区域数" else dim, {})
        values = {m: num(table[m]) for m in MODELS if m in table}
        for model in MODELS:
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

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    # 追加“无论怎么比都出不了数值判定”的维度：逐车型按矩阵状态取证
    for dim, field, table_hint in EXTRA_GAPS:
        table = cells.get(dim, {})
        for model in MODELS:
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
    (out / "judgments-table.md").write_text(md, encoding="utf-8")
    (out / "judgments.json").write_text(
        json.dumps({"count": len(rows), "rows": rows, "lacking": lacking}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"judgments={len(rows)} lacking={len(lacking)} -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
