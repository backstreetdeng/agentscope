"""深度调研确定性编排引擎（deep-research Skill / MKT-002）。

模型只承担两次受限调用：检索计划（输出 JSON）、报告正文撰写。
搜索、精读、来源登记、引用清理、报告组装全部由本引擎确定性执行；
工具回执是证据，模型文字不是完成证据。

搜索双源：主搜 AnySearch（HTTP 直连）→ 备搜 Tavily；精读 = fetch_url_text。
两个搜索源都不可用时明确失败，不编造来源。
"""
from __future__ import annotations

import json
import os
import re
from datetime import date
from typing import Any
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from skills.anysearch.adapter import search as anysearch_search
from tools.custom_tools import fetch_url_text

TAVILY_SEARCH_URL = "https://api.tavily.com/search"
FETCH_TOP_PER_QUERY = 3
FETCH_MAX_CHARS = 4000
MAX_SOURCES = 16
MIN_USABLE_SOURCES = 8  # 精读到正文/摘要的有效来源下限；不足则触发确定性补搜
EVIDENCE_CHARS_PER_SOURCE = 1200

_TIER_RULES: list[tuple[str, str]] = [
    ("gov.cn", "P0"),
    ("miit", "P0"),
    ("wenshu.court.gov.cn", "P3"),  # 裁判文书：官方但与市场调研主题几乎总是无关
    ("baike", "P3"),
    ("zhihu.com/question", "P3"),
    ("forum", "P3"),
    ("autohome.com.cn", "P2"),
    ("dongchedi.com", "P2"),
    ("yiche.com", "P2"),
    ("12365auto.com", "P2"),
]


def _bigrams(text: str) -> set[str]:
    return {text[i: i + 2] for i in range(len(text) - 1)} if len(text) >= 2 else set()


def is_relevant(title: str, snippet: str, queries: list[str]) -> bool:
    """确定性相关性过滤：标题+摘要须与主题词有真实重叠，剔除噪声源（如与主题无关的裁判文书）。

    判据（逐查询评估，满足其一即相关）：
    1. 完整查询词出现在标题中（≥4 字符才启用，避免短词误伤）；
    2. 查询 2-gram 与标题 2-gram 重叠 ≥3（标题命中门槛最高）；
    3. 查询 2-gram 与摘要 2-gram 重叠 ≥4。
    裁判文书类噪声（如"高压电器买卖合同纠纷"）与主题查询的重叠通常只有 1-2 个
    bigram（高压/电器），会被本规则剔除。
    """
    title = (title or "").lower()
    snippet = (snippet or "").lower()
    for query in queries:
        q = (query or "").lower()
        if len(q) >= 4 and q in title:
            return True
        if len(_bigrams(q) & _bigrams(title)) >= 3:
            return True
        if len(_bigrams(q) & _bigrams(snippet)) >= 4:
            return True
    return False


def classify_tier(url: str) -> str:
    host = urlparse(url).netloc.lower()
    for needle, tier in _TIER_RULES:
        if needle in host or needle in url.lower():
            return tier
    return "P1"


def parse_plan(text: str) -> dict[str, Any]:
    """从模型输出提取计划 JSON；失败返回空 dict（调用方走确定性兜底）。"""
    text = (text or "").strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return {}
    try:
        plan = json.loads(match.group(0))
    except json.JSONDecodeError:
        return {}
    if not isinstance(plan, dict):
        return {}
    queries = [str(item).strip() for item in plan.get("queries") or [] if str(item).strip()]
    plan["queries"] = queries[:6]
    counter = [str(item).strip() for item in plan.get("counter_queries") or [] if str(item).strip()]
    plan["counter_queries"] = counter[:2]
    plan["intent"] = "comparison" if plan.get("intent") == "comparison" else "report"
    plan["depth"] = plan.get("depth") if plan.get("depth") in {"L1", "L2", "L3"} else "L2"
    return plan if plan["queries"] else {}


def _parse_anysearch_output(stdout: str) -> list[dict[str, Any]]:
    """解析 AnySearch 格式化输出（N. 标题 / URL: ... / 摘要: ...）为结构化结果。"""
    results: list[dict[str, Any]] = []
    for block in re.split(r"\n\s*\n", stdout or ""):
        block = block.strip()
        if not block:
            continue
        url_match = re.search(r"^URL:\s*(\S+)\s*$", block, re.MULTILINE)
        if not url_match:
            continue
        url = url_match.group(1)
        first_line = block.splitlines()[0].strip()
        title = re.sub(r"^\d+[.、]\s*", "", first_line)
        if title.startswith("无标题"):
            title = url
        snippet_match = re.search(r"^摘要:\s*(.*)$", block, re.MULTILINE | re.DOTALL)
        snippet = snippet_match.group(1).strip() if snippet_match else ""
        results.append({
            "title": title[:120],
            "url": url,
            "snippet": re.sub(r"\s+", " ", snippet)[:600],
        })
    return results


def _search_any(query: str, max_results: int = 5) -> list[dict[str, Any]]:
    """主搜：AnySearch（HTTP 直连）。失败抛异常，由调用方降级 Tavily。"""
    rc, stdout, stderr, _marker = anysearch_search(query, max_results)
    if rc != 0:
        raise RuntimeError((stderr or "AnySearch 无结果")[:150])
    results = _parse_anysearch_output(stdout)
    if not results:
        raise RuntimeError("AnySearch 未返回内容")
    return results


def _tavily_search(query: str, max_results: int = 4) -> list[dict[str, Any]]:
    api_key = os.getenv("TAVILY_API_KEY")
    if not api_key:
        raise RuntimeError("TAVILY_API_KEY 未配置，无法联网取证。")
    payload = {
        "api_key": api_key,
        "query": query,
        "search_depth": "basic",
        "max_results": max(1, min(int(max_results), 10)),
        "include_answer": False,
    }
    request = Request(
        TAVILY_SEARCH_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=20) as response:
        obj = json.loads(response.read(1024 * 1024).decode("utf-8", errors="replace"))
    results = obj.get("results") or []
    return [
        {"title": str(item.get("title") or "")[:120], "url": str(item.get("url") or ""),
         "snippet": str(item.get("content") or "")[:600]}
        for item in results if item.get("url")
    ]


def _search_once(query: str, log: list[dict[str, Any]] | None, round_no: int) -> tuple[list[dict[str, Any]], str]:
    """单次双源搜索（主 any_search → 备 Tavily）。失败返回空列表并记录日志。"""
    try:
        results = _search_any(query)
        engine = "any_search"
    except Exception as any_exc:
        try:
            results = _tavily_search(query)
            engine = "tavily_search"
        except Exception as tavily_exc:
            if log is not None:
                log.append({
                    "stage": "search", "round": round_no, "query": query, "status": "error",
                    "detail": f"any_search: {str(any_exc)[:80]}; tavily: {str(tavily_exc)[:80]}",
                })
            return [], ""
    if log is not None:
        log.append({"stage": "search", "round": round_no, "engine": engine, "query": query, "status": "ok", "results": len(results)})
    return results, engine


def execute_retrieval(queries: list[str], log: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """确定性取证（多轮）：

    第一轮：逐 query 双源搜索 → 相关性过滤 → URL 去重；
    补搜轮：对零有效来源的子问题换措辞重搜一次；整体有效来源不足 MIN_USABLE_SOURCES
    时对头部子问题追加一轮扩展搜索；
    精读：P0/P1 优先，按预算精读原文。
    """
    seen_urls: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    kept_per_query: dict[str, int] = {}

    def _collect(results: list[dict[str, Any]], query: str) -> int:
        kept = 0
        for item in results:
            if not is_relevant(item.get("title", ""), item.get("snippet", ""), queries):
                continue
            url = item["url"].rstrip("/")
            if url not in seen_urls:
                seen_urls[url] = item
                order.append(url)
            kept += 1
        return kept

    # 第一轮：覆盖全部子问题
    for query in queries:
        results, _engine = _search_once(query, log, 1)
        kept_per_query[query] = _collect(results, query)

    # 补搜轮 1：零有效来源的子问题换措辞重搜
    empty_queries = [q for q in queries if kept_per_query.get(q, 0) == 0]
    for query in empty_queries:
        variant = f"{query} 现状 数据"
        results, _engine = _search_once(variant, log, 2)
        kept_per_query[query] += _collect(results, query)

    # 补搜轮 2：整体有效来源不足时，对前两个子问题做扩展搜索
    if len(seen_urls) < MIN_USABLE_SOURCES and queries:
        for query in queries[:2]:
            variant = f"{query} 2026 趋势"
            results, _engine = _search_once(variant, log, 3)
            _collect(results, query)

    if log is not None:
        log.append({
            "stage": "relevance_filter", "status": "ok",
            "kept": len(order), "per_query": kept_per_query,
        })

    # 精读优先级：P0/P1 来源在前，保持发现顺序
    ranked = sorted(order, key=lambda u: 0 if classify_tier(u) in {"P0", "P1"} else 1)
    fetched: dict[str, str] = {}
    fetch_budget = max(FETCH_TOP_PER_QUERY * len(queries), MIN_USABLE_SOURCES + 2)
    for url in ranked[: min(fetch_budget, MAX_SOURCES)]:
        try:
            fetched[url] = fetch_url_text(url, FETCH_MAX_CHARS)
            if log is not None:
                log.append({"stage": "fetch", "url": url, "status": "ok", "chars": len(fetched[url])})
        except Exception as exc:
            if log is not None:
                log.append({"stage": "fetch", "url": url, "status": "error", "detail": str(exc)[:120]})

    sources: list[dict[str, Any]] = []
    for n, url in enumerate(ranked[:MAX_SOURCES], start=1):
        item = seen_urls[url]
        sources.append({
            "n": n,
            "title": item["title"] or url,
            "url": url,
            "tier": classify_tier(url),
            "as_of": date.today().isoformat(),
            "snippet": item["snippet"],
            "page_text": fetched.get(url, ""),
        })
    return sources


def build_evidence_block(sources: list[dict[str, Any]]) -> str:
    lines = []
    for item in sources:
        content = item.get("page_text") or item.get("snippet") or ""
        content = re.sub(r"\s+", " ", content).strip()
        lines.append(
            f"[cite:{item['n']}]（{item['tier']}）{item['title']} — {item['url']}\n{content[:EVIDENCE_CHARS_PER_SOURCE]}"
        )
    return "\n\n".join(lines)


def strip_invalid_cites(text: str, valid_numbers: set[int]) -> str:
    """删除指向不存在来源的 [cite:N]，防止虚构引用。"""

    def _sub(match: re.Match) -> str:
        return match.group(0) if int(match.group(1)) in valid_numbers else ""

    return re.sub(r"\[cite:(\d+)\]", _sub, text)


def append_source_section(text: str, sources: list[dict[str, Any]]) -> str:
    lines = [text.rstrip(), "", "## 参考来源", ""]
    for item in sources:
        lines.append(
            f"{item['n']}. {item['title']} — {item['url']}（{item['tier']}，时点 {item['as_of']}）"
        )
    return "\n".join(lines) + "\n"


_CITE_IN_LINE = re.compile(r"\[cite:(\d+)\]")
_QUANT_IN_LINE = re.compile(r"\d+(?:\.\d+)?\s*(?:%|万|亿|kW|kWh|Wh|V|元|美元|分钟|小时|个月|年|座|台|个|辆|款|GWh|Ah|km|公里|A)")


def _notes_section(notes_text: str, title_keyword: str) -> str:
    """从证据笔记中取指定关键词的小节正文（到下一个 ## 为止）。"""
    pattern = re.compile(r"^##\s+.*?" + re.escape(title_keyword) + r".*?$", re.MULTILINE)
    match = pattern.search(notes_text or "")
    if not match:
        return ""
    rest = notes_text[match.end():]
    nxt = re.search(r"^##\s+", rest, re.MULTILINE)
    return rest[: nxt.start()].strip() if nxt else rest.strip()


def build_monitor_table(notes_text: str, sources: list[dict[str, Any]] | None = None, max_rows: int = 6) -> str:
    """确定性组装监测表：从证据笔记的量化事实行提取（指标/当前值/阈值待业务设定/来源）。

    只收录带数字且带可解析 [cite:N] 的事实行，不新增任何数字，保证可追溯；
    笔记自身虚构的引用编号（超出来源清单）会被剔除。
    """
    valid = {item["n"] for item in (sources or [])}
    rows: list[str] = []
    for line in (notes_text or "").splitlines():
        line = line.strip()
        if not line.startswith("-") or "[" not in line:
            continue
        if not _QUANT_IN_LINE.search(line):
            continue
        cites = [int(n) for n in _CITE_IN_LINE.findall(line)]
        if valid:
            cites = [n for n in cites if n in valid]
        if not cites:
            continue
        body_text = re.sub(r"^-\s*(?:F\d+（[^）]*）[:：]?)?", "", line).strip(" ：:")
        label = body_text[:38] + ("…" if len(body_text) > 38 else "")
        quant = _QUANT_IN_LINE.search(body_text)
        rows.append(
            f"| {label} | {quant.group(0) if quant else '—'} | 待业务设定阈值 | 季度 | [cite:{cites[0]}] |"
        )
        if len(rows) >= max_rows:
            break
    if not rows:
        return ""
    return (
        "## 监测表（系统依据证据笔记整理，阈值为占位、需业务侧确认）\n\n"
        "| 指标（依据笔记事实） | 当前值 | 阈值信号 | 复核频率 | 来源 |\n"
        "|---|---|---|---|---|\n" + "\n".join(rows) + "\n"
    )


def build_gap_section(
    notes_text: str,
    retrieval_log: list[dict[str, Any]] | None = None,
    queries: list[str] | None = None,
    sources: list[dict[str, Any]] | None = None,
) -> str:
    """确定性组装「信息缺口与检索边界」：证据笔记缺口小节 + 检索过程边界（系统口径）。"""
    lines: list[str] = ["## 信息缺口与检索边界（系统整理）", ""]
    notes_gap = _notes_section(notes_text or "", "缺口")
    if notes_gap:
        # 笔记可能引用不存在来源编号（缺口描述里顺手带 cite），统一按来源清单清洗。
        valid = {item["n"] for item in (sources or [])}
        notes_gap = strip_invalid_cites(notes_gap, valid) if valid else notes_gap
        lines.append("### 证据笔记记录的缺口")
        lines.append(notes_gap)
        lines.append("")
    lines.append("### 检索边界（确定性记录）")
    if retrieval_log:
        filtered = next((item for item in retrieval_log if item.get("stage") == "relevance_filter"), None)
        if filtered:
            lines.append(f"- 相关性过滤：保留 {filtered.get('kept', '?')} 条来源；各子问题有效来源 {filtered.get('per_query', {})}")
        fetch_fail = [item for item in retrieval_log if item.get("stage") == "fetch" and item.get("status") == "error"]
        for item in fetch_fail[:3]:
            lines.append(f"- 精读失败（仅作标题级线索，未用于定量）：{item.get('url', '')[:80]}（{str(item.get('detail', ''))[:60]}）")
    if sources:
        p3 = [item for item in sources if item.get("tier") == "P3"]
        if p3:
            lines.append(f"- P3 级来源 {len(p3)} 条仅作线索：{'、'.join(item['title'][:20] for item in p3[:3])}")
    lines.append("- 本报告未获取的权威统计（如按销量/款型的渗透率），建议由内部上险数据按高压平台字段自行统计补齐。")
    return "\n".join(lines) + "\n"


def ensure_appendices(
    report: str,
    notes_text: str,
    retrieval_log: list[dict[str, Any]] | None = None,
    queries: list[str] | None = None,
    sources: list[dict[str, Any]] | None = None,
) -> str:
    """模型漏写分析附录章节时的确定性兜底：缺「监测表」「信息缺口」标题则由引擎组装插入。

    检测按标题（heading）而非全文子串——正文散文里出现"缺口"二字不代表有该章节。
    插入位置：在「参考来源」之前。模型已写出对应章节时不覆盖。
    """
    body, _sep, source_part = report.partition("## 参考来源")
    has_monitor = bool(re.search(r"^#{1,6}\s+.*监测.*?$", body, re.MULTILINE))
    has_gap = bool(re.search(r"^#{1,6}\s+.*缺口.*?$", body, re.MULTILINE))
    appendix: list[str] = []
    if not has_monitor:
        monitor = build_monitor_table(notes_text, sources)
        if monitor:
            appendix.append(monitor)
    if not has_gap:
        appendix.append(build_gap_section(notes_text, retrieval_log, queries, sources))
    if not appendix:
        return report
    merged = body.rstrip() + "\n\n" + "\n".join(appendix)
    if source_part:
        merged += "\n## 参考来源" + source_part
    return merged


def build_report_markdown(body: str, sources: list[dict[str, Any]]) -> str:
    """组装最终报告：清理虚构引用 + 追加确定性参考来源清单。"""
    valid = {item["n"] for item in sources}
    body = strip_invalid_cites(body or "", valid)
    if "## 参考来源" in body:
        body = body.split("## 参考来源")[0].rstrip()
    return append_source_section(body, sources)
