"""市场监管总局召回中心「汽车召回」采集连接器。

采集方式按 ``temp/recall-crawl-spec.md`` 的实测结论实现，不用浏览器 RPA：

1. 列表页只是 JS 壳，真实数据在 hanweb jpaas 接口
   ``/api-gateway/jpaas-publish-server/front/page/build/unit``；
2. 翻页参数必须打包进 ``paramJson={"pageNo":n,"pageSize":15}``，
   直接传 ``pageNo`` 会永远返回第 1 页；
3. 详情页是静态 HTML，正文在 ``<div id="zoom">``；
4. 按 URL 去重、请求间隔 >=1 秒、中途落盘，``--full`` 翻到整页无新公告为止。

字段：``date/title/url/recall_no/vehicle_count/prod_date_range/content``。
环境变量 ``RECALL_CENTER_URL`` 可覆盖站点根地址（默认 samrdprc.org.cn）。
默认输出到 ``data/recall_center/``，可用 ``--output`` 改到临时/任务目录。
"""
from __future__ import annotations

import argparse
import csv
import html as html_lib
import json
import os
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_BASE = "https://www.samrdprc.org.cn"
LIST_PATH = "/api-gateway/jpaas-publish-server/front/page/build/unit"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "recall_center"
TIMEOUT = float(os.getenv("RECALL_CENTER_TIMEOUT", "30"))
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
LIST_PARAMS = {
    "parseType": "bulidstatic",
    "webId": "VCswhVy4jx8aJOSwL9vnk",
    "tagId": "分页列表",
    "pageType": "column",
    "pageId": "NsQ28ZyGzCeIEovTNfLkj",
    "tplSetId": "EUiBCTIffX3miw82HR5TP",
}
ARTICLE_RE = re.compile(r'<a href="(/zhxx/jdczh/jdczh/art/[^"]+)"[^>]*title="([^"]*)"', re.S)
DATE_RE = re.compile(r"<span>(\d{4}-\d{2}-\d{2})</span>")
COMMERCIAL_RE = re.compile(
    r"货车|底盘|牵引车|客车|摩托|挂车|专用车|环卫车|搅拌车|起重机|工程车|校车|载货"
)
_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE


class RecallCenterError(RuntimeError):
    """召回中心调用失败；``kind`` 为 timeout/unreachable/http/parse。"""

    def __init__(self, kind: str, message: str, *, http_status: int = 0, url: str = "") -> None:
        super().__init__(message)
        self.kind = kind
        self.http_status = http_status
        self.url = url


def base_url() -> str:
    return os.getenv("RECALL_CENTER_URL", DEFAULT_BASE).rstrip("/")


def _open(url: str, *, timeout: float | None = None):
    request = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    try:
        return urllib.request.urlopen(request, timeout=timeout or TIMEOUT, context=_CTX)
    except urllib.error.HTTPError as exc:
        body = exc.read(300).decode("utf-8", errors="replace")
        raise RecallCenterError("http", f"HTTP {exc.code}: {body}", http_status=exc.code, url=url) from exc
    except (socket.timeout, TimeoutError) as exc:
        raise RecallCenterError("timeout", f"请求超时：{url}", url=url) from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        kind = "timeout" if isinstance(reason, (socket.timeout, TimeoutError)) else "unreachable"
        raise RecallCenterError(kind, f"连接失败：{reason}", url=url) from exc


def _get_text(url: str, *, timeout: float | None = None) -> str:
    with _open(url, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace")


def _get_json(url: str) -> dict[str, Any]:
    raw = _get_text(url)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RecallCenterError("parse", f"返回不是 JSON：{url}", url=url) from exc
    if not isinstance(data, dict):
        raise RecallCenterError("parse", f"返回结构异常：{url}", url=url)
    return data


def fetch_list(page: int = 1, page_size: int = 15) -> list[dict[str, str]]:
    """取一页汽车召回公告列表；返回 ``date/title/url``。"""
    page = max(1, int(page))
    page_size = max(1, min(int(page_size), 100))
    params = dict(LIST_PARAMS)
    params["paramJson"] = json.dumps({"pageNo": page, "pageSize": page_size}, ensure_ascii=False)
    url = base_url() + LIST_PATH + "?" + urllib.parse.urlencode(params)
    payload = _get_json(url)
    if payload.get("success") is not True:
        raise RecallCenterError("parse", f"列表接口 success!=true：{url}", url=url)
    html = str((payload.get("data") or {}).get("html") or "")
    items: list[dict[str, str]] = []
    for block in re.findall(r"<li>(.*?)</li>", html, re.S):
        anchor = ARTICLE_RE.search(block)
        if not anchor:
            continue
        href, title = anchor.group(1), html_lib.unescape(anchor.group(2)).strip()
        dates = DATE_RE.findall(block)
        path = urllib.parse.urlsplit(href).path  # 去掉 ?type=... 跟踪参数，便于去重
        items.append({
            "date": dates[-1] if dates else "",
            "title": title,
            "url": base_url() + path,
        })
    return items


def _clean_text(fragment: str) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", fragment, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html_lib.unescape(text)).strip()


def fetch_detail(url: str, title: str = "") -> dict[str, Any]:
    """抓详情页并抽取召回编号、数量、生产日期区间和正文。"""
    raw = str(url or "").strip()
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme and parsed.netloc and parsed.netloc not in {"www.samrdprc.org.cn", "samrdprc.org.cn"}:
        raise ValueError("只接受召回中心站内链接")
    if not parsed.scheme:
        raw = base_url() + (raw if raw.startswith("/") else "/" + raw)
    html = _get_text(raw)
    zoom = re.search(r'<div[^>]*id="zoom"[^>]*>(.*?)</div>', html, re.S)
    content = _clean_text(zoom.group(1) if zoom else "")
    page_title = re.search(r"<title>(.*?)</title>", html, re.S)
    fallback_title = _clean_text(page_title.group(1)) if page_title else ""
    recall_no = re.search(r"召回编号\s*[:：]?\s*([A-Z0-9]+)", content)
    quantity = re.search(r"共计?\s*([0-9,，]+)\s*辆", content)
    prod_range = re.search(
        r"(\d{4}年\d{1,2}月\d{1,2}日)\s*至\s*(\d{4}年\d{1,2}月\d{1,2}日)", content
    )
    return {
        "url": raw,
        "title": (title or fallback_title).strip(),
        "recall_no": recall_no.group(1) if recall_no else "",
        "vehicle_count": int(quantity.group(1).replace(",", "").replace("，", "")) if quantity else None,
        "prod_date_range": f"{prod_range.group(1)}至{prod_range.group(2)}" if prod_range else "",
        "content": content,
    }


def is_passenger(title: str) -> bool:
    return not COMMERCIAL_RE.search(str(title or ""))


def _load_records(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else []


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _save(output: Path, records: list[dict[str, Any]]) -> None:
    _atomic_write(output / "recalls.json", json.dumps(records, ensure_ascii=False, indent=2))
    columns = ["date", "title", "url", "recall_no", "vehicle_count", "prod_date_range", "content"]
    csv_tmp = output / "recalls.csv.tmp"
    with csv_tmp.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)
    os.replace(csv_tmp, output / "recalls.csv")
    _atomic_write(output / "seen_urls.txt", "\n".join(str(item.get("url") or "") for item in records) + "\n")


def crawl(
    pages: int = 3,
    *,
    full: bool = False,
    with_detail: bool = True,
    since: str = "",
    output_dir: str | Path | None = None,
    passenger_only: bool = False,
    interval: float = 1.0,
    max_pages: int = 200,
) -> dict[str, Any]:
    """增量采集。``full=True`` 时翻到整页无新公告；``since`` 用 YYYY-MM-DD。"""
    output = Path(output_dir) if output_dir else DEFAULT_OUTPUT
    output.mkdir(parents=True, exist_ok=True)
    records = _load_records(output / "recalls.json")
    seen = {str(item.get("url") or "") for item in records}
    new_records: list[dict[str, Any]] = []
    listed = skipped_seen = filtered = detail_ok = detail_fail = 0
    pages_done = 0
    page_limit = max(1, int(max_pages)) if full else max(1, int(pages))
    for page in range(1, page_limit + 1):
        items = fetch_list(page)
        if not items:
            break
        pages_done = page
        page_new = 0
        page_records: list[dict[str, Any]] = []
        for item in items:
            listed += 1
            url = item["url"]
            if url in seen:
                skipped_seen += 1
                continue
            page_new += 1
            if since and item["date"] and item["date"] < since:
                seen.add(url)
                continue
            if passenger_only and not is_passenger(item["title"]):
                filtered += 1
                seen.add(url)  # 过滤项也记已见，保证 --full 能停止
                continue
            detail: dict[str, Any] = {}
            if with_detail:
                try:
                    time.sleep(max(0.0, float(interval)))
                    detail = fetch_detail(url, item["title"])
                    detail_ok += 1
                except (RecallCenterError, ValueError) as exc:
                    detail_fail += 1
                    detail = {"error": f"{type(exc).__name__}: {exc}"}
                if not detail.get("recall_no") and not detail.get("content"):
                    # 详情没抓到不落成已见，下次可重试；本轮也不写入空洞记录。
                    continue
            record = {**item, **detail}
            page_records.append(record)
            seen.add(url)
        new_records.extend(page_records)
        records.extend(page_records)
        _save(output, records)
        if full and page_new == 0:
            break
        if page > 1:
            time.sleep(max(0.0, float(interval)))
    return {
        "output": str(output),
        "pages": pages_done,
        "listed": listed,
        "new": len(new_records),
        "skipped_seen": skipped_seen,
        "filtered": filtered,
        "detail_ok": detail_ok,
        "detail_fail": detail_fail,
        "total_records": len(records),
        "full": bool(full),
        "passenger_only": bool(passenger_only),
    }


def search(keyword: str, pages: int = 3) -> list[dict[str, str]]:
    needle = str(keyword or "").strip()
    if not needle:
        raise ValueError("关键词不能为空")
    found: list[dict[str, str]] = []
    for page in range(1, max(1, int(pages)) + 1):
        for item in fetch_list(page):
            if needle in item["title"]:
                found.append(item)
    return found


def _main() -> int:
    parser = argparse.ArgumentParser(description="召回中心汽车召回采集")
    parser.add_argument("--pages", type=int, default=3, help="采集页数，默认 3")
    parser.add_argument("--full", action="store_true", help="增量翻到整页无新公告")
    parser.add_argument("--no-detail", action="store_true", help="只采列表，不抓正文")
    parser.add_argument("--since", default="", help="只采此日期之后的公告（YYYY-MM-DD）")
    parser.add_argument("--output", default="", help="输出目录，默认 data/recall_center")
    parser.add_argument("--passenger-only", action="store_true", help="过滤货车/底盘等商用车")
    parser.add_argument("--search", default="", help="只搜索列表标题，不写文件")
    parser.add_argument("--max-pages", type=int, default=200, help="--full 的安全上限")
    args = parser.parse_args()

    if args.search:
        result: Any = search(args.search, pages=args.pages)
    else:
        result = crawl(
            pages=args.pages,
            full=args.full,
            with_detail=not args.no_detail,
            since=args.since,
            output_dir=args.output or None,
            passenger_only=args.passenger_only,
            max_pages=args.max_pages,
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
