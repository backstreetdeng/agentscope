"""乘用车价格与权益监测台账连接器（默认 http://82.157.138.187/price）。

这是 2026-12-05 起的价格权益首选源；``public.rights_record``（271 行旧副本）
和 8790 旧 ``/mcp/rights``（停在 2026-09-21）一律不得作为现价来源。

实测接口（2026-12-05）：

- ``GET /price/api/stats``                 KPI、近 30 天日量、品牌 TOP、跑批状态
- ``GET /price/api/records``               JSON 明细，参数 ``q/brand/date_from/date_to/page/size``
- ``GET /price/record/{id}``               单条详情 HTML（29 字段）
- ``GET /price/downloads``                 每日交付文件清单（XLSX/CSV）
- ``GET /price/download/{name}``           下载交付文件

``/price/api/records`` 返回字段：id、monitor_date、date_warn、brand、model_name、
activity_name、original_msrp、current_msrp、current_price_note、cash_discount、
finance_policy、other_benefits、source_url、confidence、crawl_date。
价格为文本口径（如“11.47万”“13.38-16.98万”），不做金额换算。

鉴权：无。环境变量 ``PRICE_MONITOR_URL``（兼容旧名 ``PRICE_SERVICE_URL``）。
"""
from __future__ import annotations

import argparse
import hashlib
import html as html_lib
import json
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime
from pathlib import Path
from typing import Any

DEFAULT_URL = "http://82.157.138.187/price"
TIMEOUT = float(os.getenv("PRICE_MONITOR_TIMEOUT", "20"))
UA = "Mozilla/5.0 (compatible; helloagent-price-monitor/1.0)"
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_PRICE_FIELDS = (
    "original_msrp", "current_msrp", "current_price_note",
    "cash_discount", "finance_policy", "other_benefits",
)


class PriceMonitorError(RuntimeError):
    """价格权益台账调用失败；``kind`` 为 timeout/unreachable/auth/http/parse。"""

    def __init__(self, kind: str, message: str, *, http_status: int = 0, url: str = "") -> None:
        super().__init__(message)
        self.kind = kind
        self.http_status = http_status
        self.url = url


def base_url() -> str:
    return (os.getenv("PRICE_MONITOR_URL")
            or os.getenv("PRICE_SERVICE_URL")
            or DEFAULT_URL).rstrip("/")


def _open(path: str, *, timeout: float | None = None):
    url = base_url() + path
    request = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    try:
        return _OPENER.open(request, timeout=timeout or TIMEOUT)
    except urllib.error.HTTPError as exc:
        body = exc.read(300).decode("utf-8", errors="replace")
        kind = "auth" if exc.code in (401, 403) else "http"
        raise PriceMonitorError(kind, f"HTTP {exc.code}: {body}", http_status=exc.code, url=url) from exc
    except (socket.timeout, TimeoutError) as exc:
        raise PriceMonitorError("timeout", f"请求超时：{url}", url=url) from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        kind = "timeout" if isinstance(reason, (socket.timeout, TimeoutError)) else "unreachable"
        raise PriceMonitorError(kind, f"连接失败：{reason}", url=url) from exc


def _get_json(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    query = ("?" + urllib.parse.urlencode(params, doseq=True)) if params else ""
    with _open(path + query) as response:
        raw = response.read()
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PriceMonitorError("parse", f"返回不是 JSON：{path}") from exc
    if not isinstance(data, dict):
        raise PriceMonitorError("parse", f"返回结构异常：{path}")
    return data


def _get_text(path: str) -> str:
    with _open(path) as response:
        return response.read().decode("utf-8", errors="replace")


def stats() -> dict[str, Any]:
    """KPI + 近 30 天日量 + 品牌 TOP + 最近跑批。"""
    return _get_json("/api/stats")


def records(
    q: str = "",
    brand: str = "",
    date_from: str = "",
    date_to: str = "",
    page: int = 1,
    size: int = 50,
) -> dict[str, Any]:
    """按关键词/品牌/日期查台账明细；``q`` 可匹配车型、活动名、权益文本。"""
    params: dict[str, Any] = {"page": max(1, int(page)), "size": max(1, min(int(size), 200))}
    if q:
        params["q"] = q
    if brand:
        params["brand"] = brand
    if date_from:
        params["date_from"] = date_from
    if date_to:
        params["date_to"] = date_to
    return _get_json("/api/records", params)


def _compact(value: Any) -> str:
    text = re.sub(r"20\d{2}\s*款.*$", "", str(value or "")).strip()
    return re.sub(r"[\s\-_/·（）()【】\[\]、,，.]+", "", text).lower()


def _model_aliases(value: Any) -> set[str]:
    """生成车型别名：完整名 + 去掉 1–4 个前导汉字后的主体。

    例：“比亚迪海狮05” → 比亚迪海狮05 / 亚迪海狮05 / 迪海狮05 / 海狮05 / 狮05。
    短别名（<4 字符）只做精确匹配，避免“05”误配其他车型。
    """
    text = re.sub(r"20\d{2}\s*款.*$", "", str(value or "")).strip()
    aliases = {_compact(text)}
    chinese = re.match(r"^([\u4e00-\u9fa5]{2,})", text)
    if chinese:
        for count in range(1, 5):
            if len(chinese.group(1)) <= count:
                break
            alias = _compact(text[count:])
            if len(alias) >= 2:
                aliases.add(alias)
    aliases.discard("")
    return aliases


def _query_variants(model: str) -> list[str]:
    """完整名查不到时，补查末段拉丁型号和去品牌中文主体。"""
    text = str(model or "").strip()
    variants = [text]
    latin_tail = re.search(r"[A-Za-z][A-Za-z0-9\-\.]*$", text)
    if latin_tail and len(latin_tail.group(0)) >= 3:
        variants.append(latin_tail.group(0))
    chinese = re.match(r"^([\u4e00-\u9fa5]{2,})", text)
    if chinese:
        for count in (2, 3, 4):
            if len(chinese.group(1)) > count:
                core = text[count:]
                if len(_compact(core)) >= 4:
                    variants.append(core)
    for part in re.split(r"\s+", text):
        if len(part) >= 3:
            variants.append(part)
    unique: list[str] = []
    for item in variants:
        if item and item not in unique:
            unique.append(item)
    return unique


def _brand_candidates(model: str) -> list[str]:
    """从“比亚迪海狮05/广汽丰田铂智3X”生成 2/3/4 字品牌候选，依次回退。"""
    match = re.match(r"^([\u4e00-\u9fa5]{2,6})", str(model or ""))
    if not match:
        return []
    chars = match.group(1)
    return list(dict.fromkeys(chars[:n] for n in (2, 3, 4) if len(chars) >= n))


def _model_matches(target: str, candidate: str) -> bool:
    left_aliases, right_aliases = _model_aliases(target), _model_aliases(candidate)
    if not left_aliases or not right_aliases:
        return False
    if left_aliases & right_aliases:
        return True
    for left in left_aliases:
        for right in right_aliases:
            short, long = sorted((left, right), key=len)
            if len(short) >= 4 and short in long:
                return True
    return False


def _richness(record: dict[str, Any]) -> int:
    return sum(bool(str(record.get(field) or "").strip()) for field in _PRICE_FIELDS)


def search(model: str, size: int = 50, brand: str = "") -> dict[str, Any]:
    """按车型搜索并做车型名二次过滤，避免活动文案里的同名误命中。

    依次尝试完整名、末段拉丁型号、去品牌中文主体；仍无命中时按 2–4 字中文
    品牌回退（“比亚迪海狮05” → `brand=比亚迪`），解决品牌前缀导致 q 查不到的问题。
    """
    by_id: dict[Any, dict[str, Any]] = {}
    queries = _query_variants(model)
    for query in queries:
        payload = records(q=query, size=size)
        for item in payload.get("items") or []:
            by_id.setdefault(item.get("id"), item)
    if brand:
        payload = records(brand=brand, size=max(int(size), 200))
        for item in payload.get("items") or []:
            by_id.setdefault(item.get("id"), item)

    def matched_items() -> list[dict[str, Any]]:
        return [item for item in by_id.values()
                if _model_matches(model, str(item.get("model_name") or ""))]

    matched = matched_items()
    if not matched and not brand:
        for guess in _brand_candidates(model):
            payload = records(brand=guess, size=200)
            for item in payload.get("items") or []:
                by_id.setdefault(item.get("id"), item)
            queries = queries + [f"brand={guess}"]
            matched = matched_items()
            if matched:
                break
    return {
        "query": model,
        "queries": queries,
        "api_total": len(by_id),
        "matched": len(matched),
        "items": matched,
    }


def current_rights(
    model: str,
    size: int = 50,
    stale_days: int = 7,
    brand: str = "",
) -> dict[str, Any]:
    """返回某车型的现行权益视图。

    - ``latest``：monitor_date 最新的一条；代表“最近一次监测”
    - ``richest``：价格/权益字段最全的一条；最新一条常只有一句活动价
    - ``stale``：最新监测日距今天超过 ``stale_days`` 天
    """
    found = search(model, size=size, brand=brand)
    items = found["items"]
    if not items:
        return {
            "model": model,
            "found": False,
            "api_total": found["api_total"],
            "latest": None,
            "richest": None,
            "records": [],
            "as_of": None,
            "age_days": None,
            "stale": True,
        }
    ranked = sorted(
        items,
        key=lambda item: (str(item.get("monitor_date") or ""),
                          str(item.get("crawl_date") or ""),
                          _richness(item)),
        reverse=True,
    )
    latest = ranked[0]
    richest = max(items, key=lambda item: (_richness(item), str(item.get("monitor_date") or "")))
    as_of = str(latest.get("monitor_date") or "")
    try:
        age_days = (date.today() - datetime.strptime(as_of, "%Y-%m-%d").date()).days
    except ValueError:
        age_days = None
    return {
        "model": model,
        "found": True,
        "api_total": found["api_total"],
        "latest": latest,
        "richest": richest,
        "records": ranked,
        "as_of": as_of,
        "age_days": age_days,
        "stale": age_days is None or age_days > int(stale_days),
    }


_FIELD_MAP = {
    "记录编号": "record_no",
    "监测目标日期": "monitor_date",
    "文章发布日期": "article_date",
    "日期标记": "date_warn",
    "车企/品牌": "brand",
    "车型": "model_name",
    "年款及版本": "version",
    "动力类型": "power_type",
    "活动名称": "activity_name",
    "活动开始日期": "activity_start",
    "活动结束日期": "activity_end",
    "适用地区及渠道": "region_channel",
    "适用客群": "audience",
    "原指导价": "original_msrp",
    "现指导价": "current_msrp",
    "当前活动价及口径": "current_price_note",
    "现金优惠": "cash_discount",
    "置换及增购补贴": "trade_in_subsidy",
    "保险补贴": "insurance_subsidy",
    "购置税补贴": "tax_subsidy",
    "金融政策": "finance_policy",
    "其他权益": "other_benefits",
    "叠加及限制条件": "stacking_conditions",
    "较上期变化类型": "change_type",
    "较上期变化详情": "change_detail",
    "信息来源链接": "source_url",
    "原文或截图位置": "archive_path",
    "采集日期": "crawl_date",
    "置信度": "confidence",
    "信源层级": "source_tier",
    "命中检索词": "search_terms",
}


def record_detail(record_id: int | str) -> dict[str, Any]:
    """读取单条详情页（29 字段），返回英文字段名 + ``fields`` 原始中文字段。"""
    raw_id = str(record_id or "").strip()
    if not raw_id.isdigit():
        raise ValueError("记录编号必须是数字")
    html = _get_text(f"/record/{raw_id}")
    pairs = re.findall(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", html, re.S)
    fields: dict[str, str] = {}
    for key_html, value_html in pairs:
        key = re.sub(r"<[^>]+>", "", key_html).strip()
        value = html_lib.unescape(re.sub(r"<[^>]+>", " ", value_html))
        value = re.sub(r"\s+", " ", value).strip()
        fields[key] = "" if value in {"—", "-"} else value
    mapped = {english: fields.get(chinese, "") for chinese, english in _FIELD_MAP.items()}
    mapped["record_id"] = raw_id
    mapped["fields"] = fields
    return mapped


def downloads() -> list[dict[str, Any]]:
    """每日交付文件清单（最新在前）。"""
    html = _get_text("/downloads")
    pattern = re.compile(
        r"<tr><td>([^<]*)</td><td><a href=\"(/price/download/[^\"]+)\">([^<]+)</a></td>"
        r"<td>([^<]*)</td><td>([^<]*)</td></tr>",
        re.S,
    )
    items = []
    parts = urllib.parse.urlsplit(base_url())
    origin = f"{parts.scheme}://{parts.netloc}"
    for generated, href, name, size, kind in pattern.findall(html):
        url = origin + href if href.startswith("/price/") else base_url() + href
        items.append({
            "generated_at": html_lib.unescape(generated).strip(),
            "name": html_lib.unescape(name).strip(),
            "url": url,
            "size": html_lib.unescape(size).strip(),
            "type": html_lib.unescape(kind).strip(),
        })
    return items


def download(name: str, dest: str | Path) -> dict[str, Any]:
    """下载 ``/price/download/`` 下的交付文件；``name`` 不能包含路径分隔符。"""
    raw = str(name or "").strip()
    if not raw or "/" in raw or "\\" in raw or ".." in raw:
        raise ValueError("交付文件名不合法")
    target = Path(dest)
    if target.is_dir():
        target = target / raw
    url = base_url() + "/download/" + urllib.parse.quote(raw)
    request = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with _OPENER.open(request, timeout=120) as response:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".part")
            digest = hashlib.sha256()
            try:
                with tmp.open("wb") as stream:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        stream.write(chunk)
                        digest.update(chunk)
                os.replace(tmp, target)
            finally:
                tmp.unlink(missing_ok=True)
    except urllib.error.HTTPError as exc:
        raise PriceMonitorError("http", f"HTTP {exc.code}：{url}", http_status=exc.code, url=url) from exc
    except (socket.timeout, TimeoutError) as exc:
        raise PriceMonitorError("timeout", f"下载超时：{url}", url=url) from exc
    except urllib.error.URLError as exc:
        raise PriceMonitorError("unreachable", f"连接失败：{exc.reason}", url=url) from exc
    return {"path": str(target), "bytes": target.stat().st_size, "sha256": digest.hexdigest()}


def _main() -> int:
    parser = argparse.ArgumentParser(description="价格权益监测台账连接器")
    parser.add_argument("--stats", action="store_true", help="输出 KPI 与跑批状态")
    parser.add_argument("--model", default="", help="车型名，输出最新/最全记录")
    parser.add_argument("--q", default="", help="原始关键词查询")
    parser.add_argument("--brand", default="", help="品牌过滤")
    parser.add_argument("--record", default="", help="读取单条详情")
    parser.add_argument("--downloads", action="store_true", help="列出交付文件")
    parser.add_argument("--download", default="", help="下载交付文件名")
    parser.add_argument("--dest", default="", help="下载目标文件或目录")
    args = parser.parse_args()

    if args.download:
        if not args.dest:
            parser.error("--download 需要 --dest")
        result: Any = download(args.download, args.dest)
    elif args.downloads:
        result = downloads()[:20]
    elif args.record:
        result = record_detail(args.record)
    elif args.model:
        result = current_rights(args.model, brand=args.brand)
    elif args.q or args.brand:
        result = records(q=args.q, brand=args.brand)
    else:
        result = stats()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
