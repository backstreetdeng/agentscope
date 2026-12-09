"""抖音口碑监控看板连接器（默认 http://192.168.3.146:8020）。

看板是只读监控端，实测 5 个 JSON 接口（2026-12-05）：

- ``GET /api/summary``       各平台评论总量、今日/昨日、任务数、公众号同步状态
- ``GET /api/tasks``         最近采集任务（platform/status/comment_count/series_name/req_time/fin_time/error），服务端上限 200 条
- ``GET /api/trend``         按天分平台评论量
- ``GET /api/mp_trend``      公众号发文趋势
- ``GET /api/mp_articles``   公众号文章（另见 ``wechat_mp``）

重要边界：8020 **没有逐条评论接口**。这里能回答“某车型最近是否采过、采了多少条”，
不能回答“评论原文是什么”。逐条原文仍走 8790 social MCP（``export_model_comments_excel``）
或 ``bci.comment_item``，不要用本模块的计数冒充原文证据。

环境变量 ``DOUYIN_SOCIAL_URL``；鉴权：无（内网看板）。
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
TIMEOUT = float(os.getenv("DOUYIN_SOCIAL_TIMEOUT", "15"))
UA = "Mozilla/5.0 (compatible; helloagent-douyin-social/1.0)"
MAX_TASKS = 200  # 服务端实测上限；传 500/5000 也只返回 200
LIMITATION = (
    "8020 仅提供聚合与任务接口，没有逐条评论接口；"
    "评论原文需走 8790 social MCP（export_model_comments_excel）或 bci.comment_item。"
)
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class DouyinSocialError(RuntimeError):
    """抖音口碑看板调用失败；``kind`` 为 timeout/unreachable/auth/http/parse。"""

    def __init__(self, kind: str, message: str, *, http_status: int = 0, url: str = "") -> None:
        super().__init__(message)
        self.kind = kind
        self.http_status = http_status
        self.url = url


def base_url() -> str:
    return os.getenv("DOUYIN_SOCIAL_URL", DEFAULT_URL).rstrip("/")


def _get_json(path: str, params: dict[str, Any] | None = None) -> Any:
    query = ("?" + urllib.parse.urlencode(params, doseq=True)) if params else ""
    url = base_url() + path + query
    request = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with _OPENER.open(request, timeout=TIMEOUT) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        body = exc.read(300).decode("utf-8", errors="replace")
        kind = "auth" if exc.code in (401, 403) else "http"
        raise DouyinSocialError(kind, f"HTTP {exc.code}: {body}", http_status=exc.code, url=url) from exc
    except (socket.timeout, TimeoutError) as exc:
        raise DouyinSocialError("timeout", f"请求超时：{url}", url=url) from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        kind = "timeout" if isinstance(reason, (socket.timeout, TimeoutError)) else "unreachable"
        raise DouyinSocialError(kind, f"连接失败：{reason}", url=url) from exc
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DouyinSocialError("parse", f"返回不是 JSON：{path}") from exc


def summary() -> dict[str, Any]:
    data = _get_json("/api/summary")
    return {
        "totals": data.get("totals") or {},
        "today": data.get("today") or {},
        "yesterday": data.get("yesterday") or {},
        "tasks_today": data.get("tasks_today") or {},
        "mp_total": data.get("mp_total"),
        "mp_today": data.get("mp_today"),
        "mp_feeds": data.get("mp_feeds"),
        "last_mp_sync": data.get("last_mp_sync"),
        "last_task": data.get("last_task"),
        "source": base_url(),
    }


def tasks(platform: str = "", status: str = "", limit: int = MAX_TASKS) -> list[dict[str, Any]]:
    """最近采集任务；服务端最多 200 条，按平台/状态客户端过滤。"""
    limit = max(1, min(int(limit), MAX_TASKS))
    data = _get_json("/api/tasks", {"limit": limit})
    items = data if isinstance(data, list) else []
    if platform:
        items = [item for item in items if str(item.get("platform") or "") == platform]
    if status:
        items = [item for item in items if str(item.get("status") or "") == status]
    return items


def trend(days: int = 14) -> list[dict[str, Any]]:
    data = _get_json("/api/trend", {"days": max(1, int(days))})
    return data if isinstance(data, list) else []


def mp_trend(days: int = 14) -> list[dict[str, Any]]:
    data = _get_json("/api/mp_trend", {"days": max(1, int(days))})
    return data if isinstance(data, list) else []


def _compact(value: Any) -> str:
    return re.sub(r"[\s\-_/·（）()【】\[\]、,，.]+", "", str(value or "")).lower()


def series(name: str, platform: str = "dy") -> dict[str, Any]:
    """查一个车系在最近任务里的采集次数与评论数（只说明“采到多少”，不含原文）。"""
    needle = _compact(name)
    matched = [item for item in tasks(platform=platform, limit=MAX_TASKS)
               if needle and needle in _compact(item.get("series_name"))]
    times = sorted(str(item.get("req_time") or "") for item in matched if item.get("req_time"))
    return {
        "series": name,
        "platform": platform,
        "task_count": len(matched),
        "comment_count": sum(int(item.get("comment_count") or 0) for item in matched),
        "first_task": times[0] if times else None,
        "last_task": times[-1] if times else None,
        "tasks": matched,
        "limitation": LIMITATION,
    }


def coverage(platform: str = "dy") -> dict[str, Any]:
    """最近任务窗口的覆盖摘要（服务端只给最近 200 条任务）。"""
    items = tasks(platform=platform, limit=MAX_TASKS)
    times = sorted(str(item.get("req_time") or "") for item in items if item.get("req_time"))
    names = Counter(str(item.get("series_name") or "") for item in items)
    return {
        "platform": platform or "all",
        "task_count": len(items),
        "unique_series": len(names),
        "comment_count": sum(int(item.get("comment_count") or 0) for item in items),
        "first_task": times[0] if times else None,
        "last_task": times[-1] if times else None,
        "top_series": names.most_common(10),
        "task_limit": MAX_TASKS,
        "limitation": LIMITATION,
        "summary": summary(),
    }


def detail_capability() -> dict[str, Any]:
    return {
        "comment_detail": False,
        "limitation": LIMITATION,
        "alternatives": [
            "8790 /mcp/social 的 export_model_comments_excel（现有 social_comments.py）",
            "vectordb.bci.comment_item（需数据库只读权限）",
        ],
    }


def _main() -> int:
    parser = argparse.ArgumentParser(description="抖音口碑监控看板连接器")
    parser.add_argument("--summary", action="store_true", help="平台总量与同步状态")
    parser.add_argument("--tasks", action="store_true", help="最近采集任务")
    parser.add_argument("--coverage", action="store_true", help="最近任务覆盖摘要")
    parser.add_argument("--series", default="", help="车系名，查采集次数与评论数")
    parser.add_argument("--platform", default="dy", help="dy/xhs/wb；默认 dy")
    parser.add_argument("--days", type=int, default=14, help="趋势天数")
    args = parser.parse_args()

    if args.series:
        result: Any = series(args.series, platform=args.platform)
    elif args.tasks:
        result = tasks(platform=args.platform, limit=MAX_TASKS)
    elif args.coverage:
        result = coverage(platform=args.platform)
    elif args.days != 14 and not args.summary:
        result = trend(args.days)
    else:
        result = summary()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
