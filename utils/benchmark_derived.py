"""竞品对标派生指标纯函数：写作与验收共用，禁止模型口算。

每个函数只做一件事，输入是矩阵里的原始值（款型级），输出标准单位。
报告「派生指标」章按 `指标 | 车型/款型 | 值 | 算式 | 来源` 写，
验收器用同一个 eval_formula 复算，避免"写作一套、校验另一套"。
"""
from __future__ import annotations

import ast
import re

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
    # 2026-12-10：深度门禁回放暴露的真实派生指标，逐项补公式/输入/单位/区间。
    # 区间按乘用车物理量纲设定，越界即判失败；复算仍统一走 eval_formula。
    "每公里电费": {
        "unit": "元/km", "inputs": ("百公里电耗", "电价"),
        "formula": "百公里电耗*电价/100", "range": (0.005, 1.0),
    },
    "单位质量电耗": {
        "unit": "kWh/100km·t", "inputs": ("百公里电耗", "整备质量"),
        "formula": "百公里电耗/(整备质量/1000)", "range": (0.5, 20.0),
    },
    "整备质量/轴距": {
        "unit": "kg/m", "inputs": ("整备质量", "轴距"),
        "formula": "整备质量/(轴距/1000)", "range": (100.0, 2000.0),
    },
    "长轴比": {
        "unit": "", "inputs": ("车长", "轴距"),
        "formula": "车长/轴距", "range": (1.2, 2.5),
    },
    "算力比": {
        "unit": "倍", "inputs": ("芯片总算力",), "formula": "A/B", "range": (0.05, 50.0),
    },
    "万公里电费差": {
        "unit": "元", "inputs": ("每公里电费",),
        "formula": "(A-B)*10000", "range": (-1000000.0, 1000000.0),
    },
    "电耗相对差": {
        "unit": "%", "inputs": ("百公里电耗",),
        "formula": "(A/B-1)*100", "range": (-100.0, 1000.0),
    },
    "电池能量差": {
        "unit": "kWh", "inputs": ("电池能量",), "formula": "A-B", "range": (-150.0, 150.0),
    },
    "续航差": {
        "unit": "km", "inputs": ("CLTC纯电续航",), "formula": "A-B", "range": (-1500.0, 1500.0),
    },
    "指导价差": {
        "unit": "万元", "inputs": ("指导价",), "formula": "A-B", "range": (-120.0, 120.0),
    },
    # 2026-12-10 第三次 E2E 回放暴露的真实指标，同样逐项补公式/输入/单位/区间。
    "电耗差异": {
        "unit": "%", "inputs": ("百公里电耗",), "formula": "(A/B-1)*100", "range": (-100.0, 1000.0),
    },
    "整备质量差": {
        "unit": "kg", "inputs": ("整备质量",), "formula": "A-B", "range": (-1000.0, 1000.0),
    },
    "算力差": {
        "unit": "TOPS", "inputs": ("芯片总算力",), "formula": "A-B", "range": (-10000.0, 10000.0),
    },
    "销量体量倍数": {
        "unit": "倍", "inputs": ("月销量",), "formula": "A/B", "range": (0.01, 10000.0),
    },
    "轴距/车长比": {
        "unit": "%", "inputs": ("轴距", "车长"),
        "formula": "轴距/车长*100", "range": (30.0, 90.0),
    },
    "年电费差": {
        "unit": "元", "inputs": ("每公里电费",),
        "formula": "(A-B)*15000", "range": (-100000.0, 100000.0),
    },
    "10 万公里电耗差": {
        "unit": "kWh", "inputs": ("百公里电耗",),
        "formula": "(A-B)*1000", "range": (-10000.0, 10000.0),
    },
}

# 已按拍板口径退役：不得再作为派生指标写入报告。
# 续航/电池比与折算百公里电耗严格互为倒数（乘积=100），属重复信息；
# 智驾硬件总件数把激光/毫米波/摄像头相加，量纲不同，不能用于能力比较。
RETIRED_METRICS: dict[str, str] = {
    "续航/电池比": "折算百公里电耗",
    "单位电量续航": "折算百公里电耗",
    # 单位电量续航的领先幅度仍是同一口径的重复信息，统一换算成电耗相对差。
    "单位电量续航领先幅度": "电耗相对差",
    "智驾硬件总件数": "分项列出激光雷达/毫米波雷达/摄像头数量，不作合计",
    # 原始参数不是派生指标：无算式可复算，只能进配置表按原值引用。
    "已知最高算力": "芯片总算力（在配置表按款型原值引用，不放进派生指标表）",
}


def _metric_base(name: str) -> str:
    """去掉括号单位后的指标名。"""

    return re.sub(r"[（(].*?[)）]", "", str(name or "")).strip()


def metric_spec(name: str) -> dict[str, object] | None:
    """按指标名查白名单；名称可带单位括号或车型对前缀（如「N7/A06 算力比」）。"""

    base = _metric_base(name)
    spec = DERIVED_METRICS.get(base)
    if spec is not None:
        return spec
    # 车型对前缀只认空白分隔的最后一个词，避免把任意长句误当指标名。
    tokens = [item for item in re.split(r"[\s　]+", base) if item]
    if len(tokens) > 1:
        return DERIVED_METRICS.get(tokens[-1])
    return None


_KNOWN_UNITS = {
    str(spec["unit"]) for spec in DERIVED_METRICS.values() if str(spec["unit"])
}


def _unit_token(unit: str) -> str:
    """括号里常写成「元/km，电价 0.6 元/kWh」，取第一个逗号前的单位部分。"""

    return re.split(r"[，,；;、\s]+", str(unit or "").strip(), maxsplit=1)[0]


def strip_retired_metric_rows(report: str) -> tuple[str, list[str]]:
    """删除报告表格中的退役派生指标行；返回清洗后文本与被删指标名。"""

    text = str(report or "")
    kept: list[str] = []
    removed: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("|"):
            cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            if cells and _metric_base(cells[0]) in RETIRED_METRICS:
                removed.append(cells[0])
                continue
        kept.append(line)
    cleaned = "\n".join(kept)
    if text.endswith("\n"):
        cleaned += "\n"
    return cleaned, removed


def validate_derived(name: str, value: float | None, unit: str = "") -> list[str]:
    """白名单 + 单位 + 区间校验；返回问题清单，空表示合法。"""

    spec = metric_spec(name)
    if spec is None:
        retired = RETIRED_METRICS.get(_metric_base(name))
        if retired:
            return [f"派生指标已退役：{name}；改用 {retired}"]
        return [f"派生指标不在白名单：{name}"]
    issues: list[str] = []
    expected_unit = str(spec["unit"])
    if unit:
        token = _unit_token(unit)
        # 括号内可能是指标说明而不是单位；只有可识别单位才做严格比对。
        if token in _KNOWN_UNITS and token != expected_unit:
            issues.append(f"派生指标单位不合法：{name} 应为 {expected_unit}，实际 {token}")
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
    """安全求值只含 + - * / 与括号的算式（× ÷ − 与全角括号自动归一）。

    支持「先算 A；再 / B * 100」这类链式写法：分号+「再」后的片段接续
    前一步结果；其余情况仍是单表达式。无法解析、出现标识符或除零返回 None。
    """

    parts = re.split(r"[；;，,]\s*再\s*", str(formula or "").strip())
    if not parts or not parts[0].strip():
        return None
    value = _eval_single(parts[0])
    for part in parts[1:]:
        if value is None:
            return None
        segment = part.strip()
        if not segment:
            return None
        if segment[0] in "+-*/×÷−":
            value = _eval_single(f"({value}){segment}")
        else:
            value = _eval_single(segment)
    return value


def _eval_single(formula: str) -> float | None:
    expr = (
        str(formula or "").strip()
        .replace("×", "*").replace("÷", "/").replace("−", "-")
        .replace("（", "(").replace("）", ")")
    )
    expr = re.sub(r"\s+", "", expr)
    if not expr:
        return None
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        return None

    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, (int, float))
            and not isinstance(node.value, bool)
        ):
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = _eval(node.operand)
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.BinOp):
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                return left / right
        raise ValueError("unsupported expression")

    try:
        return _eval(tree)
    except (ValueError, ZeroDivisionError, RecursionError):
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
