# -*- coding: utf-8 -*-
"""款型字段的幂等回填：把人工回源补过的格固化成可重放步骤。

背景：2026-12-12 轮次里，N7 款型指导价、四车仪表屏/语音、N7 车机系统、A06 HUD
等格是手工 patch 进 ``runtime/`` 下的 ``benchmark-matrix.json`` 的。``runtime/``
被 git 忽略，矩阵一旦重建这些补数就会丢——等于没修。

本模块把补数改成“DB → 格”的确定性映射，由 ``utils.benchmark_matrix_writer.write_matrix``
在每次落盘前自动执行，因此重建后无需任何人记得手工补：

- 覆盖字段：指导价、仪表屏、语音、车机系统、HUD、芯片总算力、辅助驾驶芯片（7 类）；
- 只写两类格：空值/``na``/``missing`` 的格，以及已经属于 ``MIIT-PZ-*`` 家族的格；
  其它来源（如 ``RCPT-COCKPIT-*``、``DAG-EV-*``）的既有取值一律不动；
- 同一 DB 状态下重复执行结果一致：值与回执 ID 由 ``car_id + 字段名`` 决定，
  证据按 ID 去重，不追加重复条目；
- DB 不可用时静默跳过（不阻断重建），同一进程内不重试。

单独使用（不带 ``--write`` 时只打印将要写入的格）::

    ..\\Scripts\\python.exe -B scripts/backfill_matrix_fields.py --matrix <矩阵路径>
    ..\\Scripts\\python.exe -B scripts/backfill_matrix_fields.py --car-id 79283 --field 厂商指导价
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 四车联调口径的款型 car_id；调用方可用 car_ids 参数覆盖或扩充。
CAR_IDS: dict[str, str] = {
    "Ray7": "79413",
    "银河TT": "78854",
    "长安启源A06": "79410",
    "日产N7": "79283",
}

_SOURCE_TABLE = "miit.ods_pz_detail_info"
_EMPTY_VALUES = {"", "na", "—", "-", "none", "null"}

# 同一进程内 DB 不可用后不再重试，避免每次落盘都等连接超时。
_DB_DISABLED = False


def _clean(raw: Any) -> list[str]:
    """把 pz_value 归一成去符号的行列表（去掉 ●/○ 与“计算器”后缀）。"""

    lines: list[str] = []
    for line in str(raw or "").replace("\r", "").split("\n"):
        text = line.strip().lstrip("●○").strip()
        if not text or text == "计算器":
            continue
        lines.append(text)
    return lines


def _build_guide(rows: dict[str, tuple[str, str]]) -> tuple[str, str] | None:
    if "厂商指导价(元)" not in rows:
        return None
    raw, _ = rows["厂商指导价(元)"]
    lines = _clean(raw)
    if not lines:
        return None
    text = lines[0].replace("万", "").strip()
    try:
        value = f"{float(text):.2f}".rstrip("0").rstrip(".")
    except ValueError:
        return None
    return value, f"厂商指导价(元) {value}万"


def _build_screen(rows: dict[str, tuple[str, str]]) -> tuple[str, str] | None:
    if "液晶仪表尺寸" not in rows:
        return None
    lines = _clean(rows["液晶仪表尺寸"][0])
    if not lines or lines[0] in _EMPTY_VALUES:
        return None
    value = lines[0]
    return value, f"液晶仪表尺寸 {value}"


def _build_voice(rows: dict[str, tuple[str, str]]) -> tuple[str, str] | None:
    if "语音识别控制系统" not in rows:
        return None
    items = _clean(rows["语音识别控制系统"][0])
    if not items:
        return None
    region = ""
    if "语音分区域唤醒识别" in rows:
        region = "".join(_clean(rows["语音分区域唤醒识别"][0]))
    outdoor = "车外语音交互" in rows and "●" in str(rows["车外语音交互"][0])
    value = "语音识别控制系统：" + "/".join(items)
    if region:
        value += f"（{region}唤醒" + ("，支持车外语音" if outdoor else "") + "）"
    quote = f"语音识别控制系统 {'/'.join(items)}"
    if region:
        quote += f"；语音分区域唤醒识别 {region}" + ("；车外语音交互 ●" if outdoor else "")
    return value, quote


def _build_os(rows: dict[str, tuple[str, str]]) -> tuple[str, str] | None:
    if "车载智能系统" not in rows:
        return None
    lines = _clean(rows["车载智能系统"][0])
    if not lines or lines[0] in _EMPTY_VALUES:
        return None
    value = lines[0]
    return value, f"车载智能系统 {value}"


def _build_hud(rows: dict[str, tuple[str, str]]) -> tuple[str, str] | None:
    if "HUD抬头显示" in rows:
        lines = _clean(rows["HUD抬头显示"][0])
        if lines and lines[0] not in _EMPTY_VALUES:
            return lines[0], f"HUD抬头显示 {lines[0]}"
    flags = [
        "".join(_clean(rows[name][0]))
        for name in ("AR-HUD增强现实抬头显示", "HUD抬头尺寸")
        if name in rows
    ]
    if flags and all(flag in _EMPTY_VALUES for flag in flags):
        return "无", "HUD抬头显示 -（无此配置）；HUD抬头尺寸 -"
    return None


def _build_tops(rows: dict[str, tuple[str, str]]) -> tuple[str, str] | None:
    if "芯片总算力" not in rows:
        return None
    lines = _clean(rows["芯片总算力"][0])
    if not lines or lines[0] in _EMPTY_VALUES:
        return None
    text = lines[0].replace("TOPS", "").strip()
    return text, f"芯片总算力 {lines[0]}"


def _build_chip(rows: dict[str, tuple[str, str]]) -> tuple[str, str] | None:
    if "辅助驾驶芯片" not in rows:
        return None
    lines = _clean(rows["辅助驾驶芯片"][0])
    if not lines or lines[0] in _EMPTY_VALUES:
        return None
    value = lines[0]
    return value, f"辅助驾驶芯片 {value}"


@dataclass(frozen=True)
class ManualField:
    """一个款型字段的回填规则。"""

    dimension: str
    receipt_label: str
    pz_names: tuple[str, ...]
    unit: str
    basis: str
    builder: Callable[[dict[str, tuple[str, str]]], tuple[str, str] | None]
    # True：已属于 MIIT-PZ 家族的格允许按 DB 刷新；False：只补空值格。
    refresh_family: bool = True


MANUAL_FIELDS: tuple[ManualField, ...] = (
    ManualField("指导价", "厂商指导价", ("厂商指导价(元)",), "万元", "厂商指导价", _build_guide),
    ManualField("仪表屏", "仪表屏", ("液晶仪表尺寸", "全液晶仪表盘"), "英寸", "液晶仪表尺寸", _build_screen),
    ManualField("语音", "语音", ("语音识别控制系统", "语音分区域唤醒识别", "车外语音交互"),
                "", "语音识别控制系统/分区域唤醒", _build_voice),
    ManualField("车机系统", "车机系统", ("车载智能系统",), "", "车载智能系统", _build_os),
    ManualField("HUD", "HUD", ("HUD抬头显示", "AR-HUD增强现实抬头显示", "HUD抬头尺寸"),
                "", "HUD抬头显示", _build_hud),
    ManualField("芯片总算力", "芯片总算力", ("芯片总算力",), "TOPS", "芯片总算力",
                _build_tops, refresh_family=False),
    ManualField("辅助驾驶芯片", "辅助驾驶芯片", ("辅助驾驶芯片",), "", "辅助驾驶芯片",
                _build_chip, refresh_family=False),
)

FIELDS_BY_DIMENSION = {spec.dimension: spec for spec in MANUAL_FIELDS}
PZ_NAMES: tuple[str, ...] = tuple(
    sorted({name for spec in MANUAL_FIELDS for name in spec.pz_names})
)


def _connect():
    import psycopg2
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env.new-car")
    conn = psycopg2.connect(
        host=os.environ["NEW_CAR_PG_HOST"], port=os.environ["NEW_CAR_PG_PORT"],
        dbname=os.environ["NEW_CAR_PG_DATABASE"], user=os.environ["NEW_CAR_PG_USER"],
        password=os.environ["NEW_CAR_PG_PASSWORD"], connect_timeout=3,
    )
    conn.set_session(readonly=True, autocommit=True)
    return conn


def load_miit_fields(car_ids: list[str]) -> dict[str, dict[str, tuple[str, str]]]:
    """按 car_id 读取回填所需字段：``{car_id: {pz_name: (raw_value, as_of)}}``。"""

    if not car_ids:
        return {}
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute(
            f"select car_id, pz_name, pz_value, create_time from {_SOURCE_TABLE} "
            "where car_id = any(%s) and pz_name = any(%s)",
            (list(car_ids), list(PZ_NAMES)),
        )
        rows: dict[str, dict[str, tuple[str, str]]] = {}
        for car_id, pz_name, pz_value, created in cur.fetchall():
            as_of = str(created)[:10] if created else ""
            rows.setdefault(str(car_id), {})[str(pz_name)] = (str(pz_value or ""), as_of)
        return rows
    finally:
        conn.close()


def default_provider(car_ids: list[str]) -> dict[str, dict[str, tuple[str, str]]]:
    """默认 DB 提供者；不可用时静默跳过，不阻断矩阵重建。"""

    global _DB_DISABLED
    if _DB_DISABLED or os.environ.get("BENCHMARK_MANUAL_BACKFILL", "").lower() in {"0", "off"}:
        return {}
    try:
        return load_miit_fields(car_ids)
    except Exception:  # noqa: BLE001 - 重建不能因数据库不可达而失败
        _DB_DISABLED = True
        return {}


def build_cell(
    model: str, car_id: str, dimension: str, rows: dict[str, tuple[str, str]],
) -> dict[str, Any] | None:
    """构造单个回填格（不修改矩阵）；字段在 DB 无值时返回 None。"""

    spec = FIELDS_BY_DIMENSION.get(dimension)
    if spec is None or not rows:
        return None
    built = spec.builder(rows)
    if built is None:
        return None
    value, quote = built
    as_of = next(
        (rows[name][1] for name in spec.pz_names if name in rows and rows[name][1]), ""
    )
    receipt = f"MIIT-PZ-{car_id}-{spec.receipt_label}"
    return {
        "model": model,
        "dimension": dimension,
        "value": value,
        "unit": spec.unit,
        "status": "confirmed",
        "receipt_id": receipt,
        "as_of": as_of,
        "evidence_origin": "miit",
        "measure_basis": spec.basis,
        "missing_reason": "",
        "source_tier": "P0",
        "source_type": "structured",
        "note": (
            f"库内回源｜{_SOURCE_TABLE}｜car_id={car_id}｜{quote}｜记录时间 {as_of}"
        ),
    }


def evidence_for(
    model: str, car_id: str, dimension: str, rows: dict[str, tuple[str, str]],
) -> dict[str, Any] | None:
    cell = build_cell(model, car_id, dimension, rows)
    if cell is None:
        return None
    spec = FIELDS_BY_DIMENSION[dimension]
    _, quote = spec.builder(rows)  # type: ignore[misc]
    # 证据文本必须以维度名开头：台账的槽位校验按「维度关键字」匹配（仪表屏/车机系统等）。
    text = f"{dimension} {quote}（{_SOURCE_TABLE} car_id={car_id}）"
    return {
        "id": cell["receipt_id"],
        "source": _SOURCE_TABLE,
        "source_name": "汽车之家参数页（库内）",
        "source_type": "structured",
        "source_kind": "structured",
        "tier": "P0",
        "summary": text,
        "quote": text,
        "url": f"miit://ods_pz_detail_info/{car_id}",
        "published_at": cell["as_of"],
        "verdict": "supported",
        "provenance_verified": True,
        "relevance": "有效证据",
        "entities": [model] if model else [],
    }


def _ensure_evidence(matrix: dict[str, Any], item: dict[str, Any], *, refresh: bool = False) -> None:
    evidence = matrix.get("evidence")
    if not isinstance(evidence, list):
        evidence = matrix["evidence"] = []
    for existing in evidence:
        if not isinstance(existing, dict) or str(existing.get("id")) != str(item.get("id")):
            continue
        entities = existing.setdefault("entities", [])
        for name in item.get("entities") or []:
            if name not in entities:
                entities.append(name)
        if refresh and str(existing.get("summary") or "") != str(item.get("summary") or ""):
            # 值被回填刷新时，证据文本同步到同一份原始字段，避免“值有、证据不支撑”。
            existing["summary"] = item["summary"]
            existing["quote"] = item["quote"]
            existing["published_at"] = item.get("published_at") or existing.get("published_at")
        return
    evidence.append(item)


def _needs_fill(cell: dict[str, Any], spec: ManualField, value: str, receipt: str) -> bool:
    existing = str(cell.get("value") or "").strip()
    status = str(cell.get("status") or "").strip().lower()
    if existing.lower() in _EMPTY_VALUES:
        existing = ""
    if existing == value and str(cell.get("receipt_id") or "") == receipt:
        return False  # 已是同一结论：不动 note / 证据，保持幂等
    if existing and str(cell.get("receipt_id") or "").startswith("MIIT-PZ-"):
        return True  # 本家族格按 DB 刷新
    if spec.refresh_family and existing and status not in ("na", "missing"):
        return False  # 其它来源的既有取值不动
    if not spec.refresh_family and existing and status not in ("na", "missing"):
        return False
    return True


def apply_manual_backfill(
    matrix: dict[str, Any],
    *,
    provider: Callable[[list[str]], dict[str, dict[str, tuple[str, str]]]] | None = None,
    car_ids: dict[str, str] | None = None,
) -> dict[str, Any]:
    """就地回填矩阵；返回 ``{filled, unchanged, skipped, cells:[...]}`` 审计摘要。"""

    mapping = dict(CAR_IDS)
    if car_ids:
        mapping.update(car_ids)
    models = [
        str(cell.get("model") or "")
        for cell in matrix.get("cells") or []
        if isinstance(cell, dict)
    ]
    targets = {model: mapping[model] for model in models if model in mapping}
    summary: dict[str, Any] = {
        "filled": 0, "unchanged": 0, "skipped": 0, "cells": [],
    }
    if not targets:
        summary["status"] = "skipped"
        summary["reason"] = "矩阵内没有可回填的车型（无 car_id 映射）"
        return summary

    rows_by_car = (provider or default_provider)(sorted(set(targets.values()))) or {}
    summary["provider_cars"] = sorted(set(targets.values()))
    for cell in matrix.get("cells") or []:
        if not isinstance(cell, dict):
            continue
        model = str(cell.get("model") or "")
        car_id = targets.get(model)
        if not car_id:
            continue
        spec = FIELDS_BY_DIMENSION.get(str(cell.get("dimension") or ""))
        if spec is None:
            continue
        built = build_cell(model, car_id, spec.dimension, rows_by_car.get(car_id) or {})
        if built is None:
            summary["skipped"] += 1
            continue
        if not _needs_fill(cell, spec, built["value"], built["receipt_id"]):
            summary["unchanged"] += 1
            continue
        before = {key: cell.get(key) for key in ("value", "status", "receipt_id")}
        cell.pop("partial_missing", None)
        cell.update(built)
        evidence = evidence_for(model, car_id, spec.dimension, rows_by_car.get(car_id) or {})
        if evidence:
            _ensure_evidence(matrix, evidence, refresh=True)
        summary["filled"] += 1
        summary["cells"].append({
            "model": model, "dimension": spec.dimension,
            "before": before, "after": cell["value"], "receipt": cell["receipt_id"],
        })
    return summary


def backfill_file(
    path: str | Path,
    *,
    provider: Callable[[list[str]], dict[str, dict[str, tuple[str, str]]]] | None = None,
    write: bool = False,
) -> dict[str, Any]:
    """对已有矩阵文件执行回填；``write=True`` 时经唯一写入口落盘。"""

    target = Path(path)
    raw = target.read_bytes()
    encoding = "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"
    matrix = json.loads(raw.decode(encoding))
    summary = apply_manual_backfill(matrix, provider=provider)
    summary["path"] = str(target)
    if write and summary.get("filled"):
        from utils.benchmark_matrix_writer import write_matrix

        write_matrix(target, matrix, encoding=encoding)
        summary["written"] = True
    else:
        summary["written"] = False
    return summary
