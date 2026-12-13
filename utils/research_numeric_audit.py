# -*- coding: utf-8 -*-
"""深度调研数值复核（MKT-002，2026-12-06）。

用途：定稿前把报告正文里的硬数字逐条对回取证笔记与引用来源。
- 纯确定性抽取/比对，不调用模型；
- 与 t3v 的单次复核共享预算：本模块只做预检与后检，模型调用仍只有一次；
- 仍不一致的数字由 ``annotate_numeric_gaps`` 显式写进报告「数值复核缺口」，
  不允许静默通过。

口径（执行方设定，理由：避免把主观判断当成事实数字）：
- 只审金额、百分比、数量、日期、评分/小数；
- 跳过「概率/权重/置信度」语境下的百分比与会带来误导的阈值倍数；
- 金额允许 3% 相对误差（覆盖 14680 元→约 1.5 万元这类合理取整）；
- 百分比允许 1 个百分点误差；
- 数量/日期/评分要求精确命中。
"""
from __future__ import annotations

import re
from typing import Any

_CITE_RE = re.compile(r"\[cite:[^\]]*\]")
_URL_RE = re.compile(r"https?://\S+")
_NUM = r"\d+(?:\.\d+)?"

# 顺序有意义：date 先于 qty（避免 2026 年先被数量吃掉），amount 先于小数。
_CLAIM_RE = re.compile(
    rf"(?P<date>20\d{{2}}(?:[-/年]\d{{1,2}}(?:[-/月]\d{{1,2}}日?)?)?)"
    rf"|(?P<amount>{_NUM}\s*(?:万元|亿元|元|万|亿))"
    rf"|(?P<pct>{_NUM}\s*%)"
    rf"|(?P<qty>{_NUM}\s*(?:万辆|辆|台|款|座|个|家|条|次|公里|km|kWh|kW|Wh|GWh|Ah|V|个月|小时|分钟|年))"
    rf"|(?P<decimal>\d+\.\d+)"
)

_AMOUNT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(万元|亿元|元|万|亿)")
_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_TABLE_SEP_RE = re.compile(r"^\|?[\s:|-]+\|?$")

APPENDIX_HEADINGS = (
    "取证概览（确定性记录）",
    "口径冲突与收敛（系统整理）",
    "监测表（系统依据",
    "信息缺口与检索边界（系统整理）",
    "数值复核缺口（系统标注）",
    "参考来源",
)

_SKIP_LINE_WORDS = ("概率", "阈值")

# 结论/建议类章节：未通过复核的数字不得出现在这些章节，只能进待核实小节。
CONCLUSION_HEADINGS = ("结论摘要", "核心结论", "核心判断", "判断与建议", "行动建议",
                       "决策建议", "结论与建议")


def strip_appendix_sections(text: str) -> str:
    """只保留模型正文：从首个确定性附录/参考来源标题处截断。"""
    out: list[str] = []
    for line in (text or "").splitlines():
        heading = re.match(r"^#{1,6}\s+(.*)$", line)
        if heading and any(word in heading.group(1) for word in APPENDIX_HEADINGS):
            break
        out.append(line)
    return "\n".join(out).strip()


def _norm(text: str) -> str:
    return re.sub(r"[\s,，]", "", str(text or ""))


def _to_yuan(num: float, unit: str) -> float:
    if unit in ("万元", "万"):
        return num * 10000.0
    if unit in ("亿元", "亿"):
        return num * 100000000.0
    return num


def _amount_values(text: str) -> list[float]:
    values: list[float] = []
    for raw in _AMOUNT_RE.finditer(text or ""):
        try:
            values.append(_to_yuan(float(raw.group(1)), raw.group(2)))
        except ValueError:
            continue
    return values


def _pct_values(text: str) -> list[float]:
    values: list[float] = []
    for raw in _PCT_RE.finditer(text or ""):
        try:
            values.append(float(raw.group(1)))
        except ValueError:
            continue
    return values


def _has_number(text: str, number: str) -> bool:
    pattern = r"(?<!\d)" + re.escape(number) + r"(?!\d)"
    return re.search(pattern, text or "") is not None


def _variants(token: str, kind: str) -> set[str]:
    token = _norm(token)
    out: set[str] = {token}
    if kind == "amount":
        match = _AMOUNT_RE.fullmatch(token)
        if match:
            num = float(match.group(1))
            unit = match.group(2)
            value = _to_yuan(num, unit)
            out |= {f"{num:g}元", str(int(round(value))), f"{num:g}万", f"{num:g}万元"}
    elif kind == "qty":
        match = re.match(rf"({_NUM})", token)
        if match:
            out.add(f"{float(match.group(1)):g}")
    elif kind == "date":
        out |= {
            token.replace("-", "/"),
            token.replace("年", "-").strip("-"),
            token.replace("月", "-").strip("-").replace("日", ""),
        }
    return out


def _claim_matches(token: str, kind: str, evidence_text: str,
                   *, amount_tolerance: float = 0.03,
                   pct_tolerance: float = 1.0) -> bool:
    evidence_norm = _norm(evidence_text)
    if any(variant and variant in evidence_norm for variant in _variants(token, kind)):
        return True
    if kind == "amount":
        match = _AMOUNT_RE.fullmatch(_norm(token))
        if not match:
            return False
        claim = _to_yuan(float(match.group(1)), match.group(2))
        for value in _amount_values(evidence_text):
            if claim == 0:
                if value == 0:
                    return True
            elif abs(value - claim) / abs(claim) <= amount_tolerance:
                return True
        return False
    if kind == "pct":
        match = _PCT_RE.fullmatch(_norm(token))
        if not match:
            return False
        claim = float(match.group(1))
        for value in _pct_values(evidence_text):
            if abs(value - claim) <= max(pct_tolerance, claim * 0.03):
                return True
        return False
    if kind in ("qty", "decimal"):
        match = re.match(rf"({_NUM})", _norm(token))
        if not match:
            return False
        number = f"{float(match.group(1)):g}"
        return _has_number(evidence_norm, number)
    return False


def _source_text(sources: list[dict[str, Any]] | None, number: int) -> str:
    for source in sources or []:
        try:
            if int(source.get("n") or 0) == number:
                return "\n".join(str(source.get(key) or "") for key in
                                 ("title", "snippet", "page_text", "as_of"))
        except (TypeError, ValueError):
            continue
    return ""


def _sentence_for(line: str, token: str) -> str:
    for piece in re.split(r"(?<=[。！？；])", line):
        if token in piece:
            return piece.strip()
    return line.strip()


def extract_numeric_claims(text: str) -> list[dict[str, Any]]:
    """抽取正文中的硬数字声明；已剔除引用标记、URL、概率/阈值语境。"""
    claims: list[dict[str, Any]] = []
    prob_table = False
    seen: set[tuple[int, str, str]] = set()
    for line_no, raw in enumerate((text or "").splitlines(), start=1):
        cited = sorted({int(number) for number in re.findall(r"\[cite:(\d+)\]", raw)})
        line = _URL_RE.sub("", _CITE_RE.sub("", raw)).strip()
        if not line or _TABLE_SEP_RE.match(line):
            if not line:
                prob_table = False
            continue
        if line.startswith("|") and "概率" in line:
            prob_table = True
        skip_pct = prob_table or any(word in line for word in _SKIP_LINE_WORDS)
        for match in _CLAIM_RE.finditer(line):
            kind = match.lastgroup or ""
            token = match.group(0).strip()
            if not token:
                continue
            tail = line[match.end():match.end() + 1]
            if tail == "倍":
                continue
            if kind == "pct" and skip_pct:
                continue
            key = (line_no, _norm(token), kind)
            if key in seen:
                continue
            seen.add(key)
            claims.append({
                "line": line_no,
                "sentence": _sentence_for(line, token)[:160],
                "token": token,
                "kind": kind,
                "cited": cited,
            })
    return claims


def audit_numeric_claims(
    body: str,
    notes_text: str = "",
    sources: list[dict[str, Any]] | None = None,
    *,
    cited_only: bool = False,
) -> dict[str, Any]:
    """逐条比对正文硬数字；返回 checked/consistent/inconsistent 与计数。

    cited_only=True 时只核对带 ``[cite:N]`` 的数字（缺口报告用：正文没有结论型数字，
    系统派生的缺失率/覆盖率不该被当成未核实事实，但挂了引用的数字仍须对得上来源）。
    """
    body_main = strip_appendix_sections(body)
    notes = notes_text or ""
    source_text = "\n".join(
        "\n".join(str(source.get(key) or "") for key in
                  ("title", "snippet", "page_text", "as_of"))
        for source in (sources or [])
    )
    corpus = "\n".join(part for part in (notes, source_text) if part)

    inconsistent: list[dict[str, Any]] = []
    checked = 0
    for claim in extract_numeric_claims(body_main):
        if cited_only and not claim.get("cited"):
            continue
        checked += 1
        token, kind = claim["token"], claim["kind"]
        cited_numbers = list(claim.get("cited") or [])
        if cited_numbers:
            cited_text = "\n".join(
                text for text in (_source_text(sources, number) for number in cited_numbers) if text
            )
            # 来源正文不可得（离线重放/仅笔记）时只能对笔记比对，不能据此判引用错误。
            if not cited_text:
                if _claim_matches(token, kind, corpus):
                    continue
                inconsistent.append({**claim, "reason": "not_in_evidence", "cited": cited_numbers})
                continue
            if _claim_matches(token, kind, cited_text):
                continue
            if _claim_matches(token, kind, corpus):
                inconsistent.append({
                    **claim,
                    "reason": "cited_source_mismatch",
                    "cited": cited_numbers,
                })
                continue
            inconsistent.append({
                **claim,
                "reason": "not_in_evidence",
                "cited": cited_numbers,
            })
            continue
        if _claim_matches(token, kind, corpus):
            continue
        inconsistent.append({**claim, "reason": "not_in_evidence", "cited": []})

    return {
        "checked": checked,
        "consistent": checked - len(inconsistent),
        "inconsistent": inconsistent,
        "count": len(inconsistent),
    }


def sanitize_unverified_numbers(report: str, audit: dict[str, Any]) -> tuple[str, list[str]]:
    """把结论/建议章节里未通过复核的数字整行移出，返回 (清洗后正文, 被移出行)。

    只处理结论摘要/核心判断/判断与建议/行动建议等结论型章节；证据/来源/待核实
    章节不受影响。移出的行由调用方写入「待核实」小节，不得静默丢弃。
    """
    items = (audit or {}).get("inconsistent") or []
    tokens = [str(item.get("token") or "").strip() for item in items]
    tokens = [token for token in dict.fromkeys(tokens) if token]
    if not tokens or not report:
        return report, []
    out: list[str] = []
    moved: list[str] = []
    in_conclusion = False
    for line in report.splitlines():
        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        if heading:
            in_conclusion = any(word in heading.group(2) for word in CONCLUSION_HEADINGS)
            out.append(line)
            continue
        if in_conclusion and any(token in line for token in tokens):
            stripped = line.strip()
            if stripped:
                moved.append(stripped)
            continue
        out.append(line)
    return "\n".join(out), moved


def check_unverified_in_conclusions(report: str, audit: dict[str, Any]) -> list[str]:
    """门禁：结论/建议章节仍出现未通过复核的数字则拦交付。"""
    items = (audit or {}).get("inconsistent") or []
    tokens = [str(item.get("token") or "").strip() for item in items]
    tokens = [token for token in dict.fromkeys(tokens) if token]
    if not tokens:
        return []
    failures: list[str] = []
    in_conclusion = False
    for line in (report or "").splitlines():
        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        if heading:
            in_conclusion = any(word in heading.group(2) for word in CONCLUSION_HEADINGS)
            continue
        if not in_conclusion:
            continue
        hit = next((token for token in tokens if token in line), "")
        if hit:
            failures.append(f"结论/建议区出现未通过复核的数字「{hit}」，必须移入待核实小节。")
    return failures[:5]


def format_numeric_gaps_section(audit: dict[str, Any], limit: int = 20) -> str:
    items = (audit or {}).get("inconsistent") or []
    if not items:
        return ""
    lines = [
        "## 数值复核缺口与待核实（系统标注）",
        "",
        "以下数字未能在取证笔记或所引来源中找到一致依据；已按缺口处理，不得当作已核实事实，"
        "也不得出现在结论与建议中：",
        "",
    ]
    for item in items[:limit]:
        reason = "引用来源不含该数字" if item.get("reason") == "cited_source_mismatch" else "依据中未找到"
        cited = "、".join(f"[cite:{n}]" for n in item.get("cited") or [])
        lines.append(
            f"- 「{item.get('token')}」：{item.get('sentence', '')[:100]}"
            f"（{reason}{('，' + cited) if cited else ''}）"
        )
    if len(items) > limit:
        lines.append(f"- 另有 {len(items) - limit} 条同类缺口未逐条列出。")
    return "\n".join(lines) + "\n"


def annotate_numeric_gaps(report: str, audit: dict[str, Any]) -> str:
    """把剩余不一致显式写入报告；已有该章节时不重复追加（幂等）。"""
    if not audit or not audit.get("inconsistent"):
        return report
    if re.search(r"^#{1,6}\s+.*数值复核缺口.*?$", report or "", re.MULTILINE):
        return report
    section = format_numeric_gaps_section(audit)
    if not section:
        return report
    if "## 参考来源" in (report or ""):
        head, sep, tail = report.partition("## 参考来源")
        return head.rstrip() + "\n\n" + section + "\n## 参考来源" + tail
    return (report or "").rstrip() + "\n\n" + section
