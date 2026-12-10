"""车型主数据映射：把矩阵里的车型名稳定映射到 miit 车系 series_id。

只做纯函数映射，不直接连库；调用方把行数据（series_id/series_name/brand_name/
min_price/vehicle_class/updated_at/launch_date）传进来。映射优先级：
品牌+车系精确 → 车系精确 → 别名 → 未匹配。同名多 series_id 时按
updated_at/launch_date 取新，并把冲突写入结果，不静默丢弃。
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from typing import Any, Iterable

# 别名只收敛已知写法差异；不猜测未证实的车型关系。
# 键和值都走 normalize_name，因此大小写/空格/连字符不影响命中。
ALIASES: dict[str, tuple[str, ...]] = {
    "ray7": ("Ray7",),
    "银河tt": ("银河TT",),
    "长安启源a06": ("长安启源A06",),
    "日产n7": ("日产N7",),
}
STATUS_NOTE = "status 原样带出，含义待确认"


def normalize_name(text: str) -> str:
    """全角转半角、去空白/连字符/点、转小写；保留中文与字母数字。"""

    value = unicodedata.normalize("NFKC", str(text or "")).lower()
    value = re.sub(r"[\s\-_·.]+", "", value)
    return value


def parse_price(raw: Any) -> dict[str, Any]:
    """解析 ``14.89万`` / ``148900元`` 一类文本，保留原串。"""

    text = str(raw or "").strip()
    result = {"raw": text, "wan": None, "yuan": None}
    if not text:
        return result
    match = re.search(r"(\d+(?:\.\d+)?)\s*(万|万元|元)?", text)
    if not match:
        return result
    number = float(match.group(1))
    unit = match.group(2) or "万"
    wan = number if unit.startswith("万") else number / 10000.0
    result["wan"] = round(wan, 4)
    result["yuan"] = round(wan * 10000, 2)
    return result


def _timestamp(row: dict[str, Any]) -> str:
    for key in ("updated_at", "launch_date", "first_seen_at"):
        value = row.get(key)
        if isinstance(value, (datetime, date)):
            return value.isoformat()
        if value:
            return str(value)
    return ""


def _row_key(row: dict[str, Any]) -> str:
    return normalize_name(f"{row.get('brand_name') or ''}{row.get('series_name') or ''}")


def _best(rows: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """同一 series_id 多条时取最新；不同 series_id 全部保留为冲突。"""

    by_series: dict[str, dict[str, Any]] = {}
    for row in rows:
        series_id = str(row.get("series_id") or "")
        if not series_id:
            continue
        current = by_series.get(series_id)
        if current is None or _timestamp(row) > _timestamp(current):
            by_series[series_id] = row
    candidates = list(by_series.values())
    if not candidates:
        return None, []
    candidates.sort(key=_timestamp, reverse=True)
    return candidates[0], candidates[1:]


def map_name(name: str, rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """把一个车型名映射到 series_id；返回命中方式、冲突与原始字段。"""

    rows = [row for row in rows if isinstance(row, dict)]
    key = normalize_name(name)
    brand_key = normalize_name(name)
    exact = [row for row in rows if _row_key(row) == brand_key]
    series = [row for row in rows if normalize_name(row.get("series_name") or "") == key]
    alias_names = {normalize_name(item) for item in ALIASES.get(key, ())}
    alias = [row for row in rows if normalize_name(row.get("series_name") or "") in alias_names] \
        if alias_names else []
    for candidates, how in ((exact, "brand_series"), (series, "series"), (alias, "alias")):
        if candidates:
            best, conflicts = _best(candidates)
            if best is None:
                continue
            return {
                "input": str(name or ""),
                "matched": True,
                "how": how,
                "series_id": str(best.get("series_id") or ""),
                "series_name": str(best.get("series_name") or ""),
                "brand_name": str(best.get("brand_name") or ""),
                "price": parse_price(best.get("min_price")),
                "vehicle_class": str(best.get("vehicle_class") or "") or "unknown",
                "status": best.get("status"),
                "status_note": STATUS_NOTE,
                "conflicts": [
                    {"series_id": str(item.get("series_id") or ""),
                     "series_name": str(item.get("series_name") or ""),
                     "updated_at": _timestamp(item)}
                    for item in conflicts
                ],
            }
    return {
        "input": str(name or ""), "matched": False, "how": "unmatched",
        "reason": "品牌+车系、车系、别名均未命中", "series_id": "",
        "series_name": "", "brand_name": "", "price": parse_price(""),
        "vehicle_class": "unknown", "status": None, "status_note": STATUS_NOTE,
        "conflicts": [],
    }


def map_names(names: Iterable[str], rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """批量映射并汇总命中率。"""

    row_list = [row for row in rows if isinstance(row, dict)]
    results = []
    seen: set[str] = set()
    for name in names:
        key = normalize_name(name)
        if not key or key in seen:
            continue
        seen.add(key)
        results.append(map_name(name, row_list))
    matched = [item for item in results if item["matched"]]
    unmatched = [item for item in results if not item["matched"]]
    return {
        "total": len(results),
        "matched": len(matched),
        "unmatched": unmatched,
        "hit_rate": round(len(matched) / len(results), 4) if results else 0.0,
        "results": results,
    }
