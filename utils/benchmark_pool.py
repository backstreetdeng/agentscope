"""竞品池库内解析与打分（只读）。

修复三类问题：
1. 目标车整串模糊匹配 0 命中：按「品牌+车系 / 年款 / 动力 / 配置」分段匹配，
   允许段间存在其他字符，命中后锁定 car_id 与完整款型名；
2. 竞品不能只靠一次 LLM 文本抽取：候选先在 MIIT 库内过「存在 / 在售 / 车身级别 /
   座位数 / 动力形式 / 价格带」六道硬筛，再按六维打分排序；
3. 输出可复核的「竞品建议」：候选、分数、入选/排除理由、来源，供 DAG 与报告使用。

本模块不做任何写库操作。
"""
from __future__ import annotations

import difflib
import json
import re
from datetime import date
from pathlib import Path
from typing import Any, Iterable

TARGET_PROFILES_PATH = Path(__file__).resolve().parents[1] / "model_config" / "benchmark_target_profiles.json"


def load_target_profile_overrides(path: Path | str | None = None) -> dict[str, dict[str, Any]]:
    """加载「库内尚未收录的新车」目标档案；别名归一化后索引。

    目标车发布时间晚于款型配置库最新入库时，库内匹配必然 0 命中。这里只允许
    用官方页面档案锁定目标车本身，竞品仍必须来自库内并通过六道硬筛；不允许
    用档案替代竞品库内数据。
    """

    target = Path(path or TARGET_PROFILES_PATH)
    try:
        payload = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    entries = payload.get("entries") if isinstance(payload, dict) else payload
    overrides: dict[str, dict[str, Any]] = {}
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        profile = entry.get("profile")
        if not isinstance(profile, dict) or not profile.get("series"):
            continue
        aliases = entry.get("aliases") or [profile["series"]]
        for alias in aliases:
            key = _compact(alias).upper()
            if key:
                overrides[key] = profile
    return overrides


def _override_profile(name: str, overrides: dict[str, dict[str, Any]] | None) -> dict[str, Any] | None:
    if not overrides:
        return None
    compact = _compact(name).upper()
    profile = overrides.get(compact)
    if profile:
        return profile
    # 允许「埃安 Ray7 竞品对标」这类带后缀的题面命中别名。
    for alias, item in overrides.items():
        if alias and alias in compact:
            return item
    return None


def _profile_from_override(override: dict[str, Any]) -> dict[str, Any]:
    trims = []
    for row in override.get("trims") or []:
        trim = dict(row)
        trim.setdefault("series", override.get("series"))
        trims.append(trim)
    if not trims:
        trims = [{
            "type_name": str(override.get("series") or ""),
            "price": override.get("price_low"),
            "energy": override.get("energy"),
            "seats": override.get("seats"),
            "level": override.get("level"),
            "length": override.get("length"),
            "width": override.get("width"),
            "height": override.get("height"),
            "wheelbase": override.get("wheelbase"),
            "launch": override.get("launch"),
        }]
    priced = [trim.get("price") for trim in trims if trim.get("price") is not None]
    return {
        "series": override.get("series"),
        "trims": trims,
        "car_id": "",
        "type_name": str((trims[0] or {}).get("type_name") or override.get("series") or ""),
        "level": override.get("level"),
        "seats": override.get("seats"),
        "energy": override.get("energy"),
        "price_low": min(priced) if priced else override.get("price_low"),
        "price_high": max(priced) if priced else override.get("price_high"),
        "length": override.get("length"),
        "width": override.get("width"),
        "height": override.get("height"),
        "wheelbase": override.get("wheelbase"),
        "launch": override.get("launch"),
        "override": True,
        "source_name": override.get("source_name"),
        "source_url": override.get("source_url"),
        "observed_at": override.get("observed_at"),
        "note": override.get("note"),
    }

# 款型参数透视字段（miit.ods_pz_detail_info）
PROFILE_PARAMS = (
    "级别",
    "座位数(个)",
    "能源类型",
    "厂商指导价(元)",
    "长度(mm)",
    "宽度(mm)",
    "高度(mm)",
    "轴距(mm)",
    "上市时间",
    "CLTC纯电续航里程(km)",
)

# 六维打分权重：车身级别与动力形式权重最高，价格与尺寸次之，销量作为体量修正。
SCORE_WEIGHTS = {
    "body_level": 0.20,
    "seats": 0.15,
    "powertrain": 0.20,
    "price_band": 0.20,
    "dimension": 0.15,
    "sales": 0.10,
}

_LEVEL_ORDER = ("微型", "小型", "紧凑型", "中型", "中大型", "大型", "全尺寸")

# 动力词/配置词作为分段标记；去掉「版」等泛化词避免误伤车系名。
_POWERTRAIN_WORDS = ("增程式", "增程", "纯电", "插混", "插电混动", "混动", "PHEV", "DM-i", "DM", "EV")
_TRIM_MARKERS = (
    "款", "座", "增程", "纯电", "插混", "插电混动", "混动", "PHEV", "DM-i", "DM", "EV",
    "Ultra", "Max", "Pro", "Plus", "SE", "旗舰", "尊享", "智尊", "四驱", "后驱", "前驱", "版",
)
_VERSION_WORDS = (
    "尊享", "智尊", "旗舰", "豪华", "舒适", "运动", "智驾", "激光", "长续航", "超长续航",
    "四驱", "后驱", "前驱", "六座", "五座", "七座", "六座版", "五座版", "七座版",
)

_TODAY = date.today()


def _compact(text: Any) -> str:
    return re.sub(r"\s+", "", str(text or "")).replace("（", "(").replace("）", ")")


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(r"\d+(?:\.\d+)?", str(value))
    return float(match.group(0)) if match else None


def parse_price(value: Any) -> float | None:
    """从「21.98万」或「21.98万\n计算器」中取万元价格。"""
    if value is None:
        return None
    match = re.search(r"(\d+(?:\.\d+)?)\s*万", str(value))
    return float(match.group(1)) if match else _to_float(value)


def parse_seats(value: Any) -> int | None:
    if value is None:
        return None
    match = re.search(r"(\d+)\s*座?", str(value))
    return int(match.group(1)) if match else None


def norm_level(value: Any) -> str:
    return _compact(value).upper()


def level_family(value: Any) -> str:
    """把「大型SUV」归一为「大型」，用于同级判断。"""
    text = norm_level(value)
    for suffix in ("SUV", "MPV", "轿车", "两厢车", "三厢车"):
        text = text.replace(suffix, "")
    return text


def energy_family(value: Any) -> str:
    text = _compact(value).upper()
    if "增程" in text:
        return "erev"
    if "插" in text or "PHEV" in text:
        return "phev"
    if "纯电" in text or text in {"EV", "BEV"} or "BEV" in text:
        return "bev"
    if "混" in text or "HEV" in text:
        return "hev"
    return "other"


def year_of(text: Any) -> int:
    match = re.search(r"(20\d{2})", str(text or ""))
    return int(match.group(1)) if match else 0


def _parse_launch(value: Any) -> date | None:
    if value is None:
        return None
    match = re.search(r"(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})", str(value))
    if match:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    return None


def _is_on_sale(trim: dict[str, Any]) -> bool:
    launch = _parse_launch(trim.get("launch"))
    if launch:
        return launch <= _TODAY
    year = year_of(trim.get("type_name"))
    return bool(year and year >= _TODAY.year - 1)


def split_model_segments(name: str) -> dict[str, Any]:
    """把车名拆成「车系 / 动力 / 年款 / 配置」四段。

    例：`零跑 D19 增程 400 尊享版`
      -> series=零跑D19, powertrain=增程, year=None, config=[400, 尊享]
    允许段间存在年款、空格等字符，不要求整串连续。
    """
    compact = _compact(name)
    positions: list[int] = []
    for match in re.finditer(r"20\d{2}", compact):
        positions.append(match.start())
    for word in _TRIM_MARKERS:
        idx = compact.find(word)
        if idx > 0:
            positions.append(idx)
    split_at = min(positions) if positions else len(compact)
    series = compact[:split_at].strip("-_·/ ")
    remainder = compact[split_at:]

    year_match = re.search(r"(20\d{2})", compact)
    year = int(year_match.group(1)) if year_match else None
    powertrain = next((word for word in _POWERTRAIN_WORDS if word in compact), None)

    config: list[str] = []
    for token in re.findall(r"[0-9]+(?:\.[0-9]+)?|[A-Za-z]+|[\u4e00-\u9fa5]{2,}", remainder):
        if token in _POWERTRAIN_WORDS or token in ("款", "版"):
            continue
        if token.endswith("版"):
            token = token[:-1]
        if token and token not in config:
            config.append(token)
    for word in _VERSION_WORDS:
        if word in compact and word not in config:
            config.append(word)
    return {"series": series, "powertrain": powertrain, "year": year, "config": config}


def _trim_score(trim: dict[str, Any], segments: dict[str, Any]) -> tuple[int, list[str]]:
    text = _compact(trim.get("type_name"))
    score = 0
    matched: list[str] = []
    series = segments.get("series") or ""
    if series and _compact(trim.get("series")) == series:
        score += 1
        matched.append("车系")
    elif series and series in text:
        score += 1
        matched.append("车系")
    powertrain = segments.get("powertrain")
    if powertrain and powertrain in text:
        score += 3
        matched.append("动力")
    year = segments.get("year")
    if year and str(year) in text:
        score += 2
        matched.append("年款")
    for token in segments.get("config") or []:
        if token and token in text:
            score += 2
            matched.append(token)
    return score, matched


def _resolve_series_candidates(series: str, profiles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    compact = _compact(series)
    if not compact:
        return []
    exact = [profile for profile in profiles if _compact(profile.get("series")) == compact]
    if exact:
        return exact
    # 去掉品牌前缀后再试一次，例如「深蓝S09」与「S09」。
    core = re.sub(r"^(比亚迪|零跑|深蓝|理想|问界|小鹏|蔚来|乐道|极氪|岚图|阿维塔|智己|奇瑞|风云|吉利|银河|长城|坦克|魏牌|哈弗|iCAR|广汽|埃安|昊铂|东风|奕派|奕境|星途|捷途|领克)", "", compact)
    if core and core != compact:
        core_exact = [profile for profile in profiles if _compact(profile.get("series")) == core]
        if core_exact:
            return core_exact
    contains = [
        profile for profile in profiles
        if len(compact) >= 3 and (compact in _compact(profile.get("series")) or _compact(profile.get("series")) in compact)
    ]
    contains.sort(key=lambda profile: abs(len(_compact(profile.get("series"))) - len(compact)))
    return contains[:5]


def _best_default_trim(trims: list[dict[str, Any]]) -> dict[str, Any]:
    def key(trim: dict[str, Any]) -> tuple:
        return (
            year_of(trim.get("type_name")),
            1 if trim.get("price") is not None else 0,
            1 if _is_on_sale(trim) else 0,
            str(trim.get("launch") or ""),
            str(trim.get("create_time") or ""),
        )

    return max(trims, key=key)


def _series_profile(series: str, trims: list[dict[str, Any]]) -> dict[str, Any]:
    priced = [trim for trim in trims if trim.get("price") is not None]
    price_low = min((trim["price"] for trim in priced), default=None)
    price_high = max((trim["price"] for trim in priced), default=None)
    primary = _best_default_trim(trims)
    return {
        "series": series,
        "trims": trims,
        "car_id": primary.get("car_id"),
        "type_name": primary.get("type_name"),
        "level": primary.get("level") or "",
        "seats": primary.get("seats"),
        "energy": primary.get("energy") or "",
        "price_low": price_low,
        "price_high": price_high,
        "length": primary.get("length"),
        "width": primary.get("width"),
        "height": primary.get("height"),
        "wheelbase": primary.get("wheelbase"),
        "launch": primary.get("launch"),
    }


def build_profiles_from_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """把 MIIT 透视行聚合成车系档案（纯函数，测试可直接喂样本）。"""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        series = str(row.get("model_name") or "").strip()
        if not series:
            continue
        trim = {
            "series": series,
            "car_id": str(row.get("car_id") or ""),
            "type_name": str(row.get("type_name") or ""),
            "level": str(row.get("level") or ""),
            "seats": parse_seats(row.get("seats")),
            "energy": str(row.get("energy") or ""),
            "price": parse_price(row.get("price")),
            "length": _to_float(row.get("length")),
            "width": _to_float(row.get("width")),
            "height": _to_float(row.get("height")),
            "wheelbase": _to_float(row.get("wheelbase")),
            "launch": str(row.get("launch") or ""),
            "cltc": _to_float(row.get("cltc")),
            "create_time": str(row.get("create_time") or ""),
        }
        grouped.setdefault(series, []).append(trim)
    return [_series_profile(series, trims) for series, trims in grouped.items()]


_PROFILE_SQL = """
WITH params AS (
  SELECT car_id, pz_name, pz_value
  FROM miit.ods_pz_detail_info
  WHERE pz_name = ANY(%s)
), pivot AS (
  SELECT car_id,
    max(pz_value) FILTER (WHERE pz_name = '级别') AS level,
    max(pz_value) FILTER (WHERE pz_name = '座位数(个)') AS seats,
    max(pz_value) FILTER (WHERE pz_name = '能源类型') AS energy,
    max(pz_value) FILTER (WHERE pz_name = '厂商指导价(元)') AS price,
    max(pz_value) FILTER (WHERE pz_name = '长度(mm)') AS length,
    max(pz_value) FILTER (WHERE pz_name = '宽度(mm)') AS width,
    max(pz_value) FILTER (WHERE pz_name = '高度(mm)') AS height,
    max(pz_value) FILTER (WHERE pz_name = '轴距(mm)') AS wheelbase,
    max(pz_value) FILTER (WHERE pz_name = '上市时间') AS launch,
    max(pz_value) FILTER (WHERE pz_name = 'CLTC纯电续航里程(km)') AS cltc
  FROM params
  GROUP BY car_id
)
SELECT b.model_name, b.car_id, b.type_name, b.create_time,
       p.level, p.seats, p.energy, p.price,
       p.length, p.width, p.height, p.wheelbase, p.launch, p.cltc
FROM pivot p
JOIN miit.ods_pz_base_info b USING (car_id)
ORDER BY b.model_name, b.create_time DESC
"""


def load_library_profiles() -> list[dict[str, Any]]:
    """从 MIIT 只读加载全量车系档案。"""
    from tools.miit_tools import _load_env
    import psycopg2
    import psycopg2.extras

    cfg = _load_env()
    conn = psycopg2.connect(
        host=cfg.get("NEW_CAR_PG_HOST", "192.168.3.146"),
        port=int(cfg.get("NEW_CAR_PG_PORT", "5432")),
        dbname=cfg.get("NEW_CAR_PG_DATABASE", "vectordb"),
        user=cfg.get("NEW_CAR_PG_USER", ""),
        password=cfg.get("NEW_CAR_PG_PASSWORD", ""),
        connect_timeout=8,
    )
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(_PROFILE_SQL, (list(PROFILE_PARAMS),))
            rows = cur.fetchall()
    finally:
        conn.close()
    return build_profiles_from_rows(rows)


def price_intent(question: str) -> dict[str, Any] | None:
    """识别题面价格意图，返回用于硬筛的价格带。

    「N万级别 / N万级」按市场口径取 [0.9N, 1.5N]：20 万级即 18-30 万，
    足以排除 15 万级中型车，同时保留 28-30 万的同级上探车型。
    """
    text = _compact(question)
    match = re.search(r"(\d+(?:\.\d+)?)\s*[-~～至到]\s*(\d+(?:\.\d+)?)\s*万", text)
    if match:
        low, high = float(match.group(1)), float(match.group(2))
        return {"kind": "range", "raw": match.group(0), "low": min(low, high), "high": max(low, high), "center": (low + high) / 2}
    match = re.search(r"(?:预算|价位)?\s*(\d+(?:\.\d+)?)\s*万\s*(?:级别|级)", text)
    if match:
        center = float(match.group(1))
        return {"kind": "level", "raw": match.group(0), "low": round(center * 0.9, 2), "high": round(center * 1.5, 2), "center": center}
    match = re.search(r"(\d+(?:\.\d+)?)\s*万\s*(?:以内|内|以下)", text)
    if match:
        center = float(match.group(1))
        return {"kind": "inside", "raw": match.group(0), "low": 0.0, "high": center, "center": center}
    match = re.search(r"(\d+(?:\.\d+)?)\s*万\s*左右", text)
    if match:
        center = float(match.group(1))
        return {"kind": "around", "raw": match.group(0), "low": round(center * 0.85, 2), "high": round(center * 1.15, 2), "center": center}
    match = re.search(r"(\d+(?:\.\d+)?)\s*万\s*(?:以上)", text)
    if match:
        center = float(match.group(1))
        return {"kind": "above", "raw": match.group(0), "low": center, "high": center * 1.6, "center": center}
    return None


def resolve_target(
    name: str,
    profiles: list[dict[str, Any]],
    overrides: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """分段匹配目标车，锁定车系、car_id 与完整款型名。"""
    segments = split_model_segments(name)
    candidates = _resolve_series_candidates(segments["series"], profiles)
    if not candidates:
        override = _override_profile(name, overrides)
        if override:
            profile = _profile_from_override(override)
            trim = (profile.get("trims") or [{}])[0]
            return {
                "locked": True,
                "input": name,
                "series": profile.get("series"),
                "car_id": "",
                "type_name": str(trim.get("type_name") or profile.get("series") or ""),
                "segments": segments,
                "match": {
                    "series_exact": True,
                    "trim_matched": True,
                    "score": 1.0,
                    "matched": ["官方档案"],
                    "override": True,
                    "source_name": profile.get("source_name"),
                    "source_url": profile.get("source_url"),
                    "observed_at": profile.get("observed_at"),
                    "note": profile.get("note"),
                },
                "candidates": [],
                "profile": profile,
                "trim": trim,
            }
        return {
            "locked": False,
            "input": name,
            "reason": "车系未在库内命中",
            "segments": segments,
            "candidates": [],
        }

    ranked_trims: list[dict[str, Any]] = []
    for profile in candidates:
        for trim in profile.get("trims") or []:
            score, matched = _trim_score(trim, segments)
            ranked_trims.append({
                "series": profile.get("series"),
                "car_id": trim.get("car_id"),
                "type_name": trim.get("type_name"),
                "score": score,
                "matched": matched,
                "profile": profile,
                "trim": trim,
            })
    ranked_trims.sort(key=lambda row: (row["score"], year_of(row["type_name"]), str(row["trim"].get("launch") or "")), reverse=True)
    best = ranked_trims[0]
    exact_series = _compact(best["series"]) == segments["series"]
    # 只有车系命中、配置完全没命中时仍锁定车系，但明确标注只用系列级信息。
    trim_matched = any(item in best["matched"] for item in ("动力", "年款")) or len([m for m in best["matched"] if m not in ("车系",)]) > 0
    return {
        "locked": True,
        "input": name,
        "series": best["series"],
        "car_id": best["car_id"],
        "type_name": best["type_name"],
        "segments": segments,
        "match": {
            "series_exact": exact_series,
            "trim_matched": trim_matched,
            "score": best["score"],
            "matched": best["matched"],
        },
        "candidates": [
            {"series": row["series"], "car_id": row["car_id"], "type_name": row["type_name"], "score": row["score"], "matched": row["matched"]}
            for row in ranked_trims[:5]
        ],
        "profile": best["profile"],
        "trim": best["trim"],
    }


def _choose_trim(profile: dict[str, Any], target: dict[str, Any]) -> dict[str, Any]:
    target_energy = energy_family(target.get("energy"))
    target_seats = target.get("seats")
    target_price = target.get("price")
    trims = [trim for trim in profile.get("trims") or [] if trim.get("price") is not None and _is_on_sale(trim)]
    if not trims:
        trims = list(profile.get("trims") or [])

    def key(trim: dict[str, Any]) -> tuple:
        return (
            1 if energy_family(trim.get("energy")) == target_energy else 0,
            1 if target_seats and trim.get("seats") == target_seats else 0,
            year_of(trim.get("type_name")),
            -abs((trim.get("price") or 0) - (target_price or 0)),
        )

    return max(trims, key=key)


def _candidate_view(profile: dict[str, Any], target: dict[str, Any], band: dict[str, Any]) -> dict[str, Any]:
    trim = _choose_trim(profile, target)
    seats = trim.get("seats")
    level = trim.get("level")
    energy = trim.get("energy")
    price_low = profile.get("price_low")
    price_high = profile.get("price_high")
    in_sale = any(_is_on_sale(item) for item in profile.get("trims") or [])
    exists = bool(trim.get("car_id"))

    filters: dict[str, dict[str, Any]] = {}

    def mark(name: str, passed: bool, reason: str, **extra: Any) -> None:
        filters[name] = {"passed": passed, "reason": reason, **extra}

    mark("exists", exists, "库内存在该车系款型" if exists else "库内无此车系款型（疑似停产/未收录）")
    mark("in_sale", in_sale, "存在已上市在售款型" if in_sale else "库内款型均未上市或已停售")

    target_level = target.get("level") or ""
    same_level = bool(target_level) and norm_level(level) == norm_level(target_level)
    mark(
        "body_level", same_level,
        f"车身级别一致：{level}" if same_level else f"车身级别不符：{level or '未知'} ≠ {target_level or '未知'}",
        target=target_level, candidate=level,
    )

    target_seats = target.get("seats")
    same_seats = bool(target_seats) and seats == target_seats
    mark(
        "seats", same_seats,
        f"座位数一致：{seats} 座" if same_seats else f"座位数不符：{seats or '未知'} 座 ≠ {target_seats or '未知'} 座",
        target=target_seats, candidate=seats,
    )

    target_energy = energy_family(target.get("energy"))
    same_energy = energy_family(energy) == target_energy
    mark(
        "powertrain", same_energy,
        f"动力形式一致：{energy}" if same_energy else f"动力形式不符：{energy or '未知'} ≠ {target.get('energy') or '未知'}",
        target=target.get("energy"), candidate=energy,
    )

    if price_low is not None and price_high is not None:
        overlap = price_low <= band["high"] and price_high >= band["low"]
        mark(
            "price_band", overlap,
            f"价格带重叠：{price_low:g}-{price_high:g} 万 ∩ {band['low']:g}-{band['high']:g} 万"
            if overlap else f"价格带不重叠：{price_low:g}-{price_high:g} 万 ∉ {band['low']:g}-{band['high']:g} 万",
            candidate=[price_low, price_high], band=[band["low"], band["high"]],
        )
    else:
        mark("price_band", False, "库内缺少指导价，无法核对价格带", candidate=None, band=[band["low"], band["high"]])

    passed = all(item["passed"] for item in filters.values())
    reasons = [item["reason"] for item in filters.values() if item["passed"]]
    failures = [item["reason"] for item in filters.values() if not item["passed"]]
    return {
        "name": profile.get("series"),
        "car_id": trim.get("car_id") or profile.get("car_id"),
        "trim": trim.get("type_name") or profile.get("type_name"),
        "level": level,
        "seats": seats,
        "energy": energy,
        "price_low": price_low,
        "price_high": price_high,
        "length": trim.get("length"),
        "width": trim.get("width"),
        "height": trim.get("height"),
        "wheelbase": trim.get("wheelbase"),
        "in_sale": in_sale,
        "included": passed,
        "filter_results": filters,
        "reasons": reasons,
        "failures": failures,
        "sources": [
            f"miit.ods_pz_base_info#car_id={trim.get('car_id') or profile.get('car_id')}",
            "miit.ods_pz_detail_info#级别/座位数/能源类型/厂商指导价/尺寸",
        ],
    }


def _dimension_score(target: dict[str, Any], row: dict[str, Any]) -> float:
    parts: list[float] = []
    for key in ("length", "width", "height", "wheelbase"):
        target_value = target.get(key)
        value = row.get(key)
        if not target_value or not value:
            continue
        parts.append(max(0.0, 1.0 - abs(float(value) - float(target_value)) / float(target_value)))
    return sum(parts) / len(parts) if parts else 0.0


def _price_score(target: dict[str, Any], row: dict[str, Any], band: dict[str, Any]) -> float:
    low, high = row.get("price_low"), row.get("price_high")
    if low is None or high is None:
        return 0.0
    mid = (low + high) / 2
    overlap = max(0.0, min(high, band["high"]) - max(low, band["low"]))
    overlap_ratio = overlap / (high - low) if high > low else (1.0 if band["low"] <= low <= band["high"] else 0.0)
    target_price = target.get("price") or band.get("center") or 20.0
    closeness = max(0.0, 1.0 - abs(mid - target_price) / max(target_price, 1.0))
    return round(0.5 * overlap_ratio + 0.5 * closeness, 4)


def _sales_score(sales: dict[str, Any], max_sales: float) -> float:
    value = sales.get("recent_3m_avg") or sales.get("latest_month_sales") or 0
    try:
        value = float(value)
    except (TypeError, ValueError):
        value = 0.0
    if value <= 0 or max_sales <= 0:
        return 0.0
    import math
    return round(math.log10(1 + value) / math.log10(1 + max_sales), 4)


def _attach_sales(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    if not rows:
        return {}
    try:
        from tools.benchmark_sales_tools import MonthlySalesService
        service = MonthlySalesService()
    except Exception:
        return {}
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        try:
            result[str(row.get("name"))] = service.monthly_sales(str(row.get("name")), months=3)
        except Exception:
            continue
    return result


def _brand_of(name: str) -> str:
    compact = _compact(name)
    for brand in (
        "比亚迪", "零跑", "深蓝", "理想", "问界", "小鹏", "蔚来", "乐道", "极氪", "岚图",
        "阿维塔", "智己", "奇瑞", "风云", "吉利", "银河", "长城", "坦克", "魏牌", "哈弗",
        "iCAR", "广汽", "埃安", "昊铂", "东风", "奕派", "奕境", "星途", "捷途", "领克",
    ):
        if compact.startswith(brand):
            return brand
    return ""


def _nearest_series(name: str, profiles: list[dict[str, Any]]) -> str:
    names = [_compact(profile.get("series")) for profile in profiles]
    match = difflib.get_close_matches(_compact(name), names, n=1, cutoff=0.6)
    return match[0] if match else ""


def _score_row(target: dict[str, Any], row: dict[str, Any], band: dict[str, Any], sales: dict[str, Any], max_sales: float) -> dict[str, Any]:
    breakdown = {
        "body_level": 1.0 if row["filter_results"]["body_level"]["passed"] else 0.0,
        "seats": 1.0 if row["filter_results"]["seats"]["passed"] else 0.0,
        "powertrain": 1.0 if row["filter_results"]["powertrain"]["passed"] else 0.0,
        "price_band": _price_score(target, row, band),
        "dimension": round(_dimension_score(target, row), 4),
        "sales": _sales_score(sales, max_sales),
    }
    score = sum(breakdown[key] * weight for key, weight in SCORE_WEIGHTS.items())
    reasons = list(row.get("reasons") or [])
    if breakdown["dimension"] >= 0.9:
        reasons.append("尺寸接近度≥0.9")
    elif row.get("length") and target.get("length"):
        reasons.append(f"尺寸接近度 {breakdown['dimension']:.2f}")
    sales_value = sales.get("recent_3m_avg") or sales.get("latest_month_sales")
    if sales_value:
        reasons.append(f"近3月均销量 {float(sales_value):.0f} 辆")
    else:
        reasons.append("销量暂无库内数据")
    return {
        **row,
        "score": round(score, 4),
        "score_breakdown": breakdown,
        "reasons": reasons,
        "sales": {"recent_3m_avg": sales.get("recent_3m_avg"), "latest_month_sales": sales.get("latest_month_sales"), "status": sales.get("status")},
    }


def build_recommendation(
    question: str,
    target_name: str,
    provided_competitors: Iterable[str] | None,
    profiles: list[dict[str, Any]],
    sales_loader: Callable[[list[dict[str, Any]]], dict[str, dict[str, Any]]] | None = None,
    target_overrides: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """生成结构化竞品建议：目标锁定、硬筛、六维打分、入选/排除理由。"""
    provided = [str(item).strip() for item in (provided_competitors or []) if str(item).strip()]
    resolved = resolve_target(target_name, profiles, target_overrides)
    base = {
        "schema_version": 1,
        "question": question,
        "target": {
            "input": target_name,
            "locked": bool(resolved.get("locked")),
            "series": resolved.get("series"),
            "car_id": resolved.get("car_id"),
            "type_name": resolved.get("type_name"),
            "match": resolved.get("match") or {},
            "reason": resolved.get("reason"),
            "segments": resolved.get("segments") or {},
        },
        "provided_competitors": provided,
        "weights": dict(SCORE_WEIGHTS),
        "library_stats": {"series": len(profiles)},
    }
    if not resolved.get("locked"):
        return {
            **base,
            "status": "target_unresolved",
            "message": f"目标车未在库内锁定：{resolved.get('reason')}",
            "selected": [],
            "qualified": [],
            "evaluated": [],
            "price_band": None,
        }

    target_profile = resolved["profile"]
    target_trim = resolved["trim"]
    target = {
        **target_trim,
        "series": resolved["series"],
        "level": target_trim.get("level") or target_profile.get("level"),
        "seats": target_trim.get("seats"),
        "energy": target_trim.get("energy"),
        "price": target_trim.get("price") or target_profile.get("price_low"),
        "price_low": target_profile.get("price_low"),
        "price_high": target_profile.get("price_high"),
        "length": target_trim.get("length"),
        "width": target_trim.get("width"),
        "height": target_trim.get("height"),
        "wheelbase": target_trim.get("wheelbase"),
    }

    intent = price_intent(question)
    if intent:
        band = intent
    else:
        low = target.get("price_low") or target.get("price") or 0
        high = target.get("price_high") or target.get("price") or low
        band = {"kind": "target_range", "raw": "目标车价格带上探 25%/下探 20%", "low": round(low * 0.8, 2), "high": round(high * 1.25, 2), "center": (low + high) / 2}

    qualified: list[dict[str, Any]] = []
    near: list[dict[str, Any]] = []
    provided_brands = {_brand_of(name) for name in provided if _brand_of(name)}
    provided_resolved = {}
    for name in provided:
        matched = resolve_target(name, profiles)
        if matched.get("locked"):
            provided_resolved[name] = matched

    for profile in profiles:
        if _compact(profile.get("series")) == _compact(resolved["series"]):
            continue
        row = _candidate_view(profile, target, band)
        if row["included"]:
            qualified.append(row)
            continue
        # 近邻候选只用于解释「为什么没进池」，避免把所有跨级车都铺进报告。
        same_brand = _brand_of(profile.get("series")) in provided_brands
        close_name = any(
            difflib.SequenceMatcher(None, _compact(profile.get("series")), _compact(name)).ratio() >= 0.75
            for name in provided
        )
        near_price = False
        if row.get("price_low") is not None and row.get("price_high") is not None:
            near_price = row["price_low"] <= band["high"] * 1.4 and row["price_high"] >= band["low"] * 0.6
        if same_brand or close_name or (near_price and energy_family(row.get("energy")) == energy_family(target.get("energy"))):
            near.append(row)

    sales_map = sales_loader(qualified) if sales_loader else _attach_sales(qualified)
    max_sales = max((float(item.get("recent_3m_avg") or item.get("latest_month_sales") or 0) for item in sales_map.values()), default=0.0)
    scored = [_score_row(target, row, band, sales_map.get(row["name"], {}), max_sales) for row in qualified]
    scored.sort(key=lambda row: row["score"], reverse=True)

    near.sort(key=lambda row: (
        row["filter_results"]["body_level"]["passed"],
        row["filter_results"]["price_band"]["passed"],
        row["filter_results"]["seats"]["passed"],
        -(abs(((row.get("price_low") or 0) + (row.get("price_high") or 0)) / 2 - (band.get("center") or 0))),
    ), reverse=True)
    near = near[:12]

    # 输入竞品必须逐个给出解释：库内无同名车时，强制评估最近名车系，
    # 防止「深蓝S7」被字面替换成「深蓝S07」后既不解释也不检查。
    forced: list[dict[str, Any]] = []
    for name in provided:
        if name in provided_resolved:
            profile = provided_resolved[name].get("profile")
            if profile and _compact(profile.get("series")) != _compact(resolved["series"]):
                forced.append(_candidate_view(profile, target, band))
            continue
        nearest = _nearest_series(name, profiles)
        profile = next((item for item in profiles if _compact(item.get("series")) == nearest), None)
        if profile and _compact(profile.get("series")) != _compact(resolved["series"]):
            row = _candidate_view(profile, target, band)
            row["reasons_note"] = (
                f"输入竞品「{name}」库内无同名车型（疑似停产/未收录）；"
                f"库内相近名为「{profile.get('series')}」，未按字面替换直接入池，仍按六道硬筛独立校验。"
            )
            forced.append(row)

    evaluated: list[dict[str, Any]] = []
    seen: set[str] = set()
    near_merged = list(forced)
    forced_keys = {_compact(row.get("name")) for row in forced}
    near_merged.extend(row for row in near if _compact(row.get("name")) not in forced_keys)
    for row in scored + near_merged:
        key = _compact(row.get("name"))
        if key in seen:
            continue
        seen.add(key)
        evaluated.append(row)

    # 显式解释输入竞品：库内无同名车时不按字面相近名直接替换。
    for name in provided:
        if name in provided_resolved:
            continue
        nearest = _nearest_series(name, profiles)
        evaluated.append({
            "name": name,
            "car_id": None,
            "trim": None,
            "included": False,
            "score": 0.0,
            "filter_results": {"exists": {"passed": False, "reason": "库内无此车系款型（疑似停产/未收录）"}},
            "reasons": [],
            "failures": ["库内无此车系款型（疑似停产/未收录）"],
            "nearest_series": nearest,
            "reasons_note": (
                f"库内相近名为「{nearest}」，但未按字面替换直接入池；该近似车仍需独立过硬筛。"
                if nearest else "库内无相近车系。"
            ),
            "sources": [],
        })

    if not scored:
        status, message = "no_peer", "库内无同级候选"
    elif len(scored) < 3:
        status, message = "insufficient", f"库内同级候选不足（仅 {len(scored)} 款，少于 3 款）"
    else:
        status, message = "ok", f"库内同级候选 {len(scored)} 款，按六维打分取前 3"

    selected = scored[:3]
    return {
        **base,
        "status": status,
        "message": message,
        "price_band": {
            "kind": band.get("kind"),
            "raw": band.get("raw"),
            "low": band.get("low"),
            "high": band.get("high"),
            "center": band.get("center"),
        },
        "selected": selected,
        "qualified": scored,
        "evaluated": evaluated,
        "library_stats": {"series": len(profiles), "qualified": len(scored), "near_miss": len(near)},
    }


def build_pool_from_library(question: str, target_name: str, provided_competitors: Iterable[str] | None = None) -> dict[str, Any]:
    """生产入口：加载 MIIT 全量档案并生成竞品建议。"""
    try:
        profiles = load_library_profiles()
    except Exception as exc:  # 库不可达时明确降级，不阻塞既有链路
        return {
            "schema_version": 1,
            "question": question,
            "target": {"input": target_name, "locked": False, "reason": f"MIIT 库读取失败：{type(exc).__name__}"},
            "provided_competitors": [str(item) for item in (provided_competitors or [])],
            "status": "library_unavailable",
            "message": f"MIIT 库读取失败：{type(exc).__name__}",
            "selected": [],
            "qualified": [],
            "evaluated": [],
            "price_band": None,
            "library_stats": {},
        }
    return build_recommendation(
        question, target_name, provided_competitors, profiles,
        target_overrides=load_target_profile_overrides(),
    )


def format_recommendation_text(recommendation: dict[str, Any]) -> str:
    """把竞品建议压缩成报告可引用的文本块。"""
    if not recommendation:
        return ""
    target = recommendation.get("target") or {}
    lines = ["【竞品建议（库内打分，非 LLM 文本抽取）】"]
    if target.get("locked"):
        lines.append(
            f"目标车锁定：{target.get('type_name')}（{target.get('series')}，car_id={target.get('car_id')}）"
        )
    else:
        lines.append(f"目标车未锁定：{target.get('reason') or '库内未命中'}")
    band = recommendation.get("price_band") or {}
    if band:
        lines.append(f"价格带：{band.get('low')}-{band.get('high')} 万（来源：{band.get('raw')}）")
    lines.append(
        "硬筛：库内存在 / 在售 / 车身级别一致 / 座位数一致 / 动力形式一致 / 价格带重叠；"
        "打分维度：车身级别、座位数、动力形式、价格带重叠、尺寸接近度、销量体量。"
    )
    lines.append(f"结论：{recommendation.get('message')}")
    for index, row in enumerate(recommendation.get("selected") or [], 1):
        lines.append(
            f"{index}. {row.get('name')}（{row.get('trim')}）得分 {row.get('score')}｜"
            f"理由：{'；'.join(row.get('reasons') or [])}｜来源：{'、'.join(row.get('sources') or [])}"
        )
    if not recommendation.get("selected"):
        lines.append("入选：无。不得用字面相近车型硬凑。")
    excluded = [row for row in recommendation.get("evaluated") or [] if not row.get("included")]
    if excluded:
        lines.append("排除/未入池：")
        for row in excluded[:8]:
            reason = "；".join(row.get("failures") or row.get("reasons") or []) or "未通过硬筛"
            lines.append(f"- {row.get('name')}：{reason}{('；' + row.get('reasons_note', '')) if row.get('reasons_note') else ''}")
    lines.append("报告必须原样写入以上竞品建议（候选、分数、理由、来源），不得用字面相近车型替代。")
    return "\n".join(lines)
