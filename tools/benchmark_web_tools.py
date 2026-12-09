"""Benchmark 专用联网工具：内网 SearXNG 聚合检索 + web-reader 精读。

口径（2026-12-01 用户定）：
- SearXNG 排在联网链路第一位：内网自建、无限额、不受外部搜索接口波动影响；
- web-reader（8020）文档标注「仅内网、勿暴露公网」，默认不挂载；
  只有显式设置 BENCHMARK_WEB_READER_URL 后才启用，本机打不通时不绕过；
- 检索回执统一 RCPT-RET-*，输出固定为 `N. 标题 / URL / 摘要`，可直接被
  节点内确定性抽取（web_fact_candidates）与回执计数识别；
- 精读结果保留原始链接与抓取时间，便于证据回溯。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from datetime import datetime
from urllib.parse import urlencode, urlparse
from urllib.request import ProxyHandler, Request, build_opener

from agentscope.message import TextBlock
from agentscope.tool import ToolChunk

from tools.custom_tools import TraceableReadOnlyTool, record_tool_call

# 内网 SearXNG：默认接用户已部署的聚合实例（360/Brave/DDG/Bing → JSON）。
SEARXNG_BASE_URL = os.getenv(
    'BENCHMARK_SEARXNG_URL', 'http://82.157.138.187:8080').rstrip('/')
SEARXNG_TIMEOUT = max(3, int(os.getenv('BENCHMARK_SEARXNG_TIMEOUT', '12')))
# web-reader 仅内网可用：未配置时工具不挂载，不假装可用。
WEB_READER_URL = os.getenv('BENCHMARK_WEB_READER_URL', '').rstrip('/')
WEB_READER_TIMEOUT = max(3, int(os.getenv('BENCHMARK_WEB_READER_TIMEOUT', '20')))
# 可选出口代理：默认直连（实测直连优于走本地代理）；需要对照时显式设置。
HTTP_PROXY = os.getenv('BENCHMARK_HTTP_PROXY', '').strip()


def _opener():
    """默认直连；仅当显式配置 BENCHMARK_HTTP_PROXY 时才走代理。"""
    proxies = {'http': HTTP_PROXY, 'https': HTTP_PROXY} if HTTP_PROXY else {}
    return build_opener(ProxyHandler(proxies))


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _post(url: str, payload: dict, headers: dict | None = None, timeout: int = 12) -> dict:
    """最小 JSON 客户端：只发公开查询，不带内部数据。"""
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    request = Request(
        url, data=body, method='POST',
        headers={'Content-Type': 'application/json', 'Accept': 'application/json',
                 **(headers or {})},
    )
    with _opener().open(request, timeout=timeout) as response:
        raw = response.read(4 * 1024 * 1024)
    return json.loads(raw.decode('utf-8', errors='replace'))


def _get_json(url: str, timeout: int = 12) -> dict:
    request = Request(
        url, headers={'Accept': 'application/json',
                      'User-Agent': 'BenchmarkResearchAgent/1.0'},
    )
    with _opener().open(request, timeout=timeout) as response:
        raw = response.read(4 * 1024 * 1024)
    return json.loads(raw.decode('utf-8', errors='replace'))


# 竞品对标联网优先域：汽车之家、盖世汽车、CnEVPost 同级。
# 结果按此顺序前置，避免优先站点被 limit 截掉；排序不改召回，只改展示顺序。
PRIORITY_SITES = ('autohome.com.cn', 'gasgoo.com', 'cnevpost.com')


def _priority_rank(url: str) -> int:
    host = urlparse(url).netloc.lower().split(':')[0]
    for index, domain in enumerate(PRIORITY_SITES):
        if host == domain or host.endswith('.' + domain):
            return index
    return len(PRIORITY_SITES)


def searxng_items(payload: dict, limit: int) -> list[dict]:
    """把 SearXNG 返回结构归一为可回执的条目；丢弃非 http(s) 结果。"""
    rows = payload.get('results') if isinstance(payload, dict) else None
    items: list[dict] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        url = str(row.get('url') or '').strip()
        if not url.startswith(('http://', 'https://')):
            continue
        items.append({
            'title': str(row.get('title') or url).strip()[:300],
            'url': url,
            'snippet': str(row.get('content') or row.get('snippet') or '').strip()[:1200],
            'published_at': str(row.get('publishedDate') or row.get('published') or '')[:40],
            'engine': str(row.get('engine') or ','.join(row.get('engines') or []) or '')[:60],
        })
    # 优先站点稳定前置，再截断；普通结果保持原有相对顺序。
    items.sort(key=lambda item: _priority_rank(item['url']))
    return items[:limit]


def ret_receipt_ids(items: list[dict], query: str) -> list[str]:
    """SearXNG 回执：同一查询稳定编号，前缀按约定用 RCPT-RET-*。"""
    digest = hashlib.sha1(f'searxng_search|{query}'.encode('utf-8')).hexdigest()[:8].upper()
    return [f'RCPT-RET-{digest}-{index:02d}' for index in range(1, len(items) + 1)]


# 查询里的通用词：不参与"结果是否相关"的判断，只认车型/品牌这类特征词。
_GENERIC_QUERY_TOKENS = {
    '款', '续航', '电池', '快充', '充电', '功率', '时间', '能耗', '电耗', '电机',
    '扭矩', '官方', '参数', '实测', '评测', '多少', '什么', '是否', '支持',
    '平台', '高压', '版', '和', '与', '的', '是',
}


def has_relevant_hit(items: list[dict], query: str) -> bool:
    """结果是否与查询主体相关。

    上游引擎被限流/验证码时，SearXNG 会返回一批"非空但完全不相关"的页面
    （如查元PLUS 返回纽约旅游、棒棒糖包装）。这类结果若按命中入账，会挡住
    后续 any_search / tavily 轮转，所以先在工具层拦掉，交给换源逻辑。
    """
    tokens = [token for token in re.split(r'\s+', str(query or ''))
              if len(token) >= 2 and token not in _GENERIC_QUERY_TOKENS]
    if not tokens:
        return True
    for item in items:
        blob = f"{item.get('title') or ''} {item.get('snippet') or ''}"
        if any(token in blob for token in tokens):
            return True
    return False


def format_searxng_text(items: list[dict], query: str) -> str:
    """输出 `N. 标题 / URL / 摘要` 块 + 可引用回执，供确定性抽取与计数。"""
    blocks = []
    for index, item in enumerate(items, 1):
        blocks.append(
            f"{index}. {item['title']}\nURL: {item['url']}\n摘要: {item['snippet']}"
        )
    text = '\n\n'.join(blocks)
    receipts = ret_receipt_ids(items, query)
    if receipts:
        text += '\n\n【可引用回执】\n' + '\n'.join(
            f"- {receipt} | {str(items[i]['title'])[:80]} | {items[i]['url']}"
            for i, receipt in enumerate(receipts)
        )
    return text


class SearxngSearchTool(TraceableReadOnlyTool):
    """内网 SearXNG 聚合检索（联网链路第一跳，无鉴权、不限额）。"""

    name = 'searxng_search'
    description = (
        '内网 SearXNG 聚合搜索（360/Brave/DDG/Bing），返回标题、URL 与摘要；'
        '作为联网检索首选，失败后再轮转 any_search / tavily_search。'
    )
    input_schema = {
        'type': 'object',
        'properties': {
            'query': {'type': 'string', 'description': '搜索关键词或问题。'},
            'max_results': {
                'type': 'integer',
                'description': '返回结果数量，默认 8，最大 20。',
                'default': 8,
            },
            'language': {
                'type': 'string',
                'description': '结果语言，默认 zh-CN。',
                'default': 'zh-CN',
            },
        },
        'required': ['query'],
    }

    async def call(self, query: str, max_results: int = 8,
                   language: str = 'zh-CN') -> ToolChunk:
        started = time.monotonic()
        limit = max(1, min(int(max_results or 8), 20))
        if not SEARXNG_BASE_URL:
            record_tool_call(self.name, 'missing_api_key', f'query={query}')
            return ToolChunk(content=[TextBlock(
                text='searxng_search 未配置：请设置 BENCHMARK_SEARXNG_URL。')])
        url = SEARXNG_BASE_URL + '/search?' + urlencode({
            'q': query, 'format': 'json',
            'language': language or 'zh-CN', 'safesearch': 0,
        })
        try:
            payload = await asyncio.to_thread(_get_json, url, SEARXNG_TIMEOUT)
        except Exception as exc:
            record_tool_call(self.name, 'error',
                             f'query={query}; error={type(exc).__name__}: {exc}')
            raise RuntimeError(f'searxng_search 请求失败：{type(exc).__name__}') from exc
        items = searxng_items(payload if isinstance(payload, dict) else {}, limit)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if not items:
            record_tool_call(self.name, 'empty', f'query={query}; elapsed_ms={elapsed_ms}')
            return ToolChunk(content=[TextBlock(
                text=f'searxng_search 未找到结果：{query}（{elapsed_ms}ms）')])
        if not has_relevant_hit(items, query):
            # 非空但不相关 = 上游引擎降级；按空结果处理，让节点轮转下一跳联网源。
            record_tool_call(
                self.name, 'irrelevant',
                f'query={query}; count={len(items)}; elapsed_ms={elapsed_ms}')
            return ToolChunk(content=[TextBlock(
                text=f'searxng_search 未找到与「{query}」相关的结果'
                     f'（上游引擎限流/验证码，返回 {len(items)} 条无关页面）')])
        record_tool_call(
            self.name, 'success',
            f'query={query}; count={len(items)}; elapsed_ms={elapsed_ms}')
        return ToolChunk(content=[TextBlock(
            text=format_searxng_text(items, query))])


class WebReaderTool(TraceableReadOnlyTool):
    """内网 web-reader 精读：URL → 正文 Markdown（保留原链接与抓取时间）。

    仅当 BENCHMARK_WEB_READER_URL 显式设置时挂载；该服务文档标注仅内网，
    本机不可达时按未启用处理，不尝试任何绕过。
    """

    name = 'web_reader'
    description = (
        '内网 web-reader：把公开网页 URL 转成正文 Markdown，保留原始链接与抓取时间。'
        '用于对搜索摘要做原文精读；未配置时不可用。'
    )
    input_schema = {
        'type': 'object',
        'properties': {
            'url': {'type': 'string', 'description': '要精读的 http/https URL。'},
            'max_chars': {
                'type': 'integer',
                'description': '最多返回字符数，默认 12000。',
                'default': 12000,
            },
        },
        'required': ['url'],
    }

    async def call(self, url: str, max_chars: int = 12000) -> ToolChunk:
        started = time.monotonic()
        if not WEB_READER_URL:
            record_tool_call(self.name, 'missing_api_key', f'url={url}')
            return ToolChunk(content=[TextBlock(
                text='web_reader 未配置：请设置 BENCHMARK_WEB_READER_URL（仅内网可用）。')])
        endpoint = WEB_READER_URL + '/read'
        try:
            payload = await asyncio.to_thread(
                _post, endpoint, {'url': url, 'max_chars': int(max_chars or 12000)},
                None, WEB_READER_TIMEOUT)
        except Exception as exc:
            record_tool_call(self.name, 'error',
                             f'url={url}; error={type(exc).__name__}: {exc}')
            raise RuntimeError(f'web_reader 请求失败：{type(exc).__name__}') from exc
        markdown = ''
        if isinstance(payload, dict):
            markdown = str(payload.get('markdown') or payload.get('content') or '')
        markdown = markdown.strip()
        if not markdown:
            record_tool_call(self.name, 'empty', f'url={url}')
            return ToolChunk(content=[TextBlock(
                text=f'web_reader 未取得正文：{url}')])
        fetched_at = _now()
        record_tool_call(
            self.name, 'success',
            f'url={url}; chars={len(markdown)}; '
            f'elapsed_ms={int((time.monotonic() - started) * 1000)}')
        return ToolChunk(content=[TextBlock(
            text=f'URL: {url}\n抓取时间: {fetched_at}\n\n{markdown}')])


def build_benchmark_web_tools(
    evidence_trace_path: str | None = None,
) -> list[TraceableReadOnlyTool]:
    """按配置返回 benchmark 联网工具；web_reader 未配置时不装配。"""
    tools: list[TraceableReadOnlyTool] = [
        SearxngSearchTool(evidence_trace_path=evidence_trace_path)]
    if WEB_READER_URL:
        tools.append(WebReaderTool(evidence_trace_path=evidence_trace_path))
    # 统一检索/抓取：SearXNG → Tavily → Firecrawl → DeepSeek → AgentReach 自动降级。
    # 2026-12-06 起从 capability_registry 取工具，本模块不再硬编码统一层类名。
    from tools.capability_registry import build_tools

    tools.extend(build_tools("web_search", evidence_trace_path=evidence_trace_path))
    return tools
