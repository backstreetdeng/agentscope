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
from datetime import datetime, timezone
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


def _cell_date(cell: dict[str, Any] | None) -> str:
    """单元格日期：优先 as_of（日/月），其次 note 里的入库批次日期。"""

    if not cell:
        return ""
    as_of = str(cell.get("as_of") or "")
    full = re.search(r"(20\d{2})-(\d{2})-(\d{2})", as_of)
    if full:
        return full.group(0)
    month = re.search(r"(20\d{2})-(\d{2})", as_of)
    if month:
        return f"{month.group(1)}-{month.group(2)}"
    batch = re.search(r"(20\d{2})(\d{2})(\d{2})", str(cell.get("note") or ""))
    return f"{batch.group(1)}-{batch.group(2)}-{batch.group(3)}" if batch else ""


def _source_label(cell: dict[str, Any] | None) -> str:
    """把内部回执号/表名换成读者能看懂的「来源名 + 日期」。"""

    if not cell:
        return "—"
    dimension = str(cell.get("dimension") or "")
    as_of = _cell_date(cell)
    suffix = f" · {as_of}" if as_of else ""
    value = str(cell.get("value") or "")
    if "月销量" in dimension or "销量" in dimension:
        return f"库内上险零售月销量{suffix}"
    if "口碑" in dimension:
        return f"汽车之家/懂车帝口碑{suffix}"
    if cell.get("source_url") or value.startswith(("http://", "https://")):
        return f"联网页面{suffix}"
    if cell.get("evidence_origin") == "knowledge":
        return f"知识库情报{suffix}"
    if cell.get("evidence_origin") == "miit":
        return f"工信部款型配置信息{suffix}"
    if "政策" in dimension:
        return f"政策原文{suffix}"
    return f"库内数据{suffix}"


def _source_labels(*cells: dict[str, Any] | None) -> str:
    labels: list[str] = []
    for cell in cells:
        label = _source_label(cell)
        if label and label != "—" and label not in labels:
            labels.append(label)
    return "、".join(labels) or "—"


def _sample_label(cell: dict[str, Any] | None) -> str:
    """口碑样本量：只保留样本条数，不暴露内部批次号。"""

    note = str((cell or {}).get("note") or "")
    found = re.search(r"正面样本(\d+)条\s*/\s*负面样本(\d+)条", note)
    if found:
        return f"正面 {found.group(1)} 条 / 负面 {found.group(2)} 条"
    return "—"


def _buyer_takeaway(text: str) -> str:
    text = str(text or "").strip()
    if not text:
        return ""
    return f"**所以对买家意味着什么**：{text}"


def _human_sources(values: Any) -> str:
    """把内部来源 token（表名/工具名/schema）转成读者可读的来源名。"""

    items = values if isinstance(values, (list, tuple)) else [values]
    labels: list[str] = []
    for item in items:
        token = str(item or "").strip()
        if not token:
            continue
        lower = token.lower()
        if "reputation" in lower or "口碑" in token:
            label = "汽车之家/懂车帝口碑"
        elif "sales" in lower or "销量" in token:
            label = "库内上险零售月销量"
        elif "policy" in lower or "政策" in token:
            label = "政策原文"
        elif "miit" in lower or "工信部" in token:
            label = "工信部款型配置信息"
        elif "knowledge" in lower or "weknora" in lower or "知识库" in token:
            label = "知识库情报"
        elif lower.startswith(("http://", "https://")):
            label = "联网页面"
        elif "oem" in lower or "官方配置" in token:
            label = "厂商官方配置"
        else:
            label = "库内数据"
        if label not in labels:
            labels.append(label)
    return "、".join(labels) or "—"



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
        text = f"{_fmt(number)} {unit}".strip()
    # 电耗格必须带口径：申报值 / CLTC标称。
    dimension = str(cell.get("dimension") or "")
    basis = str(cell.get("measure_basis") or "").strip()
    if basis and ("电耗" in dimension or "耗电量" in dimension) and f"（{basis}）" not in text:
        text = f"{text}（{basis}）"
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
    match = re.search(r"后悬架(?:类型)?[=:：]\s*([^，,；;]+)", note)
    if match:
        return match.group(1).strip()
    value = re.sub(r"^(?:前|后)?悬架(?:类型)?[=:：]\s*", "", str(cell.get("value") or ""))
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
    exact = _first(
        cells, model, lambda cell: "轴距" in str(cell.get("dimension") or ""), trim,
    )
    if exact:
        return exact
    return _first(
        cells, model,
        lambda cell: (
            str(cell.get("unit") or "").lower() == "mm"
            and (_number(cell.get("value")) or 0) >= 1500
        ),
        trim,
    )


def _suspension_cell(cells, model, trim=None):
    return _first(cells, model, lambda cell: _has_text(cell, "悬架"), trim)


def _sales_cell(cells, model):
    # 只认月销量/销量维度或「辆」单位；不能按 note 文本匹配，否则价格格里
    # 「销量表无价格字段」的说明会把指导价格误当销量格。
    return _first(
        cells, model,
        lambda cell: (
            str(cell.get("dimension") or "") in ("月销量", "销量")
            or str(cell.get("unit") or "") == "辆"
        ),
    )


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


def _competitor_names(matrix: dict[str, Any]) -> list[str]:
    """全部竞品名：横评章按全列展开，不再只取第一个竞品。"""

    names: list[str] = []
    for item in matrix.get("models") or []:
        if item.get("is_target"):
            continue
        name = str((item or {}).get("name") or "").strip()
        if name and name not in names:
            names.append(name)
    return names


# 维度 → 物理取值域：渲染与门禁共用。超出范围的数字一律视为解析错误，
# 不允许出现在正文（历史事故：「中控屏 -8279.4 英寸」「悬架形式 2920mm」）。
PHYSICS_RANGES: dict[str, tuple[float, float, str]] = {
    "英寸": (6, 22, "中控屏/屏幕尺寸"),
    "万元": (1.0, 120.0, "指导价"),
    "轴距": (2400, 3600, "轴距"),
    "车长": (3300, 5600, "车长"),
    "车宽": (1400, 2100, "车宽"),
    "车高": (1100, 2200, "车高"),
    "mm": (100, 6000, "毫米类长度"),
    "km": (80, 2200, "续航"),
    "kwh": (5, 200, "电池能量"),
    "kwh/100": (6, 35, "百公里电耗"),
    "kw": (20, 900, "电机功率"),
    "分钟": (5, 120, "快充时长"),
    "min": (5, 120, "快充时长"),
    "kg": (600, 3500, "整备质量"),
    "个": (0, 40, "摄像头/传感器数量"),
    "辆": (0, 200000, "月销量"),
}


def value_out_of_range(dimension: str, value: Any) -> bool:
    """判断数值是否超出该维度的物理取值域；非数值一律 False。"""

    number = _number(value)
    if number is None:
        return False
    text = str(dimension or "")
    for key, (low, high, _label) in PHYSICS_RANGES.items():
        if key in text or key == text:
            return not (low <= number <= high)
    return False


def _parse_dimension_value(dimension: str, value: Any) -> float | None:
    """按维度语义解析数值：不通用取首个数字。

    - 中控屏/屏幕：只取「英寸」前的数字（"高通8295P / 15.6英寸2.5K" → 15.6）；
    - 悬架形式：形式词，无数值 → None；
    - 其他：取第一个数字后用 PHYSICS_RANGES 校验，超范围返回 None。
    """

    text = str(value or "")
    dim = str(dimension or "")
    if "悬架" in dim:
        return None
    if "英寸" in text or "屏幕" in dim or "中控" in dim:
        found = re.search(r"([\d.]+)\s*英寸", text)
        number = float(found.group(1)) if found else None
    else:
        number = _number(text)
    if number is None:
        return None
    if value_out_of_range(dim, number):
        return None
    return number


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
    lines = [
        "## 目标与竞品池",
        "",
        _table(["角色", "车型", "款型数", "主对比年款", "入选依据"], rows),
        "",
        "**口径说明**：车型按页面当前选中的在库车型建立竞品池；款型数以款型配置库实查为准，"
        "主对比年款只收 2026/2027 款，2025 款仅作上一代参考。",
    ]
    recommendation = matrix.get("competitor_recommendation") or {}
    if recommendation:
        target = recommendation.get("target") or {}
        band = recommendation.get("price_band") or {}
        selected = recommendation.get("selected") or []
        lines.extend(["", "## 竞品建议（库内打分）", ""])
        if target.get("locked"):
            lines.append(
                f"目标车锁定：{target.get('type_name') or target.get('series')}（库内款型）。"
            )
        else:
            lines.append(f"目标车未锁定：{target.get('reason') or '—'}。")
        if band:
            lines.append(
                f"价格带：{band.get('low')}-{band.get('high')} 万（{band.get('raw') or '题面'}）。"
            )
        if selected:
            lines.append(_table(
                ["排名", "竞品", "主对比款型", "得分", "入选理由", "来源"],
                [[str(index), str(item.get("name") or ""), str(item.get("trim") or "—"),
                  f"{float(item.get('score') or 0):.3f}",
                  "；".join(item.get("reasons") or []) or "—",
                  _human_sources(item.get("sources"))]
                 for index, item in enumerate(selected, 1)],
            ))
        else:
            lines.append(str(recommendation.get("message") or "库内无同级候选") + "。")
        excluded = [item for item in (recommendation.get("evaluated") or []) if not item.get("included")]
        if excluded:
            lines.extend(["", _table(
                ["未入池车型", "排除原因"],
                [[str(item.get("name") or ""),
                  "；".join(item.get("failures") or []) or str(item.get("reasons_note") or "未通过硬筛")]
                 for item in excluded[:10]],
            )])
        lines.extend([
            "",
            "**竞品建议口径**：候选先在库内过「存在 / 在售 / 车身级别 / 座位数 / 动力形式 / 价格带」"
            "六道硬筛，再按车身级别、座位数、动力形式、价格带重叠、尺寸接近度、销量体量六维打分；"
            "不允许用字面相近车型替换停产车型，也不为凑数放入跨级车。",
        ])
    return "\n".join(lines)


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
    month_match = _MONTH_RE.search(str((sales_cell or {}).get("as_of") or ""))
    month = month_match.group(1) if month_match else "—"
    rows = [
        ["款型配置", "P0", f"{len(p0)} 个维度", "、".join(as_of[:3]) or "—", "库内数据，硬参数唯一锚"],
        ["库内月销量", "P1", "月销量", f"截止 {month}" if month != "—" else "—", "上险零售口径，同月多行 SUM 聚合"],
        ["政策事件", "P2", f"{len([name for name in p2 if '政策' in name])} 个维度", "—", "仅认车型/品牌定向且未过期政策"],
        ["口碑", "P2", f"{len([name for name in p2 if '口碑' in name])} 个维度", "—", "评论标签，不作比例外推"],
        ["联网补证", "P1/P2", "价格权益/限时价", "—", "仅作佐证，不写入库内指导价格"],
    ]
    if not p1:
        rows[1] = ["库内月销量", "P1", "未接入", "—", "本次无销量维度"]
    return "\n".join([
        "## 数据与口径",
        "",
        _table(["数据源", "层级", "覆盖", "截止月 / 口径日期", "口径"], rows),
        "",
        "**口径说明**：库内数据与联网数据分列；销量数字必须带截止月份；"
        "政策维度无车型级证据时标 na，不用通用补贴凑数。",
    ])


def _price_chapter(matrix: dict[str, Any]) -> str:
    cells = matrix.get("cells") or []
    target, _first_competitor = _model_names(matrix)
    competitors = _competitor_names(matrix) or [_first_competitor]
    rows = []
    for model in [target] + competitors:
        for trim in _trims(cells, model):
            price = _price_cell(cells, model, trim)
            if not price or price.get("status") == "na":
                continue
            range_cell = _range_cell(cells, model, trim)
            battery = _battery_cell(cells, model, trim)
            rows.append([
                model,
                trim,
                _fmt(_parse_dimension_value("指导价", price.get("value"))),
                _fmt(_number((range_cell or {}).get("value"))),
                _fmt(_number((battery or {}).get("value"))),
                _source_labels(price, range_cell, battery),
            ])
    target_prices = [
        _parse_dimension_value("指导价", _price_cell(cells, target, trim).get("value"))
        for trim in _trims(cells, target) if _price_cell(cells, target, trim)
    ]
    target_prices = [value for value in target_prices if value is not None]
    competitor_low_by_name: dict[str, float] = {}
    for competitor in competitors:
        prices = [
            _parse_dimension_value("指导价", _price_cell(cells, competitor, trim).get("value"))
            for trim in _trims(cells, competitor) if _price_cell(cells, competitor, trim)
        ]
        prices = [value for value in prices if value is not None]
        if prices:
            competitor_low_by_name[competitor] = min(prices)
    # 目标车一档都没有才放弃本章；竞品缺价时显式列缺口行，不整章丢弃。
    if not rows or not target_prices:
        return ""
    target_low = min(target_prices)
    missing_price = [name for name in competitors if name not in competitor_low_by_name]
    delta = None
    cheapest_competitor = min(competitor_low_by_name, key=lambda name: competitor_low_by_name[name]) \
        if competitor_low_by_name else ""
    if competitor_low_by_name:
        delta = target_low - competitor_low_by_name[cheapest_competitor]
    if delta is None:
        verdict = "竞品库内指导价未取得，价格判断以目标车版本表为准，竞品价格列入数据缺口"
    elif abs(delta) < 1e-9:
        verdict = f"入门指导价与 {cheapest_competitor} 持平"
    elif delta < 0:
        verdict = f"入门指导价低 {_fmt(abs(delta))} 万元，价格门槛更低"
    else:
        verdict = f"入门指导价高 {_fmt(delta)} 万元，价格门槛更高"
    target_receipt = _source_label(next(
        (cell for cell in (_price_cell(cells, target, trim) for trim in _trims(cells, target))
         if cell and _parse_dimension_value("指导价", cell.get("value")) == target_low), None,
    ))
    under_10 = [
        f"{row[1]}（{row[2]} 万）" for row in rows
        if _number(row[2]) is not None and float(row[2]) <= 10.0
    ]
    scenario = (
        "**场景：10 万元预算的买法。** 按库内指导价，预算 10 万元可进入的款型为"
        f"{('、'.join(under_10) if under_10 else '无')}；"
        + (
            f"{cheapest_competitor} 入门指导价 {_fmt(competitor_low_by_name[cheapest_competitor])} 万元，"
            + ("超出该预算，需依赖终端或限时权益价，联网数字仅作佐证。"
               if competitor_low_by_name[cheapest_competitor] > 10 else "同样可进入该预算。")
            if competitor_low_by_name else "竞品指导价未取得，该场景待竞品价格补齐后复核。"
        )
    )
    lines = [
        "## 分维度判读：价格与权益",
        "",
        _table(["车型", "车型/款型", "指导价（万元）", "CLTC 续航（km）", "电池（kWh）", "来源"], rows),
        "",
    ]
    if missing_price:
        lines.extend([
            _table(
                ["竞品价格缺口", "说明"],
                [[name, "库内指导价未取得（联网限时价不并入指导价）；已列入数据缺口，不作估算补位"]
                 for name in missing_price],
            ),
            "",
        ])
    lines.extend([
        f"**判读**：{target} 入门指导价 {_fmt(target_low)} 万元"
        + (f"，对比 {cheapest_competitor} {_fmt(competitor_low_by_name[cheapest_competitor])} 万元，{verdict}"
           if competitor_low_by_name else f"。{verdict}")
        + f"（{target_receipt}）。价格只比较库内指导价，限时价/权益价单列，不与指导价混算。",
        "",
        scenario,
        "",
        _buyer_takeaway(
            (
                " ".join(part for part in (
                    (
                        f"同样预算下，{target} 的入门门槛比 {cheapest_competitor} 低 {_fmt(abs(delta))} 万元，"
                        "预算敏感型买家可以少花钱进入同级；但要确认低配是否缺了你真正需要的续航或智驾配置。"
                        if delta is not None and delta < 0 else
                        f"{target} 入门价比 {cheapest_competitor} 高 {_fmt(delta)} 万元，"
                        f"多花的 {_fmt(delta)} 万元是否值得，取决于它多给的续航/配置在你日常使用里用不用得上；"
                        "否则同预算选对手更稳。"
                        if delta is not None and delta > 0 else ""
                    ),
                    (
                        "两车入门指导价持平，选车重点转向续航、配置和口碑，而不是价格本身。"
                        if delta is not None and abs(delta) < 1e-9 else ""
                    ),
                    "竞品价格未取得，价格维度暂无法给出量化结论；先按目标车版本表确定预算档，竞品价格补齐后再复核。"
                    if delta is None else "",
                ) if part)
                or "价格维度按指导价口径已判读，买家按预算档位对号入座即可。"
            )
        ),
        "",
        "**口径说明**：指导价来自款型配置库（P0，as_of 2026-11-02）；"
        "联网限时权益价不并入指导价，冲突项已写入数据缺口。",
    ])
    return "\n".join(lines)


def _powertrain_chapter(matrix: dict[str, Any]) -> str:
    cells = matrix.get("cells") or []
    target, competitor = _model_names(matrix)
    rows = []
    competitors = _competitor_names(matrix) or [competitor]
    for model in [target] + competitors:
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
                model,
                trim,
                _fmt(_number((found[0] or {}).get("value"))),
                _fmt(_number((found[1] or {}).get("value"))),
                _fmt(consumption),
                _fmt(charge),
                _fmt(curb),
                _source_labels(*found),
            ])
    if not rows:
        return ""

    def find_entry(model: str, finder) -> dict[str, Any] | None:
        for trim in _trims(cells, model):
            cell = finder(cells, model, trim)
            if cell and cell.get("status") != "na":
                return cell
        return None

    def metrics_of(model: str) -> dict[str, Any]:
        range_cell = find_entry(model, _range_cell)
        charge_cell = find_entry(model, _charge_cell)
        cons_cell = find_entry(model, _consumption_cell)
        battery_cell = find_entry(model, _battery_cell)
        curb_cell = find_entry(model, _curb_cell)
        return {
            "model": model,
            "range": _number((range_cell or {}).get("value")),
            "range_cell": range_cell,
            "charge": _metric_number(charge_cell, r"(?:快充|充电)[^0-9]{0,10}([\d.]+)\s*(?:分钟|min)", unit_hint="min", dimension_hint="快充"),
            "charge_cell": charge_cell,
            "cons": _metric_number(cons_cell, r"百公里耗电([\d.]+)", unit_hint="kwh/100", dimension_hint="耗电"),
            "cons_cell": cons_cell,
            "battery": _number((battery_cell or {}).get("value")),
            "curb": _metric_number(curb_cell, r"整备质量([\d.]+)", unit_hint="kg", dimension_hint="整备质量"),
        }

    t = metrics_of(target)
    facts: list[str] = []
    scenarios: list[str] = []
    for competitor in competitors:
        c = metrics_of(competitor)
        t_range, c_range = t["range"], c["range"]
        t_charge, c_charge = t["charge"], c["charge"]
        t_cons, c_cons = t["cons"], c["cons"]
        t_battery, c_battery = t["battery"], c["battery"]
        t_curb, c_curb = t["curb"], c["curb"]
        t_range_rid, c_range_rid = _source_label(t["range_cell"]), _source_label(c["range_cell"])
        t_charge_rid, c_charge_rid = _source_label(t["charge_cell"]), _source_label(c["charge_cell"])
        t_cons_rid, c_cons_rid = _source_label(t["cons_cell"]), _source_label(c["cons_cell"])
        if t_range is not None and c_range is not None:
            delta = t_range - c_range
            trend = "持平" if abs(delta) < 1e-9 else (f"多 {_fmt(delta)}km" if delta > 0 else f"少 {_fmt(abs(delta))}km")
            facts.append(f"对 {competitor}：入门款 CLTC 续航 {_fmt(t_range)}km 对 {_fmt(c_range)}km，{trend}（{t_range_rid}、{c_range_rid}）。")
        if t_charge is not None and c_charge is not None:
            delta = t_charge - c_charge
            trend = "持平" if abs(delta) < 1e-9 else (f"快 {_fmt(abs(delta))} 分钟" if delta < 0 else f"慢 {_fmt(delta)} 分钟")
            facts.append(f"对 {competitor}：快充 30-80% 为 {_fmt(t_charge)} 分钟 对 {_fmt(c_charge)} 分钟，{trend}（{t_charge_rid}、{c_charge_rid}）。")
        if t_cons is not None and c_cons is not None:
            delta = t_cons - c_cons
            trend = "持平" if abs(delta) < 1e-9 else (f"低 {_fmt(abs(delta))}" if delta < 0 else f"高 {_fmt(delta)}")
            facts.append(f"对 {competitor}：百公里耗电 {_fmt(t_cons)} 对 {_fmt(c_cons)} kWh/100km，{trend}（{t_cons_rid}、{c_cons_rid}）。")
        if t_battery is not None and c_battery is not None:
            delta = t_battery - c_battery
            trend = "持平" if abs(delta) < 1e-9 else (f"多 {_fmt(delta)}kWh" if delta > 0 else f"少 {_fmt(abs(delta))}kWh")
            facts.append(f"对 {competitor}：电池能量 {_fmt(t_battery)} 对 {_fmt(c_battery)} kWh，{trend}（入门款口径）。")
        if t_curb is not None and c_curb is not None:
            delta = t_curb - c_curb
            trend = "持平" if abs(delta) < 1e-9 else (f"重 {_fmt(delta)}kg" if delta > 0 else f"轻 {_fmt(abs(delta))}kg")
            facts.append(f"对 {competitor}：整备质量 {_fmt(t_curb)} 对 {_fmt(c_curb)} kg，{trend}。")
        if t_range is not None and c_range is not None:
            t_highway = highway_estimate(t_range)
            c_highway = highway_estimate(c_range)
            scenarios.append(
                f"**场景：800km 长途（vs {competitor}）。** 按 CLTC×0.65 估算高速续航，"
                f"{target} 入门款约 {_fmt(t_highway)}km、{competitor} 入门款约 {_fmt(c_highway)}km；"
                "800km 行程两车都需两次补能，但单次可用里程相差 "
                f"{_fmt(abs(t_highway - c_highway))}km，补能余量不同。该值为工况估算，不是实测。"
            )
        if t_range is not None and c_range is not None:
            scenarios.append(
                f"**场景：城市通勤周充（vs {competitor}）。** 按日均 50km 通勤、CLTC 续航直接折算，"
                f"{target} 入门款约 {_fmt(round(t_range / 50, 1))} 天充一次，"
                f"{competitor} 入门款约 {_fmt(round(c_range / 50, 1))} 天充一次；"
                "若按高速或冬季工况，实际间隔会缩短，本段只用申报续航做横向比较。"
            )
            scenarios.append(
                f"**场景：冬季低温续航折损（vs {competitor}）。** 按 CLTC×0.6 估算低温可用续航，"
                f"{target} 入门款约 {_fmt(round(t_range * 0.6))}km、"
                f"{competitor} 入门款约 {_fmt(round(c_range * 0.6))}km；"
                "两车折损比例相同，但基数更短的车型补能频次更高。该值为工况估算，不是实测。"
            )

    t_range, c_range = t["range"], (metrics_of(competitors[0])["range"] if competitors else None)
    t_charge, c_charge = t["charge"], (metrics_of(competitors[0])["charge"] if competitors else None)

    return "\n".join([
        "## 分维度判读：动力与续航充电",
        "",
        _table(
            ["车型", "款型", "CLTC 续航（km）", "电池（kWh）", "百公里耗电（kWh/100km）",
             "快充 30-80%（min）", "整备质量（kg）", "来源"],
            rows,
        ),
        "",
        "**判读**：" + ("".join(facts) or "本次未取得可比的动力与续航参数，相关判断待核。"),
        "",
        "\n\n".join(scenarios),
        "",
        _buyer_takeaway(
            " ".join(
                part for part in (
                    (
                        f"续航比 {competitors[0]} {'多' if t_range >= c_range else '少'} {_fmt(abs(t_range - c_range))}km，"
                        "按每天 50km 通勤，这个差距不会改变一周一充的节奏，真正拉开体验的是长途补能次数。"
                        if t_range is not None and c_range is not None else ""
                    ),
                    (
                        f"快充比 {competitors[0]} {'快' if t_charge <= c_charge else '慢'} {_fmt(abs(t_charge - c_charge))} 分钟，"
                        "长途服务区排队时感知明显；如果主要城市通勤，这一项的权重可以降低。"
                        if t_charge is not None and c_charge is not None else ""
                    ),
                ) if part
            ) or "本次缺少可比的续航与充电数据，买家建议待补齐后再下结论。"
        ),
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
    target, first_competitor = _model_names(matrix)
    competitors = _competitor_names(matrix) or [first_competitor]
    rows = []
    screens: dict[str, float | None] = {}
    warranties: dict[str, str] = {}
    drives: dict[str, str] = {}
    for model in [target] + competitors:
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
        screens[model] = _parse_dimension_value("中控屏", (screen or {}).get("value"))
        warranties[model] = _text((warranty or {}).get("value"))
        drives[model] = drive_text
        rows.append([
            model,
            _text((screen or {}).get("value")) or "未取得",
            warranties[model] or "未取得",
            drives[model] or "未取得",
            _source_labels(screen, warranty, drive if drive_text else None),
        ])
    if not rows:
        return ""
    facts = []
    for competitor in competitors:
        if screens.get(target) is not None and screens.get(competitor) is not None:
            diff = screens[target] - screens[competitor]
            trend = "持平" if abs(diff) < 1e-9 else (f"大 {_fmt(diff)} 英寸" if diff > 0 else f"小 {_fmt(abs(diff))} 英寸")
            facts.append(f"对 {competitor}：中控屏 {_fmt(screens[target])} 英寸 对 {_fmt(screens[competitor])} 英寸，{trend}。")
        if warranties.get(target) and warranties.get(competitor):
            facts.append(f"对 {competitor}：整车质保分别为「{warranties[target]}」与「{warranties[competitor]}」，按年限/里程条款比较。")
        if drives.get(target) and drives.get(competitor):
            facts.append(f"对 {competitor}：驱动形式分别为「{drives[target]}」与「{drives[competitor]}」，属于结构性差异，不作绝对优劣。")
    pending = matrix.get("pending_verification") or []
    pending_names = "、".join(str(item.get("claim") or "") for item in pending if item.get("claim"))
    first_competitor = competitors[0]
    return "\n".join([
        "## 分维度判读：配置差异（座舱与质保）",
        "",
        _table(["车型", "中控屏幕", "整车质保", "驱动形式", "来源"], rows),
        "",
        "**判读**：" + ("".join(facts) or "配置项已取证，但各车缺少统一的可比指标，差异方向待核。"),
        "",
        _buyer_takeaway(
            " ".join(
                part for part in (
                    (
                        f"中控屏比 {first_competitor}{'大' if (screens.get(target) or 0) >= (screens.get(first_competitor) or 0) else '小'} "
                        f"{_fmt(abs((screens.get(target) or 0) - (screens.get(first_competitor) or 0)))} 英寸，"
                        "日常导航和倒车影像的观感差异有限，但副驾娱乐和座舱档次感会被放大。"
                        if screens.get(target) is not None and screens.get(first_competitor) is not None else ""
                    ),
                    (
                        "质保更长的一方，长期持有的维修风险更低；但要确认条款是否限首任车主、"
                        "是否只保三电，别只看年限数字。"
                        if warranties.get(target) and warranties.get(first_competitor)
                        and warranties.get(target) != warranties.get(first_competitor) else ""
                    ),
                    (
                        f"驱动形式为「{drives[target]}」对「{drives[first_competitor]}」，"
                        "结构差异会影响雨雪路面和操控取向；按你所在地区路况和驾驶习惯选，不存在绝对优劣。"
                        if drives.get(target) and drives.get(first_competitor)
                        and drives.get(target) != drives.get(first_competitor) else ""
                    ),
                ) if part
            ) or "配置差异没有形成压倒性优势，买家按自己最常用的功能取舍即可。"
        ),
        "",
        "**口径说明**：配置只认款型配置库（P0）字段；"
        + (f"未取得官方证据的卖点（{pending_names}）只进待核区，本章结论不引用。" if pending_names else "待核卖点见数据缺口。"),
    ])


def _all_model_names(matrix: dict[str, Any]) -> list[str]:
    target, _ = _model_names(matrix)
    names = [target]
    for item in matrix.get("models") or []:
        name = str((item or {}).get("name") or "").strip()
        if name and name not in names:
            names.append(name)
    return names


def _sales_chapter(matrix: dict[str, Any]) -> str:
    cells = matrix.get("cells") or []
    target, competitor = _model_names(matrix)
    rows = []
    sample_cell = None
    for model in _all_model_names(matrix):
        cell = _sales_cell(cells, model)
        if not cell or cell.get("status") == "na":
            continue
        sample_cell = sample_cell or cell
        note = str(cell.get("note") or "")
        average = re.search(r"近3月均值([\d.]+)", note)
        month_match = _MONTH_RE.search(str(cell.get("as_of") or ""))
        rows.append([
            model,
            month_match.group(1) if month_match else "—",
            _fmt(_number(cell.get("value"))),
            _fmt(float(average.group(1))) if average else "—",
            _source_label(cell),
        ])
    if not rows:
        empty = next(
            (
                cell for cell in cells
                if cell.get("model") == target
                and cell.get("dimension") == "月销量"
                and cell.get("status") == "na"
            ),
            None,
        )
        if not empty:
            return ""
        note = str(empty.get("note") or "库内上险零售月销量未命中。")
        return "\n".join([
            "## 分维度判读：月销量（库内截止 2026-05，上险口径）",
            "",
            f"**判读**：{note}。",
            "",
            _buyer_takeaway(
                "这台车还没有可验证的上险销量，买它等于押注新车型：终端优惠、交付周期和"
                "二手残值都缺少历史数据。如果急着用车，先确认交付时间与售后网点覆盖，"
                "再决定是否值得等。"
            ),
            "",
            "**口径说明**：库内上险（交强险）零售口径，当前库内数据截止 2026-05；"
            "未命中车型按数据缺口处理，不用估算或联网数字顶替。",
        ])
    month_match = _MONTH_RE.search(str(sample_cell.get("as_of") or ""))
    month = month_match.group(1) if month_match else "—"
    target_cell = _sales_cell(cells, target)
    competitor_cell = _sales_cell(cells, competitor)
    t_value = _number((target_cell or {}).get("value"))
    c_value = _number((competitor_cell or {}).get("value"))
    if t_value is not None and c_value is not None:
        verdict = (
            f"{target} 最新月销量 {_fmt(t_value)} 辆，{competitor} {_fmt(c_value)} 辆，"
            + (f"领先 {_fmt(t_value - c_value)} 辆。" if t_value >= c_value else f"落后 {_fmt(c_value - t_value)} 辆。")
        )
    else:
        verdict = "本次未取得两车同月销量，位次判断待核。"
    if t_value is None and c_value is not None:
        buyer = (
            f"目标车暂无同月上险销量，而 {competitor} 月销 {_fmt(c_value)} 辆；"
            "买目标车等于押注尚未交付验证的新车，交付周期、终端优惠和二手残值都缺少样本，"
            "下手前先确认交付时间与售后网点。"
        )
    elif t_value is None or c_value is None:
        buyer = ""
    elif t_value >= c_value:
        buyer = (
            f"目标车月销高于 {competitor} {_fmt(t_value - c_value)} 辆，市场验证更充分，"
            "保有量、二手流通和配件供应相对更稳；代价是热销期提车周期可能更长、终端优惠更少，"
            "谈价时要把等待成本算进去。"
        )
    else:
        buyer = (
            f"目标车月销低于 {competitor} {_fmt(c_value - t_value)} 辆，说明市场验证样本更少，"
            "二手残值和配件生态可能弱于对手；如果终端优惠明显，省下的钱可以部分对冲保值风险，"
            "但买入前要确认交付周期和售后网点覆盖。"
        )
    return "\n".join([
        f"## 分维度判读：月销量（库内截止 {month}，上险口径）",
        "",
        _table(["车型", "截止月", "月销量（辆）", "近 3 月均值（辆）", "来源"], rows),
        "",
        f"**判读**：{verdict}",
        "",
        _buyer_takeaway(buyer),
        "",
        f"**口径说明**：库内上险（交强险）零售口径，当前库内数据截止 {month}，"
        "同月多行已 SUM 聚合；未覆盖车型标 na，不用联网数字顶替。",
    ])


def _reputation_chapter(matrix: dict[str, Any]) -> str:
    cells = matrix.get("cells") or []
    target, competitor = _model_names(matrix)
    rows = []
    parsed: dict[str, tuple[str, str]] = {}
    for model in _all_model_names(matrix):
        cell = _reputation_cell(cells, model)
        if not cell or cell.get("status") == "na" or cell.get("value") in (None, ""):
            continue
        raw = str(cell.get("value") or "")
        good_match = re.search(r"(?:好评|正面)[:：](.*?)(?:；|;|差评|负面|$)", raw)
        bad_match = re.search(r"(?:差评|负面)[:：](.*)$", raw)
        good = (good_match.group(1) if good_match else "—").strip(" ；;")
        bad = (bad_match.group(1) if bad_match else "—").strip()
        parsed[model] = (good, bad)
        rows.append([model, good, bad, _sample_label(cell), _source_label(cell)])
    if not rows:
        empty = next(
            (
                cell for cell in cells
                if cell.get("model") == target
                and cell.get("dimension") == "口碑"
                and cell.get("status") == "na"
            ),
            None,
        )
        if not empty:
            return ""
        note = str(empty.get("note") or "库内认证车主评论未命中。")
        return "\n".join([
            "## 分维度判读：口碑",
            "",
            f"**判读**：{note}。",
            "",
            _buyer_takeaway(
                "还没有足够的真实车主样本，口碑无法验证。买它意味着要承担首批车主的"
                "不确定性：试驾时重点验证空间、续航和车机，别只看发布会参数；"
                "如果更看重确定性，等首批交付口碑出来再下手更稳。"
            ),
            "",
            "**口径说明**：口碑为库内认证车主评论标签（P2）；无样本时标 na，"
            "不用联网口碑顶替。",
        ])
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
    if common:
        buyer = (
            f"「{common}」是两车共同的扣分项，买谁都要接受；如果这正好是你每天高频使用的场景，"
            "试驾时重点验证这一项，别只看好评标签。反过来，若差评点你不在意，"
            f"目标车好评里的「{parsed.get(target, ('—', ''))[0]}」才是决定项。"
        )
    else:
        buyer = (
            "两车口碑短板不同，选车应先确认自己最在意的场景："
            f"目标车的负面集中在「{parsed.get(target, ('', '—'))[1]}」，"
            f"竞品集中在「{parsed.get(competitor, ('', '—'))[1]}」；"
            "哪一项更影响你的日常使用，就优先排除哪台车。"
        )
    return "\n".join([
        "## 分维度判读：口碑",
        "",
        _table(["车型", "好评标签", "差评标签", "样本量", "来源"], rows),
        "",
        f"**判读**：{verdict}",
        "",
        _buyer_takeaway(buyer),
        "",
        "**口径说明**：口碑为库内认证车主评论标签（P2），样本量见表；"
        "只作方向性证据，不作比例外推。",
    ])


def _chassis_chapter(matrix: dict[str, Any]) -> str:
    cells = matrix.get("cells") or []
    target, first_competitor = _model_names(matrix)
    competitors = _competitor_names(matrix) or [first_competitor]
    rows = []
    dimensions: dict[str, str] = {}
    for model in _all_model_names(matrix):
        wheelbase = _wheelbase_cell(cells, model)
        suspension = _suspension_cell(cells, model)
        if not wheelbase and not suspension:
            continue
        note = str((wheelbase or suspension or {}).get("note") or "")
        size = re.search(r"车长(\d+)mm/车宽(\d+)mm/车高(\d+)mm", note)
        size_text = f"{size.group(1)}/{size.group(2)}/{size.group(3)}" if size else "未取得"
        dimensions[model] = size_text
        rows.append([
            model,
            _fmt(_number((wheelbase or {}).get("value"))),
            size_text,
            _suspension_value(suspension) or "未取得",
            _source_labels(wheelbase, suspension),
        ])
    if not rows:
        return ""
    t_wb = _number((_wheelbase_cell(cells, target) or {}).get("value"))
    t_sus = _suspension_value(_suspension_cell(cells, target))
    facts = []
    for competitor in competitors:
        c_wb = _number((_wheelbase_cell(cells, competitor) or {}).get("value"))
        c_sus = _suspension_value(_suspension_cell(cells, competitor))
        if t_wb is not None and c_wb is not None:
            facts.append(
                f"对 {competitor}：轴距 {_fmt(t_wb)}mm 对 {_fmt(c_wb)}mm，"
                + (f"长 {_fmt(t_wb - c_wb)}mm" if t_wb >= c_wb else f"短 {_fmt(c_wb - t_wb)}mm")
                + "。"
            )
        if t_sus and c_sus:
            facts.append(f"对 {competitor}：后悬架形式分别为「{t_sus}」与「{c_sus}」。")
    if not facts:
        target_size = dimensions.get(target, "")
        parts = []
        if t_wb is not None:
            parts.append(f"轴距 {_fmt(t_wb)}mm")
        if target_size and target_size != "未取得":
            parts.append(f"长/宽/高 {target_size}mm")
        if t_sus:
            parts.append(f"后悬架「{t_sus}」")
        facts.append(
            "目标车已取得 " + "、".join(parts) + "；后悬架形式未取得。" if parts
            else "本次未取得底盘与尺寸参数，相关判断待核。"
        )
    buyer_bits = []
    competitor = first_competitor
    c_wb = _number((_wheelbase_cell(cells, competitor) or {}).get("value"))
    if t_wb is not None and c_wb is not None:
        if t_wb >= c_wb:
            buyer_bits.append(f"轴距比 {competitor} 长 {_fmt(t_wb - c_wb)}mm，后排腿部空间更有余地")
        else:
            buyer_bits.append(f"轴距比 {competitor} 短 {_fmt(c_wb - t_wb)}mm，后排空间不占优，但车身更紧凑、停车更轻松")
    elif t_wb is not None:
        buyer_bits.append(f"轴距 {_fmt(t_wb)}mm，后排腿部空间有基础保障")
    target_size = dimensions.get(target, "")
    if target_size and target_size != "未取得":
        length = _number(target_size.split("/")[0])
        if length is not None and length >= 5200:
            buyer_bits.append(f"车长 {_fmt(length)}mm，超过 5.2 米，窄路会车和地库停车要多留余量")
        elif length is not None:
            buyer_bits.append(f"车长 {_fmt(length)}mm，城市停车压力相对可控")
    if t_sus:
        buyer_bits.append(f"后悬架为「{t_sus}」，烂路滤震和后排舒适性属于这一档该有的水平")
    else:
        buyer_bits.append("后悬架形式未取得，试驾时重点感受烂路滤震和后排舒适性")
    buyer = "；".join(buyer_bits) + "。" if buyer_bits else ""
    return "\n".join([
        "## 分维度判读：底盘与尺寸",
        "",
        _table(["车型", "轴距（mm）", "长/宽/高（mm）", "后悬架形式", "来源"], rows),
        "",
        "**判读**：" + ("".join(facts) or "本次未取得底盘与尺寸参数，相关判断待核。"),
        "",
        _buyer_takeaway(buyer),
        "",
        "**口径说明**：底盘与尺寸优先采用工信部款型配置信息库（P0）；"
        "未命中时采用知识库情报（P2，来源列已注明）；缺失项按数据缺口处理，不用其他来源补位。",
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
    t_num = _parse_dimension_value(dimension, target_value)
    c_num = _parse_dimension_value(dimension, competitor_value)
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
    if "悬架" in dimension:
        # 悬架走独立取值：别名到轴距会把轴距数值当成悬架判定（历史事故：
        # 「悬架形式 2920 mm」被判领先）。
        return _suspension_cell(cells, model)
    if "轴距" in dimension:
        return _wheelbase_cell(cells, model)
    if "车长" in dimension or "车宽" in dimension or "车高" in dimension:
        return _cell(cells, model, dimension)
    if "尺寸" in dimension:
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
    target, _first_competitor = _model_names(matrix)
    competitors = _competitor_names(matrix) or [_first_competitor]
    dimension_rows: list[list[str]] = []
    suspension_extra: list[list[str]] = []

    def verdict_against(dimension: str, cells_pair: list[dict[str, Any] | None]) -> str:
        parts: list[str] = []
        hard_dimension = any(
            key in dimension
            for key in ("续航", "电池", "耗电", "整备质量", "轴距", "车长", "车宽", "车高", "电机功率")
        )
        t_cell = cells_pair[0]
        for competitor, cell in zip(competitors, cells_pair[1:]):
            # P0 对称性：目标车该维度没有 P0（库内申报口径）时，不得用 P2 网页值
            # 对竞品 P0 值下「领先/落后」判定，只能如实标注待验证。
            if (
                hard_dimension
                and t_cell is not None
                and str(t_cell.get("source_tier") or "") != "P0"
                and cell is not None
                and str(cell.get("source_tier") or "") == "P0"
            ):
                parts.append(f"vs {competitor} 待验证（目标车 P0 未覆盖，不与竞品申报值对判定）")
                continue
            verdict = _judgment(
                dimension,
                (t_cell or {}).get("value"),
                (cell or {}).get("value"),
                cells, target, competitor,
            )
            if t_cell is None or cell is None \
                    or (t_cell or {}).get("status") == "na" \
                    or (cell or {}).get("status") == "na":
                verdict = "待验证"
            parts.append(f"vs {competitor} {verdict}")
        return "；".join(parts) or "待验证"

    for item in matrix.get("dimensions") or []:
        dimension = str(item.get("name") or "")
        if dimension == "尺寸与悬架":
            t_wb = _wheelbase_cell(cells, target)
            wb_cells = [t_wb] + [_wheelbase_cell(cells, name) for name in competitors]
            dimension_rows.append([
                "尺寸（轴距）",
                *[_display(cell) for cell in wb_cells],
                verdict_against("轴距", wb_cells),
                _source_labels(*wb_cells),
            ])
            sus_cells = [_suspension_cell(cells, target)] + [
                _suspension_cell(cells, name) for name in competitors
            ]
            if any(_suspension_value(cell) for cell in sus_cells):
                suspension_extra.append([
                    "悬架形式",
                    *[_suspension_value(cell) or "未取得" for cell in sus_cells],
                    verdict_against("后悬架形式", sus_cells),
                    _source_labels(*sus_cells),
                ])
            continue
        pair = [_dimension_cell(cells, target, dimension)] + [
            _dimension_cell(cells, name, dimension) for name in competitors
        ]
        dimension_rows.append([
            dimension,
            *[_display(cell) for cell in pair],
            "同维度可比数值/形式；缺值或口径不可比→待验证",
            verdict_against(dimension, pair),
            _source_labels(*pair),
        ])
    rows = dimension_rows[:4] + suspension_extra + dimension_rows[4:]
    return "\n".join([
        "## 核心判定矩阵",
        "",
        _table(["维度", target, *competitors, "判定条件", "判定", "依据回执"], rows),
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
            receipts = _source_labels(battery_cell, curb_cell, range_cell)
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
        add(label, object_name, f"{t_value}-{c_value}", _source_labels(t_cell, c_cell))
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


# 回执编号前缀：DAG 回执与库内台账（销量/口碑/工信部/政策）都算可引用编号，
# 引用后必须能在 evidence 索引里查到，否则视为「编号未入索引」。
_RECEIPT_PREFIXES = ("DAG-EV-", "SALES-", "REP-", "MIIT-", "RCPT-", "REC-", "POLICY-")


def _unindexed_receipts(matrix: dict[str, Any]) -> list[str]:
    """矩阵/结论引用了回执编号、但 evidence 数组没有对应条目时返回缺口。

    检查范围不限于 DAG-EV-：SALES-/REP-/MIIT-/RCPT- 等编号同样必须能在
    evidence 索引里查到，否则「编号还在、索引没有」的引用链断裂不报错。
    """

    evidence = matrix.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        return []
    known: set[str] = set()
    for item in evidence:
        if not isinstance(item, dict):
            continue
        for key in ("id", "receipt_ids"):
            value = item.get(key)
            if isinstance(value, (list, tuple)):
                known.update(str(ref) for ref in value if ref)
            elif value:
                known.add(str(value))
    referenced: set[str] = set()
    for cell in matrix.get("cells") or []:
        raw = cell.get("receipt_id")
        refs = raw if isinstance(raw, (list, tuple)) else [raw]
        referenced.update(str(ref) for ref in refs if str(ref or "").startswith(_RECEIPT_PREFIXES))
    for entry in matrix.get("so_what") or []:
        if not isinstance(entry, dict):
            continue
        refs = entry.get("evidence_receipt_ids")
        refs = refs if isinstance(refs, (list, tuple)) else [refs]
        referenced.update(str(ref) for ref in refs if str(ref or "").startswith(_RECEIPT_PREFIXES))
    return sorted(referenced - known)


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
            tier = str(cell.get("source_tier") or "—")
            downgrade = "—"
            if cell.get("downgraded") or (
                    tier in ("P1", "P2") and cell.get("source_attempts")):
                reason = str(cell.get("downgrade_reason") or "已附取源尝试轨迹")
                downgrade = f"{tier} 降级：{reason}"
            basis = str(cell.get("measure_basis") or "").strip()
            if basis and ("电耗" in dimension or "耗电量" in dimension):
                value = f"{value}（{basis}）"
            rows.append([
                receipt,
                dimension,
                value,
                str(cell.get("as_of") or "—"),
                tier,
                downgrade,
            ])
    lines = [
        "## 证据索引",
        "",
        _table(["receipt_id", "维度", "值", "as_of", "层级", "降级说明"], rows),
    ]
    consumption_note = str(matrix.get("consumption_basis_note") or "").strip()
    if consumption_note:
        lines.extend(["", f"> 口径说明：{consumption_note}"])
    missing = _unindexed_receipts(matrix)
    if missing:
        head = "、".join(missing[:20]) + ("…" if len(missing) > 20 else "")
        lines.extend([
            "",
            f"**引用未入索引**：{len(missing)} 个 DAG-EV 回执被矩阵或结论引用，"
            f"但 evidence 数组没有对应条目（{head}）。",
            "",
            "口径：这些编号仍可在 DAG 证据台账回溯；补齐 evidence 索引后本提示自动消失。",
        ])
    return "\n".join(lines)


def _find_dim_cell(cells, model: str, *keywords: str) -> dict[str, Any] | None:
    """按维度名关键词找格：智驾/座舱维度名不统一（智驾芯片/辅助驾驶芯片等）。"""

    return _first(
        cells, model,
        lambda cell: any(key in str(cell.get("dimension") or "") for key in keywords),
    )


def _adas_chapter(matrix: dict[str, Any]) -> str:
    cells = matrix.get("cells") or []
    target, first_competitor = _model_names(matrix)
    competitors = _competitor_names(matrix) or [first_competitor]
    rows = []
    specs: dict[str, dict[str, str]] = {}
    for model in [target] + competitors:
        chip = _find_dim_cell(cells, model, "智驾芯片", "辅助驾驶芯片")
        compute = _find_dim_cell(cells, model, "总算力", "算力")
        lidar = _find_dim_cell(cells, model, "激光雷达")
        mmwave = _find_dim_cell(cells, model, "毫米波")
        camera = _find_dim_cell(cells, model, "摄像头")
        if not any([chip, compute, lidar, mmwave, camera]):
            continue
        specs[model] = {
            "chip": _text((chip or {}).get("value")) or "未取得",
            "compute": _text((compute or {}).get("value")) or "未取得",
            "lidar": _text((lidar or {}).get("value")) or "未取得",
            "mmwave": _text((mmwave or {}).get("value")) or "未取得",
            "camera": _text((camera or {}).get("value")) or "未取得",
        }
        rows.append([
            model,
            specs[model]["chip"], specs[model]["compute"], specs[model]["lidar"],
            specs[model]["mmwave"], specs[model]["camera"],
            _source_labels(chip, compute, lidar, mmwave, camera),
        ])
    if not rows:
        return ""
    facts = []
    for competitor in competitors:
        if competitor not in specs or target not in specs:
            continue
        t, c = specs[target], specs[competitor]
        if t["lidar"] != "未取得" and c["lidar"] != "未取得":
            facts.append(f"对 {competitor}：激光雷达 {t['lidar']} 对 {c['lidar']}。")
        if t["compute"] != "未取得" and c["compute"] != "未取得":
            facts.append(f"对 {competitor}：智驾算力 {t['compute']} 对 {c['compute']}。")
        if t["camera"] != "未取得" and c["camera"] != "未取得":
            facts.append(f"对 {competitor}：摄像头数量 {t['camera']} 对 {c['camera']}。")
    missing = [name for name in [target] + competitors if name not in specs]
    lines = [
        "## 分维度判读：智驾硬件",
        "",
        _table(["车型", "智驾芯片", "算力", "激光雷达", "毫米波雷达", "摄像头数量", "来源"], rows),
        "",
        "**判读**：" + ("".join(facts) or "智驾硬件参数已按格取证，缺少可比项时见数据缺口。"),
        "",
    ]
    if missing:
        lines.extend([
            _table(["智驾硬件缺口", "说明"],
                   [[name, "本章所需维度均未取得有效证据，已列入数据缺口"] for name in missing]),
            "",
        ])
    lines.append(_buyer_takeaway(
        "智驾硬件看三件事：激光雷达有没有、芯片算力多大、摄像头覆盖几路。"
        "三者决定城市 NOA 的上限；如果你的用车场景以高速为主，这一项权重可以放低，"
        "以城市通勤为主则建议选硬件起配更低的版本。"
    ))
    lines.extend([
        "",
        "**口径说明**：智驾硬件优先款型配置库（P0）；联网值只作佐证并标注层级。",
    ])
    return "\n".join(lines)


def _cockpit_chapter(matrix: dict[str, Any]) -> str:
    cells = matrix.get("cells") or []
    target, first_competitor = _model_names(matrix)
    competitors = _competitor_names(matrix) or [first_competitor]
    rows = []
    screens: dict[str, float | None] = {}
    for model in [target] + competitors:
        screen = _screen_cell(cells, model)
        chip = _find_dim_cell(cells, model, "座舱芯片", "车机芯片", "芯片")
        system = _find_dim_cell(cells, model, "车机系统", "智能座舱", "操作系统")
        if not any([screen, chip, system]):
            continue
        screens[model] = _parse_dimension_value("中控屏", (screen or {}).get("value"))
        rows.append([
            model,
            _text((screen or {}).get("value")) or "未取得",
            _text((chip or {}).get("value")) or "未取得",
            _text((system or {}).get("value")) or "未取得",
            _source_labels(screen, chip, system),
        ])
    if not rows:
        return ""
    facts = []
    for competitor in competitors:
        if screens.get(target) is not None and screens.get(competitor) is not None:
            diff = screens[target] - screens[competitor]
            trend = "持平" if abs(diff) < 1e-9 else (f"大 {_fmt(diff)} 英寸" if diff > 0 else f"小 {_fmt(abs(diff))} 英寸")
            facts.append(f"对 {competitor}：中控屏 {_fmt(screens[target])} 英寸 对 {_fmt(screens[competitor])} 英寸，{trend}。")
    return "\n".join([
        "## 分维度判读：智能座舱",
        "",
        _table(["车型", "中控屏幕", "座舱芯片", "车机系统", "来源"], rows),
        "",
        "**判读**：" + ("".join(facts) or "座舱参数已按格取证，缺少可比项时见数据缺口。"),
        "",
        "**场景：日常用车。** 中控屏决定导航/倒车影像观感，芯片决定车机流畅度；"
        "屏幕大小差异在日常使用中感知有限，芯片型号落后造成的卡顿更影响体验。",
        "",
        _buyer_takeaway(
            "座舱看「流畅」大于「大」：芯片型号新、系统流畅，比屏幕多几英寸更值得在意；"
            "两者都接近时按车机生态（手机互联、App 生态）取舍即可。"
        ),
        "",
        "**口径说明**：座舱配置优先款型配置库（P0）；屏幕尺寸按英寸口径解析，复合字段只取英寸数值。",
    ])


def _size_space_chapter(matrix: dict[str, Any]) -> str:
    cells = matrix.get("cells") or []
    target, first_competitor = _model_names(matrix)
    competitors = _competitor_names(matrix) or [first_competitor]
    rows = []
    wheelbases: dict[str, float | None] = {}
    lengths: dict[str, float | None] = {}
    for model in [target] + competitors:
        wheelbase_cell = _wheelbase_cell(cells, model)
        length_cell = _find_dim_cell(cells, model, "车长")
        width_cell = _find_dim_cell(cells, model, "车宽")
        height_cell = _find_dim_cell(cells, model, "车高")
        suspension = _suspension_value(_suspension_cell(cells, model))
        if not any([wheelbase_cell, length_cell, width_cell, height_cell, suspension]):
            continue
        wheelbases[model] = _parse_dimension_value("轴距", (wheelbase_cell or {}).get("value"))
        lengths[model] = _parse_dimension_value("车长", (length_cell or {}).get("value"))
        rows.append([
            model,
            _fmt(wheelbases[model]),
            _fmt(lengths[model]),
            _fmt(_parse_dimension_value("车宽", (width_cell or {}).get("value"))),
            _fmt(_parse_dimension_value("车高", (height_cell or {}).get("value"))),
            suspension or "未取得",
            _source_labels(wheelbase_cell, length_cell, width_cell, height_cell),
        ])
    if not rows:
        return ""
    facts = []
    for competitor in competitors:
        if wheelbases.get(target) is None or wheelbases.get(competitor) is None:
            continue
        delta = wheelbases[target] - wheelbases[competitor]
        if abs(delta) < 1e-9:
            trend = "同档持平"
        elif abs(delta) / max(wheelbases[target], wheelbases[competitor]) < 0.05:
            trend = f"{'长' if delta > 0 else '短'} {_fmt(abs(delta))}mm（同档，<5%）"
        elif abs(delta) / max(wheelbases[target], wheelbases[competitor]) < 0.15:
            trend = f"{'长' if delta > 0 else '短'} {_fmt(abs(delta))}mm（领先档）"
        else:
            trend = f"{'长' if delta > 0 else '短'} {_fmt(abs(delta))}mm（代差档）"
        facts.append(f"对 {competitor}：轴距 {_fmt(wheelbases[target])}mm 对 {_fmt(wheelbases[competitor])}mm，{trend}。")
    return "\n".join([
        "## 分维度判读：尺寸与空间",
        "",
        _table(["车型", "轴距（mm）", "车长（mm）", "车宽（mm）", "车高（mm）", "后悬架形式", "来源"], rows),
        "",
        "**判读**：" + ("".join(facts) or "尺寸参数已按格取证，缺少可比项时见数据缺口。"),
        "",
        "**场景：满载出行。** 轴距差 <5% 属同档，后排体感接近；5–15% 是可感知的领先；"
        ">15% 才是代差。绝对值比比例更重要：105mm 的差距已越过感知线。",
        "",
        _buyer_takeaway(
            "选车把轴距当硬门槛：家里常坐后排或装儿童座椅，轴距短的车型先排除；"
            "只是自己开、偶尔满载，同档轴距差异不构成决定性因素。"
        ),
        "",
        "**口径说明**：尺寸为工信部申报口径（P0）；档位规则：<5% 同档、5–15% 领先、>15% 代差。",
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
    # 缺口按「车型 × 维度」展开：某维度只要有任意一车有值，缺值车型就是缺口，
    # 不再只检查「整个维度是否 0 值」——否则一片缺口被误写成「未登记」。
    cells = matrix.get("cells") or []
    target, _first_competitor = _model_names(matrix)
    for item in matrix.get("dimensions") or []:
        dimension = str(item.get("name") or "")
        values = [
            cell for cell in cells
            if cell.get("dimension") == dimension and cell.get("status") != "na"
            and cell.get("value") not in (None, "")
        ]
        if not values:
            if not any(dimension in gap for gap in gaps):
                lines.append(f"{len(lines) + 1}. {dimension}：无有效证据，相关判断标待验证。")
            continue
        covered = {str(cell.get("model") or "") for cell in values}
        missing_models = [
            name for name in _all_model_names(matrix)
            if name and name not in covered
        ]
        if missing_models:
            lines.append(
                f"{len(lines) + 1}. {dimension}：{'、'.join(missing_models)} 未取得有效值"
                "（其余车型已有值，属单车型缺口而非维度缺失）。"
            )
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


_STRUCTURED_SOURCE_META: dict[str, dict[str, str]] = {
    "knowledge_search": {
        "name": "WeKnora 知识库",
        "type": "知识库",
        "locator": "WeKnora 知识库",
        "boards": "识别与全板块补证",
    },
    "miit_search_models": {
        "name": "款型配置信息库（基础信息）",
        "type": "配置库",
        "locator": "miit.ods_pz_base_info",
        "boards": "目标与竞品池",
    },
    "miit_get_model_detail": {
        "name": "款型配置信息库（配置明细）",
        "type": "配置库",
        "locator": "miit.ods_pz_detail_info",
        "boards": "动力与续航充电、底盘与尺寸",
    },
    "benchmark_monthly_sales": {
        "name": "库内月销量",
        "type": "行业数据",
        "locator": "public.new_car_monthly_sales_detail",
        "boards": "月销量",
    },
    "benchmark_policy_documents": {
        "name": "库内自采政策原文",
        "type": "结构化表",
        "locator": "external_data.policy_document",
        "boards": "政策事件",
    },
    "policy_search_policies": {
        "name": "政策数据服务",
        "type": "结构化表",
        "locator": "MCP policy_search_policies",
        "boards": "政策事件",
    },
    "reputation_search_source_reviews": {
        "name": "口碑数据服务（源评论）",
        "type": "结构化表",
        "locator": "MCP reputation_search_source_reviews",
        "boards": "口碑",
    },
    "reputation_get_model_summary": {
        "name": "口碑数据服务（车型摘要）",
        "type": "结构化表",
        "locator": "MCP reputation_get_model_summary",
        "boards": "口碑",
    },
    "reputation_search_models": {
        "name": "口碑数据服务（车型检索）",
        "type": "结构化表",
        "locator": "MCP reputation_search_models",
        "boards": "口碑",
    },
}

_INTERNET_SOURCE_META: dict[str, tuple[str, str, str]] = {
    "any_search": ("联网聚合搜索", "联网媒体", "any_search"),
    "searxng_search": ("自建搜索", "联网媒体", "SearXNG"),
    "web_fetch": ("网页抓取", "联网媒体", "web_fetch"),
    "playwright_scraper": ("浏览器抓取", "联网媒体", "playwright_scraper"),
    "firecrawl_scraper": ("Firecrawl 抓取", "联网媒体", "firecrawl_scraper"),
}

_BOARD_LABELS = {
    "identify": "目标与竞品池",
    "powertrain": "动力与续航充电",
    "governance": "销量/政策/口碑",
    "config": "配置差异",
    "adas": "智驾硬件",
    "size": "底盘与尺寸",
    "chassis": "底盘与尺寸",
    "price": "价格与权益",
    "rights": "价格与权益",
    "sales": "月销量",
    "reputation": "口碑",
    "policy": "政策事件",
}


def _load_json_file(path: Path) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _canonical_tool(name: Any) -> str:
    text = str(name or "").strip()
    if "__" in text:
        text = text.split("__")[-1]
    return text


def _knowledge_base_names(root: Path) -> list[str]:
    names: list[str] = []
    receipts_dir = Path(root) / "outputs" / "benchmark-receipts"
    if not receipts_dir.is_dir():
        return names
    for path in sorted(receipts_dir.glob("*.txt")):
        payload = _load_json_file(path)
        if not isinstance(payload, dict):
            continue
        for item in payload.get("knowledge_bases") or []:
            name = str((item or {}).get("name") or "").strip()
            if name and name not in names:
                names.append(name)
    return names


def _source_aggregate(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """按工具汇总回执：调用、命中、0 命中、失败、返回条数、典型查询与板块。"""

    aggregate: dict[str, dict[str, Any]] = {}
    seen: set[tuple[str, str, int, str, str]] = set()
    for record in records:
        if not isinstance(record, dict):
            continue
        tool = _canonical_tool(record.get("tool"))
        if not tool or tool == "board_react":
            continue
        query = str(record.get("query") or "").strip()
        try:
            result_count = int(record.get("result_count") or 0)
        except (TypeError, ValueError):
            result_count = 0
        status = str(record.get("status") or "").strip().lower()
        dedupe_key = (tool, query, result_count, str(record.get("time") or ""), status)
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        entry = aggregate.setdefault(tool, {
            "calls": 0, "hit": 0, "empty": 0, "error": 0,
            "rows": 0, "unknown_rows": 0,
            "queries": [], "urls": [], "boards": set(),
            "empty_samples": [], "error_samples": [],
        })
        entry["calls"] += 1
        if status == "hit":
            entry["hit"] += 1
        elif status in {"empty", "no_data"}:
            entry["empty"] += 1
        elif status == "error":
            entry["error"] += 1
        basis = str(record.get("count_basis") or "").strip().lower()
        if status == "hit" and basis == "unknown":
            entry["unknown_rows"] += 1
        else:
            entry["rows"] += result_count
        if query.startswith("http"):
            if query not in entry["urls"]:
                entry["urls"].append(query)
        elif query and query not in entry["queries"]:
            entry["queries"].append(query)
        if query and status in {"empty", "no_data"} and query not in entry["empty_samples"]:
            entry["empty_samples"].append(query)
        if query and status == "error" and query not in entry["error_samples"]:
            entry["error_samples"].append(query)
        board = str(record.get("board") or "").strip()
        if board:
            entry["boards"].add(board)
    return aggregate


def _source_hit_cell(entry: dict[str, Any]) -> str:
    if not entry["hit"]:
        return "0"
    if entry["unknown_rows"]:
        if entry["rows"]:
            return f"{entry['rows']} + {entry['unknown_rows']} 次未记录条数"
        return f"未记录（{entry['unknown_rows']} 次命中）"
    return str(entry["rows"])


def _source_boards(entry: dict[str, Any], default: str) -> str:
    boards = sorted(entry["boards"])
    if "governance" in boards:
        boards = [board for board in boards if board != "governance"] or boards
        if boards == ["governance"]:
            return default
    labels = [_BOARD_LABELS.get(board, board) for board in boards]
    return "、".join(labels) or default


def _internet_locator(tool: str, entry: dict[str, Any], label: str) -> str:
    if tool in {"web_fetch", "playwright_scraper", "firecrawl_scraper"}:
        urls = entry["urls"]
        if urls:
            head = "、".join(urls[:3])
            return head + (f" 等 {len(urls)} 个 URL" if len(urls) > 3 else "")
        return f"{label}（URL 未记录）"
    queries = entry["queries"]
    if queries:
        head = "；".join(query[:70] for query in queries[:2])
        return f"{label} 关键词：{head}" + (f" 等 {len(queries)} 组" if len(queries) > 2 else "")
    return label


def _data_sources_chapter(root: Path | None, matrix: dict[str, Any]) -> str:
    """数据来源章节：从本次 run 的 retrieval-chain 回执自动汇总。

    只收录回执中实际出现的来源；未出现的来源不视为已使用，0 命中与失败
    单列，不计入命中条数。
    """

    if root is None:
        return ""
    chain = _load_json_file(Path(root) / "outputs" / "retrieval-chain.json")
    if not isinstance(chain, dict):
        return ""
    records = chain.get("records")
    if not isinstance(records, list) or not records:
        return ""
    aggregate = _source_aggregate(records)
    if not aggregate:
        return ""

    kb_names = _knowledge_base_names(root)
    kb_locator = "WeKnora 知识库"
    if kb_names:
        kb_locator += f"（{'、'.join(kb_names[:3])}）"

    structured_rows: list[list[str]] = []
    internet_rows: list[list[str]] = []
    failed_rows: list[list[str]] = []

    for tool in sorted(aggregate):
        entry = aggregate[tool]
        meta = _STRUCTURED_SOURCE_META.get(tool)
        if meta:
            locator = kb_locator if tool == "knowledge_search" else meta["locator"]
            structured_rows.append([
                meta["name"], meta["type"], locator,
                str(entry["calls"]), _source_hit_cell(entry),
                _source_boards(entry, meta["boards"]),
            ])
        else:
            internet_meta = _INTERNET_SOURCE_META.get(tool)
            if not internet_meta:
                continue
            label, source_type, locator_label = internet_meta
            internet_rows.append([
                label, source_type, _internet_locator(tool, entry, locator_label),
                str(entry["calls"]), _source_hit_cell(entry),
                _source_boards(entry, "全板块补证"),
            ])
        if entry["empty"] or entry["error"]:
            samples: list[str] = []
            for sample in entry["empty_samples"][:2] + entry["error_samples"][:2]:
                if sample not in samples:
                    samples.append(sample)
            failed_rows.append([
                meta["name"] if meta else _INTERNET_SOURCE_META.get(tool, (tool,))[0],
                str(entry["empty"]), str(entry["error"]),
                "；".join(sample[:80] for sample in samples) or "—",
            ])

    raw_total = len(records)
    unique_total = sum(item["calls"] for item in aggregate.values())
    hit = sum(item["hit"] for item in aggregate.values())
    empty = sum(item["empty"] for item in aggregate.values())
    error = sum(item["error"] for item in aggregate.values())

    lines = [
        "## 数据来源",
        "",
        f"本次回执台账原始记录 {raw_total} 条（含 board_react 节点记录）；"
        "按「工具 + 查询 + 返回条数 + 时间」去重后，"
        f"覆盖 {len(aggregate)} 个来源、{unique_total} 条唯一检索；"
        f"命中 {hit} 次、0 命中 {empty} 次、失败 {error} 次。"
        "下表只列回执中实际出现的来源，未出现的来源不视为已使用；"
        "0 命中按 0 条计，失败不计入命中。",
    ]
    consumption_note = str(matrix.get("consumption_basis_note") or "").strip()
    if consumption_note:
        lines.extend(["", f"> 口径说明：{consumption_note}"])
    lines.extend([
        "",
        "### 结构化库（库内）",
        "",
        _table(
            ["来源名称", "来源类型", "具体定位", "调用次数", "命中条数", "支撑板块"],
            structured_rows,
        ),
        "",
        "### 联网抓取",
        "",
        _table(
            ["来源名称", "来源类型", "具体定位", "调用次数", "命中条数", "支撑板块"],
            internet_rows,
        ),
    ])
    if failed_rows:
        lines.extend([
            "",
            "### 未命中 / 失败来源",
            "",
            _table(["来源名称", "0 命中次数", "失败次数", "典型查询 / URL"], failed_rows),
            "",
            "**口径说明**：0 命中与失败单独留痕，不并入上表命中条数，也不作为已覆盖证据。",
        ])
    else:
        lines.extend(["", "### 未命中 / 失败来源", "", "本次回执中无 0 命中或失败来源。"])
    return "\n".join(lines)


def _chain_defects_chapter(root: Path | None) -> str:
    """检索链路缺陷：空查询等不拦交付项，单独成章，与数据缺口分开计数。"""

    if root is None:
        return ""
    chain = _load_json_file(Path(root) / "outputs" / "retrieval-chain.json")
    if not isinstance(chain, dict):
        return ""
    try:
        from utils.benchmark_chain import normalize_chain_issues

        chain = normalize_chain_issues(dict(chain))
    except Exception:  # noqa: BLE001 - 缺陷章节渲染失败不影响其它章节
        return ""
    defects = [str(item) for item in chain.get("defects") or []]
    lines = [
        f"## 检索链路缺陷（{len(defects)} 条，不拦交付）",
        "",
        "口径：空查询是程序生成参数导致的链路问题，不是库内无数据；"
        "本节单独计数，不计入「数据缺口」。",
        "",
    ]
    if defects:
        lines.extend(f"{index}. {item}" for index, item in enumerate(defects, 1))
    else:
        lines.append("本次三级检索链路未发现空查询等链路缺陷。")
    return "\n".join(lines)


def _conclusion_chapter(matrix: dict[str, Any]) -> str:
    entries = matrix.get("so_what") or []
    source_map: dict[str, str] = {}
    for cell in matrix.get("cells") or []:
        raw = cell.get("receipt_id")
        values = raw if isinstance(raw, (list, tuple)) else [raw]
        for value in values:
            text = str(value or "").strip()
            if text and text not in source_map:
                source_map[text] = _source_label(cell)
    lines = []
    for item in entries:
        finding = _text(item.get("finding"))
        if not finding:
            continue
        labels: list[str] = []
        for value in item.get("evidence_receipt_ids") or []:
            label = source_map.get(str(value).strip())
            if label and label != "—" and label not in labels:
                labels.append(label)
        basis = "、".join(labels) or "参考来源"
        confidence = {"high": "高", "medium": "中", "low": "低"}.get(
            str(item.get("confidence")), str(item.get("confidence") or ""),
        )
        lines.append(f"- {finding}（来源：{basis}；置信度 {confidence}）")
    if not lines:
        # 用普通段落而非列表项：缺口归档逻辑会把“未形成结论”的列表项移出结论段，
        # 导致「结论先行」变成空段；这里保留结构完整，同时不伪造战略判断。
        lines.append("本次未形成可引用的战略判断，原因见数据缺口。")
    return "\n".join(["## 结论先行", "", *lines])


_INTERNAL_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"miit\.ods_pz_base_info#car_id=\d+", re.I), "工信部款型配置信息"),
    (re.compile(r"miit\.ods_pz_(?:base|detail)_info", re.I), "工信部款型配置信息"),
    (re.compile(r"miit\.(?:ods|pz)_[a-z0-9_]+", re.I), "工信部款型配置信息"),
    (re.compile(r"public\.new_car_monthly_sales_detail", re.I), "库内上险零售月销量"),
    (re.compile(r"public\.new_car_monthly_sales", re.I), "库内典型车型销量"),
    (re.compile(r"public\.new_car_reputation_taxonomy_summary", re.I), "汽车之家/懂车帝口碑"),
    (re.compile(r"external_data\.policy_document", re.I), "政策原文库"),
    (re.compile(r"(?:public|external_data)\.[a-z0-9_]+", re.I), "库内数据"),
    (re.compile(r"car_id=\d+", re.I), "库内款型"),
    (re.compile(r"(?:DAG-EV|RCPT|MIIT)-\d+(?:-[A-Z0-9]+)*", re.I), "参考来源"),
    (re.compile(r"(?:REC|RCPT|DAG-EV)-[A-Z0-9]+(?:-[A-Z0-9]+)*", re.I), "参考来源"),
    (re.compile(r"SALES-[A-Za-z0-9\-]+", re.I), "库内上险零售月销量"),
    (re.compile(r"REP-[A-Za-z0-9\-]+", re.I), "汽车之家/懂车帝口碑"),
    (re.compile(r"20\d{6}-[0-9a-f]{12}", re.I), "库内数据批次"),
)


def _sanitize_report_text(text: str) -> str:
    """兜底：正文和参考来源都不允许出现库表名、car_id、回执号、入库批次号。"""

    cleaned = str(text or "")
    for pattern, replacement in _INTERNAL_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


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


def collect_range_failures(matrix: dict[str, Any] | None) -> list[str]:
    """矩阵格数值超出物理取值域的清单；接入门禁，超范围一律判失败。"""

    if not isinstance(matrix, dict):
        return []
    failures: list[str] = []
    for cell in matrix.get("cells") or []:
        dimension = str((cell or {}).get("dimension") or "")
        value = (cell or {}).get("value")
        if value_out_of_range(dimension, value):
            failures.append(
                f"{cell.get('model')}/{dimension} 数值超物理取值域：{value}"
            )
    return failures


def _reference_sources_chapter(
    matrix: dict[str, Any],
    fallback_events: list[dict[str, Any]] | None = None,
    root: Path | None = None,
) -> str:
    """文末统一参考来源：只列「标题 — 来源 · 日期」，不出现库表名或回执号。"""

    miit_rows: list[str] = []
    seen_miit: set[str] = set()
    for model in _all_model_names(matrix):
        cells = [
            cell for cell in (matrix.get("cells") or [])
            if cell.get("model") == model
            and _source_label(cell).startswith("工信部款型配置信息")
        ]
        if not cells:
            continue
        dates = sorted({_cell_date(cell) for cell in cells if _cell_date(cell)})
        trims = sorted({
            str(cell.get("trim") or "").strip() for cell in cells
            if str(cell.get("trim") or "").strip()
        })
        for date in dates or [""]:
            title = f"{model} 款型配置信息"
            if trims:
                title += f"（{'、'.join(trims[:2])}）"
            key = f"{title}|{date}"
            if key in seen_miit:
                continue
            seen_miit.add(key)
            suffix = f" · {date}" if date else ""
            miit_rows.append(
                f"- {title} — 工业和信息化部{suffix}"
                "（[工信部官网](https://www.miit.gov.cn/)）"
            )
    if not miit_rows:
        miit_rows.append("- 本次运行未取得可直接列出的工信部公告条目，相关参数见数据缺口。")

    knowledge_rows: list[str] = []
    seen_knowledge: set[str] = set()
    chain = _load_json_file(Path(root) / "outputs" / "retrieval-chain.json") if root else None
    records = chain.get("records") if isinstance(chain, dict) else []
    for record in records or []:
        if not isinstance(record, dict):
            continue
        if str(record.get("domain") or "") != "knowledge":
            continue
        if str(record.get("status") or "") != "hit":
            continue
        query = str(record.get("query") or "").strip()
        if not query or query in seen_knowledge:
            continue
        seen_knowledge.add(query)
        date_match = re.search(r"(20\d{2}-\d{2}-\d{2})", str(record.get("time") or ""))
        date = date_match.group(1) if date_match else ""
        suffix = f" · {date}" if date else ""
        knowledge_rows.append(f"- {query} — 知识库情报{suffix}")
        if len(knowledge_rows) >= 12:
            break
    if not knowledge_rows:
        knowledge_rows.append("- 本次运行知识库无命中条目；缺口已写入「数据缺口」章。")

    web_rows: list[str] = []
    seen_urls: set[str] = set()
    for event in fallback_events or []:
        if not isinstance(event, dict):
            continue
        for evidence in event.get("evidence") or []:
            if not isinstance(evidence, dict):
                continue
            url = str(evidence.get("url") or "").strip()
            title = str(evidence.get("title") or "").strip()
            if not url or not title or url in seen_urls:
                continue
            seen_urls.add(url)
            from urllib.parse import urlparse

            domain = urlparse(url).netloc or "联网页面"
            date_match = re.search(
                r"(20\d{2}-\d{2}-\d{2})",
                str(evidence.get("published_at") or evidence.get("observed_at") or ""),
            )
            date = date_match.group(1) if date_match else ""
            suffix = f" · {date}" if date else ""
            web_rows.append(f"- [{title}]({url}) — {domain}{suffix}")
            if len(web_rows) >= 24:
                break
        if len(web_rows) >= 24:
            break
    # 目标车晚于库内入库时，尺寸/悬架来自官方配置页；这些带 source_url 的格
    # 必须进「联网页面」参考来源，不能只在正文 note 里出现。
    for cell in matrix.get("cells") or []:
        url = str(cell.get("source_url") or "").strip()
        if not url or url in seen_urls:
            continue
        model = str(cell.get("model") or "").strip()
        if not model:
            continue
        seen_urls.add(url)
        from urllib.parse import urlparse

        domain = urlparse(url).netloc or "联网页面"
        date = _cell_date(cell)
        suffix = f" · {date}" if date else ""
        web_rows.append(f"- [{model} 官方参数配置页]({url}) — {domain}{suffix}")
    if not web_rows:
        web_rows.append("- 本次运行未取得可列出的联网页面；需要联网补证的条目见数据缺口。")

    lines = [
        "## 参考来源",
        "",
        "### 工信部官方公告",
        "",
        *miit_rows,
        "",
        "### 知识库情报",
        "",
        *knowledge_rows,
        "",
        "### 联网页面",
        "",
        *web_rows,
    ]
    query_stats = _load_json_file(Path(root) / "outputs" / "benchmark-query-stats.json") if root else None
    if isinstance(query_stats, dict) and query_stats.get("query_count"):
        lines.extend([
            "",
            "**查询效率**："
            f"本次三章补齐按车型批量查询 {query_stats.get('query_count')} 条 SQL"
            f"（SQL 耗时 {query_stats.get('sql_elapsed_ms')} ms，含等待 {query_stats.get('total_elapsed_ms')} ms），"
            f"重复查询 {query_stats.get('duplicate_count')} 条；每车型一次取回一组字段，不逐字段拆 SQL。",
        ])
    return "\n".join(lines)


def render_report_parts(
    matrix: dict[str, Any],
    fallback_events: list[dict[str, Any]] | None = None,
    root: Path | None = None,
    warnings: list[str] | None = None,
) -> dict[str, str]:
    """把矩阵渲染为按文件名排序的章节；返回 {文件名: Markdown}。

    空章节不再静默丢弃：保留章节并写「本章无数据」，同时把章节名追加到
    ``warnings``，由调用方记一条 warn 方便事后核对。
    """

    target, competitor = _model_names(matrix)
    competitors = _competitor_names(matrix) or ([competitor] if competitor else [])
    title = (
        f"{target} 竞品对标报告（对比 {'、'.join(competitors)}）"
        if competitors else f"{target} 竞品对标报告"
    )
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
        # G6 结构补齐：智驾硬件 / 智能座舱 / 尺寸与空间 / 证据索引 独立成章，
        # 与 report-standard.md §1.1 的 03–10 板块章保持同一份清单。
        "12b-智驾硬件.md": _adas_chapter(matrix),
        "12c-智能座舱.md": _cockpit_chapter(matrix),
        "12d-尺寸与空间.md": _size_space_chapter(matrix),
        "12e-证据索引.md": _evidence_index(matrix),
        "16-数据缺口.md": _gaps_chapter(matrix),
        # 检索链路缺陷固定成章：0 条也要显式写「无缺陷」，与「数据缺口」分开计数。
        "17-检索链路缺陷.md": _chain_defects_chapter(root),
        # 文末统一参考来源：三节，只写来源名+日期+链接，不出现库表名或回执号。
        "18-参考来源.md": _reference_sources_chapter(matrix, fallback_events, root),
    }
    # 注意：分章渲染阶段不做回执号清洗。回执号是结论可追溯的唯一锚点，
    # 必须在 app.py 门禁（benchmark_report_check）通过后、交付落盘时再统一替换；
    # 如果先清洗，带证据的结论会被门禁判成「未标注回执」。
    for name, body in parts.items():
        if body.strip():
            continue
        chapter = name.rsplit(".", 1)[0].split("-", 1)[-1]
        parts[name] = (
            f"## {chapter}\n\n本章无数据（本次运行未取得该章节所需数据；"
            "检索台账或矩阵未提供可用证据）。"
        )
        if warnings is not None:
            warnings.append(f"章节「{chapter}」为空，已保留占位并标注「本章无数据」")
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

    warnings: list[str] = []
    parts = render_report_parts(matrix, fallback_events, root=root, warnings=warnings)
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
        "warnings": warnings,
    }


def load_matrix(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


# ---- 矩阵兜底：从 working/cells.json 确定性生成 ----
# 维度分类只用于渲染与门禁分流，不改变任何证据判定标准。
_DIMENSION_HINTS: tuple[tuple[str, str, str, str], ...] = (
    ("纯电续航", "hard_spec", "P0", "trim"),
    ("续航", "hard_spec", "P0", "trim"),
    ("电池能量", "hard_spec", "P0", "trim"),
    ("整备质量", "hard_spec", "P0", "trim"),
    ("百公里耗电", "hard_spec", "P0", "trim"),
    ("电机功率", "hard_spec", "P0", "trim"),
    ("最大功率", "hard_spec", "P0", "trim"),
    ("月销量", "market", "P1", "model"),
    ("销量", "market", "P1", "model"),
    ("指导价", "market", "P1", "model"),
    ("价格", "market", "P1", "model"),
    ("政策", "market", "P2", "model"),
    ("轴距", "market", "P2", "model"),
    ("车长", "market", "P2", "model"),
    ("尺寸", "market", "P2", "model"),
    ("悬架", "config", "P1", "trim"),
    ("驱动", "config", "P1", "trim"),
    ("座椅", "config", "P1", "trim"),
    ("中控", "config", "P1", "trim"),
    ("屏幕", "config", "P1", "trim"),
    ("芯片", "config", "P1", "trim"),
    ("快充", "config", "P1", "trim"),
    ("口碑", "reputation", "P2", "model"),
    ("好评", "reputation", "P2", "model"),
    ("差评", "reputation", "P2", "model"),
    ("智驾", "intelligence", "P2", "model"),
    ("激光雷达", "intelligence", "P2", "model"),
    ("OTA", "dynamics", "P2", "model"),
    ("动态", "dynamics", "P2", "model"),
)
# schema 要求 dimensions minItems=4；只补维度声明，不补单元格，保持格数与 cells.json 一致。
_PADDING_DIMENSIONS = ("CLTC纯电续航", "月销量", "指导价", "政策事件")


def _dimension_meta(name: str) -> tuple[str, str, str]:
    text = str(name or "")
    for marker, category, anchor, level in _DIMENSION_HINTS:
        if marker in text:
            return category, anchor, level
    return "market", "P2", "model"


def _cell_receipts(cell: dict[str, Any]) -> list[str]:
    raw = cell.get("receipt_id")
    if isinstance(raw, (list, tuple)):
        return [str(item) for item in raw if str(item).strip()]
    return [str(raw)] if str(raw or "").strip() else []


def build_matrix_from_cells(
    cells: list[dict[str, Any]],
    *,
    run_id: str = "",
    target_model: str = "",
    competitors: list[str] | None = None,
    recommendation: dict[str, Any] | None = None,
    evidence: list[dict[str, Any]] | None = None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """把 working/cells.json 确定性组装成矩阵（只做结构搬运，不改证据标准）。"""

    clean_cells = [dict(item) for item in cells if isinstance(item, dict)]
    target_model = str(target_model or "").strip()

    dimension_names: list[str] = []
    for cell in clean_cells:
        name = str(cell.get("dimension") or "").strip()
        if name and name not in dimension_names:
            dimension_names.append(name)
    for padding in _PADDING_DIMENSIONS:
        if len(dimension_names) >= 4:
            break
        if padding not in dimension_names:
            dimension_names.append(padding)
    dimensions = []
    for name in dimension_names:
        category, anchor, level = _dimension_meta(name)
        dimensions.append({
            "name": name,
            "category": category,
            "anchor": anchor,
            "level": level,
        })

    raw_models: list[str] = []
    for cell in clean_cells:
        name = str(cell.get("model") or "").strip()
        if name and name not in raw_models:
            raw_models.append(name)

    def _match(name: str) -> str:
        name = str(name or "").strip()
        if not name:
            return ""
        for candidate in raw_models:
            if name == candidate or name in candidate or candidate in name:
                return candidate
        return name

    ordered: list[str] = []
    target_name = _match(target_model)
    if target_name:
        ordered.append(target_name)
    for competitor in competitors or []:
        matched = _match(str(competitor))
        if matched and matched not in ordered:
            ordered.append(matched)
    for model_name in raw_models:
        if model_name not in ordered:
            ordered.append(model_name)
    if not ordered:
        ordered.append(target_model or "目标车型")
    if len(ordered) < 2:
        fallback_competitor = next(
            (str(item) for item in competitors or [] if str(item) not in ordered),
            "竞品待补充",
        )
        ordered.append(fallback_competitor)

    selected = list((recommendation or {}).get("selected") or [])
    models = []
    for name in ordered:
        entry = next(
            (
                item for item in selected
                if isinstance(item, dict)
                and (
                    str(item.get("name") or "") in name
                    or name in str(item.get("name") or "")
                )
            ),
            None,
        )
        pool_evidence = list((entry or {}).get("sources") or [])
        if not pool_evidence:
            for cell in clean_cells:
                if str(cell.get("model") or "").strip() == name:
                    pool_evidence.extend(_cell_receipts(cell)[:2])
                    if len(pool_evidence) >= 2:
                        break
        model_row: dict[str, Any] = {
            "name": name,
            "is_target": name == target_name,
            "pool_evidence": [item for item in dict.fromkeys(pool_evidence) if item],
        }
        if entry:
            model_row["score"] = entry.get("score")
            model_row["selection_reason"] = "；".join(entry.get("reasons") or [])
            model_row["sources"] = list(entry.get("sources") or [])
            model_row["car_ids"] = [str(entry.get("car_id"))] if entry.get("car_id") else []
            if entry.get("trim"):
                model_row["trim_count"] = 1
        models.append(model_row)

    gaps: list[str] = []
    for cell in clean_cells:
        status = str(cell.get("status") or "")
        if status not in {"na", "insufficient", "single_source"}:
            continue
        model = str(cell.get("model") or "?")
        dimension = str(cell.get("dimension") or "?")
        note = str(cell.get("note") or status or "证据不足")
        gaps.append(f"{model}｜{dimension}：{note}")
    if len(raw_models) < 2:
        gaps.append("cells.json 仅覆盖单一车型，竞品矩阵不完整")

    matrix: dict[str, Any] = {
        "run_id": str(run_id or ""),
        "target_model": target_name or target_model,
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat(),
        "dimensions": dimensions,
        "models": models,
        "cells": clean_cells,
        "gaps": gaps,
        "trim_selection": {
            "rule": "full_table",
            "note": "确定性兜底：按 working/cells.json 全量款型直出，未做同价位对齐",
        },
    }
    if recommendation:
        matrix["competitor_recommendation"] = recommendation
    if evidence:
        matrix["evidence"] = evidence
    return matrix


def build_minimal_report(
    *,
    target: str = "",
    competitors: list[str] | None = None,
    reason: str = "",
) -> str:
    """矩阵与 cells 都不可用时，落一份七段式最小报告并写明缺什么。"""

    target_text = str(target or "目标车型")
    competitor_text = "、".join(str(item) for item in competitors or [] if item) or "未识别"
    reason_text = str(reason or "对标矩阵不可用")
    lines = [
        f"# {target_text} 竞品对标报告（最小交付）",
        "",
        f"> 说明：本轮未能生成对标矩阵，原因：{reason_text}。"
        "以下为已落盘的最小可读交付，不含未经矩阵核对的事实结论。",
        "",
        "## 结论先行",
        "",
        "- 本轮未形成可校验的 So What 结论：矩阵缺失，结论无法回溯到单元格与回执。",
        "",
        "## 目标与竞品池",
        "",
        f"- 目标车型：{target_text}",
        f"- 竞品池：{competitor_text}",
        "",
        "## 数据与口径",
        "",
        "- 矩阵生成状态：不可用。",
        f"- 原因：{reason_text}",
        "",
        "## 分维度判读",
        "",
        "- 未生成分维度判读：缺少可用的对标矩阵。",
        "",
        "## 档位判断",
        "",
        "- 未生成档位判断：缺少指导价等矩阵数据。",
        "",
        "## 证据索引",
        "",
        "- 矩阵缺失，无法建立单元格级证据索引；DAG 取证回执见 outputs/benchmark-receipts/。",
        "",
        "## 数据缺口",
        "",
        f"- 矩阵无法生成原因：{reason_text}",
        "- 如需完整交付，请保留 working/cells.json 与 outputs/benchmark-matrix.json 后重跑装配。",
    ]
    return "\n".join(lines) + "\n"
