"""HTML → 统一文档结构（标题、时间、正文、摘要、标签、品牌/车型、内容哈希）。"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import Any

from bs4 import BeautifulSoup

from knowledge.entities import match_entities

TAG_RULES: dict[str, tuple[str, ...]] = {
    "评测": ("评测", "实测", "试驾", "体验", "长测"),
    "智驾": ("智驾", "辅助驾驶", "NOA", "激光雷达", "ADS", "自动驾驶"),
    "座舱": ("座舱", "车机", "鸿蒙", "语音", "OS"),
    "三电": ("电池", "电驱", "电机", "电控", "续航", "800V", "快充", "补能"),
    "技术方案": ("架构", "平台", "线控", "EE架构", "电子电气", "域控", "芯片"),
    "供应链": ("供应链", "供应商", "配套", "装机", "排产", "产能", "零部件"),
    "上市": ("上市", "发布", "预售", "改款", "新款", "首发"),
    "价格": ("售价", "价格", "万元", "权益", "优惠", "指导价"),
    "销量": ("销量", "交付", "上险", "市场份额", "订单"),
    "口碑": ("口碑", "车主", "用户评价", "投诉", "满意度"),
}

_DATE_PATTERNS = (
    r'"datePublished"\s*:\s*"([^"]+)"',
    r'"publishTime"\s*:\s*"([^"]+)"',
    r"(?:发布时间|发表于|日期|时间)[：:\s]*([0-9]{4}[-/年][0-9]{1,2}[-/月][0-9]{1,2}日?(?:[ T][0-9]{1,2}:[0-9]{2})?)",
    r"([0-9]{4}[-/年][0-9]{1,2}[-/月][0-9]{1,2}日?(?:[ T][0-9]{1,2}:[0-9]{2})?)",
)


def _clean_space(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _parse_date(value: str) -> str:
    text = str(value or "").strip()
    match = re.search(
        r"(20\d{2})[-/年.](\d{1,2})[-/月.](\d{1,2})日?"
        r"(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?",
        text,
    )
    if not match:
        return ""
    year, month, day, hour, minute, second = match.groups()
    try:
        parsed = datetime(
            int(year), int(month), int(day),
            int(hour or 0), int(minute or 0), int(second or 0),
        )
    except ValueError:
        return ""
    return parsed.isoformat(timespec="seconds")


def _meta(soup: BeautifulSoup, **attrs: str) -> str:
    node = soup.find("meta", attrs=attrs)
    return str(node.get("content", "")).strip() if node else ""


def _title(soup: BeautifulSoup) -> str:
    for value in (
        _meta(soup, property="og:title"),
        _meta(soup, name="twitter:title"),
        (soup.find("h1").get_text(" ", strip=True) if soup.find("h1") else ""),
        (soup.title.get_text(" ", strip=True) if soup.title else ""),
    ):
        if value:
            return _clean_space(re.sub(r"\s*[-_|]\s*(42\s*号车库|盖世汽车资讯|电子工程专辑).*$", "", value))
    return ""


def _published_at(soup: BeautifulSoup, html: str) -> str:
    for pattern in _DATE_PATTERNS:
        match = re.search(pattern, html)
        if match:
            parsed = _parse_date(match.group(1))
            if parsed:
                return parsed
    for attrs in (
        {"property": "article:published_time"},
        {"name": "pubdate"},
        {"name": "publishdate"},
        {"itemprop": "datePublished"},
    ):
        value = _meta(soup, **attrs)
        if value:
            parsed = _parse_date(value)
            if parsed:
                return parsed
    time_node = soup.find("time")
    if time_node:
        return _parse_date(str(time_node.get("datetime") or time_node.get_text(" ", strip=True)))
    return ""


def _body(soup: BeautifulSoup) -> str:
    selectors = (
        "article", "div.article-content", "div.article_content", "div.post-content",
        "div.rich_media_content", "div.detail-content", "div.main-content", "div.content",
    )
    candidates: list[tuple[int, Any]] = []
    for selector in selectors:
        for node in soup.select(selector):
            candidates.append((len(node.get_text(" ", strip=True)), node))
    node = max(candidates, key=lambda item: item[0])[1] if candidates else soup.body
    if node is None:
        return ""
    for tag in node.find_all(["script", "style", "nav", "header", "footer", "aside", "form", "noscript"]):
        tag.decompose()
    text = node.get_text("\n", strip=True)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return _clean_space(" ".join(lines))


def _summary(soup: BeautifulSoup, body: str) -> str:
    desc = _meta(soup, name="description") or _meta(soup, property="og:description")
    if len(desc) >= 30:
        return _clean_space(desc)[:240]
    return body[:240]


def _tags(text: str, source_tags: list[str] | None = None) -> list[str]:
    tags = [name for name, words in TAG_RULES.items() if any(word in text for word in words)]
    if not tags:
        tags = list(source_tags or [])[:2]
    return tags


def extract_article(html: str, url: str, source: dict[str, Any], fetched_at: str = "") -> dict[str, Any]:
    soup = BeautifulSoup(html, "html.parser")
    title = _title(soup)
    body = _body(soup)
    published_at = _published_at(soup, html)
    summary = _summary(soup, body)
    tags = _tags(f"{title} {summary}", source.get("tags"))
    brands, models = match_entities(f"{title} {summary} {body[:1200]}")
    content_hash = hashlib.sha256(f"{title}\n{body}".encode("utf-8")).hexdigest()
    doc_id = hashlib.sha256(url.split("#")[0].encode("utf-8")).hexdigest()
    return {
        "doc_id": doc_id,
        "source_id": source.get("id", ""),
        "source_name": source.get("name", ""),
        "url": url.split("#")[0],
        "canonical_url": url.split("#")[0],
        "title": title,
        "published_at": published_at,
        "fetched_at": fetched_at or datetime.now().isoformat(timespec="seconds"),
        "summary": summary,
        # 原文全文入库，供内部检索与回源核验；不截断（截断等于断源），不对外展示或转载。
        "body_text": body,
        "content_hash": content_hash,
        "tags": tags,
        "brands": brands,
        "models": models,
        "word_count": len(body),
    }
