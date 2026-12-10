"""价格维度标准化：指导价、权益价、终端价分字段，不混用、不压区间。

三硬约束（2026-12-10 用户确认）：
1. 车系起售价必须带 ``price_kind=msrp_start``，保留 ``msrp_min/msrp_max/raw``；
   报告口径写明"车系起售价，不是款型指导价"。
2. 价格权益台账置信度 C 只作参考：不得进 P0，必须带 ``price_basis/as_of/stale``；
   超过 30 天或 ``date_warn=Y`` 判 ``stale=true``。
3. 指导价 ``msrp``、权益价 ``activity_price``、终端价 ``owner_transaction``/
   ``dealer_offer`` 不混字段；终端价只输出中位数/P25/P75/样本数/日期区间。
"""
from __future__ import annotations

import math
import re
from datetime import date, datetime
from typing import Any, Iterable

PRICE_KINDS = ("msrp_start", "activity_price", "owner_transaction", "dealer_offer")
MSRP_NOTE = "车系起售价，不是款型指导价"


def parse_price_range(raw: Any) -> dict[str, Any]:
    """解析 ``12.38万`` / ``11.99-15.89万`` / ``15.89万/14.89万``，保留原串。"""
    text = str(raw or "").strip()
    numbers = [
        float(item) for item in re.findall(
            r"(\d+(?:\.\d+)?)\s*(?=万|[-~至/])", text)
    ]
    result = {"raw": text, "msrp_min": None, "msrp_max": None, "unit": "万元"}
    if not numbers:
        return result
    result["msrp_min"] = round(min(numbers), 2)
    result["msrp_max"] = round(max(numbers), 2)
    return result


def normalize_msrp(values: Iterable[Any], series_id: str = "") -> dict[str, Any]:
    """把同一车系多个款型的指导价归一为起售价 + 区间。"""
    parsed = [parse_price_range(item) for item in values]
    parsed = [item for item in parsed if item["msrp_min"] is not None]
    raw = [item["raw"] for item in parsed if item["raw"]]
    if not parsed:
        return {
            "price_kind": "msrp_start", "price_basis": "msrp",
            "available": False, "series_id": str(series_id or ""),
            "msrp_min": None, "msrp_max": None, "raw": raw,
            "note": "无可用指导价原串",
        }
    low = min(item["msrp_min"] for item in parsed)
    high = max(item["msrp_max"] for item in parsed)
    return {
        "price_kind": "msrp_start",
        "price_basis": "msrp",
        "available": True,
        "series_id": str(series_id or ""),
        "msrp_min": round(low, 2),
        "msrp_max": round(high, 2),
        "raw": raw,
        "unit": "万元",
        "level": "model",
        "source_tier": "P0",
        "source": "miit.autohome_newcar_specs",
        "note": MSRP_NOTE,
    }


def extract_activity_price(text: Any) -> dict[str, Any]:
    """只认明确的"优惠价/裸车价/限时价"金额；"优惠1万"只当优惠额。"""
    raw = str(text or "").strip()
    result = {"price_text": raw, "activity_price_wan": None, "cash_discount_wan": None}
    price_match = re.search(
        r"(?:优惠价|裸车价|活动价|限时价|一口价|售价)\s*[:：]?\s*(\d+(?:\.\d+)?)\s*万", raw)
    if price_match:
        result["activity_price_wan"] = round(float(price_match.group(1)), 2)
    discount_match = re.search(r"优惠(?:降幅|金额)?\s*[:：]?\s*(\d+(?:\.\d+)?)\s*万", raw)
    if discount_match:
        result["cash_discount_wan"] = round(float(discount_match.group(1)), 2)
    return result


def normalize_activity(
    text: Any, *, as_of: str, confidence: str = "C",
    source_url: str = "", date_warn: str | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """权益/限时价：C 置信度只作参考，永不进 P0。"""
    today = today or date.today()
    extracted = extract_activity_price(text)
    stale, stale_reason = _stale(as_of, date_warn, today)
    return {
        "price_kind": "activity_price",
        "price_basis": "activity_price",
        "available": bool(extracted["price_text"].strip()),
        "numeric_available": bool(
            extracted["activity_price_wan"] or extracted["cash_discount_wan"]),
        "activity_price_wan": extracted["activity_price_wan"],
        "cash_discount_wan": extracted["cash_discount_wan"],
        "price_text": extracted["price_text"],
        "confidence": str(confidence or "C").upper(),
        "source_tier": "P2",
        "p0_eligible": False,
        "as_of": str(as_of or ""),
        "stale": stale,
        "stale_reason": stale_reason,
        "date_warn": date_warn,
        "source_url": str(source_url or ""),
        "note": "价格权益台账/活动价，置信度 C 仅作参考，不是 P0 指导价",
    }


def _stale(as_of: str, date_warn: str | None, today: date) -> tuple[bool, str]:
    if str(date_warn or "").upper() == "Y":
        return True, "date_warn=Y"
    try:
        parsed = datetime.strptime(str(as_of)[:10], "%Y-%m-%d").date()
    except ValueError:
        return True, "as_of 无法解析，按 stale 处理"
    age = (today - parsed).days
    if age > 30:
        return True, f"as_of 距今 {age} 天"
    return False, ""


def _percentile(sorted_values: list[float], q: float) -> float:
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = (len(sorted_values) - 1) * q
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return sorted_values[lower]
    fraction = position - lower
    return sorted_values[lower] * (1 - fraction) + sorted_values[upper] * fraction


def normalize_owner_transactions(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """车主成交价：中位数/P25/P75/样本数/日期区间，绝不输出单点。"""
    values: list[float] = []
    dates: list[str] = []
    sources: dict[str, int] = {}
    for row in rows:
        parsed = parse_price_range(row.get("value") or row.get("buyprice"))
        if parsed["msrp_min"] is None:
            continue
        values.append((parsed["msrp_min"] + parsed["msrp_max"]) / 2)
        when = str(row.get("date") or row.get("bought_date") or "").strip()
        if when:
            dates.append(when)
        source = str(row.get("source") or "unknown")
        sources[source] = sources.get(source, 0) + 1
    if not values:
        return {
            "price_kind": "owner_transaction", "price_basis": "owner_transaction",
            "available": False, "n": 0, "median": None, "p25": None, "p75": None,
            "date_min": "", "date_max": "", "sources": sources,
            "note": "无车主成交样本",
        }
    values.sort()
    return {
        "price_kind": "owner_transaction",
        "price_basis": "owner_transaction",
        "available": True,
        "n": len(values),
        "median": round(_percentile(values, 0.5), 2),
        "p25": round(_percentile(values, 0.25), 2),
        "p75": round(_percentile(values, 0.75), 2),
        "date_min": min(dates) if dates else "",
        "date_max": max(dates) if dates else "",
        "sources": sources,
        "unit": "万元",
        "source_tier": "P1",
        "note": "车主成交价参考，不是经销商报价或官方指导价",
    }


def normalize_dealer_offers(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """经销商/活动 offer：保留区间与样本数，不冒充指导价。"""
    offers: list[float] = []
    dates: list[str] = []
    sources: dict[str, int] = {}
    for row in rows:
        value = row.get("offer_price_wan")
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        offers.append(number)
        when = str(row.get("date") or row.get("activity_start_date") or "").strip()
        if when:
            dates.append(when)
        source = str(row.get("source") or "policy_monitor")
        sources[source] = sources.get(source, 0) + 1
    if not offers:
        return {
            "price_kind": "dealer_offer", "price_basis": "dealer_offer",
            "available": False, "n": 0, "min": None, "max": None,
            "date_min": "", "date_max": "", "sources": sources,
            "note": "无本地经销商 offer 样本",
        }
    return {
        "price_kind": "dealer_offer",
        "price_basis": "dealer_offer",
        "available": True,
        "n": len(offers),
        "min": round(min(offers), 2),
        "max": round(max(offers), 2),
        "date_min": min(dates) if dates else "",
        "date_max": max(dates) if dates else "",
        "sources": sources,
        "unit": "万元",
        "source_tier": "P2",
        "note": "经销商/活动报价，不是官方指导价",
    }


def validate_price_fields(record: dict[str, Any]) -> list[str]:
    """校验三类价格不混字段；返回问题列表，不抛异常。"""
    problems: list[str] = []
    if not isinstance(record, dict):
        return ["价格记录必须是 dict"]
    basis = str(record.get("price_basis") or "")
    kind = str(record.get("price_kind") or "")
    if basis not in ("msrp", "activity_price", "owner_transaction", "dealer_offer"):
        problems.append(f"未知 price_basis: {basis}")
        return problems
    if kind not in PRICE_KINDS:
        problems.append(f"未知 price_kind: {kind}")
    if basis == "msrp":
        for key in ("msrp_min", "msrp_max", "raw"):
            if key not in record:
                problems.append(f"msrp 缺少 {key}")
        if record.get("activity_price_wan") is not None:
            problems.append("msrp 混入 activity_price_wan")
        if record.get("median") is not None:
            problems.append("msrp 混入终端价 median")
    elif basis == "activity_price":
        if not record.get("as_of"):
            problems.append("activity_price 缺少 as_of")
        if str(record.get("confidence") or "").upper() == "C" and record.get("source_tier") == "P0":
            problems.append("C 置信度不得进 P0")
        if record.get("msrp_min") is not None:
            problems.append("activity_price 混入 msrp_min")
    elif basis == "owner_transaction":
        for key in ("median", "p25", "p75", "n"):
            if key not in record:
                problems.append(f"owner_transaction 缺少 {key}")
        if record.get("msrp_min") is not None or record.get("activity_price_wan") is not None:
            problems.append("terminal 混入 msrp/activity 字段")
    elif basis == "dealer_offer":
        if record.get("msrp_min") is not None or record.get("activity_price_wan") is not None:
            problems.append("dealer_offer 混入 msrp/activity 字段")
    return problems
