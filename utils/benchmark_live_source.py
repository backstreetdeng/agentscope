# -*- coding: utf-8 -*-
"""S3 波1：参数 + 销量的 146 库只读真源。

只做两件事：

1. **只读取数**：``miit.ods_pz_base_info`` / ``miit.ods_pz_detail_info`` /
   ``miit.autohome_newcar_specs`` 提供参数，``public.xl16888_sales_monthly``
   提供月销量；连接一律 ``set_session(readonly=True)``，不建表、不改表、不改权限。
2. **按格替换 fixtures**：把快照矩阵里「参数 + 销量」的格换成真源值，
   缺值一律落 ``na`` 并写三类缺失原因之一（表无此字段 / 车型匹配不上 / 值域异常），
   其余维度（政策、口碑、价格权益）原样保留，不越界到波2/波3。

开关隔离：本模块只被 ``scripts/build_live_matrix.py`` 显式调用；
``scripts/run_benchmark_offline.py`` 默认 ``--source fixtures``，不导入本模块。

口径约定（写进每个格子的 note，便于复核）：

- 参数取款型级 ``miit.ods_pz_detail_info``，``car_id`` 为汽车之家 ``spec_id``；
- 「电耗」与「百公里电耗」同源同值，``measure_basis=申报值``（工信部申报口径）；
- 「悬架形式」取后悬架类型（库内无独立“悬架形式”字段，避免再造一个值）；
- 「电机功率」按 后电机 → 前电机 → 总功率 的顺序取单侧功率，并在 measure_basis 里写明；
- 「月销量」取 ``public.xl16888_sales_monthly``，口径 retail_inferred（第三方推定零售，非上险）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent

DETAIL_TABLE = "miit.ods_pz_detail_info"
BASE_TABLE = "miit.ods_pz_base_info"
SALES_TABLE = "public.xl16888_sales_monthly"

MISSING_FIELD_ABSENT = "表无此字段"
MISSING_MODEL_UNMATCHED = "车型匹配不上"
MISSING_VALUE_INVALID = "值域异常"

_EMPTY_VALUES = {"", "na", "—", "-", "none", "null", "无"}
# diff 比较时「无」是有效配置值（如 HUD 无），只有这些才算空。
_COMPARE_EMPTY = {"", "na", "—", "-", "none", "null"}


# ---------------------------------------------------------------------------
# 字段定义
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FieldSpec:
    """一个波1字段：矩阵维度 → 库内字段 + 单位 + 归一化方式。"""

    dimension: str
    unit: str
    pz_names: tuple[str, ...]
    kind: str
    basis: str
    note: str = ""


WAVE1_FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec("指导价", "万元", ("厂商指导价(元)",), "guide", "厂商指导价"),
    FieldSpec("车长", "mm", ("长度(mm)",), "number", "长度(mm)"),
    FieldSpec("车宽", "mm", ("宽度(mm)",), "number", "宽度(mm)"),
    FieldSpec("车高", "mm", ("高度(mm)",), "number", "高度(mm)"),
    FieldSpec("轴距", "mm", ("轴距(mm)",), "number", "轴距(mm)"),
    FieldSpec("整备质量", "kg", ("整备质量(kg)",), "number", "整备质量(kg)"),
    FieldSpec("电池能量", "kWh", ("电池能量(kWh)",), "number", "电池能量(kWh)"),
    FieldSpec("CLTC纯电续航", "km", ("CLTC纯电续航里程(km)",), "number", "CLTC纯电续航里程(km)"),
    FieldSpec("CLTC续航", "km", ("CLTC纯电续航里程(km)",), "number", "CLTC纯电续航里程(km)"),
    FieldSpec("百公里电耗", "kWh/100km", ("百公里耗电量(kWh/100km)",), "number", "申报值"),
    FieldSpec("电耗", "kWh/100km", ("百公里耗电量(kWh/100km)",), "number", "申报值"),
    FieldSpec("激光雷达", "个", ("激光雷达数量",), "number", "激光雷达数量"),
    FieldSpec("毫米波雷达", "个", ("毫米波雷达数量",), "number", "毫米波雷达数量"),
    FieldSpec("摄像头数量", "个", ("摄像头数量",), "number", "摄像头数量"),
    FieldSpec("驱动形式", "", ("驱动方式",), "text", "驱动方式"),
    FieldSpec("前悬架", "", ("前悬架类型",), "text", "前悬架类型"),
    FieldSpec("后悬架", "", ("后悬架类型",), "text", "后悬架类型"),
    FieldSpec("悬架形式", "", ("后悬架类型",), "text", "后悬架类型",
              note="口径：库内无独立“悬架形式”字段，取后悬架类型代表"),
    FieldSpec("辅助驾驶系统", "", ("辅助驾驶系统",), "text", "辅助驾驶系统"),
    FieldSpec("电机功率", "kW",
              ("后电动机最大功率(kW)", "前电动机最大功率(kW)", "电动机总功率(kW)"),
              "power", "后电动机最大功率(kW)"),
    FieldSpec("仪表屏", "英寸", ("液晶仪表尺寸",), "text", "液晶仪表尺寸"),
    FieldSpec("语音", "", ("语音识别控制系统", "语音分区域唤醒识别", "车外语音交互"),
              "voice", "语音识别控制系统/分区域唤醒"),
    FieldSpec("HUD", "", ("HUD抬头显示", "HUD抬头数字显示", "AR-HUD增强现实抬头显示",
                          "HUD抬头尺寸"), "hud", "HUD抬头显示"),
    FieldSpec("座舱芯片", "", ("车机智能芯片",), "text", "车机智能芯片"),
    FieldSpec("车机系统", "", ("车载智能系统",), "text", "车载智能系统"),
    FieldSpec("芯片总算力", "TOPS", ("芯片总算力", "车载芯片总算力"), "tops", "芯片总算力"),
    FieldSpec("辅助驾驶芯片", "", ("辅助驾驶芯片",), "text", "辅助驾驶芯片"),
    FieldSpec("智能座舱", "", (), "none", "", note="库内无款型级「智能座舱」字段"),
)

SALES_DIMENSION = "月销量"
WAVE1_DIMENSIONS: tuple[str, ...] = tuple(spec.dimension for spec in WAVE1_FIELDS) + (SALES_DIMENSION,)

# 数值比较用；其余按文本比较。
_NUMERIC_DIMENSIONS = {
    "指导价", "车长", "车宽", "车高", "轴距", "整备质量", "电池能量",
    "CLTC纯电续航", "CLTC续航", "百公里电耗", "电耗",
    "激光雷达", "毫米波雷达", "摄像头数量", "电机功率", "芯片总算力", "仪表屏", SALES_DIMENSION,
}


# ---------------------------------------------------------------------------
# 取值与归一化（纯函数，单测直接喂样本）
# ---------------------------------------------------------------------------

def _clean_lines(raw: Any) -> list[str]:
    lines: list[str] = []
    for line in str(raw or "").replace("\r", "").split("\n"):
        text = line.strip().lstrip("●○").strip()
        if not text or text == "计算器":
            continue
        lines.append(text)
    return lines


def _first_text(raw: Any) -> str:
    lines = _clean_lines(raw)
    return lines[0] if lines else ""


def _first_number(raw: Any) -> str:
    text = _first_text(raw)
    if not text or text.lower() in _EMPTY_VALUES:
        return ""
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    return match.group(0) if match else ""


def _usable(prefixed: str) -> bool:
    return bool(prefixed) and prefixed.lower() not in _EMPTY_VALUES


def format_number(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".")


def _build_value(spec: FieldSpec, rows: dict[str, str]) -> tuple[str, str, str]:
    """返回 (值, 实际使用的库字段, 附加说明)；取不到时值为空串。"""

    if spec.kind == "none":
        return "", "", ""
    if spec.kind == "power":
        for name in spec.pz_names:
            value = _first_number(rows.get(name))
            if _usable(value):
                note = ""
                if name != spec.pz_names[0]:
                    note = f"单电机车型按 {name} 代表电机功率"
                return value, name, note
        return "", "", ""
    if spec.kind == "voice":
        items = _clean_lines(rows.get("语音识别控制系统"))
        if not items:
            return "", "", ""
        value = "语音识别控制系统：" + "/".join(items)
        region = "".join(_clean_lines(rows.get("语音分区域唤醒识别")))
        outdoor = "●" in str(rows.get("车外语音交互") or "")
        if region:
            value += f"（{region}唤醒" + ("，支持车外语音" if outdoor else "") + "）"
        elif outdoor:
            value += "（支持车外语音）"
        return value, "语音识别控制系统/分区域唤醒", ""
    if spec.kind == "hud":
        present = [name for name in spec.pz_names if name in rows]
        for name in spec.pz_names:
            value = _first_text(rows.get(name))
            if _usable(value):
                return value, name, ""
        if present:
            return "无", "HUD抬头显示/AR-HUD/HUD抬头尺寸（均为空）", "库内 HUD 相关字段均为空，按参数页口径记『无』"
        return "", "", ""
    for name in spec.pz_names:
        if name not in rows:
            continue
        raw = rows.get(name)
        if spec.kind == "guide":
            text = _first_text(raw).replace("万", "").strip()
            value = _first_number(text)
            if _usable(value):
                return format_number(float(value)), name, ""
            return "", name, ""
        if spec.kind == "number" or spec.kind == "tops":
            value = _first_number(raw)
            return (value, name, "") if _usable(value) else ("", name, "")
        value = _first_text(raw)
        return (value, name, "") if _usable(value) else ("", name, "")
    return "", "", ""


def normalize_for_compare(dimension: str, value: Any) -> str:
    """diff 比较口径：数值只比数，文本去符号/空白。"""

    text = str(value or "").strip()
    if not text or text.lower() in _COMPARE_EMPTY:
        return ""
    if dimension in _NUMERIC_DIMENSIONS:
        match = re.search(r"-?\d+(?:\.\d+)?", text)
        if not match:
            return text
        return format_number(float(match.group(0)))
    cleaned = "".join(_clean_lines(text)) or text
    return re.sub(r"\s+", "", cleaned).replace("●", "").replace("○", "")


# ---------------------------------------------------------------------------
# 只读取数
# ---------------------------------------------------------------------------

def _connect():
    import psycopg2
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env.new-car")
    conn = psycopg2.connect(
        host=os.environ["NEW_CAR_PG_HOST"], port=os.environ["NEW_CAR_PG_PORT"],
        dbname=os.environ["NEW_CAR_PG_DATABASE"], user=os.environ["NEW_CAR_PG_USER"],
        password=os.environ["NEW_CAR_PG_PASSWORD"], connect_timeout=8,
    )
    conn.set_session(readonly=True, autocommit=True)
    return conn


def _load_snapshot(car_ids: list[str], models: list[str]) -> dict[str, Any]:
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute(
            f"select car_id, pz_name, pz_value, create_time from {DETAIL_TABLE} "
            "where car_id = any(%s)",
            (car_ids,),
        )
        rows_by_car: dict[str, dict[str, str]] = {}
        created_by_car: dict[str, str] = {}
        for car_id, pz_name, pz_value, created in cur.fetchall():
            rows_by_car.setdefault(str(car_id), {})[str(pz_name)] = str(pz_value or "")
            if created:
                created_by_car[str(car_id)] = max(
                    created_by_car.get(str(car_id), ""), str(created)[:10]
                )

        cur.execute(f"select car_id, model_name, type_name from {BASE_TABLE} where car_id = any(%s)",
                    (car_ids,))
        base = {str(car_id): {"model_name": model_name, "type_name": type_name}
                for car_id, model_name, type_name in cur.fetchall()}

        cur.execute(
            "select spec_id, series_name, spec_name, vehicle_class from "
            "miit.autohome_newcar_specs where spec_id = any(%s)",
            ([int(car_id) for car_id in car_ids if str(car_id).isdigit()],),
        )
        specs = {str(spec_id): {"series_name": series, "spec_name": spec, "vehicle_class": klass}
                 for spec_id, series, spec, klass in cur.fetchall()}

        cur.execute(
            f"select model, month, sales, imported_at from {SALES_TABLE} where model = any(%s)",
            (models,),
        )
        sales_history: dict[str, dict[str, dict[str, Any]]] = {}
        for model, month, volume, imported_at in cur.fetchall():
            sales_history.setdefault(str(model), {})[str(month)] = {
                "sales": int(volume or 0),
                "imported_at": str(imported_at)[:10] if imported_at else "",
            }
        return {
            "rows_by_car": rows_by_car,
            "created_by_car": created_by_car,
            "base": base,
            "specs": specs,
            "sales_history": sales_history,
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 单元格与证据
# ---------------------------------------------------------------------------

def _receipt(dimension: str, car_id: str) -> str:
    return f"MIIT-W1-{car_id}-{dimension}"


def _evidence(model: str, car_id: str, dimension: str, quote: str, as_of: str,
              tier: str = "P0", table: str = DETAIL_TABLE) -> dict[str, Any]:
    text = f"{dimension} {quote}（{table} car_id={car_id}）"
    return {
        "id": _receipt(dimension, car_id),
        "source": table,
        "source_name": "汽车之家参数页（库内）",
        "source_type": "structured",
        "source_kind": "structured",
        "tier": tier,
        "summary": text,
        "quote": text,
        "url": f"miit://ods_pz_detail_info/{car_id}",
        "published_at": as_of,
        "as_of": as_of,
        "retrieved_at": as_of,
        "verdict": "supported",
        "provenance_verified": True,
        "relevance": "有效证据",
        "entities": [model] if model else [],
    }


def _na_cell(model: str, spec: FieldSpec, category: str, detail: str) -> dict[str, Any]:
    reason = f"{category}：{detail}"
    return {
        "model": model, "dimension": spec.dimension, "value": "na", "unit": spec.unit,
        "status": "na", "receipt_id": "", "as_of": "",
        "evidence_origin": "miit", "measure_basis": spec.basis,
        "missing_reason": reason, "source_tier": "missing", "source_type": "missing",
        "note": reason,
    }


def build_parameter_cells(model: str, car_id: str, rows: dict[str, str],
                          as_of: str, match_error: str = "") -> tuple[dict[str, dict[str, Any]],
                                                                        list[dict[str, Any]]]:
    """按字段构造真源格；返回 {维度: cell} 与证据列表。"""

    cells: dict[str, dict[str, Any]] = {}
    evidence: list[dict[str, Any]] = []
    for spec in WAVE1_FIELDS:
        if match_error:
            cells[spec.dimension] = _na_cell(model, spec, MISSING_MODEL_UNMATCHED, match_error)
            continue
        value, used, extra = _build_value(spec, rows)
        if not value:
            present = [name for name in spec.pz_names if name in rows]
            if not spec.pz_names:
                cells[spec.dimension] = _na_cell(
                    model, spec, MISSING_FIELD_ABSENT, spec.note or "库内无该字段")
            elif not present:
                cells[spec.dimension] = _na_cell(
                    model, spec, MISSING_FIELD_ABSENT,
                    f"{DETAIL_TABLE} 无 {'/'.join(spec.pz_names)} 字段（car_id={car_id}）")
            else:
                raws = "；".join(f"{name}={rows.get(name)!r}" for name in present)
                cells[spec.dimension] = _na_cell(
                    model, spec, MISSING_VALUE_INVALID, f"字段存在但无可用值（{raws}）")
            continue

        note_bits = [
            f"库内回源｜{DETAIL_TABLE}｜car_id={car_id}",
            f"{used}={rows.get(used, value)}",
            f"记录时间 {as_of}",
        ]
        if extra:
            note_bits.append(extra)
        if spec.note:
            note_bits.append(spec.note)
        basis = "申报值" if "电耗" in spec.dimension else (used or spec.basis)
        cell = {
            "model": model, "dimension": spec.dimension, "value": value, "unit": spec.unit,
            "status": "confirmed", "receipt_id": _receipt(spec.dimension, car_id),
            "as_of": as_of, "evidence_origin": "miit", "measure_basis": basis,
            "missing_reason": "", "source_tier": "P0", "source_type": "structured",
            "note": "；".join(note_bits),
        }
        cells[spec.dimension] = cell
        evidence.append(_evidence(model, car_id, spec.dimension,
                                  f"{used or spec.basis} {rows.get(used, value)}", as_of))
    return cells, evidence


def build_sales_cell(model: str, period: str, sales_row: dict[str, Any] | None,
                     match_error: str = "") -> tuple[dict[str, Any], dict[str, Any] | None]:
    spec = FieldSpec(SALES_DIMENSION, "辆", (), "sales", "retail_inferred")
    if match_error or not sales_row:
        detail = match_error or f"{SALES_TABLE} 在 {period} 无 {model} 记录（检索词：model={model}）"
        return _na_cell(model, spec, MISSING_MODEL_UNMATCHED, detail), None
    volume = int(sales_row.get("sales") or 0)
    imported = str(sales_row.get("imported_at") or "")
    batch = imported.replace("-", "") if imported else "unknown"
    digest = hashlib.sha256(model.encode("utf-8")).hexdigest()[:6]
    receipt = f"R-DBSALES-XL-xl16888-{batch}-{digest}-{period}"
    note = (f"库内数据｜{SALES_TABLE}｜retail_inferred（第三方推定零售，非上险）"
            f"｜批次 xl16888-{batch}｜最新月 {period}")
    cell = {
        "model": model, "dimension": SALES_DIMENSION, "value": str(volume), "unit": "辆",
        "status": "single_source", "receipt_id": receipt, "as_of": period,
        "evidence_origin": "miit", "measure_basis": "retail_inferred",
        "missing_reason": "", "source_tier": "P1", "source_type": "structured",
        "note": note,
    }
    evidence = {
        "id": receipt,
        "source": SALES_TABLE,
        "source_name": "车主之家销量榜（第三方聚合，146 库内）",
        "source_type": "structured",
        "source_kind": "structured",
        "tier": "P1",
        "summary": f"{model} {period} 月销量 {volume} 辆（retail_inferred）",
        "quote": f"{model} {period} 月销量 {volume} 辆",
        "url": "",
        "published_at": imported,
        "as_of": period,
        "retrieved_at": imported,
        "verdict": "supported",
        "provenance_verified": True,
        "relevance": "有效证据",
        "entities": [model],
    }
    return cell, evidence


def fetch_wave1(pool, period: str = "2026-10") -> dict[str, Any]:
    """读取池内全部车型的波1真源，返回 ``{models: {model: {dim: cell}}, evidence, meta}``。"""

    members = list(pool.members)
    car_ids = [str(member.car_id) for member in members if member.car_id]
    snapshot = _load_snapshot(car_ids, [member.name for member in members])
    payload: dict[str, Any] = {"models": {}, "evidence": [], "meta": {
        "period": period,
        "source_tables": [DETAIL_TABLE, BASE_TABLE, "miit.autohome_newcar_specs", SALES_TABLE],
        "read_only": True,
        "generated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "fields": list(WAVE1_DIMENSIONS),
    }}
    for member in members:
        car_id = str(member.car_id)
        if not car_id:
            match_error = f"{member.name} 未提供 car_id，无法在 {DETAIL_TABLE} 匹配款型"
        elif car_id not in snapshot["base"]:
            match_error = (f"car_id={car_id} 不在 {BASE_TABLE}（{len(snapshot['base'])} 个命中款型）")
        else:
            matched = snapshot["base"][car_id]
            as_of = snapshot["created_by_car"].get(car_id, "")
            cells, evidence = build_parameter_cells(
                member.name, car_id, snapshot["rows_by_car"].get(car_id) or {}, as_of)
            sales_cell, sales_ev = build_sales_cell(
                member.name, period,
                (snapshot["sales_history"].get(member.name) or {}).get(period))
            cells[SALES_DIMENSION] = sales_cell
            if sales_ev:
                evidence.append(sales_ev)
            payload["models"][member.name] = cells
            payload["evidence"].extend(evidence)
            payload["meta"].setdefault("matched", {})[member.name] = {
                "car_id": car_id,
                "model_name": matched.get("model_name"),
                "type_name": matched.get("type_name"),
                "spec": snapshot["specs"].get(car_id, {}),
                "fields": len(snapshot["rows_by_car"].get(car_id) or {}),
            }
            continue
        cells, _ = build_parameter_cells(member.name, car_id, {}, "", match_error=match_error)
        cells[SALES_DIMENSION] = build_sales_cell(
            member.name, period,
            (snapshot["sales_history"].get(member.name) or {}).get(period))[0]
        payload["models"][member.name] = cells
        payload["meta"].setdefault("unmatched", {})[member.name] = match_error
    payload["meta"]["sales_history"] = {
        model: {month: dict(row) for month, row in months.items()}
        for model, months in snapshot["sales_history"].items()
    }
    return payload


_SALES_ROW_RE = re.compile(r"^(?P<model>.+?)\s(?P<month>\d{4}-\d{2})\s月销量\s(?P<volume>\d+)\s辆$")


def _history_evidence(model: str, month: str, volume: int, imported: str) -> dict[str, Any]:
    digest = hashlib.sha256(model.encode("utf-8")).hexdigest()[:6]
    batch = imported.replace("-", "") or "unknown"
    receipt = f"R-DBSALES-XL-xl16888-{batch}-{digest}-{month}"
    return {
        "id": receipt,
        "source": SALES_TABLE,
        "source_name": "车主之家销量榜（第三方聚合，146 库内）",
        "source_type": "structured",
        "source_kind": "structured",
        "tier": "P1",
        "summary": f"{model} {month} 月销量 {volume} 辆（retail_inferred）",
        "quote": f"{model} {month} 月销量 {volume} 辆",
        "url": "",
        "published_at": imported,
        "as_of": month,
        "retrieved_at": imported,
        "verdict": "supported",
        "provenance_verified": True,
        "relevance": "有效证据",
        "entities": [model],
    }


def rewrite_source_index(source_index: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """把来源索引里的 xl16888 行改标到 146 表与真源回执，避免索引与矩阵格互相打架。"""

    rows = source_index.get("rows") if isinstance(source_index, dict) else source_index
    history = payload["meta"].get("sales_history") or {}
    known_ids = {str(item.get("id")) for item in payload.get("evidence") or []}
    kept: list[dict[str, Any]] = []
    rewritten = 0
    dropped = 0
    for row in rows or []:
        if not isinstance(row, dict) or "xl16888" not in str(row.get("source_id") or "").lower():
            kept.append(row)
            continue
        match = _SALES_ROW_RE.match(str(row.get("value") or ""))
        if not match:
            kept.append(row)
            continue
        model, month = match.group("model"), match.group("month")
        entry = (history.get(model) or {}).get(month)
        if not entry:
            dropped += 1
            continue
        imported = str(entry.get("imported_at") or "")
        digest = hashlib.sha256(model.encode("utf-8")).hexdigest()[:6]
        batch = imported.replace("-", "") or "unknown"
        receipt = f"R-DBSALES-XL-xl16888-{batch}-{digest}-{month}"
        row.update({
            "source_id": SALES_TABLE,
            "basis": "零售（retail_inferred）",
            "value": f"{model} {month} 月销量 {int(entry.get('sales') or 0)} 辆",
            "receipt_or_url": receipt,
        })
        kept.append(row)
        rewritten += 1
        if receipt not in known_ids:
            payload["evidence"].append(
                _history_evidence(model, month, int(entry.get("sales") or 0), imported))
            known_ids.add(receipt)

    payload["meta"]["source_index"] = {"rewritten": rewritten, "dropped": dropped}
    result = dict(source_index) if isinstance(source_index, dict) else {}
    result["rows"] = kept
    if isinstance(source_index, dict) and isinstance(source_index.get("count"), int):
        result["count"] = len(kept)
    return result


# ---------------------------------------------------------------------------
# 替换 fixtures 矩阵
# ---------------------------------------------------------------------------

def _receipt_ids(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    text = str(value or "").strip()
    return [text] if text else []


def _remap_so_what(matrix: dict[str, Any], old_receipts: dict[tuple[str, str], list[str]],
                   live: dict[str, dict[str, dict[str, Any]]]) -> None:
    """把 So What 里指向旧快照回执的编号换成真源回执（旧编号已不在格子上）。"""

    old_to_new: dict[str, str] = {}
    for (model, dimension), ids in old_receipts.items():
        replacement = str((live.get(model) or {}).get(dimension, {}).get("receipt_id") or "")
        for rid in ids:
            if replacement:
                old_to_new[rid] = replacement
    current = {
        rid
        for cell in matrix.get("cells") or [] if isinstance(cell, dict)
        for rid in _receipt_ids(cell.get("receipt_id"))
    }
    for entry in matrix.get("so_what") or []:
        if not isinstance(entry, dict):
            continue
        remapped: list[str] = []
        for rid in _receipt_ids(entry.get("evidence_receipt_ids")):
            target = old_to_new.get(rid, rid)
            if target in current and target not in remapped:
                remapped.append(target)
        if remapped:
            entry["evidence_receipt_ids"] = remapped


def _prune_resolved_gaps(matrix: dict[str, Any], live: dict[str, dict[str, dict[str, Any]]]) -> None:
    """波1已补齐的维度不再留在 gaps 里（避免“月销量全 na”这类过时说明）。"""

    models = list(live.keys())
    full = {
        dimension for dimension in WAVE1_DIMENSIONS
        if models and all(
            str(live[model][dimension].get("status") or "") not in ("na", "missing")
            for model in models
        )
    }
    gaps = matrix.get("gaps")
    if not isinstance(gaps, list):
        return
    kept: list[str] = []
    for gap in gaps:
        text = str(gap)
        if any(dimension in text and dimension in full for dimension in WAVE1_DIMENSIONS):
            continue
        kept.append(gap)
    matrix["gaps"] = kept


def apply_wave1(matrix: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """就地替换矩阵里的参数/销量格（保留其它维度），返回替换统计。"""

    live = payload["models"]
    old_receipts: dict[tuple[str, str], list[str]] = {}
    for cell in matrix.get("cells") or []:
        if not isinstance(cell, dict):
            continue
        key = (str(cell.get("model") or ""), str(cell.get("dimension") or ""))
        if key[1] in WAVE1_DIMENSIONS:
            bucket = old_receipts.setdefault(key, [])
            for rid in _receipt_ids(cell.get("receipt_id")):
                if rid not in bucket:
                    bucket.append(rid)

    updated = 0
    touched: dict[tuple[str, str], int] = {}
    for cell in matrix.get("cells") or []:
        if not isinstance(cell, dict):
            continue
        key = (str(cell.get("model") or ""), str(cell.get("dimension") or ""))
        replacement = (live.get(key[0]) or {}).get(key[1])
        if replacement is None:
            continue
        cell.update(json.loads(json.dumps(replacement, ensure_ascii=False)))
        updated += 1
        touched[key] = touched.get(key, 0) + 1

    added = 0
    existing = {
        (str(cell.get("model") or ""), str(cell.get("dimension") or ""))
        for cell in matrix.get("cells") or [] if isinstance(cell, dict)
    }
    for model, dims in live.items():
        for dimension in WAVE1_DIMENSIONS:
            if (model, dimension) in existing:
                continue
            matrix.setdefault("cells", []).append(
                json.loads(json.dumps(dims[dimension], ensure_ascii=False)))
            added += 1

    evidence = matrix.setdefault("evidence", [])
    ids = {str(item.get("id")) for item in evidence if isinstance(item, dict)}
    for item in payload.get("evidence") or []:
        if str(item.get("id")) not in ids:
            evidence.append(item)
            ids.add(str(item.get("id")))

    matrix["wave1_live"] = {
        **payload.get("meta", {}),
        "cells_updated": updated,
        "cells_added": added,
        "pairs_updated": len(touched),
    }
    _remap_so_what(matrix, old_receipts, live)
    _prune_resolved_gaps(matrix, live)
    return {"cells_updated": updated, "cells_added": added, "pairs_updated": len(touched)}


# ---------------------------------------------------------------------------
# 按格 diff
# ---------------------------------------------------------------------------

def _baseline_index(matrix: dict[str, Any], models: list[str]) -> dict[tuple[str, str], list[dict[str, Any]]]:
    wanted = {(model, dim) for model in models for dim in WAVE1_DIMENSIONS}
    index: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for cell in matrix.get("cells") or []:
        if not isinstance(cell, dict):
            continue
        key = (str(cell.get("model") or ""), str(cell.get("dimension") or ""))
        if key in wanted:
            index.setdefault(key, []).append(cell)
    return index


def _cell_view(cell: dict[str, Any]) -> dict[str, Any]:
    return {
        "value": cell.get("value"),
        "status": cell.get("status"),
        "receipt_id": cell.get("receipt_id"),
        "as_of": cell.get("as_of"),
        "source_tier": cell.get("source_tier"),
        "note": cell.get("note"),
    }


def _missing_category(reason: Any) -> str:
    text = str(reason or "")
    for category in (MISSING_MODEL_UNMATCHED, MISSING_FIELD_ABSENT, MISSING_VALUE_INVALID):
        if text.startswith(category):
            return category
    return "未分类"


def build_wave1_diff(baseline: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """fixtures 基线 vs 真源：逐 (车型, 维度) 格比较并分类。"""

    models = list(payload["models"].keys())
    base_index = _baseline_index(baseline, models)
    live = payload["models"]
    cells: list[dict[str, Any]] = []
    counts = {
        "pairs_total": 0, "value_changed": 0, "na_to_value": 0, "value_to_na": 0,
        "added": 0, "same_value": 0, "same_after_normalize": 0, "still_missing": 0,
    }
    missing_counts: dict[str, int] = {}
    value_to_na_cells: list[dict[str, Any]] = []
    changed_cells: list[dict[str, Any]] = []

    for model in models:
        for dimension in WAVE1_DIMENSIONS:
            counts["pairs_total"] += 1
            baseline_cells = base_index.get((model, dimension), [])
            live_cell = live[model][dimension]
            live_value = normalize_for_compare(dimension, live_cell.get("value"))
            base_values = [str(cell.get("value") or "") for cell in baseline_cells]
            base_norms = [normalize_for_compare(dimension, value) for value in base_values]
            base_any = any(base_norms)
            live_na = str(live_cell.get("status") or "") in ("na", "missing")

            if not baseline_cells:
                change = "新增格"
            elif live_na and not base_any:
                change = "仍缺"
            elif live_na and base_any:
                change = "由有转缺"
            elif not live_na and not base_any:
                change = "由缺转有"
            elif live_value in base_norms:
                change = "值相同"
                raw_values = {str(v).strip() for v in base_values if str(v).strip()}
                if raw_values != {str(live_cell.get("value") or "").strip()}:
                    change = "值相同（写法归一）"
            else:
                change = "值变化"

            if change == "值变化":
                counts["value_changed"] += 1
            elif change == "由缺转有":
                counts["na_to_value"] += 1
            elif change == "由有转缺":
                counts["value_to_na"] += 1
            elif change == "新增格":
                counts["added"] += 1
            elif change == "值相同":
                counts["same_value"] += 1
            elif change == "值相同（写法归一）":
                counts["same_after_normalize"] += 1
            else:
                counts["still_missing"] += 1

            category = ""
            if live_na:
                category = _missing_category(live_cell.get("missing_reason"))
                missing_counts[category] = missing_counts.get(category, 0) + 1

            entry = {
                "model": model,
                "dimension": dimension,
                "change": change,
                "baseline_cells": len(baseline_cells),
                "baseline_values": sorted(set(v for v in base_values if str(v).strip())),
                "baseline_status": [cell.get("status") for cell in baseline_cells],
                "live_value": live_cell.get("value"),
                "live_status": live_cell.get("status"),
                "live_receipt": live_cell.get("receipt_id"),
                "live_basis": live_cell.get("measure_basis"),
                "live_note": live_cell.get("note"),
                "live_missing_reason": live_cell.get("missing_reason"),
                "missing_category": category,
                "source_changed": bool(baseline_cells) and all(
                    str(cell.get("receipt_id") or "") != str(live_cell.get("receipt_id") or "")
                    for cell in baseline_cells),
            }
            cells.append(entry)
            if change in ("值变化", "由缺转有", "由有转缺", "新增格"):
                changed_cells.append({"model": model, "dimension": dimension, "change": change})
            if change == "由有转缺":
                value_to_na_cells.append(entry)

    coverage = []
    for dimension in WAVE1_DIMENSIONS:
        denominator = len(models)
        with_value = sum(
            1 for model in models
            if str(live[model][dimension].get("status") or "") not in ("na", "missing")
            and str(live[model][dimension].get("value") or "").strip().lower()
            not in ("", "na")
        )
        coverage.append({
            "dimension": dimension,
            "denominator": denominator,
            "with_value": with_value,
            "hit_rate": round(with_value / denominator, 4) if denominator else 0.0,
        })

    with_value_total = sum(item["with_value"] for item in coverage)
    denominator_total = sum(item["denominator"] for item in coverage)
    return {
        "rule": ("按 (车型, 维度) 格对照：fixtures 快照 vs 146 库真源；"
                 "数值只比数、文本去符号空白；由有转缺必须带缺失原因分类"),
        "period": payload["meta"].get("period"),
        "fields": list(WAVE1_DIMENSIONS),
        "field_count": len(WAVE1_DIMENSIONS),
        "models": models,
        "coverage": {
            "cells_with_value": with_value_total,
            "cells_denominator": denominator_total,
            "hit_rate": round(with_value_total / denominator_total, 4) if denominator_total else 0.0,
            "per_field": coverage,
        },
        "changes": counts,
        "changed_cells_total": len(changed_cells),
        "changed_cells": changed_cells,
        "value_to_na": value_to_na_cells,
        "missing_reasons": missing_counts,
        "cells": cells,
        "source_meta": payload.get("meta", {}),
    }
