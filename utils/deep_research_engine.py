"""深度调研确定性编排引擎（deep-research Skill / MKT-002）。

模型只承担两次受限调用：检索计划（输出 JSON）、报告正文撰写。
搜索、精读、来源登记、引用清理、报告组装全部由本引擎确定性执行；
工具回执是证据，模型文字不是完成证据。

搜索双源：主搜 AnySearch（HTTP 直连）→ 备搜 Tavily；精读 = fetch_url_text。
两个搜索源都不可用时明确失败，不编造来源。
"""
from __future__ import annotations

import hashlib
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


def parse_verify_reply(text: str, original_body: str = "", min_keep_ratio: float = 0.6) -> dict[str, Any]:
    """解析复核 Agent 的 JSON 回复；解析失败/结构非法一律返回空 issues（宁可不改稿）。

    防护：revised_body 为空时丢弃 issues（有意见但不给修订稿等于没改）；
    给了 original_body 时，revised_body 长度低于原稿 min_keep_ratio 视为截断/清空事故，整体拒绝。
    """
    text = (text or "").strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return {"issues": [], "revised_body": ""}
    try:
        obj = json.loads(match.group(0))
    except json.JSONDecodeError:
        return {"issues": [], "revised_body": ""}
    if not isinstance(obj, dict):
        return {"issues": [], "revised_body": ""}
    issues = obj.get("issues") if isinstance(obj.get("issues"), list) else []
    revised = str(obj.get("revised_body") or "").strip()
    if not issues or not revised:
        return {"issues": [], "revised_body": ""}
    if original_body and len(revised) < len(original_body) * min_keep_ratio:
        return {"issues": [], "revised_body": ""}
    clean_issues = [
        {"quote": str(i.get("quote") or "")[:200], "problem": str(i.get("problem") or "")[:20],
         "evidence": str(i.get("evidence") or "")[:200]}
        for i in issues if isinstance(i, dict)
    ]
    return {"issues": clean_issues, "revised_body": revised}


def parse_tool_choice(text: str, allowed_urls: set[str] | None = None) -> dict[str, Any]:
    """解析补证决策器的工具选择；非法选择一律降级为 none（代码保留执行权，模型只做选择）。

    allowed_urls：web_fetch 只允许抓取已取证来源清单里的 URL，清单外一律拒绝。
    """
    text = (text or "").strip()
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return {"tool": "none", "args": {}, "reason": "解析失败"}
    try:
        obj = json.loads(match.group(0))
    except json.JSONDecodeError:
        return {"tool": "none", "args": {}, "reason": "解析失败"}
    if not isinstance(obj, dict):
        return {"tool": "none", "args": {}, "reason": "结构非法"}
    tool = str(obj.get("tool") or "none")
    args = obj.get("args") if isinstance(obj.get("args"), dict) else {}
    reason = str(obj.get("reason") or "")[:120]
    if tool not in {"web_search", "web_fetch", "none", "kb_search", "db_search"}:
        return {"tool": "none", "args": {}, "reason": f"未知工具 {tool}"}
    if tool in {"web_search", "kb_search", "db_search"}:
        query = str(args.get("query") or "").strip()
        if not query:
            return {"tool": "none", "args": {}, "reason": "缺少检索词"}
        return {"tool": tool, "args": {"query": query[:80]}, "reason": reason}
    if tool == "web_fetch":
        url = str(args.get("url") or "").strip()
        if allowed_urls is not None and url.rstrip("/") not in allowed_urls:
            return {"tool": "none", "args": {}, "reason": "URL 不在已取证来源清单内"}
        if not url.startswith(("http://", "https://")):
            return {"tool": "none", "args": {}, "reason": "URL 非法"}
        return {"tool": tool, "args": {"url": url}, "reason": reason}
    return {"tool": "none", "args": {}, "reason": reason}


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
    raw_intent = str(plan.get("intent") or "").strip()
    plan["intent"] = (
        raw_intent if raw_intent in {"comparison", "report", "quick_fact"}
        else ("comparison" if raw_intent == "comparison" else "report")
    )
    plan["depth"] = plan.get("depth") if plan.get("depth") in {"L1", "L2", "L3"} else "L2"
    raw_issues = plan.get("issues")
    issues: list[dict[str, str]] = []
    if isinstance(raw_issues, list):
        for item in raw_issues[:5]:
            if not isinstance(item, dict):
                continue
            issues.append({
                key: str(item.get(key) or "").strip()
                for key in ("question", "dimension", "slot",
                            "falsifiable_as", "observable", "refuted_if")
            })
    plan["issues"] = issues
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


_DERIVE_DIMENSIONS: dict[str, tuple[str, ...]] = {
    # 维度 → 命中关键词（出现在已取回来源的标题/摘要/正文即视为该维度已覆盖）
    "价格": ("价格", "售价", "定价", "万元"),
    "销量": ("销量", "交付", "月销", "台", "辆"),
    "竞争": ("竞争", "竞品", "对手", "对比", "份额"),
}
_DERIVE_STOPWORDS = ("2026", "2025", "现状", "数据", "趋势", "分析", "格局", "市场", "最新", "报告")


def _extract_core_entity(queries: list[str]) -> str:
    """从多条查询中提取核心调研实体：取最短 query，剔除数字、年份与维度/停用词后的剩余串。

    例：["埃安Ray7 销量 2026", "埃安Ray7 价格"] → "埃安Ray7"。
    提取失败（剩余不足 2 字符）返回空串，调用方跳过派生。
    """
    if not queries:
        return ""
    shortest = min((q for q in queries if q), key=len)
    tokens = [t for t in re.split(r"[\s,，、/|]+", shortest) if t]
    kept = []
    for token in tokens:
        if token in _DERIVE_STOPWORDS or token.isdigit():
            continue
        cleaned = token
        for stop in _DERIVE_STOPWORDS:
            cleaned = cleaned.replace(stop, "")
        cleaned = cleaned.strip()
        if len(cleaned) >= 2:
            kept.append(cleaned)
    return kept[0] if kept else ""


def derive_followup_queries(
    queries: list[str],
    sources: list[dict[str, Any]],
    max_followups: int = 3,
) -> tuple[list[str], dict[str, Any]]:
    """结果驱动派生下一轮检索词（对标 AutoInsight「边取证边派生」纪律）。

    与旧模板拼接（"{query} 现状 数据"）的区别：查询由已取回证据的覆盖面决定——
    1. 维度空缺：价格/销量/竞争三个通用维度在已取回来源（标题+摘要+正文前段）中
       无任何关键词命中时，为缺失维度生成 "{实体} {维度}" 查询；
    2. 指标冲突：detect_metric_conflicts 检出同指标多来源数值冲突时，生成
       "{实体} {指标} 口径 官方" 消歧查询。
    无空缺无冲突时返回空列表——不再为凑轮次硬补。返回 (followups, meta)。
    """
    entity = _extract_core_entity(queries)
    meta: dict[str, Any] = {"entity": entity, "missing_dims": [], "conflict_metrics": []}
    if len(entity) < 2 or not sources:
        return [], meta
    covered = " ".join(
        (s.get("title", "") + " " + s.get("snippet", "") + " " + (s.get("page_text") or "")[:600]).lower()
        for s in sources
    )
    followups: list[str] = []
    for dim, keywords in _DERIVE_DIMENSIONS.items():
        if any(kw.lower() in covered for kw in keywords):
            continue
        meta["missing_dims"].append(dim)
        followups.append(f"{entity} {dim}")
    conflicts = detect_metric_conflicts(sources)
    for conflict in conflicts[:2]:
        metric = conflict["metric"]
        meta["conflict_metrics"].append(metric)
        followups.append(f"{entity} {metric} 口径 官方")
    existing = {q.strip().lower() for q in queries}
    deduped: list[str] = []
    for q in followups:
        if q.strip().lower() in existing or q in deduped:
            continue
        deduped.append(q)
    return deduped[:max_followups], meta


_METRIC_PATTERN = re.compile(
    r"(?P<metric>指导价|起售价|官方价|售价|续航|月销|周销|交付量|销量|市占率|份额)"
    r"[^0-9%]{0,8}?(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>万元|亿元|万台|万辆|万|台|辆|km|公里|%)"
)


# 指标与单位归一：不同措辞/单位落到同一聚合键，否则"指导价/万"与"售价/万元"永远撞不到一起
_METRIC_CANON = {
    "指导价": "价格", "起售价": "价格", "官方价": "价格", "售价": "价格",
    "月销": "销量", "周销": "销量", "交付量": "销量", "销量": "销量",
    "市占率": "份额", "份额": "份额",
    "续航": "续航",
}
_UNIT_CANON = {
    "万元": ("价格类", 1.0), "万": ("价格类", 1.0),
    "亿元": ("金额类", 1.0), "亿": ("金额类", 1.0),
    "万台": ("销量类", 10000.0), "万辆": ("销量类", 10000.0),
    "台": ("销量类", 1.0), "辆": ("销量类", 1.0),
    "km": ("续航类", 1.0), "公里": ("续航类", 1.0),
    "%": ("百分比", 1.0),
}


def detect_metric_conflicts(
    sources: list[dict[str, Any]],
    max_conflicts: int = 3,
    rel_tolerance: float = 0.05,
) -> list[dict[str, Any]]:
    """跨来源同指标数值比对（确定性，不依赖模型）：真口径冲突卡的检测层。

    规则：
    1. 在每个来源的 标题+摘要+正文前段 中抽「指标词+数值+单位」；
    2. 每来源每指标只取首个匹配（起售价/指导价通常最先出现，避免多配置价误报）；
    3. 同一 (指标, 单位) 下若出现相对差 > rel_tolerance 的多个值 → 记一次冲突。
    返回冲突列表：{metric, unit, entries: [{value, n, tier, host}], spread_pct}。
    """
    buckets: dict[tuple[str, str], dict[float, dict[str, Any]]] = {}
    for source in sources or []:
        text = " ".join((
            source.get("title", ""),
            source.get("snippet", ""),
            (source.get("page_text") or "")[:2000],
        ))
        seen_metrics: set[str] = set()
        for match in _METRIC_PATTERN.finditer(text):
            metric = match.group("metric")
            if metric in seen_metrics:
                continue
            seen_metrics.add(metric)
            try:
                value = float(match.group("value"))
            except ValueError:
                continue
            canon_metric = _METRIC_CANON.get(metric, metric)
            unit = match.group("unit")
            canon_unit, scale = _UNIT_CANON.get(unit, (unit, 1.0))
            value = value * scale
            buckets.setdefault((canon_metric, canon_unit), {}).setdefault(value, []).append({
                "value": value, "raw_value": float(match.group("value")), "n": source.get("n"),
                "tier": source.get("tier", "P1"),
                "host": urlparse(source.get("url", "")).netloc, "raw_unit": unit,
            })
    conflicts: list[dict[str, Any]] = []
    for (canon_metric, canon_unit), by_value in buckets.items():
        if len(by_value) < 2:
            continue
        values = sorted(by_value)
        low, high = values[0], values[-1]
        if low <= 0:
            continue
        spread_pct = (high - low) / low * 100
        if spread_pct <= rel_tolerance * 100:
            continue
        # 跨来源约束：两个值的来源集合完全相同（如同一条来源里的多配置价）不算冲突
        low_ns = {e.get("n") for e in by_value[low]}
        high_ns = {e.get("n") for e in by_value[high]}
        if low_ns == high_ns:
            continue
        entries = sorted({id(e): e for e in by_value[low] + by_value[high]}.values(), key=lambda e: e["value"])
        unit_counts: dict[str, int] = {}
        for e in entries:
            unit_counts[e.get("raw_unit", canon_unit)] = unit_counts.get(e.get("raw_unit", canon_unit), 0) + 1
        display_unit = max(unit_counts, key=lambda u: unit_counts[u])
        conflicts.append({
            "metric": canon_metric, "unit": display_unit, "canon_unit": canon_unit,
            "entries": entries, "spread_pct": round(spread_pct, 1),
        })
    conflicts.sort(key=lambda c: -c["spread_pct"])
    return conflicts[:max_conflicts]


def _human_number(value: float) -> str:
    """数值展示：避免科学计数法，大数千分位、小数去尾零。"""
    if abs(value) >= 10000:
        return f"{value:,.0f}"
    text = f"{value:g}"
    return text


def _format_conflict_card(conflict: dict[str, Any]) -> str:
    """把一次指标冲突渲染为口径收敛卡：并列两值、判口径差、给取用建议。"""
    entries = conflict["entries"]
    left, right = entries[0], entries[-1]
    higher = left if (left.get("tier") or "P1") < (right.get("tier") or "P1") else right
    other = right if higher is left else left
    if (higher.get("tier") or "P1") == (other.get("tier") or "P1"):
        advice = (
            f"两方权威等级相同（{higher.get('tier')}），建议同时引用并说明差异来源；"
            f"若报告只取其一，须标注另一口径的存在。"
        )
    else:
        advice = (
            f"优先采信 S{higher.get('n')}（{higher.get('tier')} 级，{higher.get('host')}），"
            f"S{other.get('n')}（{other.get('tier')} 级）作为并列口径标注，不单独采用。"
        )
    vals = " vs ".join(
        f"S{e.get('n')}「{_human_number(e.get('raw_value', e['value']))}{e.get('raw_unit', conflict['unit'])}」"
        for e in entries)
    return (
        f"- **{conflict['metric']} 多口径**：{vals}，相差 {conflict['spread_pct']}%。\n"
        f"  判定：同一指标在不同来源出现不同数值，判定为统计口径、时点或配置版本差异，"
        f"不是数据错误——引用时须同时标注口径，不可直接相减或取平均。\n"
        f"  取用建议：{advice}"
    )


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

    # 补搜轮 2：结果驱动派生（维度空缺 + 指标冲突消歧），替代旧的模板拼接；
    # 无空缺无冲突时不补——不为凑轮次硬搜。
    if len(seen_urls) < MIN_USABLE_SOURCES and queries:
        provisional = [
            {**item, "n": idx + 1, "tier": classify_tier(item.get("url", "")), "page_text": ""}
            for idx, item in enumerate(seen_urls.values())
        ]
        derived, _derive_meta = derive_followup_queries(queries, provisional)
        for derived_query in derived:
            results, _engine = _search_once(derived_query, log, 3)
            _collect(results, derived_query)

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


def _renumber(sources: list[dict[str, Any]]) -> None:
    for idx, item in enumerate(sources, start=1):
        item["n"] = idx


def extend_retrieval(
    queries: list[str],
    sources: list[dict[str, Any]],
    log: list[dict[str, Any]] | None = None,
    fetch_budget: int = 2,
) -> int:
    """DAG 动态补证的搜索入口：对补证查询双源搜索，新来源按既有纪律并入 sources。

    与 execute_retrieval 共用同一套过滤（is_relevant）/去重/分层/精读逻辑；
    追加后全量重编号（[cite:N] 在补证之后的撰写阶段才生成，编号安全）。
    返回新增来源条数。
    """
    existing = {s["url"].rstrip("/") for s in sources}
    new_items: list[dict[str, Any]] = []
    for query in queries:
        results, _engine = _search_once(query, log, 4)
        for item in results:
            if not is_relevant(item.get("title", ""), item.get("snippet", ""), queries):
                continue
            url = item["url"].rstrip("/")
            if url in existing:
                continue
            existing.add(url)
            new_items.append(item)
    for item in new_items[:fetch_budget]:
        url = item["url"].rstrip("/")
        page_text = ""
        try:
            page_text = fetch_url_text(url, FETCH_MAX_CHARS)
            if log is not None:
                log.append({"stage": "fetch", "url": url, "status": "ok", "chars": len(page_text)})
        except Exception as exc:
            if log is not None:
                log.append({"stage": "fetch", "url": url, "status": "error", "detail": str(exc)[:120]})
        sources.append({
            "n": 0,
            "title": item.get("title") or url,
            "url": url,
            "tier": classify_tier(url),
            "as_of": date.today().isoformat(),
            "snippet": item.get("snippet", ""),
            "page_text": page_text,
        })
    _renumber(sources)
    return len(new_items[:fetch_budget])


def extend_fetch(url: str, sources: list[dict[str, Any]], log: list[dict[str, Any]] | None = None) -> bool:
    """DAG 动态补证的精读入口：抓取 URL 正文。URL 已在 sources 中则回填 page_text，
    否则作为新来源追加。返回是否产生内容更新。"""
    page_text = ""
    try:
        page_text = fetch_url_text(url, FETCH_MAX_CHARS)
        if log is not None:
            log.append({"stage": "fetch", "url": url, "status": "ok", "chars": len(page_text)})
    except Exception as exc:
        if log is not None:
            log.append({"stage": "fetch", "url": url, "status": "error", "detail": str(exc)[:120]})
        return False
    key = url.rstrip("/")
    for item in sources:
        if item["url"].rstrip("/") == key:
            item["page_text"] = page_text
            _renumber(sources)
            return True
    sources.append({
        "n": 0, "title": url, "url": url, "tier": classify_tier(url),
        "as_of": date.today().isoformat(), "snippet": "", "page_text": page_text,
    })
    _renumber(sources)
    return True


def build_evidence_block(sources: list[dict[str, Any]]) -> str:
    lines = []
    for item in sources:
        content = item.get("page_text") or item.get("snippet") or ""
        content = re.sub(r"\s+", " ", content).strip()
        if item.get("origin") == "kb":
            line_no = item.get("snippet_line") or 0
            loc = f"，原文第 {line_no} 行附近" if line_no else ""
            receipt = f"｜回执 {item['receipt']}" if item.get("receipt") else ""
            lines.append(
                f"[cite:{item['n']}]（KB·{item.get('business_domain') or '内部知识库'}{receipt}）{item['title']} — {item['url']}{loc}\n{content[:EVIDENCE_CHARS_PER_SOURCE]}"
            )
        elif item.get("origin") == "db":
            receipt = f"｜回执 {item['receipt']}" if item.get("receipt") else ""
            lines.append(
                f"[cite:{item['n']}]（DB·{item.get('table') or '内部数据库'}{receipt}）{item['title']} — {item['url']}\n{content[:EVIDENCE_CHARS_PER_SOURCE]}"
            )
        else:
            receipt = f"，回执 {item['receipt']}" if item.get("receipt") else ""
            lines.append(
                f"[cite:{item['n']}]（{item['tier']}{receipt}）{item['title']} — {item['url']}\n{content[:EVIDENCE_CHARS_PER_SOURCE]}"
            )
    return "\n\n".join(lines)


def strip_invalid_cites(text: str, valid_numbers: set[int]) -> str:
    """删除指向不存在来源的 [cite:N]，防止虚构引用。

    兼容模型偶发的 ``[cite:12,15]`` / ``[cite:12、15]`` 多编号写法：
    逐个校验，保留有效编号，全部无效时整段删除。
    """

    def _sub(match: re.Match) -> str:
        numbers = [int(number) for number in re.findall(r"\d+", match.group(1))]
        kept = [str(number) for number in numbers if number in valid_numbers]
        return f"[cite:{','.join(kept)}]" if kept else ""

    return re.sub(r"\[cite:([\d,\s、]+)\]", _sub, text)


_VISUAL_BLOCK_RE = re.compile(r"```visual\s*\n(.*?)\n```", re.DOTALL)


def sanitize_visual_blocks(body: str, valid_sources: set[int]) -> tuple[str, int]:
    """图表块纪律（用户 2026-12-10 定）：只保留有真实数据且可回溯引用编号的图。

    规则：visual 块必须带 sources（引用编号，全部有效）且至少一个 series 含
    非空数值序列；装饰性图（无 sources / 无数据 / 引用虚构编号）整体移除。
    返回 (清洗后正文, 移除块数)。
    """
    dropped = 0

    def _sub(match: re.Match) -> str:
        nonlocal dropped
        try:
            data = json.loads(match.group(1))
        except json.JSONDecodeError:
            dropped += 1
            return ""
        if not isinstance(data, dict):
            dropped += 1
            return ""
        srcs = [int(n) for n in (data.get("sources") or []) if str(n).lstrip("-").isdigit()]
        series = [s for s in (data.get("series") or []) if isinstance(s, dict)]
        numeric = [
            s for s in series
            if isinstance(s.get("data"), list) and s["data"]
            and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in s["data"])
        ]
        if not srcs or not numeric or any(n not in valid_sources for n in srcs):
            dropped += 1
            return ""
        return match.group(0)

    return _VISUAL_BLOCK_RE.sub(_sub, body), dropped


def append_source_section(text: str, sources: list[dict[str, Any]]) -> str:
    lines = [text.rstrip(), "", "## 参考来源", ""]
    for item in sources:
        if item.get("origin") == "kb":
            line_no = item.get("snippet_line") or 0
            loc = f"，片段位于原文第 {line_no} 行附近" if line_no else ""
            receipt = f"，回执 {item['receipt']}" if item.get("receipt") else ""
            lines.append(
                f"{item['n']}. [KB·{item.get('business_domain') or '内部知识库'}] {item['title']} — {item['url']}{loc}{receipt}"
            )
        elif item.get("origin") == "db":
            receipt = f"，回执 {item['receipt']}" if item.get("receipt") else ""
            lines.append(
                f"{item['n']}. [DB·{item.get('table') or '内部数据库'}] {item['title']} — {item['url']}（{item['tier']}，时点 {item['as_of']}{receipt}）"
            )
        else:
            receipt = f"，回执 {item['receipt']}" if item.get("receipt") else ""
            lines.append(
                f"{item['n']}. {item['title']} — {item['url']}（{item['tier']}，时点 {item['as_of']}{receipt}）"
            )
    return "\n".join(lines) + "\n"


def ensure_receipts(sources: list[dict[str, Any]]) -> None:
    """为每层来源补齐取证回执：DB/KB 已由各自入口生成，联网来源按 URL 生成 RCPT-WEB。"""

    for item in sources:
        if item.get("receipt"):
            continue
        url = str(item.get("url") or "")
        digest = hashlib.sha1(f"{item.get('tier', '')}|{url}".encode("utf-8")).hexdigest()[:10].upper()
        item["receipt"] = f"RCPT-{'KB' if item.get('origin') == 'kb' else 'WEB'}-{digest}"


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
    kb_info: dict[str, Any] | None = None,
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
    if not any(item.get("origin") == "db" for item in (sources or [])):
        lines.append("- 本报告未获取的权威统计（如按销量/款型的渗透率），建议由内部上险数据按高压平台字段自行统计补齐。")
    if kb_info:
        if kb_info.get("warning"):
            lines.append(f"- 知识库主路异常/降级：{kb_info['warning']}")
        if kb_info.get("fallback"):
            reasons = "；".join(
                str(item.get("reason") or "")[:80]
                for item in kb_info["fallback"][:3] if isinstance(item, dict)
            )
            lines.append(
                f"- 知识库降级备路召回 {len(kb_info['fallback'])} 次，仅留回执供人工核对，"
                f"未计入报告命中（{reasons or '原因见回执'}）。"
            )
        receipts = [str(item) for item in (kb_info.get("receipts") or []) if item]
        if receipts:
            lines.append(f"- 知识库回执：{'、'.join(receipts[:5])}")
        domains = [str(item) for item in (kb_info.get("domains") or []) if item]
        if domains:
            lines.append(f"- 知识库检索资料领域：{'、'.join(domains)}")
    return "\n".join(lines) + "\n"


def build_evidence_overview(
    sources: list[dict[str, Any]],
    retrieval_log: list[dict[str, Any]] | None = None,
    queries: list[str] | None = None,
    plan: dict[str, Any] | None = None,
    kb_info: dict[str, Any] | None = None,
    db_info: dict[str, Any] | None = None,
) -> str:
    """确定性组装「取证概览」：计划、检索词、轮次、来源分层、抓取成败、各层状态。

    对标 AutoInsight 深度研报的任务链透明度（2026-12-04 拆解）：让读者在
    正文之外直接看到"这次查了什么、命中多少、来源什么层级、哪些抓取失败"。
    全部取自引擎日志，不新增任何数字、不依赖模型；无来源时返回空串。
    """
    if not sources:
        return ""
    lines: list[str] = ["## 取证概览（确定性记录）", ""]
    if plan:
        profile_label = {
            "quick_fact": "快问档（≥2 源，其中权威结构化源 ≥1）",
            "comparison": "标准档（按深度）",
            "report": "标准档（按深度）",
        }.get(str(plan.get("intent") or ""), "标准档（按深度）")
        lines.append(
            f"- 意图 {plan.get('intent', 'report')} · 深度 {plan.get('depth', 'L2')} · "
            f"质量门 {profile_label}"
        )
    # 检索顺序声明与各层状态（口径：先内部知识库、再数据库、最后联网）
    db_hits = sum(1 for item in sources if item.get("origin") == "db")
    kb_hits = sum(1 for item in sources if item.get("origin") == "kb")
    web_hits = len(sources) - db_hits - kb_hits
    db_state = "未覆盖到结构化检索词" if not db_info or not db_info.get("queries") else "未命中"
    if db_info is not None:
        if db_info.get("warning"):
            db_state = f"异常（{db_info['warning']}）"
        elif db_hits:
            db_state = f"命中 {db_hits} 条，表：{'、'.join(db_info.get('tables') or []) or '—'}"
        elif db_info.get("queries"):
            db_state = "未命中（库内无对应车型/指标）"
    kb_state = "未覆盖到非结构化检索词"
    if kb_info is not None and kb_info.get("queries"):
        if kb_info.get("warning"):
            kb_state = f"异常（{kb_info['warning']}）"
        elif kb_info.get("sufficient"):
            kb_state = f"命中充足 {kb_hits} 条"
        else:
            kb_state = f"命中不足（{kb_hits} 条 < 阈值）"
    lines.append(
        f"- 检索分层：非结构化与结构化检索词先查内部知识库（{kb_state}）→ 结构化事实再落内部数据库取权威口径（{db_state}）→ 仍有缺口或证据过薄时进联网（{web_hits} 条）"
    )
    if db_info and db_info.get("gap"):
        lines.append("- 数据库层缺口：" + "；".join(str(g) for g in db_info["gap"]))
    if queries:
        lines.append(f"- 检索词（{len(queries)} 条）：{'；'.join(queries)}")
    unused: list[str] = []
    if db_info and db_info.get("queries") and not db_hits:
        unused.append("数据库层「" + "；".join(str(q) for q in db_info["queries"][:3]) + "」0 命中")
    if kb_info is not None and kb_info.get("queries") and not kb_hits:
        unused.append("知识库层「" + "；".join(str(q) for q in kb_info["queries"][:3]) + "」0 命中")
    if unused:
        lines.append("- 查过但未采用（检索过但零命中或被过滤，不进结论）：" + "；".join(unused))
    if plan and plan.get("counter_queries"):
        lines.append(f"- 反方检索词：{'；'.join(plan['counter_queries'])}")
    if retrieval_log:
        rounds = [item for item in retrieval_log if item.get("stage") == "search"]
        ok = sum(1 for item in rounds if item.get("status") == "ok")
        err = sum(1 for item in rounds if item.get("status") == "error")
        engines = sorted({str(item.get("engine")) for item in rounds if item.get("engine")})
        if rounds:
            lines.append(
                f"- 检索请求 {len(rounds)} 次（成功 {ok} / 失败 {err}）；搜索源：{'、'.join(engines) or '—'}"
            )
        filtered = next((item for item in retrieval_log if item.get("stage") == "relevance_filter"), None)
        if filtered:
            lines.append(f"- 相关性过滤后保留 {filtered.get('kept', '?')} 条来源")
        fetch = [item for item in retrieval_log if item.get("stage") == "fetch"]
        fetch_ok = sum(1 for item in fetch if item.get("status") == "ok")
        fetch_err = [item for item in fetch if item.get("status") == "error"]
        if fetch:
            tail = ""
            if fetch_err:
                tail = "；失败（仅作标题级线索）：" + "、".join(
                    str(item.get("url", ""))[:50] for item in fetch_err[:3]
                )
            lines.append(f"- 精读 {fetch_ok} 条成功 / {len(fetch_err)} 条失败{tail}")
    tiers = {tier: sum(1 for item in sources if item.get("tier") == tier) for tier in ("P0", "P1", "P2", "P3")}
    lines.append(
        "- 来源分层：DB %d / KB %d / P0 %d / P1 %d / P2 %d / P3 %d（DB=内部数据库结构化事实，KB=内部知识库，"
        "两者为最高采信层；P3 仅作线索，不锚定结论）"
        % (db_hits, kb_hits, tiers["P0"], tiers["P1"], tiers["P2"], tiers["P3"])
    )
    if kb_info:
        excluded = int(kb_info.get("excluded_index") or 0)
        off_topic = int(kb_info.get("off_topic") or 0)
        if excluded:
            lines.append(f"- 已排除的索引类条目：{excluded} 条（INDEX/README/目录类，不计为证据）")
        if off_topic:
            lines.append(f"- 已排除的相关性不足条目：{off_topic} 条（未命中核心实体，标 off_topic，不进入结论）")
        skip_reasons = kb_info.get("skip_reasons") or {}
        for node, reason in skip_reasons.items():
            lines.append(f"- 节点跳过：{node} — {reason}")
        cap = str(kb_info.get("confidence_cap") or "")
        if cap:
            label = {"high": "高", "medium": "中", "low": "低"}.get(cap, cap)
            lines.append(f"- 置信度上限：{label}（按证据层级封顶，正文不得超过）")
    headline = [item for item in sources if item.get("tier") in {"DB", "KB"} or item.get("origin") in {"db", "kb"}][:5]
    if not headline:
        headline = [item for item in sources if item.get("tier") in {"P0", "P1"}][:5]
    if headline:
        lines.append("- 权威来源抽样：" + "；".join(
            f"{item.get('tier')} {item['title'][:24]}" for item in headline
        ))
    # 数据边界声明（口径：覆盖不足必须显式声明，不做交付拦截；用户 2026-12-10 定）
    boundary: list[str] = []
    if len(sources) < 4:
        boundary.append(f"去重来源 {len(sources)} 条（<4），结论广度受限")
    if db_info is not None and db_info.get("queries") and not db_hits:
        boundary.append("结构化底座零命中，缺少权威数值口径")
    if kb_info is not None and kb_info.get("queries") and not kb_hits:
        boundary.append("知识库零命中，缺内部资料佐证")
    as_of_list = sorted({str(item.get("as_of") or "")[:7] for item in sources if item.get("as_of")})
    if as_of_list:
        boundary.append("数据时点：" + "、".join(x for x in as_of_list if x))
    if boundary:
        lines.append("- 数据边界声明：" + "；".join(boundary) + "。请据此判断结论适用范围")
    lines.append("")
    return "\n".join(lines)


def build_caliber_section(notes_text: str, sources: list[dict[str, Any]] | None = None) -> str:
    """组装「口径冲突与收敛」：引擎检测层的真冲突卡 + 模型笔记口径警示作为补充。

    冲突卡由 detect_metric_conflicts 对多来源同指标数值实际比对产出（确定性），
    不再只搬运模型笔记；笔记小节仍有则附后作为定性补充。两者皆空返回空串。
    """
    cards: list[str] = []
    for conflict in detect_metric_conflicts(sources or []):
        cards.append(_format_conflict_card(conflict))
    notes_body = _notes_section(notes_text or "", "口径警示")
    if not cards and not notes_body.strip():
        return ""
    valid = {item["n"] for item in (sources or [])}
    parts: list[str] = ["## 口径冲突与收敛（系统整理）\n"]
    if cards:
        parts.append(
            "> 以下冲突由引擎对多来源同指标数值实际比对检出：同一指标出现多个数值时，"
            "须同时标注口径，不可直接相减或取平均。\n"
            + "\n".join(cards)
        )
    if notes_body.strip():
        qualifier = "模型笔记补充（定性口径警示）：" if cards else ""
        body = strip_invalid_cites(notes_body, valid) if valid else notes_body
        parts.append(qualifier + body.strip())
    return "\n\n".join(parts) + "\n"


def ensure_appendices(
    report: str,
    notes_text: str,
    retrieval_log: list[dict[str, Any]] | None = None,
    queries: list[str] | None = None,
    sources: list[dict[str, Any]] | None = None,
    plan: dict[str, Any] | None = None,
    kb_info: dict[str, Any] | None = None,
    db_info: dict[str, Any] | None = None,
) -> str:
    """模型漏写分析附录章节时的确定性兜底。

    缺「取证概览」「口径冲突」「监测表」「信息缺口」任一标题时由引擎组装插入。
    检测按标题（heading）而非全文子串——正文散文里出现"缺口"二字不代表有该章节。
    插入位置：在「参考来源」之前。模型已写出对应章节时不覆盖。
    """
    body, _sep, source_part = report.partition("## 参考来源")
    has_overview = bool(re.search(r"^#{1,6}\s+.*取证概览.*?$", body, re.MULTILINE))
    has_caliber = bool(re.search(r"^#{1,6}\s+.*口径.*?$", body, re.MULTILINE))
    has_monitor = bool(re.search(r"^#{1,6}\s+.*监测.*?$", body, re.MULTILINE))
    has_gap = bool(re.search(r"^#{1,6}\s+.*缺口.*?$", body, re.MULTILINE))
    appendix: list[str] = []
    if not has_overview:
        overview = build_evidence_overview(sources or [], retrieval_log, queries, plan, kb_info=kb_info, db_info=db_info)
        if overview:
            appendix.append(overview)
    if not has_caliber:
        caliber = build_caliber_section(notes_text, sources)
        if caliber:
            appendix.append(caliber)
    if not has_monitor:
        monitor = build_monitor_table(notes_text, sources)
        if monitor:
            appendix.append(monitor)
    if not has_gap:
        appendix.append(build_gap_section(notes_text, retrieval_log, queries, sources, kb_info=kb_info))
    if not appendix:
        return report
    merged = body.rstrip() + "\n\n" + "\n".join(appendix)
    if source_part:
        merged += "\n## 参考来源" + source_part
    return merged


_GENERIC_ENTITY_TERMS = {
    "最新", "月销", "多少", "对比", "价格", "配置", "政策", "市场", "变化", "什么",
    "哪个", "分析", "格局", "竞争力", "更强", "值得买", "最新月销多少", "怎么样",
    # 指标/时间类短语不是实体：否则会把「最新月销量」当成必须出现在正文里的实体。
    "销量", "月销量", "最新月销量", "最新月", "近12月", "同比", "环比",
    # 题面通用描述不是实体（车型清单类提问常见）。
    "车型", "在售车型", "在售车型清单", "车型清单", "清单", "在售",
}
# 价格带/数量/时间片段不是实体（20-25万、25%、12月、2026）。
_QUANTITY_ENTITY_RE = re.compile(
    r"\d+(?:\.\d+)?(?:\s*[-~至]\s*\d+(?:\.\d+)?)?\s*(?:万|万元|元|辆|%|km|kWh|月|年|日|季|季度)?"
)


def question_entities(question: str, queries: list[str] | None = None) -> list[str]:
    """从题面派生「所问实体」（用于实体不符硬伤校验，用户 2026-12-11 定）。

    规则：按标点/连词切分，保留 2-12 字、非通用词、且出现在检索词中或含
    数字/字母的片段（车型名、政策专名），最多 4 个。切不出则返回空（不强校验）。
    """
    ents: list[str] = []
    for chunk in re.split(r"[，。？?！、,\s与和：:（）()（）]+", str(question or "")):
        c = chunk.strip()
        if not (2 <= len(c) <= 12) or c in _GENERIC_ENTITY_TERMS:
            continue
        # 价格带/数量/百分比不是实体：「20-25万」这类片段会把缺口报告写成「该实体无数据」。
        if _QUANTITY_ENTITY_RE.fullmatch(c):
            continue
        if any(c in str(q) for q in (queries or [])) or re.search(r"[0-9A-Za-z]", c):
            if c not in ents:
                ents.append(c)
        if len(ents) >= 4:
            break
    return ents


def build_inventory_section(
    db_info: dict[str, Any] | None = None,
    kb_info: dict[str, Any] | None = None,
    layer_stats: dict[str, Any] | None = None,
    retrieval_log: list[dict[str, Any]] | None = None,
    gapfill: list[dict[str, Any]] | None = None,
) -> str:
    """取证盘点（分层记账，用户 2026-12-11 定）：每个槽位/每层记录
    检索词/调用次数/命中数/为空原因，进报告，不得只写「来源不足」。"""
    lines: list[str] = ["## 取证盘点（分层记账）", ""]
    stats = layer_stats or {}

    def _stat(layer: str, key: str, default: int = 0) -> int:
        return int((stats.get(layer) or {}).get(key) or default)

    kb_queries = list((kb_info or {}).get("queries") or [])
    kb_hits = _stat("kb", "hits", int((kb_info or {}).get("hits") or 0))
    kb_calls = _stat("kb", "calls", 1 if kb_queries else 0)
    kb_warn = (kb_info or {}).get("warning")
    kb_reason = ""
    if kb_warn:
        kb_reason = f"异常：{kb_warn}"
    elif kb_calls and not kb_hits:
        kb_reason = "零命中（可能无该实体/主题覆盖，或被去重合并）"
    if kb_queries or kb_calls:
        lines.append(
            f"- 知识库层：检索词 {len(kb_queries)} 条（{'；'.join(str(q) for q in kb_queries[:4]) or '—'}）；"
            f"调用 {kb_calls} 次；命中 {kb_hits} 条" + (f"；{kb_reason}" if kb_reason else "")
        )
    else:
        lines.append("- 知识库层：本轮未调用（无适配检索词或被条件跳过，理由见 skip_ledger）")

    db_queries = list((db_info or {}).get("queries") or [])
    db_hits = _stat("db", "hits", int((db_info or {}).get("hits") or 0))
    db_calls = _stat("db", "calls", 1 if db_queries else 0)
    db_status = str((db_info or {}).get("status") or "")
    db_warn = (db_info or {}).get("warning")
    db_reason = ""
    if db_warn:
        db_reason = f"异常：{db_warn}"
    elif db_calls and not db_hits:
        db_reason = "零命中（库内无该实体/指标覆盖）"
    if db_queries or db_calls:
        lines.append(
            f"- 数据库层：检索词 {len(db_queries)} 条（{'；'.join(str(q) for q in db_queries[:4]) or '—'}）；"
            f"调用 {db_calls} 次；命中 {db_hits} 条"
            + (f"；状态 {db_status}" if db_status else "")
            + (f"；{db_reason}" if db_reason else "")
        )
    else:
        lines.append("- 数据库层：本轮未调用（无可结构化检索词）")

    web_calls = _stat("web", "calls")
    web_hits = _stat("web", "hits")
    filtered = sum(1 for item in (retrieval_log or []) if item.get("stage") == "relevance_filter")
    lines.append(
        f"- 联网层：调用 {web_calls} 次；命中 {web_hits} 条"
        + (f"；被相关性过滤剔除 {filtered} 项" if filtered else "")
        + ("" if web_calls else "（未触发：内部层已充足或无缺口）")
    )
    rounds = len(gapfill or [])
    lines.append(
        f"- 缺口补证轮：{rounds} 轮"
        + ("" if rounds else "（未触发：无未解析槽位且证据厚度达标）")
    )
    return "\n".join(lines)


def build_report_markdown(
    body: str,
    sources: list[dict[str, Any]],
    inventory_md: str = "",
    disclosures: list[str] | None = None,
) -> str:
    """组装最终报告：清理虚构引用 + 取证盘点/交付披露 + 确定性参考来源清单。"""
    ensure_receipts(sources)
    valid = {item["n"] for item in sources}
    body = strip_invalid_cites(body or "", valid)
    body, _dropped_visuals = sanitize_visual_blocks(body, valid)
    if "## 参考来源" in body:
        body = body.split("## 参考来源")[0].rstrip()
    if inventory_md:
        body += "\n\n" + inventory_md
    report = append_source_section(body, sources)
    if disclosures:
        report += "\n\n## 交付披露（证据厚度，非拦截项）\n\n" + "\n".join(
            f"- {item}" for item in disclosures
        ) + "\n"
    return report


def build_verify_error_disclosure(detail: str) -> str:
    """复核模型异常时的显式「未核」披露；数值仍经代码预检/后检，但不得静默通过。"""
    reason = str(detail or "").strip()[:160] or "未知异常"
    return (
        "## 数值复核未完成（未核）\n\n"
        f"- 复核模型调用异常：{reason}\n"
        "- 本文数字仅经代码预检/后检（逐条对回证据原文），未经模型语义复核，"
        "按「未核」交付，结论不得据此上调置信度。"
    )


def classify_delivery(
    *,
    validation_status: str,
    gaps: list[dict[str, Any]] | None = None,
    verify_info: dict[str, Any] | None = None,
    answerability: dict[str, Any] | None = None,
    plan_degraded: bool = False,
    disclosures: list[str] | None = None,
) -> str:
    """把交付结果归一为四档：pass / pass_with_disclosure / gap_deliverable / needs_repair。

    - needs_repair：验收未通过，禁止发布；
    - gap_deliverable：存在未解析缺口，仍可交付但须标注缺口；
    - pass_with_disclosure：无缺口但有披露（未核/计划降级/实体未消歧/降级原因）；
    - pass：完全干净。
    """
    if str(validation_status or "") != "passed":
        return "needs_repair"
    if list(gaps or []):
        return "gap_deliverable"
    verify = verify_info or {}
    unverified = bool(verify.get("unverified")) or verify.get("status") == "error"
    not_answerable = bool(
        isinstance(answerability, dict)
        and answerability.get("applicable")
        and not answerability.get("answerable")
    )
    if unverified or plan_degraded or not_answerable or list(disclosures or []):
        return "pass_with_disclosure"
    return "pass"


def delivery_tier(delivery_class: str) -> str:
    """交付四档 → run-state 三档：delivered / partial / blocked。

    - pass：验收通过且无缺口无披露 → delivered；
    - pass_with_disclosure / gap_deliverable：可交付但带缺口/披露 → partial；
    - needs_repair（含未知分类）：验收未过 → blocked，绝不写 delivered。
    """
    return {
        "pass": "delivered",
        "pass_with_disclosure": "partial",
        "gap_deliverable": "partial",
        "needs_repair": "blocked",
    }.get(str(delivery_class or "").strip(), "blocked")
