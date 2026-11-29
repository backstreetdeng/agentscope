"""礼貌抓取：UA 标识、robots 检查、按域限速、超时与重试。"""
from __future__ import annotations

import time
import warnings
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests

warnings.filterwarnings("ignore", message=".*Unverified HTTPS request.*")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "mkt001-knowledge-collector/1.0 (+local research; polite)"
)
DEFAULT_TIMEOUT = 25
DEFAULT_RETRIES = 2

_SESSION = requests.Session()
_SESSION.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9"})
_ROBOTS_CACHE: dict[str, dict] = {}
_LAST_HIT: dict[str, float] = {}


def check_robots(url: str, robots_url: str = "") -> dict:
    """检查 robots.txt；不可达时返回 allowed=True 并标注 robots_unavailable。"""

    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    robots_url = robots_url or f"{origin}/robots.txt"
    if robots_url in _ROBOTS_CACHE:
        return _ROBOTS_CACHE[robots_url]
    result = {"robots_url": robots_url, "status": "unavailable", "allowed": True, "crawl_delay": 0.0}
    try:
        resp = _SESSION.get(robots_url, timeout=12)
        if resp.status_code == 200:
            parser = RobotFileParser()
            parser.parse(resp.text.splitlines())
            delay = 0.0
            try:
                delay = float(parser.crawl_delay("*") or 0)
            except (TypeError, ValueError):
                delay = 0.0
            result.update(
                status="ok",
                allowed=bool(parser.can_fetch("*", url)),
                crawl_delay=delay,
            )
        else:
            result["status"] = f"http_{resp.status_code}"
    except Exception as exc:  # noqa: BLE001 - 合规检查失败不阻断，记录原因
        result["error"] = f"{type(exc).__name__}: {exc}"[:160]
    _ROBOTS_CACHE[robots_url] = result
    return result


def wait_for_host(url: str, seconds: float) -> None:
    host = urlparse(url).netloc
    last = _LAST_HIT.get(host)
    if last is not None and seconds > 0:
        remain = seconds - (time.monotonic() - last)
        if remain > 0:
            time.sleep(remain)
    _LAST_HIT[host] = time.monotonic()


def fetch(url: str, timeout: int = DEFAULT_TIMEOUT, retries: int = DEFAULT_RETRIES,
          verify: bool = True) -> dict:
    """GET 文本；失败重试两次，返回结构化结果，不抛异常。"""

    last_error = ""
    for attempt in range(retries + 1):
        try:
            resp = _SESSION.get(url, timeout=timeout, verify=verify, allow_redirects=True)
            if resp.status_code >= 400:
                last_error = f"HTTP {resp.status_code}"
                if resp.status_code in (403, 404):
                    break
                continue
            if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
                resp.encoding = resp.apparent_encoding or "utf-8"
            text = resp.text.lstrip("\ufeff")
            return {
                "ok": True,
                "status": resp.status_code,
                "url": url,
                "final_url": resp.url,
                "text": text,
                "content_type": resp.headers.get("content-type", ""),
                "encoding": resp.encoding,
            }
        except Exception as exc:  # noqa: BLE001 - 采集失败写台账
            last_error = f"{type(exc).__name__}: {exc}"[:200]
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
    return {"ok": False, "status": 0, "url": url, "final_url": url, "text": "",
            "content_type": "", "encoding": "", "error": last_error}


def absolute(base: str, href: str) -> str:
    return urljoin(base, href)
