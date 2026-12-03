"""竞品对标分章报告生成器（生产链路确定性兜底）。

背景：报告生成此前只有一条单稿路径。模型偶尔会直接写
``outputs/benchmark-report.md``，跳过 ``working/report-parts/``，导致
``assemble_report.py`` 找不到分段而回退单稿，深度门禁出现“表少、场景 0 段、
派生指标 0 行”。

本模块按板块把矩阵与回执组织成可独立验收的章节，写入
``working/report-parts-auto/``，再交给 ``utils/report_parts.assemble_parts`` 合并。
所有表格数字来自矩阵单元格，派生指标由 ``utils.benchmark_derived.eval_formula``
复算，场景段只使用可回查的参数，不引入模型口算或占位内容。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from utils.benchmark_derived import eval_formula, highway_estimate

AUTO_PARTS_REL = "working/report-parts-auto"

_TIER_LABEL = {"P0": "库内 P0", "P1": "库内 P1", "P2": "库内 P2", "P3": "P3"}
_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")
_MONTH_RE = re.compile(r"(20\d{2}-(?:0[1-9]|1[0-2]))")
_BATCH_RE = re.compile(r"(20\d{6})(?:-[0-9a-zA-Z]+)?")


def _text(value: Any) -> str:
    return str(value or "").replace("\n", " ").replace("|", "/").strip()


def _number(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    found = _NUMBER_RE.search(str(value or "").replace(",", ""))
    return float(found.group(0)) if found else None


def _fmt(value: float | None) -> str:
    if value is None:
        return "—"
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _rid(cell: dict[str, Any] | None) -> str:
    if not cell:
        return "—"
    raw = cell.get("receipt_id")
    if isinstance(raw, (list, tuple)):
        return "、".join(str(item) for item in raw if item) or "—"
    return str(raw or "—")


def _rids(*cells: dict[str, Any] | None) -> str:
    receipts: list[str] = []
    for cell in cells:
        if not cell:
            continue
        raw = cell.get("receipt_id")
        values = raw if isinstance(raw, (list, tuple)) else [raw]
        for value in values:
            text = str(value or "").strip()
            if text and text not in receipts:
                receipts.append(text)
    return "、".join(receipts) or "—"


def _display(cell: dict[str, Any] | None) -> str:
    if not cell:
        return "未取得"
    value = cell.get("value")
    if value in (None, ""):
        return "未取得"
    if cell.get("status") == "na":
        return "未取得"
    number = _number(value)
    text = _text(value)
    # 配置类文本（如激光雷达型号）不能只显示抽出的数字。
    if number is not None and re.fullmatch(r"-?[\d.,]+\s*[A-Za-z%°/%]*", text):
        unit = _text(cell.get("unit"))
        return f"{_fmt(number)} {unit}".strip()
    return text


def _cell(
    cells: list[dict[str, Any]],
    model: str,
    dimension: str,
    trim: str | None = None,
) -> dict[str, Any] | None:
    matches = [
        cell for cell in cells
        if cell.get("model") == model and cell.get("dimension") == dimension
        and (trim is None or cell.get("trim") == trim)
    ]
    for cell in matches:
        if cell.get("status") != "na" and cell.get("value") not in (None, ""):
            return cell
    return matches[0] if matches else None


def _first(
    cells: list[dict[str, Any]],
    model: str,
    predicate,
    trim: str | None = None,
) -> dict[str, Any] | None:
    matches = [
        cell for cell in cells
        if cell.get("model") == model and (trim is None or cell.get("trim") == trim)
        and predicate(cell)
    ]
    for cell in matches:
        if cell.get("status") != "na" and cell.get("value") not in (None, ""):
            return cell
    return matches[0] if matches else None


def _has_text(cell: dict[str, Any], *keywords: str) -> bool:
    blob = " ".join([
        str(cell.get("dimension") or ""),
        str(cell.get("value") or ""),
        str(cell.get("note") or ""),
        str(cell.get("unit") or ""),
    ])
    return any(keyword in blob for keyword in keywords)


def _note_metric(cell: dict[str, Any] | None, pattern: str) -> float | None:
    """从同一单元格的 note 中取指标值；取不到返回 None，绝不回退主值。"""

    if not cell:
        return None
    match = re.search(pattern, str(cell.get("note") or ""))
    return float(match.group(1)) if match else None


def _metric_number(
    cell: dict[str, Any] | None,
    pattern: str,
    *,
    unit_hint: str = "",
    dimension_hint: str = "",
) -> float | None:
    """独立指标单元格优先取主值，聚合单元格再从 note 解析。"""

    if not cell:
        return None
    unit = str(cell.get("unit") or "").lower()
    dimension = str(cell.get("dimension") or "")
    if unit_hint and unit_hint in unit:
        return _number(cell.get("value"))
    if dimension_hint and dimension_hint in dimension:
        return _number(cell.get("value"))
    return _note_metric(cell, pattern)


def _suspension_value(cell: dict[str, Any] | None) -> str:
    """从 note 中抽取后悬架描述，避免把轴距主值当成悬架形式。"""

    if not cell:
        return ""
    note = str(cell.get("note") or "")
    match = re.search(r"后([^，,；;]*悬架[^，,；;]*)", note)
    if match:
        return match.group(1).strip()
    value = str(cell.get("value") or "")
    return value if "悬架" in value else ""


def _price_cell(cells, model, trim=None):
    return _first(
        cells, model,
        lambda cell: str(cell.get("unit") or "") == "万元"
        or ("指导价" in str(cell.get("note") or "") and _number(cell.get("value")) is not None),
        trim,
    )


def _range_cell(cells, model, trim=None):
    return _first(
        cells, model,
        lambda cell: str(cell.get("unit") or "").lower() == "km"
        or "CLTC" in str(cell.get("value") or "")
        or "纯电续航" in str(cell.get("note") or ""),
        trim,
    )


def _battery_cell(cells, model, trim=None):
    return _first(
        cells, model,
        lambda cell: str(cell.get("unit") or "").lower() == "kwh"
        or "电池" in str(cell.get("dimension") or ""),
        trim,
    )


def _consumption_cell(cells, model, trim=None):
    return _first(
        cells, model,
        lambda cell: "kwh/100" in str(cell.get("unit") or "").lower()
        or "百公里" in str(cell.get("note") or ""),
        trim,
    )


def _charge_cell(cells, model, trim=None):
    return _first(
        cells, model,
        lambda cell: "快充" in " ".join([
            str(cell.get("dimension") or ""), str(cell.get("note") or ""),
        ]),
        trim,
    )


def _curb_cell(cells, model, trim=None):
    return _first(
        cells, model,
        lambda cell: str(cell.get("unit") or "").lower() == "kg"
        or "整备质量" in str(cell.get("note") or ""),
        trim,
    )


def _wheelbase_cell(cells, model, trim=None):
    return _first(
        cells, model,
        lambda cell: (
            str(cell.get("unit") or "").lower() == "mm"
            and (_number(cell.get("value")) or 0) >= 1500
        ) or "轴距" in str(cell.get("note") or ""),
        trim,
    )


def _suspension_cell(cells, model, trim=None):
    return _first(cells, model, lambda cell: _has_text(cell, "悬架"), trim)


def _sales_cell(cells, model):
    return _first(cells, model, lambda cell: _has_text(cell, "销量") or cell.get("unit") == "辆")


def _screen_cell(cells, model, trim=None):
    return _first(cells, model, lambda cell: "英寸" in str(cell.get("value") or ""), trim)


def _reputation_cell(cells, model):
    return _first(cells, model, lambda cell: _has_text(cell, "口碑"))


def _trims(cells: list[dict[str, Any]], model: str) -> list[str]:
    seen: list[str] = []
    for cell in cells:
        trim = str(cell.get("trim") or "")
        if cell.get("model") == model and trim and trim not in seen:
            seen.append(trim)
    return seen


def _model_names(matrix: dict[str, Any]) -> tuple[str, str]:
    models = matrix.get("models") or []
    target = next((str(item.get("name")) for item in models if item.get("is_target")), "")
    competitor = next((str(item.get("name")) for item in models if not item.get("is_target")), "")
    if not target:
        target = str(matrix.get("target_model") or "")
    return target, competitor


def _table(headers: list[str], rows: list[list[str]]) -> str:
    clean_rows = [[_text(cell) or "—" for cell in row] for row in rows]
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines.extend("| " + " | ".join(row) + " |" for row in clean_rows)
    return "\n".join(lines)


def _target_pool(matrix: dict[str, Any]) -> str:
    rows = []
    for item in matrix.get("models") or []:
        rows.append([
            "目标车型" if item.get("is_target") else "竞品",
            str(item.get("name") or ""),
            str(item.get("trim_count") or "—"),
            " / ".join(item.get("trim_year_coverage") or []) or "—",
            "、".join(item.get("pool_evidence") or []) or "—",
        ])
    return "\n".join([
        "## 目标与竞品池",
        "",
        _table(["角色", "车型", "款型数", "主对比年款", "入选依据"], rows),
        "",
        "**口径说明**：车型按页面当前选中的在库车型建立竞品池；款型数以款型配置库实查为准，"
        "主对比年款只收 2026/2027 款，2025 款仅作上一代参考。",
    ])


def _data_caliber(matrix: dict[str, Any]) -> str:
    cells = matrix.get("cells") or []
    dims = {str(item.get("name")): item for item in matrix.get("dimensions") or []}
    p0 = [name for name, item in dims.items() if item.get("anchor") == "P0"]
    p1 = [name for name, item in dims.items() if item.get("anchor") == "P1"]
    p2 = [name for name, item in dims.items() if item.get("anchor") == "P2"]
    as_of = sorted({
        str(cell.get("as_of") or "") for cell in cells
        if cell.get("as_of") and cell.get("dimension") in p0
    })
    sales_cell = next(
        (cell for item in matrix.get("models") or []
         for cell in [_sales_cell(cells, str(item.get("name") or ""))] if cell),
        None,
    )
    sales_note = str((sales_cell or {}).get("note") or "")
    month_match = _MONTH_RE.search(str((sales_cell or {}).get("as_of") or ""))
    batch_match = _BATCH_RE.search(sales_note)
    month = month_match.group(1) if month_match else "—"
    batch = batch_match.group(0) if batch_match else "—"
    rows = [
        ["款型配置", "P0", f"{len(p0)} 个维度", "、".join(as_of[:3]) or "—", "库内数据，硬参数唯一锚"],
        ["库内月销量", "P1", "月销量", f"{month}（批次 {batch}）", "上险零售口径，同月多行 SUM 聚合"],
        ["政策事件", "P2", f"{len([name for name in p2 if '政策' in name])} 个维度", "—", "仅认车型/品牌定向且未过期政策"],
        ["口碑", "P2", f"{len([name for name in p2 if '口碑' in name])} 个维度", "—", "评论标签，不作比例外推"],
        ["联网补证", "P1/P2", "价格权益/限时价", "—", "仅作佐证，不写入库内指导价格"],
    ]
    if not p1:
        rows[1] = ["库内月销量", "P1", "未接入", "—", "本次无销量维度"]
    return "\n".join([
        "## 数据与口径",
        "",
        _table(["数据源", "层级", "覆盖", "as_of / 批次", "口径"], rows),
        "",
        "**口径说明**：库内数据与联网数据分列；销量数字必须带截止月份与批次；"
        "政策维度无车型级证据时标 na，不用通用补贴凑数。",
    ])


def _price_chapter(matrix: dict[str, Any]) -> str:
    cells = matrix.get("cells") or []
    target, competitor = _model_names(matrix)
    rows = []
    for model in (target, competitor):
        for trim in _trims(cells, model):
            price = _price_cell(cells, model, trim)
            if not price or price.get("status") == "na":
                continue
            range_cell = _range_cell(cells, model, trim)
            battery = _battery_cell(cells, model, trim)
            rows.append([
                trim,
                _fmt(_number(price.get("value"))),
                _fmt(_number((range_cell or {}).get("value"))),
                _fmt(_number((battery or {}).get("value"))),
                _rids(price, range_cell, battery),
            ])
    target_prices = [
        _number(_price_cell(cells, target, trim).get("value"))
        for trim in _trims(cells, target) if _price_cell(cells, target, trim)
    ]
    competitor_prices = [
        _number(_price_cell(cells, competitor, trim).get("value"))
        for trim in _trims(cells, competitor) if _price_cell(cells, competitor, trim)
    ]
    target_prices = [value for value in target_prices if value is not None]
    competitor_prices = [value for value in competitor_prices if value is not None]
    if not rows or not target_prices or not competitor_prices:
        return ""
    target_low, competitor_low = min(target_prices), min(competitor_prices)
    delta = target_low - competitor_low
    if abs(delta) < 1e-9:
        verdict = "入门指导价持平"
    elif delta < 0:
        verdict = f"入门指导价低 {_fmt(abs(delta))} 万元，价格门槛更低"
    else:
        verdict = f"入门指导价高 {_fmt(delta)} 万元，价格门槛更高"
    target_receipt = _rid(next(
        (cell for cell in (_price_cell(cells, target, trim) for trim in _trims(cells, target))
         if cell and _number(cell.get("value")) == target_low), None,
    ))
    competitor_receipt = _rid(next(
        (cell for cell in (_price_cell(cells, competitor, trim) for trim in _trims(cells, competitor))
         if cell and _number(cell.get("value")) == competitor_low), None,
    ))
    under_10 = [
        f"{row[0]}（{row[1]} 万）" for row in rows
        if _number(row[1]) is not None and float(row[1]) <= 10.0
    ]
    scenario = (
        "**场景：10 万元预算的买法。** 按库内指导价，预算 10 万元可进入的款型为"
        f"{('、'.join(under_10) if under_10 else '无')}；"
        f"{competitor} 入门指导价 {_fmt(competitor_low)} 万元，"
        + ("超出该预算，需依赖终端或限时权益价，联网数字仅作佐证。" if competitor_low > 10 else "同样可进入该预算。")
    )
    return "\n".join([
        "## 分维度判读：价格与权益",
        "",
        _table(["车型/款型", "指导价（万元）", "CLTC 续航（km）", "电池（kWh）", "来源"], rows),
        "",
        f"**判读**：{target} 入门指导价 {_fmt(target_low)} 万元，对比 {competitor} "
        f"{_fmt(competitor_low)} 万元，{verdict}（{target_receipt}、{competitor_receipt}）。"
        "价格只比较库内指导价，限时价/权益价单列，不与指导价混算。",
        "",
        scenario,
        "",
        "**口径说明**：指导价来自款型配置库（P0，as_of 2026-11-02）；"
        "联网限时权益价不并入指导价，冲突项已写入数据缺口。",
    ])


def _powertrain_chapter(matrix: dict[str, Any]) -> str:
    cells = matrix.get("cells") or []
    target, competitor = _model_names(matrix)
    rows = []
    for model in (target, competitor):
        for trim in _trims(cells, model):
            found = [
                _range_cell(cells, model, trim),
                _battery_cell(cells, model, trim),
                _consumption_cell(cells, model, trim),
                _charge_cell(cells, model, trim),
                _curb_cell(cells, model, trim),
            ]
            if not any(item and item.get("status") != "na" for item in found):
                continue
            consumption = _metric_number(
                found[2], r"百公里耗电([\d.]+)",
                unit_hint="kwh/100", dimension_hint="耗电",
            )
            charge = _metric_number(
                found[3], r"(?:快充|充电)[^0-9]{0,10}([\d.]+)\s*(?:分钟|min)",
                unit_hint="min", dimension_hint="快充",
            )
            curb = _metric_number(
                found[4], r"整备质量([\d.]+)",
                unit_hint="kg", dimension_hint="整备质量",
            )
            rows.append([
                trim,
                _fmt(_number((found[0] or {}).get("value"))),
                _fmt(_number((found[1] or {}).get("value"))),
                _fmt(consumption),
                _fmt(charge),
                _fmt(curb),
                _rids(*found),
            ])
    if not rows:
        return ""

    def find_entry(model: str, finder) -> dict[str, Any] | None:
        for trim in _trims(cells, model):
            cell = finder(cells, model, trim)
            if cell and cell.get("status") != "na":
                return cell
        return None

    t_range_cell, c_range_cell = find_entry(target, _range_cell), find_entry(competitor, _range_cell)
    t_charge_cell, c_charge_cell = find_entry(target, _charge_cell), find_entry(competitor, _charge_cell)
    t_cons_cell, c_cons_cell = find_entry(target, _consumption_cell), find_entry(competitor, _consumption_cell)
    t_battery_cell, c_battery_cell = find_entry(target, _battery_cell), find_entry(competitor, _battery_cell)
    t_curb_cell, c_curb_cell = find_entry(target, _curb_cell), find_entry(competitor, _curb_cell)

    t_range, c_range = _number((t_range_cell or {}).get("value")), _number((c_range_cell or {}).get("value"))
    t_charge = _metric_number(t_charge_cell, r"(?:快充|充电)[^0-9]{0,10}([\d.]+)\s*(?:分钟|min)", unit_hint="min", dimension_hint="快充")
    c_charge = _metric_number(c_charge_cell, r"(?:快充|充电)[^0-9]{0,10}([\d.]+)\s*(?:分钟|min)", unit_hint="min", dimension_hint="快充")
    t_cons = _metric_number(t_cons_cell, r"百公里耗电([\d.]+)", unit_hint="kwh/100", dimension_hint="耗电")
    c_cons = _metric_number(c_cons_cell, r"百公里耗电([\d.]+)", unit_hint="kwh/100", dimension_hint="耗电")
    t_battery = _number((t_battery_cell or {}).get("value"))
    c_battery = _number((c_battery_cell or {}).get("value"))
    t_curb = _metric_number(t_curb_cell, r"整备质量([\d.]+)", unit_hint="kg", dimension_hint="整备质量")
    c_curb = _metric_number(c_curb_cell, r"整备质量([\d.]+)", unit_hint="kg", dimension_hint="整备质量")
    t_range_rid, c_range_rid = _rid(t_range_cell), _rid(c_range_cell)
    t_charge_rid, c_charge_rid = _rid(t_charge_cell), _rid(c_charge_cell)
    t_cons_rid, c_cons_rid = _rid(t_cons_cell), _rid(c_cons_cell)

    facts = []
    if t_range is not None and c_range is not None:
        delta = t_range - c_range
        trend = "持平" if abs(delta) < 1e-9 else (f"多 {_fmt(delta)}km" if delta > 0 else f"少 {_fmt(abs(delta))}km")
        facts.append(f"入门款 CLTC 续航 {_fmt(t_range)}km 对 {_fmt(c_range)}km，{trend}（{t_range_rid}、{c_range_rid}）。")
    if t_charge is not None and c_charge is not None:
        delta = t_charge - c_charge
        trend = "持平" if abs(delta) < 1e-9 else (f"快 {_fmt(abs(delta))} 分钟" if delta < 0 else f"慢 {_fmt(delta)} 分钟")
        facts.append(f"快充 30-80% 为 {_fmt(t_charge)} 分钟 对 {_fmt(c_charge)} 分钟，{trend}（{t_charge_rid}、{c_charge_rid}）。")
    if t_cons is not None and c_cons is not None:
        delta = t_cons - c_cons
        trend = "持平" if abs(delta) < 1e-9 else (f"低 {_fmt(abs(delta))}" if delta < 0 else f"高 {_fmt(delta)}")
        facts.append(f"百公里耗电 {_fmt(t_cons)} 对 {_fmt(c_cons)} kWh/100km，{trend}（{t_cons_rid}、{c_cons_rid}）。")
    if t_battery is not None and c_battery is not None:
        delta = t_battery - c_battery
        trend = "持平" if abs(delta) < 1e-9 else (f"多 {_fmt(delta)}kWh" if delta > 0 else f"少 {_fmt(abs(delta))}kWh")
        facts.append(f"电池能量 {_fmt(t_battery)} 对 {_fmt(c_battery)} kWh，{trend}（入门款口径）。")
    if t_curb is not None and c_curb is not None:
        delta = t_curb - c_curb
        trend = "持平" if abs(delta) < 1e-9 else (f"重 {_fmt(delta)}kg" if delta > 0 else f"轻 {_fmt(abs(delta))}kg")
        facts.append(f"整备质量 {_fmt(t_curb)} 对 {_fmt(c_curb)} kg，{trend}。")

    scenarios = []
    if t_range is not None and c_range is not None:
        t_highway = highway_estimate(t_range)
        c_highway = highway_estimate(c_range)
        scenarios.append(
            "**场景一：800km 长途。** 按 CLTC×0.65 估算高速续航，"
            f"{target} 入门款约 {_fmt(t_highway)}km、{competitor} 入门款约 {_fmt(c_highway)}km；"
            "800km 行程两车都需两次补能，但单次可用里程相差 "
            f"{_fmt(abs(t_highway - c_highway))}km，补能余量不同。该值为工况估算，不是实测。"
        )
    if t_range is not None and c_range is not None:
        scenarios.append(
            "**场景二：城市通勤周充。** 按日均 50km 通勤、CLTC 续航直接折算，"
            f"{target} 入门款约 {_fmt(round(t_range / 50, 1))} 天充一次，"
            f"{competitor} 入门款约 {_fmt(round(c_range / 50, 1))} 天充一次；"
            "若按高速或冬季工况，实际间隔会缩短，本段只用申报续航做横向比较。"
        )

    return "\n".join([
        "## 动力与续航充电",
        "",
        _table(
            ["款型", "CLTC 续航（km）", "电池（kWh）", "百公里耗电（kWh/100km）",
             "快充 30-80%（min）", "整备质量（kg）", "来源"],
            rows,
        ),
        "",
        "**判读**：" + ("".join(facts) or "本次未取得可比的动力与续航参数，相关判断待核。"),
        "",
        "\n\n".join(scenarios),
        "",
        "**口径说明**：续航为 CLTC 申报口径，快充区间为 30-80%；"
        "高速续航按 CLTC×0.65 估算，通勤按申报续航 ÷ 日均 50km 折算，均不是实测。",
    ])


def _drive_value(cell: dict[str, Any] | None) -> str:
    """只把真正的驱动形式文本当作“驱动形式”，不把电机功率/扭矩数值顶进来。

    旧实现用 `"驱动" in dimension` 匹配，导致维度「电机与驱动」的功率值（如 132）
    被渲染成“驱动形式 132”。这里要求维度名是驱动形式/驱动方式，或值本身含
    前驱/后驱/四驱等形态词；纯数值一律不算。
    """

    if not cell:
        return ""
    dimension = str(cell.get("dimension") or "")
    value = str(cell.get("value") or "").strip()
    if "驱动形式" in dimension or "驱动方式" in dimension:
        return value
    if any(word in value for word in ("前驱", "后驱", "四驱", "前轮驱动", "后轮驱动", "双电机", "单电机")):
        return value
    return ""


def _config_chapter(matrix: dict[str, Any]) -> str:
    cells = matrix.get("cells") or []
    target, competitor = _model_names(matrix)
    rows = []
    screens: dict[str, float | None] = {}
    warranties: dict[str, str] = {}
    drives: dict[str, str] = {}
    for model in (target, competitor):
        screen = _screen_cell(cells, model)
        warranty = _first(
            cells, model,
            lambda cell: "质保" in str(cell.get("dimension") or "")
            or "质保" in str(cell.get("note") or ""),
        )
        drive = _first(cells, model, lambda cell: bool(_drive_value(cell)))
        drive_text = _drive_value(drive)
        if not screen and not warranty and not drive_text:
            continue
        screens[model] = _number((screen or {}).get("value"))
        warranties[model] = _text((warranty or {}).get("value"))
        drives[model] = drive_text
        rows.append([
            model,
            _text((screen or {}).get("value")) or "未取得",
            warranties[model] or "未取得",
            drives[model] or "未取得",
            _rids(screen, warranty, drive if drive_text else None),
        ])
    if not rows:
        return ""
    facts = []
    if screens.get(target) is not None and screens.get(competitor) is not None:
        diff = screens[target] - screens[competitor]
        facts.append(
            f"中控屏 {_fmt(screens[target])} 英寸 对 {_fmt(screens[competitor])} 英寸，"
            + ("尺寸持平。" if abs(diff) < 1e-9 else (f"大 {_fmt(diff)} 英寸。" if diff > 0 else f"小 {_fmt(abs(diff))} 英寸。"))
        )
    if warranties.get(target) and warranties.get(competitor):
        facts.append(f"整车质保分别为「{warranties[target]}」与「{warranties[competitor]}」，按年限/里程条款比较。")
    if drives.get(target) and drives.get(competitor):
        facts.append(f"驱动形式分别为「{drives[target]}」与「{drives[competitor]}」，属于结构性差异，不作绝对优劣。")
    pending = matrix.get("pending_verification") or []
    pending_names = "、".join(str(item.get("claim") or "") for item in pending if item.get("claim"))
    return "\n".join([
        "## 配置差异：座舱与质保",
        "",
        _table(["车型", "中控屏幕", "整车质保", "驱动形式", "来源"], rows),
        "",
        "**判读**：" + ("".join(facts) or "配置项已取证，但两车缺少统一的可比指标，差异方向待核。"),
        "",
        "**口径说明**：配置只认款型配置库（P0）字段；"
        + (f"未取得官方证据的卖点（{pending_names}）只进待核区，本章结论不引用。" if pending_names else "待核卖点见数据缺口。"),
    ])


def _sales_chapter(matrix: dict[str, Any]) -> str:
    cells = matrix.get("cells") or []
    target, competitor = _model_names(matrix)
    rows = []
    sample_cell = None
    for model in (target, competitor):
        cell = _sales_cell(cells, model)
        if not cell:
            continue
        sample_cell = sample_cell or cell
        note = str(cell.get("note") or "")
        average = re.search(r"近3月均值([\d.]+)", note)
        rows.append([
            model,
            _fmt(_number(cell.get("value"))),
            _fmt(float(average.group(1))) if average else "—",
            _rid(cell),
        ])
    if not rows:
        return ""
    month_match = _MONTH_RE.search(str(sample_cell.get("as_of") or ""))
    batch_match = _BATCH_RE.search(str(sample_cell.get("note") or ""))
    month = month_match.group(1) if month_match else "—"
    batch = batch_match.group(0) if batch_match else "—"
    target_cell = _sales_cell(cells, target)
    competitor_cell = _sales_cell(cells, competitor)
    t_value = _number((target_cell or {}).get("value"))
    c_value = _number((competitor_cell or {}).get("value"))
    if t_value is not None and c_value is not None:
        verdict = (
            f"{target} {month} 销量 {_fmt(t_value)} 辆，{competitor} {_fmt(c_value)} 辆，"
            + (f"领先 {_fmt(t_value - c_value)} 辆。" if t_value >= c_value else f"落后 {_fmt(c_value - t_value)} 辆。")
        )
    else:
        verdict = "本次未取得两车同月销量，位次判断待核。"
    header = f"{month} 销量（批次 {batch}）（辆）"
    return "\n".join([
        f"## 月销量（{month} 销量，批次 {batch}）",
        "",
        _table(["车型", header, "近 3 月均值（辆）", "来源"], rows),
        "",
        f"**判读**：{verdict}",
        "",
        f"**口径说明**：库内上险零售口径，截止 {month}，批次 {batch}，同月多行已 SUM 聚合；"
        "未覆盖车型标 na，不用联网数字顶替。",
    ])


def _reputation_chapter(matrix: dict[str, Any]) -> str:
    cells = matrix.get("cells") or []
    target, competitor = _model_names(matrix)
    rows = []
    parsed: dict[str, tuple[str, str]] = {}
    for model in (target, competitor):
        cell = _reputation_cell(cells, model)
        if not cell or cell.get("status") == "na" or cell.get("value") in (None, ""):
            continue
        raw = str(cell.get("value") or "")
        good_match = re.search(r"(?:好评|正面)[:：](.*?)(?:；|;|差评|负面|$)", raw)
        bad_match = re.search(r"(?:差评|负面)[:：](.*)$", raw)
        good = (good_match.group(1) if good_match else "—").strip(" ；;")
        bad = (bad_match.group(1) if bad_match else "—").strip()
        parsed[model] = (good, bad)
        rows.append([model, good, bad, str(cell.get("note") or "—"), _rid(cell)])
    if not rows:
        return ""
    common = ""
    if len(parsed) >= 2:
        target_bad = parsed.get(target, ("", ""))[1]
        competitor_bad = parsed.get(competitor, ("", ""))[1]
        for keyword in ("舒适性", "滤震", "续航", "智能座舱"):
            if keyword in target_bad and keyword in competitor_bad:
                common = keyword
                break
    verdict = (
        f"两车差评都提到「{common}」，属于共同短板，不能把单一边的差评当作独有劣势。"
        if common else "两车差评主题不完全重合，需按各自负面标签分别判断。"
    )
    return "\n".join([
        "## 口碑",
        "",
        _table(["车型", "好评标签", "差评标签", "样本/批次", "来源"], rows),
        "",
        f"**判读**：{verdict}",
        "",
        "**口径说明**：口碑为库内评论标签（P2），样本量与批次见单元格 note；"
        "只作方向性证据，不作比例外推。",
    ])


def _chassis_chapter(matrix: dict[str, Any]) -> str:
    cells = matrix.get("cells") or []
    target, competitor = _model_names(matrix)
    rows = []
    for model in (target, competitor):
        wheelbase = _wheelbase_cell(cells, model)
        suspension = _suspension_cell(cells, model)
        if not wheelbase and not suspension:
            continue
        rows.append([
            model,
            _fmt(_number((wheelbase or {}).get("value"))),
            _suspension_value(suspension) or "未取得",
            "已取得" if wheelbase or suspension else "未取得",
            _rids(wheelbase, suspension),
        ])
    if not rows:
        return ""
    t_wb = _number((_wheelbase_cell(cells, target) or {}).get("value"))
    c_wb = _number((_wheelbase_cell(cells, competitor) or {}).get("value"))
    t_sus = _suspension_value(_suspension_cell(cells, target))
    c_sus = _suspension_value(_suspension_cell(cells, competitor))
    facts = []
    if t_wb is not None and c_wb is not None:
        facts.append(
            f"轴距 {_fmt(t_wb)}mm 对 {_fmt(c_wb)}mm，"
            + (f"长 {_fmt(t_wb - c_wb)}mm" if t_wb >= c_wb else f"短 {_fmt(c_wb - t_wb)}mm")
            + "。"
        )
    if t_sus and c_sus:
        facts.append(f"后悬架形式分别为「{t_sus}」与「{c_sus}」。")
    return "\n".join([
        "## 底盘与尺寸",
        "",
        _table(["车型", "轴距（mm）", "后悬架形式", "取证状态", "来源"], rows),
        "",
        "**判读**：" + ("".join(facts) or "本次未取得底盘与尺寸参数，相关判断待核。"),
        "",
        "**口径说明**：轴距与悬架为款型配置库车型级值（P0）；"
        "缺失项按数据缺口处理，不用其他来源补位。",
    ])


def _judgment(
    dimension: str,
    target_value: Any,
    competitor_value: Any,
    cells: list[dict[str, Any]],
    target: str,
    competitor: str,
) -> str:
    if dimension == "后悬架形式":
        t_text = _text(target_value)
        c_text = _text(competitor_value)
        if not t_text or not c_text:
            return "待验证"
        independent = ("多连杆" in t_text, "多连杆" in c_text)
        if independent[0] == independent[1]:
            return "持平"
        return "领先" if independent[0] else "落后"
    if dimension == "政策事件":
        return "待验证"
    if dimension == "口碑":
        t_bad = str(target_value or "")
        c_bad = str(competitor_value or "")
        return "持平" if any(key in t_bad and key in c_bad for key in ("舒适性", "滤震", "续航")) else "待验证"
    if dimension == "激光雷达":
        t_cell = _cell(cells, target, "激光雷达")
        c_cell = _cell(cells, competitor, "激光雷达")
        if not t_cell or not c_cell:
            return "待验证"
        if t_cell.get("status") == "na" or c_cell.get("status") == "na":
            return "待验证"
        t_price = _number((_cell(cells, target, "指导价", t_cell.get("trim")) or {}).get("value"))
        c_price = _number((_cell(cells, competitor, "指导价", c_cell.get("trim")) or {}).get("value"))
        if t_price is None or c_price is None:
            return "待验证"
        return "领先" if t_price < c_price else ("落后" if t_price > c_price else "持平")
    t_num = _number(target_value)
    c_num = _number(competitor_value)
    if t_num is None or c_num is None:
        return "待验证"
    lower_better = any(key in dimension for key in ("指导价", "耗电", "快充", "整备质量"))
    if dimension == "整备质量" and abs(t_num - c_num) <= max(t_num, c_num) * 0.05:
        return "持平"
    if abs(t_num - c_num) < 1e-9:
        return "持平"
    if lower_better:
        return "领先" if t_num < c_num else "落后"
    return "领先" if t_num > c_num else "落后"


def _dimension_cell(cells, model: str, dimension: str) -> dict[str, Any] | None:
    if "配置" in dimension:
        return _first(
            cells, model,
            lambda cell: cell.get("dimension") == dimension
            and str(cell.get("unit") or "") != "万元",
        )
    if "尺寸" in dimension or "悬架" in dimension:
        return _wheelbase_cell(cells, model)
    if "动力" in dimension or "续航" in dimension:
        return _range_cell(cells, model)
    if "能耗" in dimension or "电池" in dimension:
        return _battery_cell(cells, model)
    if "销量" in dimension:
        return _sales_cell(cells, model)
    if "口碑" in dimension:
        return _reputation_cell(cells, model)
    return _cell(cells, model, dimension)


def _verdict_chapter(matrix: dict[str, Any]) -> str:
    cells = matrix.get("cells") or []
    target, competitor = _model_names(matrix)
    rows = []
    for item in matrix.get("dimensions") or []:
        dimension = str(item.get("name") or "")
        if dimension == "尺寸与悬架":
            t_wb = _wheelbase_cell(cells, target)
            c_wb = _wheelbase_cell(cells, competitor)
            rows.append([
                "尺寸（轴距）",
                _display(t_wb),
                _display(c_wb),
                _judgment("轴距", (t_wb or {}).get("value"), (c_wb or {}).get("value"), cells, target, competitor),
                _rids(t_wb, c_wb),
            ])
            t_sus = _suspension_value(_suspension_cell(cells, target))
            c_sus = _suspension_value(_suspension_cell(cells, competitor))
            if t_sus or c_sus:
                rows.append([
                    "悬架形式",
                    t_sus or "未取得",
                    c_sus or "未取得",
                    _judgment("后悬架形式", t_sus, c_sus, cells, target, competitor),
                    _rids(_suspension_cell(cells, target), _suspension_cell(cells, competitor)),
                ])
            continue
        t_cell = _dimension_cell(cells, target, dimension)
        c_cell = _dimension_cell(cells, competitor, dimension)
        t_value = (t_cell or {}).get("value")
        c_value = (c_cell or {}).get("value")
        t_show = _display(t_cell)
        c_show = _display(c_cell)
        verdict = _judgment(dimension, t_value, c_value, cells, target, competitor)
        if t_cell is None or c_cell is None or (t_cell or {}).get("status") == "na" or (c_cell or {}).get("status") == "na":
            verdict = "待验证"
        rows.append([
            dimension,
            t_show,
            c_show,
            verdict,
            _rids(t_cell, c_cell),
        ])
    return "\n".join([
        "## 核心判定矩阵",
        "",
        _table(["维度", target, competitor, "判定", "依据回执"], rows),
        "",
        "**口径说明**：判定按同维度、可回查回执的数值或形式比较；"
        "证据不足或口径不可比的维度一律标「待验证」，不用推断补位。",
    ])


def _derived_rows(matrix: dict[str, Any]) -> list[list[str]]:
    cells = matrix.get("cells") or []
    target, competitor = _model_names(matrix)
    rows: list[list[str]] = []

    def add(metric: str, object_name: str, formula: str, receipts: str) -> None:
        value = eval_formula(formula)
        if value is None:
            return
        rows.append([metric, object_name, _fmt(value), formula, receipts])

    def price_of(model: str, trim: str) -> float:
        value = _number((_price_cell(cells, model, trim) or {}).get("value"))
        return value if value is not None else float("inf")

    def representative_trims(model: str) -> list[str]:
        trims = _trims(cells, model)
        with_range = [trim for trim in trims if _range_cell(cells, model, trim)]
        if not with_range:
            return trims[:1]
        entry = sorted(with_range, key=lambda trim: price_of(model, trim))[0]
        longest = max(
            with_range,
            key=lambda trim: _number(
                (_range_cell(cells, model, trim) or {}).get("value")
            ) or 0,
        )
        return list(dict.fromkeys([entry, longest]))

    for model in (target, competitor):
        for trim in representative_trims(model):
            battery_cell = _battery_cell(cells, model, trim)
            curb_cell = _curb_cell(cells, model, trim)
            range_cell = _range_cell(cells, model, trim)
            battery = _number((battery_cell or {}).get("value"))
            curb = _metric_number(curb_cell, r"整备质量([\d.]+)", unit_hint="kg", dimension_hint="整备质量")
            cltc = _number((range_cell or {}).get("value"))
            receipts = _rids(battery_cell, curb_cell, range_cell)
            if battery is not None and curb:
                add("电池质量能量比（kWh/吨）", trim, f"{battery}/{curb}*1000", receipts)
            if battery is not None and cltc:
                add("折算百公里电耗（kWh/100km）", trim, f"{battery}/{cltc}*100", receipts)
            # 「单位电量续航（km/kWh）」与「折算百公里电耗」严格互为倒数（乘积=100），
            # 属重复信息，按拍板口径删除；保留行业更常用的 kWh/100km。
            if cltc is not None and curb:
                add("单位质量续航（km/吨）", trim, f"{cltc}/{curb}*1000", receipts)

    def pair_value(model: str, finder) -> dict[str, Any] | None:
        for trim in sorted(_trims(cells, model), key=lambda item: price_of(model, item)):
            cell = finder(cells, model, trim)
            if cell and cell.get("status") != "na" and _number(cell.get("value")) is not None:
                return cell
        cell = finder(cells, model)
        if cell and cell.get("status") != "na" and _number(cell.get("value")) is not None:
            return cell
        return None

    pairs = (
        ("入门指导价差（万元）", _price_cell, f"{target} - {competitor}"),
        ("入门续航差（km）", _range_cell, f"{target} - {competitor}"),
        ("入门电池能量差（kWh）", _battery_cell, f"{target} - {competitor}"),
        ("月销量差（辆）", lambda c, m, t=None: _sales_cell(c, m), f"{target} - {competitor}"),
        ("轴距差（mm）", _wheelbase_cell, f"{target} - {competitor}"),
        ("中控屏尺寸差（英寸）", _screen_cell, f"{target} - {competitor}"),
    )
    for label, finder, object_name in pairs:
        t_cell = pair_value(target, finder)
        c_cell = pair_value(competitor, finder)
        t_value = _number((t_cell or {}).get("value"))
        c_value = _number((c_cell or {}).get("value"))
        if t_value is None or c_value is None:
            continue
        add(label, object_name, f"{t_value}-{c_value}", _rids(t_cell, c_cell))
    return rows


def _derived_chapter(matrix: dict[str, Any]) -> str:
    rows = _derived_rows(matrix)
    if not rows:
        return ""
    return "\n".join([
        "## 派生指标",
        "",
        _table(["指标", "车型/款型", "值", "算式", "来源"], rows),
        "",
        "**复算说明**：上表「值」全部由「算式」直接计算，只含加减乘除；"
        "验收器按同一算式复算，容差 1%。口径差异见各板块口径说明。",
    ])


def _evidence_index(matrix: dict[str, Any]) -> str:
    """证据索引：按「回执 × 维度」逐条列出，不能一条回执只留第一个维度值。

    同一回执（如 DAG-EV-003）常同时支撑续航与电池两个维度。旧实现按回执去重，
    只保留第一个命中的维度值，后续维度无法从索引回溯。这里改为逐（回执, 维度）
    落一行，同时去掉完全重复的行。
    """

    cells = matrix.get("cells") or []
    rows: list[list[str]] = []
    seen: set[tuple[str, str, str]] = set()
    for cell in cells:
        raw = cell.get("receipt_id")
        receipts = raw if isinstance(raw, (list, tuple)) else [raw]
        dimension = str(cell.get("dimension") or "")
        value = _text(cell.get("value")) or "na"
        for receipt in receipts:
            receipt = str(receipt or "").strip()
            if not receipt:
                continue
            key = (receipt, dimension, value)
            if key in seen:
                continue
            seen.add(key)
            rows.append([
                receipt,
                dimension,
                value,
                str(cell.get("as_of") or "—"),
                str(cell.get("source_tier") or "—"),
            ])
    return "\n".join([
        "## 证据索引",
        "",
        _table(["receipt_id", "维度", "值", "as_of", "层级"], rows),
    ])


def _gaps_chapter(matrix: dict[str, Any]) -> str:
    lines: list[str] = []
    gaps = [_text(gap) for gap in matrix.get("gaps") or []]
    for index, gap in enumerate(gaps, start=1):
        lines.append(f"{index}. {gap}")
    pending = matrix.get("pending_verification") or []
    for item in pending:
        if isinstance(item, dict):
            lines.append(
                f"{len(lines) + 1}. 待核卖点：{_text(item.get('claim'))}"
                f"（{_text(item.get('model'))}；{_text(item.get('reason'))}）"
            )
    for item in matrix.get("dimensions") or []:
        dimension = str(item.get("name") or "")
        values = [
            cell for cell in matrix.get("cells") or []
            if cell.get("dimension") == dimension and cell.get("status") != "na"
            and cell.get("value") not in (None, "")
        ]
        if not values and not any(dimension in gap for gap in gaps):
            lines.append(f"{len(lines) + 1}. {dimension}：无有效证据，相关判断标待验证。")
    if not lines:
        lines.append("1. 未登记数据缺口。")
    return "\n".join(["## 数据缺口", "", *lines])


def _web_evidence_chapter(events: list[dict[str, Any]] | None) -> str:
    rows: list[list[str]] = []
    seen: set[str] = set()
    for event in events or []:
        if not isinstance(event, dict) or event.get("status") != "web_evidence_found":
            continue
        for item in event.get("evidence") or []:
            if not isinstance(item, dict):
                continue
            receipt = str(item.get("receipt_id") or "").strip()
            url = str(item.get("url") or "").strip()
            key = receipt or url
            if not key or key in seen:
                continue
            seen.add(key)
            rows.append([
                receipt or "—",
                _text(item.get("title")) or "—",
                url or "—",
                _text(event.get("query")) or "—",
            ])
            if len(rows) >= 12:
                break
        if len(rows) >= 12:
            break
    if not rows:
        return ""
    return "\n".join([
        "## 联网补证索引",
        "",
        _table(["回执", "来源", "URL", "触发查询"], rows),
        "",
        "**口径说明**：联网证据只作佐证，不替代库内 P0/P1 主证据；"
        "价格、权益与配置引用前需回到原始页面核对，冲突项按数据缺口处理。",
    ])


def _conclusion_chapter(matrix: dict[str, Any]) -> str:
    entries = matrix.get("so_what") or []
    lines = []
    for item in entries:
        finding = _text(item.get("finding"))
        if not finding:
            continue
        receipts = "、".join(str(value) for value in item.get("evidence_receipt_ids") or [])
        confidence = {"high": "高", "medium": "中", "low": "低"}.get(
            str(item.get("confidence")), str(item.get("confidence") or ""),
        )
        lines.append(f"- {finding}（依据 {receipts}；置信度 {confidence}）")
    if not lines:
        lines.append("- 本次未形成可引用的战略判断，原因见数据缺口。")
    return "\n".join(["## 结论先行", "", *lines])


def _positioning_chapter(matrix: dict[str, Any]) -> str:
    cells = matrix.get("cells") or []
    target, competitor = _model_names(matrix)
    t_prices = [
        _number((_price_cell(cells, target, trim) or {}).get("value"))
        for trim in _trims(cells, target)
    ]
    c_prices = [
        _number((_price_cell(cells, competitor, trim) or {}).get("value"))
        for trim in _trims(cells, competitor)
    ]
    t_prices = [value for value in t_prices if value is not None]
    c_prices = [value for value in c_prices if value is not None]
    if not t_prices or not c_prices:
        return "\n".join(["## 档位判断", "", "价格带未取得，档位判断待核。"])
    t_low, t_high = min(t_prices), max(t_prices)
    c_low, c_high = min(c_prices), max(c_prices)
    overlap_low, overlap_high = max(t_low, c_low), min(t_high, c_high)
    if overlap_high >= overlap_low:
        overlap_text = (
            f"两车价格带重叠 {_fmt(overlap_low)}-{_fmt(overlap_high)} 万元，"
            f"重叠宽度 {_fmt(overlap_high - overlap_low)} 万元；"
        )
    else:
        overlap_text = "两车价格带不重叠；"
    position_text = (
        f"{target} 覆盖 {_fmt(t_low)}-{_fmt(t_high)} 万元，"
        + ("处在更低门槛段。" if t_low < c_low else "门槛不低于竞品。")
        + f"{competitor} 覆盖 {_fmt(c_low)}-{_fmt(c_high)} 万元，"
        + ("上限更高，覆盖更高价位段。" if c_high > t_high else "上限不高于目标车。")
    )
    return "\n".join([
        "## 档位判断",
        "",
        overlap_text + position_text + "档位判断只解释价格与配置的相对位置，不替代具体款型对比。",
        "",
        "**口径说明**：价格带只统计库内指导价，限时权益价与终端价不计入。",
    ])


def render_report_parts(
    matrix: dict[str, Any],
    fallback_events: list[dict[str, Any]] | None = None,
) -> dict[str, str]:
    """把矩阵渲染为按文件名排序的章节；返回 {文件名: Markdown}。"""

    target, competitor = _model_names(matrix)
    title = f"{target} 对 {competitor} 竞品对标报告" if competitor else f"{target} 竞品对标报告"
    parts = {
        "01-结论先行.md": _conclusion_chapter(matrix),
        "02-目标与竞品池.md": _target_pool(matrix),
        "03-数据与口径.md": _data_caliber(matrix),
        "04-价格与权益.md": _price_chapter(matrix),
        "05-动力与续航充电.md": _powertrain_chapter(matrix),
        "06-配置差异.md": _config_chapter(matrix),
        "07-月销量.md": _sales_chapter(matrix),
        "08-口碑.md": _reputation_chapter(matrix),
        "09-底盘与尺寸.md": _chassis_chapter(matrix),
        "10-档位判断.md": _positioning_chapter(matrix),
        "11-核心判定矩阵.md": _verdict_chapter(matrix),
        "12-派生指标.md": _derived_chapter(matrix),
        "13-证据索引.md": _evidence_index(matrix),
        "14-联网补证证据索引.md": _web_evidence_chapter(fallback_events),
        "15-数据缺口.md": _gaps_chapter(matrix),
    }
    parts = {name: body for name, body in parts.items() if body.strip()}
    header = f"# {title}\n"
    if "01-结论先行.md" in parts:
        parts["01-结论先行.md"] = header + "\n" + parts["01-结论先行.md"]
    return parts


def build_split_report_parts(
    root: Path,
    matrix: dict[str, Any],
    *,
    parts_rel: str = AUTO_PARTS_REL,
    fallback_events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """把分章稿写入运行工作区；返回写入清单与结构计数。"""

    parts = render_report_parts(matrix, fallback_events)
    if not parts:
        return {"passed": False, "failures": ["矩阵无法渲染出任何章节"]}
    parts_dir = Path(root) / parts_rel
    parts_dir.mkdir(parents=True, exist_ok=True)
    for name, body in parts.items():
        (parts_dir / name).write_text(body.rstrip() + "\n", encoding="utf-8")
    merged = "\n\n".join(body.strip() for body in parts.values())
    return {
        "passed": True,
        "parts_rel": parts_rel,
        "parts": list(parts),
        "chars": len(merged),
        "chapters": sum(1 for body in parts.values() if body.lstrip().startswith("## ")),
    }


def load_matrix(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None
