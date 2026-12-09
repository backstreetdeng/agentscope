"""竞品对标派生指标纯函数：写作与验收共用，禁止模型口算。

每个函数只做一件事，输入是矩阵里的原始值（款型级），输出标准单位。
报告「派生指标」章按 `指标 | 车型/款型 | 值 | 算式 | 来源` 写，
验收器用同一个 eval_formula 复算，避免"写作一套、校验另一套"。
"""
from __future__ import annotations

import re

_OPERAND_RE = re.compile(r"^[\d.]+$")

# 派生指标白名单：指标名、输入字段、算式、单位、合法区间。
# 报告只能写这里列出的指标；名称中的括号不作为匹配键。
DERIVED_METRICS: dict[str, dict[str, object]] = {
    "电池质量能量比": {
        "unit": "kWh/吨", "inputs": ("电池能量", "整备质量"),
        "formula": "电池能量/整备质量*1000", "range": (10.0, 80.0),
    },
    "折算百公里电耗": {
        "unit": "kWh/100km", "inputs": ("电池能量", "CLTC纯电续航"),
        "formula": "电池能量/CLTC纯电续航*100", "range": (5.0, 40.0),
    },
    "单位质量续航": {
        "unit": "km/吨", "inputs": ("CLTC纯电续航", "整备质量"),
        "formula": "CLTC纯电续航/整备质量*1000", "range": (100.0, 700.0),
    },
    "入门指导价差": {
        "unit": "万元", "inputs": ("指导价",), "formula": "A-B", "range": (-120.0, 120.0),
    },
    "入门续航差": {
        "unit": "km", "inputs": ("CLTC纯电续航",), "formula": "A-B", "range": (-1500.0, 1500.0),
    },
    "入门电池能量差": {
        "unit": "kWh", "inputs": ("电池能量",), "formula": "A-B", "range": (-150.0, 150.0),
    },
    "月销量差": {
        "unit": "辆", "inputs": ("月销量",), "formula": "A-B", "range": (-200000.0, 200000.0),
    },
    "轴距差": {
        "unit": "mm", "inputs": ("轴距",), "formula": "A-B", "range": (-1500.0, 1500.0),
    },
    "中控屏尺寸差": {
        "unit": "英寸", "inputs": ("中控屏幕尺寸",), "formula": "A-B", "range": (-16.0, 16.0),
    },
    # 兼容历史报告/测试中的简称；单位与区间和完整名一致。
    "折算电耗": {
        "unit": "kWh/100km", "inputs": ("电池能量", "CLTC纯电续航"),
        "formula": "电池能量/CLTC纯电续航*100", "range": (5.0, 40.0),
    },
    "前后悬合计": {
        "unit": "mm", "inputs": ("车长", "轴距"), "formula": "车长-轴距", "range": (0.0, 5000.0),
    },
    "价格差": {
        "unit": "万元", "inputs": ("指导价",), "formula": "A-B", "range": (-120.0, 120.0),
    },
}


def metric_spec(name: str) -> dict[str, object] | None:
    """按指标名（去掉括号单位）查白名单；未登记返回 None。"""

    base = re.sub(r"[（(].*?[)）]", "", str(name or "")).strip()
    return DERIVED_METRICS.get(base)


def validate_derived(name: str, value: float | None, unit: str = "") -> list[str]:
    """白名单 + 单位 + 区间校验；返回问题清单，空表示合法。"""

    spec = metric_spec(name)
    if spec is None:
        return [f"派生指标不在白名单：{name}"]
    issues: list[str] = []
    expected_unit = str(spec["unit"])
    if unit and unit != expected_unit:
        issues.append(f"派生指标单位不合法：{name} 应为 {expected_unit}，实际 {unit}")
    if value is None:
        issues.append(f"派生指标无值或不可复算：{name}")
        return issues
    low, high = spec["range"]  # type: ignore[misc]
    if not (float(low) <= value <= float(high)):
        issues.append(
            f"派生指标量纲越界：{name}={value}，合法区间 {low}~{high} {expected_unit}"
        )
    return issues



def eval_formula(formula: str) -> float | None:
    """求值只含 + - * / 与括号外数字的算式（× ÷ 自动归一）。

    支持从左到右的线性算式；无法解析或除零返回 None，由调用方判失败。
    """

    expr = str(formula or "").strip().replace("×", "*").replace("÷", "/").replace("−", "-")
    expr = re.sub(r"\s+", "", expr)
    if not expr or not re.fullmatch(r"[\d.+\-*/]+", expr):
        return None
    tokens = re.findall(r"\d*\.?\d+|[+\-*/]", expr)
    if not tokens or any(not (_OPERAND_RE.fullmatch(tok) or tok in "+-*/") for tok in tokens):
        return None
    try:
        total = float(tokens[0])
        i = 1
        while i + 1 < len(tokens):
            op, value = tokens[i], float(tokens[i + 1])
            if op == "+":
                total += value
            elif op == "-":
                total -= value
            elif op == "*":
                total *= value
            elif op == "/":
                if value == 0:
                    return None
                total /= value
            else:
                return None
            i += 2
        return total if i == len(tokens) else None
    except (ValueError, IndexError):
        return None


def battery_mass_ratio(battery_kwh: float, curb_kg: float) -> float | None:
    """电池质量能量比（kWh/吨）= 电池能量 / 整备质量 × 1000。"""

    return round(battery_kwh / curb_kg * 1000, 2) if curb_kg else None


def converted_consumption(battery_kwh: float, cltc_km: float) -> float | None:
    """折算百公里电耗（kWh/100km）= 电池能量 / CLTC 续航 × 100。"""

    return round(battery_kwh / cltc_km * 100, 2) if cltc_km else None


def range_per_mass(cltc_km: float, curb_kg: float) -> float | None:
    """单位质量续航（km/吨）= CLTC 续航 / 整备质量 × 1000。"""

    return round(cltc_km / curb_kg * 1000, 2) if curb_kg else None


def highway_estimate(cltc_km: float, factor: float = 0.65) -> float:
    """高速估算续航（km）：CLTC × 折损系数，默认 0.65，仅作工况估算。"""

    return round(cltc_km * factor, 1)


def wheelbase_ratio(wheelbase_mm: float, length_mm: float) -> float | None:
    """轴距占车长比例（%）= 轴距 / 车长 × 100，车型级空间效率指标。"""

    return round(wheelbase_mm / length_mm * 100, 2) if length_mm else None


def total_overhang(length_mm: float, wheelbase_mm: float) -> float | None:
    """前后悬合计（mm）= 车长 - 轴距，车型级。"""

    return round(length_mm - wheelbase_mm, 1) if length_mm and wheelbase_mm else None


def price_gap(price_a: float, price_b: float) -> float:
    """价差（万元）= A - B，正数表示 A 更贵。"""

    return round(price_a - price_b, 2)


def sales_gap(sales_a: float, sales_b: float) -> float:
    """销量差（辆）= A - B，正数表示 A 更多。"""

    return round(sales_a - sales_b, 1)


def consumption_gap(consumption_a: float, consumption_b: float) -> float:
    """能耗差（kWh/100km）= A - B，正数表示 A 更费电。"""

    return round(consumption_a - consumption_b, 2)
