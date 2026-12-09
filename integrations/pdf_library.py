"""PDF 资料服务器连接器（默认 http://192.168.3.146:8010）。

用途：把内网 PDF 资料库接成可复用的只读取数能力，供竞品对标、知识补证和
原始报告下载使用。接口来自 2026-12-05 实测的 OpenAPI：

- ``GET /api/health``
- ``GET /api/stats``                     分类、总量、总大小、索引时间
- ``GET /api/files``                     清单/关键词/日期过滤，``size<=100``
- ``GET /api/download/{fid}``            单文件下载
- ``GET /api/preview/{fid}``             浏览器预览
- ``POST /api/download/batch``           ID 数组，返回 zip

鉴权：无。环境变量 ``PDF_LIBRARY_URL`` 可覆盖默认地址。
失败语义：``timeout`` / ``unreachable`` / ``auth`` / ``http`` / ``parse``；
空结果正常返回空列表，不伪装成错误。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

DEFAULT_URL = "http://192.168.3.146:8010"
TIMEOUT = float(os.getenv("PDF_LIBRARY_TIMEOUT", "20"))
UA = "Mozilla/5.0 (compatible; helloagent-pdf-library/1.0)"
_FID_RE = re.compile(r"^[0-9a-fA-F]{8,32}$")
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class PdfLibraryError(RuntimeError):
    """PDF 资料服务器调用失败；``kind`` 为 timeout/unreachable/auth/http/parse。"""

    def __init__(self, kind: str, message: str, *, http_status: int = 0, url: str = "") -> None:
        super().__init__(message)
        self.kind = kind
        self.http_status = http_status
        self.url = url


def base_url() -> str:
    return os.getenv("PDF_LIBRARY_URL", DEFAULT_URL).rstrip("/")


def _open(path: str, *, data: bytes | None = None, timeout: float | None = None):
    url = base_url() + path
    request = urllib.request.Request(
        url, data=data, headers={"User-Agent": UA, "Accept": "*/*"}
    )
    try:
        return _OPENER.open(request, timeout=timeout or TIMEOUT)
    except urllib.error.HTTPError as exc:
        body = exc.read(300).decode("utf-8", errors="replace")
        kind = "auth" if exc.code in (401, 403) else "http"
        raise PdfLibraryError(kind, f"HTTP {exc.code}: {body}", http_status=exc.code, url=url) from exc
    except (socket.timeout, TimeoutError) as exc:
        raise PdfLibraryError("timeout", f"请求超时：{url}", url=url) from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        kind = "timeout" if isinstance(reason, (socket.timeout, TimeoutError)) else "unreachable"
        raise PdfLibraryError(kind, f"连接失败：{reason}", url=url) from exc


def _get_json(path: str, params: dict[str, Any] | None = None, *, timeout: float | None = None) -> dict[str, Any]:
    query = ("?" + urllib.parse.urlencode(params, doseq=True)) if params else ""
    with _open(path + query, timeout=timeout) as response:
        raw = response.read()
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PdfLibraryError("parse", f"返回不是 JSON：{path}") from exc
    if not isinstance(data, dict):
        raise PdfLibraryError("parse", f"返回结构异常：{path}")
    return data


def health() -> dict[str, Any]:
    return _get_json("/api/health")


def stats() -> dict[str, Any]:
    return _get_json("/api/stats")


def summary() -> dict[str, Any]:
    """紧凑状态：总量、大小、日期范围、分类数，供页面/链路做健康检查。"""
    data = stats()
    categories = data.get("categories") or []
    dated = [str(item.get("name") or "") for item in categories
             if re.fullmatch(r"\d{8}", str(item.get("name") or ""))]
    return {
        "total": int(data.get("total") or 0),
        "total_size": int(data.get("total_size") or 0),
        "category_count": len(categories),
        "min_date": min(dated) if dated else None,
        "max_date": max(dated) if dated else None,
        "indexed_at": (datetime.fromtimestamp(int(data["indexed_at"])).isoformat(timespec="seconds")
                       if data.get("indexed_at") else None),
        "source": base_url(),
    }


def list_files(
    keyword: str = "",
    category: str = "all",
    start: str = "",
    end: str = "",
    sort: str = "mtime",
    order: str = "desc",
    page: int = 1,
    size: int = 20,
) -> dict[str, Any]:
    """查询文件清单。``size`` 服务端上限 100；``start/end`` 用 ``YYYY-MM-DD``。"""
    size = max(1, min(int(size), 100))
    page = max(1, int(page))
    params = {
        "keyword": keyword or "",
        "category": category or "all",
        "start": start or "",
        "end": end or "",
        "sort": sort or "mtime",
        "order": order or "desc",
        "page": page,
        "size": size,
    }
    return _get_json("/api/files", params)


def iter_files(
    keyword: str = "",
    category: str = "all",
    start: str = "",
    end: str = "",
    sort: str = "mtime",
    order: str = "desc",
    page_size: int = 100,
    max_items: int = 100000,
) -> Iterator[dict[str, Any]]:
    """按页遍历全部命中文件；用于建立清单或统计题材。"""
    page = 1
    yielded = 0
    while True:
        payload = list_files(keyword, category, start, end, sort, order, page, page_size)
        items = payload.get("items") or []
        for item in items:
            yield item
            yielded += 1
            if yielded >= max_items:
                return
        total = int(payload.get("total") or 0)
        if not items or yielded >= total:
            return
        page += 1


def search(keyword: str, limit: int = 20) -> list[dict[str, Any]]:
    payload = list_files(keyword=keyword, page=1, size=max(1, min(int(limit), 100)))
    return list(payload.get("items") or [])[:limit]


def preview_url(fid: str) -> str:
    if not _FID_RE.fullmatch(str(fid or "")):
        raise ValueError("文件 ID 不合法")
    return f"{base_url()}/api/preview/{fid}"


def _write_download(response, dest: Path, *, expect: bytes, kind: str) -> dict[str, Any]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    digest = hashlib.sha256()
    try:
        with tmp.open("wb") as stream:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                stream.write(chunk)
                digest.update(chunk)
        head = b""
        if tmp.stat().st_size:
            with tmp.open("rb") as check:
                head = check.read(8)
        if not head.startswith(expect):
            tmp.unlink(missing_ok=True)
            raise PdfLibraryError("parse", f"下载内容不是预期格式（{kind}）")
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return {
        "path": str(dest),
        "bytes": dest.stat().st_size,
        "sha256": digest.hexdigest(),
        "kind": kind,
    }


def download(fid: str, dest: str | Path, *, timeout: float | None = None) -> dict[str, Any]:
    """下载单文件并校验 PDF 魔数。``dest`` 为目录时使用 ``{fid}.pdf``。"""
    if not _FID_RE.fullmatch(str(fid or "")):
        raise ValueError("文件 ID 不合法")
    target = Path(dest)
    if target.is_dir():
        target = target / f"{fid}.pdf"
    with _open(f"/api/download/{fid}", timeout=timeout or 60) as response:
        return _write_download(response, target, expect=b"%PDF-", kind="pdf")


def download_batch(ids: list[str], dest_zip: str | Path, *, timeout: float | None = None) -> dict[str, Any]:
    """批量下载为 zip；``ids`` 为文件 ID 数组。"""
    ids = [str(item) for item in ids]
    if not ids or any(not _FID_RE.fullmatch(item) for item in ids):
        raise ValueError("批量下载 ID 列表为空或不合法")
    body = json.dumps(ids, ensure_ascii=False).encode("utf-8")
    url = base_url() + "/api/download/batch"
    request = urllib.request.Request(
        url, data=body, headers={"User-Agent": UA, "Content-Type": "application/json"}
    )
    try:
        response = _OPENER.open(request, timeout=timeout or 120)
    except urllib.error.HTTPError as exc:
        detail = exc.read(300).decode("utf-8", errors="replace")
        raise PdfLibraryError("http", f"HTTP {exc.code}: {detail}", http_status=exc.code, url=url) from exc
    except (socket.timeout, TimeoutError) as exc:
        raise PdfLibraryError("timeout", f"批量打包超时：{url}", url=url) from exc
    except urllib.error.URLError as exc:
        raise PdfLibraryError("unreachable", f"连接失败：{exc.reason}", url=url) from exc
    with response:
        return _write_download(response, Path(dest_zip), expect=b"PK", kind="zip")


def _main() -> int:
    parser = argparse.ArgumentParser(description="PDF 资料服务器连接器")
    parser.add_argument("--stats", action="store_true", help="输出统计摘要")
    parser.add_argument("--search", default="", help="按关键词搜索文件名")
    parser.add_argument("--download", default="", help="下载单个文件 ID")
    parser.add_argument("--dest", default="", help="下载目标文件或目录")
    parser.add_argument("--batch", nargs="*", default=[], help="批量下载文件 ID")
    parser.add_argument("--dest-zip", default="", help="批量下载 zip 目标")
    args = parser.parse_args()

    if args.download:
        if not args.dest:
            parser.error("--download 需要 --dest")
        result: Any = download(args.download, args.dest)
    elif args.batch:
        if not args.dest_zip:
            parser.error("--batch 需要 --dest-zip")
        result = download_batch(args.batch, args.dest_zip)
    elif args.search:
        result = search(args.search, 20)
    else:
        result = summary()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
