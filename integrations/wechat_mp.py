"""公众号文章连接器（主入口：8020 只读镜像；管理端：8002 WeRSS）。

2026-12-05 实测结论：

- 8020 ``/api/mp_articles`` 与 8002 页面数据一致，选 **8020 作为主读入口**；
  返回 ``mp_name / title / url / pub_time``，无鉴权。
- 8020 的 ``offset`` 参数无效：offset=0/50/100/200/400 都返回同一页；
  ``limit`` 上限 200，而 ``/api/summary`` 报 mp_total=446。因此 8020 只能取
  “最近 200 篇”，更早文章需 8002 的 Access Key 或 146 上的 we-mp-rss SQLite。
- 8002 是订阅管理端（登录 + Access Key），``/api/v1/wx/mps`` 未带凭据实测 401。
- 直接抓 ``mp.weixin.qq.com/s/...`` 返回的是无正文壳页（实测无 ``js_content``），
  不能把壳页当正文。正文需 8002/WeRSS 的 articles 库或已同步的 ``bci.mp_article``。

环境变量：``WECHAT_MP_URL``（默认 8020）、``WECHAT_MP_RSS_URL``（默认 8002）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from typing import Any

DEFAULT_URL = "http://192.168.3.146:8020"
DEFAULT_RSS_URL = "http://192.168.3.146:8002"
TIMEOUT = float(os.getenv("WECHAT_MP_TIMEOUT", "15"))
MAX_ARTICLES = 200  # 8020 服务端实测上限；limit=500 也只返回 200
LIMITATION = (
    "8020 只能读最近 200 篇文章，offset 被服务端忽略；"
    "更早文章/正文需 8002 Access Key 或 146 we-mp-rss SQLite。"
)
UA = "Mozilla/5.0 (compatible; helloagent-wechat-mp/1.0)"
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class WechatMpError(RuntimeError):
    """公众号源调用失败；``kind`` 为 timeout/unreachable/auth/http/parse/blocked。"""

    def __init__(self, kind: str, message: str, *, http_status: int = 0, url: str = "") -> None:
        super().__init__(message)
        self.kind = kind
        self.http_status = http_status
        self.url = url


def base_url() -> str:
    return os.getenv("WECHAT_MP_URL", DEFAULT_URL).rstrip("/")


def rss_url() -> str:
    return os.getenv("WECHAT_MP_RSS_URL", DEFAULT_RSS_URL).rstrip("/")


def _open(url: str, *, timeout: float | None = None):
    request = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    try:
        return _OPENER.open(request, timeout=timeout or TIMEOUT)
    except urllib.error.HTTPError as exc:
        body = exc.read(300).decode("utf-8", errors="replace")
        kind = "auth" if exc.code in (401, 403) else "http"
        raise WechatMpError(kind, f"HTTP {exc.code}: {body}", http_status=exc.code, url=url) from exc
    except (socket.timeout, TimeoutError) as exc:
        raise WechatMpError("timeout", f"请求超时：{url}", url=url) from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        kind = "timeout" if isinstance(reason, (socket.timeout, TimeoutError)) else "unreachable"
        raise WechatMpError(kind, f"连接失败：{reason}", url=url) from exc


def _get_json(path: str, params: dict[str, Any] | None = None) -> Any:
    query = ("?" + urllib.parse.urlencode(params, doseq=True)) if params else ""
    with _open(base_url() + path + query) as response:
        raw = response.read()
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WechatMpError("parse", f"返回不是 JSON：{path}") from exc


def summary() -> dict[str, Any]:
    """8020 上的公众号同步状态（与抖音等平台共用 /api/summary）。"""
    data = _get_json("/api/summary")
    return {
        "mp_total": data.get("mp_total"),
        "mp_today": data.get("mp_today"),
        "mp_feeds": data.get("mp_feeds"),
        "last_mp_sync": data.get("last_mp_sync"),
        "source": base_url(),
    }


def articles(limit: int = 50) -> list[dict[str, Any]]:
    """最近文章（最多 200 篇）；不提供 offset，避免把重复页误当翻页。"""
    limit = max(1, min(int(limit), MAX_ARTICLES))
    data = _get_json("/api/mp_articles", {"limit": limit, "offset": 0})
    return data if isinstance(data, list) else []


def latest(limit: int = 10) -> list[dict[str, Any]]:
    return articles(limit=limit)


def search(keyword: str, limit: int = MAX_ARTICLES) -> list[dict[str, Any]]:
    needle = str(keyword or "").strip().lower()
    if not needle:
        raise ValueError("关键词不能为空")
    items = articles(limit=limit)
    return [item for item in items
            if needle in str(item.get("title") or "").lower()
            or needle in str(item.get("mp_name") or "").lower()]


def coverage() -> dict[str, Any]:
    """最近 200 篇的覆盖情况，并如实给出与 mp_total 的缺口。"""
    stat = summary()
    items = articles(limit=MAX_ARTICLES)
    times = sorted(str(item.get("pub_time") or "") for item in items if item.get("pub_time"))
    feeds = Counter(str(item.get("mp_name") or "") for item in items)
    total = int(stat.get("mp_total") or 0)
    return {
        **stat,
        "retrievable": len(items),
        "coverage_ratio": round(len(items) / total, 4) if total else None,
        "truncated": bool(total and len(items) < total),
        "pub_first": times[0] if times else None,
        "pub_last": times[-1] if times else None,
        "feeds_in_recent": len(feeds),
        "top_feeds": feeds.most_common(10),
        "limitation": LIMITATION,
    }


def article_content(url: str) -> dict[str, Any]:
    """直取公众号正文；壳页/验证页会明确报 ``blocked``，不返回空正文冒充成功。"""
    raw_url = str(url or "").strip()
    if not raw_url.startswith(("https://mp.weixin.qq.com/", "http://mp.weixin.qq.com/")):
        raise ValueError("只接受 mp.weixin.qq.com 文章链接")
    with _open(raw_url, timeout=25) as response:
        html = response.read().decode("utf-8", errors="replace")
    match = re.search(r'<div[^>]+id="js_content"[^>]*>(.*?)</div>', html, re.S)
    if not match:
        raise WechatMpError(
            "blocked",
            "公众号页面未返回正文（无 js_content 容器）；需 8002/WeRSS 或 bci.mp_article。",
            url=raw_url,
        )
    text = re.sub(r"<[^>]+>", " ", match.group(1))
    text = re.sub(r"\s+", " ", text).strip()
    title_match = re.search(r"<title>(.*?)</title>", html, re.S)
    return {
        "url": raw_url,
        "title": re.sub(r"\s+", " ", title_match.group(1)).strip() if title_match else "",
        "text": text,
        "chars": len(text),
    }


def probe_we_rss() -> dict[str, Any]:
    """探测 8002 WeRSS API；未带 Access Key 时预期 401，不猜测凭据。"""
    url = rss_url() + "/api/v1/wx/mps"
    try:
        with _open(url, timeout=8) as response:
            return {"url": url, "http_status": response.status, "auth_required": False}
    except WechatMpError as exc:
        return {
            "url": url,
            "http_status": exc.http_status,
            "auth_required": exc.http_status in (401, 403),
            "kind": exc.kind,
            "detail": str(exc),
            "note": "8002 是订阅管理端；需在页面 Access Key 菜单生成 key 后读取。",
        }


def _main() -> int:
    parser = argparse.ArgumentParser(description="公众号文章连接器")
    parser.add_argument("--summary", action="store_true", help="同步状态")
    parser.add_argument("--articles", type=int, default=0, help="取最近 N 篇（<=200）")
    parser.add_argument("--search", default="", help="在最近 200 篇里按标题/公众号搜索")
    parser.add_argument("--coverage", action="store_true", help="覆盖与缺口")
    parser.add_argument("--we-rss", action="store_true", help="探测 8002 API 鉴权状态")
    args = parser.parse_args()

    if args.search:
        result: Any = search(args.search)
    elif args.articles:
        result = articles(args.articles)
    elif args.coverage:
        result = coverage()
    elif args.we_rss:
        result = probe_we_rss()
    else:
        result = summary()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
