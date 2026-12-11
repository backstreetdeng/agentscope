"""统一搜索/抓取层：多引擎可切换、健康检查、熔断、降级与调用审计。

设计口径（2026-12-05）：
- 所有 provider 使用同一调用签名：``search(query, count, timeout)`` 与
  ``fetch(url, timeout)``，返回统一的 ``ProviderResult``；
- 每个 provider 独立维护连续失败计数与熔断冷却，熔断中的引擎直接跳过；
- 首次调用前做健康检查（结果缓存，默认 300s），不可用的引擎不参与本轮；
- SearXNG 返回 CAPTCHA、403/429 或空结果时，记录 captcha 标记并立即切下一引擎，
  不在同一引擎上反复重试；
- 每次检索落一条 JSONL 记录：最终引擎、query、总耗时、结果数、是否 CAPTCHA、
  是否降级、每个引擎的尝试明细、是否计费。

环境变量：
- ``SEARCH_ENGINE_ORDER``  默认 agent_reach,tavily,searxng,firecrawl,deepseek
- ``SEARCH_FETCH_ORDER``   默认 firecrawl,deepseek,agent_reach
- ``BENCHMARK_SEARXNG_URL`` / ``BENCHMARK_SEARXNG_TIMEOUT``
- ``TAVILY_API_KEY`` / ``TAVILY_SELFHOST_URL``
- ``FIRECRAWL_BASE_URL``
- ``DEEPSEEK_SEARCH_URL`` / ``DEEPSEEK_SEARCH_TOKEN``
- ``SEARCH_HEALTH_TTL`` / ``SEARCH_BREAKER_THRESHOLD`` / ``SEARCH_BREAKER_COOLDOWN``
- ``SEARCH_RECORD_PATH``   默认 logs/search_layer_calls.jsonl

本模块只使用标准库；AgentScope 工具封装在文件后半部分。
"""
from __future__ import annotations

import asyncio
import contextvars
import copy
import hashlib
import json
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _load_project_env(path: Path | None = None) -> None:
    """补齐项目 .env 中尚未注入的环境变量（不覆盖外部显式设置，不打印值）。"""
    env_file = path or (PROJECT_ROOT / '.env')
    if not env_file.is_file():
        return
    try:
        lines = env_file.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        key = key.strip()
        if key and key not in os.environ:
            os.environ[key] = value.strip().strip('"').strip("'")


_load_project_env()
CAPTCHA_MARKERS = (
    'captcha', '验证码', '人机验证', 'unusual traffic', 'not a robot',
    'cf-challenge', 'challenge-platform', 'are you a robot', '访问验证',
)
# SearXNG 查询里的通用词：不参与“结果是否相关”的判断，只认车型/品牌这类特征词。
_GENERIC_QUERY_TOKENS = {
    '款', '续航', '电池', '快充', '充电', '功率', '时间', '能耗', '电耗', '电机',
    '扭矩', '官方', '参数', '实测', '评测', '多少', '什么', '是否', '支持',
    '平台', '高压', '版', '和', '与', '的', '是',
}


# ---------------------------------------------------------------------------
# 基础结构
# ---------------------------------------------------------------------------
@dataclass
class ProviderResult:
    engine: str
    ok: bool
    status: str  # ok | empty | captcha | error | timeout | unavailable | unsupported
    results: list[dict[str, Any]] = field(default_factory=list)
    content: str = ''
    title: str = ''
    elapsed_ms: int = 0
    billed: bool = False
    cost_usd: float = 0.0
    error: str = ''
    note: str = ''


@dataclass
class SearchResponse:
    ok: bool
    operation: str
    query: str
    engine: str = ''
    results: list[dict[str, Any]] = field(default_factory=list)
    content: str = ''
    title: str = ''
    elapsed_ms: int = 0
    captcha: bool = False
    degraded: bool = False
    billed: bool = False
    cache_hit: bool = False
    cost_usd: float = 0.0
    error: str = ''
    attempts: list[dict[str, Any]] = field(default_factory=list)


class SearchProvider:
    name = ''
    supports_search = True
    supports_fetch = False
    health_timeout = 3.0

    def health(self, timeout: float = 3.0) -> tuple[bool, str]:
        return True, 'no health check'

    def search(self, query: str, count: int, timeout: float) -> ProviderResult:
        return ProviderResult(self.name, False, 'unsupported', error='search 未实现')

    def fetch(self, url: str, timeout: float, max_chars: int = 15000) -> ProviderResult:
        return ProviderResult(self.name, False, 'unsupported', error='fetch 未实现')


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------
def _env(name: str, default: str = '') -> str:
    return str(os.getenv(name, default) or '').strip()


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _record_path() -> Path:
    raw = _env('SEARCH_RECORD_PATH')
    path = Path(raw) if raw else PROJECT_ROOT / 'logs' / 'search_layer_calls.jsonl'
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _append_record(record: dict[str, Any]) -> None:
    try:
        with _record_path().open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + '\n')
    except OSError:
        # 审计落盘失败不应阻断检索本身。
        pass


_RECENT_RECORDS: list[dict[str, Any]] = []


def recent_calls(limit: int = 20) -> list[dict[str, Any]]:
    return _RECENT_RECORDS[-max(1, int(limit)):]


def billing_summary() -> dict[str, Any]:
    """按操作（search / fetch）分开累计成功计费次数与估算成本。

    DeepSeek Search 与 Fetch 都是「成功且返回内容」才计费，各 5 元/1000 次，
    两者独立计价。这里只统计 ``ok && billed`` 的记录，空结果/失败/超时不计入。
    """
    search_price = _env_float('DEEPSEEK_SEARCH_PRICE_PER_1K', 5.0)
    fetch_price = _env_float('DEEPSEEK_FETCH_PRICE_PER_1K', 5.0)
    totals: dict[str, dict[str, Any]] = {}
    path = _record_path()
    records: list[dict[str, Any]] = []
    if path.is_file():
        try:
            for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
                try:
                    records.append(json.loads(line))
                except ValueError:
                    continue
        except OSError:
            records = []
    if not records:
        records = list(_RECENT_RECORDS)
    for record in records:
        engine = str(record.get('engine') or '')
        operation = str(record.get('operation') or '')
        if not engine:
            continue
        bucket = totals.setdefault(engine, {
            'search_billed': 0, 'fetch_billed': 0, 'cache_hits': 0,
            'search_cost_cny': 0.0, 'fetch_cost_cny': 0.0, 'reported_cost_usd': 0.0,
        })
        bucket['reported_cost_usd'] = round(
            float(bucket.get('reported_cost_usd') or 0.0) + float(record.get('cost_usd') or 0.0), 6)
        if record.get('cache_hit') and record.get('ok'):
            # 缓存命中单独计数，不混入成功计费请求数。
            bucket['cache_hits'] += 1
            continue
        if not record.get('ok') or not record.get('billed'):
            continue
        if operation == 'search':
            bucket['search_billed'] += 1
        elif operation == 'fetch':
            bucket['fetch_billed'] += 1
    for engine, bucket in totals.items():
        if engine == 'deepseek':
            bucket['search_cost_cny'] = round(bucket['search_billed'] * search_price / 1000, 4)
            bucket['fetch_cost_cny'] = round(bucket['fetch_billed'] * fetch_price / 1000, 4)
            bucket['total_cost_cny'] = round(
                bucket['search_cost_cny'] + bucket['fetch_cost_cny'], 4)
    total_cache_hits = sum(bucket.get('cache_hits', 0) for bucket in totals.values())
    return {
        'price_per_1k': {'search_cny': search_price, 'fetch_cny': fetch_price},
        'cache_hits': total_cache_hits,
        'by_engine': totals,
        'deepseek': totals.get('deepseek', {
            'search_billed': 0, 'fetch_billed': 0, 'cache_hits': 0,
            'search_cost_cny': 0.0, 'fetch_cost_cny': 0.0, 'total_cost_cny': 0.0,
        }),
        'budget': budget_snapshot(),
    }


# ---------------------------------------------------------------------------
# 任务级硬额度：DeepSeek Search 与 EveryInfra 各 30 次，互相独立
# ---------------------------------------------------------------------------
BUDGET_LIMITS: dict[str, tuple[str, int]] = {
    'deepseek': ('DEEPSEEK_SEARCH_MAX_PER_TASK', 30),
    'everyinfra': ('EVERYINFRA_MAX_PER_TASK', 30),
}
_TASK_CONTEXT: contextvars.ContextVar[str] = contextvars.ContextVar('search_task_id', default='')
_BUDGET_LOCK = threading.RLock()


def set_search_task_id(task_id: str) -> None:
    """由 harness 在正式任务开始时调用，把两个付费引擎的额度归到该任务。"""
    _TASK_CONTEXT.set(str(task_id or '').strip())


def get_search_task_id() -> str:
    task_id = _TASK_CONTEXT.get() or _env('SEARCH_TASK_ID')
    return task_id or f"adhoc-{datetime.now().strftime('%Y%m%d')}"


def _budget_limit(engine: str) -> int | None:
    spec = BUDGET_LIMITS.get(engine)
    if not spec:
        return None
    env_name, default = spec
    return max(0, _env_int(env_name, default))


def _budget_ledger_path(task_id: str) -> Path:
    safe = re.sub(r'[^A-Za-z0-9_.-]+', '_', task_id)[:120] or 'adhoc'
    path = PROJECT_ROOT / 'runtime' / 'search-layer' / 'budgets' / f'{safe}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _load_budget_ledger(task_id: str) -> dict[str, Any]:
    path = _budget_ledger_path(task_id)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(data, dict):
            data.setdefault('engines', {})
            return data
    except (OSError, ValueError):
        pass
    return {'task_id': task_id, 'engines': {}}


def _save_budget_ledger(task_id: str, ledger: dict[str, Any]) -> None:
    ledger['task_id'] = task_id
    ledger['updated_at'] = _now_iso()
    path = _budget_ledger_path(task_id)
    temp = path.with_suffix('.tmp')
    try:
        temp.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding='utf-8')
        temp.replace(path)
    except OSError:
        pass


def _budget_engine_entry(ledger: dict[str, Any], engine: str) -> dict[str, Any]:
    engines = ledger.setdefault('engines', {})
    entry = engines.setdefault(engine, {'calls': 0, 'hits': 0})
    entry['limit'] = _budget_limit(engine)
    return entry


def reserve_budget(engine: str, task_id: str | None = None) -> dict[str, Any]:
    """调用前预占 1 次额度；返回 allowed / calls / hits / limit / hit_rate。"""
    limit = _budget_limit(engine)
    if limit is None:
        return {'allowed': True, 'calls': 0, 'hits': 0, 'limit': None, 'hit_rate': 0.0}
    task = task_id or get_search_task_id()
    with _BUDGET_LOCK:
        ledger = _load_budget_ledger(task)
        entry = _budget_engine_entry(ledger, engine)
        calls = int(entry.get('calls') or 0)
        hits = int(entry.get('hits') or 0)
        if calls >= limit:
            return {'allowed': False, 'calls': calls, 'hits': hits, 'limit': limit,
                    'hit_rate': round(hits / calls, 4) if calls else 0.0}
        entry['calls'] = calls + 1
        _save_budget_ledger(task, ledger)
        return {'allowed': True, 'calls': calls + 1, 'hits': hits, 'limit': limit,
                'hit_rate': round(hits / (calls + 1), 4) if calls + 1 else 0.0}


def record_budget_hit(engine: str, hit: bool, task_id: str | None = None) -> None:
    if engine not in BUDGET_LIMITS:
        return
    task = task_id or get_search_task_id()
    with _BUDGET_LOCK:
        ledger = _load_budget_ledger(task)
        entry = _budget_engine_entry(ledger, engine)
        if hit:
            entry['hits'] = int(entry.get('hits') or 0) + 1
        _save_budget_ledger(task, ledger)


def budget_snapshot(task_id: str | None = None) -> dict[str, Any]:
    task = task_id or get_search_task_id()
    with _BUDGET_LOCK:
        ledger = _load_budget_ledger(task)
    snapshot: dict[str, Any] = {'task_id': task, 'updated_at': ledger.get('updated_at'), 'engines': {}}
    for engine, (_, default) in BUDGET_LIMITS.items():
        entry = _budget_engine_entry(ledger, engine)
        calls = int(entry.get('calls') or 0)
        hits = int(entry.get('hits') or 0)
        limit = _budget_limit(engine)
        snapshot['engines'][engine] = {
            'calls': calls, 'hits': hits, 'limit': limit, 'remaining': max(0, (limit or 0) - calls),
            'hit_rate': round(hits / calls, 4) if calls else 0.0,
        }
    return snapshot


def format_budget(snapshot: dict[str, Any] | None = None) -> str:
    snapshot = snapshot or budget_snapshot()
    parts = []
    for engine, info in snapshot.get('engines', {}).items():
        parts.append(f"{engine} {info['calls']}/{info['limit']} 次，命中 {info['hits']}"
                     f"（{info['hit_rate'] * 100:.0f}%）")
    return f"任务 {snapshot.get('task_id')} | " + '；'.join(parts)


def _http_json(
    url: str,
    *,
    method: str = 'GET',
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> tuple[int, dict[str, Any], str]:
    data = None
    request_headers = {'Accept': 'application/json', 'User-Agent': 'HelloAgentSearchLayer/1.0'}
    request_headers.update(headers or {})
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        request_headers['Content-Type'] = 'application/json'
    request = Request(url, data=data, headers=request_headers, method=method)
    with urlopen(request, timeout=timeout) as response:
        raw = response.read(4 * 1024 * 1024)
        text = raw.decode('utf-8', errors='replace')
        try:
            body = json.loads(text)
        except ValueError:
            body = {'_raw': text}
        return int(getattr(response, 'status', 200)), body, text


def _looks_captcha(text: str) -> bool:
    lowered = str(text or '').lower()
    return any(marker in lowered for marker in CAPTCHA_MARKERS)


def _relevant(items: list[dict[str, Any]], query: str) -> bool:
    tokens = [token for token in str(query or '').split()
              if len(token) >= 2 and token not in _GENERIC_QUERY_TOKENS]
    if not tokens:
        return True
    for item in items:
        blob = f"{item.get('title') or ''} {item.get('snippet') or item.get('summary') or ''}"
        if any(token in blob for token in tokens):
            return True
    return False


def _normalize_items(rows: Any, engine: str, limit: int) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        url = str(row.get('url') or '').strip()
        if not url.startswith(('http://', 'https://')):
            continue
        items.append({
            'title': str(row.get('title') or url).strip()[:300],
            'url': url,
            'snippet': str(row.get('snippet') or row.get('content') or row.get('summary') or '').strip()[:1200],
            'summary': str(row.get('summary') or row.get('content') or '').strip()[:2000],
            'published_at': str(row.get('date') or row.get('publishedDate') or row.get('published') or '')[:40],
            'engine': str(row.get('engine') or engine)[:60],
            'score': row.get('rerank_score') or row.get('score'),
            'authority': row.get('authority'),
        })
    return items[:max(1, int(limit))]


# ---------------------------------------------------------------------------
# Provider 实现
# ---------------------------------------------------------------------------
class SearxngProvider(SearchProvider):
    name = 'searxng'
    supports_search = True
    health_timeout = 5.0

    @property
    def base_url(self) -> str:
        return (_env('BENCHMARK_SEARXNG_URL') or _env('SEARXNG_URL')
                or 'http://82.157.138.187:8080').rstrip('/')

    def health(self, timeout: float = 3.0) -> tuple[bool, str]:
        base = self.base_url
        if not base:
            return False, 'BENCHMARK_SEARXNG_URL 未配置'
        try:
            status, body, _ = _http_json(
                base + '/search?' + urlencode({'q': 'ping', 'format': 'json'}),
                timeout=max(2.0, timeout))
            if status == 200 and isinstance(body, dict):
                return True, f'HTTP {status}'
            return False, f'HTTP {status}'
        except Exception as exc:  # noqa: BLE001
            return False, f'{type(exc).__name__}: {exc}'

    def search(self, query: str, count: int, timeout: float) -> ProviderResult:
        started = time.monotonic()
        limit = max(1, min(int(count or 5), 20))
        url = self.base_url + '/search?' + urlencode({
            'q': query, 'format': 'json', 'language': 'zh-CN', 'safesearch': 0,
        })
        try:
            status, body, text = _http_json(url, timeout=timeout)
        except HTTPError as exc:
            detail = ''
            try:
                detail = exc.read(8192).decode('utf-8', errors='replace')
            except Exception:  # noqa: BLE001
                detail = ''
            elapsed = int((time.monotonic() - started) * 1000)
            captcha = exc.code in {403, 429} and _looks_captcha(detail)
            return ProviderResult(
                self.name, False, 'captcha' if captcha else 'error',
                elapsed_ms=elapsed, error=f'HTTP {exc.code}: {detail[:200]}')
        except (URLError, TimeoutError, OSError) as exc:
            elapsed = int((time.monotonic() - started) * 1000)
            return ProviderResult(self.name, False, 'timeout', elapsed_ms=elapsed,
                                  error=f'{type(exc).__name__}: {exc}')
        except Exception as exc:  # noqa: BLE001
            elapsed = int((time.monotonic() - started) * 1000)
            return ProviderResult(self.name, False, 'error', elapsed_ms=elapsed,
                                  error=f'{type(exc).__name__}: {exc}')

        rows = body.get('results') if isinstance(body, dict) else None
        items = _normalize_items(rows, self.name, limit)
        unresponsive = body.get('unresponsive_engines') if isinstance(body, dict) else None
        captcha = _looks_captcha(text) or any(
            'captcha' in str(entry).lower() for entry in (unresponsive or []))
        elapsed = int((time.monotonic() - started) * 1000)
        if not items:
            note = '无结果'
            if unresponsive:
                note += f'；上游异常={unresponsive[:3]}'
            return ProviderResult(self.name, False, 'captcha' if captcha else 'empty',
                                  elapsed_ms=elapsed, error=note)
        if not _relevant(items, query):
            return ProviderResult(self.name, False, 'empty', elapsed_ms=elapsed,
                                  error=f'返回 {len(items)} 条但与查询无关（上游限流/验证码）')
        return ProviderResult(self.name, True, 'ok', results=items, elapsed_ms=elapsed)


class TavilyProvider(SearchProvider):
    name = 'tavily'
    supports_search = True
    # 云端 TLS 握手偶发超时；健康检查给 20s，避免把可用引擎误判为下线。
    health_timeout = 20.0

    @property
    def base_url(self) -> str:
        return (_env('TAVILY_SELFHOST_URL') or 'https://api.tavily.com').rstrip('/')

    @property
    def api_key(self) -> str:
        return _env('TAVILY_API_KEY') or _env('TAVILY_SELFHOST_KEY')

    def health(self, timeout: float = 3.0) -> tuple[bool, str]:
        key = self.api_key
        selfhost = bool(_env('TAVILY_SELFHOST_URL'))
        if not key and not selfhost:
            return False, 'TAVILY_API_KEY 未配置'
        # 健康检查只验证可达性与鉴权，不发起付费检索：
        # 根路径通常返回 404/405，能拿到任何 <500 的 HTTP 响应即说明 TLS/网络可用。
        last_error = ''
        for attempt in range(2):
            try:
                status, _, _ = _http_json(self.base_url + '/', timeout=max(5.0, min(timeout, 10.0)))
                return True, f'HTTP {status}'
            except HTTPError as exc:
                if exc.code in {401, 403}:
                    return False, f'HTTP {exc.code} 鉴权失败'
                if exc.code < 500:
                    return True, f'HTTP {exc.code} 可达'
                last_error = f'HTTP {exc.code}'
            except Exception as exc:  # noqa: BLE001
                last_error = f'{type(exc).__name__}: {exc}'
            if attempt == 0:
                time.sleep(1.0)
        return False, last_error or 'Tavily 不可达'

    def search(self, query: str, count: int, timeout: float) -> ProviderResult:
        started = time.monotonic()
        limit = max(1, min(int(count or 5), 10))
        key = self.api_key
        selfhost = bool(_env('TAVILY_SELFHOST_URL'))
        if not key and not selfhost:
            return ProviderResult(self.name, False, 'unavailable', error='TAVILY_API_KEY 未配置')
        payload: dict[str, Any] = {
            'query': query, 'search_depth': 'basic', 'max_results': limit,
            'include_answer': True,
        }
        if key:
            payload['api_key'] = key
        headers: dict[str, str] = {}
        if selfhost and key:
            headers['Authorization'] = f'Bearer {key}'
        last_error = ''
        for attempt in range(2):
            try:
                _, body, text = _http_json(self.base_url + '/search', method='POST',
                                           payload=payload, headers=headers, timeout=timeout)
                rows = body.get('results') if isinstance(body, dict) else None
                items = _normalize_items(rows, self.name, limit)
                elapsed = int((time.monotonic() - started) * 1000)
                if items:
                    return ProviderResult(self.name, True, 'ok', results=items,
                                          elapsed_ms=elapsed, billed=True,
                                          note=str(body.get('answer') or '')[:200])
                return ProviderResult(self.name, False, 'empty', elapsed_ms=elapsed,
                                      error='Tavily 返回 0 条')
            except (HTTPError, URLError, TimeoutError, OSError) as exc:
                last_error = f'{type(exc).__name__}: {exc}'
                if attempt == 0:
                    time.sleep(1.2)
                    continue
            except Exception as exc:  # noqa: BLE001
                last_error = f'{type(exc).__name__}: {exc}'
                break
        elapsed = int((time.monotonic() - started) * 1000)
        return ProviderResult(self.name, False, 'error', elapsed_ms=elapsed, error=last_error)


class FirecrawlProvider(SearchProvider):
    name = 'firecrawl'
    # 2026-12-05 实测：146 自托管 /v2/search 返回 200 但 data 为空（未配搜索后端）。
    # 因此只把 fetch 标为支持；search 仍尝试一次并如实返回 empty。
    supports_search = True
    supports_fetch = True
    health_timeout = 5.0

    @property
    def base_url(self) -> str:
        return (_env('FIRECRAWL_BASE_URL') or 'http://192.168.3.146:3002').rstrip('/')

    def health(self, timeout: float = 3.0) -> tuple[bool, str]:
        try:
            status, body, _ = _http_json(self.base_url + '/', timeout=max(2.0, timeout))
            return status == 200, f'HTTP {status}'
        except Exception as exc:  # noqa: BLE001
            return False, f'{type(exc).__name__}: {exc}'

    def search(self, query: str, count: int, timeout: float) -> ProviderResult:
        started = time.monotonic()
        limit = max(1, min(int(count or 5), 10))
        try:
            _, body, _ = _http_json(
                self.base_url + '/v2/search', method='POST',
                payload={'query': query, 'limit': limit, 'sources': ['web']},
                timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            return ProviderResult(self.name, False, 'error',
                                  elapsed_ms=int((time.monotonic() - started) * 1000),
                                  error=f'{type(exc).__name__}: {exc}')
        data = body.get('data') if isinstance(body, dict) else None
        rows: Any = []
        if isinstance(data, list):
            rows = data
        elif isinstance(data, dict):
            rows = data.get('web') or data.get('results') or data.get('news') or []
        items = _normalize_items(rows, self.name, limit)
        elapsed = int((time.monotonic() - started) * 1000)
        if items:
            return ProviderResult(self.name, True, 'ok', results=items, elapsed_ms=elapsed)
        return ProviderResult(self.name, False, 'empty', elapsed_ms=elapsed,
                              error='自部署 Firecrawl 未配置搜索后端，/v2/search 返回空')

    def fetch(self, url: str, timeout: float, max_chars: int = 15000) -> ProviderResult:
        started = time.monotonic()
        limit = max(500, int(max_chars or 15000))
        try:
            _, body, _ = _http_json(
                self.base_url + '/v2/scrape', method='POST',
                payload={'url': url, 'formats': ['markdown'], 'onlyMainContent': True,
                         'timeout': 45000},
                timeout=max(timeout, 50.0))
        except Exception as exc:  # noqa: BLE001
            return ProviderResult(self.name, False, 'error',
                                  elapsed_ms=int((time.monotonic() - started) * 1000),
                                  error=f'{type(exc).__name__}: {exc}')
        if isinstance(body, dict) and body.get('success') is False:
            return ProviderResult(self.name, False, 'error',
                                  elapsed_ms=int((time.monotonic() - started) * 1000),
                                  error=str(body.get('error') or 'firecrawl scrape failed'))
        data = body.get('data') if isinstance(body, dict) else {}
        data = data if isinstance(data, dict) else {}
        markdown = str(data.get('markdown') or '')
        if len(markdown) > limit:
            markdown = markdown[:limit] + '\n...(内容过长已截断)'
        elapsed = int((time.monotonic() - started) * 1000)
        if not markdown.strip():
            return ProviderResult(self.name, False, 'empty', elapsed_ms=elapsed,
                                  error='firecrawl 返回空正文')
        metadata = data.get('metadata') or {}
        return ProviderResult(self.name, True, 'ok', content=markdown,
                              title=str(metadata.get('title') or ''), elapsed_ms=elapsed)


class DeepSeekSearchProvider(SearchProvider):
    name = 'deepseek'
    supports_search = True
    supports_fetch = True
    health_timeout = 5.0

    @property
    def base_url(self) -> str:
        return (_env('DEEPSEEK_SEARCH_URL') or 'http://127.0.0.1:8000').rstrip('/')

    @property
    def token(self) -> str:
        return _env('DEEPSEEK_SEARCH_TOKEN') or _env('INTERNAL_TOKEN')

    def _headers(self) -> dict[str, str]:
        return {'Authorization': f'Bearer {self.token}'} if self.token else {}

    def health(self, timeout: float = 3.0) -> tuple[bool, str]:
        try:
            status, body, _ = _http_json(self.base_url + '/health', timeout=max(2.0, timeout))
            ok = status == 200 and str(body.get('status', 'ok')).lower() in {'ok', 'healthy'}
            return ok, f'HTTP {status}'
        except Exception as exc:  # noqa: BLE001
            return False, f'{type(exc).__name__}: {exc}'

    def search(self, query: str, count: int, timeout: float) -> ProviderResult:
        started = time.monotonic()
        limit = max(1, min(int(count or 5), 20))
        try:
            _, body, _ = _http_json(
                self.base_url + '/search', method='POST',
                payload={'query': query, 'count': limit},
                headers=self._headers(), timeout=timeout)
        except HTTPError as exc:
            return ProviderResult(self.name, False, 'error',
                                  elapsed_ms=int((time.monotonic() - started) * 1000),
                                  error=f'HTTP {exc.code}')
        except Exception as exc:  # noqa: BLE001
            return ProviderResult(self.name, False, 'error',
                                  elapsed_ms=int((time.monotonic() - started) * 1000),
                                  error=f'{type(exc).__name__}: {exc}')
        rows = body.get('results') if isinstance(body, dict) else None
        items = _normalize_items(rows, self.name, limit)
        elapsed = int((time.monotonic() - started) * 1000)
        if items:
            return ProviderResult(self.name, True, 'ok', results=items, elapsed_ms=elapsed,
                                  billed=bool(body.get('billed')))
        return ProviderResult(self.name, False, 'empty', elapsed_ms=elapsed,
                              error='DeepSeek Search 返回 0 条', billed=False)

    def fetch(self, url: str, timeout: float, max_chars: int = 15000) -> ProviderResult:
        started = time.monotonic()
        try:
            _, body, _ = _http_json(
                self.base_url + '/fetch', method='POST', payload={'url': url},
                headers=self._headers(), timeout=timeout)
        except HTTPError as exc:
            return ProviderResult(self.name, False, 'error',
                                  elapsed_ms=int((time.monotonic() - started) * 1000),
                                  error=f'HTTP {exc.code}')
        except Exception as exc:  # noqa: BLE001
            return ProviderResult(self.name, False, 'error',
                                  elapsed_ms=int((time.monotonic() - started) * 1000),
                                  error=f'{type(exc).__name__}: {exc}')
        content = str(body.get('content') or '') if isinstance(body, dict) else ''
        limit = max(500, int(max_chars or 15000))
        if len(content) > limit:
            content = content[:limit] + '\n...(内容过长已截断)'
        elapsed = int((time.monotonic() - started) * 1000)
        if not content.strip():
            return ProviderResult(self.name, False, 'empty', elapsed_ms=elapsed,
                                  error='DeepSeek Fetch 返回空正文')
        return ProviderResult(self.name, True, 'ok', content=content,
                              title=str(body.get('title') or ''), elapsed_ms=elapsed,
                              billed=bool(body.get('billed')))


class AgentReachProvider(SearchProvider):
    name = 'agent_reach'
    supports_search = True
    supports_fetch = True

    def _mcporter(self) -> str | None:
        executable = shutil.which('mcporter')
        if executable:
            return executable
        local = PROJECT_ROOT / 'runtime' / 'tool-bin' / 'mcporter.cmd'
        return str(local) if local.is_file() else None

    def health(self, timeout: float = 3.0) -> tuple[bool, str]:
        executable = self._mcporter()
        if executable:
            return True, f'CLI 可用：{Path(executable).name}'
        return False, '未找到 mcporter，AgentReach/Exa 路由不可用'

    def search(self, query: str, count: int, timeout: float) -> ProviderResult:
        started = time.monotonic()
        try:
            from skills.agent_reach.adapter import search as agent_reach_search
        except Exception as exc:  # noqa: BLE001
            return ProviderResult(self.name, False, 'unavailable',
                                  error=f'适配器导入失败：{type(exc).__name__}: {exc}')
        result = agent_reach_search(query, max_results=max(1, min(int(count or 5), 8)),
                                    timeout_seconds=max(15, int(timeout)))
        elapsed = int((time.monotonic() - started) * 1000)
        if not result.ok:
            return ProviderResult(self.name, False, 'error', elapsed_ms=elapsed,
                                  error=result.error or 'AgentReach 未返回可用结果')
        items = [{
            'title': item.title, 'url': item.url, 'snippet': item.highlights,
            'summary': item.highlights, 'published_at': item.published,
            'engine': self.name, 'score': None, 'authority': None,
        } for item in result.items if item.url.startswith(('http://', 'https://'))]
        if not items:
            return ProviderResult(self.name, False, 'empty', elapsed_ms=elapsed,
                                  error='AgentReach 未解析出带 URL 的来源')
        return ProviderResult(self.name, True, 'ok', results=items, elapsed_ms=elapsed)

    def fetch(self, url: str, timeout: float, max_chars: int = 15000) -> ProviderResult:
        started = time.monotonic()
        try:
            from skills.agent_reach.adapter import fetch_pages
        except Exception as exc:  # noqa: BLE001
            return ProviderResult(self.name, False, 'unavailable',
                                  error=f'适配器导入失败：{type(exc).__name__}: {exc}')
        result = fetch_pages([url], max_characters=max(500, min(int(max_chars or 15000), 8000)),
                             timeout_seconds=max(15, int(timeout)))
        elapsed = int((time.monotonic() - started) * 1000)
        if not result.ok:
            return ProviderResult(self.name, False, 'error', elapsed_ms=elapsed,
                                  error=result.error or 'AgentReach fetch 失败')
        content = (result.raw_text or '').strip()
        if len(content) > max(500, int(max_chars or 15000)):
            content = content[:max(500, int(max_chars or 15000))] + '\n...(内容过长已截断)'
        if not content:
            return ProviderResult(self.name, False, 'empty', elapsed_ms=elapsed,
                                  error='AgentReach fetch 返回空正文')
        return ProviderResult(self.name, True, 'ok', content=content,
                              title=urlparse(url).netloc, elapsed_ms=elapsed)


# ---------------------------------------------------------------------------
# 社媒引擎：社媒 MCP（Qovia 主通道）与 EveryInfra 兜底
# ---------------------------------------------------------------------------
_SOCIAL_PLATFORM_MARKERS = (
    (('抖音', 'douyin'), 'douyin'),
    (('小红书', 'xiaohongshu', 'xhs', 'rednote'), 'xiaohongshu'),
    (('微博', 'weibo', 'wb'), 'weibo'),
)


def _parse_social_query(query: str) -> tuple[str, str]:
    """从查询词里识别平台；未指定时按抖音处理。"""
    text = ' '.join(str(query or '').split())
    lowered = text.lower()
    platform = 'douyin'
    for markers, name in _SOCIAL_PLATFORM_MARKERS:
        if any(marker in lowered for marker in markers):
            platform = name
            break
    keyword = text
    for markers, _ in _SOCIAL_PLATFORM_MARKERS:
        for marker in markers:
            keyword = re.sub(re.escape(marker), ' ', keyword, flags=re.IGNORECASE)
    keyword = ' '.join(keyword.split()) or text
    return platform, keyword


def _tcp_reachable(url: str, timeout: float = 3.0) -> tuple[bool, str]:
    try:
        parsed = urlparse(url)
        host = parsed.hostname or ''
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        if not host:
            return False, 'URL 缺少 host'
        with socket_create_connection((host, port), timeout=timeout):
            return True, f'{host}:{port} 可达'
    except Exception as exc:  # noqa: BLE001
        return False, f'{type(exc).__name__}: {exc}'


def socket_create_connection(address, timeout=3.0):
    import socket
    return socket.create_connection(address, timeout=timeout)


def _mcp_social_call(tool_suffix: str, kwargs: dict[str, Any], timeout: float) -> dict[str, Any]:
    """同步调用社媒 MCP（内部工具在 to_thread 中执行，可安全新建事件循环）。"""
    from integrations.market_mcp_plugins import market_mcp_plugin_catalog

    plugin = next(p for p in market_mcp_plugin_catalog({}) if p.plugin_id == 'social')
    token = plugin.resolve_token()
    if not token:
        raise RuntimeError(f'未配置 {plugin.token_env}')

    async def _call() -> dict[str, Any]:
        client = plugin.build_client(token)
        tools = await client.list_tools()
        tool = next((item for item in tools if str(item.name).endswith(tool_suffix)), None)
        if tool is None:
            raise RuntimeError(f'社媒 MCP 未暴露 {tool_suffix}')
        result = await tool(**kwargs)
        blocks = getattr(result, 'content', None)
        texts = []
        for block in blocks or []:
            text = block.get('text') if isinstance(block, dict) else getattr(block, 'text', None)
            if text:
                texts.append(str(text))
        raw = '\n'.join(texts).strip()
        if not raw:
            raise RuntimeError('社媒 MCP 返回空结果')
        return json.loads(raw)

    return asyncio.run(asyncio.wait_for(_call(), timeout=max(5.0, timeout)))


class SocialMCPProvider(SearchProvider):
    name = 'social_mcp'
    supports_search = True
    health_timeout = 5.0

    @property
    def url(self) -> str:
        return _env('MARKET_MCP_SOCIAL_URL') or 'http://127.0.0.1:8765/mcp'

    @property
    def token(self) -> str:
        return _env('MARKET_MCP_SOCIAL_API_TOKEN') or _env('MARKET_MCP_API_TOKEN')

    def health(self, timeout: float = 3.0) -> tuple[bool, str]:
        if not self.token:
            return False, 'MARKET_MCP_SOCIAL_API_TOKEN 未配置'
        ok, detail = _tcp_reachable(self.url, timeout=timeout)
        return ok, detail

    def search(self, query: str, count: int, timeout: float) -> ProviderResult:
        started = time.monotonic()
        platform, keyword = _parse_social_query(query)
        limit = max(1, min(int(count or 5), 20))
        try:
            data = _mcp_social_call(
                'search_social_posts',
                {'platform': platform, 'keyword': keyword, 'time_range': 'week',
                 'limit': limit, 'sort': 'relevance'},
                timeout=max(30.0, timeout))
        except Exception as exc:  # noqa: BLE001
            return ProviderResult(self.name, False, 'error',
                                  elapsed_ms=int((time.monotonic() - started) * 1000),
                                  error=f'{type(exc).__name__}: {exc}')
        elapsed = int((time.monotonic() - started) * 1000)
        if not data.get('ok', True):
            return ProviderResult(self.name, False, 'error', elapsed_ms=elapsed,
                                  error=str(data.get('error') or data.get('message') or '社媒 MCP 失败'))
        posts = data.get('posts') or []
        items = []
        for post in posts:
            if not isinstance(post, dict):
                continue
            url = str(post.get('url') or '')
            if not url.startswith(('http://', 'https://')):
                continue
            comment_count = post.get('comment_count')
            items.append({
                'title': str(post.get('title') or url)[:300],
                'url': url,
                'snippet': (f"作者：{post.get('author') or '-'}；"
                            f"评论：{comment_count if comment_count is not None else '-'}"),
                'summary': str(post.get('title') or ''),
                'published_at': str(post.get('posted_at') or '')[:40],
                'engine': self.name,
                'upstream_provider': str(post.get('provider') or ''),
                'score': None,
                'authority': None,
            })
        if not items:
            return ProviderResult(self.name, False, 'empty', elapsed_ms=elapsed,
                                  error='社媒 MCP 返回 0 条')
        cost = float(data.get('charged_usd') or 0.0)
        return ProviderResult(self.name, True, 'ok', results=items[:limit], elapsed_ms=elapsed,
                              billed=bool(data.get('charged_usd')), cost_usd=cost,
                              note=f"provider={items[0].get('upstream_provider') or '-'}")


class EveryInfraProvider(SearchProvider):
    """EveryInfra 万有引擎：仅作社媒兜底，不进入通用检索第一顺位。

    入口：``POST https://api.everyinfra.com/api/v1/social``
    鉴权：``Authorization: Bearer <EVERYINFRA_API_KEY>``
    请求：``platform`` + ``action=search`` + ``keyword``（失败/空结果不收费）。
    """
    name = 'everyinfra'
    supports_search = True
    health_timeout = 10.0

    @property
    def base_url(self) -> str:
        return _env('EVERYINFRA_BASE_URL') or 'https://api.everyinfra.com/api/v1/social'

    @property
    def api_key(self) -> str:
        return _env('EVERYINFRA_API_KEY')

    def health(self, timeout: float = 3.0) -> tuple[bool, str]:
        if not self.api_key:
            return False, 'EVERYINFRA_API_KEY 未配置（社媒 MCP 服务端已有 key，但未暴露给本进程）'
        ok, detail = _tcp_reachable(self.base_url, timeout=timeout)
        return ok, detail

    def search(self, query: str, count: int, timeout: float) -> ProviderResult:
        started = time.monotonic()
        if not self.api_key:
            return ProviderResult(self.name, False, 'unavailable',
                                  error='EVERYINFRA_API_KEY 未配置')
        platform, keyword = _parse_social_query(query)
        limit = max(1, min(int(count or 5), 10))
        # 官方通知：2026-12-07 起 `limit`/`time_range` 不再接受，必须放进 `params` 且
        # 只取一页（最多 10 条）；翻页用响应里的 `next_page_token` 回传 `params.page_token`。
        payload = {'platform': platform, 'action': 'search',
                   'params': {'keyword': keyword}}
        body: dict[str, Any] | None = None
        last_error = ''
        # 该域名经 Cloudflare，偶发 TLS `UNEXPECTED_EOF_WHILE_READING`（实测约半数失败、
        # 随后重试成功）；只对连接类错误重试 2 次，HTTP 错误不重试。
        for attempt in range(3):
            try:
                _, body, _ = _http_json(
                    self.base_url, method='POST', payload=payload,
                    headers={'Authorization': f'Bearer {self.api_key}'},
                    timeout=max(30.0, timeout))
                break
            except HTTPError as exc:
                return ProviderResult(self.name, False, 'error',
                                      elapsed_ms=int((time.monotonic() - started) * 1000),
                                      error=f'HTTP {exc.code}')
            except (URLError, OSError) as exc:
                last_error = f'{type(exc).__name__}: {exc}'
                if attempt < 2:
                    time.sleep(2.0 * (attempt + 1))
                    continue
                return ProviderResult(self.name, False, 'error',
                                      elapsed_ms=int((time.monotonic() - started) * 1000),
                                      error=last_error)
            except Exception as exc:  # noqa: BLE001
                return ProviderResult(self.name, False, 'error',
                                      elapsed_ms=int((time.monotonic() - started) * 1000),
                                      error=f'{type(exc).__name__}: {exc}')
        if not isinstance(body, dict):
            return ProviderResult(self.name, False, 'error',
                                  elapsed_ms=int((time.monotonic() - started) * 1000),
                                  error='返回不是 JSON 对象')
        # 实测返回结构：https://api.everyinfra.com/api/v1/social ->
        # {platform, action, results[], count, billing{charged_usd,credits}, quota{...}}
        rows: Any = body.get('results')
        if isinstance(rows, dict):
            rows = (rows.get('items') or rows.get('posts') or rows.get('list') or [])
        items = []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            url = str(row.get('url') or row.get('share_url') or row.get('note_url')
                      or row.get('aweme_url') or '')
            if not url.startswith(('http://', 'https://')):
                continue
            text = str(row.get('text') or row.get('desc') or row.get('content') or '')
            author = str(row.get('author_name') or row.get('author') or '')
            metrics = []
            for label, key in (('赞', 'like_count'), ('评', 'comment_count'),
                               ('藏', 'collect_count'), ('转', 'share_count')):
                value = row.get(key)
                if isinstance(value, int):
                    metrics.append(f'{label}{value}')
            snippet = '；'.join(part for part in ('作者：' + (author or '-'), ' '.join(metrics))
                               if part)
            items.append({
                'title': str(row.get('title') or text or url)[:300],
                'url': url,
                'snippet': snippet[:1200],
                'summary': text[:2000],
                'published_at': str(row.get('posted_at') or row.get('publish_time')
                                    or row.get('create_time') or '')[:40],
                'engine': self.name,
                'upstream_provider': 'everyinfra',
                'score': None,
                'authority': None,
            })
        elapsed = int((time.monotonic() - started) * 1000)
        billing = body.get('billing') if isinstance(body.get('billing'), dict) else {}
        quota = body.get('quota') if isinstance(body.get('quota'), dict) else {}
        cost = float(billing.get('charged_usd') or 0.0)
        remaining = (quota.get('remaining') or {}).get('amount')
        note = (f"platform={body.get('platform') or platform} "
                f"credits={billing.get('credits')} remaining_usd={remaining}")
        if not items:
            return ProviderResult(self.name, False, 'empty', elapsed_ms=elapsed,
                                  cost_usd=cost, note=note, error='EveryInfra 返回 0 条')
        return ProviderResult(self.name, True, 'ok', results=items[:limit], elapsed_ms=elapsed,
                              billed=bool(billing.get('charged')), cost_usd=cost, note=note)


# ---------------------------------------------------------------------------
# 路由、健康检查与熔断
# ---------------------------------------------------------------------------
def _build_providers() -> dict[str, SearchProvider]:
    providers: list[SearchProvider] = [
        SearxngProvider(), TavilyProvider(), FirecrawlProvider(),
        DeepSeekSearchProvider(), AgentReachProvider(),
        SocialMCPProvider(), EveryInfraProvider(),
    ]
    return {provider.name: provider for provider in providers}


def _order_from_env(name: str, default: str) -> list[str]:
    raw = _env(name, default)
    return [part.strip().lower() for part in raw.split(',') if part.strip()]


class SearchRouter:
    def __init__(self) -> None:
        self.providers = _build_providers()
        self.search_order = _order_from_env(
            'SEARCH_ENGINE_ORDER', 'agent_reach,tavily,searxng,firecrawl,deepseek')
        self.fetch_order = _order_from_env('SEARCH_FETCH_ORDER', 'firecrawl,deepseek,agent_reach')
        self.social_order = _order_from_env('SEARCH_SOCIAL_ORDER', 'social_mcp,everyinfra')
        self.health_ttl = max(30, _env_int('SEARCH_HEALTH_TTL', 300))
        self.search_timeout = max(5.0, _env_float('SEARCH_TIMEOUT', 30.0))
        self.cache_ttl = max(0, _env_int('SEARCH_CACHE_TTL', 1800))
        self.cache_max = max(16, _env_int('SEARCH_CACHE_MAX_ENTRIES', 256))
        # 真合并去重：成功引擎达到该数量后停止继续尝试（仍受健康/熔断/额度约束）。
        self.merge_engines = max(1, _env_int('SEARCH_MERGE_MAX_ENGINES', 2))
        self._cache: dict[str, tuple[float, SearchResponse]] = {}
        self.breaker_threshold = max(1, _env_int('SEARCH_BREAKER_THRESHOLD', 3))
        self.breaker_cooldown = max(10, _env_int('SEARCH_BREAKER_COOLDOWN', 120))
        self.health: dict[str, tuple[bool, str, float]] = {}
        self.breakers: dict[str, dict[str, Any]] = {}

    # -- 健康检查 --
    def ensure_health(self, force: bool = False) -> dict[str, dict[str, Any]]:
        now = time.monotonic()
        for name in set(self.search_order + self.fetch_order + self.social_order):
            provider = self.providers.get(name)
            if not provider:
                continue
            cached = self.health.get(name)
            if cached and not force and now - cached[2] < self.health_ttl:
                continue
            try:
                ok, detail = provider.health(timeout=getattr(provider, 'health_timeout', 3.0))
            except Exception as exc:  # noqa: BLE001
                ok, detail = False, f'{type(exc).__name__}: {exc}'
            self.health[name] = (bool(ok), detail, now)
        return self.status()

    def _healthy(self, name: str) -> tuple[bool, str]:
        cached = self.health.get(name)
        if not cached:
            return False, '未检查'
        return cached[0], cached[1]

    # -- 熔断 --
    def _breaker(self, name: str) -> dict[str, Any]:
        return self.breakers.setdefault(name, {'failures': 0, 'opened_at': 0.0, 'last': ''})

    def _breaker_open(self, name: str) -> bool:
        breaker = self._breaker(name)
        if breaker['failures'] < self.breaker_threshold:
            return False
        elapsed = time.monotonic() - float(breaker['opened_at'] or 0)
        if elapsed >= self.breaker_cooldown:
            breaker['failures'] = 0  # 半开：允许一次试探
            breaker['opened_at'] = 0.0
            return False
        return True

    def _note(self, name: str, ok: bool, status: str) -> None:
        breaker = self._breaker(name)
        breaker['last'] = status
        if ok:
            breaker['failures'] = 0
            breaker['opened_at'] = 0.0
        else:
            breaker['failures'] = int(breaker['failures']) + 1
            if breaker['failures'] >= self.breaker_threshold:
                breaker['opened_at'] = time.monotonic()

    def status(self) -> dict[str, dict[str, Any]]:
        snapshot: dict[str, dict[str, Any]] = {}
        for name, provider in self.providers.items():
            ok, detail, ts = self.health.get(name, (False, '未检查', 0.0))
            breaker = self._breaker(name)
            snapshot[name] = {
                'supports_search': provider.supports_search,
                'supports_fetch': provider.supports_fetch,
                'healthy': ok,
                'health_detail': detail,
                'health_checked_at': ts,
                'breaker_failures': breaker['failures'],
                'breaker_open': self._breaker_open(name),
                'last_status': breaker['last'],
            }
        return snapshot

    # -- 结果缓存 --
    def _cache_get(self, key: str) -> SearchResponse | None:
        if self.cache_ttl <= 0:
            return None
        entry = self._cache.get(key)
        if not entry:
            return None
        cached_at, response = entry
        if time.monotonic() - cached_at > self.cache_ttl:
            self._cache.pop(key, None)
            return None
        return copy.deepcopy(response)

    def _cache_put(self, key: str, response: SearchResponse) -> None:
        if self.cache_ttl <= 0 or not response.ok or not response.results:
            return
        if len(self._cache) >= self.cache_max:
            oldest = min(self._cache.items(), key=lambda item: item[1][0])[0]
            self._cache.pop(oldest, None)
        self._cache[key] = (time.monotonic(), copy.deepcopy(response))

    # -- 检索 --
    def _run_search(self, order: list[str], query: str, count: int, timeout: float,
                    cache_key: str, operation: str = 'search') -> SearchResponse:
        """多引擎真合并去重：逐个引擎尝试，成功结果并集按 URL 去重。

        与旧「首个成功即返回」的区别：首个引擎成功后仍继续尝试下一引擎（受
        ``merge_engines`` 上限、健康、熔断与任务额度约束），把多引擎结果合并后
        按 URL（无 URL 时按标题）去重，``attempts`` 保留每个引擎的真实回执。
        任一引擎失败不丢弃已合并结果；全部失败才返回 ok=False。
        """
        started = time.monotonic()
        self.ensure_health()
        attempts: list[dict[str, Any]] = []
        captcha_seen = False
        degraded = False
        merged: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        merged_engines: list[str] = []
        billed = False
        cost_usd = 0.0
        attempted_engines = 0
        success_count = 0
        for name in order:
            provider = self.providers.get(name)
            if not provider or not provider.supports_search:
                continue
            healthy, detail = self._healthy(name)
            if not healthy:
                attempts.append({'engine': name, 'status': 'skipped_unhealthy',
                                 'elapsed_ms': 0, 'count': 0, 'captcha': False,
                                 'billed': False, 'error': detail})
                degraded = True
                continue
            if self._breaker_open(name):
                attempts.append({'engine': name, 'status': 'skipped_circuit_open',
                                 'elapsed_ms': 0, 'count': 0, 'captcha': False,
                                 'billed': False, 'error': '熔断冷却中'})
                degraded = True
                continue
            budget: dict[str, Any] | None = None
            if name in BUDGET_LIMITS:
                budget = reserve_budget(name)
                if not budget['allowed']:
                    attempts.append({
                        'engine': name, 'status': 'skipped_budget', 'elapsed_ms': 0,
                        'count': 0, 'captcha': False, 'billed': False,
                        'error': f"任务额度已用尽 {budget['calls']}/{budget['limit']}",
                    })
                    degraded = True
                    continue
            attempted_engines += 1
            result = provider.search(query, count, timeout)
            if name in BUDGET_LIMITS:
                record_budget_hit(name, bool(result.ok and result.results))
            captcha_seen = captcha_seen or result.status == 'captcha'
            attempts.append({
                'engine': name, 'status': result.status, 'elapsed_ms': result.elapsed_ms,
                'count': len(result.results), 'captcha': result.status == 'captcha',
                'billed': result.billed, 'error': result.error[:300],
            })
            self._note(name, result.ok, result.status)
            if result.ok:
                success_count += 1
                merged_engines.append(name)
                billed = billed or bool(result.billed)
                cost_usd += float(result.cost_usd or 0.0)
                for item in result.results:
                    key = _result_key(item)
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    merged.append(item)
            else:
                degraded = True
            if success_count >= 1 and attempted_engines >= self.merge_engines:
                break

        elapsed = int((time.monotonic() - started) * 1000)
        if merged:
            response = SearchResponse(
                True, operation, query, engine='+'.join(merged_engines), results=merged,
                elapsed_ms=elapsed, captcha=captcha_seen, degraded=degraded,
                billed=billed, cost_usd=cost_usd, attempts=attempts)
            self._log(response)
            self._cache_put(cache_key, response)
            return response
        response = SearchResponse(
            False, operation, query, elapsed_ms=elapsed, captcha=captcha_seen,
            degraded=degraded, attempts=attempts,
            error='所有可用引擎均未返回结果')
        self._log(response)
        return response

    def search(self, query: str, count: int = 5, timeout: float | None = None) -> SearchResponse:
        query = ' '.join(str(query or '').split())
        timeout = float(timeout or self.search_timeout)
        if not query:
            return SearchResponse(False, 'search', query, error='查询词不能为空')
        cache_key = f'{query}|{max(1, int(count))}'
        cached = self._cache_get(cache_key)
        if cached is not None:
            cached.cache_hit = True
            cached.billed = False
            cached.elapsed_ms = 0
            cached.degraded = False
            self._log(cached)
            return cached
        return self._run_search(self.search_order, query, count, timeout, cache_key, 'search')

    def search_social(self, query: str, count: int = 5,
                      timeout: float | None = None) -> SearchResponse:
        """社媒专用链路：社媒 MCP（Qovia）优先，取不到再降 EveryInfra。"""
        query = ' '.join(str(query or '').split())
        timeout = float(timeout or self.search_timeout)
        if not query:
            return SearchResponse(False, 'social', query, error='查询词不能为空')
        cache_key = f'social|{query}|{max(1, int(count))}'
        cached = self._cache_get(cache_key)
        if cached is not None:
            cached.cache_hit = True
            cached.billed = False
            cached.elapsed_ms = 0
            cached.degraded = False
            self._log(cached)
            return cached
        return self._run_search(self.social_order, query, count, timeout, cache_key, 'social')

    # -- 抓取 --
    def fetch(self, url: str, max_chars: int = 15000, timeout: float = 60.0) -> SearchResponse:
        url = str(url or '').strip()
        started = time.monotonic()
        if not url.startswith(('http://', 'https://')):
            return SearchResponse(False, 'fetch', url, error='只支持 http/https URL')
        self.ensure_health()
        attempts: list[dict[str, Any]] = []
        failed_before = False
        for name in self.fetch_order:
            provider = self.providers.get(name)
            if not provider or not provider.supports_fetch:
                continue
            healthy, detail = self._healthy(name)
            if not healthy:
                attempts.append({'engine': name, 'status': 'skipped_unhealthy',
                                 'elapsed_ms': 0, 'count': 0, 'captcha': False,
                                 'billed': False, 'error': detail})
                failed_before = True
                continue
            if self._breaker_open(name):
                attempts.append({'engine': name, 'status': 'skipped_circuit_open',
                                 'elapsed_ms': 0, 'count': 0, 'captcha': False,
                                 'billed': False, 'error': '熔断冷却中'})
                failed_before = True
                continue
            result = provider.fetch(url, timeout, max_chars)
            attempts.append({
                'engine': name, 'status': result.status, 'elapsed_ms': result.elapsed_ms,
                'count': 1 if result.content else 0, 'captcha': False,
                'billed': result.billed, 'error': result.error[:300],
            })
            self._note(name, result.ok, result.status)
            if result.ok:
                elapsed = int((time.monotonic() - started) * 1000)
                response = SearchResponse(
                    True, 'fetch', url, engine=name, content=result.content,
                    title=result.title, elapsed_ms=elapsed, degraded=failed_before,
                    billed=result.billed, cost_usd=result.cost_usd, attempts=attempts)
                self._log(response)
                return response
            failed_before = True
        elapsed = int((time.monotonic() - started) * 1000)
        response = SearchResponse(False, 'fetch', url, elapsed_ms=elapsed,
                                  degraded=failed_before, attempts=attempts,
                                  error='所有可用抓取引擎均未返回正文')
        self._log(response)
        return response

    def _log(self, response: SearchResponse) -> None:
        record = {
            'ts': _now_iso(),
            'operation': response.operation,
            'query': response.query,
            'engine': response.engine,
            'elapsed_ms': response.elapsed_ms,
            'result_count': (len(response.results) if response.operation in {'search', 'social'}
                             else (1 if response.content else 0)),
            'captcha': response.captcha,
            'degraded': response.degraded,
            'billed': response.billed,
            'cache_hit': response.cache_hit,
            'cost_usd': response.cost_usd,
            'task_id': get_search_task_id(),
            'budget': budget_snapshot(),
            'ok': response.ok,
            'error': response.error[:300],
            'attempts': response.attempts,
        }
        _RECENT_RECORDS.append(record)
        if len(_RECENT_RECORDS) > 200:
            del _RECENT_RECORDS[:len(_RECENT_RECORDS) - 200]
        _append_record(record)


_ROUTER: SearchRouter | None = None


def get_router() -> SearchRouter:
    global _ROUTER
    if _ROUTER is None:
        _ROUTER = SearchRouter()
    return _ROUTER


def reset_router() -> None:
    """测试或配置变更后重建路由（会重新做健康检查）。"""
    global _ROUTER
    _ROUTER = None


# ---------------------------------------------------------------------------
# 输出格式与 AgentScope 工具
# ---------------------------------------------------------------------------
def _result_key(item: dict[str, Any]) -> str:
    """合并去重键：优先规范化 URL，无 URL 时退回标题。"""
    url = str(item.get('url') or '').strip().lower()
    if url:
        return url.rstrip('/')
    return 'title:' + str(item.get('title') or '').strip().lower()


def _receipt_ids(items: list[dict[str, Any]], query: str) -> list[str]:
    digest = hashlib.sha1(f'unified_search|{query}'.encode('utf-8')).hexdigest()[:8].upper()
    return [f'RCPT-RET-{digest}-{index:02d}' for index in range(1, len(items) + 1)]


def _format_attempts(attempts: list[dict[str, Any]]) -> str:
    parts = []
    for item in attempts:
        parts.append(f"{item['engine']}({item['status']} {item.get('elapsed_ms', 0)}ms)")
    return ' → '.join(parts)


def format_search_text(response: SearchResponse, query: str) -> str:
    label = '【社媒检索】' if response.operation == 'social' else '【统一检索】'
    budget_line = f"任务额度：{format_budget()}"
    if not response.ok:
        return (
            f"{label}未取得结果：{query}\n"
            f"尝试链：{_format_attempts(response.attempts)}\n"
            f"captcha={response.captcha} degraded={response.degraded}\n"
            f"{budget_line}"
        )
    header = (
        f"{label}engine={response.engine} | 结果 {len(response.results)} 条 | "
        f"{response.elapsed_ms}ms | 降级={'是' if response.degraded else '否'} | "
        f"CAPTCHA={'是' if response.captcha else '否'} | 计费={'是' if response.billed else '否'} | "
        f"缓存命中={'是' if response.cache_hit else '否'}"
    )
    blocks = [header, budget_line]
    for index, item in enumerate(response.results, 1):
        line = f"{index}. {item['title']}\nURL: {item['url']}\n摘要: {item['snippet']}"
        if item.get('published_at'):
            line += f"\n发布时间: {item['published_at']}"
        blocks.append(line)
    receipts = _receipt_ids(response.results, query)
    if receipts:
        blocks.append('【可引用回执】\n' + '\n'.join(
            f"- {receipt} | {str(response.results[i]['title'])[:80]} | {response.results[i]['url']}"
            for i, receipt in enumerate(receipts)))
    blocks.append(f"尝试链：{_format_attempts(response.attempts)}")
    return '\n\n'.join(blocks)


def format_fetch_text(response: SearchResponse, url: str) -> str:
    if not response.ok:
        return (
            f"统一抓取未取得正文：{url}\n"
            f"尝试链：{_format_attempts(response.attempts)}"
        )
    header = f"URL: {url}\n引擎: {response.engine}\n耗时: {response.elapsed_ms}ms"
    if response.title:
        header += f"\n标题: {response.title}"
    return f"{header}\n\n{response.content}"


def _tool_classes():
    # 延迟导入，避免与 tools.custom_tools 在模块导入期形成环。
    from agentscope.message import TextBlock
    from agentscope.tool import ToolChunk
    from tools.custom_tools import TraceableReadOnlyTool, record_tool_call

    class UnifiedSearchTool(TraceableReadOnlyTool):
        name = 'unified_search'
        description = (
            '统一联网检索入口：固定按 AgentReach → Tavily → SearXNG → Firecrawl → DeepSeek '
            '顺序降级；SearXNG 返回 CAPTCHA/空结果时立即切下一引擎，不在同一引擎重试；'
            '内置健康检查、熔断和任务级额度。DeepSeek 最后一道且每任务最多 30 次。'
            '返回会标明实际引擎、是否降级、是否遇 CAPTCHA。'
        )
        input_schema = {
            'type': 'object',
            'properties': {
                'query': {'type': 'string', 'description': '搜索关键词或问题。'},
                'max_results': {'type': 'integer', 'description': '返回结果数量，默认 5，最大 20。',
                                'default': 5},
            },
            'required': ['query'],
        }

        async def call(self, query: str, max_results: int = 5) -> ToolChunk:
            started = time.monotonic()
            try:
                response = await asyncio.to_thread(
                    get_router().search, query, max(1, min(int(max_results or 5), 20)))
                text = format_search_text(response, query)
                status = 'success' if response.ok else 'empty'
                record_tool_call(
                    self.name, status,
                    f"engine={response.engine or '-'}; query={query}; "
                    f"count={len(response.results)}; captcha={response.captcha}; "
                    f"degraded={response.degraded}",
                    duration_ms=int((time.monotonic() - started) * 1000))
                return ToolChunk(content=[TextBlock(text=text)])
            except Exception as exc:  # noqa: BLE001
                record_tool_call(self.name, 'error',
                                 f'query={query}; error={type(exc).__name__}: {exc}',
                                 duration_ms=int((time.monotonic() - started) * 1000))
                return ToolChunk(content=[TextBlock(
                    text=f'unified_search 失败：{type(exc).__name__}: {exc}')])

    class UnifiedFetchTool(TraceableReadOnlyTool):
        name = 'unified_fetch'
        description = (
            '统一网页抓取入口：按 Firecrawl → DeepSeek → AgentReach 自动降级，'
            '返回 Markdown 正文并标明实际引擎。适合对检索结果做原文精读。'
        )
        input_schema = {
            'type': 'object',
            'properties': {
                'url': {'type': 'string', 'description': '要抓取的 http/https URL。'},
                'max_chars': {'type': 'integer', 'description': '最多返回字符数，默认 12000。',
                              'default': 12000},
            },
            'required': ['url'],
        }

        async def call(self, url: str, max_chars: int = 12000) -> ToolChunk:
            started = time.monotonic()
            try:
                response = await asyncio.to_thread(
                    get_router().fetch, url, max(500, min(int(max_chars or 12000), 15000)))
                text = format_fetch_text(response, url)
                status = 'success' if response.ok else 'empty'
                record_tool_call(
                    self.name, status,
                    f"engine={response.engine or '-'}; url={url}; chars={len(response.content)}",
                    duration_ms=int((time.monotonic() - started) * 1000))
                return ToolChunk(content=[TextBlock(text=text)])
            except Exception as exc:  # noqa: BLE001
                record_tool_call(self.name, 'error',
                                 f'url={url}; error={type(exc).__name__}: {exc}',
                                 duration_ms=int((time.monotonic() - started) * 1000))
                return ToolChunk(content=[TextBlock(
                    text=f'unified_fetch 失败：{type(exc).__name__}: {exc}')])

    class SocialSearchTool(TraceableReadOnlyTool):
        name = 'social_search'
        description = (
            '社媒专用检索入口（抖音/小红书/微博）：先走社媒 MCP（Qovia 主通道），'
            '取不到再降 EveryInfra；EveryInfra 每任务最多 30 次。'
            '通用网页检索请用 unified_search，不要用本工具。'
        )
        input_schema = {
            'type': 'object',
            'properties': {
                'query': {'type': 'string', 'description': '社媒检索词，可带“抖音/小红书/微博”指定平台。'},
                'max_results': {'type': 'integer', 'description': '返回作品数，默认 5，最大 20。',
                                'default': 5},
            },
            'required': ['query'],
        }

        async def call(self, query: str, max_results: int = 5) -> ToolChunk:
            started = time.monotonic()
            try:
                response = await asyncio.to_thread(
                    get_router().search_social, query, max(1, min(int(max_results or 5), 20)))
                text = format_search_text(response, query)
                status = 'success' if response.ok else 'empty'
                record_tool_call(
                    self.name, status,
                    f"engine={response.engine or '-'}; query={query}; "
                    f"count={len(response.results)}; degraded={response.degraded}",
                    duration_ms=int((time.monotonic() - started) * 1000))
                return ToolChunk(content=[TextBlock(text=text)])
            except Exception as exc:  # noqa: BLE001
                record_tool_call(self.name, 'error',
                                 f'query={query}; error={type(exc).__name__}: {exc}',
                                 duration_ms=int((time.monotonic() - started) * 1000))
                return ToolChunk(content=[TextBlock(
                    text=f'social_search 失败：{type(exc).__name__}: {exc}')])

    return UnifiedSearchTool, UnifiedFetchTool, SocialSearchTool


def build_unified_search_tools(evidence_trace_path: str | None = None) -> list[Any]:
    UnifiedSearchTool, UnifiedFetchTool, SocialSearchTool = _tool_classes()
    return [UnifiedSearchTool(evidence_trace_path=evidence_trace_path),
            UnifiedFetchTool(evidence_trace_path=evidence_trace_path),
            SocialSearchTool(evidence_trace_path=evidence_trace_path)]
