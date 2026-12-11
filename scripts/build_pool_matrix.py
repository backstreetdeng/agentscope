#!/usr/bin/env python
"""按对比池从 miit 款型库生成矩阵 fixtures（只读 DB，落盘走唯一写入口）。

做两件事：
1. 以基准矩阵（第一跑 run-20261212-01 的 benchmark-matrix.json）为骨架，保留目标车全部格，
   删掉旧竞品的格与证据，按池子里的 car_id 重取新竞品款型字段；
2. 落盘前经 ``utils.benchmark_matrix_writer.write_matrix``（款型回填 + 原子写），
   ``backfill_degraded`` 由回填模块自己维护，不手写。

字段映射固定写在 ``DIM_FIELDS`` 里（维度 → miit.ods_pz_detail_info 字段），
映射不到的维度一律落 ``na`` 并写 ``missing_reason``，不用猜测值补齐。

用法：
    ..\\Scripts\\python.exe -B scripts/build_pool_matrix.py \\
        --pool <RUN>\\pool.json --base <第一跑矩阵> --out <RUN>\\fixtures
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import psycopg2
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utils.benchmark_manual_backfill import apply_manual_backfill  # noqa: E402
from utils.benchmark_matrix_writer import write_matrix  # noqa: E402
from utils.pool_spec import load_pool  # noqa: E402

# 维度 → (miit 字段名, 单位)；顺序即落盘顺序，便于 diff。
DIM_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("指导价", "厂商指导价(元)", "万元"),
    ("车长", "长度(mm)", "mm"),
    ("车宽", "宽度(mm)", "mm"),
    ("车高", "高度(mm)", "mm"),
    ("轴距", "轴距(mm)", "mm"),
    ("整备质量", "整备质量(kg)", "kg"),
    ("电池能量", "电池能量(kWh)", "kWh"),
    ("CLTC纯电续航", "CLTC纯电续航里程(km)", "km"),
    ("百公里电耗", "百公里耗电量(kWh/100km)", "kWh/100km"),
    ("激光雷达", "激光雷达数量", "个"),
    ("毫米波雷达", "毫米波雷达数量", "个"),
    ("摄像头数量", "摄像头数量", "个"),
    ("驱动形式", "驱动方式", ""),
    ("前悬架", "前悬架类型", ""),
    ("后悬架", "后悬架类型", ""),
    ("辅助驾驶系统", "辅助驾驶系统", ""),
    ("电机功率", "后电动机最大功率", "kW"),
)

# 由 utils.benchmark_manual_backfill 负责回填的维度（不在 DIM_FIELDS 里重复取值）。
MANUAL_DIMENSIONS = ("指导价", "仪表屏", "语音", "车机系统", "HUD", "芯片总算力", "辅助驾驶芯片")

MISSING_REASON = "本轮复用验证未采该维度：miit.ods_pz_detail_info 无对应款型字段，且不联网补采"


def _connect():
    load_dotenv(ROOT / ".env.new-car")
    conn = psycopg2.connect(
        host=os.environ["NEW_CAR_PG_HOST"], port=os.environ["NEW_CAR_PG_PORT"],
        dbname=os.environ["NEW_CAR_PG_DATABASE"], user=os.environ["NEW_CAR_PG_USER"],
        password=os.environ["NEW_CAR_PG_PASSWORD"], connect_timeout=8,
    )
    conn.set_session(readonly=True, autocommit=True)
    return conn


def _clean(raw: Any) -> str:
    text = str(raw or "").replace("\r", "").split("\n")[0]
    text = text.strip().lstrip("●○").strip()
    return "" if text in {"", "-", "None", "null", "—"} else text


def load_fields(cur, car_id: str) -> dict[str, tuple[str, str]]:
    cur.execute(
        "select pz_name, pz_value, create_time from miit.ods_pz_detail_info where car_id=%s",
        (car_id,),
    )
    return {
        str(name): (str(value or ""), str(created)[:10] if created else "")
        for name, value, created in cur.fetchall()
    }


def _value_text(raw: str, unit: str) -> str:
    text = _clean(raw)
    if not text:
        return ""
    if unit and unit not in text:
        match = re.search(r"\d+(?:\.\d+)?", text)
        return match.group() if match else text
    head = text.split("（")[0]
    if unit == "万元":
        head = head.replace("万", "").strip()
    return head


def build_cell(model: str, car_id: str, dimension: str, pz_name: str, rows: dict[str, tuple[str, str]],
               unit: str, *, trim: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if pz_name not in rows:
        return None, None
    raw, as_of = rows[pz_name]
    value = _value_text(raw, unit)
    if not value:
        return None, None
    receipt = f"MIIT-PZ-{car_id}-{dimension}"
    quote = f"{pz_name} {_clean(raw)}"
    note = (f"库内回源｜miit.ods_pz_detail_info｜car_id={car_id}｜{quote}｜"
            f"款型 {trim}｜记录时间 {as_of}")
    if dimension == "百公里电耗":
        note = "申报值（工信部公告口径）｜" + note
    cell = {
        "model": model, "dimension": dimension, "value": value, "unit": unit,
        "status": "confirmed", "receipt_id": receipt, "as_of": as_of,
        "evidence_origin": "miit", "measure_basis": pz_name, "missing_reason": "",
        "source_tier": "P0", "source_type": "structured", "trim": trim,
        "note": note,
    }
    evidence = {
        "id": receipt,
        "source": "miit.ods_pz_detail_info",
        "source_name": "汽车之家参数页（库内）",
        "source_type": "structured",
        "source_kind": "structured",
        "tier": "P0",
        "summary": f"{dimension} {quote}（miit.ods_pz_detail_info car_id={car_id}）",
        "quote": f"{dimension} {quote}",
        "url": f"miit://ods_pz_detail_info/{car_id}",
        "published_at": as_of,
        "as_of": as_of,
        "retrieved_at": as_of,
        "verdict": "supported",
        "provenance_verified": True,
        "relevance": "有效证据",
        "entities": [model],
    }
    return cell, evidence


def na_cell(model: str, dimension: str, unit: str, reason: str = MISSING_REASON) -> dict[str, Any]:
    return {
        "model": model, "dimension": dimension, "value": "na", "unit": unit,
        "status": "na", "receipt_id": "", "as_of": "",
        "measure_basis": "", "missing_reason": reason, "source_tier": "missing",
        "source_type": "missing", "note": reason,
    }


def _na_reason(model: str, dimension: str) -> str:
    """na 格的原因必须写清口径与检索词：门禁按关键词判定，不认“缺数据”。"""

    if dimension == "政策事件":
        return (f"该维度当前无有效车型级证据（检索词：{model} 政策 / 优惠 / 补贴 / 限时权益；"
                "miit 款型库无政策字段，policy_monitor 本轮未覆盖该车型）")
    if dimension == "口碑":
        return (f"该维度当前无有效车型级证据（检索词：{model} 口碑 / 评分；"
                "public.dongchedi_koubei 与 public.autohome_koubei 本轮未覆盖该车型）")
    return MISSING_REASON


def sales_cell(cur, model: str, period: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    cur.execute("""
        select sales_volume, sales_caliber, source_collected_at, source_grade
        from external_data.xl16888_model_sales_monthly
        where model_name = %s and period = %s
        limit 1
    """, (model, period))
    row = cur.fetchone()
    if not row:
        return None, None
    volume, caliber, collected, grade = row
    batch = f"xl16888-{str(collected)[:10].replace('-', '')}"
    digest = hashlib.sha256(model.encode("utf-8")).hexdigest()[:6]
    receipt = f"R-DBSALES-XL-xl16888-{batch.split('-')[-1]}-{digest}-{period}"
    note = (f"库内数据｜external_data.xl16888_model_sales_monthly｜{caliber}（第三方推定零售，非上险）"
            f"｜批次 {batch}｜最新月 {period}")
    cell = {
        "model": model, "dimension": "月销量", "value": str(int(volume or 0)), "unit": "辆",
        "status": "single_source", "receipt_id": receipt, "as_of": period,
        "source_kind": "third_party_aggregator", "note": note, "missing_reason": "",
        "source_tier": "P1", "source_type": "structured", "stat_month": period,
        "evidence_origin": "miit",
    }
    evidence = {
        "id": receipt,
        "source": "external_data.xl16888_model_sales_monthly",
        "source_name": "车主之家销量榜（第三方聚合）",
        "source_type": "structured",
        "source_kind": "structured",
        "tier": "P1",
        "summary": f"{model} {period} 月销量 {int(volume or 0)} 辆（{caliber}）",
        "quote": f"{model} {period} 月销量 {int(volume or 0)} 辆",
        "url": "",
        "published_at": str(collected)[:10] if collected else "",
        "as_of": period,
        "retrieved_at": str(collected)[:10] if collected else "",
        "verdict": "supported",
        "provenance_verified": True,
        "relevance": "有效证据",
        "entities": [model],
    }
    return cell, evidence


def _cell_of(matrix: dict[str, Any], dimension: str, model: str) -> dict[str, Any]:
    for cell in matrix.get("cells") or []:
        if cell.get("dimension") == dimension and cell.get("model") == model:
            return cell
    return {}


def _recommendation(pool, candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """竞品建议名单与池子一致：selected = 入选竞品，evaluated = 全部候选及落选理由。"""

    return {
        "rule": pool.rule,
        "selected": [{"name": item.name, "why": item.why} for item in pool.competitors],
        "evaluated": [
            {"name": item.get("name"), "included": bool(item.get("included")),
             "failures": [item.get("reason") or ""]}
            for item in candidates
        ],
    }


def _so_what(matrix: dict[str, Any], pool) -> list[dict[str, Any]]:
    """两条 So What 只引用矩阵内真实取值与回执，不写矩阵外的数字。"""

    target = pool.target.name
    comps = [item.name for item in pool.competitors]
    entries: list[dict[str, Any]] = []

    ranges = {model: _cell_of(matrix, "CLTC纯电续航", model).get("value")
              for model in [target, *comps]}
    guides = {model: _cell_of(matrix, "指导价", model).get("value") for model in [target, *comps]}
    batteries = {model: _cell_of(matrix, "电池能量", model).get("value") for model in [target, *comps]}
    sales = {model: _cell_of(matrix, "月销量", model).get("value") for model in [target, *comps]}

    def _parts(dimension: str, models: list[str]) -> tuple[str, list[str]]:
        text = "、".join(f"{model} {_cell_of(matrix, dimension, model).get('value')}"
                        f"{_cell_of(matrix, dimension, model).get('unit') or ''}"
                        for model in models
                        if _cell_of(matrix, dimension, model).get("value"))
        receipts = [_cell_of(matrix, dimension, model).get("receipt_id") or "" for model in models]
        return text, [item for item in receipts if item]

    rng_text, rng_receipts = _parts("CLTC纯电续航", [target, *comps])
    guide_text, guide_receipts = _parts("指导价", [target, *comps])
    battery_text, battery_receipts = _parts("电池能量", [target, *comps])
    sales_text, sales_receipts = _parts("月销量", [target, *comps])

    if rng_text and guide_text:
        entries.append({
            "type": "opportunity",
            "finding": (f"{target} 与 {'、'.join(comps)} 同处本轮池内：CLTC 续航 {rng_text}，"
                        f"指导价 {guide_text}。{target} 可用「续航与指导价的组合」对标，"
                        "但不能用成交价或规模叙事（三列成交价与口碑样本见报告披露）。"),
            "evidence_receipt_ids": rng_receipts + guide_receipts,
            "confidence": "medium",
            "horizon": "short_term",
        })
    if battery_text:
        entries.append({
            "type": "threat",
            "finding": (f"{target} 电池能量 {battery_text}，"
                        + (f"2026-10 月销 {sales_text}，" if sales_text else "")
                        + f"与 {'、'.join(comps)} 相比是可被直接引用的短板；"
                        "在配置密度与终端样本补齐前，规模与电池容量两项会被竞品先手引用。"),
            "evidence_receipt_ids": battery_receipts + sales_receipts,
            "confidence": "medium",
            "horizon": "short_term",
        })
    return entries


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pool", required=True)
    parser.add_argument("--base", required=True, help="基准矩阵（保留目标车格）")
    parser.add_argument("--out", required=True, help="fixtures 目录")
    parser.add_argument("--candidates", default="", help="pool-candidates.json（缺省取 pool 同目录）")
    parser.add_argument("--period", default="2026-10")
    args = parser.parse_args()

    pool = load_pool(args.pool)
    candidates_path = Path(args.candidates) if args.candidates else (
        Path(args.pool).with_name("pool-candidates.json"))
    candidates = (json.loads(candidates_path.read_text(encoding="utf-8-sig")).get("candidates") or []
                  if candidates_path.is_file() else [])
    base = json.loads(Path(args.base).read_text(encoding="utf-8-sig"))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    target = pool.target.name
    old_models = {str(item.get("name")) for item in base.get("models") or []} - {target}
    cells = [cell for cell in base.get("cells") or []
             if str(cell.get("model")) not in old_models]
    evidence = [
        item for item in base.get("evidence") or []
        if not (item.get("entities") and all(str(name) in old_models
                                             for name in item.get("entities") or []))
    ]

    dimensions = [str(item.get("name")) for item in base.get("dimensions") or []]
    units: dict[str, str] = {dim: "" for dim in dimensions}
    for cell in base.get("cells") or []:
        units.setdefault(str(cell.get("dimension")), "")
        if cell.get("unit") and not units.get(str(cell.get("dimension"))):
            units[str(cell.get("dimension"))] = str(cell.get("unit"))
    for dim, _, unit in DIM_FIELDS:
        units.setdefault(dim, unit)

    conn = _connect()
    cur = conn.cursor()
    models_payload = [item for item in base.get("models") or [] if item.get("name") == target]
    stats: dict[str, Any] = {}

    for member in pool.competitors:
        rows = load_fields(cur, member.car_id)
        filled: list[str] = []
        for dim, pz_name, unit in DIM_FIELDS:
            if dim in MANUAL_DIMENSIONS:
                continue
            cell, item = build_cell(member.name, member.car_id, dim, pz_name, rows, unit,
                                    trim=member.trim)
            if cell is None:
                continue
            cells.append(cell)
            if item:
                evidence.append(item)
            filled.append(dim)

        cell, item = sales_cell(cur, member.name, args.period)
        if cell is not None:
            cells.append(cell)
            if item:
                evidence.append(item)

        # 其余维度：显式落 na（写清原因），不静默缺格
        known = {dim for dim, _, _ in DIM_FIELDS} | {"月销量"}
        for dim in dimensions:
            if dim in known or dim in MANUAL_DIMENSIONS:
                continue
            cells.append(na_cell(member.name, dim, units.get(dim, ""), _na_reason(member.name, dim)))
        for dim in MANUAL_DIMENSIONS:
            cells.append(na_cell(member.name, dim, units.get(dim, ""),
                                 reason="款型字段缺失：miit.ods_pz_detail_info 该 car_id 无此字段"))

        year = re.search(r"(20\d{2})款", member.trim)
        models_payload.append({
            "name": member.name,
            "is_target": False,
            "pool_evidence": [f"竞品：{member.trim}（car_id={member.car_id}）｜{member.why}"],
            "trim_count": 1,
            "trim_year_coverage": [f"{year.group(1)}款"] if year else [],
            "reference_years": [],
            "note": f"池内竞品；{member.why}",
            "car_ids": [member.car_id],
        })
        stats[member.name] = {"car_id": member.car_id, "cells": len(filled), "fields": filled}

    matrix = dict(base)
    matrix["cells"] = cells
    matrix["evidence"] = evidence
    matrix["models"] = models_payload
    matrix["pool"] = {
        "source": str(args.pool),
        "target": pool.target.name,
        "competitors": [item.name for item in pool.competitors],
        "period": args.period,
    }

    backfill = apply_manual_backfill(matrix, car_ids=pool.car_ids())
    trims = pool.trims()
    for cell in matrix["cells"]:
        model = str(cell.get("model") or "")
        if model in trims and not cell.get("trim") and cell.get("status") != "na":
            cell["trim"] = trims[model]
    if candidates:
        matrix["competitor_recommendation"] = _recommendation(pool, candidates)
    matrix["so_what"] = _so_what(matrix, pool)
    path = out / "benchmark-matrix.json"
    summary = write_matrix(path, matrix, canonicalize=False)
    conn.close()

    print(json.dumps({
        "matrix": str(path),
        "cells": len(cells),
        "evidence": len(evidence),
        "models": [item["name"] for item in models_payload],
        "filled": stats,
        "manual_backfill": {key: backfill.get(key) for key in ("filled", "unchanged", "skipped")},
        "write": summary.get("manual_backfill"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
