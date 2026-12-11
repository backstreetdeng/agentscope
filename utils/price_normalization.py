"""价格维度标准化：三源三列，源内统计，跨源只并列不合并。

2026-12-11 定口径：
- 懂车帝 → ``dongchedi_owner_price``（口碑用户自填提车裸车价，非发票核验）
- 汽车之家 → ``user_submitted_price``（用户自报花费）
- 车主之家（16888）→ ``editor_market_price``（编辑行情，接近经销商报价）

硬约束：
1. 三列分列，每列带 source / collected_at / city / config；禁止跨源合并中位数。
2. 分位数只在同一列、同一 source 内计算。
3. 落地价只取源内真实字段；没有就留空并写事实原因。当前不提供估算值；
   如需估算，须另行按明确算法单列并标 ``estimate``，不并入成交价列。
4. 无法判定属于哪一列的数据落 ``unclassified``，不猜。
"""
from __future__ import annotations

import json
import math
import re
from datetime import date, datetime
from typing import Any, Iterable

from utils.benchmark_contract import evidence_tier

PRICE_BASES = ("msrp", "dongchedi_owner_price", "user_submitted_price",
               "editor_market_price", "landing_price")
PRICE_COLUMNS = ("dongchedi_owner_price", "user_submitted_price", "editor_market_price")
MSRP_NOTE = "车系起售价，不是款型指导价"
LANDING_MISSING = (
    "源内无真实落地价字段（懂车帝仅 price，汽车之家无落地价）；"
    "当前不提供估算值，如需可另行按明确算法单列并标 estimate"
)
SOURCE_NOTES = {
    "dongchedi_owner_price": "懂车帝口碑用户自填提车裸车价，非发票核验；样本少时只给区间",
    "user_submitted_price": "汽车之家用户自报花费；仅作交叉验证",
    "editor_market_price": "车主之家/政策监测编辑行情，接近经销商报价；不是车主成交价",
}
# 源名 → (价格列, 判定依据)。按前缀匹配，表名可带 schema。
SOURCE_TO_COLUMN: tuple[tuple[str, str, str], ...] = (
    ("dongchedi", "dongchedi_owner_price", "懂车帝：口碑用户自填提车裸车价"),
    ("autohome", "user_submitted_price", "汽车之家：口碑用户自报花费"),
    ("xl16888", "editor_market_price", "车主之家：编辑采集行情价"),
    ("16888", "editor_market_price", "车主之家：编辑采集行情价"),
    ("policy_monitor", "editor_market_price", "政策监测：编辑采集优惠行情"),
    ("price_activity_ledger", "editor_market_price", "价格权益台账：C 置信度活动信息"),
)


def classify_price_source(source: Any) -> dict[str, Any]:
    """把来源归入三列之一；无法判定返回 ``unclassified``，不猜。"""

    text = str(source or "").strip().lower()
    if not text:
        return {"source": "", "column": "unclassified", "classified": False,
                "reason": "来源为空"}
    for prefix, column, reason in SOURCE_TO_COLUMN:
        if prefix in text:
            return {"source": text, "column": column, "classified": True, "reason": reason}
    return {"source": text, "column": "unclassified", "classified": False,
            "reason": "来源不在懂车帝/汽车之家/车主之家三源映射内"}


def parse_price_range(raw: Any) -> dict[str, Any]:
    """解析 ``12.38万`` / ``11.99-15.89万`` / ``15.89万/14.89万``，保留原串。"""

    text = str(raw or "").strip()
    numbers = [
        float(item) for item in re.findall(
            r"(\d+(?:\.\d+)?)\s*(?=万|[-~至/])", text)
    ]
    result = {"raw": text, "msrp_min": None, "msrp_max": None, "unit": "万元"}
    if not numbers:
        plain = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*", text)
        if plain:
            numbers = [float(plain.group(1))]
        else:
            return result
    result["msrp_min"] = round(min(numbers), 2)
    result["msrp_max"] = round(max(numbers), 2)
    return result


def parse_price_wan(raw: Any) -> float | None:
    """把 ``13.99万`` / ``139900元`` / ``13.99`` 解析成万元数值。"""

    if isinstance(raw, (int, float)):
        return round(float(raw), 2) if float(raw) > 0 else None
    text = str(raw or "").strip()
    if not text:
        return None
    match = re.search(r"(\d+(?:\.\d+)?)\s*(万|万元|元)?", text)
    if not match:
        return None
    number = float(match.group(1))
    if (match.group(2) or "").startswith("元"):
        number /= 10000.0
    return round(number, 2) if number > 0 else None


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
        # 等级由来源派生（MIIT/申报口径），不在调用处手写。
        "source_tier": evidence_tier({"source": "miit.autohome_newcar_specs",
                                      "source_kind": "structured"}),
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


def _stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "median": None, "p25": None, "p75": None,
                "min": None, "max": None}
    ordered = sorted(values)
    return {
        "n": len(ordered),
        "median": round(_percentile(ordered, 0.5), 2),
        "p25": round(_percentile(ordered, 0.25), 2),
        "p75": round(_percentile(ordered, 0.75), 2),
        "min": round(ordered[0], 2),
        "max": round(ordered[-1], 2),
    }


def _non_empty(values: Iterable[Any]) -> list[str]:
    return [str(item).strip() for item in values if str(item or "").strip()]


def _range(values: list[str]) -> tuple[str, str]:
    return (min(values), max(values)) if values else ("", "")


def _landing_block(rows: list[dict[str, Any]], landing_keys: tuple[str, ...]) -> dict[str, Any]:
    landing: list[float] = []
    for row in rows:
        for key in landing_keys:
            number = parse_price_wan(row.get(key))
            if number is not None:
                landing.append(number)
    if not landing:
        return {"available": False, "n": 0, "median": None, "p25": None, "p75": None,
                "reason": LANDING_MISSING}
    stats = _stats(landing)
    return {"available": True, **stats, "reason": ""}


def _source_payload(rows: list[dict[str, Any]], source: str) -> dict[str, Any]:
    values = [row["price_wan"] for row in rows]
    dates = _non_empty(row.get("date") for row in rows)
    collected = _non_empty(row.get("collected_at") for row in rows)
    city_values = _non_empty(row.get("city") for row in rows)
    config_values = _non_empty(row.get("config") for row in rows)
    date_min, date_max = _range(dates)
    collected_min, collected_max = _range(collected)
    samples = [
        {
            "price_wan": row["price_wan"], "date": row.get("date") or "",
            "city": row.get("city") or "", "config": row.get("config") or "",
            "collected_at": str(row.get("collected_at") or ""),
            "source": source,
        }
        for row in rows[:5]
    ]
    return {
        "source": source,
        "n": len(rows),
        **_stats(values),
        "date_min": date_min,
        "date_max": date_max,
        "collected_at_min": collected_min,
        "collected_at_max": collected_max,
        "city_n": len(set(city_values)),
        "config_n": len(set(config_values)),
        "samples": samples,
    }


def normalize_transaction_price(
    rows: Iterable[dict[str, Any]], *, column: str,
    value_keys: tuple[str, ...] = ("price_wan",),
    landing_keys: tuple[str, ...] = (),
) -> dict[str, Any]:
    """成交类价格（用户自报/编辑行情）按来源分组，分位数只在组内计算。"""

    grouped: dict[str, list[dict[str, Any]]] = {}
    unclassified: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for row in rows:
        classified = classify_price_source(row.get("source"))
        if classified["column"] != column:
            unclassified.append({
                "source": classified["source"], "column": classified["column"],
                "reason": classified["reason"], "raw": row.get("raw") or row.get("price_wan"),
            })
            continue
        raw_present = any(str(row.get(key) or "").strip() for key in value_keys)
        number = None
        for key in value_keys:
            number = parse_price_wan(row.get(key))
            if number is not None:
                break
        if number is None:
            target = skipped if not raw_present else unclassified
            target.append({
                "source": classified["source"], "column": column,
                "reason": "无价格字段（非样本）" if not raw_present else "价格原串无法解析",
                "raw": row.get("raw") or row.get("price_wan"),
            })
            continue
        prepared = dict(row)
        prepared["price_wan"] = number
        grouped.setdefault(classified["source"], []).append(prepared)

    by_source = {source: _source_payload(items, source) for source, items in grouped.items()}
    landing = _landing_block(
        [row for items in grouped.values() for row in items], landing_keys)
    if landing.get("available"):
        landing["source"] = ",".join(sorted(by_source))
    return {
        "price_basis": column,
        "available": bool(by_source),
        "n": sum(item["n"] for item in by_source.values()),
        "by_source": by_source,
        "sources": sorted(by_source),
        "landing": landing,
        "skipped_no_price": len(skipped),
        "unclassified": unclassified,
        "note": SOURCE_NOTES[column] + "；分位数仅在同源内计算，不做跨源合并",
    }


def normalize_editor_market_price(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """编辑行情价：优惠/报价按来源分组，保留区间、优惠额与活动文本。"""

    grouped: dict[str, list[dict[str, Any]]] = {}
    unclassified: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for row in rows:
        classified = classify_price_source(row.get("source"))
        if classified["column"] != "editor_market_price":
            unclassified.append({
                "source": classified["source"], "column": classified["column"],
                "reason": classified["reason"], "raw": row.get("raw") or row.get("activity_text"),
            })
            continue
        prepared = dict(row)
        prepared["offer_wan"] = (parse_price_wan(row.get("offer_price_wan"))
                                 or parse_price_wan(row.get("deal_price_wan")))
        prepared["list_wan"] = (parse_price_wan(row.get("list_price_wan"))
                                or parse_price_wan(row.get("guide_price_wan")))
        prepared["discount_wan"] = (parse_price_wan(row.get("discount_amount_wan"))
                                    or parse_price_wan(row.get("discount_wan")))
        if prepared["offer_wan"] is None and prepared["discount_wan"] is None \
                and prepared["list_wan"] is None \
                and not str(row.get("activity_text") or "").strip():
            skipped.append({
                "source": classified["source"], "column": "editor_market_price",
                "reason": "无价格/优惠/活动文本（非样本）", "raw": row.get("raw"),
            })
            continue
        grouped.setdefault(classified["source"], []).append(prepared)

    by_source: dict[str, Any] = {}
    for source, items in grouped.items():
        offers = [item["offer_wan"] for item in items if item["offer_wan"] is not None]
        discounts = [item["discount_wan"] for item in items if item["discount_wan"] is not None]
        dates = _non_empty(item.get("date") for item in items)
        collected = _non_empty(item.get("collected_at") for item in items)
        date_min, date_max = _range(dates)
        collected_min, collected_max = _range(collected)
        by_source[source] = {
            "source": source,
            "n": len(items),
            "price_basis": "editor_market",
            "confidence": "C",
            "p0_eligible": False,
            "offer_n": len(offers),
            "offer": _stats(offers),
            "discount_n": len(discounts),
            "discount": _stats(discounts),
            "date_min": date_min,
            "date_max": date_max,
            "collected_at_min": collected_min,
            "collected_at_max": collected_max,
            "city_n": len(set(_non_empty(item.get("city") for item in items))),
            "config_n": len(set(_non_empty(item.get("config") for item in items))),
            "activity_samples": _non_empty(item.get("activity_text") for item in items)[:5],
            "samples": [
                {
                    "deal_price_wan": item["offer_wan"],
                    "guide_price_wan": item["list_wan"],
                    "discount_wan": item["discount_wan"],
                    "date": item.get("date") or "",
                    "city": item.get("city") or "",
                    "config": item.get("config") or "",
                    "collected_at": str(item.get("collected_at") or ""),
                    "source": source,
                    "price_basis": "editor_market",
                    "confidence": "C",
                    "p0_eligible": False,
                }
                for item in items[:5]
            ],
        }

    return {
        "price_basis": "editor_market_price",
        "available": bool(by_source),
        "n": sum(item["n"] for item in by_source.values()),
        "by_source": by_source,
        "sources": sorted(by_source),
        "skipped_no_price": len(skipped),
        "unclassified": unclassified,
        "note": SOURCE_NOTES["editor_market_price"] + "；分位数仅在同源内计算，不做跨源合并",
    }


def validate_price_fields(record: dict[str, Any]) -> list[str]:
    """校验三列不混、不跨源合并；返回问题列表，不抛异常。"""

    problems: list[str] = []
    if not isinstance(record, dict):
        return ["价格记录必须是 dict"]
    basis = str(record.get("price_basis") or "")
    if basis not in PRICE_BASES:
        return [f"未知 price_basis: {basis}"]
    if basis == "landing_price":
        return validate_landing_price(record)
    if basis == "msrp":
        for key in ("msrp_min", "msrp_max", "raw"):
            if key not in record:
                problems.append(f"msrp 缺少 {key}")
        if record.get("median") is not None or record.get("by_source"):
            problems.append("msrp 混入成交价字段")
        return problems

    if basis not in PRICE_COLUMNS:
        problems.append(f"未知成交价列: {basis}")
        return problems

    by_source = record.get("by_source")
    if not isinstance(by_source, dict) or not by_source:
        problems.append(f"{basis} 缺少按来源分组")
        return problems
    for source, payload in by_source.items():
        classified = classify_price_source(source)
        if classified["column"] != basis:
            problems.append(f"{basis} 混入 {classified['column']} 来源 {source}")
        for key in ("source", "collected_at_min", "collected_at_max",
                    "city_n", "config_n"):
            if key not in payload:
                problems.append(f"{basis}/{source} 缺少 {key}")
    if any(key in record for key in ("median", "p25", "p75")):
        problems.append(f"{basis} 顶层不得有跨源分位数")
    if record.get("msrp_min") is not None or record.get("activity_price_wan") is not None:
        problems.append(f"{basis} 混入指导价/权益价字段")
    if basis == "editor_market_price":
        for source, payload in by_source.items():
            if payload.get("price_basis") not in (None, "editor_market"):
                problems.append(f"{basis}/{source} price_basis 应为 editor_market")
            if payload.get("p0_eligible") is True:
                problems.append(f"{basis}/{source} 不得标 p0_eligible=true")
    landing = record.get("landing") or {}
    if landing.get("available") and not landing.get("source"):
        problems.append(f"{basis} 落地价缺少 source")
    return problems


def load_landing_params(path: str) -> dict[str, Any]:
    """读取落地价参数文件；税费/保险/上牌三个入口都在 JSON 里。"""

    with open(path, encoding="utf-8-sig") as handle:
        params = json.load(handle)
    for band in ("low", "mid", "high"):
        if band not in (params.get("bands") or {}):
            raise ValueError(f"landing params 缺少 {band} 档")
    if "tax_divisor" not in params:
        raise ValueError("landing params 缺少 tax_divisor")
    return params


def _band_payload(value: float, *, assumptions: str, purchase_tax: float,
                  insurance: float, license_fee: float,
                  band_params: dict[str, Any]) -> dict[str, Any]:
    return {
        "value_wan": round(value, 2),
        "purchase_tax_wan": round(purchase_tax, 2),
        "insurance_wan": round(insurance, 2),
        "license_fee_wan": round(license_fee, 2),
        "assumptions": assumptions,
        "parameters": band_params,
    }


def estimate_landing_from_guide(guide_wan: float, params: dict[str, Any], *,
                                note: str = "") -> dict[str, Any]:
    """无成交样本：按指导价 + 参数三档推算落地价。"""

    bands: dict[str, Any] = {}
    for name, cfg in params["bands"].items():
        tax = guide_wan / float(params["tax_divisor"]) * float(cfg["purchase_tax_rate"])
        insurance = guide_wan * float(cfg["insurance_ratio"])
        license_fee = float(cfg["license_fee_wan"])
        bands[name] = _band_payload(
            guide_wan + tax + insurance + license_fee,
            assumptions=str(cfg.get("assumption") or ""),
            purchase_tax=tax, insurance=insurance, license_fee=license_fee,
            band_params={
                "purchase_tax_rate": cfg["purchase_tax_rate"],
                "insurance_ratio": cfg["insurance_ratio"],
                "license_fee_wan": cfg["license_fee_wan"],
            },
        )
    return {
        "price_basis": "landing_price",
        "available": True,
        "estimate": True,
        "estimate_basis": "derived_from_guide_price",
        "source": "guide_price",
        "n": 0,
        "unit": "万元",
        "base_price": {"guide_price_wan": round(guide_wan, 2),
                       "basis": "款型指导价，缺失时取车系起售价"},
        "bands": bands,
        "parameters": params,
        "note": note or "无成交样本，基于指导价推算",
    }


def summarize_landing_from_rows(rows: Iterable[dict[str, Any]],
                                params: dict[str, Any], *,
                                source: str = "16888") -> dict[str, Any]:
    """有源内落地价：低/中/高取源内 P25/中位/P75，税费明细取中位。"""

    prepared = []
    for row in rows:
        landing = parse_price_wan(row.get("landing_price_wan"))
        if landing is None:
            continue
        deal = parse_price_wan(row.get("deal_price_wan"))
        tax = parse_price_wan(row.get("purchase_tax_wan")) or 0.0
        insurance = parse_price_wan(row.get("insurance_wan")) or 0.0
        license_fee = parse_price_wan(row.get("license_fee_wan")) or 0.0
        prepared.append({"landing": landing, "deal": deal, "tax": tax,
                         "insurance": insurance, "license": license_fee})
    if not prepared:
        return {"available": False, "price_basis": "landing_price",
                "estimate": True, "estimate_basis": "editor_formula",
                "source": source, "n": 0, "reason": "源内无可用落地价行"}
    landings = [item["landing"] for item in prepared]
    taxes = [item["tax"] for item in prepared]
    insurances = [item["insurance"] for item in prepared]
    licenses = [item["license"] for item in prepared]
    deals = [item["deal"] for item in prepared if item["deal"]]
    stats = _stats(landings)
    tax_med = _stats(taxes)["median"] or 0.0
    insurance_med = _stats(insurances)["median"] or 0.0
    license_med = _stats(licenses)["median"] or 0.0
    effective_rates = [item["tax"] / (item["deal"] / float(params["tax_divisor"]))
                       for item in prepared if item["deal"]]
    insurance_ratios = [item["insurance"] / item["deal"]
                        for item in prepared if item["deal"]]
    bands = {
        "low": _band_payload(stats["p25"], assumptions="源内样本 P25；税费明细取源内中位",
                             purchase_tax=tax_med, insurance=insurance_med,
                             license_fee=license_med,
                             band_params={"basis": "source_p25"}),
        "mid": _band_payload(stats["median"], assumptions="源内样本中位；税费明细取源内中位",
                             purchase_tax=tax_med, insurance=insurance_med,
                             license_fee=license_med,
                             band_params={"basis": "source_median"}),
        "high": _band_payload(stats["p75"], assumptions="源内样本 P75；税费明细取源内中位",
                              purchase_tax=tax_med, insurance=insurance_med,
                              license_fee=license_med,
                              band_params={"basis": "source_p75"}),
    }
    observed = {
        "purchase_tax_wan_median": round(tax_med, 2),
        "insurance_wan_median": round(insurance_med, 2),
        "license_fee_wan_median": round(license_med, 2),
        "effective_tax_rate_median": (
            round(_stats(effective_rates)["median"], 4) if effective_rates else None),
        "insurance_ratio_median": (
            round(_stats(insurance_ratios)["median"], 4) if insurance_ratios else None),
        "deal_sample_n": len(deals),
    }
    return {
        "price_basis": "landing_price",
        "available": True,
        "estimate": True,
        "estimate_basis": "editor_formula",
        "source": source,
        "n": len(prepared),
        "unit": "万元",
        "bands": bands,
        "observed_parameters": observed,
        "parameters": params,
        "note": "源内逐行已按成交价+购置税+保险+上牌计算；三档取源内样本 P25/中位/P75，未套用统一参数",
    }


def validate_landing_price(record: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    if record.get("estimate") is not True:
        problems.append("landing_price 必须标 estimate=true")
    if record.get("estimate_basis") not in ("editor_formula", "derived_from_guide_price"):
        problems.append("landing_price estimate_basis 非法")
    if record.get("available"):
        bands = record.get("bands") or {}
        for band in ("low", "mid", "high"):
            payload = bands.get(band)
            if not isinstance(payload, dict):
                problems.append(f"landing_price 缺少 {band} 档")
                continue
            if payload.get("value_wan") is None:
                problems.append(f"landing_price/{band} 缺少 value_wan")
            for key in ("purchase_tax_wan", "insurance_wan", "license_fee_wan",
                        "assumptions"):
                if key not in payload:
                    problems.append(f"landing_price/{band} 缺少 {key}")
        if record.get("estimate_basis") == "derived_from_guide_price":
            guide = (record.get("base_price") or {}).get("guide_price_wan")
            if guide is None:
                problems.append("derived landing 缺少 base_price.guide_price_wan")
            if not record.get("parameters"):
                problems.append("derived landing 缺少 parameters")
    return problems
