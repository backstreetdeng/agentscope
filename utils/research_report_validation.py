"""深度调研报告独立验收规则（deep-research Skill / MKT-002）。

输入为 Markdown 报告全文，输出失败项列表（空列表 = 通过）。
校验规则与 skills/deep-research/assets/report-contract.json 对齐：
1. 必需章节存在（结论摘要、参考来源）
2. 参考来源清单非空且每条含 URL
3. 正文 [cite:N] 全部可解析到来源清单（无虚构引用）
4. 无空引用占位（[cite:]、[cite:abc] 等）
5. （可选质量门 quality）正文篇幅、量化数据点密度、引用广度、必需分析章节
纯确定性校验，不依赖模型；供 scripts/validate_report.py 与单测共用。
质量门借鉴 AutoInsight 报告产物纪律（用户 2026-11-16 指定对标）：
报告必须以量化锚点驱动，不允许定性套话撑篇幅。
"""
from __future__ import annotations

import re
from typing import Any

REQUIRED_SECTIONS = ("结论摘要", "参考来源")  # 结论摘要兼容 v2 结构的「核心判断」标题
MIN_REPORT_CHARS = 300

_CITE_PATTERN = re.compile(r"\[cite:([0-9]+)\]")
_CITE_BAD_PATTERN = re.compile(r"\[cite:\s*[^0-9\]]*\]")
_SOURCE_ENTRY_PATTERN = re.compile(r"^\s*(\d{1,3})[.、]\s*(.+)$", re.MULTILINE)
# 联网来源要求 http(s) URL；内部数据库来源用 pg:// 定位符（库/表/主键），
# 均为可复核的取证位置，不接受无定位的空条目。
_URL_PATTERN = re.compile(r"(?:https?|pg)://[^\s）)】]+")
_SECTION_PATTERN = re.compile(r"^#{1,6}\s*(.+?)\s*$", re.MULTILINE)
# 量化数据点：数字 + 常见业务单位（百分比/金额/功率/电量/电压/时间/数量/里程）
_QUANT_PATTERN = re.compile(
    r"\d+(?:\.\d+)?\s*(?:%|万|亿|kW|kWh|Wh|V|元|美元|分钟|小时|个月|年|座|台|个|辆|款|GWh|Ah|km|公里|A|C\b)"
)


# 权威结构化源判定：DB pg:// 定位符，或官方/召回/权威统计类标题关键词
_AUTH_SOURCE_PATTERN = re.compile(r"官方|官网|公告|召回|工信部|中汽协|乘联会|上险|交强险|权威|市监|发改委")


def quality_profile(depth: str, intent: str | None = None) -> dict[str, Any]:
    """按深度与题型档位返回质量门参数；结构校验始终执行，质量门仅由调用方显式开启。

    分档（用户 2026-12-10 定）：单指标快问 intent=quick_fact 走快问档（≥2 源，
    其中至少 1 条权威结构化源）；普通 L1/L2 仍 4 源、L3 仍 5 源。来源不足仍
    如实披露缺口，不为凑数虚构引用。
    """
    if str(intent or "").strip() == "quick_fact":
        return {
            "profile": "quick_fact",
            "min_body_chars": 400,
            "min_quant_points": 3,
            "min_distinct_cites": 2,
            "min_authoritative_sources": 1,
            "required_extra_sections": (),
        }
    if depth == "L3":
        return {
            "profile": "L3",
            "min_body_chars": 3000,
            "min_quant_points": 15,
            "min_distinct_cites": 5,
            "min_authoritative_sources": 0,
            "required_extra_sections": ("监测表", "信息缺口"),
        }
    return {
        "profile": "L1L2",
        "min_body_chars": 1500,
        "min_quant_points": 8,
        "min_distinct_cites": 4,
        "min_authoritative_sources": 0,
        "required_extra_sections": (),
    }


def min_unique_sources(intent: str | None, default: int = 8) -> int:
    """去重来源下限：快问档沿用已冻结的 quick_fact 档（≥2 源），其余题沿用 default。

    2026-12-12：单指标快问题（如「元UP 最新月销」）只要 DB 权威口径 1 条 + 佐证
    即可作答，用普通题下限 8 会把它强制降级为缺口报告，与既有快问档判据冲突。
    """
    profile = quality_profile("L1", intent)
    if profile.get("profile") == "quick_fact":
        return int(profile.get("min_distinct_cites") or 2)
    return int(default)


def _find_section_body(text: str, title: str) -> str:
    """取指定标题章节的正文（到下一个同级或更高级标题为止）。"""
    pattern = re.compile(
        r"^#{1,6}\s*.*?" + re.escape(title) + r".*?$", re.MULTILINE
    )
    match = pattern.search(text)
    if not match:
        return ""
    rest = text[match.end():]
    next_heading = re.search(r"^#{1,6}\s+", rest, re.MULTILINE)
    return rest[: next_heading.start()] if next_heading else rest


_TRUNC_TERMINATOR = re.compile(r"[。！？；：…」』”）)】|]\s*$")


def check_model_body_truncated(body: str) -> list[str]:
    """模型正文截断检测（max_tokens 耗尽时输出会在章节中间被硬切）。

    2026-11-20 实测案例：L3 报告在「行动建议」第 5 条句子中间被切断，而
    监测表/信息缺口由引擎兜底补写，导致组装后的报告通过验收却带截断硬伤。
    本检查针对**模型原始正文**（兜底追加之前）：

    1. 正文缺少「行动建议/判断与建议」章节 → 视为截断；
    2. 正文无「监测表」章节时，检查最后一行——既无句读终止符、又不是表格行
       或含 URL 的行 → 视为截断（监测表可由引擎兜底，不强制模型输出）。

    纯启发式，只用于编排内触发重写，不做最终验收。
    """
    text = (body or "").strip()
    if not text:
        return ["模型正文为空。"]
    headings = [item.strip() for item in _SECTION_PATTERN.findall(text)]
    has_action = any(("行动建议" in h) or ("判断与建议" in h) for h in headings)
    if not has_action:
        return [
            "模型正文缺少「行动建议/判断与建议」章节，疑似输出被 max_tokens 截断，"
            "必须完整输出全部章节。"
        ]
    if any("监测" in h for h in headings):
        return []
    lines = [line for line in text.splitlines() if line.strip()]
    last_line = lines[-1].strip() if lines else ""
    if not last_line or last_line.startswith("|") or "http" in last_line:
        return []
    if _TRUNC_TERMINATOR.search(last_line):
        return []
    return [
        f"模型正文在章节中间戛然而止（最后一行「{last_line[:40]}」无句读终止），"
        "疑似输出被 max_tokens 截断，必须完整输出全部章节。"
    ]


def validate_research_report_full(
    text: str,
    quality: dict[str, Any] | None = None,
    required_entities: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    """完整校验：返回 (硬伤 failures, 披露项 disclosures)。

    门禁只拦硬伤（用户 2026-12-11 定）：虚构引用编号、结构缺失（必需章节/
    结论缺失/来源不可回溯）、实体不符。证据薄（来源数/数值点/篇幅/无 P0）
    一律降为披露项，报告带边界交付，不再判 needs_repair。
    """
    text = text or ""
    failures: list[str] = []
    disclosures: list[str] = []

    if len(text.strip()) < MIN_REPORT_CHARS:
        failures.append(f"报告正文过短（{len(text.strip())} 字符，最少 {MIN_REPORT_CHARS}），疑似空交付物。")
        return failures, disclosures

    # 1. 必需章节（结论摘要兼容 v2 结构的「核心判断」）
    headings = [item.strip() for item in _SECTION_PATTERN.findall(text)]
    summary_ok = any(("结论摘要" in heading) or ("核心判断" in heading) for heading in headings)
    if not summary_ok:
        failures.append("缺少必需章节：结论摘要（或 v2 结构的核心判断）")
    if not any("参考来源" in heading for heading in headings):
        failures.append("缺少必需章节：参考来源")

    # 2. 参考来源清单
    source_body = _find_section_body(text, "参考来源")
    source_numbers: set[int] = set()
    entries: dict[int, str] = {}
    if not source_body.strip():
        failures.append("「参考来源」章节为空。")
    else:
        for match in _SOURCE_ENTRY_PATTERN.finditer(source_body):
            number = int(match.group(1))
            entry = match.group(2)
            source_numbers.add(number)
            entries[number] = entry
            if not _URL_PATTERN.search(entry):
                failures.append(f"参考来源 {number} 缺少 URL：{entry[:60]}")
        if not source_numbers:
            failures.append("「参考来源」未解析到任何编号条目（格式：N. 标题 — URL）。")
        elif sorted(source_numbers) != list(range(1, len(source_numbers) + 1)):
            failures.append("参考来源编号不连续，应从 1 开始连续编号。")

    # 3. 引用可解析
    cited = {int(item) for item in _CITE_PATTERN.findall(text)}
    invalid_cites = sorted(cited - source_numbers)
    if invalid_cites:
        failures.append(f"正文引用 [cite:...] 指向不存在的来源编号：{invalid_cites}（虚构引用）。")

    # 4. 空引用占位
    bad_cites = _CITE_BAD_PATTERN.findall(text)
    if bad_cites:
        failures.append(f"存在空引用占位：{bad_cites[:5]}")

    if source_numbers and not cited:
        failures.append("参考来源存在但正文没有任何 [cite:N] 引用，来源与结论未挂钩。")

    # 4.5 实体不符（硬伤）：报告必须覆盖用户所问实体；近似实体不得顶替
    # （用户 2026-12-11 定）。required_entities 由调用方从题面/计划派生。
    for entity in required_entities or []:
        if str(entity).strip() and str(entity) not in text:
            failures.append(
                f"实体不符：报告未覆盖所问实体「{entity}」——"
                "该实体无数据时必须显式写「该实体 X 项无数据」，禁止用近似实体顶替。"
            )

    # 5. 证据厚度（按深度档位显式开启）→ 一律披露项，不做交付拦截（用户 2026-12-11 定）
    if quality:
        body = text.split("## 参考来源")[0].strip()
        body_cites = {int(item) for item in _CITE_PATTERN.findall(body)}
        quant_points = len(_QUANT_PATTERN.findall(body))
        min_chars = int(quality.get("min_body_chars") or 0)
        if min_chars and len(body) < min_chars:
            disclosures.append(f"报告正文篇幅 {len(body)} 字符（质量门参考线 ≥{min_chars}），论证密度受限。")
        min_quant = int(quality.get("min_quant_points") or 0)
        if min_quant and quant_points < min_quant:
            disclosures.append(
                f"量化数据点 {quant_points} 处（质量门参考线 ≥{min_quant}）——"
                "定量支撑偏薄，结论以定性为主。"
            )
        min_cites = int(quality.get("min_distinct_cites") or 0)
        if min_cites and len(body_cites) < min_cites:
            disclosures.append(
                f"正文引用来源 {len(body_cites)} 个（质量门参考线 ≥{min_cites}）——"
                "来源广度不足，结论广度受限，已在数据边界声明披露。"
            )
        min_auth = int(quality.get("min_authoritative_sources") or 0)
        if min_auth:
            auth = [
                number for number, entry in entries.items()
                if "pg://" in entry.lower() or _AUTH_SOURCE_PATTERN.search(entry)
            ]
            if len(auth) < min_auth:
                disclosures.append(
                    f"权威结构化源 {len(auth)} 条（快问档参考线 ≥{min_auth}）——"
                    "缺少 DB/官方口径直接支撑。"
                )
        for section in quality.get("required_extra_sections") or ():
            if not any(section in heading for heading in headings):
                failures.append(f"缺少必需分析章节：{section}")

    return failures, disclosures


def validate_research_report(text: str, quality: dict[str, Any] | None = None) -> list[str]:
    """兼容入口：只返回硬伤清单（证据薄已在 full 版降为披露项，不再拦截）。"""
    failures, _disclosures = validate_research_report_full(text, quality)
    return failures


# 证据层级 → 置信度上限（与 research_pipeline.confidence_cap 返回值对应）。
CONFIDENCE_LEVEL = {"高": 3, "中": 2, "低": 1}
CONFIDENCE_NAME = {3: "高", 2: "中", 1: "低"}
_CONFIDENCE_RE = re.compile(r"置信度\s*[：:]?\s*[（(]?\s*(高|中|低)")


def confidence_cap_label(cap: str) -> str:
    return {"high": "高", "medium": "中", "low": "低"}.get(str(cap or "").strip(), "低")


def enforce_confidence_cap(report: str, cap: str) -> tuple[str, int]:
    """按证据层级上限压降正文置信度标注；返回 (新文本, 压降条数)。

    证据仅 KB 少量命中时 cap=low，正文所有「置信度 高/中」压到「低」，
    避免把薄证据包装成高置信结论。
    """
    cap_level = CONFIDENCE_LEVEL.get(confidence_cap_label(cap), 1)
    downgraded = 0

    def repl(match: re.Match[str]) -> str:
        nonlocal downgraded
        if CONFIDENCE_LEVEL.get(match.group(1), 0) > cap_level:
            downgraded += 1
            return match.group(0).replace(match.group(1), CONFIDENCE_NAME[cap_level])
        return match.group(0)

    return _CONFIDENCE_RE.sub(repl, report or ""), downgraded
