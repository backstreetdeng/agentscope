"""竞品对标矩阵交叉校验规则库（MKT-001 / S5）。

规则来源：skills/competitor-benchmarking/references/evidence-rules.md。
被 validate_matrix.py（skill 包验收器）与后续 agent 交付门禁复用。
本模块为纯函数规则，不连库；P0 硬参数对账（连库）在 S7 代表性任务验收时以
真实 miit 配置值执行，见 tools.miit_tools.MiitService。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from jsonschema import validate as _jsonschema_validate
from jsonschema.exceptions import ValidationError

_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "skills" / "competitor-benchmarking" / "assets" / "matrix-schema.json"

# 价格阶梯四级：禁止合并为单一"价格"维度。
PRICE_TIERS = ("指导价", "先享价", "限时价", "经销商价")
_SINGLE_PRICE_NAMES = {"价格", "售价", "终端价", "成交价", "起售价"}


def _schema() -> dict[str, Any]:
    return json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))


def _hard_dimensions(matrix: dict[str, Any]) -> set[str]:
    return {d["name"] for d in matrix.get("dimensions", []) if d.get("category") == "hard_spec"}


def validate_schema(matrix: dict[str, Any]) -> list[str]:
    """契约校验：assets/matrix-schema.json。"""
    try:
        _jsonschema_validate(matrix, _schema())
        return []
    except ValidationError as exc:
        return [f"schema 校验失败：{exc.message} @ {'/'.join(str(p) for p in exc.absolute_path)}"]


def validate_cells(matrix: dict[str, Any]) -> list[str]:
    """单元格完整性：receipt_id / as_of / source_tier / status；disputed 双边呈现。"""
    errors: list[str] = []
    for c in matrix.get("cells", []):
        model = c.get("model", "?")
        dim = c.get("dimension", "?")
        status = c.get("status")
        if status == "na":
            continue
        if not c.get("receipt_id"):
            errors.append(f"{dim}/{model}: 非 na 格缺少 receipt_id")
        if not c.get("as_of"):
            errors.append(f"{dim}/{model}: 缺少 as_of")
        if not c.get("source_tier"):
            errors.append(f"{dim}/{model}: 缺少 source_tier")
        if status == "disputed":
            note = c.get("note") or ""
            if not any(k in note for k in ("口径", "时效", "立场")):
                errors.append(f"{dim}/{model}: disputed 格 note 未标注冲突类型（口径/时效/立场）")
    return errors


def validate_p0_anchor(matrix: dict[str, Any], miit_dsn: str | None = None) -> list[str]:
    """硬参数 P0 锚定校验（声明层；连库对账 S7 执行）。

    规则：硬参数格非 insufficient 时 source_tier 必须为 P0 且带 receipt_id；
    insufficient 格必须注明"无申报记录"，不得用媒体值顶替。
    """
    errors: list[str] = []
    hard = _hard_dimensions(matrix)
    for c in matrix.get("cells", []):
        if c.get("dimension") not in hard:
            continue
        model = c.get("model", "?")
        dim = c.get("dimension", "?")
        if c.get("status") == "insufficient":
            if "无申报" not in (c.get("note") or ""):
                errors.append(f"{dim}/{model}: insufficient 但未注明无申报记录")
            continue
        if c.get("source_tier") != "P0":
            errors.append(f"{dim}/{model}: 硬参数必须以 P0（款型配置信息）为锚，当前 {c.get('source_tier')}")
        if not c.get("receipt_id"):
            errors.append(f"{dim}/{model}: 硬参数缺少 receipt_id")
    return errors


def validate_price_tiers(matrix: dict[str, Any]) -> list[str]:
    """价格阶梯：禁止单一"价格"维度，须分列 指导价/先享价/限时价/经销商价。"""
    errors: list[str] = []
    dims = [d["name"] for d in matrix.get("dimensions", [])]
    single = [d for d in dims if d in _SINGLE_PRICE_NAMES]
    if single:
        errors.append(f"价格未分列阶梯（出现单一维度 {sorted(single)}），应分列 {'/'.join(PRICE_TIERS)}")
    return errors


# 关键配置/卖点：只认厂商官方配置页与工信部公告，媒体转述不算证据。
CONFIG_CATEGORY = "config"
CONFIG_ORIGINS = {"miit": "工信部公告", "oem_config": "厂商官方配置页"}


def validate_config_evidence(matrix: dict[str, Any]) -> list[str]:
    """关键配置/卖点证据校验：来源限官方配置页/工信部公告，缺证据只能进待核区。"""

    errors: list[str] = []
    config_dims = {
        str(item.get("name"))
        for item in matrix.get("dimensions", [])
        if item.get("category") == CONFIG_CATEGORY
    }
    for cell in matrix.get("cells", []):
        if cell.get("dimension") not in config_dims:
            continue
        model = cell.get("model", "?")
        dim = cell.get("dimension", "?")
        if cell.get("status") == "na":
            continue
        origin = cell.get("evidence_origin")
        if origin not in CONFIG_ORIGINS:
            errors.append(f"{dim}/{model}: 配置证据须标注 evidence_origin 为 miit 或 oem_config")
        if cell.get("source_tier") not in {"P0", "P1"}:
            errors.append(f"{dim}/{model}: 配置证据只认官方配置页(P1)与工信部公告(P0)，当前 {cell.get('source_tier')}")
        if not cell.get("receipt_id"):
            errors.append(f"{dim}/{model}: 配置格缺少 receipt_id（公告记录号或官方配置页 URL）")
    for index, item in enumerate(matrix.get("pending_verification") or [], start=1):
        if not isinstance(item, dict) or not str(item.get("claim", "")).strip():
            errors.append(f"pending_verification[{index}]: 待核卖点缺少 claim 字段")
    return errors



# ---------------------------------------------------------------------------
# So What 强制证据回溯（MKT-003 / P0-4）
# ---------------------------------------------------------------------------

# 空泛套话：出现且无对象/幅度时判不合格。
_VAGUE_PHRASES = (
    "竞争激烈",
    "前景广阔",
    "值得关注",
    "持续关注",
    "有待观察",
    "需加强",
    "影响深远",
    "机遇与挑战",
    "产品力有待",
    "性价比一般",
    "表现不错",
    "市场很大",
    "有待提升",
)
_DIRECTION_WORDS = (
    "高于",
    "低于",
    "领先",
    "落后",
    "优于",
    "劣于",
    "压力",
    "机会",
    "威胁",
    "提升",
    "下降",
    "增长",
    "下滑",
    "缩小",
    "拉大",
    "价差",
    "差价",
    "差距",
    "抢占",
    "挤占",
    "下探",
    "上探",
    "平权",
    "替代",
    "流失",
    "转化",
    "渗透",
    "胜出",
    "战败",
)
_MECHANISM_WORDS = (
    "因为",
    "由于",
    "导致",
    "带动",
    "驱动",
    "使得",
    "从而",
    "通过",
    "依托",
    "意味着",
    "源于",
)
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)")
# 回执编号实际有三种写法：DAG-EV-1、R001/E12、带前缀的 slug（R-P0-B10-540、miit:78452）。
_EVIDENCE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:DAG-EV-\d+|[RE]\d{2,}|RCPT-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*"
    r"|[A-Za-z][A-Za-z0-9_]*:[A-Za-z0-9_.-]+"
    r"|R(?:-[A-Za-z0-9]+)+(?:/[A-Za-z0-9]+)*)(?![A-Za-z0-9])"
)
_YEAR_RE = re.compile(r"^(19|20)\d{2}$")


def _receipt_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _known_receipts(matrix: dict[str, Any]) -> set[str]:
    """矩阵内所有可被结论引用的回执编号。"""

    ids: set[str] = set()
    for cell in matrix.get("cells", []):
        ids.update(_receipt_list(cell.get("receipt_id")))
    for model in matrix.get("models", []):
        ids.update(str(item) for item in model.get("pool_evidence", []) if item)
    # 兼容矩阵内附带的证据索引（DAG 回执与证据编号）。
    for item in matrix.get("evidence", []) or []:
        if isinstance(item, dict):
            ids.update(_receipt_list(item.get("id")))
            ids.update(_receipt_list(item.get("receipt_ids")))
    return ids


def _pending_claims(matrix: dict[str, Any]) -> tuple[str, ...]:
    """待核卖点标签（无官方证据，结论段不得引用）。"""

    claims: list[str] = []
    for item in matrix.get("pending_verification") or []:
        if isinstance(item, dict):
            claim = str(item.get("claim", "")).strip()
            if len(claim) >= 3:
                claims.append(claim)
    return tuple(dict.fromkeys(claims))


def _numbers_in_text(text: str) -> list[float]:
    values: list[float] = []
    for token in _NUMBER_RE.findall(str(text or "")):
        if _YEAR_RE.fullmatch(token):
            continue
        try:
            values.append(float(token))
        except ValueError:
            continue
    return values


def _matrix_numbers(matrix: dict[str, Any]) -> set[float]:
    """矩阵中可直接引用的数值（单元格值 + 备注），含同维度/同类目可复算差值。"""

    values: set[float] = set()
    groups: dict[str, list[float]] = {}
    categories = {
        str(item.get("name")): str(item.get("category"))
        for item in matrix.get("dimensions", [])
        if item.get("name") and item.get("category")
    }
    for cell in matrix.get("cells", []):
        text = f"{cell.get('value', '')} {cell.get('note', '')}"
        found = _numbers_in_text(text)
        values.update(found)
        if not found:
            continue
        keys = [str(cell[key]) for key in ("dimension", "category") if cell.get(key)]
        category = cell.get("category") or categories.get(str(cell.get("dimension", "")))
        if category:
            keys.append(str(category))
        for key in set(keys):
            groups.setdefault(key, []).append(found[0])
    for numbers in groups.values():
        for i, left in enumerate(numbers):
            for right in numbers[i + 1:]:
                values.add(round(abs(left - right), 2))
                values.add(round(left + right, 2))
    return values


def _finding_numbers(text: str) -> list[float]:
    """结论中需核对出处的数字；剔除证据编号、“15 万级/20 万档”价格带与 kWh/100km 这类单位分母。"""

    cleaned = _EVIDENCE_RE.sub(" ", str(text))
    cleaned = re.sub(r"/\s*100\s*km(?:/h)?", " ", cleaned, flags=re.I)
    # 车型名里的数字（海狮05、铂智3X）是名称不是数据；仅当数字后无单位/量词时才按名称剔除。
    cleaned = re.sub(r"[\u4e00-\u9fff]\d+(?:\.\d+)?(?=\s|$|[，。、；：（）()])", " ", cleaned)
    cleaned = re.sub(r"\d+(?:\.\d+)?\s*万(?:元)?(?:级|档|区间|以下|以上)", " ", cleaned)
    return _numbers_in_text(cleaned)


def _number_traceable(token: float, allowed: set[float]) -> bool:
    # 整数多为“15 万级/20 万档”之类口径，允许 0.5 容差；小数按 0.05 容差。
    tolerance = 0.5 if float(token).is_integer() else 0.05
    return any(abs(token - value) <= tolerance for value in allowed)


def _finding_issues(
    finding: str,
    *,
    known_receipts: set[str] | None = None,
    allowed_numbers: set[float] | None = None,
    require_inline_evidence: bool = True,
    pending_claims: tuple[str, ...] = (),
) -> list[str]:
    """单条结论的三项检查：回答所以呢 / 有证据 / 与数据一致。"""

    issues: list[str] = []
    text = str(finding or "").strip()
    if not text:
        return ["结论为空"]
    # 回执命名由各轮矩阵自行决定（R-P0-…、RCPT-…、MIIT-77820/77819 等）。
    # 逐字命中的矩阵回执视为有效引用；其中的数字是编号不是结论数据，须先剔除再核数字。
    literals = [rid for rid in (known_receipts or ()) if len(rid) >= 4 and rid in text]
    claim_text = text
    if literals:
        for rid in sorted(literals, key=len, reverse=True):
            claim_text = claim_text.replace(rid, " ")
    direction = any(word in text for word in _DIRECTION_WORDS)
    mechanism = any(word in text for word in _MECHANISM_WORDS)
    numbers = _finding_numbers(claim_text)
    if len(text) < 12 or (not direction and not numbers and not mechanism):
        issues.append("未回答“所以呢”：缺少对象、方向或幅度/机制")
    elif any(phrase in text and len(text) < 40 for phrase in _VAGUE_PHRASES):
        issues.append("结论空泛：仅套话，未给出对象、方向与幅度")

    evidence = _EVIDENCE_RE.findall(claim_text)
    if known_receipts is not None:
        if literals:
            evidence = list(dict.fromkeys([*evidence, *literals]))
        if require_inline_evidence and not evidence:
            issues.append("缺少证据引用：结论未标注回执编号")
        if evidence:
            # 结论引用的回执编号必须能在矩阵中找到。
            unknown = [item for item in evidence if item not in known_receipts]
            if unknown:
                issues.append(f"证据编号不在矩阵中：{', '.join(sorted(set(unknown)))}")
    if allowed_numbers is not None:
        untraceable = [token for token in numbers if not _number_traceable(token, allowed_numbers)]
        if untraceable:
            shown = ", ".join(str(int(v)) if float(v).is_integer() else str(v) for v in untraceable[:5])
            issues.append(f"数字在矩阵/证据索引中查无出处：{shown}")
    cited_pending = [claim for claim in pending_claims if claim and claim in text]
    if cited_pending:
        issues.append(f"引用了待核卖点（无官方证据）：{'、'.join(cited_pending)}")
    return issues


def validate_so_what(matrix: dict[str, Any], *, require: bool = True) -> list[str]:
    """So What 强制证据回溯：四要素、有效回执、与矩阵数据一致。"""

    entries = matrix.get("so_what")
    if not isinstance(entries, list) or not entries:
        return ["缺少 So What：报告必须给出至少一条带证据的战略判断"] if require else []
    known = _known_receipts(matrix)
    allowed = _matrix_numbers(matrix)
    failures: list[str] = []
    for index, entry in enumerate(entries, start=1):
        label = f"So What[{index}]"
        if not isinstance(entry, dict):
            failures.append(f"{label}: 必须是对象")
            continue
        finding = str(entry.get("finding", ""))
        for issue in _finding_issues(
            finding,
            known_receipts=known,
            allowed_numbers=allowed,
            require_inline_evidence=False,
        ):
            failures.append(f"{label}: {issue}")
        if entry.get("type") not in {"opportunity", "threat"}:
            failures.append(f"{label}: type 必须为 opportunity 或 threat")
        if entry.get("confidence") not in {"high", "medium", "low"}:
            failures.append(f"{label}: confidence 必须为 high/medium/low")
        if entry.get("horizon") not in {"short_term", "mid_term"}:
            failures.append(f"{label}: horizon 必须为 short_term 或 mid_term")
        receipts = _receipt_list(entry.get("evidence_receipt_ids"))
        if not receipts:
            failures.append(f"{label}: 缺少 evidence_receipt_ids，无证据判断不得输出")
            continue
        unknown = [item for item in receipts if item not in known]
        if unknown:
            failures.append(f"{label}: 证据编号不在矩阵中：{', '.join(sorted(set(unknown)))}")
    return failures


_CONCLUSION_HEADINGS = ("结论", "so what", "战略判断", "策略建议", "判读", "机会与威胁")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.、])\s+(.*)$")
_HEADING_RE = re.compile(r"^(#{1,6})\s*(.+)$")


def _conclusion_lines(report: str) -> list[str]:
    """提取结论段条目；优先列表项，无列表时退化为段落。找不到结论段返回空。"""

    collected: list[str] = []
    section_items: list[str] = []
    section_paragraphs: list[str] = []
    in_section = False
    section_level = 0

    def flush() -> None:
        nonlocal section_items, section_paragraphs
        collected.extend(section_items or section_paragraphs)
        section_items, section_paragraphs = [], []

    for raw in str(report or "").splitlines():
        heading = _HEADING_RE.match(raw.strip())
        if heading:
            level = len(heading.group(1))
            title = heading.group(2).lower()
            # “分维度判读”是分维度章节，不是结论段；否则其下描述性条目会被误当结论校验。
            is_dimension_section = "分维度" in title or "维度判读" in title
            is_conclusion = any(key in title for key in _CONCLUSION_HEADINGS) and not is_dimension_section
            if in_section:
                if level > section_level:
                    # 结论段内部的子标题不结束本段。
                    continue
                flush()
            in_section = is_conclusion
            section_level = level
            continue
        if not in_section:
            continue
        item = _LIST_ITEM_RE.match(raw)
        if item:
            text = item.group(1).strip()
            # 结论条目下的“证据/置信度”说明行不单独作为一条结论检查。
            if re.match(r"^(证据|依据|来源|receipt|置信度|类型|时间窗)[:：]", text, re.I):
                continue
            section_items.append(text)
            continue
        stripped = raw.strip()
        if stripped and not stripped.startswith("|") and not stripped.startswith(">"):
            section_paragraphs.append(stripped)
    flush()
    return [item for item in collected if item]


def check_report_conclusions(report: str, matrix: dict[str, Any] | None = None) -> dict[str, Any]:
    """报告产出后自动检查结论段（回答所以呢 / 有证据 / 与数据一致）。

    返回 {"checked": n, "passed": n, "items": [{"index","text","passed","issues"}]}。
    报告没有可识别的结论段时返回 checked=0，不误判为失败。
    """

    items = _conclusion_lines(report)
    if not items:
        return {"checked": 0, "passed": 0, "items": []}
    known = _known_receipts(matrix) if matrix else None
    allowed = _matrix_numbers(matrix) if matrix else None
    pending = _pending_claims(matrix) if matrix else ()
    results: list[dict[str, Any]] = []
    for index, text in enumerate(items, start=1):
        issues = _finding_issues(
            text,
            known_receipts=known,
            allowed_numbers=allowed,
            pending_claims=pending,
        )
        results.append(
            {
                "index": index,
                "text": text[:200],
                "passed": not issues,
                "issues": issues,
            },
        )
    return {
        "checked": len(results),
        "passed": sum(1 for item in results if item["passed"]),
        "items": results,
    }


# 七段固定结构（report-standard.md §1）：顺序与名称不一致即判不合格。
REPORT_SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("结论先行", ("结论先行",)),
    ("目标与竞品池", ("目标与竞品池", "竞品池")),
    ("数据与口径", ("数据与口径",)),
    ("分维度判读", ("分维度判读", "分维度")),
    ("档位判断", ("档位判断",)),
    ("证据索引", ("证据索引",)),
    ("数据缺口", ("数据缺口",)),
)


def check_report_sections(report: str) -> dict[str, Any]:
    """七段结构门禁：七段齐全且每段非空，缺段/空段直接判不通过并列出具体段落。

    返回 {"passed": bool, "sections": [...], "missing": ["5 档位判断"], "empty": ["6 证据索引"]}。
    """

    lines = str(report or "").splitlines()
    headings: list[tuple[int, int, str]] = []
    for idx, raw in enumerate(lines):
        match = _HEADING_RE.match(raw.strip())
        if match:
            headings.append((idx, len(match.group(1)), match.group(2).strip()))
    sections: list[dict[str, Any]] = []
    missing: list[str] = []
    empty: list[str] = []
    used: set[int] = set()
    for number, (name, keywords) in enumerate(REPORT_SECTIONS, start=1):
        hit = next(
            (h for h in headings if h[0] not in used and any(key in h[2] for key in keywords)),
            None,
        )
        if hit is None:
            sections.append({"index": number, "name": name, "present": False, "empty": False})
            missing.append(f"{number} {name}")
            continue
        used.add(hit[0])
        start, level = hit[0], hit[1]
        end = len(lines)
        for idx, heading_level, _title in headings:
            if idx > start and heading_level <= level:
                end = idx
                break
        body = [
            line.strip()
            for line in lines[start + 1:end]
            if line.strip() and not _HEADING_RE.match(line.strip())
        ]
        is_empty = not body
        sections.append({"index": number, "name": name, "present": True, "empty": is_empty})
        if is_empty:
            empty.append(f"{number} {name}")
    return {
        "passed": not missing and not empty,
        "sections": sections,
        "missing": missing,
        "empty": empty,
    }


def validate_matrix(
    matrix: dict[str, Any],
    miit_dsn: str | None = None,
    *,
    require_so_what: bool = True,
) -> list[str]:
    """聚合全部交叉校验规则，返回失败列表（空列表即通过）。"""
    failures: list[str] = []
    failures += validate_schema(matrix)
    failures += validate_cells(matrix)
    failures += validate_p0_anchor(matrix, miit_dsn)
    failures += validate_price_tiers(matrix)
    failures += validate_config_evidence(matrix)
    failures += validate_so_what(matrix, require=require_so_what)
    return failures
